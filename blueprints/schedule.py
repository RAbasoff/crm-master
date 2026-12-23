"""
schedule blueprint
"""
from datetime import datetime, timedelta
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
                   get_effective_shifts_bulk, invalidate_shift_cache)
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
    """Активные механики с привязанным User (техслужба)."""
    monteurs = Monteur.query.filter_by(actief=True).order_by(Monteur.naam).all()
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
    rows = (WeekendShift.query
            .filter(WeekendShift.user_id.in_(uid_list),
                    WeekendShift.shift_type.in_(ABSENCE_SHIFT_TYPES))
            .order_by(WeekendShift.user_id, WeekendShift.date, WeekendShift.id)
            .all())
    marks = {}
    for r in rows:  # одна отметка на (user, date) — в базе есть дубли, берём последнюю
        marks[(r.user_id, r.date)] = r.shift_type
    vacs = (Vacation.query
            .filter(Vacation.user_id.in_(uid_list),
                    Vacation.status == 'approved')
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


def _shift_duration_hours(start_str, end_str, break_minutes=0):
    """Рабочие часы смены: (конец − начало − перерыв). Ночная смена — через полночь."""
    start = _parse_hhmm(start_str)
    end = _parse_hhmm(end_str)
    if not start or not end:
        return 0.0
    start_m = start.hour * 60 + start.minute
    end_m = end.hour * 60 + end.minute
    if end_m <= start_m:
        end_m += 24 * 60
    br = int(break_minutes or 0)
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


def _match_shift_by_times(start_str, end_str):
    """Подобрать шаблон смены по интервалу WorkSchedule (точно, затем по началу)."""
    if not start_str or not end_str:
        return None
    start_str = str(start_str).strip()
    end_str = str(end_str).strip()
    same_start = None
    for sdef in (list_shift_definitions() or []):
        code = getattr(sdef, 'code', None)
        if not code:
            continue
        if sdef.start == start_str and sdef.end == end_str:
            return code
        if same_start is None and sdef.start == start_str:
            same_start = code
    if same_start:
        return same_start
    # Стандартный старый шаблон 08:00–17:00 → дневная смена
    if start_str == '08:00' and end_str == '17:00':
        return 'day'
    return None


def _schedule_default_code(sched):
    """Код смены по умолчанию из WorkSchedule (или work)."""
    if not sched:
        return DEFAULT_WORK_CODE
    return _match_shift_by_times(sched.shift_start, sched.shift_end) or DEFAULT_WORK_CODE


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


def _normalize_work_code(code, shift_defs_map=None):
    """Легаси/неизвестные рабочие коды приводим к колонкам сводки."""
    if not code:
        return DEFAULT_WORK_CODE
    code = LEGACY_WORK_CODES.get(code, code)
    if code == DEFAULT_WORK_CODE:
        return DEFAULT_WORK_CODE
    sdef = (shift_defs_map or {}).get(code) if shift_defs_map is not None else get_shift_definition(code)
    return sdef.code if sdef is not None else DEFAULT_WORK_CODE


def _hours_summary(users, days, effective, shift_map, user_schedules, shift_defs_map=None, worker_names=None):
    """Сводка часов и дней по сменам за месяц (под графиком).

    Часы: итоговая смена (effective) → шаблон WorkSchedule (в т.ч. по времени).
    Неизвестные рабочие коды (full и т.п.) попадают в Work, а не теряются.
    Отсутствия (off/sick/dayoff/vacation) считаются днями, без часов.
    shift_defs_map: {code: ShiftDefinition} — кэш, чтобы не было N+1.
    """
    defs = shift_defs_map or {}
    def _sdef(code):
        if not code:
            return None
        if code in defs:
            return defs[code]
        return get_shift_definition(code)
    def _hours_for_code(code, sdef, sched):
        if sdef:
            return _shift_duration_hours(sdef['start'], sdef['end'], sdef.get('break_minutes') or 0)
        if sched:
            return _shift_duration_hours(sched.shift_start, sched.shift_end, sched.break_minutes or 0)
        return 0.0

    shift_cols = []
    seen_codes = set()
    for sdef in (list_shift_definitions() or []):
        code = getattr(sdef, 'code', None)
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        shift_cols.append({
            'code': code,
            'name': sdef.name,
            'color': sdef.color or '#27ae60',
            'start': sdef.start,
            'end': sdef.end,
        })
    if DEFAULT_WORK_CODE not in seen_codes:
        shift_cols.append({
            'code': DEFAULT_WORK_CODE,
            'name': _('Work'),
            'color': '#27ae60',
            'start': '',
            'end': '',
        })

    absence_defs = [
        ('off', _('Off'), '#e74c3c'),
        ('sick', _('Sick'), '#f39c12'),
        ('dayoff', _('Day off'), '#16a085'),
        ('vacation', _('Vacation'), '#8e44ad'),
    ]

    rows = []
    totals_hours = {c['code']: 0.0 for c in shift_cols}
    totals_days = {c['code']: 0 for c in shift_cols}
    totals_absence = {code: 0 for code, _n, _c in absence_defs}
    grand_hours = 0.0
    grand_days = 0

    for u in users:
        sched = user_schedules.get(u.id)
        default_code = _schedule_default_code(sched)
        hire, fire = _worker_dates(u)
        hours_by = {c['code']: 0.0 for c in shift_cols}
        days_by = {c['code']: 0 for c in shift_cols}
        absence_by = {code: 0 for code, _n, _c in absence_defs}
        total_hours = 0.0
        total_days = 0

        for d in days:
            date = d['date']
            mark = shift_map.get((u.id, date))
            mark_type = mark.shift_type if mark else ''

            if mark_type in OFF_SHIFT_TYPES:
                if mark_type in absence_by:
                    absence_by[mark_type] += 1
                continue

            if mark_type == EMPTY_SHIFT_TYPE:
                # явно очищенный день — без часов и без отметки
                continue

            eff = effective.get((u.id, date))
            if eff:
                code = _normalize_work_code(eff.get('code') or default_code, defs)
                if code not in hours_by:
                    hours_by[code] = 0.0
                    days_by[code] = 0
                    totals_hours.setdefault(code, 0.0)
                    totals_days.setdefault(code, 0)
                h = _hours_for_code(code, eff, None)
                hours_by[code] += h
                days_by[code] += 1
                total_hours += h
                total_days += 1
                continue

            if mark_type and is_working_shift_type(mark_type):
                sdef = _sdef(mark_type)
                payload = None
                if sdef is not None:
                    payload = {
                        'start': sdef.start,
                        'end': sdef.end,
                        'break_minutes': sdef.break_minutes or 60,
                    }
                code = _normalize_work_code(
                    (sdef.code if sdef is not None else mark_type) or default_code,
                    defs
                )
                if code not in hours_by:
                    hours_by[code] = 0.0
                    days_by[code] = 0
                    totals_hours.setdefault(code, 0.0)
                    totals_days.setdefault(code, 0)
                # Нет шаблона смены (full/morning/…) — часы из WorkSchedule
                h = _hours_for_code(code, payload, sched)
                hours_by[code] += h
                days_by[code] += 1
                total_hours += h
                total_days += 1
                continue

            is_workday = (
                not d['is_holiday']
                and _is_default_workday(sched, date, d['weekday'], hire, fire)
            )
            if is_workday:
                code = default_code
                if code not in hours_by:
                    hours_by[code] = 0.0
                    days_by[code] = 0
                    totals_hours.setdefault(code, 0.0)
                    totals_days.setdefault(code, 0)
                # Часы всегда из WorkSchedule (фактический интервал сотрудника)
                h = _hours_for_code(code, None, sched)
                hours_by[code] += h
                days_by[code] += 1
                total_hours += h
                total_days += 1

        for code in hours_by:
            totals_hours[code] = totals_hours.get(code, 0.0) + hours_by[code]
            totals_days[code] = totals_days.get(code, 0) + days_by[code]
        for code in absence_by:
            totals_absence[code] += absence_by[code]
        grand_hours += total_hours
        grand_days += total_days

        rows.append({
            'user_id': u.id,
            'name': _user_display_name(u, worker_names),
            'hours_by': hours_by,
            'days_by': days_by,
            'absence_by': absence_by,
            'total_hours': round(total_hours, 2),
            'total_days': total_days,
        })

    return {
        'shift_cols': shift_cols,
        'absence_defs': [{'code': c, 'name': n, 'color': col} for c, n, col in absence_defs],
        'rows': rows,
        'totals_hours': {k: round(v, 2) for k, v in totals_hours.items()},
        'totals_days': totals_days,
        'totals_absence': totals_absence,
        'grand_hours': round(grand_hours, 2),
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
    if not current_user.has_role('admin', 'director') and current_user.id != user_id:
        flash(_('Access denied'), 'error')
        return redirect(url_for('schedule.schedule_list'))
    user = User.query.get_or_404(user_id)
    if request.method == 'POST':
        work_days = ','.join(request.form.getlist('work_days'))
        # Один активный график: старые деактивируем
        WorkSchedule.query.filter_by(user_id=user.id, is_active=True).update({'is_active': False})
        s = WorkSchedule(
            user_id=user.id,
            name=request.form['name'],
            shift_start=request.form['shift_start'],
            shift_end=request.form['shift_end'],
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
    s.break_minutes = safe_int(request.form.get('break_minutes'), s.break_minutes or 60)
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

    # Get all weekend shifts for this month
    shifts = WeekendShift.query.filter(
        WeekendShift.date >= first_day,
        WeekendShift.date <= last_day
    ).all()
    shift_map = {}
    for s in shifts:
        key = (s.user_id, s.date)
        shift_map[key] = s

    # Get work schedules for each user (newest active if multiple)
    user_schedules = {}
    all_schedules = (WorkSchedule.query
                     .filter(WorkSchedule.user_id.in_([u.id for u in users]), WorkSchedule.is_active == True)
                     .order_by(WorkSchedule.id.desc()).all()) if users else []
    for s in all_schedules:
        if s.user_id not in user_schedules:
            user_schedules[s.user_id] = s

    # Check missing WorkSchedule & orphaned shifts
    for u in users:
        if u.id not in user_schedules:
            schedule_warnings.append({
                'kind': 'no_schedule',
                'user_id': u.id,
                'name': worker_names.get(u.id) or u.display_name or u.username,
                'text': f"Voor monteur '{worker_names.get(u.id) or u.display_name or u.username}' ontbreekt een actief werkrooster (WorkSchedule).",
            })
    active_uids = {u.id for u in all_users}
    orphan_uids = sorted({s.user_id for s in shifts if s.user_id not in active_uids})
    if orphan_uids and not filter_user:
        orphan_names = []
        for ouid in orphan_uids:
            ou = User.query.get(ouid)
            orphan_names.append((ou.display_name or ou.username) if ou else f'#{ouid}')
        schedule_warnings.append({
            'kind': 'orphan_shifts',
            'uids': orphan_uids,
            'name': ', '.join(orphan_names),
            'text': f"Deze maand ({month:02d}-{year}) bevat ingeplande shifts voor gebruiker(s) buiten de actieve monteurslijst: {', '.join(orphan_names)}.",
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

    # Итоговые смены на месяц (отметка > ротация) — ПАКЕТНО, 0 SQL на ячейку
    effective = get_effective_shifts_bulk(
        [u.id for u in users], days, shift_map, user_schedules)

    # Сводка часов по сменам — под таблицей
    hours_summary = _hours_summary(users, days, effective, shift_map, user_schedules,
                                   shift_defs_map=shift_defs_map, worker_names=worker_names)

    # Код смены по умолчанию (из WorkSchedule) — для цветных ячеек графика
    user_default_shift = {}
    for u in users:
        code = _schedule_default_code(user_schedules.get(u.id))
        sdef = shift_defs_map.get(code) if code != DEFAULT_WORK_CODE else None
        if sdef is not None:
            name, color = sdef.name, (sdef.color or '#27ae60')
            letter = (sdef.name[:1] or 'W').upper()
        else:
            name, color, letter = _('Work'), '#27ae60', '✓'
        user_default_shift[u.id] = {
            'code': code,
            'name': name,
            'color': color,
            'letter': letter,
        }

    return render_template('schedule_monthly.html',
        users=users, days=days, year=year, month=month,
        shift_map=shift_map, holidays=holidays, user_schedules=user_schedules,
        all_users=all_users, filter_user=filter_user,
        worker_names=worker_names,
        schedule_warnings=schedule_warnings,
        absence_periods=absence_periods,
        shift_defs=_shifts_for_tpl(),
        effective_shifts=effective,
        hours_summary=hours_summary,
        user_default_shift=user_default_shift)


@bp.route('/schedule/monthly/shift', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def schedule_monthly_shift():
    data = request.get_json()
    user_id = safe_int(data.get('user_id'))
    date_str = data.get('date')
    action = data.get('action')  # 'add' or 'remove'
    shift_type = data.get('shift_type', 'full')
    if not user_id or not date_str:
        return jsonify({'error': 'Bad request'}), 400
    if action == 'add' and shift_type not in OFF_SHIFT_TYPES and shift_type != EMPTY_SHIFT_TYPE and not is_working_shift_type(shift_type):
        return jsonify({'error': 'Bad shift type'}), 400

    date = datetime.strptime(date_str, '%Y-%m-%d').date()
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
    data = request.get_json()
    user_id = safe_int(data.get('user_id'))
    year = safe_int(data.get('year'))
    month = safe_int(data.get('month'))
    if not user_id or not year or not (1 <= month <= 12):
        return jsonify({'error': 'Bad request'}), 400
    first_day = datetime(year, month, 1).date()
    if month == 12:
        last_day = datetime(year + 1, 1, 1).date() - timedelta(days=1)
    else:
        last_day = datetime(year, month + 1, 1).date() - timedelta(days=1)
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
    monteurs = _tech_monteurs()

    # Target user: head can pick anyone; mechanic sees only self (read-only)
    if is_head:
        all_users = [m.user for m in monteurs if m.user]
        if filter_user:
            target = next((u for u in all_users if str(u.id) == filter_user), None)
        else:
            target = None
    else:
        target = current_user
        all_users = [current_user]

    # Next 12 Saturdays from today
    today = now_local().date()
    days_ahead = (5 - today.weekday()) % 7  # 5=Sat
    first_sat = today + timedelta(days=days_ahead)
    saturdays_list = []
    for i in range(12):
        d = first_sat + timedelta(days=7 * i)
        saturdays_list.append(d)

    def _build_rows(u):
        rows = []
        for d in saturdays_list:
            shift = get_day_shift(u.id, d)
            rows.append({
                'date': d,
                'shift': shift,
                'is_working': bool(shift and is_working_shift_type(shift.shift_type)),
            })
        return rows

    rows_by_user = {}
    if is_head and target:
        rows_by_user[target.id] = _build_rows(target)
    elif is_head:
        for u in all_users:
            rows_by_user[u.id] = _build_rows(u)
    else:
        rows_by_user[current_user.id] = _build_rows(current_user)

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
            existing.created_by = current_user.id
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

    effective = get_effective_shifts_bulk([u.id for u in users], days, shift_map, user_schedules)

    hours_summary = _hours_summary(users, days, effective, shift_map, user_schedules, worker_names=worker_names)
    user_default_shift = {}
    for u in users:
        code = _schedule_default_code(user_schedules.get(u.id))
        sdef = get_shift_definition(code) if code != DEFAULT_WORK_CODE else None
        user_default_shift[u.id] = {
            'color': (sdef.color if sdef is not None else '#27ae60'),
            'letter': ((sdef.name[:1] or 'W').upper() if sdef is not None else '✓'),
            'name': (sdef.name if sdef is not None else _('Work')),
        }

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
        hire, fire = _worker_dates(u)
        ubs = user_default_shift.get(u.id) or {}
        pdf.set_font(base_font, 'B', 6.5)
        pdf.set_fill_color(255, 255, 255)
        label = name[:18]
        pdf.cell(left_w, row_h, pdf_text(label), border=1, fill=True)
        for d in days:
            key = (u.id, d['date'])
            mark = shift_map.get(key)
            mark_type = mark.shift_type if mark else ''
            eff = effective.get(key)
            letter = ''
            rgb = (250, 250, 250)
            if mark_type == 'off':
                letter, rgb = 'X', (231, 76, 60)
            elif mark_type == 'sick':
                letter, rgb = 'Z', (243, 156, 18)
            elif mark_type == 'dayoff':
                letter, rgb = 'F', (22, 160, 133)
            elif mark_type == 'vacation':
                letter, rgb = 'V', (142, 68, 173)
            elif eff:
                letter = (eff.get('name') or 'W')[:1].upper()
                rgb = hex_rgb(eff.get('color'))
            elif not d['is_holiday'] and _is_default_workday(sched, d['date'], d['weekday'], hire, fire):
                letter = ubs.get('letter') or 'W'
                rgb = hex_rgb(ubs.get('color'))
            elif d['is_holiday']:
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

    cols = hours_summary['shift_cols'] + hours_summary['absence_defs']
    col_w = [30] + [16] * (len(hours_summary['shift_cols'])) + [12] * len(hours_summary['absence_defs']) + [18]
    pdf.set_font(base_font, 'B', 6)
    pdf.set_fill_color(44, 62, 80)
    pdf.set_text_color(255)
    pdf.cell(col_w[0], 6, pdf_text(_('Worker')), border=1, fill=True)
    for i, c in enumerate(hours_summary['shift_cols']):
        pdf.set_fill_color(*hex_rgb(c.get('color')))
        pdf.cell(col_w[i + 1], 6, pdf_text(c['name'][:12]), border=1, fill=True, align='C')
    off0 = 1 + len(hours_summary['shift_cols'])
    for j, a in enumerate(hours_summary['absence_defs']):
        pdf.set_fill_color(*hex_rgb(a.get('color')))
        pdf.cell(col_w[off0 + j], 6, pdf_text(a['name'][:8]), border=1, fill=True, align='C')
    pdf.set_fill_color(44, 62, 80)
    pdf.cell(col_w[-1], 6, pdf_text(_('Total')), border=1, fill=True, align='C')
    pdf.ln()

    pdf.set_font(base_font, '', 6)
    pdf.set_text_color(50)
    for r in hours_summary['rows']:
        pdf.set_fill_color(255, 255, 255)
        pdf.cell(col_w[0], 5.2, pdf_text(r['name'][:18]), border=1, fill=True)
        for i, c in enumerate(hours_summary['shift_cols']):
            h = r['hours_by'].get(c['code'], 0)
            dn = r['days_by'].get(c['code'], 0)
            pdf.cell(col_w[i + 1], 5.2, pdf_text(f"{h:.1f} ({dn})" if h else '-'), border=1, align='C')
        for j, a in enumerate(hours_summary['absence_defs']):
            ad = r['absence_by'].get(a['code'], 0)
            pdf.cell(col_w[off0 + j], 5.2, pdf_text(str(ad) if ad else '-'), border=1, align='C')
        pdf.set_font(base_font, 'B', 6)
        pdf.cell(col_w[-1], 5.2, pdf_text(f"{r['total_hours']:.1f} ({r['total_days']})"), border=1, align='C')
        pdf.set_font(base_font, '', 6)
        pdf.ln()

    # totals
    pdf.set_font(base_font, 'B', 6)
    pdf.set_fill_color(244, 246, 248)
    pdf.cell(col_w[0], 5.2, pdf_text(_('Total')), border=1, fill=True)
    for i, c in enumerate(hours_summary['shift_cols']):
        h = hours_summary['totals_hours'].get(c['code'], 0)
        dn = hours_summary['totals_days'].get(c['code'], 0)
        pdf.cell(col_w[i + 1], 5.2, pdf_text(f"{h:.1f} ({dn})" if h else '-'), border=1, fill=True, align='C')
    for j, a in enumerate(hours_summary['absence_defs']):
        ad = hours_summary['totals_absence'].get(a['code'], 0)
        pdf.cell(col_w[off0 + j], 5.2, pdf_text(str(ad) if ad else '-'), border=1, fill=True, align='C')
    pdf.cell(col_w[-1], 5.2, pdf_text(f"{hours_summary['grand_hours']:.1f} ({hours_summary['grand_days']})"),
             border=1, fill=True, align='C')
    pdf.ln()

    import io
    buf = io.BytesIO()
    pdf.output(buf)
    buf.seek(0)
    fname = f"maandplanning_{year}_{month:02d}.pdf"
    return send_file(buf, mimetype='application/pdf', as_attachment=True, download_name=fname)
