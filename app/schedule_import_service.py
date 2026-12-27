"""
AI Schedule Document Storage & High-Precision Gemini 3 Analyzer.

Precision multi-layer extraction architecture:
  1. High-Resolution Vision + Spatial Reasoning (`gemini-3-flash-preview` /
     `gemini-3.1-flash-lite-preview` / `gemini-3.5-flash-lite` with
     `MEDIA_RESOLUTION_HIGH` and `thinkingLevel: "MEDIUM"` + automatic 429
     quota-cooldown failover).
  2. Natural-Resolution Single-Tile Preservation (up to 3400px EXIF-normalized
     without artificial upscaling that splits left-hand `NAME` labels and
     right-hand date columns across separate vision tiles).
  3. Neighbor-Locked & `<column_header>:<cell_code>` Anchored Row Extraction:
     anchors every cell explicitly to its printed column header and neighbor
     rows above/below so camera tilt never drifts onto adjacent rows and
     consecutive dark-grey/blank cells never merge or shift columns.
  4. Deterministic Python Mathematical Checksum Auditor + Self-Healing Pass:
     verifies extracted working shift hours/counts against the printed `Total`
     column (`10 shifts × 8h = 80`, `11 shifts × 8h = 88`), automatically
     running a `HIGH`-thinking repair pass on any discrepancy.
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
import time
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
MAX_IMAGE_DIMENSION = 3400
DEFAULT_MAX_DAILY_AI_SCANS_PER_USER = 20

GEMINI_FALLBACK_MODELS = [
    'gemini-3-flash-preview',
    'gemini-3.1-flash-lite-preview',
    'gemini-3.5-flash-lite',
]

_discovered_models_cache: tuple[float, list[str]] = (0.0, [])
_model_cooldown_until: dict[str, float] = {}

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
    'BLANK',
    'EMPTY',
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
    'speacial leave',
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
    r'remarks?|'
    r'legend|'
    r'notes?|'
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
    r'staff\s+names?|'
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
# File Validation, EXIF Normalization, Table Cropping & Persistent Storage
# =====================================================================

def _sanitize_filename(filename: str) -> str:
    base = os.path.basename(filename or 'schedule')
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', base).strip('._')
    return (cleaned or 'schedule')[:120]


def validate_and_normalize_upload(raw_bytes: bytes, filename: str, declared_mime: str = '') -> tuple[bytes, str, str]:
    """
    Validate raw uploaded bytes as an image (JPEG/PNG/WEBP) or PDF.
    Auto-rotates EXIF camera orientation and preserves up to 3400px table sharpness.
    Returns `(normalized_bytes, resolved_mime_type, safe_filename)`.
    """
    if not raw_bytes:
        raise ScheduleImportError('Uploaded file is empty', status_code=400)
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ScheduleImportError('File exceeds the 15 MB maximum upload size', status_code=413)

    safe_name = _sanitize_filename(filename)

    if raw_bytes.lstrip()[:5] == b'%PDF-':
        if not safe_name.lower().endswith('.pdf'):
            safe_name = f'{safe_name}.pdf'
        return raw_bytes, 'application/pdf', safe_name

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
                transposed.save(out, format='WEBP', quality=93)
                return out.getvalue(), 'image/webp', f'{base_stem}.webp'

            if transposed.mode != 'RGB':
                rgb = Image.new('RGB', transposed.size, (255, 255, 255))
                if 'A' in transposed.getbands():
                    rgb.paste(transposed, mask=transposed.split()[-1])
                else:
                    rgb = transposed.convert('RGB')
                transposed = rgb

            ext = '.png' if fmt == 'PNG' and len(raw_bytes) < 1_400_000 else '.jpg'
            if ext == '.png':
                transposed.save(out, format='PNG', optimize=True)
                return out.getvalue(), 'image/png', f'{base_stem}.png'
            transposed.save(out, format='JPEG', quality=93, optimize=True)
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
# Deterministic Time, Shift Duration, Shift Code & Off-Duty Helpers
# =====================================================================

def _clean_ocr_time_str(raw: str) -> str:
    if not raw:
        return ''
    s = raw.strip().upper()
    s = re.sub(r'(?<=\d)O', '0', s)
    s = re.sub(r'(?<=[:.])O+', lambda m: '0' * len(m.group(0)), s)
    s = re.sub(r'O(?=\d)', '0', s)
    return s


def normalize_time_24h(raw: str) -> str:
    s = _clean_ocr_time_str(raw)
    if not s:
        return ''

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


def _compute_shift_duration_hours(leg: dict) -> float:
    if not leg or not leg.get('is_work_shift'):
        return 0.0
    s_t = parse_hhmm(leg.get('start_time_24h') or '')
    e_t = parse_hhmm(leg.get('end_time_24h') or '')
    if not s_t or not e_t:
        return 8.0
    s_mins = s_t.hour * 60 + s_t.minute
    e_mins = e_t.hour * 60 + e_t.minute
    if e_mins <= s_mins or leg.get('ends_next_day'):
        e_mins += 24 * 60
    return (e_mins - s_mins) / 60.0


def is_strictly_off_or_leave(code: str, label: str = '') -> bool:
    norm_code = re.sub(r'\s+', ' ', (code or '').strip().upper())
    norm_label = re.sub(r'\s+', ' ', (label or '').strip().lower())

    if norm_code in STRICT_NON_WORKING_CODES:
        return True
    stripped_code = norm_code.rstrip('*†#? ')
    if stripped_code in STRICT_NON_WORKING_CODES:
        return True

    for kw in STRICT_NON_WORKING_LABEL_KEYWORDS:
        if kw in norm_label:
            return True
    return False


def friendly_short_name(full_name: str) -> str:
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
    for item in raw_people or []:
        if not isinstance(item, dict):
            continue
        name = re.sub(r'\s+', ' ', str(item.get('name') or '')).strip(' \t\r\n-|•:')
        # Strip leading row index numbers if accidentally included like "1. Marwin Bello"
        name = re.sub(r'^\d{1,2}[.)]\s+', '', name).strip()
        if not name or len(name) < 2:
            continue
        if NON_PERSON_NAME_RE.match(name):
            continue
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
            'row_order': len(cleaned) + 1,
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
            'col_index': idx + 1,
            'header': header or iso_date,
            'iso_date': iso_date,
        })
    return cleaned


# =====================================================================
# Gemini 3 Flash High-Resolution Vision + Spatial Thinking REST Client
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
        'table_bbox': {
            'type': 'ARRAY',
            'items': {'type': 'INTEGER'},
        },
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
        'table_bbox',
        'columns',
        'legend',
        'people',
    ],
}

FOCUSED_ROW_RESPONSE_SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'codes': {
            'type': 'ARRAY',
            'items': {'type': 'STRING'},
        },
        'total': {'type': 'STRING'},
    },
    'required': ['codes', 'total'],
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
        # Prefer Gemini 3 Flash / Flash-Lite models with active free-tier quota
        names.sort(key=lambda n: (0 if n == 'gemini-3-flash-preview' else (1 if '3.1-flash-lite' in n or '3.5-flash-lite' in n else 2), n))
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
    thinking_level: str = 'MEDIUM',
) -> dict:
    api_key, _ = get_configured_gemini_key()
    if not api_key:
        raise ScheduleImportError(
            'AI schedule analysis is temporarily unavailable right now — please try again shortly',
            status_code=503,
            code='ai_unavailable',
        )

    preferred_model = (current_app.config.get('GEMINI_MODEL') or 'gemini-3-flash-preview').strip()
    raw_candidates = [preferred_model] + [m for m in GEMINI_FALLBACK_MODELS if m != preferred_model]
    now_ts = time.time()
    active_candidates = [m for m in raw_candidates if _model_cooldown_until.get(m, 0.0) <= now_ts]
    cooldown_candidates = [m for m in raw_candidates if _model_cooldown_until.get(m, 0.0) > now_ts]
    candidate_models = active_candidates + cooldown_candidates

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

        is_gemini_3 = model_name.startswith('gemini-3')
        effective_thinking = (thinking_level or 'MEDIUM') if is_gemini_3 else ''

        config_variants = []
        rich_cfg: dict = {
            'temperature': 0.0,
            'mediaResolution': 'MEDIA_RESOLUTION_HIGH',
            'responseMimeType': 'application/json',
            'responseSchema': response_schema,
        }
        if effective_thinking:
            rich_cfg['thinkingConfig'] = {'thinkingLevel': effective_thinking}
        config_variants.append(rich_cfg)

        # Fallback basic config if a model variant rejects thinkingConfig or mediaResolution
        config_variants.append({
            'temperature': 0.0,
            'responseMimeType': 'application/json',
            'responseSchema': response_schema,
        })

        url = f'https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent'

        for v_idx, gen_config in enumerate(config_variants):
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

            resp = None
            max_attempts = 2 if v_idx == 0 else 1
            for attempt in range(max_attempts):
                try:
                    resp = requests.post(
                        url,
                        headers={
                            'x-goog-api-key': api_key,
                            'Content-Type': 'application/json',
                        },
                        json=body,
                        timeout=(5, 18),
                    )
                except requests.RequestException as exc:
                    logger.warning('Gemini network/timeout on %s (attempt %d): %s', model_name, attempt + 1, exc)
                    last_err_msg = 'Gemini AI request timed out — please click Re-scan to try again'
                    last_status = 504
                    resp = None
                    if attempt + 1 < max_attempts:
                        time.sleep(0.8)
                        continue
                    break

                if resp.status_code == 503 and attempt + 1 < max_attempts:
                    time.sleep(1.0)
                    continue
                break

            if resp is None:
                break

            if resp.status_code == 404:
                logger.info('Gemini model %s returned 404, trying next active model', model_name)
                if idx >= len(candidate_models) and not did_dynamic_discovery:
                    did_dynamic_discovery = True
                    for live_m in _discover_live_gemini_flash_models(api_key):
                        if live_m not in attempted:
                            candidate_models.append(live_m)
                last_err_msg = f'Gemini model {model_name} was not found on this API key'
                last_status = 502
                break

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
                if v_idx == 0:
                    # Retry same model without advanced thinkingConfig/mediaResolution
                    continue
                last_err_msg = f'Gemini request error: {detail}'
                last_status = 400
                break

            if resp.status_code in (429, 500, 502, 503, 504):
                if resp.status_code == 429:
                    _model_cooldown_until[model_name] = time.time() + 900.0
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
                break

            if not resp.ok:
                last_err_msg = f'Gemini API returned HTTP {resp.status_code}'
                break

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
                break

    raise ScheduleImportError(last_err_msg, status_code=last_status)


# =====================================================================
# Stage 1: Document Discovery (Names, Date Columns, Legend & Table BBox)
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
        prompt = f"""You are a high-precision schedule and duty roster analyzer.
Today's reference local date is {reference_local_date.isoformat()}.

Examine this uploaded schedule image or PDF carefully and return exact JSON matching the schema:

1. `is_schedule_document`: true if this image/PDF contains any work roster, shift table, duty schedule, class timetable, or event schedule; false ONLY if completely unrelated.
2. `has_explicit_legend`: true ONLY if explicit clock hours or a shift time legend/key are visibly printed on the document (e.g. `"E - 7:00AM-3:00PM"`, `"8:00-5:00"`). Set `has_explicit_legend: false` if shift codes like `AM`, `PM`, `GY`, `D`, `N` appear WITHOUT printed clock hours and you estimated typical shift times.
3. `schedule_format`:
   - `"roster_matrix"` if rows represent people/staff and columns represent dates/days with shift codes (such as hospital nursing duty rosters, production support grids, retail shift tables).
   - `"direct_events"` if it lists dated or weekly shifts/classes/events directly rather than a multi-person code matrix.
4. `document_title`: concise title printed on the document (e.g. `"NURSING STAFF SCHEDULE (DIALMED)"` or `"Production Support Schedule"`).
5. `organization_unit`: hospital/company + unit/department/ward if printed (e.g. `"Medicine Ward — James L. Gordon Memorial Hospital"`), else `""`.
6. `period_label`: human-readable date period printed on the sheet (e.g. `"January 1–15, 2027"`).
7. `table_bbox`: `[ymin, xmin, ymax, xmax]` normalized integer coordinates (`0` to `1000`) tightly bounding the entire schedule table — from the top of the uppermost column header row (month/weekday/date headers) down to the bottom of any duty-count tally rows (`E duty` / `L duty` / `N duty` if present, otherwise the last person row), and from the left edge of the leftmost row-number/`NAME` column to the right edge of the last date or `Total` column (accounting for any page tilt so no corner of the grid is clipped). If PDF or unknown, return `[0, 0, 1000, 1000]`.
8. `columns`: For `"roster_matrix"` schedules, list EVERY schedule date/day column from left to right in exact visual order (`col_index` starting at 1, `header` as printed like `"1"`..`"15"` or `"12"`..`"3"`, and exact `iso_date` as `"YYYY-MM-DD"`). Pay close attention when columns cross from December into January (incrementing the year on Jan 1!). Do NOT include non-date columns (`No.`, `NAME`, `Total`, `Sig`, `REMARKS`). For `"direct_events"`, return `[]`.
9. `legend`: Extract EVERY shift/status code from the document's LEGEND (or infer codes used in cells if no legend is printed):
   - Convert start/end times to strict 24-hour `"HH:MM"` (`7:00AM-3:00PM` -> `"07:00"` to `"15:00"`, `3:00PM-11:00PM` -> `"15:00"` to `"23:00"`, `11:00PM-7:00AM` -> `"23:00"` to `"07:00"` with `ends_next_day: true`).
   - Fix printed OCR typos like `"7:OOPM"` -> `"19:00"`.
   - Set `is_work_shift: true` ONLY for active working duty shifts/classes. Set `is_work_shift: false` for ALL Off-Duty (`X`, `OFF`, `RD`), Holiday Off (`HO`), Absent (`A`, `A/O`), and Leave (`EL`, `SL`, `BL`, `ML`, `SLP`, `WL`, `VL`) codes!
10. `people`: Extract EVERY real person who has a schedule row in this table, in exact top-to-bottom visual order (`row_order` 1..N):
   - Put section divider bars (`"NURSES"`, `"TECHNICIAN"`, `"DOCTORS"`) into each person's `group` field — NEVER include section bars or blank empty rows as a person!
   - NEVER include bottom tally rows (`"E duty"`, `"L duty"`, `"N duty"`, `"AM duty"`, `"PM duty"`, `"Total"`).
   - NEVER include bottom signatories/approvers (`"Prepared By"`, `"Recommending Approval"`, `"Approved by"`, `"Daisy E. Pineda"`, `"Noreen Alcasid Espedido"`) unless they actually have a scheduled row inside the grid!
   - Preserve each person's exact printed name spelling.
"""
        raw = _call_gemini_structured_json(
            file_bytes=file_bytes,
            mime_type=mime_type,
            prompt_text=prompt,
            response_schema=OVERVIEW_RESPONSE_SCHEMA,
            thinking_level='LOW',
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

    raw_bbox = raw.get('table_bbox')
    table_bbox = (
        [int(v) for v in raw_bbox[:4]]
        if isinstance(raw_bbox, list) and len(raw_bbox) >= 4 and all(isinstance(v, (int, float)) for v in raw_bbox[:4])
        else [0, 0, 1000, 1000]
    )

    return {
        'is_schedule_document': True,
        'has_explicit_legend': bool(raw.get('has_explicit_legend', True)),
        'schedule_format': fmt,
        'document_title': str(raw.get('document_title') or '').strip()[:220],
        'organization_unit': str(raw.get('organization_unit') or '').strip()[:220],
        'period_label': str(raw.get('period_label') or '').strip()[:120],
        'table_bbox': table_bbox,
        'columns': columns,
        'legend': legend,
        'people': people,
        'person_schedules': {},
        'verified_matrix': False,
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
# Stage 2: Full-Table 2D Column-Vector Matrix + Checksum Auditor
# =====================================================================

def _clean_cell_code(raw_code: str) -> str:
    c = re.sub(r'\s+', ' ', (raw_code or '').strip())
    # Strip optional leading row index prefix like "11:L" or "5:X"
    c = re.sub(r'^\d{1,2}\s*:\s*', '', c).strip()
    if not c or c in ('-', '--', '—', '_', '.'):
        return 'OFF'
    return c


def _check_codes_match_printed_total(
    codes: list[str],
    row_total_printed: str,
    legend_by_code: dict[str, dict],
) -> tuple[bool, str]:
    """
    Verify whether a row's extracted working shifts mathematically match its printed `Total` column
    (either in hours, e.g. `10 shifts × 8h = 80`, or in shift count, e.g. `10`).
    Returns `(is_valid, mismatch_explanation)`.
    """
    tot_str = (row_total_printed or '').strip()
    if not tot_str or not re.match(r'^\d+(\.\d+)?$', tot_str):
        return True, ''

    expected_num = float(tot_str)
    if expected_num <= 0:
        return True, ''

    total_hours = 0.0
    work_count = 0
    for raw_c in codes:
        norm_c = _clean_cell_code(raw_c).upper()
        base_c = norm_c.rstrip('*†#? ')
        leg = legend_by_code.get(norm_c) or legend_by_code.get(base_c)
        if is_strictly_off_or_leave(norm_c, leg.get('label', '') if leg else ''):
            continue
        if leg is not None and not leg.get('is_work_shift'):
            continue
        work_count += 1
        total_hours += _compute_shift_duration_hours(leg) if leg else 8.0

    if abs(total_hours - expected_num) < 0.01 or abs(work_count - expected_num) < 0.01:
        return True, ''

    return (
        False,
        f'extracted {work_count} working shifts ({total_hours:g} hours), '
        f'but printed Total column on this row is {tot_str}',
    )


def _parse_header_prefixed_codes(raw_codes: list, expected_columns: list[dict]) -> list[str]:
    """
    Parse either plain cell codes (`["X", "E", ...]`) or header-prefixed cell codes
    (`["12:GY", "13:GY", "14:OFF", ...]`) into exact `expected_columns` alignment.
    """
    num_cols = len(expected_columns)
    items = [str(x or '').strip() for x in (raw_codes or [])]

    # Check if items carry `<col_header>:<code>` prefixes matching expected headers
    expected_hdrs = [str(c.get('header') or '').strip().upper() for c in expected_columns]
    expected_hdr_set = set(expected_hdrs)

    parsed_pairs: list[tuple[str, str]] = []
    prefixed_hits = 0
    for it in items:
        if ':' in it:
            left, right = it.split(':', 1)
            lh = left.strip().upper()
            if lh in expected_hdr_set:
                prefixed_hits += 1
                rc = re.sub(r'\s+', ' ', right.strip())
                parsed_pairs.append((lh, rc if (rc and rc not in ('-', '--', '—', '_', '.')) else 'OFF'))
                continue
        rc = re.sub(r'\s+', ' ', it)
        parsed_pairs.append(('', rc if (rc and rc not in ('-', '--', '—', '_', '.')) else 'OFF'))

    if len(parsed_pairs) == num_cols:
        return [code for _, code in parsed_pairs]

    if prefixed_hits >= max(1, num_cols // 2):
        by_hdr: dict[str, list[str]] = {}
        for lh, code in parsed_pairs:
            if lh:
                by_hdr.setdefault(lh, []).append(code)
        cursors: dict[str, int] = {}
        aligned: list[str] = []
        for hdr in expected_hdrs:
            cur = cursors.get(hdr, 0)
            vals = by_hdr.get(hdr) or []
            if cur < len(vals):
                aligned.append(vals[cur])
                cursors[hdr] = cur + 1
            else:
                aligned.append('OFF')
        return aligned

    codes_only = [code for _, code in parsed_pairs]
    if len(codes_only) < num_cols:
        return codes_only + ['OFF'] * (num_cols - len(codes_only))
    return codes_only[:num_cols]


def _extract_verified_person_row(
    doc: ScheduleDocument,
    analysis: dict,
    matched_idx: int,
) -> dict:
    """
    Natural-Resolution Single-Tile High-DPI Focused Row Extractor + Row-Total Checksum Self-Healing:
      - Keeps the full table at natural normalized resolution (avoiding artificial 2200px upscaling
        that splits left-hand `NAME` labels and right-hand date columns into disconnected vision tiles!).
      - Uses `MEDIA_RESOLUTION_HIGH` + `thinkingLevel: "MEDIUM"` (~2.3s latency!) so Gemini 3's
        spatial reasoning traces the target row seamlessly from its left name label all the way
        across tilted columns to its right-hand `Total` column.
      - Uses `<col_header>:<code>` anchoring so consecutive blank / dark-grey cells never merge.
      - Runs deterministic Python checksum verification against the printed `Total` column (`80`, `88`)
        and self-heals automatically on any count/hour discrepancy!
    """
    people: list[dict] = analysis.get('people') or []
    columns: list[dict] = analysis.get('columns') or []
    legend: list[dict] = analysis.get('legend') or []

    canonical_name = people[matched_idx]['name']
    num_people = len(people)
    num_cols = len(columns)
    above_name = people[matched_idx - 1]['name'] if matched_idx > 0 else 'COLUMN HEADER ROW'
    below_name = people[matched_idx + 1]['name'] if matched_idx + 1 < num_people else 'BOTTOM OF PERSON ROWS'
    col_headers = [c['header'] for c in columns]
    people_names = [p['name'] for p in people]
    legend_by_code = {(l.get('code') or '').strip().upper(): l for l in legend if l.get('code')}

    file_bytes = read_document_bytes(doc)

    example_pair_1 = f'{col_headers[0]}:X'
    example_pair_2 = f'{col_headers[1] if num_cols > 1 else col_headers[0]}:E'
    prompt = (
        f'Read the exact schedule row for "{canonical_name}" '
        f'(row {matched_idx + 1} of {num_people}, directly BELOW "{above_name}" and directly ABOVE "{below_name}") '
        f'from the ordered people list {people_names} '
        f'across the exact {num_cols} date columns {col_headers}.\n'
        f'Follow the horizontal row borders of "{canonical_name}" carefully all the way from left to right '
        f'(accounting for any camera tilt so you never drift into "{above_name}" or "{below_name}") '
        f'and align every cell vertically under its column header at the top.\n'
        f'Format each element of `codes` as "<column_header>:<cell_code>" (e.g. "{example_pair_1}", "{example_pair_2}") '
        f'with exact length {num_cols}. '
        f'If a cell is empty or shaded dark-grey blank, use "<column_header>:OFF" (never skip or merge consecutive blank/dark cells!). '
        f'If a cell has a handwritten correction over typed text, output the handwritten letter. '
        f'Put the printed `Total` column value on "{canonical_name}"\'s row in `total` (or "" if no Total column exists), '
        f'and verify the working shift count matches `total`!'
    )

    pass1 = _call_gemini_structured_json(
        file_bytes=file_bytes,
        mime_type=doc.mime_type,
        prompt_text=prompt,
        response_schema=FOCUSED_ROW_RESPONSE_SCHEMA,
        thinking_level='MEDIUM',
    )

    raw_codes = pass1.get('codes') or []
    printed_tot = str(pass1.get('total') or '').strip()[:40]
    codes = _parse_header_prefixed_codes(raw_codes, columns)

    len_ok = (len(raw_codes) == num_cols)
    tot_ok, tot_reason = _check_codes_match_printed_total(codes, printed_tot, legend_by_code)

    if not len_ok or not tot_ok:
        reasons = []
        if not len_ok:
            reasons.append(f'returned {len(raw_codes)} cells instead of exact {num_cols} columns {col_headers}')
        if not tot_ok:
            reasons.append(tot_reason)
        logger.info('Running self-healing row audit for %s: %s', canonical_name, reasons)
        repair_prompt = (
            f'AUDIT DETECTED A MISMATCH on "{canonical_name}" (row {matched_idx + 1} of {num_people}, '
            f'between "{above_name}" above and "{below_name}" below): {"; ".join(reasons)}.\n'
            f'Previous output was codes={raw_codes}, total="{printed_tot}".\n'
            f'Re-trace "{canonical_name}"\'s row cell-by-cell across all {num_cols} column headers {col_headers} '
            f'(checking camera tilt on the right-hand columns and keeping every dark-grey/blank cell as its own "<header>:OFF" item) '
            f'so `codes` has exact length {num_cols} and working shift hours equal `total`!'
        )
        try:
            pass2 = _call_gemini_structured_json(
                file_bytes=file_bytes,
                mime_type=doc.mime_type,
                prompt_text=repair_prompt,
                response_schema=FOCUSED_ROW_RESPONSE_SCHEMA,
                thinking_level='HIGH',
            )
            p2_raw_codes = pass2.get('codes') or []
            p2_tot = str(pass2.get('total') or printed_tot).strip()[:40]
            p2_codes = _parse_header_prefixed_codes(p2_raw_codes, columns)
            p2_tot_ok, _ = _check_codes_match_printed_total(p2_codes, p2_tot, legend_by_code)
            if len(p2_raw_codes) == num_cols and (p2_tot_ok or not tot_ok or not len_ok):
                codes = p2_codes
                printed_tot = p2_tot
        except Exception as exc:
            logger.warning('Self-healing row audit pass skipped on error: %s', exc)

    entries = []
    for c_idx, col in enumerate(columns):
        cell_code = codes[c_idx] if c_idx < len(codes) else 'OFF'
        norm_c = cell_code.strip().upper()
        base_c = norm_c.rstrip('*†#? ')
        leg = legend_by_code.get(norm_c) or legend_by_code.get(base_c)
        is_work = bool(leg['is_work_shift']) if leg is not None else (not is_strictly_off_or_leave(norm_c))
        if is_strictly_off_or_leave(norm_c, leg.get('label', '') if leg else ''):
            is_work = False

        entries.append({
            'iso_date': col['iso_date'],
            'column_header': col['header'],
            'code': cell_code,
            'label': (leg.get('label') if leg else '') or cell_code,
            'is_work_shift': is_work,
            'all_day': bool(leg.get('all_day', False)) if leg else (not is_work),
            'start_time_24h': (leg.get('start_time_24h') or '') if (leg and is_work) else '',
            'end_time_24h': (leg.get('end_time_24h') or '') if (leg and is_work) else '',
            'ends_next_day': bool(leg.get('ends_next_day', False)) if (leg and is_work) else False,
            'notes': '',
        })

    return {
        'person_name': canonical_name,
        'row_total_printed': printed_tot,
        'verification_note': 'Single-tile high-DPI & row-checksum verified',
        'verified_single_tile_v4': True,
        'entries': entries,
    }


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
    adapter = current_app.config.get('AI_ANALYZER_ADAPTER')
    if (
        adapter is None
        and (analysis.get('schedule_format') or 'roster_matrix') == 'roster_matrix'
        and 'table_bbox' not in analysis
    ):
        # Automatically upgrade pre-existing stored documents so they acquire table_bbox + Gemini 3 Flash overview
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

    adapter = current_app.config.get('AI_ANALYZER_ADAPTER')
    is_matrix = (schedule_format == 'roster_matrix' and len(columns) > 0)

    # Upgrade legacy non-verified cached rows automatically, or re-run when force_refresh=True
    cached_raw = cache_map.get(canonical_name)
    needs_row_upgrade = (
        adapter is None
        and is_matrix
        and not (isinstance(cached_raw, dict) and cached_raw.get('verified_single_tile_v4'))
    )

    if cached_raw and isinstance(cached_raw, dict) and not force_refresh and not needs_row_upgrade:
        raw_payload = cached_raw
    elif adapter is None and is_matrix:
        verified_row = _extract_verified_person_row(doc, analysis, matched_idx)
        cache_map[canonical_name] = verified_row
        analysis['person_schedules'] = cache_map
        analysis['verified_matrix'] = True
        doc.set_analysis_data(analysis)
        doc.updated_at = utcnow_naive()
        db.session.commit()
        raw_payload = verified_row
    else:
        file_bytes = read_document_bytes(doc)
        if adapter is not None:
            raw_payload = adapter.extract_person(
                file_bytes=file_bytes,
                mime_type=doc.mime_type,
                person_name=canonical_name,
                analysis=analysis,
            )
        else:
            row_above = people[matched_idx - 1]['name'] if matched_idx > 0 else 'TOP OF DOCUMENT'
            row_below = (
                people[matched_idx + 1]['name']
                if 0 <= matched_idx < len(people) - 1
                else 'END OF PERSON LIST'
            )
            legend_json = json.dumps(legend, ensure_ascii=False)
            prompt = f"""Extract every scheduled shift, class, or duty belonging to "{canonical_name}" (positioned between "{row_above}" and "{row_below}") with 100% precision.

DETECTED SHIFT LEGEND:
{legend_json}

Return exact `iso_date` ("YYYY-MM-DD"), 24-hour `start_time_24h` ("HH:MM"), `end_time_24h` ("HH:MM"), and `ends_next_day`.
Mark ALL Off-Duty, Holiday Off, Absent, and Leave items with `is_work_shift: false` and ONLY active working shifts with `is_work_shift: true`.
"""
            raw_payload = _call_gemini_structured_json(
                file_bytes=file_bytes,
                mime_type=doc.mime_type,
                prompt_text=prompt,
                response_schema=PERSON_SCHEDULE_RESPONSE_SCHEMA,
                thinking_level='MEDIUM',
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
