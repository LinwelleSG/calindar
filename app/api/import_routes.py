from __future__ import annotations

from datetime import datetime
from flask import Response, current_app, g, jsonify, request
from sqlalchemy import or_

from app import socketio
from app.models import (
    Calendar,
    Event,
    ScheduleDocument,
    User,
    UserCalendar,
    VALID_CATEGORIES,
    db,
)
from app.push_service import notify_partners_activity, run_parallel_side_effects, schedule_event_reminder
from app.schedule_import_service import (
    ScheduleImportError,
    clamp_valid_reminder_for_shift,
    delete_document_bytes,
    extract_person_schedule,
    friendly_short_name,
    get_ai_status,
    get_configured_gemini_key,
    read_document_bytes,
    run_and_persist_overview,
    save_gemini_api_key,
    store_document_bytes,
    validate_and_normalize_upload,
)
from app.security import rate_limit
from . import api_bp
from .auth_utils import login_required, parse_local_datetime, require_calendar_access
from .event_routes import _clamp_tz_offset, _validate_event_chronology


def _user_accessible_calendar_ids(user_id: int) -> set[int]:
    rows = UserCalendar.query.filter_by(user_id=user_id).all()
    return {r.calendar_id for r in rows}


def _require_document_access(doc_id: int, user_id: int) -> tuple[ScheduleDocument | None, tuple | None]:
    doc = db.session.get(ScheduleDocument, doc_id)
    if not doc:
        return None, (jsonify({'error': 'Imported schedule document not found'}), 404)
    if doc.uploaded_by_id == user_id:
        return doc, None
    if doc.calendar_id and doc.calendar_id in _user_accessible_calendar_ids(user_id):
        return doc, None
    return None, (jsonify({'error': 'You do not have access to this schedule document'}), 403)


@api_bp.route('/imports/ai-status', methods=['GET'])
@login_required
def imports_ai_status():
    return jsonify(get_ai_status()), 200


@api_bp.route('/imports/ai-config', methods=['POST'])
@login_required
@rate_limit('imports_ai_config', limit=12, window_seconds=60)
def imports_save_ai_config():
    data = request.get_json(silent=True) or {}
    raw_key = data.get('api_key')
    if raw_key is None:
        return jsonify({'error': 'api_key is required'}), 400
    try:
        status = save_gemini_api_key(str(raw_key))
        msg = 'Google Gemini AI key saved' if status['configured'] else 'Saved Gemini API key removed'
        return jsonify({**status, 'message': msg}), 200
    except ScheduleImportError as exc:
        return jsonify({'error': exc.message, 'code': exc.code}), exc.status_code


@api_bp.route('/imports', methods=['GET'])
@login_required
def list_stored_imports():
    user: User = g.current_user
    cal_ids = list(_user_accessible_calendar_ids(user.id))
    if cal_ids:
        query = ScheduleDocument.query.filter(
            or_(
                ScheduleDocument.uploaded_by_id == user.id,
                ScheduleDocument.calendar_id.in_(cal_ids),
            )
        )
    else:
        query = ScheduleDocument.query.filter_by(uploaded_by_id=user.id)

    docs = query.order_by(ScheduleDocument.created_at.desc()).limit(30).all()
    return jsonify({
        'documents': [d.to_dict(include_details=False) for d in docs],
        'ai': get_ai_status(),
    }), 200


@api_bp.route('/imports/upload', methods=['POST'])
@login_required
@rate_limit('imports_upload', limit=15, window_seconds=60)
def upload_schedule_document():
    user: User = g.current_user
    uploaded = request.files.get('file')
    if not uploaded or not uploaded.filename:
        return jsonify({'error': 'Please choose a schedule image (JPG, PNG, WEBP) or PDF file'}), 400

    tz_offset_minutes = _clamp_tz_offset(request.form.get('tz_offset_minutes', 0))
    raw_cal_id = (request.form.get('calendar_id') or '').strip()
    calendar_id: int | None = None
    if raw_cal_id and raw_cal_id != 'all':
        try:
            parsed_cal_id = int(raw_cal_id)
        except ValueError:
            return jsonify({'error': 'Invalid calendar_id'}), 400
        _, _, err = require_calendar_access(parsed_cal_id, user.id)
        if err:
            return err
        calendar_id = parsed_cal_id

    try:
        raw_bytes = uploaded.read()
        norm_bytes, mime_type, safe_name = validate_and_normalize_upload(
            raw_bytes,
            uploaded.filename,
            uploaded.mimetype or '',
        )
        backend, storage_key = store_document_bytes(norm_bytes, safe_name, mime_type)
    except ScheduleImportError as exc:
        return jsonify({'error': exc.message, 'code': exc.code}), exc.status_code

    doc = ScheduleDocument(
        uploaded_by_id=user.id,
        calendar_id=calendar_id,
        original_filename=uploaded.filename[:255],
        mime_type=mime_type,
        file_size=len(norm_bytes),
        storage_backend=backend,
        storage_key=storage_key,
        document_title=uploaded.filename[:220],
        analysis_status='pending_key',
    )
    db.session.add(doc)
    db.session.commit()

    ai_status = get_ai_status()
    if not ai_status['configured']:
        return jsonify({
            'document': doc.to_dict(include_details=True),
            'needs_api_key': True,
            'ai': ai_status,
            'message': 'File stored! Paste your Google Gemini API key to analyze names and shifts.',
        }), 201

    try:
        doc = run_and_persist_overview(doc, tz_offset_minutes=tz_offset_minutes)
    except ScheduleImportError as exc:
        doc.analysis_status = 'pending_key' if exc.code in ('missing_api_key', 'invalid_api_key') else 'failed'
        doc.analysis_error = exc.message
        db.session.commit()
        return jsonify({
            'error': exc.message,
            'code': exc.code,
            'document': doc.to_dict(include_details=True),
            'needs_api_key': exc.code in ('missing_api_key', 'invalid_api_key'),
        }), exc.status_code

    return jsonify({
        'document': doc.to_dict(include_details=True),
        'needs_api_key': False,
        'ai': ai_status,
    }), 201


@api_bp.route('/imports/<int:doc_id>', methods=['GET'])
@login_required
def get_schedule_document(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err
    return jsonify({
        'document': doc.to_dict(include_details=True),
        'ai': get_ai_status(),
    }), 200


@api_bp.route('/imports/<int:doc_id>/file', methods=['GET'])
@login_required
def stream_schedule_document_file(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err

    try:
        payload = read_document_bytes(doc)
    except ScheduleImportError as exc:
        return jsonify({'error': exc.message}), exc.status_code

    safe_disp = (doc.original_filename or f'schedule-{doc.id}').replace('"', '').replace('\r', '').replace('\n', '')
    return Response(
        payload,
        status=200,
        mimetype=doc.mime_type,
        headers={
            'Content-Disposition': f'inline; filename="{safe_disp}"',
            'Content-Length': str(len(payload)),
        },
    )


@api_bp.route('/imports/<int:doc_id>/analyze', methods=['POST'])
@login_required
@rate_limit('imports_analyze', limit=15, window_seconds=60)
def reanalyze_schedule_document(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    tz_offset_minutes = _clamp_tz_offset(data.get('tz_offset_minutes', 0))

    try:
        doc = run_and_persist_overview(doc, tz_offset_minutes=tz_offset_minutes)
    except ScheduleImportError as exc:
        doc.analysis_status = 'pending_key' if exc.code in ('missing_api_key', 'invalid_api_key') else 'failed'
        doc.analysis_error = exc.message
        db.session.commit()
        return jsonify({
            'error': exc.message,
            'code': exc.code,
            'document': doc.to_dict(include_details=True),
            'needs_api_key': exc.code in ('missing_api_key', 'invalid_api_key'),
        }), exc.status_code

    return jsonify({
        'document': doc.to_dict(include_details=True),
        'needs_api_key': False,
        'ai': get_ai_status(),
    }), 200


@api_bp.route('/imports/<int:doc_id>/extract-schedule', methods=['POST'])
@login_required
@rate_limit('imports_extract_person', limit=30, window_seconds=60)
def extract_schedule_for_selected_person(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    person_name = (data.get('person_name') or '').strip()
    tz_offset_minutes = _clamp_tz_offset(data.get('tz_offset_minutes', 0))
    force_refresh = bool(data.get('force_refresh', False))

    try:
        extracted = extract_person_schedule(
            doc,
            selected_name=person_name,
            tz_offset_minutes=tz_offset_minutes,
            force_refresh=force_refresh,
        )
        return jsonify(extracted), 200
    except ScheduleImportError as exc:
        return jsonify({
            'error': exc.message,
            'code': exc.code,
            'needs_api_key': exc.code in ('missing_api_key', 'invalid_api_key'),
        }), exc.status_code


@api_bp.route('/imports/<int:doc_id>/commit', methods=['POST'])
@login_required
@rate_limit('imports_commit', limit=20, window_seconds=60)
def commit_imported_person_schedule(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    try:
        calendar_id = int(data.get('calendar_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Please choose a target calendar'}), 400

    cal, _, cal_err = require_calendar_access(calendar_id, user.id)
    if cal_err:
        return cal_err

    person_name = (data.get('person_name') or '').strip()
    if not person_name:
        return jsonify({'error': 'Please select a name from the schedule dropdown'}), 400

    tz_offset_minutes = _clamp_tz_offset(data.get('tz_offset_minutes', 0))
    include_name = bool(data.get('include_name_in_title', True))
    category = (data.get('category') or 'schedule').strip().lower()
    if category not in VALID_CATEGORIES:
        category = 'schedule'

    try:
        desired_reminder = max(-1, int(data.get('reminder_minutes', 30)))
    except (TypeError, ValueError):
        desired_reminder = 30

    selected_keys_raw = data.get('selected_entry_keys')
    selected_keys_filter: set[str] | None = (
        {str(k) for k in selected_keys_raw}
        if isinstance(selected_keys_raw, list)
        else None
    )

    try:
        extracted = extract_person_schedule(
            doc,
            selected_name=person_name,
            tz_offset_minutes=tz_offset_minutes,
            force_refresh=False,
        )
    except ScheduleImportError as exc:
        return jsonify({'error': exc.message, 'code': exc.code}), exc.status_code

    canonical_name = extracted['person_name']
    short_name = friendly_short_name(canonical_name)

    # Index existing events in target calendar for duplicate prevention
    existing_events = Event.query.filter_by(calendar_id=calendar_id).all()
    existing_signatures = {
        (
            ev.start_time.strftime('%Y-%m-%dT%H:%M:%S'),
            ev.end_time.strftime('%Y-%m-%dT%H:%M:%S'),
            ev.title.strip().lower(),
        )
        for ev in existing_events
    }

    created_events: list[Event] = []
    skipped_off_duty = 0
    skipped_past = 0
    skipped_duplicates = 0
    skipped_unchecked = 0

    for entry in extracted['entries']:
        # Rule 1: NEVER import Off-Duty / Leave entries
        if not entry.get('is_work_shift'):
            skipped_off_duty += 1
            continue

        # Rule 2: NEVER import past shifts
        if entry.get('status') == 'past' or not entry.get('importable'):
            skipped_past += 1
            continue

        # Rule 3: Respect user's checkboxes on upcoming shifts
        if selected_keys_filter is not None and entry['entry_key'] not in selected_keys_filter:
            skipped_unchecked += 1
            continue

        start_dt = parse_local_datetime(entry['start_time'])
        end_dt = parse_local_datetime(entry['end_time'])
        all_day = bool(entry.get('all_day', False))

        resolved_rem = clamp_valid_reminder_for_shift(
            start_dt=start_dt,
            all_day=all_day,
            desired_reminder=desired_reminder,
            tz_offset_minutes=tz_offset_minutes,
        )

        chron_err, resolved_rem = _validate_event_chronology(
            start_time=start_dt,
            end_time=end_dt,
            all_day=all_day,
            recurrence='none',
            recurrence_until=None,
            reminder_minutes=resolved_rem,
            tz_offset_minutes=tz_offset_minutes,
            enforce_future_start=True,
        )
        if chron_err:
            skipped_past += 1
            continue

        base_label = entry['label']
        if include_name and short_name and canonical_name.lower() != 'my schedule':
            title = f'{short_name} · {base_label}'[:200]
        else:
            title = base_label[:200]

        sig = (
            start_dt.strftime('%Y-%m-%dT%H:%M:%S'),
            end_dt.strftime('%Y-%m-%dT%H:%M:%S'),
            title.strip().lower(),
        )
        if sig in existing_signatures:
            skipped_duplicates += 1
            continue
        existing_signatures.add(sig)

        desc_parts = [f'Imported schedule for {canonical_name}']
        if doc.document_title:
            desc_parts.append(f'Source: {doc.document_title}')
        if doc.period_label:
            desc_parts.append(f'Period: {doc.period_label}')
        if entry.get('notes'):
            desc_parts.append(f'Note: {entry["notes"]}')

        ev = Event(
            calendar_id=calendar_id,
            created_by_id=user.id,
            title=title,
            description=' · '.join(desc_parts),
            location=(entry.get('location') or doc.organization_unit or '')[:200],
            category=category,
            start_time=start_dt,
            end_time=end_dt,
            all_day=all_day,
            recurrence='none',
            recurrence_until=None,
            reminder_minutes=resolved_rem,
            tz_offset_minutes=tz_offset_minutes,
        )
        db.session.add(ev)
        created_events.append(ev)

    if not created_events:
        if skipped_duplicates > 0:
            return jsonify({
                'error': f'All {skipped_duplicates} upcoming shift(s) for {canonical_name} are already on this calendar',
                'skipped_duplicates': skipped_duplicates,
                'skipped_past': skipped_past,
                'skipped_off_duty': skipped_off_duty,
            }), 409
        return jsonify({
            'error': f'No upcoming future work shifts remain to import for {canonical_name} (past and off-duty days were skipped)',
            'skipped_past': skipped_past,
            'skipped_off_duty': skipped_off_duty,
        }), 400

    # Associate document with target calendar if it wasn't linked yet
    if doc.calendar_id is None:
        doc.calendar_id = calendar_id

    db.session.commit()

    serialized_events = []
    ev_ids_to_schedule: list[int] = []
    for ev in created_events:
        ev_ids_to_schedule.append(ev.id)
        ev_dict = ev.to_dict()
        serialized_events.append(ev_dict)
        socketio.emit(
            'event_created',
            {'event': ev_dict, 'actor_id': user.id, 'actor_name': user.display_name},
            room=f'calendar_{calendar_id}',
        )

    # Send ONE consolidated partner Web Push notification + schedule all reminders concurrently
    first_dt: datetime = created_events[0].start_time
    last_dt: datetime = created_events[-1].start_time
    span_str = (
        first_dt.strftime('%b %d')
        if first_dt.date() == last_dt.date()
        else f'{first_dt.strftime("%b %d")} – {last_dt.strftime("%b %d")}'
    )
    cal_emoji = cal.emoji if cal and cal.emoji else '🗓️'
    cal_name = cal.name if cal else 'Shared Calendar'
    app_obj = current_app._get_current_object()
    actor_id = user.id
    actor_name = user.display_name
    doc_id_val = doc.id
    created_total = len(created_events)

    parallel_jobs = []
    for eid in ev_ids_to_schedule:
        def _make_job(target_eid: int):
            def _job():
                ev_ref = db.session.get(Event, target_eid)
                if ev_ref:
                    schedule_event_reminder(ev_ref, app=app_obj)
            return _job
        parallel_jobs.append(_make_job(eid))

    def _notify_import_partner():
        notify_partners_activity(
            calendar_id=calendar_id,
            actor_id=actor_id,
            title=f'{cal_emoji} {actor_name} imported {created_total} shift{"s" if created_total != 1 else ""}',
            body=f'{canonical_name} ({span_str}) · {cal_name}',
            tag=f'calindar-partner-import-{doc_id_val}-{calendar_id}',
            kind='partner_schedule_imported',
            extra={'calendar_id': calendar_id, 'count': created_total},
            app=app_obj,
        )

    parallel_jobs.append(_notify_import_partner)
    run_parallel_side_effects(app_obj, *parallel_jobs)

    return jsonify({
        'created_count': len(serialized_events),
        'events': serialized_events,
        'person_name': canonical_name,
        'first_event_date': first_dt.strftime('%Y-%m-%d'),
        'skipped_past': skipped_past,
        'skipped_off_duty': skipped_off_duty,
        'skipped_duplicates': skipped_duplicates,
        'skipped_unchecked': skipped_unchecked,
        'message': f'Added {len(serialized_events)} upcoming work shift{"s" if len(serialized_events) != 1 else ""} for {canonical_name}',
    }), 201


@api_bp.route('/imports/<int:doc_id>', methods=['DELETE'])
@login_required
def delete_schedule_document(doc_id: int):
    user: User = g.current_user
    doc, err = _require_document_access(doc_id, user.id)
    if err:
        return err

    if doc.uploaded_by_id != user.id:
        if not doc.calendar_id:
            return jsonify({'error': 'Only the uploader can remove this stored file'}), 403
        membership = UserCalendar.query.filter_by(calendar_id=doc.calendar_id, user_id=user.id).first()
        if not membership or not membership.is_owner:
            return jsonify({'error': 'Only the uploader or calendar owner can remove this stored file'}), 403

    delete_document_bytes(doc)
    db.session.delete(doc)
    db.session.commit()
    return jsonify({'message': 'Stored schedule document deleted'}), 200
