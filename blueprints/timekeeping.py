"""
timekeeping blueprint
"""
from datetime import datetime, timedelta, date
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, TimeEntry, TimeBreak, User, Vacation, now_local)
from utils import resolve_user_id
from utils import create_notification, role_required, safe_commit, safe_int
from security import director_only

bp = Blueprint('timekeeping', __name__)


def _entry_totals(entry, until=None):
    """Пересчёт итогов смены из пауз: брутто / паузы / нетто / переработка.

    until — точка отсчёта для незакрытых пауз (по умолчанию clock_out или сейчас).
    """
    if not entry or not entry.clock_in:
        return 0.0, 0, 0.0, 0.0
    end = entry.clock_out or until or now_local()
    if end < entry.clock_in:
        end = entry.clock_in
    gross_h = (end - entry.clock_in).total_seconds() / 3600
    pause_min = 0
    for b in (entry.breaks or []):
        b_end = b.end_at or end
        if b.start_at and b_end > b.start_at:
            pause_min += int(round((b_end - b.start_at).total_seconds() / 60))
    net_h = max(0.0, gross_h - pause_min / 60)
    entry.break_minutes = pause_min
    entry.hours_worked = round(net_h, 2)
    entry.overtime_hours = round(max(0.0, net_h - 8), 2) or 0
    return round(gross_h, 2), pause_min, round(net_h, 2), entry.overtime_hours


def _open_break(entry):
    """Незакрытая пауза смены (или None)."""
    if not entry:
        return None
    return (TimeBreak.query
            .filter_by(time_entry_id=entry.id, end_at=None)
            .order_by(TimeBreak.start_at.desc())
            .first())


def _today_entry(user_id=None):
    uid = user_id if user_id is not None else resolve_user_id()
    today = now_local().date()
    return (TimeEntry.query
            .filter_by(user_id=uid, date=today)
            .order_by(TimeEntry.id.desc())
            .first())


def _next_break_seq(entry):
    n = (TimeBreak.query
         .filter_by(time_entry_id=entry.id)
         .count())
    return n + 1


@bp.route('/time-tracking')
@login_required
def time_tracking():
    if current_user.has_role('admin', 'director'):
        users = User.query.filter(User.is_active_user == True, User.role.in_(['technician', 'user'])).all()
    else:
        users = [current_user]
    
    today = now_local().date()
    month_start = today.replace(day=1)
    
    entries = TimeEntry.query.filter(
        TimeEntry.user_id.in_([u.id for u in users]),
        TimeEntry.date >= month_start,
        TimeEntry.date <= today
    ).order_by(TimeEntry.date.desc()).all()
    
    today_entry = _today_entry()
    open_br = _open_break(today_entry) if today_entry else None
    today_breaks = []
    if today_entry:
        today_breaks = (TimeBreak.query
                        .filter_by(time_entry_id=today_entry.id)
                        .order_by(TimeBreak.start_at)
                        .all())
        _entry_totals(today_entry)

    return render_template('time_tracking.html', users=users, entries=entries,
                           today=today, month_start=month_start,
                           today_entry=today_entry, today_breaks=today_breaks,
                           open_break=open_br)


def _clock_redirect():
    """Возврат: откуда пришли (дашборд / time-tracking)."""
    nxt = (request.form.get('next') or request.args.get('next') or '').strip()
    if nxt in ('/', '/index', 'index', 'dashboard'):
        return redirect(url_for('index'))
    return redirect(url_for('timekeeping.time_tracking'))


@bp.route('/time-tracking/clock-in', methods=['POST'])
@login_required
def clock_in():
    today = now_local().date()
    existing = TimeEntry.query.filter_by(user_id=resolve_user_id(), date=today).order_by(TimeEntry.id.desc()).first()
    if existing and existing.clock_in:
        flash(_('Already clocked in today'), 'error')
        return _clock_redirect()

    if existing:
        existing.clock_in = now_local()
        existing.status = 'present'
    else:
        entry = TimeEntry(
            user_id=resolve_user_id(),
            date=today,
            clock_in=now_local(),
            status='present'
        )
        db.session.add(entry)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return _clock_redirect()
    flash(_('Clocked in at') + ' ' + now_local().strftime('%H:%M'), 'success')
    return _clock_redirect()


@bp.route('/time-tracking/break-start', methods=['POST'])
@login_required
def break_start():
    """Начать паузу. Одновременно — только одна открытая."""
    entry = _today_entry()
    if not entry or not entry.clock_in:
        flash(_('Not clocked in today'), 'error')
        return _clock_redirect()
    if entry.clock_out:
        flash(_('Already clocked out today'), 'error')
        return _clock_redirect()
    if _open_break(entry):
        flash(_('Break already running'), 'error')
        return _clock_redirect()

    br = TimeBreak(
        time_entry_id=entry.id,
        seq=_next_break_seq(entry),
        start_at=now_local(),
        notes=(request.form.get('notes') or '').strip() or None,
    )
    db.session.add(br)
    _entry_totals(entry)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return _clock_redirect()
    flash(_('Break started at') + ' ' + br.start_at.strftime('%H:%M'), 'success')
    return _clock_redirect()


@bp.route('/time-tracking/break-end', methods=['POST'])
@login_required
def break_end():
    """Закрыть текущую паузу."""
    entry = _today_entry()
    br = _open_break(entry)
    if not br:
        flash(_('No open break'), 'error')
        return _clock_redirect()
    now = now_local()
    if br.start_at and now < br.start_at:
        now = br.start_at
    br.end_at = now
    _entry_totals(entry)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return _clock_redirect()
    mins = int(round((br.end_at - br.start_at).total_seconds() / 60))
    flash(_('Break ended') + ' (' + str(mins) + ' ' + _('min') + ')', 'success')
    return _clock_redirect()


@bp.route('/time-tracking/clock-out', methods=['POST'])
@login_required
def clock_out():
    today = now_local().date()
    entry = TimeEntry.query.filter_by(user_id=resolve_user_id(), date=today).order_by(TimeEntry.id.desc()).first()
    if not entry or not entry.clock_in:
        flash(_('Not clocked in today'), 'error')
        return _clock_redirect()
    if entry.clock_out:
        flash(_('Already clocked out today'), 'error')
        return _clock_redirect()

    entry.clock_out = now_local()
    # Открытая пауза закрывается вместе со сменой
    br = _open_break(entry)
    if br and not br.end_at:
        br.end_at = entry.clock_out
    _entry_totals(entry)

    if not safe_commit():
        flash(_('Save failed'), 'error')
        return _clock_redirect()
    flash(_('Clocked out at') + ' ' + entry.clock_out.strftime('%H:%M') + '. ' + _('Hours worked') + ': ' + str(entry.hours_worked), 'success')
    return _clock_redirect()


@bp.route('/time-tracking/manual', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def time_tracking_manual():
    try:
        user_id = int(request.form['user_id'])
        date = datetime.strptime(request.form['date'], '%Y-%m-%d').date()
    except (ValueError, KeyError):
        flash(_('Invalid user or date'), 'error')
        return redirect(url_for('timekeeping.time_tracking'))
    status = request.form.get('status', 'present')
    
    entry = TimeEntry.query.filter_by(user_id=user_id, date=date).order_by(TimeEntry.id.desc()).first()
    if not entry:
        entry = TimeEntry(user_id=user_id, date=date, status=status)
        db.session.add(entry)
    
    entry.status = status
    entry.notes = request.form.get('notes', '')
    
    if status == 'present':
        try:
            entry.clock_in = datetime.combine(date, datetime.strptime(request.form['clock_in'], '%H:%M').time())
            out_s = (request.form.get('clock_out') or '').strip()
            if out_s:
                entry.clock_out = datetime.combine(date, datetime.strptime(out_s, '%H:%M').time())
                # ночной выход за полночь
                if entry.clock_out < entry.clock_in:
                    entry.clock_out += timedelta(days=1)
            else:
                entry.clock_out = None
        except (ValueError, KeyError):
            flash(_('Invalid time format (use HH:MM)'), 'error')
            return redirect(url_for('timekeeping.time_tracking'))

        # Паузы вручную: "HH:MM-HH:MM" через запятую/точку с запятой
        db.session.flush()
        raw = (request.form.get('breaks') or '').strip()
        TimeBreak.query.filter_by(time_entry_id=entry.id).delete()
        if raw:
            seq = 0
            for chunk in raw.replace(';', ',').split(','):
                chunk = chunk.strip()
                if not chunk or '-' not in chunk:
                    continue
                a, b = [x.strip() for x in chunk.split('-', 1)]
                try:
                    t1 = datetime.combine(date, datetime.strptime(a, '%H:%M').time())
                    t2 = datetime.combine(date, datetime.strptime(b, '%H:%M').time())
                except ValueError:
                    continue
                if t2 < t1:
                    t2 += timedelta(days=1)
                seq += 1
                db.session.add(TimeBreak(time_entry_id=entry.id, seq=seq, start_at=t1, end_at=t2))
        else:
            # старое поле break_minutes — одна общая пауза посередине (если указана)
            bm = safe_int(request.form.get('break_minutes'), 0)
            if bm and entry.clock_in and entry.clock_out:
                mid = entry.clock_in + (entry.clock_out - entry.clock_in) / 2
                db.session.add(TimeBreak(time_entry_id=entry.id, seq=1,
                                         start_at=mid, end_at=mid + timedelta(minutes=bm)))
        db.session.flush()
        _entry_totals(entry)
    else:
        entry.break_minutes = 0
        entry.hours_worked = 0
        entry.overtime_hours = 0
    
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('timekeeping.time_tracking'))
    flash(_('Time entry saved'), 'success')
    return redirect(url_for('timekeeping.time_tracking'))



@bp.route('/vacations')
@login_required
@role_required('admin', 'director', 'technician')
def vacations_list():
    if current_user.has_role('admin', 'director'):
        vacations = Vacation.query.order_by(Vacation.created_at.desc()).all()
    else:
        vacations = Vacation.query.filter_by(user_id=resolve_user_id()).order_by(Vacation.created_at.desc()).all()
    return render_template('vacations.html', vacations=vacations)


@bp.route('/vacations/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def vacation_new():
    if request.method == 'POST':
        try:
            d_from = datetime.strptime(request.form['date_from'], '%Y-%m-%d').date()
            d_to = datetime.strptime(request.form['date_to'], '%Y-%m-%d').date()
        except (ValueError, KeyError):
            flash(_('Invalid date format'), 'error')
            return redirect(url_for('timekeeping.vacation_new'))
        if d_to < d_from:
            flash(_('Invalid date range'), 'error')
            return redirect(url_for('timekeeping.vacation_new'))
        days = (d_to - d_from).days + 1
        v = Vacation(
            user_id=resolve_user_id(),
            vacation_type=request.form['vacation_type'],
            date_from=d_from,
            date_to=d_to,
            days_count=days,
            reason=request.form.get('reason', '')
        )
        db.session.add(v)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('timekeeping.vacation_new'))
        
        admins = User.query.filter(User.role.in_(['admin', 'director']), User.is_active_user == True).all()
        for admin in admins:
            create_notification(admin.id, 'New vacation request',
                f"{current_user.display_name}: {v.vacation_type} {v.date_from} - {v.date_to}",
                'info',
                url_for('timekeeping.vacations_list')
            )
        
        flash(_('Vacation request submitted'), 'success')
        return redirect(url_for('timekeeping.vacations_list'))
    return render_template('vacation_form.html')


@bp.route('/vacations/<int:vacation_id>/approve', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def vacation_approve(vacation_id):
    v = Vacation.query.get_or_404(vacation_id)
    v.status = 'approved'
    v.approved_by = current_user.id
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('timekeeping.vacations_list'))
    create_notification(v.user_id, 'Vacation approved', f"{v.vacation_type} {v.date_from} - {v.date_to}", 'info')
    flash(_('Vacation approved'), 'success')
    return redirect(url_for('timekeeping.vacations_list'))


@bp.route('/vacations/<int:vacation_id>/reject', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def vacation_reject(vacation_id):
    v = Vacation.query.get_or_404(vacation_id)
    v.status = 'rejected'
    v.approved_by = current_user.id
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('timekeeping.vacations_list'))
    create_notification(v.user_id, 'Vacation rejected', f"{v.vacation_type} {v.date_from} - {v.date_to}", 'warning')
    flash(_('Vacation rejected'), 'error')
    return redirect(url_for('timekeeping.vacations_list'))


@bp.route('/time-report/<int:user_id>')
@login_required
def time_report(user_id):
    if not current_user.has_role('admin', 'director') and current_user.id != user_id:
        flash(_('Access denied'), 'error')
        return redirect(url_for('timekeeping.time_tracking'))
    
    user = db.get_or_404(User, user_id)
    month = request.args.get('month', now_local().strftime('%Y-%m'))
    try:
        year, mon = map(int, month.split('-'))
        if not (1 <= mon <= 12):
            raise ValueError
    except ValueError:
        year, mon = now_local().year, now_local().month
        month = f'{year:04d}-{mon:02d}'
    start = datetime(year, mon, 1).date()
    if mon == 12:
        end = datetime(year + 1, 1, 1).date()
    else:
        end = datetime(year, mon + 1, 1).date()
    
    entries = TimeEntry.query.filter(
        TimeEntry.user_id == user_id,
        TimeEntry.date >= start,
        TimeEntry.date < end
    ).order_by(TimeEntry.date).all()
    
    total_hours = sum((e.hours_worked or 0) for e in entries)
    total_overtime = sum((e.overtime_hours or 0) for e in entries)
    days_present = len([e for e in entries if e.status == 'present'])
    days_absent = len([e for e in entries if e.status in ['absent', 'sick']])
    
    vacations = Vacation.query.filter(
        Vacation.user_id == user_id,
        Vacation.status == 'approved',
        Vacation.date_from < end,
        Vacation.date_to >= start
    ).all()
    
    return render_template('time_report.html', user=user, entries=entries, month=month,
                         total_hours=total_hours, total_overtime=total_overtime,
                         days_present=days_present, days_absent=days_absent, vacations=vacations)


@bp.route('/time-report/team')
@login_required
@role_required('admin', 'director')
def team_hours_report():
    """Отчёт по часам команды за месяц."""
    month = request.args.get('month', now_local().strftime('%Y-%m'))
    try:
        year, mon = map(int, month.split('-'))
    except ValueError:
        year, mon = now_local().year, now_local().month
        month = f'{year:04d}-{mon:02d}'
    start = date(year, mon, 1)
    end = (date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1))

    users = User.query.filter(
        User.is_active_user == True,
        User.role.in_(['technician', 'user'])
    ).order_by(User.display_name, User.username).all()

    from collections import defaultdict
    uids = [u.id for u in users]
    all_entries = (TimeEntry.query
                   .filter(TimeEntry.user_id.in_(uids), TimeEntry.date >= start, TimeEntry.date < end)
                   .all()) if uids else []
    by_u = defaultdict(list)
    for e in all_entries:
        by_u[e.user_id].append(e)

    rows = []
    for u in users:
        entries = by_u.get(u.id, [])
        total_h = sum((e.hours_worked or 0) for e in entries)
        total_ot = sum((e.overtime_hours or 0) for e in entries)
        days = len([e for e in entries if e.status == 'present'])
        absent = len([e for e in entries if e.status in ('absent', 'sick')])
        rows.append({
            'user': u,
            'days': days,
            'absent': absent,
            'hours': round(total_h, 2),
            'overtime': round(total_ot, 2),
            'entries': entries,
        })
    rows.sort(key=lambda r: r['user'].display_name or r['user'].username)
    totals = {
        'hours': round(sum(r['hours'] for r in rows), 2),
        'overtime': round(sum(r['overtime'] for r in rows), 2),
        'days': sum(r['days'] for r in rows),
    }
    return render_template('team_hours_report.html', rows=rows, month=month, totals=totals)


@bp.route('/time-report/team/export')
@login_required
@role_required('admin', 'director')
@director_only()
def team_hours_export():
    """CSV-выгрузка часов команды."""
    import csv, io
    month = request.args.get('month', now_local().strftime('%Y-%m'))
    try:
        year, mon = map(int, month.split('-'))
    except ValueError:
        year, mon = now_local().year, now_local().month
        month = f'{year:04d}-{mon:02d}'
    start = date(year, mon, 1)
    end = (date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1))
    users = User.query.filter(User.is_active_user == True, User.role.in_(['technician', 'user'])).order_by(User.display_name).all()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['User', 'Days', 'Absent', 'Hours', 'Overtime'])
    from collections import defaultdict
    uids = [u.id for u in users]
    all_entries = (TimeEntry.query
                   .filter(TimeEntry.user_id.in_(uids), TimeEntry.date >= start, TimeEntry.date < end)
                   .all()) if uids else []
    by_u = defaultdict(list)
    for e in all_entries:
        by_u[e.user_id].append(e)
    for u in users:
        entries = by_u.get(u.id, [])
        w.writerow([
            u.display_name or u.username,
            len([e for e in entries if e.status == 'present']),
            len([e for e in entries if e.status in ('absent', 'sick')]),
            round(sum((e.hours_worked or 0) for e in entries), 2),
            round(sum((e.overtime_hours or 0) for e in entries), 2),
        ])
    out = buf.getvalue().encode('utf-8-sig')
    return send_file(
        __import__('io').BytesIO(out),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'team-hours-{month}.csv'
    )


@bp.route('/time-report/hours')
@login_required
@role_required('admin', 'director')
def hours_report():
    """Детальный отчёт: смены, паузы, нетто-время. Период — произвольный."""
    today = now_local().date()
    default_from = today.replace(day=1)
    date_from = request.args.get('from') or default_from.strftime('%Y-%m-%d')
    date_to = request.args.get('to') or today.strftime('%Y-%m-%d')
    user_filter = request.args.get('user_id', '')
    try:
        d_from = datetime.strptime(date_from, '%Y-%m-%d').date()
        d_to = datetime.strptime(date_to, '%Y-%m-%d').date()
    except ValueError:
        d_from, d_to = default_from, today
        date_from, date_to = d_from.strftime('%Y-%m-%d'), d_to.strftime('%Y-%m-%d')
    if d_to < d_from:
        d_from, d_to = d_to, d_from
        date_from, date_to = d_from.strftime('%Y-%m-%d'), d_to.strftime('%Y-%m-%d')

    from sqlalchemy.orm import joinedload, selectinload
    from utils import get_effective_shifts_bulk, get_shift_definition, get_belgian_holidays
    from blueprints.schedule import _worker_dates

    q = (TimeEntry.query
         .options(joinedload(TimeEntry.user), selectinload(TimeEntry.breaks))
         .filter(TimeEntry.date >= d_from, TimeEntry.date <= d_to))
    if user_filter:
        try:
            q = q.filter(TimeEntry.user_id == int(user_filter))
        except ValueError:
            pass
    entries = q.order_by(TimeEntry.date, TimeEntry.user_id).all()

    workers = User.query.filter(User.is_active_user == True,
                                User.role.in_(['technician', 'user', 'planner', 'admin', 'director'])
                                ).order_by(User.display_name).all()

    # Пакетно считаем эффективные смены для всех (user_id, date) за 1 проход (без N+1!)
    from models import WeekendShift, WorkSchedule
    e_uids = list({e.user_id for e in entries if e.user_id is not None})
    dates_list = []
    cur_d = d_from
    while cur_d <= d_to:
        dates_list.append({'date': cur_d, 'is_holiday': False})
        cur_d += timedelta(days=1)
    holidays = get_belgian_holidays(d_from.year)
    if d_to.year != d_from.year:
        holidays.update(get_belgian_holidays(d_to.year))
    for dd in dates_list:
        dd['is_holiday'] = dd['date'] in holidays
    ws_rows = (WeekendShift.query
               .filter(WeekendShift.user_id.in_(e_uids), WeekendShift.date >= d_from, WeekendShift.date <= d_to)
               .order_by(WeekendShift.id.asc()).all()) if e_uids else []
    smap = {(s.user_id, s.date): s for s in ws_rows}
    scheds = {}
    if e_uids:
        for sc in WorkSchedule.query.filter(WorkSchedule.user_id.in_(e_uids), WorkSchedule.is_active == True).order_by(WorkSchedule.id.desc()).all():
            scheds.setdefault(sc.user_id, sc)
    wdates = {u.id: _worker_dates(u) for u in workers if u.id in e_uids}
    eff_bulk = get_effective_shifts_bulk(e_uids, dates_list, smap, scheds, holidays=holidays, worker_dates=wdates) if e_uids else {}

    rows = []
    tot_gross = tot_pause = tot_net = 0.0
    for e in entries:
        breaks = sorted(list(e.breaks or []), key=lambda b: b.start_at or datetime.min)
        _entry_totals(e)
        gross = 0.0
        if e.clock_in:
            end = e.clock_out or now_local()
            if end >= e.clock_in:
                gross = (end - e.clock_in).total_seconds() / 3600
        pause_h = (e.break_minutes or 0) / 60
        net_h = e.hours_worked or 0

        eff = eff_bulk.get((e.user_id, e.date))
        if eff:
            if hasattr(eff, 'get'):
                shift_name = eff.get('name') or eff.get('code') or ''
                shift_code = eff.get('code') or ''
            else:
                shift_code = getattr(eff, 'shift_type', '') or ''
                sdef = get_shift_definition(shift_code)
                shift_name = (sdef.name if sdef else shift_code) or ''
        else:
            shift_name, shift_code = '', ''

        brs = []
        for i, b in enumerate(breaks, 1):
            b_end = b.end_at
            b_mins = 0
            if b.start_at:
                ref = b_end or (e.clock_out or now_local())
                if ref >= b.start_at:
                    b_mins = int(round((ref - b.start_at).total_seconds() / 60))
            brs.append({
                'seq': b.seq or i,
                'start': b.start_at,
                'end': b_end,
                'mins': b_mins,
                'open': b.end_at is None,
            })

        rows.append({
            'entry': e,
            'user': e.user,
            'date': e.date,
            'shift_name': shift_name,
            'shift_code': shift_code,
            'clock_in': e.clock_in,
            'clock_out': e.clock_out,
            'breaks': brs,
            'gross': round(gross, 2),
            'pause': round(pause_h, 2),
            'net': round(net_h, 2),
            'pause_min': e.break_minutes or 0,
            'overtime': e.overtime_hours or 0,
            'status': e.status,
        })
        tot_gross += gross
        tot_pause += pause_h
        tot_net += net_h

    # паузы для админского ввода (все смены за период — подсказка формата)
    return render_template(
        'hours_report.html',
        rows=rows,
        date_from=date_from,
        date_to=date_to,
        user_filter=user_filter,
        workers=workers,
        totals={
            'gross': round(tot_gross, 2),
            'pause': round(tot_pause, 2),
            'net': round(tot_net, 2),
            'pause_min': int(round(tot_pause * 60)),
            'days': len(rows),
        },
    )


@bp.route('/time-report/hours/export')
@login_required
@role_required('admin', 'director')
@director_only()
def hours_report_export():
    """CSV-выгрузка детального отчёта по часам и паузам."""
    import csv, io
    from utils import get_effective_shift

    date_from = request.args.get('from') or now_local().replace(day=1).strftime('%Y-%m-%d')
    date_to = request.args.get('to') or now_local().strftime('%Y-%m-%d')
    user_filter = request.args.get('user_id', '')
    try:
        d_from = datetime.strptime(date_from, '%Y-%m-%d').date()
        d_to = datetime.strptime(date_to, '%Y-%m-%d').date()
    except ValueError:
        d_from = d_to = now_local().date()

    q = TimeEntry.query.filter(TimeEntry.date >= d_from, TimeEntry.date <= d_to)
    if user_filter:
        try:
            q = q.filter(TimeEntry.user_id == int(user_filter))
        except ValueError:
            pass
    entries = q.order_by(TimeEntry.date, TimeEntry.user_id).all()

    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['Werknemer', 'Datum', 'Dienst', 'Start', 'Einde',
                'Pauze start', 'Pauze einde', 'Pauze (min)', 'Bruto (u)',
                'Netto (u)', 'Overuren (u)', 'Status'])
    for e in entries:
        _entry_totals(e)
        breaks = (TimeBreak.query
                   .filter_by(time_entry_id=e.id)
                   .order_by(TimeBreak.start_at)
                   .all())
        eff = get_effective_shift(e.user_id, e.date)
        shift_name = (eff or {}).get('name') or ''
        starts = ' | '.join(f'{i}) {b.start_at.strftime("%H:%M")}'
                            for i, b in enumerate(breaks, 1) if b.start_at)
        ends = ' | '.join(f'{i}) {b.end_at.strftime("%H:%M")}'
                          for i, b in enumerate(breaks, 1) if b.end_at)
        gross = 0.0
        if e.clock_in and e.clock_out:
            gross = (e.clock_out - e.clock_in).total_seconds() / 3600
        w.writerow([
            (e.user.display_name or e.user.username) if e.user else str(e.user_id),
            e.date.strftime('%d-%m-%Y'),
            shift_name,
            e.clock_in.strftime('%H:%M') if e.clock_in else '',
            e.clock_out.strftime('%H:%M') if e.clock_out else '',
            starts,
            ends,
            e.break_minutes or 0,
            round(gross, 2),
            e.hours_worked or 0,
            e.overtime_hours or 0,
            e.status or '',
        ])
    out = buf.getvalue().encode('utf-8-sig')
    return send_file(
        io.BytesIO(out),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'uren-{date_from}_{date_to}.csv'
    )
