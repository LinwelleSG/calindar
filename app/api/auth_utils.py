from datetime import datetime
from functools import wraps
from flask import g, jsonify, session
from app.models import Calendar, User, UserCalendar, db


def get_session_user() -> User | None:
    user_id = session.get('user_id')
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if not user:
        session.clear()
        return None
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_session_user()
        if not user:
            return jsonify({'error': 'Authentication required'}), 401
        g.current_user = user
        return fn(*args, **kwargs)
    return wrapper


def get_membership(calendar_id: int, user_id: int) -> UserCalendar | None:
    return UserCalendar.query.filter_by(calendar_id=calendar_id, user_id=user_id).first()


def require_calendar_access(calendar_id: int, user_id: int, owner_only: bool = False):
    calendar = db.session.get(Calendar, calendar_id)
    if not calendar:
        return None, None, (jsonify({'error': 'Calendar not found'}), 404)
    membership = get_membership(calendar_id, user_id)
    if not membership:
        return None, None, (jsonify({'error': 'You do not have access to this calendar'}), 403)
    if owner_only and not membership.is_owner:
        return None, None, (jsonify({'error': 'Only the calendar owner can perform this action'}), 403)
    return calendar, membership, None


def parse_local_datetime(raw: str | None) -> datetime:
    if not raw or not isinstance(raw, str):
        raise ValueError('Datetime string is required')
    cleaned = raw.strip()
    if cleaned.endswith('Z'):
        cleaned = cleaned[:-1]
    if len(cleaned) == 10:
        cleaned += 'T00:00:00'
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt
