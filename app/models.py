import json
from datetime import datetime, timezone
import secrets
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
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


def ensure_schema_ready(database: SQLAlchemy) -> None:
    """Create missing tables and safely add new columns to existing deployments."""
    database.create_all()
    try:
        inspector = inspect(database.engine)
        table_names = set(inspector.get_table_names())

        if 'events' in table_names:
            ev_cols = {c['name'] for c in inspector.get_columns('events')}
            if 'tz_offset_minutes' not in ev_cols:
                with database.engine.begin() as conn:
                    conn.execute(text('ALTER TABLE events ADD COLUMN tz_offset_minutes INTEGER NOT NULL DEFAULT 0'))
                    # Legacy rows used 0 for "No reminder"; migrate them to -1 so 0 means "At time of event"
                    conn.execute(text('UPDATE events SET reminder_minutes = -1 WHERE reminder_minutes = 0'))
            if 'alarm_mode' not in ev_cols:
                with database.engine.begin() as conn:
                    conn.execute(text('ALTER TABLE events ADD COLUMN alarm_mode BOOLEAN NOT NULL DEFAULT 1'))
                    conn.execute(text('UPDATE events SET alarm_mode = 0 WHERE reminder_minutes < 0'))

        if 'shared_notes' in table_names:
            note_cols = {c['name'] for c in inspector.get_columns('shared_notes')}
            if 'tz_offset_minutes' not in note_cols:
                with database.engine.begin() as conn:
                    conn.execute(text('ALTER TABLE shared_notes ADD COLUMN tz_offset_minutes INTEGER NOT NULL DEFAULT 0'))

        if 'schedule_documents' in table_names:
            doc_cols = {c['name'] for c in inspector.get_columns('schedule_documents')}
            if 'file_sha256' not in doc_cols:
                with database.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE schedule_documents ADD COLUMN file_sha256 VARCHAR(64) NOT NULL DEFAULT ''"))
    except Exception:
        pass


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
    push_subscriptions = db.relationship(
        'PushSubscription',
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
    # -1 = No reminder, 0 = At time of event, >0 = N minutes before start_time
    reminder_minutes = db.Column(db.Integer, nullable=False, default=15)
    # Persistent Phone Alarm Mode: multi-burst lock-screen push escalation + full-screen ringing alarm modal
    alarm_mode = db.Column(db.Boolean, nullable=False, default=True)
    # JS Date.getTimezoneOffset() in minutes (UTC = local + tz_offset_minutes; e.g. UTC+8 is -480)
    tz_offset_minutes = db.Column(db.Integer, nullable=False, default=0)

    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)

    calendar = db.relationship('Calendar', back_populates='events')
    creator = db.relationship('User', foreign_keys=[created_by_id])

    def to_dict(self) -> dict:
        cal = self.calendar
        return {
            'id': self.id,
            'calendar_id': self.calendar_id,
            'created_by_id': self.created_by_id,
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
            'alarm_mode': bool(self.alarm_mode) if (self.reminder_minutes is not None and self.reminder_minutes >= 0) else False,
            'tz_offset_minutes': self.tz_offset_minutes or 0,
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
    tz_offset_minutes = db.Column(db.Integer, nullable=False, default=0)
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
            'created_by_id': self.created_by_id,
            'completed_by_id': self.completed_by_id,
            'calendar_name': cal.name if cal else '',
            'calendar_color': cal.color if cal else '#C86D51',
            'calendar_emoji': cal.emoji if cal else '💑',
            'text': self.text,
            'due_at': self.due_at.strftime('%Y-%m-%dT%H:%M:%S') if self.due_at else None,
            'tz_offset_minutes': self.tz_offset_minutes or 0,
            'completed': self.completed,
            'creator': self.creator.to_public_dict() if self.creator else None,
            'completed_by': self.completed_by.to_public_dict() if self.completed_by else None,
            'created_at': self.created_at.isoformat() + 'Z',
        }


class PushSubscription(db.Model):
    __tablename__ = 'push_subscriptions'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    endpoint = db.Column(db.Text, nullable=False, unique=True)
    p256dh = db.Column(db.String(255), nullable=False)
    auth = db.Column(db.String(255), nullable=False)
    user_agent = db.Column(db.String(255), nullable=False, default='')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    user = db.relationship('User', back_populates='push_subscriptions')

    def to_subscription_info(self) -> dict:
        return {
            'endpoint': self.endpoint,
            'keys': {
                'p256dh': self.p256dh,
                'auth': self.auth,
            },
        }


class ReminderDispatchLog(db.Model):
    __tablename__ = 'reminder_dispatch_logs'

    id = db.Column(db.Integer, primary_key=True)
    dispatch_key = db.Column(db.String(180), nullable=False, unique=True, index=True)
    dispatched_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)


class AlarmAck(db.Model):
    """Tracks per-user Stop / Snooze acknowledgment of an active alarm so follow-up push bursts stop immediately."""
    __tablename__ = 'alarm_acks'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    alarm_key = db.Column(db.String(180), nullable=False, index=True)
    action = db.Column(db.String(24), nullable=False, default='stop')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'alarm_key', name='uq_user_alarm_ack'),
    )


class ScheduledAlarmPush(db.Model):
    """Server-scheduled follow-up alarm bursts, server-backed Snooze wakeups, and delayed phone test alarms."""
    __tablename__ = 'scheduled_alarm_pushes'

    id = db.Column(db.Integer, primary_key=True)
    job_key = db.Column(db.String(190), nullable=False, unique=True, index=True)
    alarm_key = db.Column(db.String(180), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True, index=True)
    calendar_id = db.Column(db.Integer, db.ForeignKey('calendars.id', ondelete='CASCADE'), nullable=True, index=True)
    event_id = db.Column(db.Integer, db.ForeignKey('events.id', ondelete='CASCADE'), nullable=True, index=True)
    burst_index = db.Column(db.Integer, nullable=False, default=1)
    total_bursts = db.Column(db.Integer, nullable=False, default=4)
    title = db.Column(db.String(220), nullable=False)
    body = db.Column(db.String(360), nullable=False)
    fire_at_utc = db.Column(db.DateTime, nullable=False, index=True)
    dispatched = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)


class AppSetting(db.Model):
    __tablename__ = 'app_settings'

    key = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.Text, nullable=False, default='')
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)


class ScheduleDocument(db.Model):
    __tablename__ = 'schedule_documents'

    id = db.Column(db.Integer, primary_key=True)
    uploaded_by_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    calendar_id = db.Column(
        db.Integer,
        db.ForeignKey('calendars.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    original_filename = db.Column(db.String(255), nullable=False)
    mime_type = db.Column(db.String(80), nullable=False)
    file_size = db.Column(db.Integer, nullable=False, default=0)
    file_sha256 = db.Column(db.String(64), nullable=False, default='', index=True)
    storage_backend = db.Column(db.String(24), nullable=False, default='local')
    storage_key = db.Column(db.String(300), nullable=False, unique=True)

    document_title = db.Column(db.String(220), nullable=False, default='')
    organization_unit = db.Column(db.String(220), nullable=False, default='')
    period_label = db.Column(db.String(120), nullable=False, default='')

    analysis_status = db.Column(db.String(24), nullable=False, default='pending')
    analysis_error = db.Column(db.Text, nullable=False, default='')
    analysis_json = db.Column(db.Text, nullable=False, default='{}')

    created_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)

    uploader = db.relationship('User', foreign_keys=[uploaded_by_id])
    calendar = db.relationship('Calendar', foreign_keys=[calendar_id])

    def get_analysis_data(self) -> dict:
        if not self.analysis_json:
            return {}
        try:
            parsed = json.loads(self.analysis_json)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}

    def set_analysis_data(self, payload: dict) -> None:
        self.analysis_json = json.dumps(payload, ensure_ascii=False)

    def to_dict(self, include_details: bool = True) -> dict:
        analysis = self.get_analysis_data()
        people = analysis.get('people') if isinstance(analysis.get('people'), list) else []
        legend = analysis.get('legend') if isinstance(analysis.get('legend'), list) else []
        columns = analysis.get('columns') if isinstance(analysis.get('columns'), list) else []
        result = {
            'id': self.id,
            'uploaded_by_id': self.uploaded_by_id,
            'uploader': self.uploader.to_public_dict() if self.uploader else None,
            'calendar_id': self.calendar_id,
            'original_filename': self.original_filename,
            'mime_type': self.mime_type,
            'is_pdf': self.mime_type == 'application/pdf',
            'file_size': self.file_size,
            'file_url': f'/api/imports/{self.id}/file',
            'document_title': self.document_title or self.original_filename,
            'organization_unit': self.organization_unit or '',
            'period_label': self.period_label or '',
            'analysis_status': self.analysis_status,
            'analysis_error': self.analysis_error or '',
            'people_count': len(people),
            'created_at': self.created_at.isoformat() + 'Z',
            'updated_at': self.updated_at.isoformat() + 'Z',
        }
        if include_details:
            result['schedule_format'] = analysis.get('schedule_format', 'roster_matrix')
            result['has_explicit_legend'] = bool(analysis.get('has_explicit_legend', True))
            result['people'] = people
            result['legend'] = legend
            result['columns'] = columns
            cached_map = analysis.get('person_schedules')
            result['cached_people'] = list(cached_map.keys()) if isinstance(cached_map, dict) else []
        return result
