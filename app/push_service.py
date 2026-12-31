"""
Exact-time Web Push reminder scheduling & delivery for mobile, tablet, and desktop PWAs.

Multi-layer delivery architecture:
1. Durable Vercel Queue (`calindar-reminders` -> `api/queue_reminders.py`) with exact-second
   `delay` up to 7 days ahead and explicit region resolution (`VERCEL_REGION` or `iad1`).
2. Warm Vercel Fluid Compute exact-second `threading.Timer` (`delay <= 265s`) so near-term
   1-minute / 5-minute reminders fire on the exact second even while the container stays warm.
3. Throttled request-time due-reminder sweep (`maybe_sweep_on_request`) + 6-hour Vercel
   Schedule sweep (`reminder-sweep`) + 3-second localhost daemon worker.
4. Strict `ReminderDispatchLog` idempotency so every reminder fires once and never duplicates.
"""

import calendar as pycalendar
import concurrent.futures
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlparse
from flask import Flask, current_app
from pywebpush import WebPushException, webpush
from config import IS_VERCEL
from app.models import (
    AlarmAck,
    Calendar,
    Event,
    PushSubscription,
    ReminderDispatchLog,
    ScheduledAlarmPush,
    SharedNote,
    UserCalendar,
    db,
    utcnow_naive,
)

logger = logging.getLogger(__name__)

REMINDER_QUEUE_TOPIC = 'calindar-reminders'
MAX_QUEUE_DELAY_SECONDS = 7 * 86400 - 60  # ~7 days max Vercel Queue delay
DEFAULT_QUEUE_REGION = 'iad1'
_VALID_REGION_RE = re.compile(r'^[a-z]{2,5}[0-9]{1,2}$')

# Rapid lock-screen alarm escalation offsets (in seconds) after T+0 burst:
# Fires every 12s for the first minute, then at +90s and +120s (8 distinct chimes/vibrations!)
ALARM_ESCALATION_OFFSETS_SECONDS = (12, 24, 36, 48, 60, 90, 120)

_local_worker_started = False
_local_worker_lock = threading.Lock()
_last_request_sweep_mono: float | None = None
_last_vercel_enqueue_mono: float | None = None
_request_sweep_lock = threading.Lock()
_active_fluid_timers: dict[str, threading.Timer] = {}
_fluid_timers_lock = threading.Lock()


def _resolve_queue_region() -> str:
    env_reg = (os.environ.get('VERCEL_REGION') or '').strip()
    if env_reg and _VALID_REGION_RE.fullmatch(env_reg):
        return env_reg
    return DEFAULT_QUEUE_REGION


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


def format_notification_tag(dispatch_key: str, burst_index: int | None = None) -> str:
    # CRITICAL for iOS & Android lock screens: each alarm burst MUST carry a distinct tag
    # (`-b1`, `-b2`, ...) so iOS WebKit & Android play a loud chime + vibration on EVERY burst
    # instead of silently updating an existing banner in place!
    if burst_index is not None and burst_index >= 1:
        return f'calindar-{dispatch_key}-b{burst_index}'
    return f'calindar-{dispatch_key}'


def make_alarm_ack_token(alarm_key: str, app: Flask | None = None) -> str:
    """Create an HMAC-SHA256 token so locked-screen Service Workers can Stop/Snooze without session cookie 401s."""
    target_app = app or current_app._get_current_object()
    secret = (target_app.config.get('SECRET_KEY') or 'calindar-fallback-secret').encode('utf-8')
    msg = f'alarm-ack:{alarm_key}'.encode('utf-8')
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:32]


def verify_alarm_ack_token(alarm_key: str, token: str, app: Flask | None = None) -> bool:
    if not alarm_key or not token:
        return False
    expected = make_alarm_ack_token(alarm_key, app=app)
    return hmac.compare_digest(expected, str(token).strip())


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


def build_event_push_payload(
    event: Event,
    occ_start_local: datetime,
    now_utc: datetime | None = None,
    *,
    burst_index: int = 1,
    total_bursts: int = 4,
    alarm_key_override: str | None = None,
) -> dict:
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
    alarm_key = alarm_key_override or dispatch_key
    is_alarm = bool(getattr(event, 'alarm_mode', True)) and (event.reminder_minutes is not None and event.reminder_minutes >= 0)

    if is_alarm:
        if burst_index > 1:
            title = f'⏰ RINGING ({burst_index}/{total_bursts}) · {event.title}'
        else:
            title = f'⏰ {event.title}'
    else:
        title = f'🔔 {event.title}'

    return {
        'title': title,
        'body': ' · '.join(parts),
        'tag': format_notification_tag(alarm_key, burst_index if is_alarm else None),
        'url': '/?alarm_ring=1' if is_alarm else '/',
        'event_id': event.id,
        'event_title': event.title,
        'dispatch_key': dispatch_key,
        'alarm_key': alarm_key,
        'ack_token': make_alarm_ack_token(alarm_key) if is_alarm else '',
        'alarm_mode': is_alarm,
        'burst_index': burst_index if is_alarm else 1,
        'total_bursts': total_bursts if is_alarm else 1,
        'kind': 'alarm_reminder' if is_alarm else 'event_reminder',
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

    def _deliver_one(sub_info: dict, sub_id: int, endpoint: str) -> tuple[bool, int | None]:
        host = urlparse(endpoint).netloc if endpoint else 'unknown'
        try:
            if sender is not None:
                sender(sub_info, encoded_data, priv_key, claim_email)
            else:
                resp = webpush(
                    subscription_info=sub_info,
                    data=encoded_data,
                    vapid_private_key=priv_key,
                    vapid_claims={'sub': claim_email},
                    ttl=3600,
                    timeout=6,
                    headers={
                        'Urgency': 'high',
                        'Content-Type': 'application/octet-stream',
                    },
                )
                print(
                    f'[calindar-push] webpush_sent host={host} status={getattr(resp, "status_code", 201)} '
                    f'tag={payload.get("tag")}',
                    flush=True,
                )
            return True, None
        except WebPushException as exc:
            status = getattr(exc.response, 'status_code', None)
            body_preview = (getattr(exc.response, 'text', '') or '')[:160]
            print(
                f'[calindar-push] webpush_failed host={host} status={status} detail={body_preview}',
                flush=True,
            )
            return False, (sub_id if status in (404, 410) else None)
        except Exception as exc:
            print(f'[calindar-push] webpush_unexpected_error host={host}: {exc}', flush=True)
            return False, None

    sub_snapshots = [(s.to_subscription_info(), s.id, s.endpoint) for s in subscriptions]
    if len(sub_snapshots) <= 1 or sender is not None:
        results = [_deliver_one(info, sid, ep) for info, sid, ep in sub_snapshots]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(sub_snapshots))) as pool:
            results = list(pool.map(lambda item: _deliver_one(*item), sub_snapshots))

    for ok, dead_id in results:
        if ok:
            delivered += 1
        if dead_id is not None:
            dead_sub_ids.append(dead_id)

    if dead_sub_ids:
        PushSubscription.query.filter(PushSubscription.id.in_(dead_sub_ids)).delete(synchronize_session=False)
        db.session.commit()

    return delivered


def run_parallel_side_effects(app: Flask, *tasks) -> None:
    """
    Execute post-commit network side effects (e.g. partner Web Push + Vercel Queue scheduling)
    concurrently so their latencies overlap instead of stacking sequentially, while still
    completing before serverless request teardown.
    """
    valid_tasks = [t for t in tasks if callable(t)]
    if not valid_tasks:
        return
    if app.testing or len(valid_tasks) == 1:
        for fn in valid_tasks:
            try:
                fn()
            except Exception as exc:
                logger.warning('Post-commit task warning: %s', exc)
        return

    def _wrapped(fn):
        with app.app_context():
            try:
                fn()
            except Exception as exc:
                logger.warning('Parallel post-commit task warning: %s', exc)
            finally:
                db.session.remove()

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(valid_tasks)) as pool:
        futures = [pool.submit(_wrapped, fn) for fn in valid_tasks]
        concurrent.futures.wait(futures, timeout=7.0)


def get_calendar_member_subscriptions(calendar_id: int, exclude_user_id: int | None = None) -> list[PushSubscription]:
    query = UserCalendar.query.filter_by(calendar_id=calendar_id)
    if exclude_user_id is not None:
        query = query.filter(UserCalendar.user_id != exclude_user_id)
    member_rows = query.all()
    user_ids = [m.user_id for m in member_rows]
    if not user_ids:
        return []
    return PushSubscription.query.filter(PushSubscription.user_id.in_(user_ids)).all()


def build_partner_event_added_payload(event: Event, actor_display_name: str) -> dict:
    cal = db.session.get(Calendar, event.calendar_id)
    cal_emoji = (cal.emoji if cal and cal.emoji else '💑').strip()
    cal_name = cal.name if cal else 'Shared Calendar'

    start_date_str = event.start_time.strftime('%b %d')
    end_date_str = event.end_time.strftime('%b %d')
    same_day = event.start_time.date() == event.end_time.date()

    if event.all_day:
        when_str = f'{start_date_str} · All day' if same_day else f'{start_date_str} – {end_date_str} · All day'
    elif same_day:
        when_str = f'{start_date_str}, {_format_local_clock(event.start_time)} – {_format_local_clock(event.end_time)}'
    else:
        when_str = (
            f'{start_date_str}, {_format_local_clock(event.start_time)} – '
            f'{end_date_str}, {_format_local_clock(event.end_time)}'
        )

    parts = [when_str, cal_name]
    if event.location:
        parts.append(f'📍 {event.location}')

    return {
        'title': f'{cal_emoji} {actor_display_name} added "{event.title}"',
        'body': ' · '.join(parts),
        'tag': f'calindar-partner-new-ev-{event.id}',
        'url': '/',
        'event_id': event.id,
        'kind': 'partner_event_created',
    }


def notify_partners_event_added(event: Event, actor_id: int, actor_display_name: str, app: Flask | None = None) -> int:
    """Send an instant Web Push notification to all other members of the shared calendar when an event is added."""
    partner_subs = get_calendar_member_subscriptions(event.calendar_id, exclude_user_id=actor_id)
    if not partner_subs:
        return 0
    payload = build_partner_event_added_payload(event, actor_display_name)
    return send_web_push_to_subscriptions(partner_subs, payload, app=app)


def notify_partners_activity(
    calendar_id: int,
    actor_id: int,
    title: str,
    body: str,
    tag: str,
    kind: str = 'partner_activity',
    extra: dict | None = None,
    app: Flask | None = None,
) -> int:
    """Send an instant Web Push notification to partner devices on shared calendar updates."""
    partner_subs = get_calendar_member_subscriptions(calendar_id, exclude_user_id=actor_id)
    if not partner_subs:
        return 0
    payload = {
        'title': title,
        'body': body,
        'tag': tag,
        'url': '/',
        'kind': kind,
        **(extra or {}),
    }
    return send_web_push_to_subscriptions(partner_subs, payload, app=app)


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


def acknowledge_alarm_for_user(user_id: int, alarm_key: str, action: str = 'stop') -> None:
    """Record a user's Stop or Snooze acknowledgment and cancel any pending user-specific bursts."""
    clean_key = (alarm_key or '').strip()[:180]
    if not clean_key:
        return
    existing = AlarmAck.query.filter_by(user_id=user_id, alarm_key=clean_key).first()
    if existing:
        existing.action = action[:24]
        existing.created_at = utcnow_naive()
    else:
        db.session.add(AlarmAck(user_id=user_id, alarm_key=clean_key, action=action[:24]))

    # Mark any pending single-user ScheduledAlarmPush jobs for this (user_id, alarm_key) as dispatched
    ScheduledAlarmPush.query.filter_by(
        user_id=user_id,
        alarm_key=clean_key,
        dispatched=False,
    ).update({'dispatched': True}, synchronize_session=False)
    db.session.commit()


def cancel_pending_event_alarm_bursts(event_id: int) -> None:
    """Cancel undispatched follow-up alarm bursts when an event is rescheduled, muted, or deleted."""
    ScheduledAlarmPush.query.filter_by(
        event_id=event_id,
        dispatched=False,
    ).update({'dispatched': True}, synchronize_session=False)


def _acked_user_ids_for_alarm(alarm_key: str) -> set[int]:
    if not alarm_key:
        return set()
    rows = AlarmAck.query.filter_by(alarm_key=alarm_key).all()
    return {r.user_id for r in rows}


def schedule_alarm_push_sequence(
    *,
    alarm_key: str,
    offsets_seconds: tuple[int, ...] | list[int],
    base_title: str,
    body: str,
    user_id: int | None = None,
    calendar_id: int | None = None,
    event_id: int | None = None,
    start_burst_index: int = 1,
    total_bursts: int | None = None,
    app: Flask | None = None,
) -> list[ScheduledAlarmPush]:
    """
    Persist and schedule one or more delayed alarm push bursts (for event escalation, Snooze, or 5s phone test).
    Works seamlessly on both localhost (via 1-second worker sweep) and Vercel (via Queue + Fluid timer).
    """
    target_app = app or current_app._get_current_object()
    now_utc = utcnow_naive()
    computed_total = total_bursts or (start_burst_index + len(offsets_seconds) - 1)
    created_jobs: list[ScheduledAlarmPush] = []

    clean_base = re.sub(r'^⏰\s*(RINGING\s*\(\d+/\d+\)\s*·\s*)?', '', (base_title or 'Calindar Alarm')).strip()

    for idx, off_sec in enumerate(offsets_seconds):
        b_num = start_burst_index + idx
        delay_s = max(1, int(off_sec))
        fire_utc = now_utc + timedelta(seconds=delay_s)
        j_key = f'{alarm_key}-b{b_num}'
        if ScheduledAlarmPush.query.filter_by(job_key=j_key).first() is not None:
            continue

        burst_title = (
            f'⏰ {clean_base}'
            if b_num == 1
            else f'⏰ RINGING ({b_num}/{computed_total}) · {clean_base}'
        )
        job = ScheduledAlarmPush(
            job_key=j_key,
            alarm_key=alarm_key[:180],
            user_id=user_id,
            calendar_id=calendar_id,
            event_id=event_id,
            burst_index=b_num,
            total_bursts=computed_total,
            title=burst_title[:220],
            body=(body or 'Tap to open or stop alarm')[:360],
            fire_at_utc=fire_utc,
            dispatched=False,
        )
        db.session.add(job)
        created_jobs.append((job, delay_s))

    if not created_jobs:
        return []

    db.session.commit()
    from app.blob_sync import flush_blob_snapshot_now, mark_blob_snapshot_dirty
    from flask import has_request_context
    mark_blob_snapshot_dirty()

    job_snapshots = [
        (
            {
                'kind': 'alarm_job',
                'job_id': job.id,
                'job_key': job.job_key,
                'alarm_key': job.alarm_key,
                'user_id': job.user_id,
                'calendar_id': job.calendar_id,
                'event_id': job.event_id,
                'burst_index': job.burst_index,
                'total_bursts': job.total_bursts,
                'title': job.title,
                'body': job.body,
            },
            delay_s,
            job.job_key,
        )
        for job, delay_s in created_jobs
    ]
    job_objects = [j for j, _ in created_jobs]

    if IS_VERCEL and not target_app.testing:
        if has_request_context():
            flush_blob_snapshot_now(target_app, db)
        for q_payload, delay_s, j_key in job_snapshots:
            _arm_fluid_inprocess_timer(q_payload, delay_s, j_key, target_app)
            if delay_s <= MAX_QUEUE_DELAY_SECONDS:
                _enqueue_vercel_reminder(
                    payload=q_payload,
                    delay_seconds=delay_s,
                    idempotency_key=j_key,
                )

    return job_objects


def dispatch_scheduled_alarm_job(job: ScheduledAlarmPush, app: Flask | None = None) -> int:
    """Execute a single due `ScheduledAlarmPush` burst if the target user(s) have not stopped/snoozed it."""
    if job.dispatched:
        return 0

    # If tied to an event, verify the event still exists and still has alarm_mode + reminders active
    ev_title = ''
    if job.event_id is not None:
        ev = db.session.get(Event, job.event_id)
        if not ev or not ev.alarm_mode or ev.reminder_minutes is None or ev.reminder_minutes < 0:
            job.dispatched = True
            db.session.commit()
            return 0
        ev_title = ev.title

    acked_users = _acked_user_ids_for_alarm(job.alarm_key)

    if job.user_id is not None:
        if job.user_id in acked_users:
            job.dispatched = True
            db.session.commit()
            return 0
        subs = PushSubscription.query.filter_by(user_id=job.user_id).all()
    elif job.calendar_id is not None:
        all_subs = get_calendar_member_subscriptions(job.calendar_id)
        subs = [s for s in all_subs if s.user_id not in acked_users]
    else:
        subs = []

    job.dispatched = True
    db.session.commit()

    if not subs:
        return 0

    clean_event_title = ev_title or re.sub(r'^⏰\s*(RINGING\s*\(\d+/\d+\)\s*·\s*)?', '', job.title).strip()
    payload = {
        'title': job.title,
        'body': job.body,
        'tag': format_notification_tag(job.alarm_key, job.burst_index),
        'url': '/?alarm_ring=1',
        'event_id': job.event_id,
        'event_title': clean_event_title,
        'dispatch_key': job.alarm_key,
        'alarm_key': job.alarm_key,
        'ack_token': make_alarm_ack_token(job.alarm_key, app=app),
        'alarm_mode': True,
        'burst_index': job.burst_index,
        'total_bursts': job.total_bursts,
        'kind': 'alarm_reminder',
    }
    return send_web_push_to_subscriptions(subs, payload, app=app)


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

    if (event.recurrence or 'none') == 'none' and event.start_time != occ_start_local:
        return 0

    subs = get_calendar_member_subscriptions(event.calendar_id)
    if not subs:
        # Don't burn the dispatch key if no device has subscribed yet, so subscribing right after still alerts
        return 0

    dispatch_key = make_event_dispatch_key(event.id, occ_start_local, event.reminder_minutes)
    acked_users = _acked_user_ids_for_alarm(dispatch_key)
    subs = [s for s in subs if s.user_id not in acked_users]
    if not subs:
        _record_dispatched(dispatch_key)
        return 0
    if not _record_dispatched(dispatch_key):
        return 0
    from app.blob_sync import mark_blob_snapshot_dirty
    mark_blob_snapshot_dirty()

    total_bursts = 1 + len(ALARM_ESCALATION_OFFSETS_SECONDS) if getattr(event, 'alarm_mode', True) else 1
    payload = build_event_push_payload(
        event,
        occ_start_local,
        burst_index=1,
        total_bursts=total_bursts,
    )
    delivered = send_web_push_to_subscriptions(subs, payload, app=app)

    # Arm follow-up lock-screen alarm escalation bursts (+1m, +2m, +4m) until user taps Stop or Snooze!
    if delivered > 0 and getattr(event, 'alarm_mode', True):
        schedule_alarm_push_sequence(
            alarm_key=dispatch_key,
            offsets_seconds=ALARM_ESCALATION_OFFSETS_SECONDS,
            base_title=event.title,
            body=payload['body'],
            calendar_id=event.calendar_id,
            event_id=event.id,
            start_burst_index=2,
            total_bursts=total_bursts,
            app=app,
        )

    return delivered


def dispatch_note_reminder_if_due(note: SharedNote, expected_due_local: datetime | None = None, app: Flask | None = None) -> int:
    if note.completed or not note.due_at:
        return 0
    if expected_due_local is not None and note.due_at != expected_due_local:
        return 0

    subs = get_calendar_member_subscriptions(note.calendar_id)
    if not subs:
        return 0

    dispatch_key = make_note_dispatch_key(note.id, note.due_at)
    if not _record_dispatched(dispatch_key):
        return 0

    payload = build_note_push_payload(note)
    return send_web_push_to_subscriptions(subs, payload, app=app)


def _enqueue_vercel_reminder(payload: dict, delay_seconds: int, idempotency_key: str) -> bool:
    try:
        from vercel.queue.sync import ALL_DEPLOYMENTS, QueueClient

        region = _resolve_queue_region()
        clamped_delay = max(0, min(MAX_QUEUE_DELAY_SECONDS, int(delay_seconds)))
        retention = max(3600, min(7 * 86400, clamped_delay + 7200))
        client = QueueClient(region=region, deployment=ALL_DEPLOYMENTS)
        msg_id = client.send(
            REMINDER_QUEUE_TOPIC,
            payload,
            idempotency_key=idempotency_key,
            delay=clamped_delay,
            retention=retention,
            deployment=ALL_DEPLOYMENTS,
        )
        print(
            f'[calindar-push] queue_send_ok region={region} delay={clamped_delay}s '
            f'key={idempotency_key} msg_id={msg_id}',
            flush=True,
        )
        return True
    except Exception as exc:
        if exc.__class__.__name__ == 'DuplicateIdempotencyKeyError':
            return True
        print(f'[calindar-push] queue_send_error key={idempotency_key}: {exc}', flush=True)
        return False


def _arm_fluid_inprocess_timer(payload: dict, delay_seconds: int, dispatch_key: str, app: Flask) -> None:
    """Arm an exact-second in-process timer for near-term reminders (<= 265s) on warm Fluid Compute instances."""
    if not IS_VERCEL or app.testing or delay_seconds > 265:
        return

    def _fire():
        with _fluid_timers_lock:
            _active_fluid_timers.pop(dispatch_key, None)
        try:
            process_queue_message(payload, app)
        except Exception as exc:
            print(f'[calindar-push] fluid_timer_error key={dispatch_key}: {exc}', flush=True)

    with _fluid_timers_lock:
        old = _active_fluid_timers.pop(dispatch_key, None)
        if old:
            old.cancel()
        timer = threading.Timer(max(0.5, float(delay_seconds)), _fire)
        timer.daemon = True
        _active_fluid_timers[dispatch_key] = timer
        timer.start()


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
        msg_payload = {
            'kind': 'event',
            'event_id': event.id,
            'occ_start': occ_local.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': event.reminder_minutes,
            'dispatch_key': dispatch_key,
        }
        _arm_fluid_inprocess_timer(msg_payload, delay_seconds, dispatch_key, target_app)
        _enqueue_vercel_reminder(
            payload=msg_payload,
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
        msg_payload = {
            'kind': 'note',
            'note_id': note.id,
            'due_at': note.due_at.strftime('%Y-%m-%dT%H:%M:%S'),
            'dispatch_key': dispatch_key,
        }
        _arm_fluid_inprocess_timer(msg_payload, delay_seconds, dispatch_key, target_app)
        _enqueue_vercel_reminder(
            payload=msg_payload,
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
            if 0 < delay_s <= MAX_QUEUE_DELAY_SECONDS:
                dkey = make_event_dispatch_key(ev.id, occ_local, ev.reminder_minutes)
                if not _already_dispatched(dkey):
                    rev_stamp = int(ev.updated_at.timestamp()) if ev.updated_at else 0
                    _enqueue_vercel_reminder(
                        payload={
                            'kind': 'event',
                            'event_id': ev.id,
                            'occ_start': occ_local.strftime('%Y-%m-%dT%H:%M:%S'),
                            'reminder_minutes': ev.reminder_minutes,
                            'dispatch_key': dkey,
                        },
                        delay_seconds=delay_s,
                        idempotency_key=f'{dkey}-r{rev_stamp}',
                    )

    notes = SharedNote.query.filter(SharedNote.completed.is_(False), SharedNote.due_at.isnot(None)).all()
    for note in notes:
        due_utc = local_to_utc_naive(note.due_at, note.tz_offset_minutes or 0)
        if due_utc <= now_utc <= due_utc + timedelta(minutes=10):
            dispatched_total += dispatch_note_reminder_if_due(note, note.due_at, app=app)
        elif enqueue_upcoming_on_vercel:
            delay_s = int((due_utc - now_utc).total_seconds())
            if 0 < delay_s <= MAX_QUEUE_DELAY_SECONDS:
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

    # Dispatch any due follow-up Alarm Mode bursts, Snooze wakeups, or 5-second phone test alarms
    due_alarm_jobs = (
        ScheduledAlarmPush.query.filter(
            ScheduledAlarmPush.dispatched.is_(False),
            ScheduledAlarmPush.fire_at_utc <= now_utc,
        )
        .order_by(ScheduledAlarmPush.fire_at_utc.asc())
        .limit(50)
        .all()
    )
    for job in due_alarm_jobs:
        if now_utc <= job.fire_at_utc + timedelta(minutes=15):
            dispatched_total += dispatch_scheduled_alarm_job(job, app=app)
        else:
            job.dispatched = True
            db.session.commit()

    return dispatched_total


def maybe_sweep_on_request(app: Flask) -> int:
    """
    Throttled (<1x per 8s per container) due-reminder check on workspace requests,
    plus periodic idempotent Vercel Queue re-arming (1x per 10 min per container)
    so pre-existing production events (including shifts imported >7 days ahead) are always armed!
    """
    global _last_request_sweep_mono, _last_vercel_enqueue_mono
    if app.testing:
        return 0
    now_m = time.monotonic()
    should_enqueue = False
    with _request_sweep_lock:
        if _last_request_sweep_mono is not None and (now_m - _last_request_sweep_mono < 8.0):
            return 0
        _last_request_sweep_mono = now_m
        if IS_VERCEL and (_last_vercel_enqueue_mono is None or (now_m - _last_vercel_enqueue_mono >= 600.0)):
            _last_vercel_enqueue_mono = now_m
            should_enqueue = True
    try:
        sent = sweep_due_and_upcoming_reminders(app, enqueue_upcoming_on_vercel=should_enqueue)
        if sent > 0:
            from app.blob_sync import is_blob_sync_active, push_latest_snapshot
            if is_blob_sync_active(app):
                push_latest_snapshot(app, db)
        return sent
    except Exception as exc:
        logger.debug('Request reminder sweep error: %s', exc)
        return 0


def process_queue_message(payload: dict, app: Flask) -> int:
    """Process a single delayed reminder message or periodic schedule sweep from Vercel Queues."""
    from app.blob_sync import is_blob_sync_active, pull_latest_snapshot, push_latest_snapshot

    with app.app_context():
        blob_active = is_blob_sync_active(app)
        if blob_active:
            pull_latest_snapshot(app, db)

        sent = 0
        kind = payload.get('kind') if isinstance(payload, dict) else None
        print(f'[calindar-push] processing_message kind={kind} payload={payload}', flush=True)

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
        elif kind == 'alarm_job':
            job = None
            if payload.get('job_id') is not None:
                job = db.session.get(ScheduledAlarmPush, int(payload['job_id']))
            if job is None and payload.get('job_key'):
                job = ScheduledAlarmPush.query.filter_by(job_key=str(payload['job_key'])).first()
            if job is None and payload.get('alarm_key') and payload.get('job_key'):
                # Cross-container cold-start resilience: reconstruct transient job if Blob snapshot was in flight
                job = ScheduledAlarmPush(
                    job_key=str(payload['job_key'])[:190],
                    alarm_key=str(payload['alarm_key'])[:180],
                    user_id=payload.get('user_id'),
                    calendar_id=payload.get('calendar_id'),
                    event_id=payload.get('event_id'),
                    burst_index=int(payload.get('burst_index') or 2),
                    total_bursts=int(payload.get('total_bursts') or 8),
                    title=str(payload.get('title') or '⏰ Calindar Alarm')[:220],
                    body=str(payload.get('body') or 'Tap to open or stop alarm')[:360],
                    fire_at_utc=utcnow_naive(),
                    dispatched=False,
                )
                db.session.add(job)
                db.session.commit()
            if job and not job.dispatched:
                if _record_dispatched(f'ajob-{job.job_key}'):
                    sent = dispatch_scheduled_alarm_job(job, app=app)
                else:
                    job.dispatched = True
                    db.session.commit()
        else:
            sent = sweep_due_and_upcoming_reminders(app, enqueue_upcoming_on_vercel=IS_VERCEL)

        if blob_active and sent > 0:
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
            time.sleep(1.0)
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
