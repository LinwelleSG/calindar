import random
import re
from flask import g, jsonify, request, session
from sqlalchemy import func
from app.models import AVATAR_PALETTE, PushSubscription, User, db, utcnow_naive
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
    user_id = session.get('user_id')
    data = request.get_json(silent=True) or {}
    endpoint = (data.get('endpoint') or '').strip()
    removed = 0
    if user_id and endpoint:
        removed = PushSubscription.query.filter_by(user_id=user_id, endpoint=endpoint).delete()
        if removed:
            db.session.commit()
    session.clear()
    return jsonify({'message': 'Signed out', 'unsubscribed_device': bool(removed)}), 200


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
        if len(new_pw) > 128:
            return jsonify({'error': 'New password is too long'}), 400
        user.set_password(new_pw)

    user.last_active = utcnow_naive()
    db.session.commit()
    return jsonify({'user': user.to_dict(), 'message': 'Profile updated'}), 200
