from flask import g, jsonify, request
from app import socketio
from app.models import (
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
    notify_partners_event_added,
    schedule_event_reminder,
    schedule_note_reminder,
)
from . import api_bp
from .auth_utils import login_required, parse_local_datetime, require_calendar_access


def _user_calendar_ids(user_id: int) -> list[int]:
    rows = UserCalendar.query.filter_by(user_id=user_id).all()
    return [r.calendar_id for r in rows]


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

    if end_time < start_time:
        return jsonify({'error': 'End time must be after start time'}), 400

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

    try:
        tz_offset_minutes = max(-840, min(840, int(data.get('tz_offset_minutes', 0))))
    except (TypeError, ValueError):
        tz_offset_minutes = 0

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
        tz_offset_minutes=tz_offset_minutes,
    )
    db.session.add(event)
    db.session.commit()

    notify_partners_event_added(event, actor_id=user.id, actor_display_name=user.display_name)
    schedule_event_reminder(event)

    payload = event.to_dict()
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

    if event.end_time < event.start_time:
        return jsonify({'error': 'End time must be after start time'}), 400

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

    if 'tz_offset_minutes' in data:
        try:
            event.tz_offset_minutes = max(-840, min(840, int(data['tz_offset_minutes'])))
        except (TypeError, ValueError):
            pass

    event.updated_at = utcnow_naive()
    db.session.commit()

    schedule_event_reminder(event)

    payload = event.to_dict()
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
    _, _, err = require_calendar_access(cal_id, user.id)
    if err:
        return err

    db.session.delete(event)
    db.session.commit()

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
    _, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({'error': 'Reminder text is required'}), 400

    due_at = None
    if data.get('due_at'):
        try:
            due_at = parse_local_datetime(data['due_at'])
        except ValueError:
            return jsonify({'error': 'Invalid due date/time'}), 400

    try:
        tz_offset_minutes = max(-840, min(840, int(data.get('tz_offset_minutes', 0))))
    except (TypeError, ValueError):
        tz_offset_minutes = 0

    note = SharedNote(
        calendar_id=calendar_id,
        created_by_id=user.id,
        text=text[:280],
        due_at=due_at,
        tz_offset_minutes=tz_offset_minutes,
    )
    db.session.add(note)
    db.session.commit()

    schedule_note_reminder(note)

    payload = note.to_dict()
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

    data = request.get_json(silent=True) or {}
    if 'text' in data:
        txt = (data.get('text') or '').strip()
        if not txt:
            return jsonify({'error': 'Reminder text cannot be empty'}), 400
        note.text = txt[:280]

    if 'due_at' in data:
        if data['due_at']:
            try:
                note.due_at = parse_local_datetime(data['due_at'])
            except ValueError:
                return jsonify({'error': 'Invalid due date/time'}), 400
        else:
            note.due_at = None

    if 'tz_offset_minutes' in data:
        try:
            note.tz_offset_minutes = max(-840, min(840, int(data['tz_offset_minutes'])))
        except (TypeError, ValueError):
            pass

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
