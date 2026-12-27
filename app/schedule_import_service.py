"""
AI Schedule Document Storage & Two-Stage Gemini 2.5 Flash Analyzer.

Stores uploaded schedule images (JPG/PNG/WEBP) and PDFs (locally under
`instance/uploads/` or in private Vercel Blob storage) and performs a
two-stage multimodal extraction:
  1. Document Overview: extracts title, unit/location, date columns, shift
     legend (with exact 24-hour times & overnight flags), and the clean list
     of real people on the roster for the name dropdown.
  2. Focused Person Extraction: traces the chosen person's exact row/schedule
     using neighboring-row anchors, column headers, handwritten overrides,
     and row totals, then deterministically resolves working shifts, filters
     out Off-Duty/Leave codes, and auto-skips past dates.
"""

from __future__ import annotations

import base64
from datetime import date, datetime, time as dt_time, timedelta
import io
import json
import logging
import os
import re
import secrets
import tempfile
from dotenv import dotenv_values
from flask import current_app
from PIL import Image, ImageOps
import requests

from app.blob_sync import _get_blob_adapter, is_blob_sync_active
from app.models import ScheduleDocument, db, utcnow_naive
from app.push_service import local_to_utc_naive
from config import BASE_DIR, WRITABLE_DIR

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_IMAGE_DIMENSION = 2600
DEFAULT_MAX_DAILY_AI_SCANS_PER_USER = 20

GEMINI_FALLBACK_MODELS = [
    'gemini-3.5-flash-lite',
    'gemini-3-flash-preview',
    'gemini-3.1-flash-lite',
    'gemini-flash-lite-latest',
    'gemini-flash-latest',
    'gemini-3.8-flash',
    'gemini-3.5-flash',
    'gemini-2.5-flash',
]

_discovered_models_cache: tuple[float, list[str]] = (0.0, [])

# Deterministic non-working / off-duty / leave codes and keywords (always skipped per project rules)
STRICT_NON_WORKING_CODES = {
    '',
    '-',
    '--',
    '—',
    '/',
    'N/A',
    'NA',
    'NONE',
    'NIL',
    'X',
    'XX',
    'OFF',
    'OFF DUTY',
    'OFF-DUTY',
    'DO',
    'DAY OFF',
    'DAY-OFF',
    'RD',
    'RDO',
    'REST',
    'REST DAY',
    'HO',
    'HOL',
    'HOLIDAY',
    'HOLIDAY OFF',
    'A',
    'A/O',
    'AWOL',
    'ABS',
    'ABSENT',
    'EL',
    'SL',
    'BL',
    'ML',
    'PL',
    'VL',
    'LWOP',
    'SLP',
    'WL',
    'LEAVE',
    'ON LEAVE',
    'VAC',
    'VACATION',
}

STRICT_NON_WORKING_LABEL_KEYWORDS = (
    'off duty',
    'off-duty',
    'day off',
    'rest day',
    'holiday off',
    'absent',
    'emergency leave',
    'sick leave',
    'birthday leave',
    'mandatory leave',
    'maternity leave',
    'paternity leave',
    'special leave',
    'speacial leave',  # common printed hospital sheet typo ("SPEACIAL LEAVE PRIVILEGE")
    'wellness leave',
    'vacation leave',
    'leave without pay',
    'no duty',
    'not scheduled',
)

NON_PERSON_NAME_RE = re.compile(
    r'^('
    r'[a-z0-9/+&-]{1,6}\s+duty|'
    r'duty\s+count|'
    r'total(\s+hours|\s+days|\s+shifts)?|'
    r'sub\s*-?\s*total|'
    r'grand\s+total|'
    r'head\s*count|'
    r'sig(nature)?s?|'
    r'legend|'
    r'notes?|'
    r'remarks?|'
    r'prepared\s+by.*|'
    r'recommending\s+approval.*|'
    r'approved\s+by.*|'
    r'checked\s+by.*|'
    r'verified\s+by.*|'
    r'noted\s+by.*|'
    r'chief\s+nurse.*|'
    r'nurse\s+supervisor.*|'
    r'area\s*/?\s*unit.*|'
    r'date|'
    r'names?|'
    r'nurses?|'
    r'staff\s+nurses?|'
    r'nursing\s+attendants?|'
    r'technicians?|'
    r'doctors?|'
    r'physicians?'
    r')$',
    re.IGNORECASE,
)

TIME_24_RE = re.compile(r'^\s*(\d{1,2})\s*[:.]\s*(\d{2})(?:\s*([AaPp][Mm]))?\s*$')
INLINE_RANGE_RE = re.compile(
    r'(\d{1,2}(?:[:.]\d{2})?\s*(?:[AaPp][Mm])?)\s*[-–—to]+\s*(\d{1,2}(?:[:.]\d{2})?\s*(?:[AaPp][Mm])?)',
    re.IGNORECASE,
)


class ScheduleImportError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = 'import_error'):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


# =====================================================================
# Server-Managed AI Key Resolution (Strictly Backend — Never User-Facing)
# =====================================================================

def get_configured_gemini_key() -> tuple[str, str]:
    """Return `(api_key, source)` strictly from server config / environment variables."""
    cfg_key = (current_app.config.get('GEMINI_API_KEY') or '').strip()
    if cfg_key:
        return cfg_key, 'env'

    env_key = (
        os.environ.get('GEMINI_API_KEY', '').strip()
        or os.environ.get('GOOGLE_API_KEY', '').strip()
    )
    if env_key:
        return env_key, 'env'

    if not current_app.testing:
        dotenv_path = os.path.join(BASE_DIR, '.env')
        if os.path.exists(dotenv_path):
            try:
                vals = dotenv_values(dotenv_path)
                file_env_key = (
                    (vals.get('GEMINI_API_KEY') or '').strip()
                    or (vals.get('GOOGLE_API_KEY') or '').strip()
                )
                if file_env_key:
                    return file_env_key, 'env'
            except Exception:
                pass

    return '', 'none'


def get_ai_status() -> dict:
    """Public capability flag — never exposes key hints or provider secrets to end users."""
    if current_app.config.get('AI_ANALYZER_ADAPTER') is not None:
        return {'available': True}
    key, _ = get_configured_gemini_key()
    return {'available': bool(key)}


# =====================================================================
# File Validation, EXIF Normalization & Persistent Storage
# =====================================================================

def _sanitize_filename(filename: str) -> str:
    base = os.path.basename(filename or 'schedule')
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', base).strip('._')
    return (cleaned or 'schedule')[:120]


def validate_and_normalize_upload(raw_bytes: bytes, filename: str, declared_mime: str = '') -> tuple[bytes, str, str]:
    """
    Validate raw uploaded bytes as an image (JPEG/PNG/WEBP) or PDF.
    Auto-rotates EXIF camera orientation and downscales oversized photos while
    preserving crisp table legibility.
    Returns `(normalized_bytes, resolved_mime_type, safe_filename)`.
    """
    if not raw_bytes:
        raise ScheduleImportError('Uploaded file is empty', status_code=400)
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ScheduleImportError('File exceeds the 15 MB maximum upload size', status_code=413)

    safe_name = _sanitize_filename(filename)

    # Check PDF magic signature
    if raw_bytes.lstrip()[:5] == b'%PDF-':
        if not safe_name.lower().endswith('.pdf'):
            safe_name = f'{safe_name}.pdf'
        return raw_bytes, 'application/pdf', safe_name

    # Validate & normalize image with Pillow
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or '').upper()
            if fmt not in {'JPEG', 'JPG', 'MPO', 'PNG', 'WEBP'}:
                raise ScheduleImportError(
                    'Unsupported file format — please upload a JPG, PNG, WEBP image, or a PDF document',
                    status_code=400,
                )
            transposed = ImageOps.exif_transpose(img)
            width, height = transposed.size
            if width < 32 or height < 32:
                raise ScheduleImportError('Image resolution is too small to read a schedule', status_code=400)

            if max(width, height) > MAX_IMAGE_DIMENSION:
                scale = MAX_IMAGE_DIMENSION / float(max(width, height))
                new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
                transposed = transposed.resize(new_size, Image.Resampling.LANCZOS)

            out = io.BytesIO()
            base_stem = os.path.splitext(safe_name)[0] or 'schedule'
            if fmt == 'PNG' and transposed.mode in ('RGBA', 'LA'):
                transposed.save(out, format='PNG', optimize=True)
                return out.getvalue(), 'image/png', f'{base_stem}.png'
            if fmt == 'WEBP':
                if transposed.mode not in ('RGB', 'RGBA'):
                    transposed = transposed.convert('RGB')
                transposed.save(out, format='WEBP', quality=92)
                return out.getvalue(), 'image/webp', f'{base_stem}.webp'

            if transposed.mode != 'RGB':
                rgb = Image.new('RGB', transposed.size, (255, 255, 255))
                if 'A' in transposed.getbands():
                    rgb.paste(transposed, mask=transposed.split()[-1])
                else:
                    rgb = transposed.convert('RGB')
                transposed = rgb

            transposed.save(out, format='JPEG', quality=92, optimize=True)
            ext = '.png' if fmt == 'PNG' and len(raw_bytes) < 900_000 else '.jpg'
            if ext == '.png':
                out_png = io.BytesIO()
                transposed.save(out_png, format='PNG', optimize=True)
                return out_png.getvalue(), 'image/png', f'{base_stem}.png'
            return out.getvalue(), 'image/jpeg', f'{base_stem}.jpg'
    except ScheduleImportError:
        raise
    except Exception:
        raise ScheduleImportError(
            'Could not read file — please upload a valid JPG, PNG, WEBP image, or PDF document',
            status_code=400,
        )


def _uploads_dir() -> str:
    if current_app.testing:
        base = os.path.join(tempfile.gettempdir(), 'calindar_test_uploads')
    else:
        base = os.path.join(WRITABLE_DIR, 'uploads')
    os.makedirs(base, exist_ok=True)
    return base


def store_document_bytes(file_bytes: bytes, safe_filename: str, mime_type: str) -> tuple[str, str]:
    """Store normalized file bytes locally or in private Vercel Blob. Returns `(backend, storage_key)`."""
    token = f'{int(utcnow_naive().timestamp() * 1000)}-{secrets.token_hex(6)}'
    rel_name = f'{token}_{safe_filename}'

    if is_blob_sync_active(current_app):
        adapter = _get_blob_adapter(current_app)
        blob_key = f'imports/{rel_name}'
        uploaded = adapter.put_blob(
            blob_key,
            file_bytes,
            access='private',
            content_type=mime_type,
            add_random_suffix=False,
            allow_overwrite=True,
        )
        return 'blob', uploaded.pathname

    target_path = os.path.join(_uploads_dir(), rel_name)
    with open(target_path, 'wb') as fp:
        fp.write(file_bytes)
    return 'local', rel_name


def read_document_bytes(doc: ScheduleDocument) -> bytes:
    if doc.storage_backend == 'blob':
        adapter = _get_blob_adapter(current_app)
        downloaded = adapter.get_blob(doc.storage_key, access='private')
        if not downloaded or not downloaded.body:
            raise ScheduleImportError('Stored schedule file was not found in cloud storage', status_code=404)
        return downloaded.body

    safe_key = os.path.basename(doc.storage_key)
    local_path = os.path.join(_uploads_dir(), safe_key)
    if not os.path.exists(local_path):
        raise ScheduleImportError('Stored schedule file is no longer on disk', status_code=404)
    with open(local_path, 'rb') as fp:
        return fp.read()


def delete_document_bytes(doc: ScheduleDocument) -> None:
    try:
        if doc.storage_backend == 'blob':
            adapter = _get_blob_adapter(current_app)
            adapter.delete_blob([doc.storage_key])
        else:
            safe_key = os.path.basename(doc.storage_key)
            local_path = os.path.join(_uploads_dir(), safe_key)
            if os.path.exists(local_path):
                os.remove(local_path)
    except Exception as exc:
        logger.debug('Document file cleanup skipped for %s: %s', doc.storage_key, exc)


# =====================================================================
# Deterministic Time, Shift Code & Off-Duty Helpers
# =====================================================================

def _clean_ocr_time_str(raw: str) -> str:
    if not raw:
        return ''
    s = raw.strip().upper()
    # Fix common printed schedule typos such as "7:OOPM" or "11:OOAM" (letter O instead of digit 0)
    s = re.sub(r'(?<=\d)O', '0', s)
    s = re.sub(r'(?<=[:.])O+', lambda m: '0' * len(m.group(0)), s)
    s = re.sub(r'O(?=\d)', '0', s)
    return s


def normalize_time_24h(raw: str) -> str:
    """Normalize `'7:00AM'`, `'7:OOPM'`, `'23:00'`, `'3PM'` into `'HH:MM'`, or `''` if invalid."""
    s = _clean_ocr_time_str(raw)
    if not s:
        return ''

    # Handle bare hour with AM/PM like "7AM" or "11PM"
    bare_m = re.match(r'^\s*(\d{1,2})\s*([AaPp][Mm])\s*$', s)
    if bare_m:
        hh = int(bare_m.group(1))
        mer = bare_m.group(2).upper()
        if 1 <= hh <= 12:
            if mer == 'AM':
                hh = 0 if hh == 12 else hh
            else:
                hh = 12 if hh == 12 else hh + 12
            return f'{hh:02d}:00'

    m = TIME_24_RE.match(s)
    if not m:
        return ''

    hh = int(m.group(1))
    mm = int(m.group(2))
    mer = (m.group(3) or '').upper()
    if mm < 0 or mm > 59:
        return ''

    if mer:
        if hh < 1 or hh > 12:
            return ''
        if mer == 'AM':
            hh = 0 if hh == 12 else hh
        else:
            hh = 12 if hh == 12 else hh + 12
    else:
        if hh == 24 and mm == 0:
            return '23:59'
        if hh < 0 or hh > 23:
            return ''

    return f'{hh:02d}:{mm:02d}'


def parse_hhmm(hhmm: str) -> dt_time | None:
    norm = normalize_time_24h(hhmm)
    if not norm:
        return None
    parts = norm.split(':')
    return dt_time(hour=int(parts[0]), minute=int(parts[1]), second=0)


def is_strictly_off_or_leave(code: str, label: str = '') -> bool:
    """Hard deterministic filter ensuring Off-Duty, Rest Days, Absences, and Leaves are NEVER imported."""
    norm_code = re.sub(r'\s+', ' ', (code or '').strip().upper())
    norm_label = re.sub(r'\s+', ' ', (label or '').strip().lower())

    if norm_code in STRICT_NON_WORKING_CODES:
        return True
    # Strip trailing footnote markers like "X*" or "HO*"
    stripped_code = norm_code.rstrip('*†#? ')
    if stripped_code in STRICT_NON_WORKING_CODES:
        return True

    for kw in STRICT_NON_WORKING_LABEL_KEYWORDS:
        if kw in norm_label:
            return True
    return False


def friendly_short_name(full_name: str) -> str:
    """Turn `'Perez, Britney'` -> `'Britney'` or `'Hershey Fiona Rosales'` -> `'Hershey'`."""
    clean = (full_name or '').strip()
    if not clean:
        return ''
    if ',' in clean:
        after_comma = clean.split(',', 1)[1].strip()
        if after_comma:
            return after_comma.split()[0].strip()
    return clean.split()[0].strip()


def _sanitize_people_list(raw_people: list) -> list[dict]:
    seen: set[str] = set()
    cleaned: list[dict] = []
    for idx, item in enumerate(raw_people or []):
        if not isinstance(item, dict):
            continue
        name = re.sub(r'\s+', ' ', str(item.get('name') or '')).strip(' \t\r\n-|•:')
        if not name or len(name) < 2:
            continue
        if NON_PERSON_NAME_RE.match(name):
            continue
        # Reject pure numbers or single symbols
        if re.match(r'^[\d\s.,/%-]+$', name):
            continue
        dedup_key = name.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        group = re.sub(r'\s+', ' ', str(item.get('group') or '')).strip()
        if group.lower() == name.lower():
            group = ''
        cleaned.append({
            'name': name[:120],
            'group': group[:80],
            'row_order': int(item.get('row_order') or (len(cleaned) + 1)),
        })
    return cleaned


def _sanitize_legend_list(raw_legend: list) -> list[dict]:
    cleaned: list[dict] = []
    seen_codes: set[str] = set()
    for item in raw_legend or []:
        if not isinstance(item, dict):
            continue
        code = re.sub(r'\s+', ' ', str(item.get('code') or '')).strip().upper()
        label = re.sub(r'\s+', ' ', str(item.get('label') or '')).strip()
        if not code and not label:
            continue
        key = code or label.upper()
        if key in seen_codes:
            continue
        seen_codes.add(key)

        start_24 = normalize_time_24h(str(item.get('start_time_24h') or ''))
        end_24 = normalize_time_24h(str(item.get('end_time_24h') or ''))

        if (not start_24 or not end_24) and label:
            inline_m = INLINE_RANGE_RE.search(_clean_ocr_time_str(label))
            if inline_m:
                start_24 = start_24 or normalize_time_24h(inline_m.group(1))
                end_24 = end_24 or normalize_time_24h(inline_m.group(2))

        is_work = bool(item.get('is_work_shift', True))
        if is_strictly_off_or_leave(code, label):
            is_work = False

        all_day = bool(item.get('all_day', False))
        ends_next_day = bool(item.get('ends_next_day', False))
        if is_work and start_24 and end_24 and not all_day:
            if end_24 <= start_24:
                ends_next_day = True

        cleaned.append({
            'code': code[:24],
            'label': label[:120] or code,
            'is_work_shift': is_work,
            'all_day': all_day,
            'start_time_24h': start_24 if is_work else '',
            'end_time_24h': end_24 if is_work else '',
            'ends_next_day': ends_next_day if is_work else False,
        })
    return cleaned


def _sanitize_columns_list(raw_columns: list) -> list[dict]:
    cleaned: list[dict] = []
    for idx, col in enumerate(raw_columns or []):
        if not isinstance(col, dict):
            continue
        iso_date = str(col.get('iso_date') or '').strip()[:10]
        header = str(col.get('header') or '').strip()[:32]
        if iso_date:
            try:
                date.fromisoformat(iso_date)
            except ValueError:
                iso_date = ''
        if not header and not iso_date:
            continue
        cleaned.append({
            'col_index': int(col.get('col_index') or (idx + 1)),
            'header': header or iso_date,
            'iso_date': iso_date,
        })
    return cleaned


# =====================================================================
# Gemini 2.5 Flash Multimodal REST Client
# =====================================================================

OVERVIEW_RESPONSE_SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'is_schedule_document': {'type': 'BOOLEAN'},
        'has_explicit_legend': {'type': 'BOOLEAN'},
        'schedule_format': {'type': 'STRING'},
        'document_title': {'type': 'STRING'},
        'organization_unit': {'type': 'STRING'},
        'period_label': {'type': 'STRING'},
        'columns': {
            'type': 'ARRAY',
            'items': {
                'type': 'OBJECT',
                'properties': {
                    'col_index': {'type': 'INTEGER'},
                    'header': {'type': 'STRING'},
                    'iso_date': {'type': 'STRING'},
                },
                'required': ['col_index', 'header', 'iso_date'],
            },
        },
        'legend': {
            'type': 'ARRAY',
            'items': {
                'type': 'OBJECT',
                'properties': {
                    'code': {'type': 'STRING'},
                    'label': {'type': 'STRING'},
                    'is_work_shift': {'type': 'BOOLEAN'},
                    'all_day': {'type': 'BOOLEAN'},
                    'start_time_24h': {'type': 'STRING'},
                    'end_time_24h': {'type': 'STRING'},
                    'ends_next_day': {'type': 'BOOLEAN'},
                },
                'required': [
                    'code',
                    'label',
                    'is_work_shift',
                    'all_day',
                    'start_time_24h',
                    'end_time_24h',
                    'ends_next_day',
                ],
            },
        },
        'people': {
            'type': 'ARRAY',
            'items': {
                'type': 'OBJECT',
                'properties': {
                    'name': {'type': 'STRING'},
                    'group': {'type': 'STRING'},
                    'row_order': {'type': 'INTEGER'},
                },
                'required': ['name', 'group', 'row_order'],
            },
        },
    },
    'required': [
        'is_schedule_document',
        'has_explicit_legend',
        'schedule_format',
        'document_title',
        'organization_unit',
        'period_label',
        'columns',
        'legend',
        'people',
    ],
}

PERSON_SCHEDULE_RESPONSE_SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'person_name': {'type': 'STRING'},
        'row_total_printed': {'type': 'STRING'},
        'verification_note': {'type': 'STRING'},
        'entries': {
            'type': 'ARRAY',
            'items': {
                'type': 'OBJECT',
                'properties': {
                    'iso_date': {'type': 'STRING'},
                    'column_header': {'type': 'STRING'},
                    'code': {'type': 'STRING'},
                    'label': {'type': 'STRING'},
                    'is_work_shift': {'type': 'BOOLEAN'},
                    'all_day': {'type': 'BOOLEAN'},
                    'start_time_24h': {'type': 'STRING'},
                    'end_time_24h': {'type': 'STRING'},
                    'ends_next_day': {'type': 'BOOLEAN'},
                    'notes': {'type': 'STRING'},
                },
                'required': [
                    'iso_date',
                    'column_header',
                    'code',
                    'label',
                    'is_work_shift',
                    'all_day',
                    'start_time_24h',
                    'end_time_24h',
                    'ends_next_day',
                    'notes',
                ],
            },
        },
    },
    'required': ['person_name', 'row_total_printed', 'verification_note', 'entries'],
}


def _strip_json_fences(raw_text: str) -> str:
    text = (raw_text or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s*```$', '', text)
    return text.strip()


def _discover_live_gemini_flash_models(api_key: str) -> list[str]:
    """Dynamically query `/v1beta/models` if hardcoded model slugs are ever retired."""
    global _discovered_models_cache
    now_ts = utcnow_naive().timestamp()
    if _discovered_models_cache[1] and (now_ts - _discovered_models_cache[0]) < 3600:
        return _discovered_models_cache[1]

    try:
        resp = requests.get(
            'https://generativelanguage.googleapis.com/v1beta/models',
            headers={'x-goog-api-key': api_key},
            timeout=(5, 12),
        )
        if not resp.ok:
            return []
        models = (resp.json() or {}).get('models') or []
        names: list[str] = []
        for m in models:
            methods = m.get('supportedGenerationMethods') or []
            if 'generateContent' not in methods:
                continue
            raw_name = str(m.get('name') or '')
            short = raw_name.split('/', 1)[1] if raw_name.startswith('models/') else raw_name
            low = short.lower()
            if not low.startswith('gemini-'):
                continue
            if any(skip in low for skip in ('tts', 'image', 'transcribe', 'robotics', 'computer-use', 'embedding')):
                continue
            if 'flash' in low or 'pro' in low:
                names.append(short)
        # Prefer flash-lite / flash models for low-latency structured table vision
        names.sort(key=lambda n: (0 if 'flash-lite' in n else (1 if 'flash' in n else 2), n))
        _discovered_models_cache = (now_ts, names)
        return names
    except Exception:
        return []


def _call_gemini_structured_json(
    *,
    file_bytes: bytes,
    mime_type: str,
    prompt_text: str,
    response_schema: dict,
    thinking_budget: int = 0,
) -> dict:
    api_key, _ = get_configured_gemini_key()
    if not api_key:
        raise ScheduleImportError(
            'AI schedule analysis is temporarily unavailable right now — please try again shortly',
            status_code=503,
            code='ai_unavailable',
        )

    preferred_model = (current_app.config.get('GEMINI_MODEL') or 'gemini-3.5-flash-lite').strip()
    candidate_models = [preferred_model] + [m for m in GEMINI_FALLBACK_MODELS if m != preferred_model]

    b64_data = base64.b64encode(file_bytes).decode('ascii')
    last_err_msg = 'Gemini AI service could not process the document'
    last_status = 502
    attempted: set[str] = set()
    did_dynamic_discovery = False

    idx = 0
    while idx < len(candidate_models):
        model_name = candidate_models[idx]
        idx += 1
        if model_name in attempted:
            continue
        attempted.add(model_name)

        gen_config: dict = {
            'temperature': 0.0,
            'responseMimeType': 'application/json',
            'responseSchema': response_schema,
        }

        body = {
            'contents': [
                {
                    'role': 'user',
                    'parts': [
                        {
                            'inline_data': {
                                'mime_type': mime_type,
                                'data': b64_data,
                            }
                        },
                        {'text': prompt_text},
                    ],
                }
            ],
            'generationConfig': gen_config,
        }

        url = f'https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent'
        try:
            resp = requests.post(
                url,
                headers={
                    'x-goog-api-key': api_key,
                    'Content-Type': 'application/json',
                },
                json=body,
                timeout=(6, 42),
            )
        except requests.RequestException as exc:
            logger.warning('Gemini network/timeout on %s: %s', model_name, exc)
            last_err_msg = 'Gemini AI request timed out — please click Re-scan to try again'
            last_status = 504
            continue

        if resp.status_code == 404:
            # Model slug retired or unavailable to this key tier; try next candidate or discover live models
            logger.info('Gemini model %s returned 404, trying next active model', model_name)
            if idx >= len(candidate_models) and not did_dynamic_discovery:
                did_dynamic_discovery = True
                for live_m in _discover_live_gemini_flash_models(api_key):
                    if live_m not in attempted:
                        candidate_models.append(live_m)
            last_err_msg = f'Gemini model {model_name} was not found on this API key'
            last_status = 502
            continue

        if resp.status_code in (400, 401, 403):
            err_json = {}
            try:
                err_json = resp.json()
            except ValueError:
                pass
            detail = (
                (err_json.get('error') or {}).get('message')
                or 'Invalid or unauthorized Gemini API key'
            )
            if 'API key not valid' in detail or 'API_KEY_INVALID' in str(err_json) or resp.status_code in (401, 403):
                logger.error('Server GEMINI_API_KEY authentication failed: %s', detail)
                raise ScheduleImportError(
                    'AI schedule analysis is temporarily unavailable — please try again later',
                    status_code=503,
                    code='ai_unavailable',
                )
            last_err_msg = f'Gemini request error: {detail}'
            last_status = 400
            if idx < len(candidate_models):
                continue
            raise ScheduleImportError(last_err_msg, status_code=400)

        if resp.status_code in (429, 500, 502, 503, 504):
            last_status = 429 if resp.status_code == 429 else 503
            last_err_msg = (
                'Gemini API rate limit reached — wait a few seconds and try again'
                if resp.status_code == 429
                else 'Gemini AI service is temporarily experiencing high demand — please retry in a moment'
            )
            if idx >= len(candidate_models) and not did_dynamic_discovery:
                did_dynamic_discovery = True
                for live_m in _discover_live_gemini_flash_models(api_key):
                    if live_m not in attempted:
                        candidate_models.append(live_m)
            continue

        if not resp.ok:
            last_err_msg = f'Gemini API returned HTTP {resp.status_code}'
            continue

        try:
            payload = resp.json()
            candidates = payload.get('candidates') or []
            if not candidates:
                raise ScheduleImportError(
                    'AI could not read text from this file — try a clearer photo or PDF',
                    status_code=422,
                )
            parts = ((candidates[0].get('content') or {}).get('parts')) or []
            json_text = ''
            for part in parts:
                if not part.get('thought') and part.get('text'):
                    json_text = part['text']
            if not json_text and parts:
                json_text = parts[-1].get('text', '')
            cleaned_json = _strip_json_fences(json_text)
            parsed = json.loads(cleaned_json)
            if isinstance(parsed, dict):
                return parsed
        except ScheduleImportError:
            raise
        except Exception as exc:
            logger.warning('Failed to parse Gemini JSON output from %s: %s', model_name, exc)
            last_err_msg = 'AI returned an unreadable schedule format — please click Re-scan'

    raise ScheduleImportError(last_err_msg, status_code=last_status)


# =====================================================================
# Stage 1: Document Discovery (Names, Date Columns, Legend)
# =====================================================================

def analyze_document_overview(
    file_bytes: bytes,
    mime_type: str,
    reference_local_date: date,
) -> dict:
    adapter = current_app.config.get('AI_ANALYZER_ADAPTER')
    if adapter is not None:
        raw = adapter.analyze_overview(
            file_bytes=file_bytes,
            mime_type=mime_type,
            reference_date=reference_local_date.isoformat(),
        )
    else:
        prompt = f"""You are a high-precision schedule and roster document analyzer.
Today's reference local date is {reference_local_date.isoformat()}.

Examine this uploaded schedule image or PDF carefully and return exact JSON matching the schema:

1. `is_schedule_document`: true if this image/PDF contains any work roster, shift table, duty schedule, class timetable, or event schedule; false ONLY if it is completely unrelated to schedules.
2. `has_explicit_legend`: true ONLY if explicit clock hours or a shift time legend/key are visibly printed on the document (e.g. `"E - 7:00AM-3:00PM"`, `"8:00-5:00"`). Set `has_explicit_legend: false` if the document uses shift codes like `AM`, `PM`, `GY`, `D`, `N` WITHOUT printed clock hours and you had to estimate typical shift times.
3. `schedule_format`:
   - `"roster_matrix"` if rows represent people/staff and columns represent dates/days with shift codes (such as hospital nursing duty rosters, retail/corporate shift grids).
   - `"direct_events"` if it lists dated or weekly shifts/classes/events directly rather than a multi-person code matrix.
3. `document_title`: concise title printed on the document (e.g. `"Nursing Staff Schedule (Dialmed)"`).
4. `organization_unit`: hospital/company + unit/department/location if printed (e.g. `"Artificial Kidney Unit (Dialysis Unit) — James L. Gordon Memorial Hospital"`), else `""`.
5. `period_label`: human-readable date period printed on the sheet (e.g. `"December 16–31, 2026"`).
6. `columns`: For `"roster_matrix"` schedules, list EVERY schedule date/day column from left to right in exact visual order (`col_index` starting at 1, `header` as printed like `"16"` or `"Mon 16"`, and exact `iso_date` as `"YYYY-MM-DD"`). Do NOT include non-date columns such as `NAME`, `Total`, `Hours`, or `Sig`. If year is omitted on the sheet, infer the year closest to {reference_local_date.isoformat()}. For `"direct_events"`, return `[]`.
7. `legend`: Extract EVERY shift/status code from the document's LEGEND (or infer codes used in cells if no legend box is printed):
   - Convert start/end times to strict 24-hour `"HH:MM"` format (e.g. `7:00AM-3:00PM` -> `"07:00"` to `"15:00"`, `3:00PM-11:00PM` -> `"15:00"` to `"23:00"`, `11:00PM-7:00AM` -> `"23:00"` to `"07:00"` with `ends_next_day: true`, `7:00PM-7:00AM` -> `"19:00"` to `"07:00"` with `ends_next_day: true`).
   - Fix printed OCR typos like `"7:OOPM"` -> `"19:00"`.
   - CRITICAL: Set `is_work_shift: true` ONLY for active working duty shifts/classes. Set `is_work_shift: false` for ALL Off-Duty (`X`, `OFF`, `RD`), Holiday Off (`HO`), Absent (`A`, `A/O`), and Leave (`EL`, `SL`, `BL`, `ML`, `SLP`, `WL`, `VL`) codes!
8. `people`: Extract EVERY real person who has a schedule in this document, in exact top-to-bottom order (`row_order` 1..N):
   - Put section headers (such as `"NURSES"`, `"TECHNICIAN"`, `"DOCTORS"`) into each person's `group` field — NEVER include section headers as a person!
   - NEVER include summary/tally rows (`"E duty"`, `"L duty"`, `"N duty"`, `"Total"`, `"Headcount"`).
   - NEVER include bottom signatories/approvers (`"Prepared By"`, `"Recommending Approval"`, `"Approved by"`, `"Chief Nurse"`, `"Nurse Supervisor"`) unless they also have an actual scheduled row in the table!
   - Preserve each person's exact printed name spelling (e.g. `"Perez, Britney"`, `"Hershey Fiona Rosales"`).
   - If the document is a personal schedule for 1 unnamed person, return `[{{"name": "My Schedule", "group": "", "row_order": 1}}]`.
"""
        raw = _call_gemini_structured_json(
            file_bytes=file_bytes,
            mime_type=mime_type,
            prompt_text=prompt,
            response_schema=OVERVIEW_RESPONSE_SCHEMA,
            thinking_budget=2048,
        )

    if not raw.get('is_schedule_document', True):
        raise ScheduleImportError(
            'No schedule or shift table was detected in this file — please upload a schedule image or PDF',
            status_code=422,
            code='not_a_schedule',
        )

    people = _sanitize_people_list(raw.get('people') or [])
    if not people:
        people = [{'name': 'My Schedule', 'group': '', 'row_order': 1}]

    legend = _sanitize_legend_list(raw.get('legend') or [])
    columns = _sanitize_columns_list(raw.get('columns') or [])
    fmt = str(raw.get('schedule_format') or 'roster_matrix').strip().lower()
    if fmt not in ('roster_matrix', 'direct_events'):
        fmt = 'roster_matrix' if columns else 'direct_events'

    return {
        'is_schedule_document': True,
        'has_explicit_legend': bool(raw.get('has_explicit_legend', True)),
        'schedule_format': fmt,
        'document_title': str(raw.get('document_title') or '').strip()[:220],
        'organization_unit': str(raw.get('organization_unit') or '').strip()[:220],
        'period_label': str(raw.get('period_label') or '').strip()[:120],
        'columns': columns,
        'legend': legend,
        'people': people,
        'person_schedules': {},
    }


def run_and_persist_overview(doc: ScheduleDocument, tz_offset_minutes: int = 0) -> ScheduleDocument:
    now_local = (utcnow_naive() - timedelta(minutes=tz_offset_minutes)).date()
    file_bytes = read_document_bytes(doc)
    overview = analyze_document_overview(file_bytes, doc.mime_type, now_local)

    doc.document_title = overview['document_title'] or doc.original_filename
    doc.organization_unit = overview['organization_unit']
    doc.period_label = overview['period_label']
    doc.analysis_status = 'analyzed'
    doc.analysis_error = ''
    doc.set_analysis_data(overview)
    doc.updated_at = utcnow_naive()
    db.session.commit()
    return doc


# =====================================================================
# Stage 2: Laser-Focused Person Schedule Extraction & Chronology Filter
# =====================================================================

def _resolve_entries_for_person(
    *,
    raw_entries: list,
    legend: list[dict],
    columns: list[dict],
    tz_offset_minutes: int,
    document_title: str,
    organization_unit: str,
    person_name: str,
) -> dict:
    legend_by_code: dict[str, dict] = {}
    for leg in legend:
        c = (leg.get('code') or '').strip().upper()
        if c:
            legend_by_code[c] = leg

    col_date_by_header: dict[str, str] = {}
    for col in columns:
        hdr = (col.get('header') or '').strip().upper()
        if hdr and col.get('iso_date'):
            col_date_by_header[hdr] = col['iso_date']

    now_utc = utcnow_naive()
    now_local = now_utc - timedelta(minutes=tz_offset_minutes)

    resolved: list[dict] = []
    upcoming_count = 0
    past_skipped_count = 0
    off_duty_skipped_count = 0
    work_shifts_total = 0

    for idx, item in enumerate(raw_entries or []):
        if not isinstance(item, dict):
            continue

        raw_iso = str(item.get('iso_date') or '').strip()[:10]
        col_hdr = str(item.get('column_header') or '').strip()
        if not raw_iso and col_hdr:
            raw_iso = col_date_by_header.get(col_hdr.upper(), '')

        try:
            entry_date = date.fromisoformat(raw_iso)
        except ValueError:
            continue

        raw_code = re.sub(r'\s+', ' ', str(item.get('code') or '')).strip()
        norm_code = raw_code.upper()
        base_code = norm_code.rstrip('*†#? ')
        leg = legend_by_code.get(norm_code) or legend_by_code.get(base_code)

        raw_label = re.sub(r'\s+', ' ', str(item.get('label') or '')).strip()
        label = (leg.get('label') if leg and leg.get('label') else raw_label) or raw_code or 'Scheduled Shift'

        # Double-layer Off-Duty / Leave enforcement
        is_work = bool(leg['is_work_shift']) if leg is not None else bool(item.get('is_work_shift', True))
        if is_strictly_off_or_leave(norm_code, label) or is_strictly_off_or_leave(raw_code, raw_label):
            is_work = False

        all_day = bool(leg.get('all_day')) if leg is not None else bool(item.get('all_day', False))
        start_24 = normalize_time_24h(str(item.get('start_time_24h') or ''))
        end_24 = normalize_time_24h(str(item.get('end_time_24h') or ''))

        if leg is not None and leg.get('start_time_24h') and leg.get('end_time_24h'):
            start_24 = leg['start_time_24h']
            end_24 = leg['end_time_24h']
        elif (not start_24 or not end_24) and raw_code:
            inline_m = INLINE_RANGE_RE.search(_clean_ocr_time_str(raw_code))
            if inline_m:
                start_24 = start_24 or normalize_time_24h(inline_m.group(1))
                end_24 = end_24 or normalize_time_24h(inline_m.group(2))

        if not is_work:
            off_duty_skipped_count += 1
            resolved.append({
                'entry_key': f'{entry_date.isoformat()}|{norm_code or "OFF"}|{idx}',
                'iso_date': entry_date.isoformat(),
                'column_header': col_hdr or str(entry_date.day),
                'code': raw_code or 'OFF',
                'label': label,
                'is_work_shift': False,
                'all_day': True,
                'start_time': f'{entry_date.isoformat()}T00:00:00',
                'end_time': f'{entry_date.isoformat()}T23:59:59',
                'ends_next_day': False,
                'status': 'off_duty',
                'importable': False,
                'skip_reason': 'Off-duty / Leave (skipped)',
                'notes': str(item.get('notes') or '').strip()[:160],
                'location': organization_unit,
            })
            continue

        work_shifts_total += 1
        start_t = parse_hhmm(start_24)
        end_t = parse_hhmm(end_24)

        if not start_t or not end_t:
            all_day = True
            start_dt = datetime.combine(entry_date, dt_time(0, 0, 0))
            end_dt = datetime.combine(entry_date, dt_time(23, 59, 59))
            ends_next_day = False
        else:
            all_day = False
            start_dt = datetime.combine(entry_date, start_t)
            ends_next_day = bool(
                (leg and leg.get('ends_next_day'))
                or item.get('ends_next_day')
                or (end_24 <= start_24)
            )
            end_date = entry_date + timedelta(days=1) if ends_next_day else entry_date
            end_dt = datetime.combine(end_date, end_t)
            if end_dt <= start_dt:
                end_dt = start_dt + timedelta(hours=8)

        # Future-only evaluation in user's local timezone
        if all_day:
            is_past = entry_date < now_local.date()
        else:
            start_utc = local_to_utc_naive(start_dt, tz_offset_minutes)
            is_past = start_utc < (now_utc - timedelta(seconds=5))

        if is_past:
            status = 'past'
            importable = False
            skip_reason = 'Past date (skipped)'
            past_skipped_count += 1
        else:
            status = 'upcoming'
            importable = True
            skip_reason = ''
            upcoming_count += 1

        # Build crisp shift title
        clean_title = label
        if raw_code and len(raw_code) <= 6 and f'({raw_code})' not in clean_title.upper():
            if clean_title.upper() == raw_code.upper():
                clean_title = f'Shift {raw_code}'
            else:
                clean_title = f'{clean_title} ({raw_code})'

        entry_key = f'{entry_date.isoformat()}|{norm_code or clean_title}|{idx}'
        resolved.append({
            'entry_key': entry_key,
            'iso_date': entry_date.isoformat(),
            'column_header': col_hdr or str(entry_date.day),
            'code': raw_code,
            'label': clean_title,
            'is_work_shift': True,
            'all_day': all_day,
            'start_time': start_dt.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': end_dt.strftime('%Y-%m-%dT%H:%M:%S'),
            'start_time_24h': start_dt.strftime('%H:%M'),
            'end_time_24h': end_dt.strftime('%H:%M'),
            'ends_next_day': ends_next_day,
            'status': status,
            'importable': importable,
            'skip_reason': skip_reason,
            'notes': str(item.get('notes') or '').strip()[:160],
            'location': organization_unit,
        })

    resolved.sort(key=lambda e: (e['iso_date'], 0 if e['is_work_shift'] else 1, e['start_time']))

    return {
        'person_name': person_name,
        'short_name': friendly_short_name(person_name),
        'entries': resolved,
        'summary': {
            'total_entries': len(resolved),
            'work_shifts_total': work_shifts_total,
            'upcoming_importable_count': upcoming_count,
            'past_skipped_count': past_skipped_count,
            'off_duty_skipped_count': off_duty_skipped_count,
        },
    }


def extract_person_schedule(
    doc: ScheduleDocument,
    selected_name: str,
    tz_offset_minutes: int = 0,
    force_refresh: bool = False,
) -> dict:
    if doc.analysis_status != 'analyzed':
        doc = run_and_persist_overview(doc, tz_offset_minutes=tz_offset_minutes)

    analysis = doc.get_analysis_data()
    people: list[dict] = analysis.get('people') or []
    legend: list[dict] = analysis.get('legend') or []
    columns: list[dict] = analysis.get('columns') or []
    schedule_format = analysis.get('schedule_format') or 'roster_matrix'

    clean_req = (selected_name or '').strip()
    if not clean_req:
        raise ScheduleImportError('Please select a name from the dropdown', status_code=400)

    matched_person = None
    matched_idx = -1
    for idx, p in enumerate(people):
        if p.get('name', '').strip().lower() == clean_req.lower():
            matched_person = p
            matched_idx = idx
            break

    if matched_person is None:
        raise ScheduleImportError(
            f'"{clean_req}" was not found in the detected names for this schedule',
            status_code=404,
        )

    canonical_name = matched_person['name']
    cache_map = analysis.get('person_schedules')
    if not isinstance(cache_map, dict):
        cache_map = {}

    cached_raw = cache_map.get(canonical_name)
    if cached_raw and isinstance(cached_raw, dict) and not force_refresh:
        raw_payload = cached_raw
    else:
        file_bytes = read_document_bytes(doc)
        row_above = people[matched_idx - 1]['name'] if matched_idx > 0 else 'TOP OF TABLE (first person row)'
        row_below = (
            people[matched_idx + 1]['name']
            if 0 <= matched_idx < len(people) - 1
            else 'BOTTOM OF PERSON LIST (last person row before totals/footer)'
        )

        adapter = current_app.config.get('AI_ANALYZER_ADAPTER')
        if adapter is not None:
            raw_payload = adapter.extract_person(
                file_bytes=file_bytes,
                mime_type=doc.mime_type,
                person_name=canonical_name,
                analysis=analysis,
            )
        else:
            cols_json = json.dumps(columns, ensure_ascii=False)
            legend_json = json.dumps(legend, ensure_ascii=False)
            prompt = f"""You are extracting the exact personal schedule for ONE specific person from this schedule document with 100% column-level precision.

TARGET PERSON: "{canonical_name}"
GROUP / SECTION: "{matched_person.get('group') or 'N/A'}"
ROW POSITION ANCHORS:
- Row #{matched_idx + 1} out of {len(people)} people
- Directly BELOW: "{row_above}"
- Directly ABOVE: "{row_below}"

DOCUMENT FORMAT: "{schedule_format}"
DETECTED DATE COLUMNS (in exact left-to-right visual order):
{cols_json}

DETECTED SHIFT LEGEND:
{legend_json}

STRICT EXTRACTION RULES:
1. Locate "{canonical_name}"'s exact row using the row above ("{row_above}") and row below ("{row_below}") so you NEVER drift onto an adjacent person's row, even if the photographed paper is curved or angled.
2. If `DOCUMENT FORMAT` is `"roster_matrix"`:
   - Read EVERY single column in `DETECTED DATE COLUMNS` from left to right, tracing straight down from each column header (using shaded weekend columns and vertical grid lines as alignment anchors) into "{canonical_name}"'s cell.
   - Return one entry per date column with the exact `iso_date`, `column_header`, and cell `code`.
   - If a cell has a handwritten correction or crossed-out symbol replaced by a new letter (e.g. crossed-out letter turned into `X`, or handwritten `L`), output the FINAL corrected code and note `"Handwritten update"` in `notes`.
   - Read the printed `Total` hours/shifts column at the right end of "{canonical_name}"'s row into `row_total_printed`, and verify that your count of working shifts matches that total!
3. If `DOCUMENT FORMAT` is `"direct_events"`:
   - Extract every scheduled shift, class, or duty belonging to "{canonical_name}" with exact `iso_date` ("YYYY-MM-DD"), 24-hour `start_time_24h` ("HH:MM"), `end_time_24h` ("HH:MM"), and `ends_next_day`.
4. Mark ALL Off-Duty (`X`, `OFF`, `RD`), Holiday Off (`HO`), Absent (`A`, `A/O`), and Leave (`EL`, `SL`, `BL`, `ML`, `SLP`, `WL`, `VL`) cells with `is_work_shift: false`. Mark ONLY active working shifts with `is_work_shift: true`.
"""
            raw_payload = _call_gemini_structured_json(
                file_bytes=file_bytes,
                mime_type=doc.mime_type,
                prompt_text=prompt,
                response_schema=PERSON_SCHEDULE_RESPONSE_SCHEMA,
                thinking_budget=4096,
            )

        cache_map[canonical_name] = {
            'person_name': canonical_name,
            'row_total_printed': str(raw_payload.get('row_total_printed') or '').strip()[:40],
            'verification_note': str(raw_payload.get('verification_note') or '').strip()[:240],
            'entries': raw_payload.get('entries') or [],
        }
        analysis['person_schedules'] = cache_map
        doc.set_analysis_data(analysis)
        doc.updated_at = utcnow_naive()
        db.session.commit()
        raw_payload = cache_map[canonical_name]

    resolved = _resolve_entries_for_person(
        raw_entries=raw_payload.get('entries') or [],
        legend=legend,
        columns=columns,
        tz_offset_minutes=tz_offset_minutes,
        document_title=doc.document_title or doc.original_filename,
        organization_unit=doc.organization_unit or '',
        person_name=canonical_name,
    )
    resolved['row_total_printed'] = raw_payload.get('row_total_printed') or ''
    resolved['verification_note'] = raw_payload.get('verification_note') or ''
    resolved['document'] = doc.to_dict(include_details=False)
    return resolved


def update_document_legend_times(doc: ScheduleDocument, updates: list[dict]) -> ScheduleDocument:
    """
    Persist user-edited start/end times for shift codes in `doc.analysis_json['legend']`.
    Automatically recomputes `ends_next_day` when `end_time_24h < start_time_24h`.
    """
    if not isinstance(updates, list) or not updates:
        raise ScheduleImportError('No shift time updates were provided', status_code=400)

    analysis = doc.get_analysis_data()
    legend: list[dict] = analysis.get('legend') or []
    if not legend:
        raise ScheduleImportError('This schedule does not have shift legend codes to update', status_code=400)

    updates_by_code: dict[str, dict] = {}
    for item in updates:
        if not isinstance(item, dict):
            continue
        code = re.sub(r'\s+', ' ', str(item.get('code') or '')).strip().upper()
        if not code:
            continue
        start_24 = normalize_time_24h(str(item.get('start_time_24h') or ''))
        end_24 = normalize_time_24h(str(item.get('end_time_24h') or ''))
        if not start_24 or not end_24:
            raise ScheduleImportError(
                f'Please provide valid start and end times for shift "{code}"',
                status_code=400,
            )
        if start_24 == end_24:
            raise ScheduleImportError(
                f'Shift "{code}" start and end time cannot be identical ({start_24})',
                status_code=400,
            )
        updates_by_code[code] = {
            'start_time_24h': start_24,
            'end_time_24h': end_24,
            'ends_next_day': end_24 < start_24,
        }

    if not updates_by_code:
        raise ScheduleImportError('No valid shift code times were provided', status_code=400)

    changed = False
    for leg in legend:
        code = (leg.get('code') or '').strip().upper()
        if code in updates_by_code and leg.get('is_work_shift'):
            upd = updates_by_code[code]
            leg['start_time_24h'] = upd['start_time_24h']
            leg['end_time_24h'] = upd['end_time_24h']
            leg['all_day'] = False
            leg['ends_next_day'] = upd['ends_next_day']
            changed = True

    if not changed:
        raise ScheduleImportError('No matching active work shift codes were found to update', status_code=400)

    analysis['legend'] = legend
    doc.set_analysis_data(analysis)
    doc.updated_at = utcnow_naive()
    db.session.commit()
    return doc


def clamp_valid_reminder_for_shift(
    *,
    start_dt: datetime,
    all_day: bool,
    desired_reminder: int,
    tz_offset_minutes: int,
) -> int:
    """
    Ensure an upcoming shift never fails batch import just because its selected
    reminder lead-time has already passed (e.g. shift starts in 20m with a 60m lead).
    Steps down gracefully to the largest valid reminder lead-time.
    """
    if desired_reminder < 0:
        return -1

    now_utc = utcnow_naive()
    now_local = now_utc - timedelta(minutes=tz_offset_minutes)

    if all_day:
        if start_dt.date() <= now_local.date():
            return -1
        start_utc = local_to_utc_naive(start_dt, tz_offset_minutes)
        if start_utc - timedelta(minutes=desired_reminder) >= now_utc - timedelta(seconds=20):
            return desired_reminder
        return -1

    start_utc = local_to_utc_naive(start_dt, tz_offset_minutes)
    if start_utc - timedelta(minutes=desired_reminder) >= now_utc - timedelta(seconds=20):
        return desired_reminder

    for fallback in (120, 60, 30, 15, 10, 5, 1, 0):
        if fallback <= desired_reminder and (start_utc - timedelta(minutes=fallback)) >= now_utc - timedelta(seconds=20):
            return fallback
    return -1
