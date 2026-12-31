from datetime import datetime, timedelta
from flask import current_app, g, jsonify, request
from app import socketio
from app.blob_sync import flush_blob_snapshot_now
from app.models import (
    Calendar,
    Event,
    SharedNote,
    User,
    UserCalendar,
    VALID_CATEGORIES,
    VALID_RECURRENCES,
    db,
    utcnow_naive,
)
from app.push_service import (
    cancel_pending_event_alarm_bursts,
    local_to_utc_naive,
    notify_partners_activity,
    notify_partners_event_added,
    run_parallel_side_effects,
    schedule_event_reminder,
    schedule_note_reminder,
)
from . import api_bp
from .auth_utils import login_required, parse_local_datetime, require_calendar_access


def _user_calendar_ids(user_id: int) -> list[int]:
    rows = UserCalendar.query.filter_by(user_id=user_id).all()
    return [r.calendar_id for r in rows]


def _clamp_tz_offset(raw_val) -> int:
    try:
        return max(-840, min(840, int(raw_val or 0)))
    except (TypeError, ValueError):
        return 0


def _validate_event_chronology(
    *,
    start_time: datetime,
    end_time: datetime,
    all_day: bool,
    recurrence: str,
    recurrence_until: datetime | None,
    reminder_minutes: int,
    tz_offset_minutes: int,
    enforce_future_start: bool,
) -> tuple[str | None, int]:
    """
    Validate chronological integrity of an event.
    Returns `(error_message, resolved_reminder_minutes)`.
    """
    now_utc = utcnow_naive()
    now_local = now_utc - timedelta(minutes=tz_offset_minutes)

    if start_time.year < 2000 or end_time.year > now_utc.year + 50:
        return 'Event date must be within a valid 50-year scheduling window', reminder_minutes

    if all_day:
        if end_time < start_time:
            return 'End date must be on or after start date', reminder_minutes
        if enforce_future_start and start_time.date() < now_local.date():
            return 'Events cannot be scheduled on a past date — please choose today or a future date', reminder_minutes
        # If an all-day event is scheduled for today (non-recurring), midnight today has already passed
        if (
            recurrence == 'none'
            and reminder_minutes >= 0
            and start_time.date() == now_local.date()
        ):
            start_utc = local_to_utc_naive(start_time, tz_offset_minutes)
            if start_utc - timedelta(minutes=reminder_minutes) < now_utc - timedelta(seconds=30):
                reminder_minutes = -1
    else:
        if end_time <= start_time:
            return 'End time must be after start time', reminder_minutes
        start_utc = local_to_utc_naive(start_time, tz_offset_minutes)
        if enforce_future_start and start_utc < now_utc - timedelta(seconds=5):
            return 'Events can only be scheduled in the future — please choose a future start date and time', reminder_minutes
        if (
            enforce_future_start
            and recurrence == 'none'
            and reminder_minutes > 0
            and (start_utc - timedelta(minutes=reminder_minutes)) < now_utc - timedelta(seconds=30)
        ):
            return (
                'Selected Reminder Alert time has already passed for this start time — '
                'choose a shorter reminder or a later start time',
                reminder_minutes,
            )

    if recurrence != 'none' and recurrence_until is not None:
        if recurrence_until < start_time:
            return 'Repeat-until date must be on or after the event start date', reminder_minutes
        until_utc = local_to_utc_naive(recurrence_until, tz_offset_minutes)
        if until_utc < now_utc:
            return 'Repeat-until date must be in the future', reminder_minutes

    return None, reminder_minutes


@api_bp.route('/events', methods=['GET'])
@login_required
def list_events():
    user: User = g.current_user
    calendar_id_param = request.args.get('calendar_id')

    if calendar_id_param and calendar_id_param != 'all':
        try:
            cal_id = int(calendar_id_param)
        except ValueError:
            return jsonify({'error': 'Invalid calendar_id'}), 400
        _, _, err = require_calendar_access(cal_id, user.id)
        if err:
            return err
        target_ids = [cal_id]
    else:
        target_ids = _user_calendar_ids(user.id)

    if not target_ids:
        return jsonify([]), 200

    events = (
        Event.query.filter(Event.calendar_id.in_(target_ids))
        .order_by(Event.start_time.asc())
        .all()
    )
    return jsonify([e.to_dict() for e in events]), 200


@api_bp.route('/calendars/<int:calendar_id>/events', methods=['GET'])
@login_required
def get_calendar_events(calendar_id: int):
    user: User = g.current_user
    _, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    events = (
        Event.query.filter_by(calendar_id=calendar_id)
        .order_by(Event.start_time.asc())
        .all()
    )
    return jsonify([e.to_dict() for e in events]), 200


@api_bp.route('/events/<int:event_id>', methods=['GET'])
@login_required
def get_event(event_id: int):
    user: User = g.current_user
    event = db.session.get(Event, event_id)
    if not event:
        return jsonify({'error': 'Event not found'}), 404
    _, _, err = require_calendar_access(event.calendar_id, user.id)
    if err:
        return err
    return jsonify(event.to_dict()), 200


@api_bp.route('/events', methods=['POST'])
@login_required
def create_event():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}

    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Event title is required'}), 400

    try:
        calendar_id = int(data.get('calendar_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Valid calendar_id is required'}), 400

    _, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    try:
        start_time = parse_local_datetime(data.get('start_time'))
        end_time = parse_local_datetime(data.get('end_time'))
    except ValueError:
        return jsonify({'error': 'Invalid start or end date/time'}), 400

    all_day = bool(data.get('all_day', False))
    if all_day:
        start_time = start_time.replace(hour=0, minute=0, second=0, microsecond=0)
        end_time = end_time.replace(hour=23, minute=59, second=59, microsecond=0)

    category = (data.get('category') or 'together').strip().lower()
    if category not in VALID_CATEGORIES:
        category = 'together'

    recurrence = (data.get('recurrence') or 'none').strip().lower()
    if recurrence not in VALID_RECURRENCES:
        recurrence = 'none'

    recurrence_until = None
    if recurrence != 'none' and data.get('recurrence_until'):
        try:
            recurrence_until = parse_local_datetime(data.get('recurrence_until')).replace(
                hour=23, minute=59, second=59, microsecond=0
            )
        except ValueError:
            return jsonify({'error': 'Invalid repeat-until date'}), 400

    try:
        reminder_minutes = max(-1, int(data.get('reminder_minutes', 15)))
    except (TypeError, ValueError):
        reminder_minutes = 15

    alarm_mode = bool(data.get('alarm_mode', True)) if reminder_minutes >= 0 else False
    tz_offset_minutes = _clamp_tz_offset(data.get('tz_offset_minutes', 0))

    chron_err, reminder_minutes = _validate_event_chronology(
        start_time=start_time,
        end_time=end_time,
        all_day=all_day,
        recurrence=recurrence,
        recurrence_until=recurrence_until,
        reminder_minutes=reminder_minutes,
        tz_offset_minutes=tz_offset_minutes,
        enforce_future_start=True,
    )
    if chron_err:
        return jsonify({'error': chron_err}), 400

    # Rapid double-click / network-retry deduplication shield (works across serverless instances!)
    recent_cutoff = utcnow_naive() - timedelta(seconds=30)
    duplicate_recent = (
        Event.query.filter(
            Event.calendar_id == calendar_id,
            Event.created_by_id == user.id,
            Event.title == title[:200],
            Event.start_time == start_time,
            Event.end_time == end_time,
            Event.created_at >= recent_cutoff,
        )
        .order_by(Event.id.desc())
        .first()
    )
    if duplicate_recent is not None:
        return jsonify({**duplicate_recent.to_dict(), 'deduplicated': True}), 200

    event = Event(
        calendar_id=calendar_id,
        created_by_id=user.id,
        title=title[:200],
        description=(data.get('description') or '').strip(),
        location=(data.get('location') or '').strip()[:200],
        category=category,
        start_time=start_time,
        end_time=end_time,
        all_day=all_day,
        recurrence=recurrence,
        recurrence_until=recurrence_until,
        reminder_minutes=reminder_minutes,
        alarm_mode=(alarm_mode if reminder_minutes >= 0 else False),
        tz_offset_minutes=tz_offset_minutes,
    )
    db.session.add(event)
    db.session.commit()

    payload = event.to_dict()
    ev_id = event.id
    app_obj = current_app._get_current_object()
    actor_id = user.id
    actor_name = user.display_name
    flush_blob_snapshot_now(app_obj, db)

    def _push_partner():
        ev_ref = db.session.get(Event, ev_id)
        if ev_ref:
            notify_partners_event_added(ev_ref, actor_id=actor_id, actor_display_name=actor_name, app=app_obj)

    def _arm_reminder():
        ev_ref = db.session.get(Event, ev_id)
        if ev_ref:
            schedule_event_reminder(ev_ref, app=app_obj)

    run_parallel_side_effects(app_obj, _push_partner, _arm_reminder)

    socketio.emit(
        'event_created',
        {'event': payload, 'actor_id': user.id, 'actor_name': user.display_name},
        room=f'calendar_{calendar_id}',
    )
    return jsonify(payload), 201


@api_bp.route('/events/<int:event_id>', methods=['PUT', 'PATCH'])
@login_required
def update_event(event_id: int):
    user: User = g.current_user
    event = db.session.get(Event, event_id)
    if not event:
        return jsonify({'error': 'Event not found'}), 404

    old_calendar_id = event.calendar_id
    original_start_time = event.start_time
    original_all_day = event.all_day
    _, _, err = require_calendar_access(old_calendar_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}

    if 'calendar_id' in data and data['calendar_id'] is not None:
        try:
            new_cal_id = int(data['calendar_id'])
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid calendar_id'}), 400
        if new_cal_id != old_calendar_id:
            _, _, new_err = require_calendar_access(new_cal_id, user.id)
            if new_err:
                return new_err
            event.calendar_id = new_cal_id

    if 'title' in data:
        title = (data.get('title') or '').strip()
        if not title:
            return jsonify({'error': 'Event title cannot be empty'}), 400
        event.title = title[:200]

    if 'description' in data:
        event.description = (data.get('description') or '').strip()

    if 'location' in data:
        event.location = (data.get('location') or '').strip()[:200]

    if 'category' in data:
        cat = (data.get('category') or '').strip().lower()
        if cat in VALID_CATEGORIES:
            event.category = cat

    if 'all_day' in data:
        event.all_day = bool(data['all_day'])

    try:
        if 'start_time' in data:
            event.start_time = parse_local_datetime(data['start_time'])
        if 'end_time' in data:
            event.end_time = parse_local_datetime(data['end_time'])
    except ValueError:
        return jsonify({'error': 'Invalid start or end date/time'}), 400

    if event.all_day:
        event.start_time = event.start_time.replace(hour=0, minute=0, second=0, microsecond=0)
        event.end_time = event.end_time.replace(hour=23, minute=59, second=59, microsecond=0)

    if 'recurrence' in data:
        rec = (data.get('recurrence') or 'none').strip().lower()
        if rec in VALID_RECURRENCES:
            event.recurrence = rec

    if 'recurrence_until' in data:
        raw_until = data.get('recurrence_until')
        if raw_until and event.recurrence != 'none':
            try:
                event.recurrence_until = parse_local_datetime(raw_until).replace(
                    hour=23, minute=59, second=59, microsecond=0
                )
            except ValueError:
                return jsonify({'error': 'Invalid repeat-until date'}), 400
        else:
            event.recurrence_until = None
    elif event.recurrence == 'none':
        event.recurrence_until = None

    if 'reminder_minutes' in data:
        try:
            event.reminder_minutes = max(-1, int(data['reminder_minutes']))
        except (TypeError, ValueError):
            pass

    if 'alarm_mode' in data:
        event.alarm_mode = bool(data['alarm_mode'])
    if event.reminder_minutes < 0:
        event.alarm_mode = False

    if 'tz_offset_minutes' in data:
        event.tz_offset_minutes = _clamp_tz_offset(data['tz_offset_minutes'])

    start_was_changed = (
        event.start_time != original_start_time
        or event.all_day != original_all_day
    )
    chron_err, resolved_rem = _validate_event_chronology(
        start_time=event.start_time,
        end_time=event.end_time,
        all_day=event.all_day,
        recurrence=event.recurrence or 'none',
        recurrence_until=event.recurrence_until,
        reminder_minutes=event.reminder_minutes,
        tz_offset_minutes=event.tz_offset_minutes or 0,
        enforce_future_start=start_was_changed,
    )
    if chron_err:
        db.session.rollback()
        return jsonify({'error': chron_err}), 400
    event.reminder_minutes = resolved_rem
    if event.reminder_minutes < 0:
        event.alarm_mode = False

    cancel_pending_event_alarm_bursts(event.id)
    event.updated_at = utcnow_naive()
    db.session.commit()

    cal = db.session.get(Calendar, event.calendar_id)
    cal_emoji = cal.emoji if cal and cal.emoji else '🗓️'
    cal_name = cal.name if cal else 'Shared Calendar'
    when_label = (
        f'{event.start_time.strftime("%b %d")} · All day'
        if event.all_day
        else f'{event.start_time.strftime("%b %d, %I:%M %p").lstrip("0")}'
    )
    payload = event.to_dict()
    ev_id = event.id
    ev_cal_id = event.calendar_id
    ev_title = event.title
    actor_id = user.id
    actor_name = user.display_name
    app_obj = current_app._get_current_object()
    flush_blob_snapshot_now(app_obj, db)

    def _arm_upd_reminder():
        ev_ref = db.session.get(Event, ev_id)
        if ev_ref:
            schedule_event_reminder(ev_ref, app=app_obj)

    def _push_upd_partner():
        notify_partners_activity(
            calendar_id=ev_cal_id,
            actor_id=actor_id,
            title=f'{cal_emoji} {actor_name} updated "{ev_title}"',
            body=f'{when_label} · {cal_name}',
            tag=f'calindar-partner-upd-ev-{ev_id}',
            kind='partner_event_updated',
            extra={'event_id': ev_id},
            app=app_obj,
        )

    run_parallel_side_effects(app_obj, _arm_upd_reminder, _push_upd_partner)
    if old_calendar_id != event.calendar_id:
        socketio.emit(
            'event_deleted',
            {'event_id': event.id, 'calendar_id': old_calendar_id, 'actor_id': user.id},
            room=f'calendar_{old_calendar_id}',
        )
        socketio.emit(
            'event_created',
            {'event': payload, 'actor_id': user.id, 'actor_name': user.display_name},
            room=f'calendar_{event.calendar_id}',
        )
    else:
        socketio.emit(
            'event_updated',
            {'event': payload, 'actor_id': user.id, 'actor_name': user.display_name},
            room=f'calendar_{event.calendar_id}',
        )

    return jsonify(payload), 200


@api_bp.route('/events/<int:event_id>', methods=['DELETE'])
@login_required
def delete_event(event_id: int):
    user: User = g.current_user
    event = db.session.get(Event, event_id)
    if not event:
        return jsonify({'error': 'Event not found'}), 404

    cal_id = event.calendar_id
    title = event.title
    cal, _, err = require_calendar_access(cal_id, user.id)
    if err:
        return err

    cal_emoji = cal.emoji if cal and cal.emoji else '🗓️'
    cal_name = cal.name if cal else 'Shared Calendar'

    cancel_pending_event_alarm_bursts(event_id)
    db.session.delete(event)
    db.session.commit()
    flush_blob_snapshot_now(current_app._get_current_object(), db)

    notify_partners_activity(
        calendar_id=cal_id,
        actor_id=user.id,
        title=f'{cal_emoji} {user.display_name} removed "{title}"',
        body=f'Removed from {cal_name}',
        tag=f'calindar-partner-del-ev-{event_id}',
        kind='partner_event_deleted',
        extra={'event_id': event_id},
    )

    socketio.emit(
        'event_deleted',
        {
            'event_id': event_id,
            'calendar_id': cal_id,
            'title': title,
            'actor_id': user.id,
            'actor_name': user.display_name,
        },
        room=f'calendar_{cal_id}',
    )
    return jsonify({'message': 'Event deleted'}), 200


# =====================================================================
# Shared Quick Reminders / Partner Checklist Notes
# =====================================================================

@api_bp.route('/notes', methods=['GET'])
@login_required
def list_notes():
    user: User = g.current_user
    calendar_id_param = request.args.get('calendar_id')

    if calendar_id_param and calendar_id_param != 'all':
        try:
            cal_id = int(calendar_id_param)
        except ValueError:
            return jsonify({'error': 'Invalid calendar_id'}), 400
        _, _, err = require_calendar_access(cal_id, user.id)
        if err:
            return err
        target_ids = [cal_id]
    else:
        target_ids = _user_calendar_ids(user.id)

    if not target_ids:
        return jsonify([]), 200

    notes = (
        SharedNote.query.filter(SharedNote.calendar_id.in_(target_ids))
        .order_by(SharedNote.completed.asc(), SharedNote.created_at.desc())
        .all()
    )
    return jsonify([n.to_dict() for n in notes]), 200


@api_bp.route('/calendars/<int:calendar_id>/notes', methods=['POST'])
@login_required
def create_note(calendar_id: int):
    user: User = g.current_user
    cal, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({'error': 'Reminder text is required'}), 400

    tz_offset_minutes = _clamp_tz_offset(data.get('tz_offset_minutes', 0))

    due_at = None
    if data.get('due_at'):
        try:
            due_at = parse_local_datetime(data['due_at'])
        except ValueError:
            return jsonify({'error': 'Invalid due date/time'}), 400
        due_utc = local_to_utc_naive(due_at, tz_offset_minutes)
        if due_utc < utcnow_naive() - timedelta(seconds=5):
            return jsonify({'error': 'Reminder alert time must be in the future'}), 400

    recent_cutoff = utcnow_naive() - timedelta(seconds=30)
    dup_note = (
        SharedNote.query.filter(
            SharedNote.calendar_id == calendar_id,
            SharedNote.created_by_id == user.id,
            SharedNote.text == text[:280],
            SharedNote.due_at == due_at,
            SharedNote.completed.is_(False),
            SharedNote.created_at >= recent_cutoff,
        )
        .order_by(SharedNote.id.desc())
        .first()
    )
    if dup_note is not None:
        return jsonify({**dup_note.to_dict(), 'deduplicated': True}), 200

    note = SharedNote(
        calendar_id=calendar_id,
        created_by_id=user.id,
        text=text[:280],
        due_at=due_at,
        tz_offset_minutes=tz_offset_minutes,
    )
    db.session.add(note)
    db.session.commit()

    payload = note.to_dict()
    note_id_val = note.id
    note_txt = note.text
    cal_emoji = cal.emoji if cal and cal.emoji else '📝'
    cal_name = cal.name if cal else 'Shared Calendar'
    actor_id = user.id
    actor_name = user.display_name
    app_obj = current_app._get_current_object()
    flush_blob_snapshot_now(app_obj, db)

    def _arm_note_rem():
        n_ref = db.session.get(SharedNote, note_id_val)
        if n_ref:
            schedule_note_reminder(n_ref, app=app_obj)

    def _push_note_partner():
        notify_partners_activity(
            calendar_id=calendar_id,
            actor_id=actor_id,
            title=f'{cal_emoji} {actor_name} added a reminder',
            body=f'"{note_txt}" · {cal_name}',
            tag=f'calindar-partner-note-{note_id_val}',
            kind='partner_note_created',
            extra={'note_id': note_id_val},
            app=app_obj,
        )

    run_parallel_side_effects(app_obj, _arm_note_rem, _push_note_partner)
    socketio.emit(
        'note_created',
        {'note': payload, 'actor_id': user.id, 'actor_name': user.display_name},
        room=f'calendar_{calendar_id}',
    )
    return jsonify(payload), 201


@api_bp.route('/notes/<int:note_id>', methods=['PATCH'])
@login_required
def update_note(note_id: int):
    user: User = g.current_user
    note = db.session.get(SharedNote, note_id)
    if not note:
        return jsonify({'error': 'Reminder not found'}), 404

    _, _, err = require_calendar_access(note.calendar_id, user.id)
    if err:
        return err

    original_due_at = note.due_at
    data = request.get_json(silent=True) or {}
    if 'text' in data:
        txt = (data.get('text') or '').strip()
        if not txt:
            return jsonify({'error': 'Reminder text cannot be empty'}), 400
        note.text = txt[:280]

    if 'tz_offset_minutes' in data:
        note.tz_offset_minutes = _clamp_tz_offset(data['tz_offset_minutes'])

    if 'due_at' in data:
        if data['due_at']:
            try:
                new_due = parse_local_datetime(data['due_at'])
            except ValueError:
                return jsonify({'error': 'Invalid due date/time'}), 400
            if new_due != original_due_at:
                due_utc = local_to_utc_naive(new_due, note.tz_offset_minutes or 0)
                if due_utc < utcnow_naive() - timedelta(seconds=5):
                    return jsonify({'error': 'Reminder alert time must be in the future'}), 400
            note.due_at = new_due
        else:
            note.due_at = None

    if 'completed' in data:
        note.completed = bool(data['completed'])
        note.completed_by_id = user.id if note.completed else None

    db.session.commit()

    schedule_note_reminder(note)

    payload = note.to_dict()
    socketio.emit(
        'note_updated',
        {'note': payload, 'actor_id': user.id, 'actor_name': user.display_name},
        room=f'calendar_{note.calendar_id}',
    )
    return jsonify(payload), 200


@api_bp.route('/notes/<int:note_id>', methods=['DELETE'])
@login_required
def delete_note(note_id: int):
    user: User = g.current_user
    note = db.session.get(SharedNote, note_id)
    if not note:
        return jsonify({'error': 'Reminder not found'}), 404

    cal_id = note.calendar_id
    _, _, err = require_calendar_access(cal_id, user.id)
    if err:
        return err

    db.session.delete(note)
    db.session.commit()

    socketio.emit(
        'note_deleted',
        {'note_id': note_id, 'calendar_id': cal_id, 'actor_id': user.id},
        room=f'calendar_{cal_id}',
    )
    return jsonify({'message': 'Reminder removed'}), 200


@api_bp.route('/calendars/<int:calendar_id>/notes/completed', methods=['DELETE'])
@login_required
def clear_completed_notes(calendar_id: int):
    user: User = g.current_user
    _, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    SharedNote.query.filter_by(calendar_id=calendar_id, completed=True).delete()
    db.session.commit()

    socketio.emit(
        'notes_cleared',
        {'calendar_id': calendar_id, 'actor_id': user.id},
        room=f'calendar_{calendar_id}',
    )
    return jsonify({'message': 'Cleared completed reminders'}), 200
