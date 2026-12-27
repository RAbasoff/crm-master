"""
planning blueprint — модуль планирования (сырьё → переработка → отгрузка).

Ответы владельца 2026-11-23: «распределение» = СТАНОК (не линия);
готовая продукция ждёт погрузки в холодильниках LaadKaai.
Ф1: три экрана + недельный календарь + экспорт Excel.
"""
from datetime import datetime, timedelta

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, send_file, jsonify, session)
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, PlanPurchase, PlanProduction, PlanShipment,
                    Machine, Contractor, FaultReport, MaintenancePlan,
                    VoorraadItem, VoorraadMutatie, now_local)
from utils import (resolve_user_id, log_audit, role_required, safe_commit, adjust_stock,
                   safe_date, safe_float, safe_int)
import io

bp = Blueprint('planning', __name__)

STATUS_LABELS = {
    'planned': 'Gepland',
    'in_progress': 'Bezig',
    'done': 'Gereed',
    'cancelled': 'Geannuleerd',
}


def _week_bounds(anchor):
    monday = anchor - timedelta(days=anchor.weekday())
    return monday, monday + timedelta(days=6)


def _anchor_date():
    raw = (request.args.get('d') or '').strip()
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date()
    except Exception:
        return now_local().date()


# ────────────────────────── календарь недели ──────────────────────────

@bp.route('/planning')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_calendar():
    """Недельный календарь: закупки / переработка / отгрузки по дням + дашборд."""
    anchor = _anchor_date()
    week_start, week_end = _week_bounds(anchor)
    today = now_local().date()
    days = []
    for i in range(7):
        d = week_start + timedelta(days=i)
        days.append({'date': d, 'purchases': [], 'production': [], 'shipments': []})
    by_day = {d['date']: d for d in days}
    for p in (PlanPurchase.query.filter(PlanPurchase.planned_date.between(week_start, week_end))
              .options(db.joinedload(PlanPurchase.contractor)).all()):
        by_day[p.planned_date]['purchases'].append(p)
    for p in (PlanProduction.query.filter(PlanProduction.prod_date.between(week_start, week_end))
              .order_by(PlanProduction.priority.desc())
              .options(db.joinedload(PlanProduction.machine)).all()):
        by_day[p.prod_date]['production'].append(p)
    for p in (PlanShipment.query.filter(PlanShipment.ship_date.between(week_start, week_end)).all()):
        by_day[p.ship_date]['shipments'].append(p)

    # ─── дашборд-статистика (минимум запросов) ───
    _soon3 = today + timedelta(days=3)
    _od_pur = PlanPurchase.query.filter(PlanPurchase.status == 'planned', PlanPurchase.planned_date < today).count()
    _od_prod = PlanProduction.query.filter(PlanProduction.status == 'planned', PlanProduction.prod_date < today).count()
    _od_ship, _up_ship = db.session.query(
        db.func.coalesce(db.func.sum(db.case((db.and_(PlanShipment.status == 'planned', PlanShipment.ship_date < today), 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((db.and_(PlanShipment.status == 'planned', PlanShipment.ship_date.between(today, _soon3)), 1), else_=0)), 0),
    ).one()
    _open_prod, _done_wk = db.session.query(
        db.func.coalesce(db.func.sum(db.case((PlanProduction.status == 'planned', 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((db.and_(PlanProduction.status == 'done', PlanProduction.prod_date.between(week_start, week_end)), 1), else_=0)), 0),
    ).one()
    stats = {
        'week_purchases': sum(len(d['purchases']) for d in days),
        'week_production': sum(len(d['production']) for d in days),
        'week_shipments': sum(len(d['shipments']) for d in days),
        'overdue_purchases': _od_pur,
        'overdue_production': _od_prod,
        'overdue_shipments': int(_od_ship or 0),
        'upcoming_shipments': int(_up_ship or 0),
        'open_production': int(_open_prod or 0),
        'done_this_week': int(_done_wk or 0),
    }

    # Ф3: умные подсказки
    low_stock = _low_stock_items()[:20]
    open_shipments = (PlanShipment.query.filter(PlanShipment.status == 'planned')
                      .order_by(PlanShipment.ship_date.asc()).limit(15).all())
    # Батчем подгружаем остатки склада планировщика (Magazijn CM / Inkomende frigo) для open_shipments (без N+1)
    from models import VoorraadItem
    from blueprints.warehouse_helpers import scope_factory_query
    _all_fg = scope_factory_query(VoorraadItem.query).all() if open_shipments else []
    _fg_by_code = {(i.supplier_part_number or '').strip().lower(): i for i in _all_fg if (i.supplier_part_number or '').strip()}
    _fg_by_name = {(i.naam or '').strip().lower(): i for i in _all_fg if (i.naam or '').strip()}
    ship_checks = []
    for s in open_shipments:
        c_key = (s.article_code or '').strip().lower()
        n_key = (s.article_name or '').strip().lower()
        item = _fg_by_code.get(c_key) or _fg_by_name.get(n_key)
        avail = (item.hoeveelheid or 0) if item else None
        ship_checks.append({'s': s, 'item': item, 'avail': avail,
                            'ok': avail is not None and avail >= (s.qty or 0)})
    open_plans = (PlanProduction.query.filter(PlanProduction.status == 'planned')
                  .options(db.joinedload(PlanProduction.machine))
                  .order_by(PlanProduction.prod_date.asc()).limit(15).all())
    return render_template('planning.html', days=days,
                           week_start=week_start, week_end=week_end,
                           prev_d=(week_start - timedelta(days=1)).isoformat(),
                           next_d=(week_end + timedelta(days=1)).isoformat(),
                           today=anchor, stats=stats,
                           low_stock=low_stock, ship_checks=ship_checks,
                           open_plans=open_plans)


# ────────────────────────── 1. закупки сырья ──────────────────────────

@bp.route('/planning/purchases')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_purchases():
    anchor = _anchor_date()
    edit = PlanPurchase.query.get(safe_int(request.args.get('edit'))) if request.args.get('edit') else None
    q = PlanPurchase.query
    f_status = (request.args.get('status') or '').strip()
    if f_status in STATUS_LABELS:
        q = q.filter(PlanPurchase.status == f_status)
    f_search = (request.args.get('q') or '').strip()
    if f_search:
        like = f'%{f_search}%'
        q = q.filter(db.or_(PlanPurchase.article_name.ilike(like),
                            PlanPurchase.article_code.ilike(like)))
    f_from = safe_date(request.args.get('date_from'))
    f_to = safe_date(request.args.get('date_to'))
    if f_from:
        q = q.filter(PlanPurchase.planned_date >= (f_from.date() if hasattr(f_from, 'date') else f_from))
    if f_to:
        q = q.filter(PlanPurchase.planned_date <= (f_to.date() if hasattr(f_to, 'date') else f_to))
    items = (q.options(db.joinedload(PlanPurchase.contractor))
             .order_by(PlanPurchase.planned_date.asc(), PlanPurchase.id.asc()).limit(500).all())
    contractors = Contractor.query.order_by(Contractor.company_name).all()
    return render_template('planning_purchases.html', items=items,
                           contractors=contractors, edit=edit,
                           today=anchor.isoformat(), statuses=STATUS_LABELS,
                           f_status=f_status, f_search=f_search,
                           f_from=f_from.strftime('%Y-%m-%d') if f_from else '',
                           f_to=f_to.strftime('%Y-%m-%d') if f_to else '')


@bp.route('/planning/purchases/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_purchase_save():
    pid = safe_int(request.form.get('id'))
    item = PlanPurchase.query.get(pid) if pid else PlanPurchase(created_by=resolve_user_id())
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning.planning_purchases'))
    item.article_code = (request.form.get('article_code') or '').strip()
    item.article_name = (request.form.get('article_name') or '').strip() or item.article_code or '?'
    item.qty = safe_float(request.form.get('qty'), 0) or 0
    item.unit = (request.form.get('unit') or 'kg').strip()
    item.contractor_id = safe_int(request.form.get('contractor_id')) or None
    d = safe_date(request.form.get('planned_date'))
    item.planned_date = d.date() if hasattr(d, 'date') else (d or item.planned_date)
    if item.planned_date is None:
        item.planned_date = now_local().date()
    item.notes = (request.form.get('notes') or '').strip()
    if not pid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not pid else 'edit', 'plan_purchase', item.id, item.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning.planning_purchases'))


@bp.route('/planning/purchases/<int:item_id>/status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_purchase_status(item_id):
    item = PlanPurchase.query.get_or_404(item_id)
    st = (request.form.get('status') or '').strip()
    if st in STATUS_LABELS:
        item.status = st
        if not safe_commit():
            flash(_('Save failed'), 'error')
    return redirect(url_for('planning.planning_purchases'))


@bp.route('/planning/purchases/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_purchase_delete(item_id):
    item = PlanPurchase.query.get_or_404(item_id)
    db.session.delete(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('delete', 'plan_purchase', item_id, item.article_name)
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning.planning_purchases'))


# ──────────────────── 2. переработка (распределение) ────────────────────

@bp.route('/planning/production')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production():
    anchor = _anchor_date()
    edit = PlanProduction.query.get(safe_int(request.args.get('edit'))) if request.args.get('edit') else None
    q = PlanProduction.query
    f_status = (request.args.get('status') or '').strip()
    if f_status in STATUS_LABELS:
        q = q.filter(PlanProduction.status == f_status)
    f_search = (request.args.get('q') or '').strip()
    if f_search:
        like = f'%{f_search}%'
        q = q.filter(db.or_(PlanProduction.article_name.ilike(like),
                            PlanProduction.article_code.ilike(like),
                            PlanProduction.work_order.ilike(like)))
    f_machine = safe_int(request.args.get('machine_id'))
    if f_machine:
        q = q.filter(PlanProduction.machine_id == f_machine)
    f_from = safe_date(request.args.get('date_from'))
    f_to = safe_date(request.args.get('date_to'))
    if f_from:
        q = q.filter(PlanProduction.prod_date >= (f_from.date() if hasattr(f_from, 'date') else f_from))
    if f_to:
        q = q.filter(PlanProduction.prod_date <= (f_to.date() if hasattr(f_to, 'date') else f_to))
    items = (q.options(db.joinedload(PlanProduction.machine))
             .order_by(PlanProduction.prod_date.asc(), PlanProduction.priority.desc(), PlanProduction.id.asc()).limit(500).all())
    all_machines = Machine.query.order_by(Machine.name).all()
    show_all_m = str(request.args.get('all_machines') or '').lower() in ('1', 'true', 'on')
    if show_all_m:
        machines = all_machines
    else:
        machines = [m for m in all_machines if getattr(m, 'in_planning', True) is not False]
        if f_machine and not any(m.id == f_machine for m in machines):
            em = next((m for m in all_machines if m.id == f_machine), None)
            if em:
                machines.append(em)
    machines_grouped = {}
    for m in machines:
        wk, wlbl, wicon = machine_workshop_info(m)
        machines_grouped.setdefault(wlbl, []).append(m)
    presets = get_quick_line_presets(all_machines)
    return render_template('planning_production.html', items=items,
                           machines=machines, machines_grouped=machines_grouped,
                           show_all_m=show_all_m, presets=presets,
                           edit=edit,
                           today=anchor.isoformat(), statuses=STATUS_LABELS,
                           f_status=f_status, f_search=f_search,
                           f_machine=f_machine,
                           f_from=f_from.strftime('%Y-%m-%d') if f_from else '',
                           f_to=f_to.strftime('%Y-%m-%d') if f_to else '',
                           strict_mode=_strict_mode())


@bp.route('/planning/production/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production_save():
    pid = safe_int(request.form.get('id'))
    item = PlanProduction.query.get(pid) if pid else PlanProduction(created_by=resolve_user_id())
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning.planning_production'))
    item.article_code = (request.form.get('article_code') or '').strip()
    item.article_name = (request.form.get('article_name') or '').strip() or item.article_code or '?'
    item.qty = safe_float(request.form.get('qty'), 0) or 0
    item.unit = (request.form.get('unit') or 'kg').strip()
    item.machine_id = safe_int(request.form.get('machine_id')) or None
    # Устраняем путаницу: либо станок из справочника, либо текст (без пересечения)
    if item.machine_id:
        m = db.session.get(Machine, item.machine_id)
        if m is not None:
            item.machine_name = m.name
    else:
        item.machine_name = (request.form.get('machine_name') or '').strip()
    item.work_order = (request.form.get('work_order') or '').strip()
    item.lot = (request.form.get('lot') or '').strip()
    item.priority = safe_int(request.form.get('priority')) or 0
    _h = request.form.get('hours')
    item.hours = safe_float(_h, None) if _h not in (None, '') else None
    item.shift = (request.form.get('shift') or '').strip() or None
    d = safe_date(request.form.get('prod_date'))
    item.prod_date = d.date() if hasattr(d, 'date') else (d or item.prod_date)
    if item.prod_date is None:
        item.prod_date = now_local().date()
    item.notes = (request.form.get('notes') or '').strip()
    # Явный флаг «в загрузке станков» (hidden=0 + checkbox=1 -> берём getlist!)
    cil_vals = [v.strip().lower() for v in request.form.getlist('count_in_load')]
    item.count_in_load = ('1' in cil_vals or 'on' in cil_vals or 'true' in cil_vals)

    # Поломка / ТО: warning всегда; в strict-режиме — жёсткая отмена (если не force)
    force_vals = [v.strip().lower() for v in request.form.getlist('force')]
    force = ('1' in force_vals or 'on' in force_vals or 'true' in force_vals)
    if item.machine_id and item.count_in_load and item.prod_date:
        conflicts = _day_conflict_labels(item.machine_id, item.prod_date)
        if conflicts:
            if _strict_mode() and not force:
                flash(_('Cannot plan: machine is not available that day') + ' — ' +
                      '; '.join(conflicts) + '. ' +
                      _('Strict mode is on. Choose another day or tick Force.'),
                      'error')
                return redirect(url_for('planning.planning_production'))
            flash(_('Warning: machine is not available that day') + ' — ' + '; '.join(conflicts),
                  'warning')

    if not pid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not pid else 'edit', 'plan_production', item.id, item.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning.planning_production'))


@bp.route('/planning/production/<int:item_id>/status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production_status(item_id):
    item = PlanProduction.query.get_or_404(item_id)
    st = (request.form.get('status') or '').strip()
    if st in STATUS_LABELS:
        item.status = st
        if not safe_commit():
            flash(_('Save failed'), 'error')
    return redirect(url_for('planning.planning_production'))


@bp.route('/planning/production/<int:item_id>/copy', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production_copy(item_id):
    """Дублировать план на следующую неделю (или на указанную дату)."""
    src = PlanProduction.query.get_or_404(item_id)
    offset = safe_int(request.form.get('days')) or 7
    new_date = (src.prod_date or now_local().date()) + timedelta(days=offset)
    copy = PlanProduction(
        article_code=src.article_code, article_name=src.article_name,
        qty=src.qty, unit=src.unit,
        machine_id=src.machine_id, machine_name=src.machine_name,
        work_order=src.work_order, lot=src.lot,
        priority=src.priority, hours=src.hours, shift=src.shift,
        prod_date=new_date, status='planned',
        notes=src.notes, created_by=resolve_user_id())
    db.session.add(copy)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create', 'plan_production', copy.id, f'copy of #{src.id}: {copy.article_name}')
        flash(_('Copied to') + ' ' + new_date.strftime('%d.%m'), 'success')
    return redirect(url_for('planning.planning_production'))


@bp.route('/planning/bulk-status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_bulk_status():
    """Массовое изменение статуса: отмеченные записи → новый статус."""
    ids_raw = (request.form.get('ids') or '').strip()
    st = (request.form.get('status') or '').strip()
    target = (request.form.get('target') or '').strip()  # purchases|production|shipments
    if not ids_raw or st not in STATUS_LABELS:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning.planning_calendar'))
    ids = [safe_int(x) for x in ids_raw.split(',') if safe_int(x)]
    model_map = {'purchases': PlanPurchase, 'production': PlanProduction, 'shipments': PlanShipment}
    model = model_map.get(target)
    if model is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning.planning_calendar'))
    count = 0
    for i in ids:
        item = model.query.get(i)
        if item is not None:
            item.status = st
            count += 1
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('bulk_status', f'plan_{target}', 0, f'{count} items → {st}')
        flash(f'{count} → {STATUS_LABELS.get(st, st)}', 'success')
    return redirect(request.referrer or url_for('planning.planning_calendar'))


@bp.route('/planning/production/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production_delete(item_id):
    item = PlanProduction.query.get_or_404(item_id)
    db.session.delete(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('delete', 'plan_production', item_id, item.article_name)
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning.planning_production'))


# ────────────────────────── 3. отгрузки ──────────────────────────

@bp.route('/planning/shipments')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_shipments():
    anchor = _anchor_date()
    edit = PlanShipment.query.get(safe_int(request.args.get('edit'))) if request.args.get('edit') else None
    q = PlanShipment.query
    f_status = (request.args.get('status') or '').strip()
    if f_status in STATUS_LABELS:
        q = q.filter(PlanShipment.status == f_status)
    f_search = (request.args.get('q') or '').strip()
    if f_search:
        like = f'%{f_search}%'
        q = q.filter(db.or_(PlanShipment.article_name.ilike(like),
                            PlanShipment.article_code.ilike(like),
                            PlanShipment.client_name.ilike(like)))
    f_from = safe_date(request.args.get('date_from'))
    f_to = safe_date(request.args.get('date_to'))
    if f_from:
        q = q.filter(PlanShipment.ship_date >= (f_from.date() if hasattr(f_from, 'date') else f_from))
    if f_to:
        q = q.filter(PlanShipment.ship_date <= (f_to.date() if hasattr(f_to, 'date') else f_to))
    items = q.order_by(PlanShipment.ship_date.asc(), PlanShipment.id.asc()).all()
    # batch-load planner/factory warehouse items only (avoids N+1, never mixes MT technical stock)
    from blueprints.warehouse_helpers import scope_factory_query
    fac_q = scope_factory_query(VoorraadItem.query)
    codes = {s.article_code.strip() for s in items if s.article_code}
    names = {s.article_name.strip() for s in items if s.article_name}
    by_code, by_name = {}, {}
    if codes:
        for w in fac_q.filter(VoorraadItem.supplier_part_number.in_(codes)).all():
            by_code[w.supplier_part_number.strip()] = w
    if names:
        for w in fac_q.filter(VoorraadItem.naam.in_(names)).all():
            by_name[w.naam.strip()] = w
    avail_map = {}
    for s in items:
        item = by_code.get(s.article_code.strip()) if s.article_code else None
        if item is None and s.article_name:
            item = by_name.get(s.article_name.strip())
        avail_map[s.id] = {'avail': (item.hoeveelheid or 0) if item else None,
                           'ok': item is not None and (item.hoeveelheid or 0) >= (s.qty or 0)}
    return render_template('planning_shipments.html', items=items,
                           edit=edit, today=anchor.isoformat(), statuses=STATUS_LABELS,
                           avail_map=avail_map, f_status=f_status, f_search=f_search,
                           f_from=f_from.strftime('%Y-%m-%d') if f_from else '',
                           f_to=f_to.strftime('%Y-%m-%d') if f_to else '')


@bp.route('/planning/shipments/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_shipment_save():
    pid = safe_int(request.form.get('id'))
    item = PlanShipment.query.get(pid) if pid else PlanShipment(created_by=resolve_user_id())
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning.planning_shipments'))
    item.article_code = (request.form.get('article_code') or '').strip()
    item.article_name = (request.form.get('article_name') or '').strip() or item.article_code or '?'
    item.qty = safe_float(request.form.get('qty'), 0) or 0
    item.unit = (request.form.get('unit') or 'st').strip()
    item.client_name = (request.form.get('client_name') or '').strip()
    item.transport = (request.form.get('transport') or '').strip()
    d = safe_date(request.form.get('ship_date'))
    item.ship_date = d.date() if hasattr(d, 'date') else (d or item.ship_date)
    if item.ship_date is None:
        item.ship_date = now_local().date()
    item.notes = (request.form.get('notes') or '').strip()
    if not pid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not pid else 'edit', 'plan_shipment', item.id, item.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning.planning_shipments'))


@bp.route('/planning/shipments/<int:item_id>/status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_shipment_status(item_id):
    item = PlanShipment.query.get_or_404(item_id)
    st = (request.form.get('status') or '').strip()
    if st in STATUS_LABELS:
        item.status = st
        if not safe_commit():
            flash(_('Save failed'), 'error')
    return redirect(url_for('planning.planning_shipments'))


@bp.route('/planning/shipments/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_shipment_delete(item_id):
    item = PlanShipment.query.get_or_404(item_id)
    db.session.delete(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('delete', 'plan_shipment', item_id, item.article_name)
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning.planning_shipments'))


# ──────────────────── умные подсказки (Ф3) ────────────────────

def _low_stock_items():
    """Мин. остатки: позиции склада планировщика (Magazijn CM / Inkomende frigo) на/ниже минимума → предложение закупки."""
    from blueprints.warehouse_helpers import scope_factory_query
    return (scope_factory_query(VoorraadItem.query)
            .filter(VoorraadItem.minimum > 0,
                    VoorraadItem.hoeveelheid <= VoorraadItem.minimum)
            .order_by(VoorraadItem.naam).all())


def _fg_item_for(article_code, article_name):
    """Готовая продукция на складе планировщика: по коду (SPN) или точному названию."""
    from blueprints.warehouse_helpers import scope_factory_query
    fac_q = scope_factory_query(VoorraadItem.query)
    item = None
    if article_code:
        item = fac_q.filter(
            VoorraadItem.supplier_part_number == article_code.strip()).first()
    if item is None and article_name:
        item = fac_q.filter(
            VoorraadItem.naam == article_name.strip()).first()
    return item


@bp.route('/planning/purchases/from_stock/<int:item_id>', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_purchase_from_stock(item_id):
    """Подсказка: мин. остаток → черновик закупки в один клик."""
    from blueprints.warehouse_helpers import scope_factory_query
    item = scope_factory_query(VoorraadItem.query).filter(VoorraadItem.id == item_id).first_or_404()
    need = (item.minimum or 0) - (item.hoeveelheid or 0)
    if need <= 0:
        need = item.minimum or 1
    p = PlanPurchase(
        article_code=(item.supplier_part_number or '').strip(),
        article_name=item.naam,
        qty=need, unit=item.eenheid or 'st',
        planned_date=now_local().date(),
        status='planned',
        notes=_('suggested by min stock level'),
        created_by=resolve_user_id())
    db.session.add(p)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create', 'plan_purchase', p.id, f'auto: {p.article_name}')
        flash(_('Saved'), 'success')
    return redirect(url_for('planning.planning_purchases'))


@bp.route('/planning/production/<int:item_id>/consume', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_production_consume(item_id):
    """План → списание сырья: вычесть складскую позицию под план производства."""
    from blueprints.warehouse_helpers import scope_factory_query
    plan = PlanProduction.query.get_or_404(item_id)
    if request.method == 'POST':
        wid = safe_int(request.form.get('warehouse_item_id')) or 0
        wi = scope_factory_query(VoorraadItem.query).filter(VoorraadItem.id == wid).first() if wid else None
        qty = safe_float(request.form.get('qty'), 0) or 0
        if wi is None or qty <= 0:
            flash(_('Save failed'), 'error')
            return redirect(url_for('planning.planning_production_consume', item_id=item_id))
        adjust_stock(wi.id, -qty, mt='uitgaand',
                     opmerking=f'Planning {plan.id}: {plan.article_name}',
                     user_id=resolve_user_id())
        if not safe_commit():
            flash(_('Save failed'), 'error')
        else:
            log_audit('create', 'warehouse_movement', wi.id, f'plan {plan.id}: {wi.naam} -{qty}')
            flash(_('Saved'), 'success')
        return redirect(url_for('planning.planning_production'))
    warehouse = scope_factory_query(VoorraadItem.query).order_by(VoorraadItem.naam).all()
    return render_template('planning_consume.html', plan=plan, warehouse=warehouse)

# ──────────────────── карта загрузки станков (Ф2) ────────────────────

from blueprints.planning_helpers import (
    DAY_CAPACITY_HOURS,
    BLOCKED_HOURS_PER_CONFLICT_DAY,
    WORKSHOP_LABELS,
    WORKSHOP_ORDER,
    get_quick_line_presets,
    estimate_stage_hours,
    is_working_day,
    compute_conflicts_range,
    day_availability,
    compute_load_grid,
    get_planner_prefs,
    machine_workshop_info,
)


def _request_capacity(default=DAY_CAPACITY_HOURS):
    """Мощность дня из запроса (?cap=4..24) — для планирования загрузки."""
    try:
        cap = float(request.args.get('cap') or default)
    except Exception:
        cap = float(default)
    if cap <= 0:
        cap = float(default)
    return min(24.0, max(4.0, cap))


def _day_available(machine_id, day, day_tags, capacity=None):
    """Сколько часов доступно станку в этот день: мощность − конфликты."""
    cap = float(capacity if capacity is not None else DAY_CAPACITY_HOURS)
    tags = (day_tags.get(machine_id) or {}).get(day) or []
    if not tags:
        return cap
    return max(0.0, cap - BLOCKED_HOURS_PER_CONFLICT_DAY * len(set(tags)))


def _day_conflict_labels(machine_id, day):
    """Что мешает работать станку в этот день: ['Storing: …', 'TO: …']."""
    if not machine_id or not day:
        return []
    d = day.date() if hasattr(day, 'date') else day
    ws, we = _week_bounds(d)
    faults_by_md, to_by_md, alerts = compute_conflicts_range(ws, we)
    al = alerts.get(machine_id) or {}
    labels = []
    if (faults_by_md.get(machine_id) or {}).get(d):
        labels.extend(['Storing: ' + x for x in (al.get('faults') or ['?'])[:3]])
    if (to_by_md.get(machine_id) or {}).get(d):
        labels.extend(['TO: ' + x for x in (al.get('to') or ['?'])[:3]])
    return labels


def _strict_mode():
    """Строгий режим планера (session): нельзя грузить поломанный/ТО станок."""
    return bool(session.get('planning_strict'))


def _set_strict_mode(on):
    session['planning_strict'] = bool(on)


def _week_conflicts(week_start, week_end):
    """Совместимая обёртка над compute_conflicts_range (честный учёт без вечной покраски будущего)."""
    today = now_local().date()
    faults_by_md, to_by_md, alerts = compute_conflicts_range(week_start, week_end, today=today)
    day_tags = {}
    for mid, dmap in faults_by_md.items():
        for d in dmap:
            day_tags.setdefault(mid, {}).setdefault(d, []).append('fault')
    for mid, dmap in to_by_md.items():
        for d in dmap:
            day_tags.setdefault(mid, {}).setdefault(d, []).append('to')
    return day_tags, alerts


@bp.route('/planning/load')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_load():
    """Карта загрузки «машина × день»: честная загрузка по цехам, смены, быстрый ввод."""
    anchor = _anchor_date()
    prefs = get_planner_prefs(request.args)
    cap = prefs['cap']
    inc_wk = prefs['include_weekends']
    week_start, week_end = _week_bounds(anchor)
    days = [week_start + timedelta(days=i) for i in range(7)]

    grid, totals = compute_load_grid(
        days,
        default_cap=cap,
        include_weekends=inc_wk,
        only_planning=not prefs['show_all'],
        workshop_filter=prefs['workshop'],
        only_busy=prefs['only_busy'],
        show_empty_machines=True,
    )
    all_machines = Machine.query.order_by(Machine.name).all()
    workshops = [(k, WORKSHOP_LABELS[k][0], WORKSHOP_LABELS[k][1]) for k in WORKSHOP_ORDER]
    presets = get_quick_line_presets(all_machines)

    from blueprints.planning_helpers import nl_date_short
    return render_template(
        'planning_load.html',
        grid=grid, days=days, today_d=now_local().date().isoformat(), nl_date_short=nl_date_short,
        week_start=week_start, week_end=week_end,
        prev_d=(week_start - timedelta(days=1)).isoformat(),
        next_d=(week_end + timedelta(days=1)).isoformat(),
        capacity=cap, day_cap=cap,
        include_weekends=inc_wk,
        show_all=prefs['show_all'],
        only_busy=prefs['only_busy'],
        workshop_filter=prefs['workshop'],
        workshops=workshops,
        machines=all_machines,
        presets=presets,
        totals=totals,
        strict_mode=_strict_mode(),
    )


@bp.route('/planning/strict', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def planning_strict_toggle():
    """Переключатель строгого режима: запрет плана на поломке/ТО."""
    data = request.get_json() or {}
    on = data.get('on')
    if on is None:
        on = not _strict_mode()
    _set_strict_mode(bool(on))
    log_audit('update', 'planning_strict', 0, f'strict={bool(on)}')
    return jsonify({'ok': True, 'strict': bool(on)})


@bp.route('/api/planning/production/<int:item_id>/move', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def api_planning_move(item_id):
    """Drag&drop: перенести план на другой день / станок."""
    item = PlanProduction.query.get_or_404(item_id)
    data = request.get_json() or {}
    new_date = safe_date(data.get('date') or data.get('prod_date'))
    if new_date:
        item.prod_date = new_date.date() if hasattr(new_date, 'date') else new_date
    mid = data.get('machine_id')
    if mid is not None and mid != '':
        item.machine_id = safe_int(mid) or None
        if item.machine_id:
            m = db.session.get(Machine, item.machine_id)
            if m:
                item.machine_name = m.name
    elif data.get('clear_machine'):
        item.machine_id = None
    fname = (data.get('machine_name') or '').strip()
    if fname and not item.machine_id:
        item.machine_name = fname[:120]
    # Перенос: warning; в strict-режиме — 409 (если не force)
    warn = []
    if item.machine_id and item.prod_date:
        warn = _day_conflict_labels(item.machine_id, item.prod_date)
        if warn and _strict_mode() and not data.get('force'):
            return jsonify({'ok': False, 'error': 'machine_unavailable',
                            'message': 'Machine is not available that day',
                            'conflicts': warn,
                            'strict': True}), 409
    if not safe_commit():
        return jsonify({'ok': False, 'error': 'save failed'}), 500
    log_audit('update', 'plan_production', item.id,
              f"move → {item.prod_date} {item.machine_name or item.machine_id}")
    return jsonify({'ok': True, 'id': item.id,
                    'prod_date': item.prod_date.isoformat() if item.prod_date else None,
                    'machine_id': item.machine_id,
                    'machine_name': item.machine_name,
                    'warning': ('; '.join(warn) if warn else None)})


# ──────────────────── прогноз загрузки станков ────────────────────

@bp.route('/planning/load/forecast')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_load_forecast():
    """Прогноз загрузки: 4 недели вперёд, честные свободные окна, перегрузка от avail, heatmap."""
    anchor = _anchor_date()
    prefs = get_planner_prefs(request.args)
    cap = prefs['cap']
    inc_wk = prefs['include_weekends']
    week_start, _ = _week_bounds(anchor)
    today = now_local().date()
    horizon_weeks = safe_int(request.args.get('weeks')) or 4
    horizon_weeks = min(max(horizon_weeks, 1), 12)
    forecast_start = week_start
    forecast_end = week_start + timedelta(days=horizon_weeks * 7 - 1)
    grid_days = [forecast_start + timedelta(days=i) for i in range(horizon_weeks * 7)]

    grid, _ = compute_load_grid(
        grid_days,
        default_cap=cap,
        include_weekends=inc_wk,
        only_planning=not prefs['show_all'],
        workshop_filter=prefs['workshop'],
        only_busy=False,
        show_empty_machines=True,
    )

    rows = []
    summary = []
    for r in grid:
        cells_map = {}
        windows = []
        cur_start = None
        cur_days = 0
        total_planned = 0.0
        total_overload = 0.0
        overload_days = 0
        free_days = 0
        cap_total = 0.0

        for c in r['cells']:
            d = c['date']
            total = c['total']
            avail = c['avail']
            free = c['free_h']
            overload = c['overload_h']
            total_planned += total
            total_overload += overload
            if overload > 0:
                overload_days += 1
            if avail >= 4.0 and free >= 4.0 and not any(t in c['tags'] for t in ('fault', 'to', 'offline', 'weekend')):
                free_days += 1
            if avail > 0:
                cap_total += avail

            tags = [t for t in c['tags'] if t != 'weekend']
            if total == 0 and avail > 0:
                color = '#ecf0f1'
            elif total == 0 and avail == 0:
                color = '#f1f5f9'
            elif c['pct'] < 50:
                color = '#2ecc71'
            elif c['pct'] < 80:
                color = '#f1c40f'
            elif c['pct'] <= 100:
                color = '#e67e22'
            else:
                color = '#e74c3c'

            cells_map[d] = {
                'date': d, 'plans': c['active_plans'], 'total': total,
                'free': free, 'overload': overload,
                'tags': tags, 'color': color, 'ratio': min(c['pct'] / 100.0, 1.0),
                'pct': c['pct'], 'avail': avail,
                'is_today': d == today,
                'is_weekend': c['is_weekend'],
            }

            # Free windows only on real working days with >=4h free and no faults/TO
            if avail > 0 and free >= 4.0 and not tags:
                if cur_start is None:
                    cur_start = d
                    cur_days = 1
                else:
                    cur_days += 1
            else:
                if cur_start and cur_days >= 2:
                    windows.append({'from': cur_start, 'to': cur_start + timedelta(days=cur_days - 1), 'days': cur_days})
                cur_start = None
                cur_days = 0
        if cur_start and cur_days >= 2:
            windows.append({'from': cur_start, 'to': cur_start + timedelta(days=cur_days - 1), 'days': cur_days})

        util = round(total_planned / cap_total * 100.0, 1) if cap_total > 0 else 0.0
        row_out = dict(r)
        row_out['cells'] = cells_map
        rows.append(row_out)
        summary.append({
            'label': r['label'], 'key': r['key'],
            'workshop_label': r['workshop_label'], 'workshop_icon': r['workshop_icon'],
            'total_planned': round(total_planned, 1), 'total_overload': round(total_overload, 1),
            'overload_days': overload_days, 'free_days': free_days,
            'utilization': util, 'windows': windows,
        })

    week_cols = []
    for w in range(horizon_weeks):
        ws = forecast_start + timedelta(days=w * 7)
        we = ws + timedelta(days=6)
        week_cols.append({'start': ws, 'end': we, 'label': f'{ws.strftime("%d.%m")}–{we.strftime("%d.%m")}'})

    return render_template('planning_forecast.html',
                           rows=rows, summary=summary, week_cols=week_cols,
                           grid_days=grid_days, capacity=cap,
                           include_weekends=inc_wk,
                           forecast_start=forecast_start, forecast_end=forecast_end,
                           horizon_weeks=horizon_weeks, today=today,
                           prev_d=(week_start - timedelta(days=7)).isoformat(),
                           next_d=(week_start + timedelta(days=7)).isoformat())


# ────────────────────────── экспорт Excel ──────────────────────────

@bp.route('/planning/export.xlsx')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_export_xlsx():
    """Три листа: Inkoop / Productie / Verzending (плавный переезд из Excel)."""
    from openpyxl import Workbook
    wb = Workbook()

    ws = wb.active
    ws.title = 'Inkoop'
    ws.append([_('Date'), _('Code'), _('Name'), _('Qty'), _('Unit'),
               _('Supplier'), _('Status'), _('Notes')])
    for p in PlanPurchase.query.options(db.joinedload(PlanPurchase.contractor)).order_by(PlanPurchase.planned_date.asc()).all():
        ws.append([p.planned_date.isoformat(), p.article_code, p.article_name,
                   p.qty, p.unit, p.contractor.company_name if p.contractor else '',
                   STATUS_LABELS.get(p.status, p.status), p.notes or ''])

    ws = wb.create_sheet('Productie')
    ws.append([_('Date'), _('Code'), _('Name'), _('Qty'), _('Unit'),
               _('Machine'), _('Work order'), _('Lot'), _('Priority'),
               _('Hours'), _('Shift'), _('Status'), _('Notes')])
    for p in PlanProduction.query.options(db.joinedload(PlanProduction.machine)).order_by(PlanProduction.prod_date.asc()).all():
        ws.append([p.prod_date.isoformat(), p.article_code, p.article_name,
                   p.qty, p.unit,
                   (p.machine.name if p.machine else p.machine_name) or '',
                   p.work_order or '', p.lot or '', p.priority,
                   p.hours if p.hours is not None else '', p.shift or '',
                   STATUS_LABELS.get(p.status, p.status), p.notes or ''])

    ws = wb.create_sheet('Verzending')
    ws.append([_('Date'), _('Code'), _('Name'), _('Qty'), _('Unit'),
               _('Client'), _('Transport'), _('Status'), _('Notes')])
    for p in PlanShipment.query.order_by(PlanShipment.ship_date.asc()).all():
        ws.append([p.ship_date.isoformat(), p.article_code, p.article_name,
                   p.qty, p.unit, p.client_name or '', p.transport or '',
                   STATUS_LABELS.get(p.status, p.status), p.notes or ''])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name='planning.xlsx')


# ──────────────────── KPI-панель (Ф5) ────────────────────

@bp.route('/planning/kpi')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_kpi():
    """KPI за месяц: план vs факт, % вовремя, загрузка станков."""
    today = now_local().date()
    month_raw = (request.args.get('m') or '').strip()
    try:
        month_start = datetime.strptime(month_raw, '%Y-%m').date().replace(day=1)
    except Exception:
        month_start = today.replace(day=1)
    # end of month
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1) - timedelta(days=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1) - timedelta(days=1)
    prev_month_end = month_start - timedelta(days=1)
    prev_month_start = prev_month_end.replace(day=1)

    def _stats_for(ms, me):
        p_tot, p_done = db.session.query(
            db.func.count(PlanPurchase.id),
            db.func.coalesce(db.func.sum(db.case((PlanPurchase.status == 'done', 1), else_=0)), 0),
        ).filter(PlanPurchase.planned_date.between(ms, me), PlanPurchase.status != 'cancelled').one()
        pr_tot, pr_done = db.session.query(
            db.func.count(PlanProduction.id),
            db.func.coalesce(db.func.sum(db.case((PlanProduction.status == 'done', 1), else_=0)), 0),
        ).filter(PlanProduction.prod_date.between(ms, me), PlanProduction.status != 'cancelled').one()
        sh_tot, sh_done = db.session.query(
            db.func.count(PlanShipment.id),
            db.func.coalesce(db.func.sum(db.case((PlanShipment.status == 'done', 1), else_=0)), 0),
        ).filter(PlanShipment.ship_date.between(ms, me), PlanShipment.status != 'cancelled').one()
        return {
            'pur_total': int(p_tot or 0), 'pur_done': int(p_done or 0),
            'prod_total': int(pr_tot or 0), 'prod_done': int(pr_done or 0),
            'ship_total': int(sh_tot or 0), 'ship_done': int(sh_done or 0),
            'ship_ontime': int(sh_done or 0),
        }

    cur = _stats_for(month_start, month_end)
    prev = _stats_for(prev_month_start, prev_month_end)

    # Реальная суммарная доступная мощность ВСЕХ планируемых станков за месяц (Пн–Пт, с учётом поломок/ТО)
    prefs = get_planner_prefs(request.args)
    cap = prefs['cap']
    inc_wk = prefs['include_weekends']
    month_days = [month_start + timedelta(days=i) for i in range((month_end - month_start).days + 1)]
    month_grid, _ = compute_load_grid(
        month_days, default_cap=cap, include_weekends=inc_wk,
        only_planning=True, only_busy=False, show_empty_machines=True,
    )
    capacity_hours = round(sum(r['week_avail'] for r in month_grid if r['machine_id']), 1)
    prod_hours = round(sum(r['week_hours'] for r in month_grid), 1)
    utilization = round(prod_hours / capacity_hours * 100.0, 1) if capacity_hours > 0 else 0.0

    # Занятость по станкам за месяц (топ-10 по часам + % от реальной мощности станка)
    machine_util = []
    for r in month_grid:
        if not r['machine_id']:
            continue
        if r['week_hours'] > 0 or r['is_down'] or r['alerts']['faults'] or r['alerts']['to']:
            machine_util.append({
                'name': r['label'],
                'workshop_label': r['workshop_label'],
                'workshop_icon': r['workshop_icon'],
                'hours': r['week_hours'],
                'avail_hours': r['week_avail'],
                'pct': r['week_pct'],
                'overload': r['week_overload'],
                'status': r['status'],
            })
    machine_util.sort(key=lambda x: (-x['hours'], x['name']))
    top_machines = [m for m in machine_util if m['hours'] > 0][:8]

    daily_map = dict(
        db.session.query(PlanProduction.prod_date, db.func.coalesce(db.func.sum(PlanProduction.hours), 0))
        .filter(PlanProduction.prod_date.between(month_start, month_end),
                PlanProduction.status != 'cancelled',
                PlanProduction.count_in_load.isnot(False))
        .group_by(PlanProduction.prod_date).all()
    )
    daily = []
    for i in range((month_end - month_start).days + 1):
        d = month_start + timedelta(days=i)
        daily.append({'date': d.isoformat(), 'hours': float(daily_map.get(d, 0) or 0)})

    return render_template('planning_kpi.html',
                           month_start=month_start, month_end=month_end,
                           cur=cur, prev=prev,
                           prod_hours=prod_hours, capacity_hours=capacity_hours,
                           utilization=utilization,
                           top_machines=top_machines, machine_util=machine_util,
                           daily=daily,
                           prev_m=(prev_month_start.strftime('%Y-%m')),
                           next_m=((month_end + timedelta(days=1)).strftime('%Y-%m')),
                           cur_m=month_start.strftime('%Y-%m'))


# ──────────────────── месячный вид (Ф6) ────────────────────

@bp.route('/planning/month')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_month():
    """Обзор месяца: сетка недель × 3 потока."""
    today = now_local().date()
    month_raw = (request.args.get('m') or '').strip()
    try:
        month_start = datetime.strptime(month_raw, '%Y-%m').date().replace(day=1)
    except Exception:
        month_start = today.replace(day=1)
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1) - timedelta(days=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1) - timedelta(days=1)

    # group by ISO week
    weeks = {}
    d = month_start
    while d <= month_end:
        wk = d.isocalendar()[1]
        if wk not in weeks:
            weeks[wk] = {'start': d, 'days': {}, 'purchases': [], 'production': [], 'shipments': []}
        weeks[wk]['days'][d] = {'purchases': [], 'production': [], 'shipments': []}
        d += timedelta(days=1)

    for p in PlanPurchase.query.filter(PlanPurchase.planned_date.between(month_start, month_end)).all():
        if p.planned_date in weeks.get(p.planned_date.isocalendar()[1], {}).get('days', {}):
            weeks[p.planned_date.isocalendar()[1]]['days'][p.planned_date]['purchases'].append(p)
            weeks[p.planned_date.isocalendar()[1]]['purchases'].append(p)
    for p in PlanProduction.query.options(db.joinedload(PlanProduction.machine)).filter(PlanProduction.prod_date.between(month_start, month_end)).all():
        if p.prod_date in weeks.get(p.prod_date.isocalendar()[1], {}).get('days', {}):
            weeks[p.prod_date.isocalendar()[1]]['days'][p.prod_date]['production'].append(p)
            weeks[p.prod_date.isocalendar()[1]]['production'].append(p)
    for p in PlanShipment.query.filter(PlanShipment.ship_date.between(month_start, month_end)).all():
        if p.ship_date in weeks.get(p.ship_date.isocalendar()[1], {}).get('days', {}):
            weeks[p.ship_date.isocalendar()[1]]['days'][p.ship_date]['shipments'].append(p)
            weeks[p.ship_date.isocalendar()[1]]['shipments'].append(p)

    week_list = [weeks[k] for k in sorted(weeks.keys())]

    return render_template('planning_month.html',
                           month_start=month_start, month_end=month_end,
                           weeks=week_list,
                           prev_m=(month_start - timedelta(days=1)).strftime('%Y-%m'),
                           next_m=((month_end + timedelta(days=1)).strftime('%Y-%m')),
                           cur_m=month_start.strftime('%Y-%m'),
                           today=today)


# ──────────────────── PDF-отчёт ────────────────────

@bp.route('/planning/report.pdf')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def planning_report_pdf():
    """Недельная сводка PDF: планы по трём потокам + KPI."""
    from pdf_utils import find_pdf_font, ensure_fpdf
    try:
        FPDF = ensure_fpdf().FPDF
    except Exception as _fpdf_err:
        flash(_('PDF unavailable: {}').format(_fpdf_err), 'error')
        return redirect(url_for('planning.planning_calendar'))
    anchor = _anchor_date()
    week_start, week_end = _week_bounds(anchor)

    purchases = PlanPurchase.query.options(db.joinedload(PlanPurchase.contractor)).filter(
        PlanPurchase.planned_date.between(week_start, week_end)).order_by(PlanPurchase.planned_date).all()
    production = PlanProduction.query.options(db.joinedload(PlanProduction.machine)).filter(
        PlanProduction.prod_date.between(week_start, week_end)).order_by(PlanProduction.prod_date, PlanProduction.priority.desc()).all()
    shipments = PlanShipment.query.filter(
        PlanShipment.ship_date.between(week_start, week_end)).order_by(PlanShipment.ship_date).all()

    font_path = find_pdf_font()
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    if font_path:
        try:
            pdf.add_font('DejaVu', '', font_path)
            pdf.set_font('DejaVu', '', 10)
        except TypeError:
            pdf.add_font('DejaVu', '', font_path, uni=True)
            pdf.set_font('DejaVu', '', 10)
    else:
        pdf.set_font('Helvetica', '', 10)

    def _txt(s):
        """Coerce to str for fpdf2."""
        return str(s) if s is not None else ''

    # title
    pdf.set_font_size(16)
    pdf.cell(0, 10, _txt(f'Planning \u2014 {week_start.strftime("%d.%m")} \u2014 {week_end.strftime("%d.%m.%Y")}'),
             new_x='LMARGIN', new_y='NEXT', align='C')
    pdf.set_font_size(9)
    pdf.cell(0, 6, _txt(now_local().strftime('%d.%m.%Y %H:%M')), new_x='LMARGIN', new_y='NEXT', align='C')
    pdf.ln(4)

    def _section(title, items, cols):
        """cols = list of (header_label, width, value_fn) tuples."""
        pdf.set_font_size(12)
        pdf.set_fill_color(44, 62, 80)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(0, 8, _txt(f'  {title} ({len(items)})'), new_x='LMARGIN', new_y='NEXT', fill=True)
        pdf.set_text_color(0, 0, 0)
        pdf.set_font_size(9)
        if not items:
            pdf.cell(0, 6, '  \u2014', new_x='LMARGIN', new_y='NEXT')
            pdf.ln(2)
            return
        # header
        pdf.set_fill_color(230, 230, 230)
        for label, w, _fn in cols:
            pdf.cell(w, 6, _txt(label), border=1, fill=True)
        pdf.ln()
        for item in items:
            for _label, w, fn in cols:
                val = fn(item)
                pdf.cell(w, 6, _txt(val)[:40], border=1)
            pdf.ln()
        pdf.ln(2)

    _section(_('Purchases'), purchases, [
        (_('Date'), 22, lambda x: x.planned_date.strftime('%d.%m') if x.planned_date else ''),
        (_('Name'), 80, lambda x: x.article_name),
        (_('Qty'), 25, lambda x: f'{x.qty} {x.unit}'),
        (_('Status'), 25, lambda x: STATUS_LABELS.get(x.status, x.status)),
        (_('Supplier'), 38, lambda x: x.contractor.company_name if x.contractor else ''),
    ])

    _section(_('Production'), production, [
        (_('Date'), 22, lambda x: x.prod_date.strftime('%d.%m') if x.prod_date else ''),
        (_('Name'), 70, lambda x: x.article_name),
        (_('Qty'), 25, lambda x: f'{x.qty} {x.unit}'),
        (_('Machine'), 30, lambda x: x.machine.name if x.machine else (x.machine_name or '')),
        (_('Hours'), 15, lambda x: x.hours or ''),
        (_('Status'), 28, lambda x: STATUS_LABELS.get(x.status, x.status)),
    ])

    _section(_('Shipments'), shipments, [
        (_('Date'), 22, lambda x: x.ship_date.strftime('%d.%m') if x.ship_date else ''),
        (_('Name'), 75, lambda x: x.article_name),
        (_('Qty'), 25, lambda x: f'{x.qty} {x.unit}'),
        (_('Client'), 35, lambda x: x.client_name or ''),
        (_('Status'), 28, lambda x: STATUS_LABELS.get(x.status, x.status)),
    ])

    # summary
    pdf.ln(4)
    pdf.set_font_size(11)
    pdf.cell(0, 8, _txt(_('Summary')), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font_size(9)
    total_h = sum((p.hours or 0) for p in production)
    done_p = sum(1 for p in production if p.status == 'done')
    done_s = sum(1 for p in shipments if p.status == 'done')
    pdf.cell(0, 6, _txt(f'{_("Production")}: {len(production)} ({done_p} {_("done")}), {total_h}h'), new_x='LMARGIN', new_y='NEXT')
    pdf.cell(0, 6, _txt(f'{_("Shipments")}: {len(shipments)} ({done_s} {_("done")})'), new_x='LMARGIN', new_y='NEXT')
    pdf.cell(0, 6, _txt(f'{_("Purchases")}: {len(purchases)}'), new_x='LMARGIN', new_y='NEXT')

    out = io.BytesIO()
    pdf.output(out)
    out.seek(0)
    return send_file(out, mimetype='application/pdf', as_attachment=True,
                     download_name=f'planning_{week_start.strftime("%Y%m%d")}.pdf')


# ──────────────────── уведомления (Ф7) ────────────────────

def check_planning_reminders():
    """Вызывается из maintenance_jobs / nightly_check.

    Отправляет уведомления о:
      - отгрузках на завтра / послезавтра
      - просроченных планах (закупки/производство/отгрузки)
    """
    from models import Notification
    from utils import create_notification
    today = now_local().date()
    sent = 0

    # shipments due tomorrow
    for s in PlanShipment.query.filter(
            PlanShipment.status == 'planned',
            PlanShipment.ship_date == today + timedelta(days=1)).all():
        users = _admin_users()
        for u in users:
            # ВАЖНО: у create_notification 3 позиционных аргумента (user_id,
            # title, message) и параметр называется ntype, не type — раньше
            # вызов падал с TypeError и напоминания не уходили вовсе.
            create_notification(
                u.id,
                f'🚚 {_("Shipment tomorrow")}: {s.article_name} ×{s.qty} {s.unit} → {s.client_name or "?"}',
                f'{s.ship_date} · {s.client_name or "?"}',
                'planning', '/planning/shipments')
            sent += 1

    # overdue items
    for model, date_field, icon, label in [
            (PlanPurchase, 'planned_date', '🛒', _('Purchase')),
            (PlanProduction, 'prod_date', '⚙️', _('Production')),
            (PlanShipment, 'ship_date', '🚚', _('Shipment'))]:
        col = getattr(model, date_field)
        overdue = model.query.filter(model.status == 'planned', col < today).all()
        if overdue:
            users = _admin_users()
            for u in users:
                create_notification(
                    u.id,
                    f'⚠️ {_("Overdue")} {label}: {len(overdue)}',
                    str(today),
                    'planning', '/planning')
                sent += 1
    return sent


def _admin_users():
    from models import User
    return User.query.filter(User.role.in_(['admin', 'director', 'technician'])).all()


# ──────────────────── API: загрузка станков для формы планера ────────────────────

@bp.route('/api/planning/machine-load')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def api_planning_machine_load():
    """Единый API загрузки станков на день и неделю (использует compute_load_grid)."""
    day = _anchor_date()
    prefs = get_planner_prefs(request.args)
    cap = prefs['cap']
    inc_wk = prefs['include_weekends']
    week_start, week_end = _week_bounds(day)
    days = [week_start + timedelta(days=i) for i in range(7)]

    grid, _ = compute_load_grid(
        days, default_cap=cap, include_weekends=inc_wk,
        only_planning=not prefs['show_all'], only_busy=False, show_empty_machines=True,
    )
    day_idx = (day - week_start).days
    out = []
    for r in grid:
        if not r['machine_id']:
            continue
        m = r['machine']
        c_day = r['cells'][day_idx]
        free_slots = []
        for c in r['cells']:
            if c['date'] < day:
                continue
            if c['avail'] <= 0 or c['free_h'] < 2.0:
                continue
            if any(t in c['tags'] for t in ('fault', 'to', 'offline', 'weekend')):
                continue
            free_slots.append({
                'date': c['date'].isoformat(),
                'dow': c['date'].strftime('%a'),
                'free_h': round(c['free_h'], 1),
                'pct': int(round(c['pct'])),
            })
        free_slots.sort(key=lambda s: (-s['free_h'], s['date']))
        out.append({
            'id': m.id,
            'name': m.name,
            'status': r['status'],
            'workshop': r['workshop_label'],
            'day': day.isoformat(),
            'day_hours': round(c_day['total'], 2),
            'day_capacity': round(c_day['avail'], 2),
            'day_pct': int(round(c_day['pct'])),
            'week_hours': round(r['week_hours'], 2),
            'week_capacity': round(r['week_avail'], 2),
            'week_pct': int(round(r['week_pct'])),
            'blocked_h': round(c_day['blocked'], 2),
            'status_reasons': c_day['status_reasons'],
            'faults': len(r['alerts']['faults']) or (1 if r['status'] == 'broken' else 0),
            'to': len(r['alerts']['to']) or (1 if r['status'] == 'maintenance' else 0),
            'free_slots': free_slots[:4],
        })
    out.sort(key=lambda x: (-x['day_pct'], -x['week_pct'], x['name']))
    return jsonify({'ok': True, 'date': day.isoformat(), 'machines': out,
                    'capacity': cap, 'include_weekends': inc_wk})

