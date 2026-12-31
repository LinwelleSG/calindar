import time
from flask import current_app, g, jsonify, request, session
from config import IS_VERCEL
from app.models import Event, PushSubscription, ScheduledAlarmPush, User, UserCalendar, db
from app.push_service import (
    acknowledge_alarm_for_user,
    make_alarm_ack_token,
    run_parallel_side_effects,
    schedule_alarm_push_sequence,
    send_web_push_to_subscriptions,
    sweep_due_and_upcoming_reminders,
    verify_alarm_ack_token,
)
from . import api_bp
from .auth_utils import login_required, require_calendar_access


def _resolve_alarm_actor_user_ids(data: dict, alarm_key: str) -> list[int]:
    """
    Resolve which user(s) are stopping/snoozing an alarm:
      1. Active authenticated session (`session['user_id']`), OR
      2. Locked-screen background Service Worker carrying valid HMAC `ack_token` + device `endpoint`
         (prevents 401 failures when mobile OS suspends cookies while screen is locked!).
    """
    uid = session.get('user_id')
    if uid:
        u = db.session.get(User, int(uid))
        if u:
            return [u.id]

    ack_token = str(data.get('ack_token') or '').strip()
    if not verify_alarm_ack_token(alarm_key, ack_token):
        return []

    endpoint = str(data.get('endpoint') or '').strip()
    if endpoint:
        sub = PushSubscription.query.filter_by(endpoint=endpoint).first()
        if sub:
            return [sub.user_id]

    # Fallback: match user_id or calendar members associated with scheduled alarm jobs for this alarm_key
    jobs = ScheduledAlarmPush.query.filter_by(alarm_key=alarm_key).limit(5).all()
    resolved_ids: set[int] = set()
    for j in jobs:
        if j.user_id:
            resolved_ids.add(j.user_id)
        elif j.calendar_id:
            for m in UserCalendar.query.filter_by(calendar_id=j.calendar_id).all():
                resolved_ids.add(m.user_id)
    return list(resolved_ids)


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

    # Re-verify & arm all existing upcoming reminders across this user's calendars onto Vercel Queues
    if IS_VERCEL and not current_app.testing:
        app_obj = current_app._get_current_object()
        run_parallel_side_effects(
            app_obj,
            lambda: sweep_due_and_upcoming_reminders(app_obj, enqueue_upcoming_on_vercel=True),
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


@api_bp.route('/push/test-alarm', methods=['POST'])
@login_required
def trigger_test_ringing_alarm():
    """
    Arm a real 5-second delayed Alarm Mode Web Push sequence (with +20s and +40s repeat bursts)
    so the user can tap Test, lock their phone screen immediately, and experience the full
    lock-screen multi-burst escalation + Snooze / Stop Alarm flow live.
    """
    user: User = g.current_user
    data = request.get_json(silent=True) or {}
    try:
        delay_seconds = max(3, min(30, int(data.get('delay_seconds', 5))))
    except (TypeError, ValueError):
        delay_seconds = 5

    subs = PushSubscription.query.filter_by(user_id=user.id).all()
    if not subs:
        return jsonify({
            'error': 'Enable Alerts on this phone first so Calindar can ring your lock screen.',
        }), 400

    labels = [describe_push_device(s.user_agent, s.endpoint)['label'] for s in subs]
    has_mobile = any(describe_push_device(s.user_agent, s.endpoint)['is_mobile'] for s in subs)
    alarm_key = f'test-alarm-{user.id}-{int(time.time() * 1000)}'
    # Rapid 10-second burst cadence (+5s, +15s, +25s, +35s, +45s) so locked phones chime & vibrate repeatedly
    offsets = (
        delay_seconds,
        delay_seconds + 10,
        delay_seconds + 20,
        delay_seconds + 30,
        delay_seconds + 40,
    )

    schedule_alarm_push_sequence(
        alarm_key=alarm_key,
        offsets_seconds=offsets,
        base_title='Calindar Phone Alarm Test',
        body=f'Hi {user.display_name}! Tap to open the loud alarm screen, or tap Stop / Snooze.',
        user_id=user.id,
        start_burst_index=1,
        total_bursts=len(offsets),
    )

    summary = ', '.join(labels)
    print(
        f'[calindar-push] test_alarm_armed user={user.username} delay={delay_seconds}s '
        f'devices={labels} has_mobile={has_mobile} key={alarm_key}',
        flush=True,
    )
    return jsonify({
        'alarm_key': alarm_key,
        'ack_token': make_alarm_ack_token(alarm_key),
        'delay_seconds': delay_seconds,
        'has_mobile_device': has_mobile,
        'devices': serialize_user_devices(user.id),
        'message': f'Lock your phone screen NOW! Alarm will ring in {delay_seconds}s on {summary} (and repeat every 10s until stopped).',
    }), 202


@api_bp.route('/push/alarm-ack', methods=['POST'])
def acknowledge_alarm_endpoint():
    """Stop remaining follow-up lock-screen push bursts when Stop Alarm is tapped (supports session or HMAC ack_token)."""
    data = request.get_json(silent=True) or {}
    alarm_key = str(data.get('alarm_key') or data.get('dispatch_key') or '').strip()[:180]
    if not alarm_key:
        return jsonify({'error': 'alarm_key is required'}), 400

    actor_ids = _resolve_alarm_actor_user_ids(data, alarm_key)
    if not actor_ids:
        return jsonify({'error': 'Authentication required'}), 401

    for uid in actor_ids:
        acknowledge_alarm_for_user(uid, alarm_key, action='stop')
    return jsonify({'acknowledged': True, 'alarm_key': alarm_key}), 200


@api_bp.route('/push/alarm-snooze', methods=['POST'])
def snooze_alarm_endpoint():
    """
    Silence current alarm bursts and schedule a fresh server-side Web Push alarm wakeup
    after `snooze_minutes` (default 10m, range 1..60m) — works even from a locked screen via HMAC ack_token!
    """
    data = request.get_json(silent=True) or {}
    alarm_key = str(data.get('alarm_key') or data.get('dispatch_key') or '').strip()[:180]
    try:
        snooze_minutes = max(1, min(60, int(data.get('snooze_minutes', 10))))
    except (TypeError, ValueError):
        snooze_minutes = 10

    actor_ids = _resolve_alarm_actor_user_ids(data, alarm_key)
    if not actor_ids:
        return jsonify({'error': 'Authentication required'}), 401

    primary_user_id = actor_ids[0]
    if alarm_key:
        for uid in actor_ids:
            acknowledge_alarm_for_user(uid, alarm_key, action=f'snooze_{snooze_minutes}m')

    raw_event_id = data.get('event_id')
    event_id: int | None = None
    ev_obj: Event | None = None
    if raw_event_id is not None and str(raw_event_id).isdigit():
        cand = db.session.get(Event, int(raw_event_id))
        if cand:
            _, _, err = require_calendar_access(cand.calendar_id, primary_user_id)
            if not err:
                ev_obj = cand
                event_id = cand.id

    base_title = (
        str(data.get('title') or '').strip()
        or (ev_obj.title if ev_obj else 'Snoozed Calindar Alarm')
    )[:180]
    body = (
        str(data.get('body') or '').strip()
        or f'Snoozed {snooze_minutes} min · Tap to open or stop alarm'
    )[:340]

    snooze_key = f'snooze-{primary_user_id}-{int(time.time() * 1000)}'
    base_delay = snooze_minutes * 60
    offsets = (base_delay, base_delay + 12, base_delay + 24, base_delay + 36, base_delay + 60)

    schedule_alarm_push_sequence(
        alarm_key=snooze_key,
        offsets_seconds=offsets,
        base_title=base_title,
        body=body,
        user_id=primary_user_id,
        event_id=event_id,
        start_burst_index=1,
        total_bursts=len(offsets),
    )

    return jsonify({
        'snoozed': True,
        'snooze_minutes': snooze_minutes,
        'snooze_alarm_key': snooze_key,
        'ack_token': make_alarm_ack_token(snooze_key),
        'message': f'Alarm snoozed for {snooze_minutes} minute{"s" if snooze_minutes != 1 else ""}',
    }), 200
