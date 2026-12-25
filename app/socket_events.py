from collections import defaultdict
from flask import request, session
from flask_socketio import emit, join_room, leave_room
from app import socketio
from app.models import UserCalendar

# Map: calendar_id -> dict[sid, user_id]
_room_presence: dict[int, dict[str, int]] = defaultdict(dict)


def get_online_user_ids(calendar_id: int) -> list[int]:
    return sorted(set(_room_presence.get(calendar_id, {}).values()))


def _broadcast_presence(calendar_id: int) -> None:
    socketio.emit(
        'presence_updated',
        {
            'calendar_id': calendar_id,
            'online_user_ids': get_online_user_ids(calendar_id),
        },
        room=f'calendar_{calendar_id}',
    )


def sync_user_rooms_for_sid(sid: str, user_id: int) -> None:
    memberships = UserCalendar.query.filter_by(user_id=user_id).all()
    member_cal_ids = {m.calendar_id for m in memberships}

    for cal_id, sid_map in list(_room_presence.items()):
        if sid in sid_map and cal_id not in member_cal_ids:
            del sid_map[sid]
            leave_room(f'calendar_{cal_id}', sid=sid, namespace='/')
            _broadcast_presence(cal_id)

    for cal_id in member_cal_ids:
        join_room(f'calendar_{cal_id}', sid=sid, namespace='/')
        _room_presence[cal_id][sid] = user_id
        _broadcast_presence(cal_id)


def register_socket_events(sio) -> None:
    _room_presence.clear()

    @sio.on('connect')
    def handle_connect():
        user_id = session.get('user_id')
        if user_id:
            sync_user_rooms_for_sid(request.sid, user_id)

    @sio.on('sync_rooms')
    def handle_sync_rooms(_data=None):
        user_id = session.get('user_id')
        if not user_id:
            return
        sync_user_rooms_for_sid(request.sid, user_id)
        presence_snapshot = {
            str(cal_id): get_online_user_ids(cal_id)
            for cal_id, sid_map in _room_presence.items()
            if request.sid in sid_map
        }
        emit('presence_snapshot', {'presence': presence_snapshot})

    @sio.on('disconnect')
    def handle_disconnect():
        sid = request.sid
        for cal_id, sid_map in list(_room_presence.items()):
            if sid in sid_map:
                del sid_map[sid]
                if not sid_map:
                    del _room_presence[cal_id]
                _broadcast_presence(cal_id)
