from flask import current_app, g, jsonify, request
from app.models import PushSubscription, User, db
from app.push_service import send_web_push_to_subscriptions
from . import api_bp
from .auth_utils import login_required


@api_bp.route('/push/vapid-public-key', methods=['GET'])
def get_vapid_public_key():
    return jsonify({
        'public_key': current_app.config.get('VAPID_PUBLIC_KEY', ''),
    }), 200


@api_bp.route('/push/status', methods=['GET'])
@login_required
def get_push_status():
    user: User = g.current_user
    count = PushSubscription.query.filter_by(user_id=user.id).count()
    return jsonify({
        'subscribed_devices': count,
        'public_key': current_app.config.get('VAPID_PUBLIC_KEY', ''),
    }), 200


@api_bp.route('/push/subscribe', methods=['POST'])
@login_required
def subscribe_push():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    sub_obj = data.get('subscription') or data
    endpoint = (sub_obj.get('endpoint') or '').strip()
    keys = sub_obj.get('keys') or {}
    p256dh = (keys.get('p256dh') or '').strip()
    auth = (keys.get('auth') or '').strip()

    if not endpoint or not p256dh or not auth:
        return jsonify({'error': 'Valid Web Push subscription endpoint and keys are required'}), 400

    user_agent = (request.headers.get('User-Agent') or '')[:250]

    existing = PushSubscription.query.filter_by(endpoint=endpoint).first()
    if existing:
        existing.user_id = user.id
        existing.p256dh = p256dh
        existing.auth = auth
        existing.user_agent = user_agent
    else:
        db.session.add(PushSubscription(
            user_id=user.id,
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth,
            user_agent=user_agent,
        ))
    db.session.commit()

    total = PushSubscription.query.filter_by(user_id=user.id).count()
    return jsonify({
        'message': 'Push notifications enabled on this device',
        'subscribed_devices': total,
    }), 201


@api_bp.route('/push/unsubscribe', methods=['POST'])
@login_required
def unsubscribe_push():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    endpoint = (data.get('endpoint') or '').strip()

    if endpoint:
        PushSubscription.query.filter_by(user_id=user.id, endpoint=endpoint).delete()
    else:
        PushSubscription.query.filter_by(user_id=user.id).delete()
    db.session.commit()

    return jsonify({'message': 'Push notifications muted on this device'}), 200


@api_bp.route('/push/test', methods=['POST'])
@login_required
def send_test_push():
    user: User = g.current_user
    subs = PushSubscription.query.filter_by(user_id=user.id).all()
    if not subs:
        return jsonify({'error': 'No active push subscription found on this device yet. Tap Enable Alerts first.'}), 400

    delivered = send_web_push_to_subscriptions(
        subs,
        {
            'title': '🔔 Calindar Test Alert',
            'body': f'Hi {user.display_name}! Your phone & device Reminder Alerts are active and ready.',
            'tag': f'calindar-test-{user.id}',
            'url': '/',
        },
    )
    if delivered == 0:
        return jsonify({'error': 'Push endpoint expired — please toggle alerts off and back on.'}), 410

    return jsonify({
        'message': f'Test notification sent to {delivered} device{"s" if delivered != 1 else ""}!',
        'delivered': delivered,
    }), 200
