# -*- coding: utf-8 -*-
"""Экономический ущерб — расчёт потерь от простоев и поломок.

Ущерб = простой станка (часы x €/час) + работа механиков (часы x ставка)
        + запчасти/материалы (€, вписывается по случаю).
"""
from datetime import datetime, timedelta
from flask import Blueprint, request, redirect, url_for, flash, render_template, Response
from flask_login import login_required
from flask_babel import gettext as _

from models import (db, AppSetting, FaultReport, Machine, User,
                    TechnicalWorkOrder, FaultWorkSession, now_local)
from utils import role_required, safe_commit, safe_float
from security import director_only
from models import now_local

bp = Blueprint('damage', __name__, url_prefix='/damage')



WORK_HOURS_PER_DAY = 8


def _downtime_working_hours(start, end):
    """Простой в РАБОЧИХ часах: сутки = 8ч, а не 24ч.

    Календарное время простоя переводится в смены:
    3 дня простоя = 24 рабочих часа (а не 72).
    """
    if not start or not end:
        return 0.0
    days = max(0.0, (end - start).total_seconds()) / 86400.0
    return days * WORK_HOURS_PER_DAY

def get_setting(key, default=''):
    s = db.session.get(AppSetting, key)
    return s.value if s and s.value not in (None, '') else default


def set_setting(key, value):
    s = db.session.get(AppSetting, key)
    if s is None:
        s = AppSetting(key=key)
        db.session.add(s)
    s.value = str(value)


def _parse_date(s, fallback):
    try:
        return datetime.fromisoformat(s).date()
    except Exception:
        return fallback


def _calc_damage(faults, mmap, umap, labor_rate):
    now = now_local()
    rows = []
    totals = dict(downtime_h=0.0, downtime_cost=0.0, labor_h=0.0,
                  labor_cost=0.0, parts_cost=0.0, total=0.0)
    for f in faults:
        start = f.created_at
        if f.status == 'rejected':
            end = f.accepted_at or start
        else:
            end = f.resolved_at or now
        downtime_h = _downtime_working_hours(start, end) if start else 0.0
        mm = mmap.get(f.machine_id)
        rate = safe_float(getattr(mm, 'loss_per_hour', None)) or 0.0
        downtime_cost = downtime_h * rate
        sess_min = sum((s.duration_minutes or 0) for s in (f.work_sessions or []))
        two_h = sum((t.time_spent_hours or 0) for t in (f.work_orders or []))
        labor_h = sess_min / 60.0 + two_h
        labor_cost = 0.0
        for s in (f.work_sessions or []):
            uu = umap.get(s.user_id)
            _r = safe_float(getattr(uu, 'hourly_rate', None)) or labor_rate
            labor_cost += (s.duration_minutes or 0) / 60.0 * _r
        labor_cost += two_h * labor_rate
        parts = safe_float(f.parts_cost) or 0.0
        total = downtime_cost + labor_cost + parts
        rows.append({
            'id': f.id, 'serial_no': getattr(f, 'serial_no', None),
            'title': f.title or '', 'created': f.created_at,
            'machine': mm.name if mm else '—', 'status': f.status or '',
            'downtime_h': round(downtime_h, 1), 'rate': rate,
            'downtime_cost': round(downtime_cost, 2),
            'labor_h': round(labor_h, 2), 'labor_cost': round(labor_cost, 2),
            'parts_cost': parts, 'total': round(total, 2),
        })
        totals['downtime_h'] += downtime_h
        totals['downtime_cost'] += downtime_cost
        totals['labor_h'] += labor_h
        totals['labor_cost'] += labor_cost
        totals['parts_cost'] += parts
        totals['total'] += total
    return rows, {k: round(v, 2) for k, v in totals.items()}


def _load_damage_faults(dt_from, dt_to, machine_id):
    from sqlalchemy.orm import selectinload
    mmap = {m.id: m for m in Machine.query.all()}
    umap_full = {u.id: u for u in User.query.with_entities(User.id, User.hourly_rate).all()}
    q = (FaultReport.query
         .options(selectinload(FaultReport.work_sessions), selectinload(FaultReport.work_orders))
         .filter(FaultReport.created_at >= datetime.combine(dt_from, datetime.min.time()),
                 FaultReport.created_at < datetime.combine(dt_to + timedelta(days=1), datetime.min.time())))
    if machine_id:
        q = q.filter(FaultReport.machine_id == machine_id)
    faults = q.order_by(FaultReport.created_at.desc()).all()
    return faults, mmap, umap_full


@bp.route('/')
@login_required
@role_required('admin', 'director')
def damage_report():
    today = now_local().date()
    d_from = request.args.get('from') or today.replace(day=1).isoformat()
    d_to = request.args.get('to') or today.isoformat()
    machine_id = request.args.get('machine_id', type=int)
    dt_from = _parse_date(d_from, today.replace(day=1))
    dt_to = _parse_date(d_to, today)
    labor_rate = safe_float(get_setting('labor_rate_per_hour', '25')) or 25.0
    faults, mmap, umap = _load_damage_faults(dt_from, dt_to, machine_id)
    rows, totals = _calc_damage(faults, mmap, umap, labor_rate)

    # топ станков по ущербу
    by_machine = {}
    for r in rows:
        by_machine[r['machine']] = by_machine.get(r['machine'], 0.0) + r['total']
    top = sorted(by_machine.items(), key=lambda kv: -kv[1])[:8]

    return render_template('damage_report.html', rows=rows, totals=totals, top=top,
                           d_from=dt_from.isoformat(), d_to=dt_to.isoformat(), machine_id=machine_id,
                           machines=sorted(mmap.values(), key=lambda m: m.name or ''),
                           labor_rate=labor_rate)


@bp.route('/settings', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def damage_settings():
    rate_raw = (request.form.get('labor_rate') or '').strip()
    rate = safe_float(rate_raw.replace(',', '.')) if rate_raw else None
    if rate is not None and rate >= 0:
        set_setting('labor_rate_per_hour', rate)
    for m in Machine.query.all():
        v = request.form.get('rate_%s' % m.id)
        if v is not None and v != '':
            m.loss_per_hour = max(0.0, safe_float(v.replace(',', '.')) or 0.0)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
    else:
        flash(_('Settings saved'), 'success')
    return redirect(url_for('damage.damage_report', **_qs()))


@bp.route('/parts/<int:fid>', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def damage_parts(fid):
    f = db.get_or_404(FaultReport, fid)
    f.parts_cost = max(0.0, safe_float((request.form.get('parts_cost') or '').replace(',', '.')) or 0.0)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
    return redirect(url_for('damage.damage_report', **_qs()))


def _qs():
    return {k: v for k, v in (('from', request.form.get('from') or request.args.get('from')),
                              ('to', request.form.get('to') or request.args.get('to')),
                              ('machine_id', request.form.get('machine_id') or request.args.get('machine_id'))) if v}


@bp.route('/export')
@login_required
@role_required('admin', 'director')
def damage_export():
    import csv, io as _io
    today = now_local().date()
    d_from = request.args.get('from') or today.replace(day=1).isoformat()
    d_to = request.args.get('to') or today.isoformat()
    machine_id = request.args.get('machine_id', type=int)
    dt_from = _parse_date(d_from, today.replace(day=1))
    dt_to = _parse_date(d_to, today)
    labor_rate = safe_float(get_setting('labor_rate_per_hour', '25')) or 25.0
    faults, mmap, umap = _load_damage_faults(dt_from, dt_to, machine_id)
    rows, totals = _calc_damage(faults, mmap, umap, labor_rate)
    buf = _io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['ID', 'Datum', 'Machine', 'Storing', 'Status',
                'Stilstand (h)', 'Stilstand kosten', 'Arbeid (h)', 'Arbeid kosten',
                'Onderdelen', 'Totaal'])
    for r in rows:
        w.writerow([r['id'], (r['created'].strftime('%d-%m-%Y') if r['created'] else ''),
                    r['machine'], (r['title'] or '').replace(';', ',')[:60], r['status'],
                    r['downtime_h'], r['downtime_cost'], r['labor_h'], r['labor_cost'],
                    r['parts_cost'], r['total']])
    w.writerow([])
    w.writerow(['TOTAAL', '', '', '', '', '', '', '', '', '', totals['total']])
    data = '\ufeff' + buf.getvalue()
    return Response(data, mimetype='text/csv; charset=utf-8', headers={
        'Content-Disposition': 'attachment; filename=economic_damage_%s_%s.csv' % (dt_from.isoformat(), dt_to.isoformat())})
