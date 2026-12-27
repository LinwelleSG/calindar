from datetime import timedelta
from flask import current_app, Response, g, jsonify, request
from app import socketio
from app.models import (
    Calendar,
    Event,
    PushSubscription,
    SharedNote,
    User,
    UserCalendar,
    db,
    format_share_code,
    normalize_share_code,
    utcnow_naive,
)
from app.socket_events import get_online_user_ids
from app.push_service import maybe_sweep_on_request, notify_partners_activity
from app.security import rate_limit
from . import api_bp
from .auth_utils import get_membership, login_required, require_calendar_access
from .push_routes import serialize_user_devices

CALENDAR_COLORS = {'#C86D51', '#4E7A65', '#7C5C8A', '#3D7A99', '#C98A3B', '#B85C74'}
CALENDAR_EMOJIS = {'💑', '🗓️', '🏡', '✈️', '🎉', '🌿', '🌙', '☕', '💼', '🐾'}


def _serialize_calendar(calendar: Calendar, user_id: int) -> dict:
    payload = calendar.to_dict(current_user_id=user_id)
    payload['online_user_ids'] = get_online_user_ids(calendar.id)
    return payload


def _ics_escape(text: str) -> str:
    if not text:
        return ''
    return (
        text.replace('\\', '\\\\')
        .replace(';', '\\;')
        .replace(',', '\\,')
        .replace('\r\n', '\\n')
        .replace('\n', '\\n')
    )


@api_bp.route('/workspace', methods=['GET'])
@login_required
def get_workspace_bundle():
    """Single-request bundle of calendars, events, and shared reminders."""
    user: User = g.current_user
    memberships = (
        UserCalendar.query.filter_by(user_id=user.id)
        .order_by(UserCalendar.joined_at.asc())
        .all()
    )
    calendars = [_serialize_calendar(m.calendar, user.id) for m in memberships if m.calendar]
    cal_ids = [c['id'] for c in calendars]

    if cal_ids:
        events = [
            e.to_dict()
            for e in Event.query.filter(Event.calendar_id.in_(cal_ids)).order_by(Event.start_time.asc()).all()
        ]
        notes = [
            n.to_dict()
            for n in SharedNote.query.filter(SharedNote.calendar_id.in_(cal_ids))
            .order_by(SharedNote.completed.asc(), SharedNote.created_at.desc())
            .all()
        ]
    else:
        events = []
        notes = []

    #Opportunistically dispatch any due reminders across all subscribed devices
    maybe_sweep_on_request(current_app._get_current_object())

    devices = serialize_user_devices(user.id)

    return jsonify({
        'user': user.to_dict(),
        'calendars': calendars,
        'events': events,
        'notes': notes,
        'vapid_public_key': current_app.config.get('VAPID_PUBLIC_KEY', ''),
        'subscribed_devices': len(devices),
        'push_devices': devices,
        'has_mobile_device': any(d['is_mobile'] for d in devices),
    }), 200


@api_bp.route('/calendars', methods=['GET'])
@login_required
def list_calendars():
    user: User = g.current_user
    memberships = (
        UserCalendar.query.filter_by(user_id=user.id)
        .order_by(UserCalendar.joined_at.asc())
        .all()
    )
    result = [_serialize_calendar(m.calendar, user.id) for m in memberships if m.calendar]
    return jsonify(result), 200


@api_bp.route('/calendars', methods=['POST'])
@login_required
def create_calendar():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}

    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Calendar name is required'}), 400
    if len(name) > 100:
        name = name[:100]

    description = (data.get('description') or '').strip()[:250]
    color = (data.get('color') or '#C86D51').strip()
    if color not in CALENDAR_COLORS:
        color = '#C86D51'
    emoji = (data.get('emoji') or '💑').strip()
    if emoji not in CALENDAR_EMOJIS:
        emoji = '💑'

    recent_cutoff = utcnow_naive() - timedelta(seconds=30)
    recent_dup = (
        Calendar.query.join(UserCalendar, UserCalendar.calendar_id == Calendar.id)
        .filter(
            UserCalendar.user_id == user.id,
            UserCalendar.is_owner.is_(True),
            Calendar.name == name,
            Calendar.emoji == emoji,
            Calendar.created_at >= recent_cutoff,
        )
        .order_by(Calendar.id.desc())
        .first()
    )
    if recent_dup is not None:
        return jsonify({**_serialize_calendar(recent_dup, user.id), 'deduplicated': True}), 200

    calendar = Calendar(name=name, description=description, color=color, emoji=emoji)
    db.session.add(calendar)
    db.session.flush()

    membership = UserCalendar(user_id=user.id, calendar_id=calendar.id, is_owner=True)
    db.session.add(membership)
    db.session.commit()

    return jsonify(_serialize_calendar(calendar, user.id)), 201


@api_bp.route('/calendars/<int:calendar_id>', methods=['GET'])
@login_required
def get_calendar(calendar_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err
    return jsonify(_serialize_calendar(calendar, user.id)), 200


@api_bp.route('/calendars/<int:calendar_id>', methods=['PATCH'])
@login_required
def update_calendar(calendar_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id, owner_only=True)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify({'error': 'Calendar name cannot be empty'}), 400
        calendar.name = name[:100]
    if 'description' in data:
        calendar.description = (data.get('description') or '').strip()[:250]
    if 'color' in data and data['color'] in CALENDAR_COLORS:
        calendar.color = data['color']
    if 'emoji' in data and data['emoji'] in CALENDAR_EMOJIS:
        calendar.emoji = data['emoji']

    db.session.commit()

    socketio.emit(
        'calendar_updated',
        {'calendar': calendar.to_dict(), 'actor_id': user.id},
        room=f'calendar_{calendar.id}',
    )
    return jsonify(_serialize_calendar(calendar, user.id)), 200


@api_bp.route('/calendars/<int:calendar_id>/regenerate-code', methods=['POST'])
@login_required
def regenerate_share_code(calendar_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id, owner_only=True)
    if err:
        return err

    calendar.rotate_share_code()
    db.session.commit()

    socketio.emit(
        'calendar_updated',
        {'calendar': calendar.to_dict(), 'actor_id': user.id},
        room=f'calendar_{calendar.id}',
    )
    return jsonify(_serialize_calendar(calendar, user.id)), 200


@api_bp.route('/calendars/<int:calendar_id>', methods=['DELETE'])
@login_required
def delete_calendar(calendar_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id, owner_only=True)
    if err:
        return err

    cal_name = calendar.name
    db.session.delete(calendar)
    db.session.commit()

    socketio.emit(
        'calendar_deleted',
        {'calendar_id': calendar_id, 'calendar_name': cal_name, 'actor_id': user.id},
        room=f'calendar_{calendar_id}',
    )
    return jsonify({'message': f'Deleted "{cal_name}"'}), 200


@api_bp.route('/calendars/preview/<share_code>', methods=['GET'])
@login_required
@rate_limit('share_code_lookup', limit=20, window_seconds=60)
def preview_calendar_by_code(share_code: str):
    user: User = g.current_user
    clean = normalize_share_code(share_code)
    calendar = Calendar.query.filter_by(share_code=clean).first()
    if not calendar:
        return jsonify({'error': 'Invalid share code — calendar not found'}), 404

    already_member = get_membership(calendar.id, user.id) is not None
    owner_name = next(
        (m.user.display_name for m in calendar.memberships if m.is_owner and m.user),
        'Partner',
    )
    return jsonify({
        'id': calendar.id,
        'name': calendar.name,
        'description': calendar.description,
        'emoji': calendar.emoji,
        'color': calendar.color,
        'formatted_share_code': format_share_code(calendar.share_code),
        'members_count': len(calendar.memberships),
        'owner_name': owner_name,
        'already_member': already_member,
    }), 200


@api_bp.route('/calendars/join', methods=['POST'])
@login_required
@rate_limit('share_code_join', limit=15, window_seconds=60)
def join_calendar():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    clean_code = normalize_share_code(data.get('share_code') or '')

    if not clean_code:
        return jsonify({'error': 'Share code is required'}), 400

    calendar = Calendar.query.filter_by(share_code=clean_code).first()
    if not calendar:
        return jsonify({'error': 'No calendar matches that share code'}), 404

    existing = get_membership(calendar.id, user.id)
    if existing:
        return jsonify({
            'message': f'You are already in "{calendar.name}"',
            'already_member': True,
            'calendar': _serialize_calendar(calendar, user.id),
        }), 200

    membership = UserCalendar(user_id=user.id, calendar_id=calendar.id, is_owner=False)
    db.session.add(membership)
    db.session.commit()

    notify_partners_activity(
        calendar_id=calendar.id,
        actor_id=user.id,
        title=f'{calendar.emoji or "💑"} {user.display_name} joined "{calendar.name}"',
        body='Your shared calendar is now synced together!',
        tag=f'calindar-partner-join-{calendar.id}-{user.id}',
        kind='partner_joined_calendar',
        extra={'calendar_id': calendar.id},
    )

    socketio.emit(
        'calendar_updated',
        {
            'calendar': calendar.to_dict(),
            'actor_id': user.id,
            'notice': f'{user.display_name} joined "{calendar.name}"',
        },
        room=f'calendar_{calendar.id}',
    )

    return jsonify({
        'message': f'Joined "{calendar.name}"!',
        'already_member': False,
        'calendar': _serialize_calendar(calendar, user.id),
    }), 201


@api_bp.route('/calendars/<int:calendar_id>/leave', methods=['DELETE'])
@login_required
def leave_calendar(calendar_id: int):
    user: User = g.current_user
    calendar, membership, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    other_members = (
        UserCalendar.query.filter(
            UserCalendar.calendar_id == calendar_id,
            UserCalendar.user_id != user.id,
        )
        .order_by(UserCalendar.joined_at.asc())
        .all()
    )

    if membership.is_owner and not other_members:
        return jsonify({
            'error': 'You are the only member — delete the calendar instead if you no longer need it',
        }), 400

    if membership.is_owner and other_members:
        other_members[0].is_owner = True

    db.session.delete(membership)
    db.session.commit()

    socketio.emit(
        'calendar_updated',
        {
            'calendar': calendar.to_dict(),
            'actor_id': user.id,
            'notice': f'{user.display_name} left "{calendar.name}"',
        },
        room=f'calendar_{calendar_id}',
    )
    return jsonify({'message': f'Left "{calendar.name}"'}), 200


@api_bp.route('/calendars/<int:calendar_id>/members/<int:member_id>', methods=['DELETE'])
@login_required
def remove_member(calendar_id: int, member_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id, owner_only=True)
    if err:
        return err

    if member_id == user.id:
        return jsonify({'error': 'Cannot remove yourself as owner'}), 400

    target = get_membership(calendar_id, member_id)
    if not target:
        return jsonify({'error': 'Member not found in this calendar'}), 404

    removed_name = target.user.display_name if target.user else 'Member'
    db.session.delete(target)
    db.session.commit()

    socketio.emit(
        'member_removed',
        {
            'calendar_id': calendar_id,
            'removed_user_id': member_id,
            'calendar': calendar.to_dict(),
            'actor_id': user.id,
        },
        room=f'calendar_{calendar_id}',
    )
    return jsonify({'message': f'Removed {removed_name}', 'calendar': _serialize_calendar(calendar, user.id)}), 200


@api_bp.route('/calendars/<int:calendar_id>/transfer-ownership', methods=['POST'])
@login_required
def transfer_ownership(calendar_id: int):
    user: User = g.current_user
    calendar, owner_membership, err = require_calendar_access(calendar_id, user.id, owner_only=True)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    raw_new_owner_id = data.get('new_owner_id')
    if raw_new_owner_id is None or raw_new_owner_id == '':
        return jsonify({'error': 'new_owner_id is required'}), 400
    try:
        target_owner_id = int(raw_new_owner_id)
    except (TypeError, ValueError):
        return jsonify({'error': 'new_owner_id must be a valid user ID'}), 400

    if target_owner_id == user.id:
        return jsonify({'error': 'You are already the owner of this calendar'}), 400

    target = get_membership(calendar_id, target_owner_id)
    if not target:
        return jsonify({'error': 'Target user is not a member of this calendar'}), 404

    owner_membership.is_owner = False
    target.is_owner = True
    db.session.commit()

    socketio.emit(
        'calendar_updated',
        {
            'calendar': calendar.to_dict(),
            'actor_id': user.id,
            'notice': f'Ownership transferred to {target.user.display_name}',
        },
        room=f'calendar_{calendar_id}',
    )
    return jsonify(_serialize_calendar(calendar, user.id)), 200


@api_bp.route('/calendars/<int:calendar_id>/export.ics', methods=['GET'])
@login_required
def export_calendar_ics(calendar_id: int):
    user: User = g.current_user
    calendar, _, err = require_calendar_access(calendar_id, user.id)
    if err:
        return err

    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Calindar//Shared Partner Calendar//EN',
        'CALSCALE:GREGORIAN',
        f'X-WR-CALNAME:{_ics_escape(calendar.name)}',
    ]

    for ev in sorted(calendar.events, key=lambda e: e.start_time):
        lines.append('BEGIN:VEVENT')
        lines.append(f'UID:calindar-event-{ev.id}@calindar.local')
        lines.append(f'DTSTAMP:{ev.created_at.strftime("%Y%m%dT%H%M%SZ")}')
        if ev.all_day:
            end_exclusive = (ev.end_time.date() + timedelta(days=1)).strftime('%Y%m%d')
            lines.append(f'DTSTART;VALUE=DATE:{ev.start_time.strftime("%Y%m%d")}')
            lines.append(f'DTEND;VALUE=DATE:{end_exclusive}')
        else:
            lines.append(f'DTSTART:{ev.start_time.strftime("%Y%m%dT%H%M%S")}')
            lines.append(f'DTEND:{ev.end_time.strftime("%Y%m%dT%H%M%S")}')

        lines.append(f'SUMMARY:{_ics_escape(ev.title)}')
        if ev.description:
            lines.append(f'DESCRIPTION:{_ics_escape(ev.description)}')
        if ev.location:
            lines.append(f'LOCATION:{_ics_escape(ev.location)}')

        if ev.recurrence and ev.recurrence != 'none':
            rrule = f'RRULE:FREQ={ev.recurrence.upper()}'
            if ev.recurrence_until:
                rrule += f';UNTIL={ev.recurrence_until.strftime("%Y%m%dT%H%M%S")}'
            lines.append(rrule)

        if ev.reminder_minutes is not None and ev.reminder_minutes >= 0:
            trigger = 'TRIGGER:PT0S' if ev.reminder_minutes == 0 else f'TRIGGER:-PT{ev.reminder_minutes}M'
            lines.extend([
                'BEGIN:VALARM',
                trigger,
                'ACTION:DISPLAY',
                f'DESCRIPTION:Reminder: {_ics_escape(ev.title)}',
                'END:VALARM',
            ])
        lines.append('END:VEVENT')

    lines.append('END:VCALENDAR')
    ics_body = '\r\n'.join(lines) + '\r\n'
    safe_filename = ''.join(ch if ch.isalnum() or ch in ('-', '_') else '_' for ch in calendar.name).strip('_') or 'calindar'

    return Response(
        ics_body,
        mimetype='text/calendar; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename="{safe_filename}.ics"'},
    )
