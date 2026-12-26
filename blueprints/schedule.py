"""
schedule blueprint
"""
from datetime import date, datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, Monteur, User, WeekendShift, WorkSchedule, Vacation, now_local)
from utils import resolve_user_id
from utils import (get_belgian_holidays, role_required, safe_commit, safe_int,
                   log_audit, WORK_SHIFT_TYPES, OFF_SHIFT_TYPES, get_day_shift,
                   SHIFT_PRESETS, SHIFT_PRESET_ORDER,
                   list_shift_definitions, get_shift_definition,
                   is_working_shift_type, ensure_builtin_shift_definitions,
                   rotation_week_slot, get_rotation_shift_code, get_effective_shift,
                   get_effective_shifts_bulk, invalidate_shift_cache, _rotation_code_from)
from security import director_only

bp = Blueprint('schedule', __name__)

# Явная «пустая» ячейка: день без смены и без дефолта WorkSchedule
EMPTY_SHIFT_TYPE = 'empty'


def _is_schedule_head(user):
    """Начальник технической службы / руководство: admin и director."""
    return user.has_role('admin', 'director')


def _shifts_for_tpl():
    """Шаблоны смен для шаблонов страниц (активные, по порядку)."""
    rows = list_shift_definitions()
    return [
        {
            'id': getattr(s, 'id', None),
            'code': s.code,
            'name': s.name,
            'start': s.start,
            'end': s.end,
            'break_minutes': s.break_minutes or 60,
            'color': s.color or '#27ae60',
            'is_builtin': bool(getattr(s, 'is_builtin', False)),
        }
        for s in rows
    ]


def _tech_monteurs():
    """Активные механики с привязанным User (техслужба) — без N+1 на m.user."""
    from sqlalchemy.orm import joinedload
    monteurs = Monteur.query.options(joinedload(Monteur.user)).filter_by(actief=True).order_by(Monteur.naam).all()
    return [m for m in monteurs if m.user_id]


# Отсутствия, которые сводим в периоды «с–по» под графиком (Maandplanning).
ABSENCE_SHIFT_TYPES = ('vacation', 'dayoff', 'sick')

# Типы заявок Vacations -> категории сводки. unpaid = отпуск без сохранения.
VACATION_TYPE_MAP = {'vacation': 'vacation', 'sick': 'sick',
                     'personal': 'dayoff', 'unpaid': 'vacation'}


def _build_absence_periods(marks, names, first_day, last_day):
    """Периоды отсутствий из дневных отметок.

    marks: список (user_id, date, shift_type) — одна отметка на (user, date).
    Дни одного типа подряд (календарно) сводятся в один период; границы «с–по»
    показываются полностью, даже если выходят за пределы месяца.
    """
    by_key = {}
    for uid, d, st in marks:
        if st in ABSENCE_SHIFT_TYPES:
            by_key.setdefault((uid, st), []).append(d)
    periods = []
    for (uid, st), dates in by_key.items():
        dates = sorted(set(dates))
        start = prev = dates[0]
        for d in dates[1:] + [None]:
            if d is not None and (d - prev).days == 1:
                prev = d
                continue
            if start <= last_day and prev >= first_day:
                periods.append({
                    'name': names.get(uid, '?'),
                    'type': st,
                    'date_from': start,
                    'date_to': prev,
                })
            if d is not None:
                start = prev = d
    order = {'vacation': 0, 'dayoff': 1, 'sick': 2}
    periods.sort(key=lambda p: (order.get(p['type'], 9), p['date_from'], p['name']))
    return periods


def _absence_periods(users, first_day, last_day):
    """Периоды отсутствий (отпуск/отгул/болезнь) для сводки под графиком.

    Источники: отметки ячеек графика (WeekendShift) + утверждённые заявки из
    модуля Vacations. При совпадении дня заявка важнее ручной отметки.
    """
    if not users:
        return []
    uid_list = [u.id for u in users]
    # Ограничиваем выборку SQL-диапазоном (с буфером ±45 дней для склейки смежных периодов)
    win_start = first_day - timedelta(days=45)
    win_end = last_day + timedelta(days=45)
    rows = (WeekendShift.query
            .filter(WeekendShift.user_id.in_(uid_list),
                    WeekendShift.shift_type.in_(ABSENCE_SHIFT_TYPES),
                    WeekendShift.date >= win_start,
                    WeekendShift.date <= win_end)
            .order_by(WeekendShift.user_id, WeekendShift.date, WeekendShift.id)
            .all())
    marks = {}
    for r in rows:
        marks[(r.user_id, r.date)] = r.shift_type
    vacs = (Vacation.query
            .filter(Vacation.user_id.in_(uid_list),
                    Vacation.status == 'approved',
                    Vacation.date_from <= last_day,
                    Vacation.date_to >= first_day)
            .all())
    for v in vacs:
        st = VACATION_TYPE_MAP.get(v.vacation_type)
        if not st or not v.date_from or not v.date_to:
            continue
        d = v.date_from
        while d <= v.date_to:
            marks[(v.user_id, d)] = st
            d += timedelta(days=1)
    def _name(u):
        if u.display_name or u.username:
            return u.display_name or u.username
        profs = u.worker_profile or []
        return (profs[0].naam if profs else '') or '?'
    names = {u.id: _name(u) for u in users}
    return _build_absence_periods(
        [(uid, d, st) for (uid, d), st in marks.items()], names, first_day, last_day)


def _parse_hhmm(value, fallback=None):
    if not value:
        return fallback
    try:
        return datetime.strptime(str(value).strip(), '%H:%M').time()
    except (ValueError, TypeError):
        return fallback


def _safe_break_minutes(val, default=60):
    """Safe break_minutes accessor: preserves explicit 0 instead of coercing to 60."""
    if val is None or val == '':
        return int(default)
    try:
        return max(0, int(val))
    except (ValueError, TypeError):
        return int(default)


def _shift_duration_hours(start_str, end_str, break_minutes=0):
    """Рабочие часы смены: (конец − начало − перерыв). Ночная смена — через полночь."""
    start = _parse_hhmm(start_str)
    end = _parse_hhmm(end_str)
    if not start or not end:
        return 0.0
    start_m = start.hour * 60 + start.minute
    end_m = end.hour * 60 + end.minute
    if start_m == end_m:
        return 0.0
    if end_m < start_m:
        end_m += 24 * 60
    br = _safe_break_minutes(break_minutes, 0)
    return max(0.0, round((end_m - start_m - br) / 60.0, 2))


def _fmt_hours(val):
    """Consistent hour formatting for UI & PDF (1 decimal for tenths, 2 for hundredths like 7.25)."""
    try:
        v = round(float(val or 0.0), 2)
    except (ValueError, TypeError):
        return '0.0'
    if abs(v - round(v, 1)) < 1e-6:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _fmt_minutes(mins):
    """Format total break minutes as '21u 00′' (or '45′' when under 1h)."""
    try:
        total = max(0, int(round(float(mins or 0))))
    except (ValueError, TypeError):
        total = 0
    h, m = divmod(total, 60)
    if h > 0:
        return f"{h}u {m:02d}′"
    return f"{m}′"


def _shifts_for_tpl():
    """Шаблоны смен для шаблонов страниц (активные, по порядку)."""
    rows = list_shift_definitions()
    out = []
    for s in rows:
        bm = _safe_break_minutes(getattr(s, 'break_minutes', None), 60)
        net = _shift_duration_hours(s.start, s.end, bm)
        out.append({
            'id': getattr(s, 'id', None),
            'code': s.code,
            'name': s.name,
            'start': s.start,
            'end': s.end,
            'break_minutes': bm,
            'net_hours': net,
            'hours_label': _fmt_hours(net),
            'color': s.color or '#27ae60',
            'is_builtin': bool(getattr(s, 'is_builtin', False)),
        })
    return out


def _shift_duration_hours(start_str, end_str, break_minutes=0):
    """Рабочие часы смены: (конец − начало − перерыв). Ночная смена — через полночь."""
    start = _parse_hhmm(start_str)
    end = _parse_hhmm(end_str)
    if not start or not end:
        return 0.0
    start_m = start.hour * 60 + start.minute
    end_m = end.hour * 60 + end.minute
    if start_m == end_m:
        return 0.0
    if end_m < start_m:
        end_m += 24 * 60
    br = _safe_break_minutes(break_minutes, 0)
    return max(0.0, round((end_m - start_m - br) / 60.0, 2))


GENERIC_DISPLAY_NAMES = {'technicus', 'directeur', 'director', 'administrator', 'admin'}


def _user_display_name(u, worker_names=None):
    """Real display name for schedule tables (prefer Monteur.naam over generic labels)."""
    if worker_names and u.id in worker_names and worker_names[u.id]:
        return worker_names[u.id]
    profs = u.worker_profile or []
    if profs and profs[0].naam:
        dn = (u.display_name or '').strip()
        if not dn or dn.lower() in GENERIC_DISPLAY_NAMES:
            return profs[0].naam.strip()
    if u.display_name or u.username:
        return u.display_name or u.username
    return (profs[0].naam if profs else '') or '?'


def _worker_dates(u):
    """Return (hire_date, fire_date) for a user, checking linked Monteur and User."""
    profs = u.worker_profile or []
    hire = (profs[0].hire_date if profs and profs[0].hire_date else None) or getattr(u, 'hire_date', None)
    fire = (profs[0].fire_date if profs and profs[0].fire_date else None) or getattr(u, 'fire_date', None)
    return hire, fire


def _worker_sick_paid(u):
    """Whether sick days (Ziek) are paid for this worker (default True)."""
    profs = getattr(u, 'worker_profile', None) or []
    if profs:
        val = getattr(profs[0], 'sick_paid', True)
        return True if val is None else bool(val)
    return True


def _worker_vacation_paid(u):
    """Whether vacation days (Vakantie) are paid for this worker (default True)."""
    profs = getattr(u, 'worker_profile', None) or []
    if profs:
        val = getattr(profs[0], 'vacation_paid', True)
        return True if val is None else bool(val)
    return True


def _active_schedule_users(first_day):
    """Return (users, worker_names, schedule_warnings) for active monteurs.

    Active monteurs (actief=True) are NEVER silently hidden by a stale past fire_date;
    instead they stay visible and an admin warning is recorded so the data can be repaired.
    """
    today = now_local().date()
    all_monteurs = (Monteur.query.filter_by(actief=True)
                    .options(db.joinedload(Monteur.user).joinedload(User.worker_profile))
                    .order_by(Monteur.naam).all())
    users = []
    worker_names = {}
    warnings = []
    seen_uids = set()

    for m in all_monteurs:
        if not m.user_id or not m.user:
            warnings.append({
                'kind': 'no_user',
                'worker_id': m.id,
                'name': m.naam,
                'text': f"Actieve monteur '{m.naam}' heeft geen gekoppelde gebruiker.",
            })
            continue
        u = m.user
        if not u.is_active_user:
            warnings.append({
                'kind': 'inactive_user',
                'worker_id': m.id,
                'user_id': u.id,
                'name': m.naam,
                'text': f"Actieve monteur '{m.naam}' is gekoppeld aan inactieve gebruiker '{u.username}'.",
            })
            continue
        if m.user_id in seen_uids:
            continue
        seen_uids.add(m.user_id)
        users.append(u)
        if m.naam and m.naam.strip():
            worker_names[u.id] = m.naam.strip()
        if m.fire_date and m.fire_date < first_day:
            warnings.append({
                'kind': 'stale_fire_date',
                'worker_id': m.id,
                'user_id': u.id,
                'name': m.naam,
                'fire_date': m.fire_date.isoformat(),
                'text': f"Actieve monteur '{m.naam}' heeft verlopen ontslagdatum ({m.fire_date.strftime('%d-%m-%Y')}) — klik op Herstel om te wissen.",
            })
        elif u.fire_date and u.fire_date < today and not m.fire_date:
            warnings.append({
                'kind': 'user_fire_date',
                'worker_id': m.id,
                'user_id': u.id,
                'name': m.naam,
                'fire_date': u.fire_date.isoformat(),
                'text': f"Gebruiker van '{m.naam}' heeft verlopen ontslagdatum ({u.fire_date.strftime('%d-%m-%Y')}) — klik op Herstel.",
            })

    return users, worker_names, warnings


# Код «просто рабочий день» по WorkSchedule, без именованной смены
DEFAULT_WORK_CODE = 'work'

# Легаси-типы WeekendShift → нормальный код
LEGACY_WORK_CODES = {
    'full': DEFAULT_WORK_CODE,
    'morning': 'early',
    'afternoon': 'late',
}


def _match_shift_by_times(start_str, end_str, shift_defs=None):
    """Подобрать шаблон смены по точному интервалу WorkSchedule (start, end)."""
    if not start_str or not end_str:
        return None
    start_str = str(start_str).strip()
    end_str = str(end_str).strip()
    defs = list(shift_defs.values()) if isinstance(shift_defs, dict) else (shift_defs if shift_defs is not None else (list_shift_definitions() or []))
    for sdef in defs:
        code = getattr(sdef, 'code', None)
        if not code:
            continue
        if str(sdef.start).strip() == start_str and str(sdef.end).strip() == end_str:
            return code
    # Стандартный старый шаблон 08:00–17:00 → дневная смена
    if start_str == '08:00' and end_str == '17:00':
        return 'day'
    return None


def _schedule_default_code(sched, shift_defs_map=None):
    """Код смены по умолчанию из WorkSchedule (точное совпадение с шаблоном, иначе 'work')."""
    if not sched:
        return DEFAULT_WORK_CODE
    return _match_shift_by_times(sched.shift_start, sched.shift_end, shift_defs_map) or DEFAULT_WORK_CODE


def _is_default_workday(sched, d_date, weekday, hire=None, fire=None):
    """Единая проверка дефолтного рабочего дня (HTML, сводка часов и PDF)."""
    if not sched:
        return False
    if hire and d_date < hire:
        return False
    if fire and d_date > fire:
        return False
    try:
        wdays = [int(x) for x in str(sched.work_days or '1,2,3,4,5').split(',') if x.strip().isdigit()]
    except ValueError:
        wdays = [1, 2, 3, 4, 5]
    return (weekday + 1) in wdays


def _load_approved_vacations(user_ids, first_day, last_day):
    """Утверждённые заявки из модуля Vacations -> {(user_id, date): 'vacation'|'sick'|'dayoff'}."""
    if not user_ids:
        return {}
    vacs = (Vacation.query
            .filter(Vacation.user_id.in_(user_ids),
                    Vacation.status == 'approved',
                    Vacation.date_from <= last_day,
                    Vacation.date_to >= first_day)
            .all())
    out = {}
    for v in vacs:
        st = VACATION_TYPE_MAP.get(v.vacation_type)
        if not st or not v.date_from or not v.date_to:
            continue
        cur = max(v.date_from, first_day)
        end = min(v.date_to, last_day)
        while cur <= end:
            out[(v.user_id, cur)] = st
            cur += timedelta(days=1)
    return out


def _normalize_work_code(code, shift_defs_map=None):
    """Легаси/неизвестные рабочие коды приводим к колонкам сводки."""
    if not code:
        return DEFAULT_WORK_CODE
    code = LEGACY_WORK_CODES.get(code, code)
    if code == DEFAULT_WORK_CODE:
        return DEFAULT_WORK_CODE
    sdef = (shift_defs_map or {}).get(code) if shift_defs_map is not None else get_shift_definition(code)
    return sdef.code if sdef is not None else DEFAULT_WORK_CODE


def _daily_paid_hours(u, d, sched, defs, hire, fire):
    """Дневная норма оплачиваемых часов сотрудника на дату (для Ziek / Vakantie).

    Начисляется только за рабочие дни сотрудника по его WorkSchedule (не в бельгийский праздник,
    в пределах hire_date..fire_date, и если день входит в work_days; при отсутствии WorkSchedule — пн–пт).
    """
    date = d['date']
    if d.get('is_holiday'):
        return 0.0
    if (hire and date < hire) or (fire and date > fire):
        return 0.0
    if sched is not None:
        if not _is_default_workday(sched, date, d['weekday'], hire, fire):
            return 0.0
        rot_code = _rotation_code_from(sched, date)
        if rot_code and rot_code in (defs or {}):
            sd = defs[rot_code]
            return _shift_duration_hours(sd.start, sd.end, _safe_break_minutes(getattr(sd, 'break_minutes', None), 60))
        def_code = _schedule_default_code(sched, defs)
        if def_code != DEFAULT_WORK_CODE and def_code in (defs or {}):
            sd = defs[def_code]
            return _shift_duration_hours(sd.start, sd.end, _safe_break_minutes(getattr(sd, 'break_minutes', None), 60))
        return _shift_duration_hours(sched.shift_start, sched.shift_end, _safe_break_minutes(getattr(sched, 'break_minutes', None), 60))
    if d['weekday'] >= 5:
        return 0.0
    sd = (defs or {}).get('day')
    if sd is not None:
        return _shift_duration_hours(sd.start, sd.end, _safe_break_minutes(getattr(sd, 'break_minutes', None), 60))
    return 8.0


def _sdef_cell(sdef, source='mark', break_override=None):
    if break_override is not None:
        bm = _safe_break_minutes(break_override, 60)
    else:
        bm = _safe_break_minutes(getattr(sdef, 'break_minutes', None), 60)
    h = _shift_duration_hours(sdef.start, sdef.end, bm)
    letter = (sdef.name[:1] or 'W').upper()
    br_txt = f", pauze {bm}′" if bm > 0 else ", geen pauze"
    return {
        'kind': 'shift',
        'code': sdef.code,
        'name': sdef.name,
        'start': sdef.start,
        'end': sdef.end,
        'break_minutes': bm,
        'break_count': 1 if bm > 0 else 0,
        'hours': h,
        'hours_label': _fmt_hours(h),
        'paid_hours': h,
        'color': sdef.color or '#27ae60',
        'letter': letter,
        'title': f"{sdef.name} {sdef.start}–{sdef.end} ({_fmt_hours(h)}u{br_txt})",
        'source': source,
    }


def _work_cell(sched=None, source='default'):
    if sched and sched.shift_start and sched.shift_end:
        st, en = sched.shift_start, sched.shift_end
        bm = _safe_break_minutes(getattr(sched, 'break_minutes', None), 60)
    else:
        st, en, bm = '09:00', '18:00', 60
    h = _shift_duration_hours(st, en, bm)
    br_txt = f", pauze {bm}′" if bm > 0 else ", geen pauze"
    return {
        'kind': 'work',
        'code': DEFAULT_WORK_CODE,
        'name': _('Work'),
        'start': st,
        'end': en,
        'break_minutes': bm,
        'break_count': 1 if bm > 0 else 0,
        'hours': h,
        'hours_label': _fmt_hours(h),
        'paid_hours': h,
        'color': '#27ae60',
        'letter': '✓',
        'title': f"{_('Work')} {st}–{en} ({_fmt_hours(h)}u{br_txt})",
        'source': source,
    }


def _resolve_day_cell(u, d, sched, mark, vac_type, eff, shift_defs_map, hire, fire):
    """Единый источник правды для одной ячейки графика (HTML, сводка часов и PDF)."""
    defs = shift_defs_map or {}
    date = d['date']

    def _absence_cell(kind, source):
        labels = {
            'off': (_('Off'), '✗', '#e74c3c'),
            'sick': (_('Sick'), 'Z', '#f39c12'),
            'dayoff': (_('Day off'), 'F', '#16a085'),
            'vacation': (_('Vacation'), 'V', '#8e44ad'),
        }
        nm, lt, col = labels[kind]
        is_paid_kind = (kind == 'sick' and _worker_sick_paid(u)) or (kind == 'vacation' and _worker_vacation_paid(u))
        paid_h = _daily_paid_hours(u, d, sched, defs, hire, fire) if is_paid_kind else 0.0
        base_t = f"{nm} ({_('approved')})" if source == 'vacation' else nm
        if kind in ('sick', 'vacation') and not is_paid_kind:
            title = f"{base_t} · onbetaald"
        elif paid_h > 0:
            title = f"{base_t} · betaald: {_fmt_hours(paid_h)}u"
        else:
            title = base_t
        return {
            'kind': kind, 'code': '', 'name': nm, 'start': '', 'end': '', 'break_minutes': 0, 'break_count': 0,
            'hours': 0.0, 'hours_label': '0.0', 'paid_hours': round(paid_h, 2), 'paid_hours_label': _fmt_hours(paid_h),
            'color': col, 'letter': lt, 'title': title, 'source': source,
        }

    # 1. Явная ручная отметка WeekendShift — высший приоритет
    if mark is not None:
        mt = mark.shift_type or ''
        if mt in OFF_SHIFT_TYPES:
            return _absence_cell(mt, 'mark')
        if mt == EMPTY_SHIFT_TYPE:
            return {'kind': 'empty', 'code': '', 'name': _('Empty day'), 'start': '', 'end': '', 'break_minutes': 0, 'break_count': 0,
                    'hours': 0.0, 'hours_label': '0.0', 'paid_hours': 0.0, 'color': '', 'letter': '', 'title': _('Empty day'), 'source': 'mark'}
        # Легаси-отметки full / morning / afternoon
        if mt == 'morning':
            if 'early' in defs:
                return _sdef_cell(defs['early'], source='mark')
            return {'kind': 'work', 'code': 'early', 'name': _('Early Shift'), 'start': '06:00', 'end': '14:00',
                    'break_minutes': 60, 'break_count': 1, 'hours': 7.0, 'hours_label': '7.0', 'paid_hours': 7.0,
                    'color': '#e67e22', 'letter': 'E', 'title': f"{_('Early Shift')} 06:00–14:00 (7.0u, pauze 60′)", 'source': 'mark'}
        if mt == 'afternoon':
            if 'late' in defs:
                return _sdef_cell(defs['late'], source='mark')
            return {'kind': 'work', 'code': 'late', 'name': _('Late Shift'), 'start': '14:00', 'end': '22:00',
                    'break_minutes': 60, 'break_count': 1, 'hours': 7.0, 'hours_label': '7.0', 'paid_hours': 7.0,
                    'color': '#2980b9', 'letter': 'L', 'title': f"{_('Late Shift')} 14:00–22:00 (7.0u, pauze 60′)", 'source': 'mark'}
        if mt == 'full':
            # Если у работника есть конкретная именованная смена по WorkSchedule — считаем в неё, не в пустой Werk
            def_code = _schedule_default_code(sched, defs) if sched else DEFAULT_WORK_CODE
            if def_code != DEFAULT_WORK_CODE and def_code in defs:
                return _sdef_cell(defs[def_code], source='mark')
            return _work_cell(sched, source='mark')
        # Именованная смена (early/day/late/c04/...)
        sdef = defs.get(mt) or get_shift_definition(mt)
        if sdef is not None:
            return _sdef_cell(sdef, source='mark')
        return _work_cell(sched, source='mark')

    # 2. Утверждённый отпуск / больничный / отгул из модуля Vacations
    if vac_type and vac_type in OFF_SHIFT_TYPES:
        return _absence_cell(vac_type, 'vacation')

    # 3. Вне дат приёма / увольнения
    if (hire and date < hire) or (fire and date > fire):
        return {'kind': 'offday', 'code': '', 'name': '', 'start': '', 'end': '', 'break_minutes': 0, 'break_count': 0,
                'hours': 0.0, 'hours_label': '0.0', 'paid_hours': 0.0, 'color': '', 'letter': '·', 'title': '', 'source': 'range'}

    # 4. Итоговая смена из ротации / effective_shifts
    if eff:
        ecode = eff.get('code')
        sdef = defs.get(ecode) if ecode else None
        if sdef is not None:
            return _sdef_cell(sdef, source=eff.get('source', 'rotation'))
        if eff.get('start') and eff.get('end'):
            bm = _safe_break_minutes(eff.get('break_minutes'), 60)
            h = _shift_duration_hours(eff['start'], eff['end'], bm)
            return {'kind': 'shift', 'code': ecode or DEFAULT_WORK_CODE, 'name': eff.get('name') or _('Work'),
                    'start': eff['start'], 'end': eff['end'], 'break_minutes': bm, 'break_count': 1 if bm > 0 else 0,
                    'hours': h, 'hours_label': _fmt_hours(h), 'paid_hours': h,
                    'color': eff.get('color') or '#27ae60', 'letter': (eff.get('name') or 'W')[:1].upper(),
                    'title': f"{eff.get('name') or _('Work')} {eff['start']}–{eff['end']} ({_fmt_hours(h)}u)", 'source': eff.get('source', 'rotation')}

    # 5. Бельгийский государственный праздник
    if d.get('is_holiday'):
        return {'kind': 'holiday', 'code': '', 'name': d.get('holiday_name') or '', 'start': '', 'end': '', 'break_minutes': 0, 'break_count': 0,
                'hours': 0.0, 'hours_label': '0.0', 'paid_hours': 0.0, 'color': '', 'letter': '🎉', 'title': d.get('holiday_name') or '', 'source': 'holiday'}

    # 6. Обычный рабочий день по WorkSchedule
    if _is_default_workday(sched, date, d['weekday'], hire, fire):
        def_code = _schedule_default_code(sched, defs)
        if def_code != DEFAULT_WORK_CODE and def_code in defs:
            sdef_bm = _safe_break_minutes(getattr(defs[def_code], 'break_minutes', None), 60)
            sched_bm = _safe_break_minutes(getattr(sched, 'break_minutes', None), sdef_bm) if sched else sdef_bm
            return _sdef_cell(defs[def_code], source='default', break_override=sched_bm)
        return _work_cell(sched, source='default')

    # 7. Выходной
    return {'kind': 'offday', 'code': '', 'name': '', 'start': '', 'end': '', 'break_minutes': 0, 'break_count': 0,
            'hours': 0.0, 'hours_label': '0.0', 'paid_hours': 0.0, 'color': '', 'letter': '·', 'title': '', 'source': 'offday'}


def _hours_summary(users, days, effective, shift_map, user_schedules, shift_defs_map=None, worker_names=None, vacation_map=None):
    """Сводка часов, оплачиваемых часов (incl. Ziek & Vakantie) и пауз за месяц (под графиком).

    Расчёт полностью согласован с сеткой Maandplanning и PDF через _resolve_day_cell:
    - Gewerkt (отработанные часы) = shift end − start − break_minutes.
    - Ziek (больничный) и Vakantie (отпуск) в рабочие дни сотрудника входят в Betaalde uren (оплачиваемые часы).
    - Uit (нерабочий) и Vrije dag (отгул) считаются днями без оплачиваемых часов.
    - Pauzes = суммарное время пауз и их количество по отработанным сменам.
    """
    defs = shift_defs_map or {}
    vac_map = vacation_map or {}

    base_shift_cols = []
    seen_codes = set()
    for sdef in (list_shift_definitions() or []):
        code = getattr(sdef, 'code', None)
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        bm = _safe_break_minutes(getattr(sdef, 'break_minutes', None), 60)
        net = _shift_duration_hours(sdef.start, sdef.end, bm)
        br_note = f"−{bm}′" if bm > 0 else '0′'
        base_shift_cols.append({
            'code': code,
            'name': sdef.name,
            'color': sdef.color or '#27ae60',
            'start': sdef.start,
            'end': sdef.end,
            'break_minutes': bm,
            'net_hours': net,
            'hours_label': _fmt_hours(net),
            'br_note': br_note,
        })

    absence_defs = [
        ('off', _('Off'), '#e74c3c', False),
        ('sick', _('Sick'), '#f39c12', True),
        ('dayoff', _('Day off'), '#16a085', False),
        ('vacation', _('Vacation'), '#8e44ad', True),
    ]
    paid_absence_codes = {code for code, _n, _c, is_paid in absence_defs if is_paid}

    rows = []
    totals_hours = {c['code']: 0.0 for c in base_shift_cols}
    totals_days = {c['code']: 0 for c in base_shift_cols}
    totals_absence = {code: 0 for code, _n, _c, _p in absence_defs}
    totals_absence_hours = {code: 0.0 for code in paid_absence_codes}
    work_col_used = False
    work_time_hints = set()
    grand_hours = 0.0
    grand_paid_hours = 0.0
    grand_paid_days = 0
    grand_break_minutes = 0
    grand_break_count = 0
    grand_days = 0

    for u in users:
        sched = user_schedules.get(u.id)
        hire, fire = _worker_dates(u)
        sick_paid = _worker_sick_paid(u)
        vacation_paid = _worker_vacation_paid(u)
        hours_by = {c['code']: 0.0 for c in base_shift_cols}
        days_by = {c['code']: 0 for c in base_shift_cols}
        absence_by = {code: 0 for code, _n, _c, _p in absence_defs}
        absence_hours_by = {code: 0.0 for code in paid_absence_codes}
        total_hours = 0.0
        total_days = 0
        absence_paid_hours = 0.0
        break_minutes_total = 0
        break_count = 0

        for d in days:
            date = d['date']
            cell = _resolve_day_cell(
                u, d, sched, shift_map.get((u.id, date)), vac_map.get((u.id, date)),
                effective.get((u.id, date)), defs, hire, fire
            )
            kind = cell['kind']
            if kind in OFF_SHIFT_TYPES:
                if kind in absence_by:
                    absence_by[kind] += 1
                if kind in paid_absence_codes:
                    ah = round(float(cell.get('paid_hours') or 0.0), 2)
                    absence_hours_by[kind] = round(absence_hours_by[kind] + ah, 2)
                    absence_paid_hours = round(absence_paid_hours + ah, 2)
                    if ah > 0:
                        grand_paid_days += 1
                continue
            if kind in ('empty', 'holiday', 'offday'):
                continue

            code = cell['code'] or DEFAULT_WORK_CODE
            h = round(float(cell['hours'] or 0.0), 2)
            bm = _safe_break_minutes(cell.get('break_minutes'), 0)
            bc = int(cell.get('break_count') or (1 if bm > 0 else 0))
            if code == DEFAULT_WORK_CODE:
                work_col_used = True
                if cell['start'] and cell['end']:
                    work_time_hints.add(f"{cell['start']}–{cell['end']}")
            if code not in hours_by:
                hours_by[code] = 0.0
                days_by[code] = 0
                totals_hours.setdefault(code, 0.0)
                totals_days.setdefault(code, 0)
            hours_by[code] = round(hours_by[code] + h, 2)
            days_by[code] += 1
            total_hours = round(total_hours + h, 2)
            total_days += 1
            grand_paid_days += 1
            if bm > 0:
                break_minutes_total += bm
                break_count += bc

        paid_hours = round(total_hours + absence_paid_hours, 2)

        for code in list(hours_by.keys()):
            totals_hours[code] = round(totals_hours.get(code, 0.0) + hours_by[code], 2)
            totals_days[code] = totals_days.get(code, 0) + days_by[code]
        for code in absence_by:
            totals_absence[code] += absence_by[code]
        for code in paid_absence_codes:
            totals_absence_hours[code] = round(totals_absence_hours[code] + absence_hours_by[code], 2)
        grand_hours = round(grand_hours + total_hours, 2)
        grand_paid_hours = round(grand_paid_hours + paid_hours, 2)
        grand_break_minutes += break_minutes_total
        grand_break_count += break_count
        grand_days += total_days

        rows.append({
            'user_id': u.id,
            'name': _user_display_name(u, worker_names),
            'sick_paid': sick_paid,
            'vacation_paid': vacation_paid,
            'hours_by': hours_by,
            'hours_labels_by': {k: _fmt_hours(v) for k, v in hours_by.items()},
            'days_by': days_by,
            'absence_by': absence_by,
            'absence_hours_by': absence_hours_by,
            'absence_hours_labels_by': {k: _fmt_hours(v) for k, v in absence_hours_by.items()},
            'absence_paid_hours': round(absence_paid_hours, 2),
            'absence_paid_hours_label': _fmt_hours(absence_paid_hours),
            'total_hours': round(total_hours, 2),
            'total_hours_label': _fmt_hours(total_hours),
            'total_days': total_days,
            'paid_hours': paid_hours,
            'paid_hours_label': _fmt_hours(paid_hours),
            'break_minutes_total': break_minutes_total,
            'break_count': break_count,
            'break_label': _fmt_minutes(break_minutes_total),
        })

    shift_cols = list(base_shift_cols)
    if work_col_used:
        w_hint = ', '.join(sorted(work_time_hints)) if work_time_hints else ''
        shift_cols.append({
            'code': DEFAULT_WORK_CODE,
            'name': _('Work'),
            'color': '#27ae60',
            'start': w_hint,
            'end': '',
            'break_minutes': None,
            'net_hours': None,
            'hours_label': '',
            'br_note': '',
        })
    else:
        totals_hours.pop(DEFAULT_WORK_CODE, None)
        totals_days.pop(DEFAULT_WORK_CODE, None)
        for r in rows:
            r['hours_by'].pop(DEFAULT_WORK_CODE, None)
            r['hours_labels_by'].pop(DEFAULT_WORK_CODE, None)
            r['days_by'].pop(DEFAULT_WORK_CODE, None)

    return {
        'shift_cols': shift_cols,
        'absence_defs': [{'code': c, 'name': n, 'color': col, 'paid': is_paid} for c, n, col, is_paid in absence_defs],
        'paid_absence_codes': list(paid_absence_codes),
        'rows': rows,
        'totals_hours': {k: round(v, 2) for k, v in totals_hours.items()},
        'totals_hours_labels': {k: _fmt_hours(v) for k, v in totals_hours.items()},
        'totals_days': totals_days,
        'totals_absence': totals_absence,
        'totals_absence_hours': {k: round(v, 2) for k, v in totals_absence_hours.items()},
        'totals_absence_hours_labels': {k: _fmt_hours(v) for k, v in totals_absence_hours.items()},
        'grand_hours': round(grand_hours, 2),
        'grand_hours_label': _fmt_hours(grand_hours),
        'grand_paid_hours': round(grand_paid_hours, 2),
        'grand_paid_hours_label': _fmt_hours(grand_paid_hours),
        'grand_paid_days': grand_paid_days,
        'grand_break_minutes': grand_break_minutes,
        'grand_break_count': grand_break_count,
        'grand_break_label': _fmt_minutes(grand_break_minutes),
        'grand_days': grand_days,
    }


@bp.route('/schedule')
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def schedule_list():
    monteurs = Monteur.query.filter_by(actief=True).order_by(Monteur.naam).all()
    # Only monteurs with linked user accounts can have schedules
    monteur_user_ids = [m.user_id for m in monteurs if m.user_id]
    schedules = WorkSchedule.query.filter(WorkSchedule.user_id.in_(monteur_user_ids)).all() if monteur_user_ids else []
    return render_template('schedule.html', monteurs=monteurs, schedules=schedules,
                           shift_defs=_shifts_for_tpl())


# ── Шаблоны смен (свои смены: добавление / правка) ──────────────────

@bp.route('/schedule/shifts')
@login_required
@role_required('admin', 'director')
@director_only()
def shift_defs_page():
    ensure_builtin_shift_definitions()
    from models import ShiftDefinition
    rows = (ShiftDefinition.query
            .order_by(ShiftDefinition.sort_order, ShiftDefinition.name).all())
    return render_template('shift_defs.html', shift_defs=rows)


@bp.route('/schedule/shifts/new', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def shift_def_new():
    from models import ShiftDefinition, db
    name = (request.form.get('name') or '').strip()
    start = (request.form.get('start') or '').strip()
    end = (request.form.get('end') or '').strip()
    break_minutes = safe_int(request.form.get('break_minutes'), 60)
    color = (request.form.get('color') or '#3498db').strip() or '#3498db'
    if not name or not start or not end:
        flash(_('Name, start and end are required'), 'error')
        return redirect(url_for('schedule.shift_defs_page'))
    # уникальный код
    n = ShiftDefinition.query.count()
    code = f'c{n + 1:02d}'
    while ShiftDefinition.query.filter_by(code=code).first():
        n += 1
        code = f'c{n + 1:02d}'
    max_sort = db.session.query(db.func.max(ShiftDefinition.sort_order)).scalar() or 0
    db.session.add(ShiftDefinition(
        code=code, name=name, start=start, end=end,
        break_minutes=break_minutes, color=color,
        sort_order=max_sort + 10, is_builtin=False, is_active=True,
    ))
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        flash(_('Shift saved'), 'success')
        invalidate_shift_cache()
        log_audit('shift_def_create', 'shift_definition', None, f'{code} {name} {start}-{end}')
    return redirect(url_for('schedule.shift_defs_page'))


@bp.route('/schedule/shifts/<int:item_id>/update', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def shift_def_update(item_id):
    from models import ShiftDefinition
    s = ShiftDefinition.query.get_or_404(item_id)
    name = (request.form.get('name') or '').strip()
    start = (request.form.get('start') or '').strip()
    end = (request.form.get('end') or '').strip()
    if name:
        s.name = name
    if start:
        s.start = start
    if end:
        s.end = end
    s.break_minutes = safe_int(request.form.get('break_minutes'), s.break_minutes or 60)
    color = (request.form.get('color') or '').strip()
    if color:
        s.color = color
    if 'is_active' in request.form:
        s.is_active = True
    elif not s.is_builtin:
        s.is_active = False
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        flash(_('Shift saved'), 'success')
        invalidate_shift_cache()
        log_audit('shift_def_update', 'shift_definition', s.id, f'{s.code} {s.name} {s.start}-{s.end}')
    return redirect(url_for('schedule.shift_defs_page'))


@bp.route('/schedule/shifts/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def shift_def_delete(item_id):
    from models import ShiftDefinition, db
    s = ShiftDefinition.query.get_or_404(item_id)
    if s.is_builtin:
        flash(_('Built-in shift cannot be deleted'), 'error')
        return redirect(url_for('schedule.shift_defs_page'))
    code = s.code
    db.session.delete(s)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        flash(_('Shift deleted'), 'success')
        invalidate_shift_cache()
        log_audit('shift_def_delete', 'shift_definition', item_id, code)
    return redirect(url_for('schedule.shift_defs_page'))


@bp.route('/schedule/test-push', methods=['POST'])
@login_required
@role_required('admin')
def schedule_test_push():
    """Тестовое оповещение (только админ): конкретному механику или всем."""
    from logs import create_notification
    data = request.get_json() if request.is_json else request.form
    target = (data.get('target') or 'all').strip()
    message = (data.get('message') or '').strip() or _('Test notification from ProMaster')

    monteurs = Monteur.query.filter_by(actief=True).order_by(Monteur.naam).all()
    targets = []
    if target == 'all':
        for m in monteurs:
            if m.user_id and m.user and m.user.is_active_user:
                targets.append(m.user)
    else:
        uid = safe_int(target)
        u = User.query.get(uid) if uid else None
        if u:
            targets.append(u)

    if not targets:
        if request.is_json:
            return jsonify({'error': _('Select a mechanic')}), 400
        flash(_('Select a mechanic'), 'error')
        return redirect(url_for('schedule.schedule_list'))

    for u in targets:
        create_notification(u.id, 'Test push',
            message,
            'info',
            '/schedule',
        )
    log_audit('test_push', 'schedule', None,
              f'to {len(targets)} user(s): {message[:80]}')
    if request.is_json:
        return jsonify({'ok': True, 'sent': len(targets)})
    flash(_('Test notification sent') + f' ({len(targets)})', 'success')
    return redirect(url_for('schedule.schedule_list'))


@bp.route('/schedule/<int:user_id>', methods=['GET', 'POST'])
@login_required
def schedule_user(user_id):
    is_self = (resolve_user_id() == user_id)
    if not current_user.has_role('admin', 'director') and not is_self:
        flash(_('Access denied'), 'error')
        return redirect(url_for('schedule.schedule_list'))
    user = db.get_or_404(User, user_id)
    if request.method == 'POST':
        if not current_user.has_role('admin', 'director') and not director_can():
            flash(_('Access denied. Insufficient rights.'), 'error')
            return redirect(url_for('schedule.schedule_list'))
        work_days = ','.join(request.form.getlist('work_days'))
        WorkSchedule.query.filter_by(user_id=user.id, is_active=True).update({'is_active': False}, synchronize_session=False)
        s = WorkSchedule(
            user_id=user.id,
            name=(request.form.get('name') or 'Day Shift').strip(),
            shift_start=(request.form.get('shift_start') or '09:00').strip(),
            shift_end=(request.form.get('shift_end') or '18:00').strip(),
            break_minutes=safe_int(request.form.get('break_minutes'), 60),
            work_days=work_days or '1,2,3,4,5',
            rotation_w1=(request.form.get('rotation_w1') or '').strip(),
            rotation_w2=(request.form.get('rotation_w2') or '').strip(),
            is_active=True,
        )
        db.session.add(s)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('schedule.schedule_list'))
        invalidate_shift_cache()
        log_audit('schedule_create', 'work_schedule', user.id,
                  f'{user.username}: {s.name} {s.shift_start}-{s.shift_end} days={s.work_days}')
        flash(_('Schedule created'), 'success')
    schedules = WorkSchedule.query.filter_by(user_id=user.id).all()
    return render_template('schedule_user.html', user=user, schedules=schedules,
                           shift_defs=_shifts_for_tpl())


@bp.route('/schedule/<int:user_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_delete(user_id):
    user = User.query.get_or_404(user_id)
    old_rows = WorkSchedule.query.filter_by(user_id=user.id).all()
    snap = [{'id': r.id, 'name': r.name, 'start': r.shift_start, 'end': r.shift_end, 'days': r.work_days, 'active': bool(r.is_active)} for r in old_rows]
    deleted = WorkSchedule.query.filter_by(user_id=user.id).delete()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('schedule.schedule_list'))
    invalidate_shift_cache()
    log_audit('schedule_delete', 'work_schedule', user.id,
              f'{user.username} deleted={deleted} backup={json.dumps(snap, ensure_ascii=False)[:800]}')
    # Автоматически восстановить стандартный график, если это активный механик,
    # чтобы работник не выпал из Maandplanning
    restored = False
    if deleted and user.is_active_user and user.worker_profile and any(w.actief for w in user.worker_profile):
        from schema import ensure_mechanic_schedules
        ensure_mechanic_schedules()
        invalidate_shift_cache()
        restored = bool(WorkSchedule.query.filter_by(user_id=user.id, is_active=True).first())
    msg = (_('Schedule deleted for') + ' ' + (user.display_name or user.username) + f' ({deleted})')
    if restored:
        msg += ' — ' + _('Standard Day Shift (09:00-18:00) restored')
    flash(msg, 'success')
    return redirect(url_for('schedule.schedule_list'))


@bp.route('/schedule/item/<int:item_id>/update', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_item_update(item_id):
    """Правка одного графика механика (когда планов несколько)."""
    s = WorkSchedule.query.get_or_404(item_id)
    if not current_user.has_role('admin', 'director') and current_user.id != s.user_id:
        flash(_('Access denied'), 'error')
        return redirect(url_for('schedule.schedule_list'))
    s.name = (request.form.get('name') or s.name or '').strip() or s.name
    s.shift_start = request.form.get('shift_start') or s.shift_start
    s.shift_end = request.form.get('shift_end') or s.shift_end
    s.break_minutes = safe_int(request.form.get('break_minutes'), _safe_break_minutes(s.break_minutes, 60))
    days = request.form.getlist('work_days')
    if days:
        s.work_days = ','.join(days)
    if 'rotation_w1' in request.form:
        s.rotation_w1 = (request.form.get('rotation_w1') or '').strip()
    if 'rotation_w2' in request.form:
        s.rotation_w2 = (request.form.get('rotation_w2') or '').strip()
    if 'is_active' in request.form:
        # единственный активный на пользователя
        WorkSchedule.query.filter(WorkSchedule.user_id == s.user_id, WorkSchedule.id != s.id).update({'is_active': False})
        s.is_active = True
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        invalidate_shift_cache()
        log_audit('schedule_update', 'work_schedule', s.id,
                  f'user={s.user_id} {s.name} {s.shift_start}-{s.shift_end} days={s.work_days} active={s.is_active}')
        flash(_('Schedule saved'), 'success')
    return redirect(url_for('schedule.schedule_user', user_id=s.user_id))


@bp.route('/schedule/item/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_item_delete(item_id):
    s = WorkSchedule.query.get_or_404(item_id)
    uid = s.user_id
    info = f'user={uid} {s.name} {s.shift_start}-{s.shift_end} days={s.work_days}'
    db.session.delete(s)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        invalidate_shift_cache()
        log_audit('schedule_item_delete', 'work_schedule', item_id, info)
        # Если удалили последний активный график активного механика — восстановить дефолтный
        u = User.query.get(uid)
        if u and u.is_active_user and u.worker_profile and any(w.actief for w in u.worker_profile):
            if not WorkSchedule.query.filter_by(user_id=uid, is_active=True).first():
                from schema import ensure_mechanic_schedules
                ensure_mechanic_schedules()
                invalidate_shift_cache()
        flash(_('Schedule deleted'), 'success')
    return redirect(url_for('schedule.schedule_user', user_id=uid))


@bp.route('/schedule/repair', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_repair():
    """Автовосстановление и закрепление графика механиков."""
    from schema import ensure_mechanic_schedules
    res = ensure_mechanic_schedules()
    invalidate_shift_cache()
    log_audit('schedule_repair', 'schedule', None, json.dumps(res, ensure_ascii=False))
    fixed = res.get('fixed', 0)
    if fixed:
        flash(_('Schedule checked and repaired') + f' ({fixed})', 'success')
    else:
        flash(_('Schedule verified — all active mechanics protected'), 'success')
    next_url = request.form.get('next') or request.referrer
    if next_url and next_url.startswith('/') and not next_url.startswith('//'):
        return redirect(next_url)
    return redirect(url_for('schedule.schedule_monthly'))


@bp.route('/schedule/monthly')
@login_required
@role_required('admin', 'director')
def schedule_monthly():
    year = safe_int(request.args.get('year'), now_local().year)
    month = safe_int(request.args.get('month'), now_local().month)
    filter_user = request.args.get('user', '')
    if month < 1: month = 12; year -= 1
    if month > 12: month = 1; year += 1

    first_day = datetime(year, month, 1).date()
    if month == 12:
        last_day = datetime(year + 1, 1, 1).date() - timedelta(days=1)
    else:
        last_day = datetime(year, month + 1, 1).date() - timedelta(days=1)

    all_users, worker_names, schedule_warnings = _active_schedule_users(first_day)
    if filter_user:
        users = [u for u in all_users if str(u.id) == filter_user]
    else:
        users = all_users

    # Get all weekend shifts for this month (newest wins: order by id asc!)
    shifts = (WeekendShift.query
              .filter(WeekendShift.date >= first_day, WeekendShift.date <= last_day)
              .order_by(WeekendShift.id.asc()).all())
    shift_map = {}
    for s in shifts:
        shift_map[(s.user_id, s.date)] = s

    # Get work schedules for each user (newest active if multiple)
    user_schedules = {}
    all_schedules = (WorkSchedule.query
                     .filter(WorkSchedule.user_id.in_([u.id for u in users]), WorkSchedule.is_active == True)
                     .order_by(WorkSchedule.id.desc()).all()) if users else []
    for s in all_schedules:
        if s.user_id not in user_schedules:
            user_schedules[s.user_id] = s

    # Check missing WorkSchedule & orphaned shifts (batch fetch orphan users — no N+1!)
    for u in users:
        if u.id not in user_schedules:
            schedule_warnings.append({
                'kind': 'no_schedule',
                'user_id': u.id,
                'name': worker_names.get(u.id) or u.display_name or u.username,
                'text': f"Voor monteur '{worker_names.get(u.id) or u.display_name or u.username}' ontbreekt een actief werkrooster (WorkSchedule).",
            })
    active_uids = {u.id for u in all_users}
    raw_orphan_ids = sorted({s.user_id for s in shifts if s.user_id not in active_uids and s.user_id is not None})
    orphan_users_map = {u.id: u for u in User.query.filter(User.id.in_(raw_orphan_ids)).all()} if raw_orphan_ids else {}
    orphan_uids = []
    for ouid in raw_orphan_ids:
        ou = orphan_users_map.get(ouid)
        if ou and ou.role in ('admin', 'director'):
            continue
        orphan_uids.append((ou.display_name or ou.username) if ou else f'#{ouid}')
    if orphan_uids and not filter_user:
        schedule_warnings.append({
            'kind': 'orphan_shifts',
            'name': ', '.join(orphan_uids),
            'text': f"Deze maand ({month:02d}-{year}) bevat ingeplande shifts voor gebruiker(s) buiten de actieve monteurslijst: {', '.join(orphan_uids)}.",
        })

    # Get Belgian holidays
    holidays = get_belgian_holidays(year)

    # Сводка отсутствий (отпуск / отгул / болезнь) периодами «с–по» — под графиком
    absence_periods = _absence_periods(users, first_day, last_day)

    # Build days list
    days = []
    current = first_day
    while current <= last_day:
        days.append({
            'date': current,
            'day': current.day,
            'weekday': current.weekday(),  # 0=Mon, 6=Sun
            'is_weekend': current.weekday() >= 5,
            'is_holiday': current in holidays,
            'holiday_name': holidays.get(current, ''),
            'week_slot': rotation_week_slot(current),
        })
        current += timedelta(days=1)

    # Кэш шаблонов смен — 1 запрос вместо десятков get_shift_definition
    shift_defs_map = {}
    try:
        for sdef in list_shift_definitions() or []:
            c = getattr(sdef, 'code', None)
            if c:
                shift_defs_map[c] = sdef
    except Exception:
        pass

    # Утверждённые отпуска/больничные/отгулы из модуля Vacations за этот месяц
    vacation_map = _load_approved_vacations([u.id for u in users], first_day, last_day)

    # Итоговые смены на месяц (отметка > ротация в work_days и не в праздник) — ПАКЕТНО
    worker_dates = {u.id: _worker_dates(u) for u in users}
    effective = get_effective_shifts_bulk(
        [u.id for u in users], days, shift_map, user_schedules,
        holidays=holidays, worker_dates=worker_dates)

    # Сводка часов по сменам — под таблицей (полностью согласована с ячейками!)
    hours_summary = _hours_summary(users, days, effective, shift_map, user_schedules,
                                   shift_defs_map=shift_defs_map, worker_names=worker_names,
                                   vacation_map=vacation_map)

    # Код смены по умолчанию (из WorkSchedule) — для подписи слева от имени
    user_default_shift = {}
    for u in users:
        sc = user_schedules.get(u.id)
        code = _schedule_default_code(sc, shift_defs_map)
        if code != DEFAULT_WORK_CODE and code in shift_defs_map:
            sdef_bm = _safe_break_minutes(getattr(shift_defs_map[code], 'break_minutes', None), 60)
            sched_bm = _safe_break_minutes(getattr(sc, 'break_minutes', None), sdef_bm) if sc else sdef_bm
            cell_info = _sdef_cell(shift_defs_map[code], source='default', break_override=sched_bm)
        else:
            cell_info = _work_cell(sc, source='default')
        user_default_shift[u.id] = {
            'code': cell_info['code'],
            'name': cell_info['name'],
            'color': cell_info['color'],
            'letter': cell_info['letter'],
            'start': cell_info['start'],
            'end': cell_info['end'],
            'break_minutes': cell_info['break_minutes'],
            'hours': cell_info['hours'],
            'hours_label': cell_info['hours_label'],
        }

    # Предрасчитанные ячейки (u.id, d.date) -> dict, чтобы HTML, сводка часов и PDF совпадали 1-в-1
    day_cells = {}
    for u in users:
        sc = user_schedules.get(u.id)
        hire, fire = worker_dates.get(u.id, (None, None))
        for d in days:
            key = (u.id, d['date'])
            day_cells[key] = _resolve_day_cell(
                u, d, sc, shift_map.get(key), vacation_map.get(key),
                effective.get(key), shift_defs_map, hire, fire
            )

    return render_template('schedule_monthly.html',
        users=users, days=days, year=year, month=month,
        shift_map=shift_map, holidays=holidays, user_schedules=user_schedules,
        all_users=all_users, filter_user=filter_user,
        worker_names=worker_names,
        schedule_warnings=schedule_warnings,
        absence_periods=absence_periods,
        shift_defs=_shifts_for_tpl(),
        effective_shifts=effective,
        vacation_map=vacation_map,
        worker_dates=worker_dates,
        day_cells=day_cells,
        hours_summary=hours_summary,
        user_default_shift=user_default_shift)


@bp.route('/schedule/monthly/shift', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_monthly_shift():
    data = request.get_json(silent=True) or {}
    user_id = safe_int(data.get('user_id'))
    date_str = data.get('date')
    action = data.get('action')
    shift_type = data.get('shift_type', 'full')
    if not user_id or not date_str or action not in ('add', 'remove'):
        return jsonify({'error': 'Bad request'}), 400
    if action == 'add' and shift_type not in OFF_SHIFT_TYPES and shift_type != EMPTY_SHIFT_TYPE and not is_working_shift_type(shift_type):
        return jsonify({'error': 'Bad shift type'}), 400

    try:
        date = datetime.strptime(str(date_str), '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'Bad date'}), 400
    # одна строка на (пользователь, дата) — раньше появлялись дубли, из-за чего
    # смена «не переключалась»: .first() попадал в старую запись
    rows = WeekendShift.query.filter_by(user_id=user_id, date=date).all()
    existing = rows[0] if rows else None
    old_type = existing.shift_type if existing else None
    for extra in rows[1:]:
        db.session.delete(extra)

    if action == 'add':
        if existing:
            existing.shift_type = shift_type
        else:
            s = WeekendShift(user_id=user_id, date=date, shift_type=shift_type, created_by=resolve_user_id())
            db.session.add(s)
    elif action == 'remove' and existing:
        db.session.delete(existing)

    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    invalidate_shift_cache()
    log_audit('monthly_shift_' + str(action), 'weekend_shift', user_id,
              f'{date_str}: {old_type or "-"} -> {shift_type if action == "add" else "-"}')
    return jsonify({'ok': True})


@bp.route('/schedule/monthly/delete', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_monthly_delete():
    data = request.get_json(silent=True) or {}
    user_id = safe_int(data.get('user_id'))
    year = safe_int(data.get('year'))
    month = safe_int(data.get('month'))
    if not user_id or not year or not month or not (1 <= month <= 12):
        return jsonify({'error': 'Bad request'}), 400
    try:
        first_day = datetime(year, month, 1).date()
        if month == 12:
            last_day = datetime(year + 1, 1, 1).date() - timedelta(days=1)
        else:
            last_day = datetime(year, month + 1, 1).date() - timedelta(days=1)
    except ValueError:
        return jsonify({'error': 'Bad date'}), 400
    rows = WeekendShift.query.filter(
        WeekendShift.user_id == user_id,
        WeekendShift.date >= first_day,
        WeekendShift.date <= last_day
    ).all()
    backup = [{'date': r.date.isoformat(), 'shift_type': r.shift_type, 'notes': r.notes} for r in rows]
    deleted = WeekendShift.query.filter(
        WeekendShift.user_id == user_id,
        WeekendShift.date >= first_day,
        WeekendShift.date <= last_day
    ).delete()
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    invalidate_shift_cache()
    log_audit('monthly_shifts_delete', 'weekend_shift', user_id,
              f'{year}-{month:02d} deleted={deleted} backup={json.dumps(backup, ensure_ascii=False)[:1500]}')
    return jsonify({'ok': True, 'deleted': deleted})


# ── Рабочие субботы: ставит начальник ТС / админ; механик только смотрит ──

@bp.route('/schedule/saturdays')
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def saturdays():
    """Страница рабочих суббот.

    Начальник ТС / админ (admin, director) — назначает и снимает субботы.
    Механик — только просмотр своих назначенных суббот.
    """
    is_head = _is_schedule_head(current_user)
    filter_user = request.args.get('user', '')

    if is_head:
        monteurs = _tech_monteurs()
        all_users = [m.user for m in monteurs if m.user]
        if filter_user:
            target = next((u for u in all_users if str(u.id) == filter_user), None)
        else:
            target = None
        target_users = [target] if target else all_users
    else:
        target = current_user
        all_users = [current_user]
        target_users = [current_user]

    # Next 12 Saturdays from today
    today = now_local().date()
    days_ahead = (5 - today.weekday()) % 7
    first_sat = today + timedelta(days=days_ahead)
    saturdays_list = [first_sat + timedelta(days=7 * i) for i in range(12)]

    # Один batch-запрос WeekendShift для ВСЕХ пользователей × 12 суббот (вместо 12*N запросов!)
    tuids = [u.id for u in target_users if getattr(u, 'id', None) is not None]
    sat_set = set(saturdays_list)
    wshift_map = {}
    if tuids:
        for ws in (WeekendShift.query
                   .filter(WeekendShift.user_id.in_(tuids),
                           WeekendShift.date.in_(saturdays_list))
                   .order_by(WeekendShift.id.asc()).all()):
            wshift_map[(ws.user_id, ws.date)] = ws
    from types import SimpleNamespace

    rows_by_user = {}
    for u in target_users:
        uid = getattr(u, 'id', None)
        rows = []
        for d in saturdays_list:
            ws = wshift_map.get((uid, d))
            shift = SimpleNamespace(shift_type=ws.shift_type) if ws else None
            rows.append({
                'date': d,
                'shift': shift,
                'is_working': bool(shift and is_working_shift_type(shift.shift_type)),
            })
        rows_by_user[uid] = rows

    return render_template('schedule_saturdays.html',
                           is_head=is_head,
                           target=target,
                           all_users=all_users,
                           filter_user=filter_user,
                           saturdays_list=saturdays_list,
                           rows_by_user=rows_by_user,
                           shift_defs=_shifts_for_tpl())


@bp.route('/schedule/saturdays/set', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def saturdays_set():
    """Установить/снять рабочую субботу. Только начальник ТС / админ.

    JSON: {user_id, date, action: 'add'|'remove', shift_type?}
    """
    data = request.get_json() or {}
    user_id = safe_int(data.get('user_id'))
    date_str = (data.get('date') or '').strip()
    action = data.get('action')
    shift_type = data.get('shift_type') or 'full'
    if not user_id or not date_str or action not in ('add', 'remove'):
        return jsonify({'error': 'Bad request'}), 400
    if shift_type not in WORK_SHIFT_TYPES and action == 'add' and not is_working_shift_type(shift_type):
        return jsonify({'error': 'Bad shift type'}), 400

    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    try:
        date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'Bad date'}), 400
    if date.weekday() != 5:  # only Saturdays
        return jsonify({'error': 'Not a Saturday'}), 400

    existing = get_day_shift(user_id, date)
    if action == 'add':
        if existing:
            existing.shift_type = shift_type
            existing.created_by = resolve_user_id()
        else:
            db.session.add(WeekendShift(
                user_id=user_id, date=date, shift_type=shift_type,
                notes=_('Working Saturday'), created_by=resolve_user_id()))
    else:  # remove
        if existing:
            db.session.delete(existing)

    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    invalidate_shift_cache()
    log_audit('saturday_shift', 'weekend_shift', user_id,
              f"{action} {date_str} {shift_type if action == 'add' else ''}")
    return jsonify({'ok': True, 'action': action, 'date': date_str})


@bp.route('/schedule/monthly/pdf')
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def schedule_monthly_pdf():
    """PDF месячного графика сменности + сводка часов (A4 landscape)."""
    year = safe_int(request.args.get('year'), now_local().year)
    month = safe_int(request.args.get('month'), now_local().month)
    filter_user = request.args.get('user', '')
    if month < 1:
        month = 12
        year -= 1
    if month > 12:
        month = 1
        year += 1

    first_day = datetime(year, month, 1).date()
    last_day = (datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)).date() - timedelta(days=1)

    all_users, worker_names, _warnings = _active_schedule_users(first_day)
    users = [u for u in all_users if str(u.id) == filter_user] if filter_user else all_users

    shifts = WeekendShift.query.filter(
        WeekendShift.date >= first_day, WeekendShift.date <= last_day).all()
    shift_map = {(s.user_id, s.date): s for s in shifts}

    user_schedules = {}
    for s in WorkSchedule.query.filter(
            WorkSchedule.user_id.in_([u.id for u in users]),
            WorkSchedule.is_active == True).order_by(WorkSchedule.id.desc()).all() if users else []:
        if s.user_id not in user_schedules:
            user_schedules[s.user_id] = s

    holidays = get_belgian_holidays(year)
    days = []
    current = first_day
    while current <= last_day:
        days.append({
            'date': current,
            'day': current.day,
            'weekday': current.weekday(),
            'is_weekend': current.weekday() >= 5,
            'is_holiday': current in holidays,
            'holiday_name': holidays.get(current, ''),
        })
        current += timedelta(days=1)

    shift_defs_map = {}
    try:
        for sdef in list_shift_definitions() or []:
            c = getattr(sdef, 'code', None)
            if c:
                shift_defs_map[c] = sdef
    except Exception:
        pass

    vacation_map = _load_approved_vacations([u.id for u in users], first_day, last_day)
    worker_dates = {u.id: _worker_dates(u) for u in users}
    effective = get_effective_shifts_bulk(
        [u.id for u in users], days, shift_map, user_schedules,
        holidays=holidays, worker_dates=worker_dates)

    hours_summary = _hours_summary(users, days, effective, shift_map, user_schedules,
                                   shift_defs_map=shift_defs_map, worker_names=worker_names,
                                   vacation_map=vacation_map)

    from utils import ensure_fpdf, find_pdf_font
    FPDF = ensure_fpdf().FPDF
    font_path = find_pdf_font()
    unicode_font = bool(font_path)

    def pdf_text(s):
        s = str(s if s is not None else '')
        return s if unicode_font else s.encode('latin-1', 'replace').decode('latin-1')

    month_names = ['', 'Januari', 'Februari', 'Maart', 'April', 'Mei', 'Juni',
                   'Juli', 'Augustus', 'September', 'Oktober', 'November', 'December']
    title = f"Maandplanning — {month_names[month]} {year}"

    class SchedPDF(FPDF):
        def header(self):
            fn = 'AppFont' if unicode_font else 'Helvetica'
            self.set_font(fn, 'B', 12)
            self.cell(0, 8, pdf_text(title), new_x='LMARGIN', new_y='NEXT')
            self.set_font(fn, '', 8)
            self.ln(1)

        def footer(self):
            fn = 'AppFont' if unicode_font else 'Helvetica'
            self.set_font(fn, '', 8)
            self.set_text_color(128)
            self.cell(0, 6, pdf_text(f'ProMaster CRM — {self.page_no()}/{{nb}}'), align='C')

    pdf = SchedPDF(orientation='L', unit='mm', format='A4')
    pdf.alias_nb_pages()
    pdf.set_auto_page_break(auto=True, margin=12)
    if unicode_font:
        try:
            pdf.add_font('AppFont', '', font_path)
            pdf.add_font('AppFont', 'B', font_path)
            base_font = 'AppFont'
        except Exception:
            unicode_font = False
            base_font = 'Helvetica'
    else:
        base_font = 'Helvetica'
    pdf.add_page()

    def hex_rgb(h):
        h = (h or '#27ae60').lstrip('#')
        if len(h) != 6:
            return (39, 174, 96)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

    # ── Grid: workers × days ──
    left_w = 34
    day_w = max(4.2, min(7.2, (277 - left_w) / max(1, len(days))))
    row_h = 6.2

    pdf.set_font(base_font, 'B', 6)
    pdf.set_fill_color(44, 62, 80)
    pdf.set_text_color(255)
    pdf.cell(left_w, row_h, pdf_text(_('Worker')), border=1, fill=True)
    for d in days:
        if d['is_holiday']:
            pdf.set_fill_color(248, 215, 218)
        elif d['is_weekend']:
            pdf.set_fill_color(232, 244, 253)
        else:
            pdf.set_fill_color(44, 62, 80)
            pdf.set_text_color(255)
        if not d['is_holiday'] and not d['is_weekend']:
            pdf.set_text_color(255)
        else:
            pdf.set_text_color(100)
        pdf.cell(day_w, row_h, pdf_text(str(d['day'])), border=1, fill=True, align='C')
    pdf.ln()
    pdf.set_text_color(50)

    for u in users:
        name = _user_display_name(u, worker_names)
        sched = user_schedules.get(u.id)
        hire, fire = worker_dates.get(u.id, (None, None))
        pdf.set_font(base_font, 'B', 6.5)
        pdf.set_fill_color(255, 255, 255)
        label = name[:18]
        pdf.cell(left_w, row_h, pdf_text(label), border=1, fill=True)
        for d in days:
            key = (u.id, d['date'])
            cell = _resolve_day_cell(
                u, d, sched, shift_map.get(key), vacation_map.get(key),
                effective.get(key), shift_defs_map, hire, fire
            )
            kind = cell['kind']
            letter = ''
            rgb = (250, 250, 250)
            if kind == 'off':
                letter, rgb = 'X', (231, 76, 60)
            elif kind == 'sick':
                letter, rgb = 'Z', (243, 156, 18)
            elif kind == 'dayoff':
                letter, rgb = 'F', (22, 160, 133)
            elif kind == 'vacation':
                letter, rgb = 'V', (142, 68, 173)
            elif kind == 'empty':
                letter, rgb = '', (250, 250, 250)
            elif kind in ('shift', 'work'):
                letter = cell['letter'] or 'W'
                rgb = hex_rgb(cell['color'])
            elif kind == 'holiday':
                letter, rgb = '*', (255, 255, 255)
            pdf.set_fill_color(*rgb)
            if letter in ('X', 'Z', 'F', 'V') or (letter and rgb != (250, 250, 250)):
                pdf.set_text_color(255)
            else:
                pdf.set_text_color(180)
            pdf.cell(day_w, row_h, pdf_text(letter), border=1, fill=True, align='C')
        pdf.ln()

    # ── Hours summary ──
    pdf.ln(4)
    pdf.set_font(base_font, 'B', 9)
    pdf.set_text_color(44, 62, 80)
    pdf.cell(0, 6, pdf_text(f"{_('Hours by shift')} — {month_names[month]} {year}"), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(1)

    n_shift = len(hours_summary['shift_cols'])
    n_abs = len(hours_summary['absence_defs'])
    avail_w = 277.0
    w_worker = 28.0
    w_worked = 19.0
    w_paid = 18.0
    w_breaks = 22.0
    fixed_right = w_worked + w_paid + w_breaks
    rem = max(60.0, avail_w - w_worker - fixed_right)
    w_abs = max(10.0, min(15.0, (rem - max(1, n_shift) * 16.0) / max(1, n_abs)))
    w_shift = max(12.0, min(26.0, (rem - w_abs * n_abs) / max(1, n_shift)))
    col_w = [w_worker] + [w_shift] * n_shift + [w_abs] * n_abs + [w_worked, w_paid, w_breaks]

    y0 = pdf.get_y()
    x0 = pdf.get_x()
    pdf.set_font(base_font, 'B', 5.8)
    pdf.set_fill_color(44, 62, 80)
    pdf.set_text_color(255)
    pdf.cell(col_w[0], 8, pdf_text(_('Worker')), border=1, fill=True)
    cur_x = x0 + col_w[0]
    for i, c in enumerate(hours_summary['shift_cols']):
        pdf.set_xy(cur_x, y0)
        pdf.set_fill_color(*hex_rgb(c.get('color')))
        hdr = c['name'][:12]
        if c.get('start') and c.get('end'):
            if c.get('hours_label'):
                hdr += f"\n{c['start']}-{c['end']} ({c['hours_label']}u)"
            else:
                hdr += f"\n{c['start']}-{c['end']}"
        pdf.multi_cell(col_w[i + 1], 4.0, pdf_text(hdr), border=1, fill=True, align='C',
                       new_x='RIGHT', new_y='TOP', max_line_height=4.0)
        cur_x += col_w[i + 1]
    off0 = 1 + n_shift
    for j, a in enumerate(hours_summary['absence_defs']):
        pdf.set_xy(cur_x, y0)
        pdf.set_fill_color(*hex_rgb(a.get('color')))
        ahdr = a['name'][:9] + ("\n(betaald)" if a.get('paid') else "\n(dagen)")
        pdf.multi_cell(col_w[off0 + j], 4.0, pdf_text(ahdr), border=1, fill=True, align='C',
                       new_x='RIGHT', new_y='TOP', max_line_height=4.0)
        cur_x += col_w[off0 + j]
    pdf.set_xy(cur_x, y0)
    pdf.set_fill_color(44, 62, 80)
    pdf.multi_cell(w_worked, 4.0, pdf_text("Gewerkt\n(uren/d)"), border=1, fill=True, align='C', new_x='RIGHT', new_y='TOP', max_line_height=4.0)
    cur_x += w_worked
    pdf.set_xy(cur_x, y0)
    pdf.set_fill_color(22, 160, 133)
    pdf.multi_cell(w_paid, 4.0, pdf_text("Betaald\n(incl. Z/V)"), border=1, fill=True, align='C', new_x='RIGHT', new_y='TOP', max_line_height=4.0)
    cur_x += w_paid
    pdf.set_xy(cur_x, y0)
    pdf.set_fill_color(52, 73, 94)
    pdf.multi_cell(w_breaks, 4.0, pdf_text("Pauzes\n(tijd/aant.)"), border=1, fill=True, align='C', new_x='RIGHT', new_y='TOP', max_line_height=4.0)
    pdf.set_xy(x0, y0 + 8)

    pdf.set_font(base_font, '', 5.8)
    pdf.set_text_color(50)
    idx_worked = 1 + n_shift + n_abs
    idx_paid = idx_worked + 1
    idx_breaks = idx_worked + 2

    for r in hours_summary['rows']:
        pdf.set_fill_color(255, 255, 255)
        pdf.cell(col_w[0], 5.4, pdf_text(r['name'][:18]), border=1, fill=True)
        for i, c in enumerate(hours_summary['shift_cols']):
            h = r['hours_by'].get(c['code'], 0)
            dn = r['days_by'].get(c['code'], 0)
            pdf.cell(col_w[i + 1], 5.4, pdf_text(f"{_fmt_hours(h)} ({dn})" if (h or dn) else '-'), border=1, align='C')
        for j, a in enumerate(hours_summary['absence_defs']):
            ad = r['absence_by'].get(a['code'], 0)
            ah = r['absence_hours_by'].get(a['code'], 0)
            if a.get('paid'):
                is_worker_paid = r['sick_paid'] if a['code'] == 'sick' else r['vacation_paid']
                if not is_worker_paid:
                    txt = f"0.0 ({ad})" if ad else '-'
                else:
                    txt = f"{_fmt_hours(ah)} ({ad})" if (ah or ad) else '-'
            else:
                txt = str(ad) if ad else '-'
            pdf.cell(col_w[off0 + j], 5.4, pdf_text(txt), border=1, align='C')
        pdf.cell(w_worked, 5.4, pdf_text(f"{_fmt_hours(r['total_hours'])} ({r['total_days']})"), border=1, align='C')
        pdf.set_fill_color(232, 248, 245)
        pdf.set_text_color(14, 102, 85)
        pdf.set_font(base_font, 'B', 5.8)
        pdf.cell(w_paid, 5.4, pdf_text(f"{_fmt_hours(r['paid_hours'])}u"), border=1, fill=True, align='C')
        pdf.set_text_color(44, 62, 80)
        br_txt = f"{r['break_label']} ({r['break_count']})" if (r['break_count'] or r['break_minutes_total']) else '-'
        pdf.cell(w_breaks, 5.4, pdf_text(br_txt), border=1, align='C')
        pdf.set_font(base_font, '', 5.8)
        pdf.set_text_color(50)
        pdf.ln()

    # totals
    pdf.set_font(base_font, 'B', 5.8)
    pdf.set_fill_color(244, 246, 248)
    pdf.set_text_color(50)
    pdf.cell(col_w[0], 5.4, pdf_text(_('Total')), border=1, fill=True)
    for i, c in enumerate(hours_summary['shift_cols']):
        h = hours_summary['totals_hours'].get(c['code'], 0)
        dn = hours_summary['totals_days'].get(c['code'], 0)
        pdf.cell(col_w[i + 1], 5.4, pdf_text(f"{_fmt_hours(h)} ({dn})" if (h or dn) else '-'), border=1, fill=True, align='C')
    for j, a in enumerate(hours_summary['absence_defs']):
        ad = hours_summary['totals_absence'].get(a['code'], 0)
        ah = hours_summary['totals_absence_hours'].get(a['code'], 0)
        if a.get('paid'):
            txt = f"{_fmt_hours(ah)} ({ad})" if (ah or ad) else '-'
        else:
            txt = str(ad) if ad else '-'
        pdf.cell(col_w[off0 + j], 5.4, pdf_text(txt), border=1, fill=True, align='C')
    pdf.cell(w_worked, 5.4, pdf_text(f"{_fmt_hours(hours_summary['grand_hours'])} ({hours_summary['grand_days']})"), border=1, fill=True, align='C')
    pdf.set_fill_color(22, 160, 133)
    pdf.set_text_color(255)
    pdf.cell(w_paid, 5.4, pdf_text(f"{_fmt_hours(hours_summary['grand_paid_hours'])}u"), border=1, fill=True, align='C')
    pdf.set_fill_color(52, 73, 94)
    pdf.cell(w_breaks, 5.4, pdf_text(f"{hours_summary['grand_break_label']} ({hours_summary['grand_break_count']})"), border=1, fill=True, align='C')
    pdf.ln()

    import io
    buf = io.BytesIO()
    pdf.output(buf)
    buf.seek(0)
    fname = f"maandplanning_{year}_{month:02d}.pdf"
    return send_file(buf, mimetype='application/pdf', as_attachment=True, download_name=fname)


# ── EXPORT GRADIEN / SHIFTS NAAR AGENDA (.ics) ──────────────────────────────

def _ics_esc(text):
    s = '' if text is None else str(text)
    return s.replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,').replace('\n', '\\n')


def _build_shifts_ics(events, cal_name='ProMaster Werkplanning'):
    """Собрать валидный RFC 5545 iCalendar (.ics) для iPhone / Android календаря."""
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//ProMaster CRM//Werkplanning//NL',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        f'X-WR-CALNAME:{_ics_esc(cal_name)}',
    ]
    stamp = now_local().strftime('%Y%m%dT%H%M%S')
    for ev in events:
        uid = ev['uid']
        d = ev['date']  # date
        summary = ev['summary']
        desc = ev.get('description') or ''
        t_start = ev.get('start')  # 'HH:MM' or None (all-day)
        t_end = ev.get('end')      # 'HH:MM' or None
        lines.append('BEGIN:VEVENT')
        lines.append(f'UID:{uid}@promaster.crm')
        lines.append(f'DTSTAMP:{stamp}')
        if t_start and t_end:
            try:
                sh, sm = [int(x) for x in t_start.split(':')[:2]]
                eh, em = [int(x) for x in t_end.split(':')[:2]]
                dt_s = datetime(d.year, d.month, d.day, sh, sm)
                dt_e = datetime(d.year, d.month, d.day, eh, em)
                if dt_e <= dt_s:
                    dt_e += timedelta(days=1)
                lines.append(f'DTSTART:{dt_s.strftime("%Y%m%dT%H%M%S")}')
                lines.append(f'DTEND:{dt_e.strftime("%Y%m%dT%H%M%S")}')
            except Exception:
                lines.append(f'DTSTART;VALUE=DATE:{d.strftime("%Y%m%d")}')
                lines.append(f'DTEND;VALUE=DATE:{(d + timedelta(days=1)).strftime("%Y%m%d")}')
        else:
            lines.append(f'DTSTART;VALUE=DATE:{d.strftime("%Y%m%d")}')
            lines.append(f'DTEND;VALUE=DATE:{(d + timedelta(days=1)).strftime("%Y%m%d")}')
        lines.append(f'SUMMARY:{_ics_esc(summary)}')
        if desc:
            lines.append(f'DESCRIPTION:{_ics_esc(desc)}')
        lines.append('END:VEVENT')
    lines.append('END:VCALENDAR')
    return '\r\n'.join(lines) + '\r\n'


@bp.route('/schedule/my.ics')
@login_required
def schedule_my_ics():
    """Экспорт личного графика смен текущего сотрудника в календарь телефона (.ics)."""
    uid = resolve_user_id()
    if uid is None:
        flash(_('Geen gekoppeld gebruikersprofiel'), 'error')
        return redirect(url_for('profile'))
    today = now_local().date()
    d_from = today - timedelta(days=30)
    d_to = today + timedelta(days=120)
    defs = {s['code']: s for s in _shifts_for_tpl()}
    u = db.session.get(User, uid)
    uname = (u.display_name or u.username) if u else 'Dienst'

    # Дневные смены из WeekendShift
    ws_rows = (WeekendShift.query
               .filter(WeekendShift.user_id == uid, WeekendShift.date >= d_from, WeekendShift.date <= d_to)
               .order_by(WeekendShift.date.asc()).all())
    vac_rows = (Vacation.query
                .filter(Vacation.user_id == uid, Vacation.status == 'approved',
                        Vacation.date_to >= d_from, Vacation.date_from <= d_to)
                .order_by(Vacation.date_from.asc()).all())

    ABS_NL = {'off': 'Vrij', 'sick': 'Ziek', 'dayoff': 'Vrije dag', 'vacation': 'Vakantie'}
    events = []
    seen_dates = set()
    for s in ws_rows:
        st = (s.shift_type or '').lower()
        sd = defs.get(st)
        if sd:
            t_start, t_end = sd['start'], sd['end']
            title = f"Dienst: {sd['name']} ({sd['start']}-{sd['end']})"
        elif st in ABS_NL:
            t_start, t_end = None, None
            title = ABS_NL[st]
        else:
            t_start, t_end = None, None
            title = f"Dienst: {st}"
        events.append({
            'uid': f'shift-{uid}-{s.date.strftime("%Y%m%d")}-{s.id}',
            'date': s.date,
            'start': t_start,
            'end': t_end,
            'summary': f'{title} · ProMaster',
            'description': s.notes or f'{uname} — ProMaster Werkplaats',
        })
        seen_dates.add(s.date)

    for v in vac_rows:
        cur = max(v.date_from, d_from)
        end = min(v.date_to, d_to)
        while cur <= end:
            if cur not in seen_dates:
                vlbl = 'Ziekteverlof' if v.vacation_type == 'sick' else 'Vakantie / Verlof'
                events.append({
                    'uid': f'vac-{uid}-{cur.strftime("%Y%m%d")}-{v.id}',
                    'date': cur,
                    'start': None,
                    'end': None,
                    'summary': f'{vlbl} · ProMaster',
                    'description': v.reason or vlbl,
                })
            cur += timedelta(days=1)

    ics = _build_shifts_ics(events, cal_name=f'ProMaster Diensten — {uname}')
    return send_file(
        io.BytesIO(ics.encode('utf-8')),
        mimetype='text/calendar; charset=utf-8',
        as_attachment=True,
        download_name=f'promaster_diensten_{u.username if u else uid}.ics',
    )


@bp.route('/schedule/export.ics')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def schedule_export_ics():
    """Экспорт графика смен всех механиков за выбранный месяц в .ics."""
    today = now_local().date()
    year = safe_int(request.args.get('year'), today.year) or today.year
    month = safe_int(request.args.get('month'), today.month) or today.month
    if month < 1 or month > 12:
        month = today.month
    first_day = date(year, month, 1)
    next_month = date(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
    last_day = next_month - timedelta(days=1)

    monteurs = _tech_monteurs()
    uids = [m.user_id for m in monteurs if m.user_id]
    umap = {m.user_id: m.naam for m in monteurs if m.user_id}
    defs = {s['code']: s for s in _shifts_for_tpl()}
    ws_rows = (WeekendShift.query
               .filter(WeekendShift.user_id.in_(uids or [-1]),
                       WeekendShift.date >= first_day,
                       WeekendShift.date <= last_day)
               .order_by(WeekendShift.date.asc()).all()) if uids else []
    ABS_NL = {'off': 'Vrij', 'sick': 'Ziek', 'dayoff': 'Vrije dag', 'vacation': 'Vakantie'}
    events = []
    for s in ws_rows:
        st = (s.shift_type or '').lower()
        sd = defs.get(st)
        who = umap.get(s.user_id, f'User #{s.user_id}')
        if sd:
            t_start, t_end = sd['start'], sd['end']
            title = f"{who}: {sd['name']} ({sd['start']}-{sd['end']})"
        elif st in ABS_NL:
            t_start, t_end = None, None
            title = f"{who}: {ABS_NL[st]}"
        else:
            t_start, t_end = None, None
            title = f"{who}: {st}"
        events.append({
            'uid': f'shift-{s.user_id}-{s.date.strftime("%Y%m%d")}-{s.id}',
            'date': s.date,
            'start': t_start,
            'end': t_end,
            'summary': title,
            'description': s.notes or 'ProMaster Maandplanning',
        })
    ics = _build_shifts_ics(events, cal_name=f'ProMaster Planning {year}-{month:02d}')
    return send_file(
        io.BytesIO(ics.encode('utf-8')),
        mimetype='text/calendar; charset=utf-8',
        as_attachment=True,
        download_name=f'promaster_planning_{year}_{month:02d}.ics',
    )
