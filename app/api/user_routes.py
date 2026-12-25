from datetime import datetime, timedelta
import random
import re
from flask import current_app, g, jsonify, request, session
from sqlalchemy import func
from app.models import AVATAR_PALETTE, Calendar, Event, SharedNote, User, UserCalendar, db, utcnow_naive
from app.security import rate_limit
from . import api_bp
from .auth_utils import get_session_user, login_required

USERNAME_RE = re.compile(r'^[a-zA-Z0-9_.-]{3,24}$')


def _validate_username(username: str) -> str | None:
    if not username:
        return 'Username is required'
    if len(username) < 3:
        return 'Username must be at least 3 characters'
    if len(username) > 24:
        return 'Username must be 24 characters or fewer'
    if not USERNAME_RE.match(username):
        return 'Username may only contain letters, numbers, dots, underscores, and hyphens'
    return None


@api_bp.route('/auth/me', methods=['GET'])
def auth_me():
    user = get_session_user()
    if not user:
        return jsonify({'authenticated': False, 'user': None}), 200
    return jsonify({'authenticated': True, 'user': user.to_dict()}), 200


@api_bp.route('/auth/check-username', methods=['GET'])
def check_username():
    username = (request.args.get('username') or '').strip()
    err = _validate_username(username)
    if err:
        return jsonify({'available': False, 'valid': False, 'message': err}), 200

    existing = User.query.filter(func.lower(User.username) == username.lower()).first()
    if existing:
        return jsonify({
            'available': False,
            'valid': True,
            'message': 'Username is taken — switch to Sign In if this is you',
        }), 200

    return jsonify({
        'available': True,
        'valid': True,
        'message': 'Username is available',
    }), 200


@api_bp.route('/auth/register', methods=['POST'])
@rate_limit('auth_register', limit=10, window_seconds=60)
def register():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    display_name = (data.get('display_name') or '').strip() or username
    avatar_color = (data.get('avatar_color') or '').strip()

    err = _validate_username(username)
    if err:
        return jsonify({'error': err}), 400

    if len(password) < 4:
        return jsonify({'error': 'Password or passcode must be at least 4 characters'}), 400
    if len(password) > 128:
        return jsonify({'error': 'Password is too long'}), 400

    if len(display_name) > 60:
        display_name = display_name[:60]

    if avatar_color not in AVATAR_PALETTE:
        avatar_color = random.choice(AVATAR_PALETTE)

    existing = User.query.filter(func.lower(User.username) == username.lower()).first()
    if existing:
        return jsonify({'error': 'Username is already taken'}), 409

    user = User(
        username=username,
        display_name=display_name,
        password_hash='',
        avatar_color=avatar_color,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    session.clear()
    session.permanent = True
    session['user_id'] = user.id

    return jsonify({'user': user.to_dict(), 'message': 'Account created'}), 201


@api_bp.route('/auth/login', methods=['POST'])
@rate_limit('auth_login', limit=15, window_seconds=60)
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''

    if not username or not password:
        return jsonify({'error': 'Username and password are required'}), 400

    user = User.query.filter(func.lower(User.username) == username.lower()).first()
    if not user or not user.check_password(password):
        return jsonify({'error': 'Invalid username or password'}), 401

    user.last_active = utcnow_naive()
    db.session.commit()

    session.clear()
    session.permanent = True
    session['user_id'] = user.id

    return jsonify({'user': user.to_dict(), 'message': 'Signed in successfully'}), 200


@api_bp.route('/auth/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'message': 'Signed out'}), 200


@api_bp.route('/auth/profile', methods=['PATCH'])
@login_required
def update_profile():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}

    if 'display_name' in data:
        dn = (data.get('display_name') or '').strip()
        if not dn:
            return jsonify({'error': 'Display name cannot be empty'}), 400
        user.display_name = dn[:60]

    if 'avatar_color' in data:
        color = (data.get('avatar_color') or '').strip()
        if color in AVATAR_PALETTE:
            user.avatar_color = color

    if data.get('new_password'):
        current_pw = data.get('current_password') or ''
        if not user.check_password(current_pw):
            return jsonify({'error': 'Current password is incorrect'}), 400
        new_pw = data.get('new_password') or ''
        if len(new_pw) < 4:
            return jsonify({'error': 'New password must be at least 4 characters'}), 400
        user.set_password(new_pw)

    user.last_active = utcnow_naive()
    db.session.commit()
    return jsonify({'user': user.to_dict(), 'message': 'Profile updated'}), 200


@api_bp.route('/auth/demo', methods=['POST'])
@rate_limit('auth_demo', limit=15, window_seconds=60)
def demo_login():
    if not current_app.config.get('ENABLE_DEMO_MODE', False):
        return jsonify({'error': 'Demo mode is disabled in this environment'}), 403
    data = request.get_json(silent=True) or {}
    persona = (data.get('persona') or 'maya').strip().lower()
    if persona not in ('maya', 'alex'):
        persona = 'maya'

    maya = User.query.filter(func.lower(User.username) == 'maya').first()
    if not maya:
        maya = User(username='maya', display_name='Maya', password_hash='', avatar_color='#C86D51')
        maya.set_password('demo1234')
        db.session.add(maya)

    alex = User.query.filter(func.lower(User.username) == 'alex').first()
    if not alex:
        alex = User(username='alex', display_name='Alex', password_hash='', avatar_color='#4E7A65')
        alex.set_password('demo1234')
        db.session.add(alex)

    db.session.flush()

    existing_shared = (
        db.session.query(Calendar)
        .join(UserCalendar, Calendar.id == UserCalendar.calendar_id)
        .filter(UserCalendar.user_id == maya.id)
        .first()
    )

    if not existing_shared:
        now = datetime.now().replace(second=0, microsecond=0)
        today_base = now.replace(hour=0, minute=0)

        cal_us = Calendar(
            name='Maya & Alex',
            description='Date nights, trips & shared milestones',
            color='#C86D51',
            emoji='💑',
        )
        cal_home = Calendar(
            name='Home & Errands',
            description='Bills, groceries & apartment schedule',
            color='#4E7A65',
            emoji='🏡',
        )
        db.session.add_all([cal_us, cal_home])
        db.session.flush()

        db.session.add_all([
            UserCalendar(user_id=maya.id, calendar_id=cal_us.id, is_owner=True),
            UserCalendar(user_id=alex.id, calendar_id=cal_us.id, is_owner=False),
            UserCalendar(user_id=alex.id, calendar_id=cal_home.id, is_owner=True),
            UserCalendar(user_id=maya.id, calendar_id=cal_home.id, is_owner=False),
        ])

        db.session.add_all([
            Event(
                calendar_id=cal_us.id,
                created_by_id=maya.id,
                title='Candlelight Dinner at Osteria',
                description='Reserved window table for 2 under Maya',
                location='Osteria Downtown',
                category='together',
                start_time=today_base.replace(hour=19, minute=30),
                end_time=today_base.replace(hour=21, minute=30),
                all_day=False,
                recurrence='none',
                reminder_minutes=30,
            ),
            Event(
                calendar_id=cal_us.id,
                created_by_id=alex.id,
                title='Our Anniversary',
                description='Yearly celebration!',
                location='',
                category='celebration',
                start_time=today_base + timedelta(days=2),
                end_time=(today_base + timedelta(days=2)).replace(hour=23, minute=59, second=59),
                all_day=True,
                recurrence='yearly',
                reminder_minutes=1440,
            ),
            Event(
                calendar_id=cal_us.id,
                created_by_id=alex.id,
                title='Weekend Cabin Getaway',
                description='Check-in after 3 PM, bring board games & hiking boots',
                location='Pine Ridge Cabin',
                category='together',
                start_time=(today_base + timedelta(days=5)).replace(hour=15, minute=0),
                end_time=(today_base + timedelta(days=7)).replace(hour=12, minute=0),
                all_day=False,
                recurrence='none',
                reminder_minutes=60,
            ),
            Event(
                calendar_id=cal_us.id,
                created_by_id=maya.id,
                title='Friday Movie & Takeout Night',
                description='Weekly unwind night',
                location='Home',
                category='together',
                start_time=(today_base + timedelta(days=4)).replace(hour=20, minute=0),
                end_time=(today_base + timedelta(days=4)).replace(hour=22, minute=30),
                all_day=False,
                recurrence='weekly',
                reminder_minutes=15,
            ),
            Event(
                calendar_id=cal_home.id,
                created_by_id=alex.id,
                title='Rent & Utilities Transfer',
                description='Monthly apartment utilities & rent',
                location='',
                category='home',
                start_time=(today_base + timedelta(days=3)).replace(hour=10, minute=0),
                end_time=(today_base + timedelta(days=3)).replace(hour=10, minute=30),
                all_day=False,
                recurrence='monthly',
                reminder_minutes=60,
            ),
        ])

        db.session.add_all([
            SharedNote(
                calendar_id=cal_us.id,
                created_by_id=maya.id,
                text='Pick up flowers & sparkling water before dinner',
                due_at=today_base.replace(hour=18, minute=0),
                completed=False,
            ),
            SharedNote(
                calendar_id=cal_us.id,
                created_by_id=alex.id,
                text='Pack chargers & playlists for the cabin trip',
                completed=False,
            ),
            SharedNote(
                calendar_id=cal_home.id,
                created_by_id=maya.id,
                completed_by_id=alex.id,
                text='Order espresso beans & oat milk',
                completed=True,
            ),
        ])

    target = maya if persona == 'maya' else alex
    target.last_active = utcnow_naive()
    db.session.commit()

    session.clear()
    session.permanent = True
    session['user_id'] = target.id

    return jsonify({'user': target.to_dict(), 'message': f'Signed in to demo as {target.display_name}'}), 200
