"""Shared helpers (facade). Heavy logic lives in focused modules:

- schema.py      — ensure_schema / migrations / safe_commit
- security.py    — roles & section access
- logs.py        — notifications & logs
- pdf_utils.py   — fpdf2 / fonts
"""
from datetime import datetime, timedelta
from flask_login import current_user
from flask_babel import gettext as _
from models import db, Notification, AuditLog, GroupPermission, ResponsibleGroup, Verantwoordelijke, UserActivityLog, SystemLog, WorkReportEntry, WarehouseGroup, now_local
import os
from werkzeug.utils import secure_filename
import time as _time

# ── re-exports (import-compatible with old `from utils import …`) ──
from schema import (
    SCHEMA_VERSION,
    ensure_schema,
    run_migrations,
    run_data_migrations,
    safe_commit,
    _migrations_already_applied,
    _stamp_migrations_applied,
)
from security import (
    role_required,
    get_user_group_permissions,
    user_has_section_access,
    section_access_required,
)
from logs import (
    create_notification,
    log_audit,
    log_user_activity,
    log_system,
)
from pdf_utils import find_pdf_font, ensure_fpdf

def next_number_suffix(model_cls, field_name, day_prefix):
    """Max numeric suffix for DAY_PREFIX-NNNN document numbers. Race-safe enough for SQLite; callers retry on IntegrityError."""
    field = getattr(model_cls, field_name)
    like = f'{day_prefix}-%'
    max_n = 0
    for (val,) in db.session.query(field).filter(field.like(like)).all():
        if not val:
            continue
        try:
            max_n = max(max_n, int(str(val).rsplit('-', 1)[-1]))
        except (ValueError, TypeError):
            continue
    return max_n + 1


def genereer_nummer():
    """Номер Werkorder: WO-ддммгггг-NNNN, порядковый +1 в пределах дня."""
    from models import Opdracht
    day = now_local().strftime('%d%m%Y')
    num = next_number_suffix(Opdracht, 'nummer', f'WO-{day}')
    return f'WO-{day}-{num:04d}'


def retry_unique_number(make_obj, number_attr='nummer', attempts=5):
    """Создать объект с уникальным номером: при гонке (IntegrityError)
    пересоздаёт номер и повторяет. Номер генерирует make_obj() — колбэк."""
    from sqlalchemy.exc import IntegrityError
    last = None
    for _ in range(attempts):
        obj = make_obj()
        db.session.add(obj)
        try:
            db.session.flush()
            return obj
        except IntegrityError:
            db.session.rollback()
            last = 'duplicate number'
            continue
    raise RuntimeError(f'unique number generation failed: {last}')


def next_document_number(prefix='ACT'):
    """Номер документа: ACT-NNN-DDMMYY (порядковый + дата).
    Пример: ACT-001-091026
    """
    from models import SavedDocument
    today = now_local()
    day = today.strftime('%d%m%y')
    like = f'{prefix}-%-{day}'
    max_n = 0
    for (val,) in db.session.query(SavedDocument.number).filter(SavedDocument.number.like(like)).all():
        if not val:
            continue
        try:
            max_n = max(max_n, int(str(val).split('-')[1]))
        except (ValueError, TypeError, IndexError):
            continue
    return f'{prefix}-{max_n + 1:03d}-{day}'

def date_plus_days(d, days):
    if d and days is not None:
        return d + timedelta(days=days)
    return d if d else None


# Стандартные смены Werkplanning (перерыв 60 мин у всех).
# early 04:30–15:00 · day 09:00–18:00 · late 11:00–20:00.
# Источник истины — таблица shift_definition (можно добавлять/править);
# эти константы — seed и фолбэк, если таблицы ещё нет.
SHIFT_PRESETS = {
    'early': {'start': '04:30', 'end': '15:00', 'break_minutes': 60},
    'day':   {'start': '09:00', 'end': '18:00', 'break_minutes': 60},
    'late':  {'start': '11:00', 'end': '20:00', 'break_minutes': 60},
}
SHIFT_PRESET_ORDER = ('early', 'day', 'late')
BUILTIN_SHIFT_NAMES = {
    'early': 'Early Shift',
    'day': 'Day Shift',
    'late': 'Late Shift',
}
BUILTIN_SHIFT_COLORS = {
    'early': '#e67e22',
    'day': '#27ae60',
    'late': '#2980b9',
}

# full / morning / afternoon — исторические типы (оставлены для старых данных).
WORK_SHIFT_TYPES = ('full', 'morning', 'afternoon', 'early', 'day', 'late')
# «Не работает» — всё, что снимает человека с графика на день.
# dayoff = отгул, vacation = отпуск (оба заводятся из Maandplanning).
OFF_SHIFT_TYPES = ('off', 'sick', 'dayoff', 'vacation')


_BUILTIN_SHIFTS_ENSURED = {'ts': 0.0}


def ensure_builtin_shift_definitions():
    """Завести три стандартные смены в shift_definition (идемпотентно, кэш 60с)."""
    import time as _t
    now = _t.time()
    if now - _BUILTIN_SHIFTS_ENSURED['ts'] < _SHIFT_DEFS_TTL:
        return
    try:
        from models import ShiftDefinition, db
    except Exception:
        return
    try:
        changed = False
        for i, code in enumerate(SHIFT_PRESET_ORDER):
            p = SHIFT_PRESETS[code]
            row = ShiftDefinition.query.filter_by(code=code).first()
            if row:
                continue
            db.session.add(ShiftDefinition(
                code=code,
                name=BUILTIN_SHIFT_NAMES[code],
                start=p['start'], end=p['end'],
                break_minutes=p['break_minutes'],
                color=BUILTIN_SHIFT_COLORS[code],
                sort_order=(i + 1) * 10,
                is_builtin=True, is_active=True,
            ))
            changed = True
        if changed:
            safe_commit()
        _BUILTIN_SHIFTS_ENSURED['ts'] = now
    except Exception:
        pass


def _snap_shift_def(row):
    """Plain-value snapshot of ShiftDefinition (safe to cache across requests)."""
    from types import SimpleNamespace
    bm = getattr(row, 'break_minutes', None)
    return SimpleNamespace(
        id=getattr(row, 'id', None),
        code=row.code,
        name=row.name,
        start=row.start,
        end=row.end,
        break_minutes=60 if bm is None else int(bm),
        color=row.color or '#27ae60',
        sort_order=int(getattr(row, 'sort_order', 100) or 100),
        is_builtin=bool(getattr(row, 'is_builtin', False)),
        is_active=bool(getattr(row, 'is_active', True)),
    )


def _snap_work_schedule(row):
    """Plain-value snapshot of WorkSchedule (safe to cache across requests)."""
    if row is None:
        return None
    from types import SimpleNamespace
    return SimpleNamespace(
        id=getattr(row, 'id', None),
        user_id=row.user_id,
        name=row.name or 'Day Shift',
        shift_start=row.shift_start or '09:00',
        shift_end=row.shift_end or '18:00',
        break_minutes=int(row.break_minutes if row.break_minutes is not None else 60),
        work_days=row.work_days or '1,2,3,4,5',
        rotation_w1=(getattr(row, 'rotation_w1', '') or '').strip(),
        rotation_w2=(getattr(row, 'rotation_w2', '') or '').strip(),
        is_active=bool(getattr(row, 'is_active', True)),
    )


def list_shift_definitions(include_inactive=False):
    """Активные шаблоны смен по sort_order, затем name. Кэш 60с (plain snapshots)."""
    import time as _t
    key = 'all' if include_inactive else 'active'
    now = _t.time()
    cache = _SHIFT_DEFS_CACHE.get('list_' + key)
    if cache and now - cache[0] < _SHIFT_DEFS_TTL:
        return list(cache[1])
    ensure_builtin_shift_definitions()
    try:
        from models import ShiftDefinition
        q = ShiftDefinition.query
        if not include_inactive:
            q = q.filter_by(is_active=True)
        rows = [_snap_shift_def(r) for r in q.order_by(ShiftDefinition.sort_order, ShiftDefinition.name).all()]
        if rows:
            _SHIFT_DEFS_CACHE['list_' + key] = (now, rows)
            return list(rows)
    except Exception:
        pass
    # фолбэк: три пресета как «виртуальные» строки
    from types import SimpleNamespace
    out = []
    for i, code in enumerate(SHIFT_PRESET_ORDER):
        p = SHIFT_PRESETS[code]
        v = SimpleNamespace(
            id=None,
            code=code,
            name=BUILTIN_SHIFT_NAMES[code],
            start=p['start'],
            end=p['end'],
            break_minutes=p['break_minutes'],
            color=BUILTIN_SHIFT_COLORS[code],
            sort_order=(i + 1) * 10,
            is_builtin=True,
            is_active=True,
        )
        out.append(v)
    return out


# ── кэш шаблонов смен (TTL 60с) — хранит только plain snapshots, не ORM ──
_SHIFT_DEFS_CACHE = {'ts': 0.0, 'by_code': {}}
_SHIFT_DEFS_TTL = 60.0
_SCHED_CACHE = {}   # user_id -> (ts, WorkSchedule snapshot|None)
_SCHED_TTL = 30.0


def invalidate_shift_cache():
    """Сбросить кэш шаблонов/графиков (после сохранения смен)."""
    _SHIFT_DEFS_CACHE['ts'] = 0.0
    _SHIFT_DEFS_CACHE['by_code'] = {}
    _SHIFT_DEFS_CACHE.pop('list_active', None)
    _SHIFT_DEFS_CACHE.pop('list_all', None)
    _BUILTIN_SHIFTS_ENSURED['ts'] = 0.0
    _SCHED_CACHE.clear()
    _at_work_cache.clear()


def _load_shift_defs_cached():
    import time as _t
    now = _t.time()
    if now - _SHIFT_DEFS_CACHE['ts'] < _SHIFT_DEFS_TTL and _SHIFT_DEFS_CACHE['by_code']:
        return _SHIFT_DEFS_CACHE['by_code']
    by_code = {}
    try:
        from models import ShiftDefinition
        for row in ShiftDefinition.query.all():
            by_code[row.code] = _snap_shift_def(row)
    except Exception:
        pass
    if not by_code:
        for code in SHIFT_PRESETS:
            by_code[code] = None  # маркер «есть в пресетах»
    _SHIFT_DEFS_CACHE['ts'] = now
    _SHIFT_DEFS_CACHE['by_code'] = by_code
    return by_code


def get_shift_definition(code):
    """Шаблон смены по коду (ShiftDefinition или фолбэк SHIFT_PRESETS)."""
    if not code:
        return None
    cached = _load_shift_defs_cached()
    row = cached.get(code)
    if row is not None:
        return row
    if code in SHIFT_PRESETS:
        from types import SimpleNamespace
        p = SHIFT_PRESETS[code]
        return SimpleNamespace(
            id=None,
            code=code,
            name=BUILTIN_SHIFT_NAMES.get(code, code),
            start=p['start'],
            end=p['end'],
            break_minutes=int(p['break_minutes']),
            color=BUILTIN_SHIFT_COLORS.get(code, '#27ae60'),
            sort_order=100,
            is_builtin=True,
            is_active=True,
        )
    return None


def is_working_shift_type(shift_type):
    """True, если тип отметки — рабочая смена (стандартная или своя)."""
    if not shift_type:
        return False
    if shift_type in OFF_SHIFT_TYPES:
        return False
    if shift_type in WORK_SHIFT_TYPES:
        return True
    return get_shift_definition(shift_type) is not None


def _parse_hhmm(value, fallback):
    try:
        return datetime.strptime(value, '%H:%M').time()
    except (ValueError, TypeError):
        return fallback


def get_day_shift(user_id, date):
    """WeekendShift на дату (или None). Берём последнюю запись: в базе
    исторически есть дубли по (user, date), и .first() попадал в старую."""
    from models import WeekendShift
    return (WeekendShift.query.filter_by(user_id=user_id, date=date)
            .order_by(WeekendShift.id.desc()).first())


def get_active_schedule(user_id):
    import time as _t
    now = _t.time()
    ent = _SCHED_CACHE.get(user_id)
    if ent and now - ent[0] < _SCHED_TTL:
        return ent[1]
    from models import WorkSchedule
    row = WorkSchedule.query.filter_by(user_id=user_id, is_active=True).order_by(WorkSchedule.id.desc()).first()
    snap = _snap_work_schedule(row)
    _SCHED_CACHE[user_id] = (now, snap)
    return snap


def rotation_week_slot(date):
    """Номер недели ротации: 1 (нечётная ISO-неделя) или 2 (чётная)."""
    if date is None:
        return None
    try:
        iso = date.isocalendar()
        return 1 if (iso[1] % 2 == 1) else 2
    except Exception:
        return None


def get_rotation_shift_code(user_id, date):
    """Код смены по двухнедельной ротации WorkSchedule (или None).

    Неделя 1 (нечётная ISO) → rotation_w1, неделя 2 (чётная) → rotation_w2.
    """
    if date is None:
        return None
    sched = get_active_schedule(user_id)
    if not sched:
        return None
    slot = rotation_week_slot(date)
    if slot == 1:
        return (sched.rotation_w1 or '').strip() or None
    if slot == 2:
        return (sched.rotation_w2 or '').strip() or None
    return None


def get_effective_shift(user_id, date):
    """Итоговая смена на дату: явная отметка > ротация > None (график по умолчанию).

    Возвращает dict {code, name, start, end, break_minutes, color, source}
    либо None, если смена не определена.
    """
    shift = get_day_shift(user_id, date)
    return _effective_shift_from(shift, user_id, date, get_active_schedule(user_id))


def _effective_shift_from(shift, user_id, date, sched, is_holiday=False, hire=None, fire=None):
    """То же, что get_effective_shift, но с уже загруженными объектами."""
    if shift and (shift.shift_type in OFF_SHIFT_TYPES or shift.shift_type == 'empty'):
        return None
    if shift and is_working_shift_type(shift.shift_type):
        code = shift.shift_type
        source = 'mark'
    else:
        # Для ротации проверяем даты приёма/увольнения и праздник
        if is_holiday:
            return None
        if hire and date and date < hire:
            return None
        if fire and date and date > fire:
            return None
        if sched and date is not None:
            try:
                wdays = [int(x) for x in str(sched.work_days or '1,2,3,4,5').split(',') if x.strip().isdigit()]
            except ValueError:
                wdays = [1, 2, 3, 4, 5]
            if (date.weekday() + 1) not in wdays:
                return None
        code = _rotation_code_from(sched, date)
        if code and is_working_shift_type(code):
            source = 'rotation'
        else:
            code = None
    if not code:
        return None
    sdef = get_shift_definition(code)
    if not sdef:
        return None
    bm = getattr(sdef, 'break_minutes', None)
    return {
        'code': code,
        'name': sdef.name,
        'start': sdef.start,
        'end': sdef.end,
        'break_minutes': 60 if bm is None else int(bm),
        'color': sdef.color or '#27ae60',
        'source': source,
    }


def _rotation_code_from(sched, date):
    if not sched or date is None:
        return None
    slot = rotation_week_slot(date)
    if slot == 1:
        return (sched.rotation_w1 or '').strip() or None
    if slot == 2:
        return (sched.rotation_w2 or '').strip() or None
    return None


def get_effective_shifts_bulk(user_ids, days, shift_map, user_schedules,
                              holidays=None, worker_dates=None):
    """Пакетный расчёт effective-смен — без N+1 на (user × day).

    Приоритет: WeekendShift (включая off/sick/dayoff/vacation/empty) > ротация (в work_days, не в праздник).
    """
    hols = holidays or {}
    wdates = worker_dates or {}
    out = {}
    for uid in user_ids:
        sched = user_schedules.get(uid)
        hire, fire = wdates.get(uid, (None, None))
        for d in days:
            if isinstance(d, dict):
                date = d['date']
                is_hol = bool(d.get('is_holiday') or date in hols)
            else:
                date = d
                is_hol = date in hols
            shift = shift_map.get((uid, date))
            eff = _effective_shift_from(shift, uid, date, sched, is_holiday=is_hol, hire=hire, fire=fire)
            if eff:
                out[(uid, date)] = eff
    return out


def is_work_date(user_id, date):
    """True, если дата — рабочая для пользователя.

    Суббота/воскресенье могут быть рабочими по WeekendShift
    (early/day/late, свои смены, ранее full/morning/afternoon) —
    назначает начальник ТС / админ.
    """
    from models import Vacation
    shift = get_day_shift(user_id, date)
    if shift and (shift.shift_type in OFF_SHIFT_TYPES or shift.shift_type == 'empty'):
        return False
    if not shift:
        vac = Vacation.query.filter(
            Vacation.user_id == user_id,
            Vacation.status == 'approved',
            Vacation.date_from <= date,
            Vacation.date_to >= date,
        ).first()
        if vac:
            return False
    if shift and is_working_shift_type(shift.shift_type):
        return True

    weekday = date.isoweekday()  # 1=Mon .. 7=Sun
    schedule = get_active_schedule(user_id)
    if schedule:
        try:
            work_days = [int(d.strip()) for d in (schedule.work_days or '').split(',') if d.strip()]
        except ValueError:
            work_days = [1, 2, 3, 4, 5]
        return weekday in work_days
    return weekday <= 5


def get_work_hours(user_id, date=None):
    """(start, end) времени работы на дату; None, если день не рабочий.

    Приоритет: явная отметка смены → двухнедельная ротация → график
    пользователя (± morning/afternoon).
    """
    if date is None:
        date = now_local().date()
    if not is_work_date(user_id, date):
        return None
    shift = get_day_shift(user_id, date)
    schedule = get_active_schedule(user_id)
    default_start = _parse_hhmm('09:00', now_local().replace(hour=9, minute=0).time())
    default_end = _parse_hhmm('18:00', now_local().replace(hour=18, minute=0).time())
    if shift:
        sdef = get_shift_definition(shift.shift_type)
        if sdef is not None:
            return _parse_hhmm(sdef.start, default_start), _parse_hhmm(sdef.end, default_end)
    rot_code = get_rotation_shift_code(user_id, date)
    if rot_code:
        sdef = get_shift_definition(rot_code)
        if sdef is not None:
            return _parse_hhmm(sdef.start, default_start), _parse_hhmm(sdef.end, default_end)
    start = _parse_hhmm(schedule.shift_start, default_start) if schedule else default_start
    end = _parse_hhmm(schedule.shift_end, default_end) if schedule else default_end
    if shift and shift.shift_type == 'morning':
        midday = _parse_hhmm('13:00', default_end)
        end = min(end, midday)
    elif shift and shift.shift_type == 'afternoon':
        midday = _parse_hhmm('13:00', default_start)
        start = max(start, midday)
    return start, end


_at_work_cache = {}  # user_id -> (expires_at, value)


def is_user_at_work(user):
    """True, если сейчас рабочее время по графику пользователя.

    Учитывает: work_days, shift_start/shift_end, WeekendShift
    (off/sick — нерабочий; full/morning/afternoon — рабочая смена,
    в т.ч. суббота, назначенная начальником ТС / админом),
    утверждённый отпуск. Без активного графика — стандартный Пн-Пт 08:00-17:00.

    Кеш 60 сек: вызывается на КАЖДОМ запросе механика (график и отпуск
    меняются редко — 2 запроса в секунду на пользователя были лишними).
    """
    import time as _time
    uid = getattr(user, 'id', None)
    now_ts = _time.time()
    if uid is not None:
        hit = _at_work_cache.get(uid)
        if hit and hit[0] > now_ts:
            return hit[1]
    val = _is_user_at_work_now(user)
    if uid is not None:
        if len(_at_work_cache) > 300:
            _at_work_cache.clear()
        _at_work_cache[uid] = (now_ts + 60, val)
    return val


def _is_user_at_work_now(user):
    from models import Vacation
    now = now_local()
    today = now.date()

    # Отпуск
    vac = Vacation.query.filter(
        Vacation.user_id == user.id,
        Vacation.status == 'approved',
        Vacation.date_from <= today,
        Vacation.date_to >= today,
    ).first()
    if vac:
        return False

    hours = get_work_hours(user.id, today)
    if not hours:
        return False
    start, end = hours
    return start <= now.time() <= end


def user_schedule_restricted(user):
    """Ограничение по графику действует для механиков (technician / связанный Monteur).
    admin и director не ограничиваются. work_hours_exempt — постоянный доступ."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'work_hours_exempt', False):
        return False
    role = getattr(user, 'role', '') or ''
    if role in ('admin', 'director'):
        return False
    # Начальник ТС (Ruslan) — не ограничивается графиком
    try:
        from security import is_head_of_ts
        if is_head_of_ts(user):
            return False
    except Exception:
        pass
    if role == 'technician':
        return True
    # Пользователь, привязанный к профилю механика (Monteur)
    if getattr(user, 'worker_profile', None):
        return True
    return False

ALLOWED_UPLOAD_EXT = {
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.csv', '.txt',
    '.mp4', '.webm', '.mov', '.mp3', '.wav',
    '.zip',
}


def upload_ext_allowed(filename):
    """True if filename extension is on the upload whitelist (.svg/.html excluded — XSS)."""
    if not filename:
        return False
    ext = os.path.splitext(secure_filename(filename))[1].lower()
    return ext in ALLOWED_UPLOAD_EXT

_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif'}
_MAX_IMG_SIDE = 1600
_IMG_QUALITY = 80
_IMG_SKIP_BYTES = 250_000

_VIDEO_EXTS = {'.mp4', '.mov', '.webm', '.m4v'}
_VIDEO_MIN_BYTES = 1_200_000
_VIDEO_MAX_H = 720
_VIDEO_CRF = 28
_FFMPEG_TIMEOUT = 180


def _ffmpeg_bin():
    import shutil
    return shutil.which('ffmpeg')


def _optimize_video(path):
    """Transcode a saved clip to 720p H.264 MP4 (faststart).

    Phone videos are 20–60 MB; workshop evidence only needs 720p.
    Output is ~4–8 MB. Writes `path + '.tmp'` then atomically replaces.
    Returns new basename if the extension changed (e.g. .mov → .mp4), else None.
    Never raises: failure keeps the original file.
    """
    import subprocess
    import shutil
    ff = _ffmpeg_bin()
    if not ff or not os.path.isfile(path):
        return None
    try:
        if os.path.getsize(path) < _VIDEO_MIN_BYTES:
            return None
    except Exception:
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext not in _VIDEO_EXTS:
        return None
    tmp = path + '.tmp.mp4'
    # fit inside 1280×720, keep aspect; force even WxH (libx264 rejects odd sizes
    # e.g. 405×720 from a portrait phone clip)
    vf = (f"scale=1280:{_VIDEO_MAX_H}:force_original_aspect_ratio=decrease,"
          f"scale=trunc(iw/2)*2:trunc(ih/2)*2")
    cmd = [
        ff, '-y', '-i', path,
        '-map', '0:v:0', '-map', '0:a:0?',
        '-vf', vf,
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(_VIDEO_CRF),
        '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '96k',
        '-movflags', '+faststart',
        '-map_metadata', '-1',
        tmp,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=_FFMPEG_TIMEOUT)
        if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return None
        new_size = os.path.getsize(tmp)
        old_size = os.path.getsize(path)
        if new_size >= old_size * 0.95:
            # not worth it — keep original
            try:
                os.remove(tmp)
            except Exception:
                pass
            return None
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return None
    # container is now MP4 — fix extension if the upload was .mov/.webm
    if ext != '.mp4':
        mp4_path = os.path.splitext(path)[0] + '.mp4'
        try:
            os.replace(path, mp4_path)
            return os.path.basename(mp4_path)
        except Exception:
            return None
    return None


def _optimize_video_async(path):
    """Fire-and-forget transcode so the HTTP request is not blocked."""
    import threading
    def _run():
        try:
            _optimize_video(path)
        except Exception:
            pass
    try:
        threading.Thread(target=_run, name='video-opt', daemon=True).start()
    except Exception:
        _optimize_video(path)


def _optimize_image(path):
    """Downscale/recompress a saved photo so uploads and page loads stay fast.

    Phone photos are 4–17 MB (3000–4000 px). The work-report / fault pages
    show them in small grids — a 1600 px / q80 JPEG is enough and is ~20–40×
    smaller. Never raises: a failed optimize keeps the original file.
    """
    try:
        from PIL import Image, ImageOps
    except Exception:
        return
    try:
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            fmt = (im.format or '').upper()
            # GIF (animated) and tiny icons: leave alone
            if fmt == 'GIF':
                return
            w, h = im.size
            needs_resize = max(w, h) > _MAX_IMG_SIDE
            needs_recompress = os.path.getsize(path) >= _IMG_SKIP_BYTES
            if not needs_resize and not needs_recompress:
                return
            if needs_resize:
                im.thumbnail((_MAX_IMG_SIDE, _MAX_IMG_SIDE), Image.Resampling.LANCZOS)
            out_path = path
            out_fmt = fmt or os.path.splitext(path)[1].lstrip('.').upper()
            if out_fmt in ('JPG', 'JPEG'):
                if im.mode not in ('RGB', 'L'):
                    im = im.convert('RGB')
                im.save(out_path, 'JPEG', quality=_IMG_QUALITY, optimize=True, progressive=True)
            elif out_fmt == 'WEBP':
                im.save(out_path, 'WEBP', quality=_IMG_QUALITY, method=4)
            elif out_fmt == 'PNG':
                # Big photographic PNGs stay PNG (mimetype = extension).
                if im.mode == 'P':
                    im = im.convert('RGBA') if 'transparency' in im.info else im.convert('RGB')
                im.save(out_path, 'PNG', optimize=True)
            elif out_fmt == 'BMP':
                if im.mode not in ('RGB', 'L'):
                    im = im.convert('RGB')
                jpg_path = os.path.splitext(path)[0] + '.jpg'
                im.save(jpg_path, 'JPEG', quality=_IMG_QUALITY, optimize=True, progressive=True)
                try:
                    os.remove(path)
                except Exception:
                    pass
                return os.path.basename(jpg_path)
            else:
                return
    except Exception:
        return
    return None


def save_uploaded_file(file, prefix=''):
    """Save upload with a unique filename to avoid collisions and stale browser cache."""
    if file and file.filename:
        # Расширение берём из ИСХОДНОГО имени: secure_filename вырезает
        # не-ASCII, и «оффер.pdf» превращалось в «pdf» — splitext не находил
        # точку, файл молча отбрасывался (загрузки с русскими именами не
        # сохранялись вообще). Имя на диске всё равно UUID, так что
        # path-traversal через filename невозможен.
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in ALLOWED_UPLOAD_EXT:
            return None
        # Video containers are stored as .mp4 (browser-safe); .mov/.webm get
        # transcoded in the background to H.264 under that same name.
        save_ext = '.mp4' if ext in _VIDEO_EXTS else ext
        import uuid as _uuid
        filename = f"{prefix}{_uuid.uuid4().hex[:16]}{save_ext}"
        from flask import current_app
        dest = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
        file.save(dest)
        if ext in _IMAGE_EXTS:
            renamed = _optimize_image(dest)
            if renamed:
                return renamed
        elif ext in _VIDEO_EXTS:
            _optimize_video_async(dest)
        return filename
    return None

def translate_text(text, target_lang):
    if not text or target_lang == 'auto':
        return text
    try:
        from deep_translator import GoogleTranslator
        translator = GoogleTranslator(source='auto', target=target_lang)
        return translator.translate(text)
    except Exception:
        return text


def sanitize_like(query_str):
    """Escape LIKE wildcards in user input to prevent ILIKE injection."""
    if not query_str:
        return ''
    return query_str.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')



def safe_int(value, default=0):
    """Parse int from user input without crashing. Returns default on failure."""
    if value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def safe_float(value, default=0.0):
    """Parse float from user input without crashing. Returns default on failure."""
    if value is None:
        return default
    try:
        return float(str(value).strip().replace(',', '.'))
    except (ValueError, TypeError):
        return default


def safe_date(value, fmt='%Y-%m-%d'):
    """Parse datetime from user input (supports ISO YYYY-MM-DD and Dutch DD-MM-YYYY / DD.MM.YYYY). Returns None on failure."""
    if not value or not str(value).strip():
        return None
    s = str(value).strip()
    if fmt:
        try:
            return datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            pass
    for f in ('%Y-%m-%d', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S', '%d-%m-%Y %H:%M:%S'):
        try:
            return datetime.strptime(s, f)
        except (ValueError, TypeError):
            continue
    return None


# ============================================================
# RECORD LOCKS — prevent concurrent editing (admin priority)
# ============================================================

LOCK_TTL_MINUTES = 5  # lock expires after 5 minutes of inactivity


def acquire_lock(record_type, record_id, user_id, user_name):
    """Try to acquire edit lock on a record. Returns (True, None) or (False, lock_info).
    Admin always wins: breaks any existing lock."""
    from models import RecordLock
    from flask_login import current_user
    now = now_local()
    expires = now + timedelta(minutes=LOCK_TTL_MINUTES)

    # Clean expired locks for this record
    RecordLock.query.filter(
        RecordLock.record_type == record_type,
        RecordLock.record_id == record_id,
        RecordLock.expires_at < now
    ).delete(synchronize_session=False)

    existing = RecordLock.query.filter(
        RecordLock.record_type == record_type,
        RecordLock.record_id == record_id
    ).first()

    is_admin = current_user.is_authenticated and (
        current_user.has_role('admin') if hasattr(current_user, 'has_role') else getattr(current_user, 'role', '') == 'admin'
    )

    if existing:
        if existing.user_id == user_id:
            # Refresh own lock
            existing.locked_at = now
            existing.expires_at = expires
            safe_commit()
            return True, None
        if is_admin:
            # Admin breaks any lock
            db.session.delete(existing)
            lock = RecordLock(
                record_type=record_type,
                record_id=record_id,
                user_id=user_id,
                user_name=user_name,
                locked_at=now,
                expires_at=expires
            )
            db.session.add(lock)
            safe_commit()
            return True, None
        # Another user has the lock
        return False, {
            'user_name': existing.user_name or 'Unknown',
            'locked_at': existing.locked_at.strftime('%H:%M') if existing.locked_at else '?',
            'expires_at': existing.expires_at.strftime('%H:%M') if existing.expires_at else '?'
        }

    # No lock — acquire it
    lock = RecordLock(
        record_type=record_type,
        record_id=record_id,
        user_id=user_id,
        user_name=user_name,
        locked_at=now,
        expires_at=expires
    )
    db.session.add(lock)
    safe_commit()
    return True, None


def release_lock(record_type, record_id, user_id, commit=True):
    """Release a lock held by user_id."""
    from models import RecordLock
    RecordLock.query.filter(
        RecordLock.record_type == record_type,
        RecordLock.record_id == record_id,
        RecordLock.user_id == user_id
    ).delete(synchronize_session=False)
    if commit:
        safe_commit()


def refresh_lock(record_type, record_id, user_id):
    """Extend lock TTL (called periodically from edit forms)."""
    from models import RecordLock
    now = now_local()
    lock = RecordLock.query.filter(
        RecordLock.record_type == record_type,
        RecordLock.record_id == record_id,
        RecordLock.user_id == user_id
    ).first()
    if lock:
        lock.expires_at = now + timedelta(minutes=LOCK_TTL_MINUTES)
        safe_commit()

def resolve_user_id(user=None):
    """int user_id для FK-колонок (user_id/created_by/performed_by/...).

    Цеховой (ResponsibleAuth) имеет id вида 'r_22' — запись строки в int-FK
    падала с FOREIGN KEY constraint failed (user_activity_log, audit_log,
    cylinder_log, work_report_entry...), а в газовом модуле это откатывало
    всю операцию. Возвращаем id связанного User (person_id) или None.
    """
    u = user
    if u is None:
        try:
            from flask_login import current_user
            u = current_user if current_user.is_authenticated else None
        except Exception:
            u = None
    if u is None:
        return None
    i = getattr(u, 'id', None)
    if isinstance(i, int):
        return i
    try:
        from models import User
        pid = getattr(u, 'person_id', None)
        if pid is not None:
            linked = User.query.filter_by(person_id=pid).first()
            return linked.id if linked else None
    except Exception:
        pass
    return None


def add_work_report(entry_text, commit=True):
    """Add entry to Work Report log from anywhere in the app.

    commit=False — только add в сессию; вызывающий код делает один
    общий safe_commit (экономия fsync при создании заявки).
    """
    from flask_login import current_user
    try:
        entry = WorkReportEntry(
            user_id=resolve_user_id(current_user) if current_user.is_authenticated else None,
            entry=entry_text
        )
        db.session.add(entry)
        if commit:
            safe_commit()
    except Exception:
        if commit:
            db.session.rollback()


# User preference (2026-10-09): knife/tool-wear reminder at most once per 2 hours — not every page load.
TOOL_WEAR_REMINDER_HOURS = 3


def check_tool_wear_notifications():
    """Износ ножей >= 85% — уведомление техслужбе (начальник ТС, механики) + админ.

    Формат (нид.): "Messen slijtage (85%) op machine X. Vervangingsdatum - <дата>".
    Не чаще 1 раза в 3 часа на пользователя по каждому инструменту.
    """
    from models import ToolWear, User
    from logs import create_notifications
    from security import is_head_of_ts
    from datetime import timedelta
    today = now_local().date()
    tools = ToolWear.query.all()
    if not tools:
        return

    # Получатели: механики + начальник ТС + админ (НЕ все директора)
    notify_ids = set()
    for u in User.query.filter(User.is_active_user == True,
                               User.role.in_(('technician', 'admin'))).all():
        notify_ids.add(u.id)
        if is_head_of_ts(u):
            notify_ids.add(u.id)
    # системный аккаунт начальника ТС (username=director)
    for u in User.query.filter(User.is_active_user == True).all():
        try:
            if is_head_of_ts(u):
                notify_ids.add(u.id)
        except Exception:
            pass
    if not notify_ids:
        return

    cutoff = now_local() - timedelta(hours=TOOL_WEAR_REMINDER_HOURS)
    from models import Notification
    recent = set()
    for n in Notification.query.filter(
        Notification.type == 'tool_wear',
        Notification.created_at >= cutoff
    ).all():
        recent.add((n.user_id, n.link))

    rows = []
    for t in tools:
        cycle = t.cycle_days or 14
        if t.last_replaced:
            days_since = (today - t.last_replaced).days
            wear = min(100.0, round((days_since / cycle) * 100, 1))
            next_date = t.last_replaced + timedelta(days=cycle)
            date_s = next_date.strftime('%d-%m-%Y')
        else:
            wear = 100.0
            date_s = '—'
        if wear < 85:
            continue
        # текст на нидерландском (все уведомления — нидерландский)
        msg = f'Messen slijtage ({wear}%) op machine {t.machine_name}. Vervangingsdatum - {date_s}'
        link = '/tool-wear'
        for uid in notify_ids:
            if (uid, link) in recent:
                continue
            rows.append({'user_id': uid, 'title': 'Messen slijtage — vervanging nodig',
                         'message': msg, 'type': 'tool_wear', 'link': link})
            recent.add((uid, link))
    if rows:
        create_notifications(rows)


BELGIAN_HOLIDAYS_FIXED = {
    (1, 1): "Nieuwjaar / Jour de l'An",
    (5, 1): "Dag van de Arbeid / Fête du Travail",
    (7, 21): "Nationale Feestdag / Fête nationale",
    (8, 15): "O-L-V-Hemelvaart / Assomption",
    (11, 1): "Allerheiligen / Toussaint",
    (11, 11): "Wapenstilstand / Armistice",
    (12, 25): "Kerstmis / Noël",
}


def get_easter(year):
    """Calculate Easter Sunday using Meeus/Jones/Butcher algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return datetime(year, month, day).date()


def get_belgian_holidays(year):
    """Return dict of {date: name} for Belgian statutory public holidays.

    Note: Goede Vrijdag (Good Friday) is NOT a statutory public holiday in Belgium.
    """
    holidays = {}
    for (m, d), name in BELGIAN_HOLIDAYS_FIXED.items():
        holidays[datetime(year, m, d).date()] = name
    easter = get_easter(year)
    holidays[easter] = "Pasen / Pâques"
    holidays[easter + timedelta(days=1)] = "Paasmaandag / Lundi de Pâques"
    holidays[easter + timedelta(days=39)] = "Hemelvaart / Ascension"
    holidays[easter + timedelta(days=50)] = "Pinkstermaandag / Lundi de Pentecôte"
    return holidays


# ───────────── Склад: атомарные изменения остатка ─────────────
# Раньше везде было вида `item.hoeveelheid += qty` — чтение-модификация-запись
# без блокировки: два параллельных списания читали одно число, и одно из
# изменений терялось (склад расходился с реальностью). Теперь остаток
# меняется одним UPDATE.

def adjust_stock(item_id, delta, mt=None, opdracht_id=None, opmerking=None,
                 user_id=None):
    """Атомарно изменить остаток на delta (со знаком) + записать движение.

    Возвращает VoorraadMutatie (ещё не закоммиченный).
    """
    from models import VoorraadItem, VoorraadMutatie, db
    from sqlalchemy import update as _upd
    d = float(delta or 0)
    if d == 0:
        return None
    if mt is None:
        mt = 'inkomend' if d > 0 else 'uitgaand'
    db.session.execute(
        _upd(VoorraadItem)
        .where(VoorraadItem.id == item_id)
        .values(hoeveelheid=VoorraadItem.hoeveelheid + d))
    mut = VoorraadMutatie(item_id=item_id, type=mt, hoeveelheid=abs(d),
                          opdracht_id=opdracht_id, opmerking=opmerking,
                          user_id=user_id)
    db.session.add(mut)
    return mut


def set_stock(item_id, value, opmerking=None, user_id=None):
    """Атомарно выставить остаток (инвентаризация) + движение-разницу."""
    from models import VoorraadItem, VoorraadMutatie, db
    from sqlalchemy import update as _upd
    item = VoorraadItem.query.get(item_id)
    if item is None:
        return None
    old = float(item.hoeveelheid or 0)
    new = float(value or 0)
    db.session.execute(
        _upd(VoorraadItem).where(VoorraadItem.id == item_id).values(hoeveelheid=new))
    diff = new - old
    if diff:
        db.session.add(VoorraadMutatie(
            item_id=item_id, type='inkomend' if diff > 0 else 'uitgaand',
            hoeveelheid=abs(diff), opmerking=opmerking, user_id=user_id))
    db.session.expire(item)
    return item


def not_deleted(model):
    """SQLAlchemy filter: исключить мягко удалённые записи (is_deleted)."""
    col = getattr(model, 'is_deleted', None)
    if col is None:
        return True
    return db.or_(col.is_(None), col == False)


# ───────────── Справочник причин поломок & детектор повторов ─────────────

_FAULT_REASON_CACHE = {'at': 0.0, 'active': [], 'all': []}
REPEAT_FAULT_WINDOW_DAYS = 14


def invalidate_fault_reason_cache():
    _FAULT_REASON_CACHE['at'] = 0.0
    _FAULT_REASON_CACHE['active'] = []
    _FAULT_REASON_CACHE['all'] = []


def list_fault_reasons(include_inactive=False):
    """Кэшированный список причин поломок (plain dicts, TTL 60с)."""
    import time as _t
    now = _t.time()
    key = 'all' if include_inactive else 'active'
    if now - _FAULT_REASON_CACHE['at'] < 60.0 and _FAULT_REASON_CACHE[key]:
        return list(_FAULT_REASON_CACHE[key])
    try:
        from models import FaultReason
        q = FaultReason.query
        if not include_inactive:
            q = q.filter(FaultReason.is_active == True)
        rows = [
            {'id': r.id, 'code': r.code, 'name_nl': r.name_nl, 'name_ru': r.name_ru,
             'category': r.category or 'mechanical', 'is_active': bool(r.is_active),
             'sort_order': int(r.sort_order or 100)}
            for r in q.order_by(FaultReason.sort_order, FaultReason.id).all()
        ]
        _FAULT_REASON_CACHE[key] = rows
        _FAULT_REASON_CACHE['at'] = now
        return list(rows)
    except Exception:
        return []


def detect_repeat_fault(machine_id, created_at=None, exclude_fault_id=None, days=REPEAT_FAULT_WINDOW_DAYS):
    """Проверить, была ли поломка того же станка за последние N дней (по умолчанию 14)."""
    if not machine_id:
        return None
    try:
        from models import FaultReport
        ref = created_at or now_local()
        window_start = ref - timedelta(days=days)
        q = FaultReport.query.filter(
            FaultReport.machine_id == machine_id,
            FaultReport.status != 'rejected',
            not_deleted(FaultReport),
            FaultReport.created_at >= window_start,
            FaultReport.created_at <= ref,
        )
        if exclude_fault_id:
            q = q.filter(FaultReport.id != exclude_fault_id)
        return q.order_by(FaultReport.created_at.desc()).first()
    except Exception:
        return None


# ───────────── Сквозное списание запчастей + авто-заявка поставщику ─────────────

def _parse_parts_input(parts_raw):
    """Привести список запчастей (list[dict] или JSON-строку) к валидному виду."""
    import json as _json
    if not parts_raw:
        return []
    if isinstance(parts_raw, str):
        s = parts_raw.strip()
        if not s:
            return []
        try:
            parts_raw = _json.loads(s)
        except Exception:
            return []
    if not isinstance(parts_raw, list):
        return []
    out = []
    for p in parts_raw:
        if not isinstance(p, dict):
            continue
        pid = safe_int(p.get('part_id') or p.get('warehouse_item_id') or p.get('item_id'))
        qty = safe_float(p.get('quantity') or p.get('qty'), 0) or 0
        if pid and qty > 0:
            out.append({'part_id': pid, 'quantity': qty, 'name': (p.get('name') or '').strip(), 'note': (p.get('note') or '').strip()})
    return out


def auto_deduct_parts_and_reorder(parts_raw, *, machine_id=None, fault_id=None, requester_id=None,
                                  source='from_two', ref_label='', auto_reorder=True, commit=False):
    """Списать запчасти со склада и создать черновик PurchaseRequest, если остаток <= minimum.

    Возвращает dict:
      {'deducted': [...], 'auto_requests': [...], 'errors': [...]}
    """
    from models import db, VoorraadItem, PurchaseRequest, User
    from logs import create_notifications
    parsed = _parse_parts_input(parts_raw)
    result = {'deducted': [], 'auto_requests': [], 'errors': []}
    if not parsed:
        return result

    uid = requester_id if requester_id is not None else resolve_user_id()
    # Для PurchaseRequest.requester_id нужен NOT NULL user.id (или первый активный админ)
    req_uid = uid
    if req_uid is None:
        adm = User.query.filter_by(role='admin', is_active_user=True).first()
        req_uid = adm.id if adm else None

    machine_serial = ''
    fault_number = ''
    fault_desc = ''
    if machine_id:
        try:
            from models import Machine
            m = db.session.get(Machine, machine_id)
            if m:
                machine_serial = m.serial_number or ''
        except Exception:
            pass
    if fault_id:
        try:
            from models import FaultReport
            f = db.session.get(FaultReport, fault_id)
            if f:
                fault_number = f'#{f.serial_no or f.id}'
                fault_desc = f.title or ''
                if not machine_id and f.machine_id:
                    machine_id = f.machine_id
                    if f.machine:
                        machine_serial = f.machine.serial_number or ''
        except Exception:
            pass

    _notif_rows = []
    recent_cutoff = now_local() - timedelta(days=7)

    for p in parsed:
        pid = p['part_id']
        qty = p['quantity']
        item = db.session.get(VoorraadItem, pid)
        if not item:
            result['errors'].append(f'Item #{pid} not found')
            continue
        avail = float(item.hoeveelheid or 0)
        # Списываем (склад может уйти в 0; если уже 0 — всё равно логируем предупреждение)
        actual_deduct = min(qty, avail) if avail > 0 else 0.0
        if actual_deduct > 0:
            adjust_stock(
                pid, -actual_deduct, mt='uitgaand',
                opmerking=(f'{ref_label}: {item.naam} -{actual_deduct:g} {item.eenheid or ""}'.strip()),
                user_id=uid,
            )
            db.session.flush()
            db.session.expire(item)
        result['deducted'].append({
            'part_id': pid, 'name': item.naam, 'unit': item.eenheid or 'st',
            'qty': actual_deduct, 'requested_qty': qty, 'remaining': float(item.hoeveelheid or 0),
        })

        # Проверка минимального остатка -> авто-заявка поставщику (с анти-дублём!)
        if auto_reorder:
            cur_qty = float(item.hoeveelheid or 0)
            min_qty = float(item.minimum or 0)
            if min_qty > 0 and cur_qty <= min_qty:
                dup = PurchaseRequest.query.filter(
                    PurchaseRequest.warehouse_item_id == item.id,
                    PurchaseRequest.status.in_(('pending', 'approved')),
                    PurchaseRequest.created_at >= recent_cutoff,
                ).first()
                if not dup and req_uid is not None:
                    order_qty = max(1.0, round((min_qty * 2.0) - cur_qty, 2))
                    urg = 'critical' if cur_qty <= 0 else 'high'
                    pr = PurchaseRequest(
                        fault_id=fault_id,
                        machine_id=machine_id,
                        warehouse_item_id=item.id,
                        requester_id=req_uid,
                        machine_serial=machine_serial,
                        fault_number=fault_number or (ref_label[:50] if ref_label else ''),
                        fault_description=fault_desc or (ref_label[:200] if ref_label else ''),
                        part_name=item.naam,
                        part_catalog=item.supplier_part_number or '',
                        quantity=order_qty,
                        unit=item.eenheid or 'st',
                        urgency=urg,
                        reason=(f'Automatische bestelaanvraag: voorraad onder minimum na verbruik '
                                f'({ref_label or source}). Resterend: {cur_qty:g} {item.eenheid or ""}, minimum: {min_qty:g}.'),
                        source='auto_low_stock',
                        status='pending',
                    )
                    db.session.add(pr)
                    db.session.flush()
                    result['auto_requests'].append({'id': pr.id, 'part_name': item.naam, 'qty': order_qty, 'urgency': urg})
                    # Уведомляем админов и директоров о созданной авто-заявке
                    from flask import url_for as _uf
                    admins = User.query.filter(User.role.in_(('admin', 'director')), User.is_active_user == True).all()
                    for adm_u in admins:
                        _notif_rows.append({
                            'user_id': adm_u.id,
                            'title': 'Lage voorraad — bestelaanvraag aangemaakt',
                            'message': f'{item.naam}: {cur_qty:g} {item.eenheid or ""} (min {min_qty:g}) — automatisch aangevraagd ({order_qty:g})',
                            'type': 'warning',
                            'link': _uf('purchase.purchase_request_detail', request_id=pr.id),
                        })

    if commit:
        safe_commit()
    if _notif_rows:
        try:
            create_notifications(_notif_rows)
        except Exception:
            pass
    return result
