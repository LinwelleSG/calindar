from flask import current_app, g, jsonify, request
from app.models import PushSubscription, User, db
from app.push_service import send_web_push_to_subscriptions
from . import api_bp
from .auth_utils import login_required


def describe_push_device(user_agent: str, endpoint: str = '') -> dict:
    ua = (user_agent or '').lower()
    ep = (endpoint or '').lower()
    is_mobile = False

    if 'iphone' in ua:
        label = 'iPhone'
        icon = 'mobile'
        is_mobile = True
    elif 'ipad' in ua:
        label = 'iPad'
        icon = 'tablet'
        is_mobile = True
    elif 'android' in ua:
        label = 'Android Phone' if 'mobile' in ua else 'Android Tablet'
        icon = 'mobile'
        is_mobile = True
    elif 'web.push.apple.com' in ep and 'macintosh' not in ua:
        label = 'Apple Mobile Device'
        icon = 'mobile'
        is_mobile = True
    elif 'windows' in ua:
        label = 'Windows PC'
        icon = 'desktop'
    elif 'macintosh' in ua or 'mac os' in ua:
        label = 'Mac'
        icon = 'desktop'
    elif 'linux' in ua:
        label = 'Linux PC'
        icon = 'desktop'
    else:
        label = 'Connected Browser'
        icon = 'desktop'

    return {
        'label': label,
        'icon': icon,
        'is_mobile': is_mobile,
    }


def serialize_user_devices(user_id: int) -> list[dict]:
    subs = (
        PushSubscription.query.filter_by(user_id=user_id)
        .order_by(PushSubscription.created_at.asc())
        .all()
    )
    items = []
    for s in subs:
        info = describe_push_device(s.user_agent, s.endpoint)
        items.append({
            'id': s.id,
            'label': info['label'],
            'icon': info['icon'],
            'is_mobile': info['is_mobile'],
            'endpoint_tail': s.endpoint[-14:] if s.endpoint else '',
        })
    return items


@api_bp.route('/push/vapid-public-key', methods=['GET'])
def get_vapid_public_key():
    return jsonify({
        'public_key': current_app.config.get('VAPID_PUBLIC_KEY', ''),
    }), 200


@api_bp.route('/push/status', methods=['GET'])
@login_required
def get_push_status():
    user: User = g.current_user
    devices = serialize_user_devices(user.id)
    return jsonify({
        'subscribed_devices': len(devices),
        'devices': devices,
        'has_mobile_device': any(d['is_mobile'] for d in devices),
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

    user_agent = (data.get('device_ua') or request.headers.get('User-Agent') or '')[:250]
    dev_meta = describe_push_device(user_agent, endpoint)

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

    devices = serialize_user_devices(user.id)
    print(
        f'[calindar-push] subscribed user={user.username} device="{dev_meta["label"]}" '
        f'total_devices={len(devices)}',
        flush=True,
    )
    return jsonify({
        'message': f'Push notifications enabled on {dev_meta["label"]}',
        'device_label': dev_meta['label'],
        'subscribed_devices': len(devices),
        'devices': devices,
        'has_mobile_device': any(d['is_mobile'] for d in devices),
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

    devices = serialize_user_devices(user.id)
    return jsonify({
        'message': 'Push notifications muted on this device',
        'subscribed_devices': len(devices),
        'devices': devices,
        'has_mobile_device': any(d['is_mobile'] for d in devices),
    }), 200


@api_bp.route('/push/client-log', methods=['POST'])
@login_required
def log_client_push_diagnostic():
    """Capture mobile client PushManager errors in server logs so no phone failure is ever silent."""
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    stage = str(data.get('stage') or 'unknown')[:60]
    err_name = str(data.get('error_name') or '')[:80]
    err_msg = str(data.get('error_message') or '')[:240]
    standalone = bool(data.get('standalone', False))
    ua = (request.headers.get('User-Agent') or '')[:180]
    print(
        f'[calindar-push-client] user={user.username} stage={stage} '
        f'err={err_name}:{err_msg} standalone={standalone} ua="{ua}"',
        flush=True,
    )
    return jsonify({'logged': True}), 200


@api_bp.route('/push/test', methods=['POST'])
@login_required
def send_test_push():
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    caller_endpoint = (data.get('endpoint') or '').strip()
    target_mode = (data.get('target') or 'all').strip().lower()

    if target_mode == 'this' and caller_endpoint:
        subs = PushSubscription.query.filter_by(user_id=user.id, endpoint=caller_endpoint).all()
    else:
        subs = PushSubscription.query.filter_by(user_id=user.id).all()

    if not subs:
        return jsonify({
            'error': 'This device is not subscribed to Web Push yet. Tap "Enable Alerts on This Device" first.',
        }), 400

    labels = [describe_push_device(s.user_agent, s.endpoint)['label'] for s in subs]
    has_mobile = any(describe_push_device(s.user_agent, s.endpoint)['is_mobile'] for s in subs)

    delivered = send_web_push_to_subscriptions(
        subs,
        {
            'title': '🔔 Calindar Test Alert',
            'body': f'Hi {user.display_name}! Your Reminder Alerts are active and ringing right on time.',
            'tag': f'calindar-test-{user.id}',
            'url': '/',
        },
    )
    print(
        f'[calindar-push] test_push user={user.username} attempted={len(subs)} '
        f'delivered={delivered} devices={labels}',
        flush=True,
    )
    if delivered == 0:
        return jsonify({'error': 'Push subscription expired — tap Mute and then Enable Alerts again.'}), 410

    devices_after = serialize_user_devices(user.id)
    summary = ', '.join(labels)
    msg = f'Test alert sent to {delivered} device{"s" if delivered != 1 else ""} ({summary})!'
    if not has_mobile:
        msg += ' To ring your phone too, open Calindar on your phone and tap Enable Alerts once.'

    return jsonify({
        'message': msg,
        'delivered': delivered,
        'devices': devices_after,
        'has_mobile_device': has_mobile,
    }), 200
