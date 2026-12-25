"""
Exact-time Web Push reminder scheduling & delivery for mobile, tablet, and desktop PWAs.

Delivery architecture:
1. On Vercel Production (`IS_VERCEL=True`):
   - Creating or updating an event/reminder publishes a delayed message (`delay=delay_seconds`,
     accurate to the exact second up to 7 days ahead) to the `calindar-reminders` Vercel Queue
     with `deployment=ALL_DEPLOYMENTS`.
   - A 6-hour Vercel Schedule also publishes a sweep trigger to `calindar-reminders` to enqueue
     any long-horizon or recurring events entering the next 48-hour window.
   - When the exact reminder second arrives, Vercel Queues invokes `api/queue_reminders.py`,
     which pulls the latest DB snapshot, verifies the event was not rescheduled/deleted,
     checks `ReminderDispatchLog` idempotency, and sends `Urgency: high` encrypted VAPID
     Web Push notifications to every subscribed phone/tablet/browser of all calendar members.
2. On Localhost / Docker / VPS (`IS_VERCEL=False`):
   - A lightweight background daemon thread checks due reminders every 3 seconds and dispatches
     the exact same VAPID Web Push notifications.
"""

import calendar as pycalendar
from datetime import datetime, timedelta
import json
import logging
import threading
import time
from flask import Flask, current_app
from pywebpush import WebPushException, webpush
from config import IS_VERCEL
from app.models import (
    Calendar,
    Event,
    PushSubscription,
    ReminderDispatchLog,
    SharedNote,
    UserCalendar,
    db,
    utcnow_naive,
)

logger = logging.getLogger(__name__)

REMINDER_QUEUE_TOPIC = 'calindar-reminders'
MAX_QUEUE_DELAY_SECONDS = 7 * 86400 - 60  # ~7 days max Vercel Queue delay
_local_worker_started = False
_local_worker_lock = threading.Lock()


def add_months_clamped(base_dt: datetime, months_to_add: int) -> datetime:
    total_month = base_dt.month - 1 + months_to_add
    target_year = base_dt.year + total_month // 12
    target_month = (total_month % 12) + 1
    max_day = pycalendar.monthrange(target_year, target_month)[1]
    return base_dt.replace(
        year=target_year,
        month=target_month,
        day=min(base_dt.day, max_day),
    )


def local_to_utc_naive(local_dt: datetime, tz_offset_minutes: int) -> datetime:
    """Convert local wall-clock datetime to naive UTC using JS getTimezoneOffset()."""
    return local_dt + timedelta(minutes=int(tz_offset_minutes or 0))


def make_event_dispatch_key(event_id: int, occ_start_local: datetime, reminder_minutes: int) -> str:
    stamp = occ_start_local.strftime('%Y%m%dT%H%M')
    return f'ev-{event_id}-{stamp}-{reminder_minutes}'


def make_note_dispatch_key(note_id: int, due_local: datetime) -> str:
    stamp = due_local.strftime('%Y%m%dT%H%M')
    return f'note-{note_id}-{stamp}'


def format_notification_tag(dispatch_key: str) -> str:
    return f'calindar-{dispatch_key}'


def next_event_occurrence(
    event: Event,
    now_utc: datetime | None = None,
) -> tuple[datetime, datetime, datetime] | None:
    """
    Return `(occ_start_local, occ_start_utc, trigger_utc)` for the next upcoming
    (or currently due) occurrence of `event`, or `None` if reminders are disabled
    or no future occurrence exists.
    """
    if event.reminder_minutes is None or event.reminder_minutes < 0:
        return None

    ref_utc = now_utc or utcnow_naive()
    tz_off = int(event.tz_offset_minutes or 0)
    rec = (event.recurrence or 'none').lower()
    until_local = event.recurrence_until

    if rec == 'none':
        occ_local = event.start_time
        occ_utc = local_to_utc_naive(occ_local, tz_off)
        # Allow firing if the event hasn't started more than 2 minutes ago
        if occ_utc < ref_utc - timedelta(minutes=2):
            return None
        trig_utc = occ_utc - timedelta(minutes=event.reminder_minutes)
        return occ_local, occ_utc, trig_utc

    for step in range(0, 1500):
        if rec == 'daily':
            occ_local = event.start_time + timedelta(days=step)
        elif rec == 'weekly':
            occ_local = event.start_time + timedelta(days=step * 7)
        elif rec == 'monthly':
            occ_local = add_months_clamped(event.start_time, step)
        elif rec == 'yearly':
            occ_local = add_months_clamped(event.start_time, step * 12)
        else:
            return None

        if until_local and occ_local > until_local:
            return None

        occ_utc = local_to_utc_naive(occ_local, tz_off)
        if occ_utc >= ref_utc - timedelta(minutes=2):
            trig_utc = occ_utc - timedelta(minutes=event.reminder_minutes)
            return occ_local, occ_utc, trig_utc

    return None


def _format_local_clock(dt: datetime) -> str:
    hour12 = dt.hour % 12 or 12
    ampm = 'AM' if dt.hour < 12 else 'PM'
    return f'{hour12}:{dt.minute:02d} {ampm}'


def build_event_push_payload(event: Event, occ_start_local: datetime, now_utc: datetime | None = None) -> dict:
    ref_utc = now_utc or utcnow_naive()
    occ_utc = local_to_utc_naive(occ_start_local, event.tz_offset_minutes or 0)
    mins_left = round((occ_utc - ref_utc).total_seconds() / 60.0)
    cal = db.session.get(Calendar, event.calendar_id)
    cal_label = f'{cal.emoji} {cal.name}'.strip() if cal else 'Calindar'
    time_str = 'All day' if event.all_day else _format_local_clock(occ_start_local)

    if mins_left <= 0:
        when_str = f'Starting now · {time_str}'
    elif mins_left == 1:
        when_str = f'Starts in 1 minute · {time_str}'
    elif mins_left < 60:
        when_str = f'Starts in {mins_left} minutes · {time_str}'
    elif mins_left < 1440:
        hrs = mins_left // 60
        rem = mins_left % 60
        when_str = f'Starts in {hrs}h {rem}m · {time_str}' if rem else f'Starts in {hrs} hour{"s" if hrs != 1 else ""} · {time_str}'
    else:
        days = round(mins_left / 1440)
        when_str = f'In {days} day{"s" if days != 1 else ""} · {occ_start_local.strftime("%b %d")}, {time_str}'

    parts = [when_str, cal_label]
    if event.location:
        parts.append(f'📍 {event.location}')

    dispatch_key = make_event_dispatch_key(event.id, occ_start_local, event.reminder_minutes)
    return {
        'title': f'🔔 {event.title}',
        'body': ' · '.join(parts),
        'tag': format_notification_tag(dispatch_key),
        'url': '/',
        'event_id': event.id,
        'dispatch_key': dispatch_key,
    }


def build_note_push_payload(note: SharedNote) -> dict:
    cal = db.session.get(Calendar, note.calendar_id)
    cal_label = f'{cal.emoji} {cal.name}'.strip() if cal else 'Calindar'
    time_str = _format_local_clock(note.due_at) if note.due_at else ''
    dispatch_key = make_note_dispatch_key(note.id, note.due_at)
    return {
        'title': f'🔔 Reminder · {cal_label}',
        'body': f'{note.text}' + (f' ({time_str})' if time_str else ''),
        'tag': format_notification_tag(dispatch_key),
        'url': '/',
        'note_id': note.id,
        'dispatch_key': dispatch_key,
    }


def send_web_push_to_subscriptions(subscriptions: list[PushSubscription], payload: dict, app: Flask | None = None) -> int:
    """Send encrypted VAPID Web Push to a list of device subscriptions; prune 404/410 dead endpoints."""
    target_app = app or current_app._get_current_object()
    priv_key = target_app.config.get('VAPID_PRIVATE_KEY')
    claim_email = target_app.config.get('VAPID_CLAIM_EMAIL', 'mailto:alerts@calindar.app')
    if not priv_key or not subscriptions:
        return 0

    sender = target_app.config.get('WEBPUSH_SENDER')
    delivered = 0
    dead_sub_ids: list[int] = []
    encoded_data = json.dumps(payload)

    for sub in subscriptions:
        try:
            if sender is not None:
                sender(sub.to_subscription_info(), encoded_data, priv_key, claim_email)
            else:
                webpush(
                    subscription_info=sub.to_subscription_info(),
                    data=encoded_data,
                    vapid_private_key=priv_key,
                    vapid_claims={'sub': claim_email},
                    ttl=3600,
                    headers={'Urgency': 'high'},
                )
            delivered += 1
        except WebPushException as exc:
            status = getattr(exc.response, 'status_code', None)
            if status in (404, 410):
                dead_sub_ids.append(sub.id)
            else:
                logger.warning('WebPush delivery error (status=%s): %s', status, exc)
        except Exception as exc:
            logger.warning('Unexpected WebPush error: %s', exc)

    if dead_sub_ids:
        PushSubscription.query.filter(PushSubscription.id.in_(dead_sub_ids)).delete(synchronize_session=False)
        db.session.commit()

    return delivered


def get_calendar_member_subscriptions(calendar_id: int) -> list[PushSubscription]:
    member_rows = UserCalendar.query.filter_by(calendar_id=calendar_id).all()
    user_ids = [m.user_id for m in member_rows]
    if not user_ids:
        return []
    return PushSubscription.query.filter(PushSubscription.user_id.in_(user_ids)).all()


def _already_dispatched(dispatch_key: str) -> bool:
    return ReminderDispatchLog.query.filter_by(dispatch_key=dispatch_key).first() is not None


def _record_dispatched(dispatch_key: str) -> bool:
    if _already_dispatched(dispatch_key):
        return False
    try:
        db.session.add(ReminderDispatchLog(dispatch_key=dispatch_key))
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


def dispatch_event_reminder_if_due(
    event: Event,
    occ_start_local: datetime,
    expected_reminder_minutes: int | None = None,
    app: Flask | None = None,
) -> int:
    if event.reminder_minutes is None or event.reminder_minutes < 0:
        return 0
    if expected_reminder_minutes is not None and event.reminder_minutes != expected_reminder_minutes:
        return 0

    # Verify occ_start_local is still valid for this event (not rescheduled away)
    if (event.recurrence or 'none') == 'none' and event.start_time != occ_start_local:
        return 0

    dispatch_key = make_event_dispatch_key(event.id, occ_start_local, event.reminder_minutes)
    if not _record_dispatched(dispatch_key):
        return 0

    subs = get_calendar_member_subscriptions(event.calendar_id)
    payload = build_event_push_payload(event, occ_start_local)
    return send_web_push_to_subscriptions(subs, payload, app=app)


def dispatch_note_reminder_if_due(note: SharedNote, expected_due_local: datetime | None = None, app: Flask | None = None) -> int:
    if note.completed or not note.due_at:
        return 0
    if expected_due_local is not None and note.due_at != expected_due_local:
        return 0

    dispatch_key = make_note_dispatch_key(note.id, note.due_at)
    if not _record_dispatched(dispatch_key):
        return 0

    subs = get_calendar_member_subscriptions(note.calendar_id)
    payload = build_note_push_payload(note)
    return send_web_push_to_subscriptions(subs, payload, app=app)


def _enqueue_vercel_reminder(payload: dict, delay_seconds: int, idempotency_key: str) -> bool:
    try:
        from vercel.queue import DuplicateIdempotencyKeyError
        from vercel.queue.sync import ALL_DEPLOYMENTS, send as queue_send

        clamped_delay = max(0, min(MAX_QUEUE_DELAY_SECONDS, int(delay_seconds)))
        retention = max(3600, min(7 * 86400, clamped_delay + 7200))
        queue_send(
            REMINDER_QUEUE_TOPIC,
            payload,
            idempotency_key=idempotency_key,
            delay=clamped_delay,
            retention=retention,
            deployment=ALL_DEPLOYMENTS,
        )
        return True
    except Exception as exc:
        if exc.__class__.__name__ == 'DuplicateIdempotencyKeyError':
            return True
        logger.warning('Failed to enqueue reminder on Vercel Queue: %s', exc)
        return False


def schedule_event_reminder(event: Event, app: Flask | None = None) -> None:
    """Schedule (or immediately dispatch if already inside alert window) an event's next reminder."""
    target_app = app or current_app._get_current_object()
    now_utc = utcnow_naive()
    nxt = next_event_occurrence(event, now_utc=now_utc)
    if not nxt:
        return

    occ_local, _occ_utc, trig_utc = nxt
    dispatch_key = make_event_dispatch_key(event.id, occ_local, event.reminder_minutes)
    if _already_dispatched(dispatch_key):
        return

    delay_seconds = int((trig_utc - now_utc).total_seconds())
    if delay_seconds <= 2:
        dispatch_event_reminder_if_due(event, occ_local, event.reminder_minutes, app=target_app)
        return

    if IS_VERCEL and not target_app.testing and delay_seconds <= MAX_QUEUE_DELAY_SECONDS:
        rev_stamp = int(event.updated_at.timestamp()) if event.updated_at else 0
        _enqueue_vercel_reminder(
            payload={
                'kind': 'event',
                'event_id': event.id,
                'occ_start': occ_local.strftime('%Y-%m-%dT%H:%M:%S'),
                'reminder_minutes': event.reminder_minutes,
                'dispatch_key': dispatch_key,
            },
            delay_seconds=delay_seconds,
            idempotency_key=f'{dispatch_key}-r{rev_stamp}',
        )


def schedule_note_reminder(note: SharedNote, app: Flask | None = None) -> None:
    """Schedule (or immediately dispatch if due) a timed SharedNote reminder."""
    if note.completed or not note.due_at:
        return

    target_app = app or current_app._get_current_object()
    now_utc = utcnow_naive()
    due_utc = local_to_utc_naive(note.due_at, note.tz_offset_minutes or 0)
    if due_utc < now_utc - timedelta(minutes=2):
        return

    dispatch_key = make_note_dispatch_key(note.id, note.due_at)
    if _already_dispatched(dispatch_key):
        return

    delay_seconds = int((due_utc - now_utc).total_seconds())
    if delay_seconds <= 2:
        dispatch_note_reminder_if_due(note, note.due_at, app=target_app)
        return

    if IS_VERCEL and not target_app.testing and delay_seconds <= MAX_QUEUE_DELAY_SECONDS:
        _enqueue_vercel_reminder(
            payload={
                'kind': 'note',
                'note_id': note.id,
                'due_at': note.due_at.strftime('%Y-%m-%dT%H:%M:%S'),
                'dispatch_key': dispatch_key,
            },
            delay_seconds=delay_seconds,
            idempotency_key=dispatch_key,
        )


def sweep_due_and_upcoming_reminders(app: Flask, enqueue_upcoming_on_vercel: bool = False) -> int:
    """
    Scan all active events and timed notes:
    - Immediately dispatch any reminder whose trigger_utc <= now_utc (and occurrence hasn't passed).
    - Optionally enqueue upcoming reminders within the next 48h onto Vercel Queues.
    """
    dispatched_total = 0
    now_utc = utcnow_naive()

    events = Event.query.filter(Event.reminder_minutes >= 0).all()
    for ev in events:
        nxt = next_event_occurrence(ev, now_utc=now_utc)
        if not nxt:
            continue
        occ_local, occ_utc, trig_utc = nxt
        if trig_utc <= now_utc <= occ_utc + timedelta(minutes=5):
            dispatched_total += dispatch_event_reminder_if_due(ev, occ_local, ev.reminder_minutes, app=app)
        elif enqueue_upcoming_on_vercel:
            delay_s = int((trig_utc - now_utc).total_seconds())
            if 0 < delay_s <= 48 * 3600:
                dkey = make_event_dispatch_key(ev.id, occ_local, ev.reminder_minutes)
                if not _already_dispatched(dkey):
                    _enqueue_vercel_reminder(
                        payload={
                            'kind': 'event',
                            'event_id': ev.id,
                            'occ_start': occ_local.strftime('%Y-%m-%dT%H:%M:%S'),
                            'reminder_minutes': ev.reminder_minutes,
                            'dispatch_key': dkey,
                        },
                        delay_seconds=delay_s,
                        idempotency_key=dkey,
                    )

    notes = SharedNote.query.filter(SharedNote.completed.is_(False), SharedNote.due_at.isnot(None)).all()
    for note in notes:
        due_utc = local_to_utc_naive(note.due_at, note.tz_offset_minutes or 0)
        if due_utc <= now_utc <= due_utc + timedelta(minutes=10):
            dispatched_total += dispatch_note_reminder_if_due(note, note.due_at, app=app)
        elif enqueue_upcoming_on_vercel:
            delay_s = int((due_utc - now_utc).total_seconds())
            if 0 < delay_s <= 48 * 3600:
                dkey = make_note_dispatch_key(note.id, note.due_at)
                if not _already_dispatched(dkey):
                    _enqueue_vercel_reminder(
                        payload={
                            'kind': 'note',
                            'note_id': note.id,
                            'due_at': note.due_at.strftime('%Y-%m-%dT%H:%M:%S'),
                            'dispatch_key': dkey,
                        },
                        delay_seconds=delay_s,
                        idempotency_key=dkey,
                    )

    return dispatched_total


def process_queue_message(payload: dict, app: Flask) -> int:
    """Process a single delayed reminder message or periodic schedule sweep from Vercel Queues."""
    from app.blob_sync import is_blob_sync_active, pull_latest_snapshot, push_latest_snapshot

    with app.app_context():
        blob_active = is_blob_sync_active(app)
        if blob_active:
            pull_latest_snapshot(app, db)

        sent = 0
        kind = payload.get('kind') if isinstance(payload, dict) else None

        if kind == 'event':
            ev = db.session.get(Event, int(payload['event_id']))
            if ev:
                occ_local = datetime.fromisoformat(payload['occ_start'])
                sent = dispatch_event_reminder_if_due(
                    ev,
                    occ_local,
                    expected_reminder_minutes=int(payload['reminder_minutes']),
                    app=app,
                )
                # If recurring, schedule the next occurrence if within 7 days!
                if (ev.recurrence or 'none') != 'none':
                    nxt = next_event_occurrence(ev, now_utc=utcnow_naive() + timedelta(minutes=3))
                    if nxt:
                        next_local, _next_utc, next_trig = nxt
                        next_delay = int((next_trig - utcnow_naive()).total_seconds())
                        if 2 < next_delay <= MAX_QUEUE_DELAY_SECONDS:
                            next_key = make_event_dispatch_key(ev.id, next_local, ev.reminder_minutes)
                            _enqueue_vercel_reminder(
                                payload={
                                    'kind': 'event',
                                    'event_id': ev.id,
                                    'occ_start': next_local.strftime('%Y-%m-%dT%H:%M:%S'),
                                    'reminder_minutes': ev.reminder_minutes,
                                    'dispatch_key': next_key,
                                },
                                delay_seconds=next_delay,
                                idempotency_key=next_key,
                            )
        elif kind == 'note':
            note = db.session.get(SharedNote, int(payload['note_id']))
            if note:
                due_local = datetime.fromisoformat(payload['due_at'])
                sent = dispatch_note_reminder_if_due(note, expected_due_local=due_local, app=app)
        else:
            # Periodic Vercel Schedule sweep message
            sent = sweep_due_and_upcoming_reminders(app, enqueue_upcoming_on_vercel=IS_VERCEL)

        if blob_active:
            push_latest_snapshot(app, db)

        return sent


def start_local_reminder_worker(app: Flask) -> None:
    """Background reminder dispatcher for localhost, Docker, and stateful Gunicorn servers."""
    global _local_worker_started
    if IS_VERCEL or app.testing:
        return
    with _local_worker_lock:
        if _local_worker_started:
            return
        _local_worker_started = True

    def _loop():
        while True:
            time.sleep(3)
            try:
                with app.app_context():
                    sweep_due_and_upcoming_reminders(app, enqueue_upcoming_on_vercel=False)
            except Exception as exc:
                logger.debug('Local reminder worker tick error: %s', exc)
            finally:
                try:
                    with app.app_context():
                        db.session.remove()
                except Exception:
                    pass

    t = threading.Thread(target=_loop, name='calindar-reminder-worker', daemon=True)
    t.start()
