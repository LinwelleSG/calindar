from datetime import datetime, timezone
import secrets
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

SHARE_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
VALID_CATEGORIES = {'together', 'reminder', 'celebration', 'schedule', 'home'}
VALID_RECURRENCES = {'none', 'daily', 'weekly', 'monthly', 'yearly'}
AVATAR_PALETTE = ['#C86D51', '#4E7A65', '#7C5C8A', '#3D7A99', '#C98A3B', '#B85C74']


def utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_share_code(raw: str) -> str:
    if not raw:
        return ''
    return ''.join(ch for ch in raw.upper() if ch.isalnum())


def format_share_code(code: str) -> str:
    clean = normalize_share_code(code)
    if len(clean) == 8:
        return f'{clean[:4]}-{clean[4:]}'
    return clean


class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), nullable=False, unique=True, index=True)
    display_name = db.Column(db.String(60), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    avatar_color = db.Column(db.String(20), nullable=False, default='#C86D51')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    last_active = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    memberships = db.relationship(
        'UserCalendar',
        back_populates='user',
        cascade='all, delete-orphan',
        lazy='select',
    )

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def to_public_dict(self) -> dict:
        return {
            'id': self.id,
            'username': self.username,
            'display_name': self.display_name,
            'avatar_color': self.avatar_color,
        }

    def to_dict(self) -> dict:
        return {
            **self.to_public_dict(),
            'created_at': self.created_at.isoformat() + 'Z',
            'last_active': self.last_active.isoformat() + 'Z',
        }


class Calendar(db.Model):
    __tablename__ = 'calendars'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(250), nullable=False, default='')
    color = db.Column(db.String(20), nullable=False, default='#C86D51')
    emoji = db.Column(db.String(16), nullable=False, default='💑')
    share_code = db.Column(db.String(12), unique=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    memberships = db.relationship(
        'UserCalendar',
        back_populates='calendar',
        cascade='all, delete-orphan',
        lazy='select',
    )
    events = db.relationship(
        'Event',
        back_populates='calendar',
        cascade='all, delete-orphan',
        lazy='select',
    )
    notes = db.relationship(
        'SharedNote',
        back_populates='calendar',
        cascade='all, delete-orphan',
        lazy='select',
    )

    def __init__(self, name: str, description: str = '', color: str = '#C86D51', emoji: str = '💑'):
        self.name = name
        self.description = description
        self.color = color
        self.emoji = emoji
        self.share_code = self.generate_share_code()

    @staticmethod
    def generate_share_code(length: int = 8) -> str:
        while True:
            code = ''.join(secrets.choice(SHARE_CODE_ALPHABET) for _ in range(length))
            if not Calendar.query.filter_by(share_code=code).first():
                return code

    def rotate_share_code(self) -> str:
        self.share_code = self.generate_share_code()
        return self.share_code

    def to_dict(self, current_user_id: int | None = None) -> dict:
        members_list = []
        is_owner = False
        joined_at = None

        sorted_memberships = sorted(self.memberships, key=lambda m: m.joined_at or utcnow_naive())
        for m in sorted_memberships:
            if m.user:
                members_list.append({
                    **m.user.to_public_dict(),
                    'is_owner': m.is_owner,
                    'joined_at': m.joined_at.isoformat() + 'Z',
                })
            if current_user_id is not None and m.user_id == current_user_id:
                is_owner = m.is_owner
                joined_at = m.joined_at.isoformat() + 'Z'

        pending_notes = sum(1 for n in self.notes if not n.completed)

        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'color': self.color,
            'emoji': self.emoji,
            'share_code': self.share_code,
            'formatted_share_code': format_share_code(self.share_code),
            'created_at': self.created_at.isoformat() + 'Z',
            'is_owner': is_owner,
            'joined_at': joined_at,
            'events_count': len(self.events),
            'pending_notes_count': pending_notes,
            'members_count': len(members_list),
            'members': members_list,
        }


class UserCalendar(db.Model):
    __tablename__ = 'user_calendars'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    calendar_id = db.Column(db.Integer, db.ForeignKey('calendars.id', ondelete='CASCADE'), nullable=False)
    is_owner = db.Column(db.Boolean, nullable=False, default=False)
    joined_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'calendar_id', name='uq_user_calendar'),
    )

    user = db.relationship('User', back_populates='memberships')
    calendar = db.relationship('Calendar', back_populates='memberships')


class Event(db.Model):
    __tablename__ = 'events'

    id = db.Column(db.Integer, primary_key=True)
    calendar_id = db.Column(db.Integer, db.ForeignKey('calendars.id', ondelete='CASCADE'), nullable=False, index=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)

    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False, default='')
    location = db.Column(db.String(200), nullable=False, default='')
    category = db.Column(db.String(30), nullable=False, default='together')

    start_time = db.Column(db.DateTime, nullable=False, index=True)
    end_time = db.Column(db.DateTime, nullable=False)
    all_day = db.Column(db.Boolean, nullable=False, default=False)

    recurrence = db.Column(db.String(20), nullable=False, default='none')
    recurrence_until = db.Column(db.DateTime, nullable=True)
    reminder_minutes = db.Column(db.Integer, nullable=False, default=15)

    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)

    calendar = db.relationship('Calendar', back_populates='events')
    creator = db.relationship('User', foreign_keys=[created_by_id])

    def to_dict(self) -> dict:
        cal = self.calendar
        return {
            'id': self.id,
            'calendar_id': self.calendar_id,
            'calendar_name': cal.name if cal else '',
            'calendar_color': cal.color if cal else '#C86D51',
            'calendar_emoji': cal.emoji if cal else '💑',
            'title': self.title,
            'description': self.description or '',
            'location': self.location or '',
            'category': self.category or 'together',
            'start_time': self.start_time.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': self.end_time.strftime('%Y-%m-%dT%H:%M:%S'),
            'all_day': self.all_day,
            'recurrence': self.recurrence or 'none',
            'recurrence_until': self.recurrence_until.strftime('%Y-%m-%dT%H:%M:%S') if self.recurrence_until else None,
            'reminder_minutes': self.reminder_minutes,
            'creator': self.creator.to_public_dict() if self.creator else None,
            'created_at': self.created_at.isoformat() + 'Z',
            'updated_at': self.updated_at.isoformat() + 'Z',
        }


class SharedNote(db.Model):
    __tablename__ = 'shared_notes'

    id = db.Column(db.Integer, primary_key=True)
    calendar_id = db.Column(db.Integer, db.ForeignKey('calendars.id', ondelete='CASCADE'), nullable=False, index=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    completed_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)

    text = db.Column(db.String(280), nullable=False)
    due_at = db.Column(db.DateTime, nullable=True)
    completed = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    calendar = db.relationship('Calendar', back_populates='notes')
    creator = db.relationship('User', foreign_keys=[created_by_id])
    completed_by = db.relationship('User', foreign_keys=[completed_by_id])

    def to_dict(self) -> dict:
        cal = self.calendar
        return {
            'id': self.id,
            'calendar_id': self.calendar_id,
            'calendar_name': cal.name if cal else '',
            'calendar_color': cal.color if cal else '#C86D51',
            'calendar_emoji': cal.emoji if cal else '💑',
            'text': self.text,
            'due_at': self.due_at.strftime('%Y-%m-%dT%H:%M:%S') if self.due_at else None,
            'completed': self.completed,
            'creator': self.creator.to_public_dict() if self.creator else None,
            'completed_by': self.completed_by.to_public_dict() if self.completed_by else None,
            'created_at': self.created_at.isoformat() + 'Z',
        }
