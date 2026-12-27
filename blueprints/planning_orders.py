# -*- coding: utf-8 -*-
"""planning_orders blueprint — заказ клиента и вся цепочка стадий.

Правило владельца 2026-11-28 (Вариант А):
  Заказ клиента (шапка + позиции 1..N, объём любой)
    └─ позиция: продукт/вид/тип/ТИПЫ УПАКОВКИ/кол-во/дата отгрузки
         ├─ Закупка сырья            (PlanPurchase.order_line_id)
         ├─ Переработка  process     (PlanProduction, часы СТАНКА → нагрузка)
         │    ║ ПАРАЛЛЕЛЬНО, то же окно:
         │    ╚═ Ручная фасовка pack_manual — РАЗВЕТВЛЕНИЕ ПО ТИПУ УПАКОВКИ
         │         machine_id=NULL, count_in_load=FALSE (нет двойного счёта),
         │         people_count + people_hours (учёт труда)
         ├─ Упаковка    pack         (CAVECO / ProSeal, последовательно)
         ├─ Этикетирование label     (Oktopus MAX 1–4, последовательно)
         └─ Отгрузка                 (PlanShipment.order_line_id)
"""
from datetime import date, datetime, timedelta

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, jsonify, send_file)
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, PlanOrder, PlanOrderLine, PlanOrderLinePackaging,
                    PackagingType, PlanPurchase, PlanProduction, PlanShipment,
                    PlanImportBatch,
                    Machine, Contractor, FaultReport, MaintenancePlan,
                    now_local)
from utils import (resolve_user_id, log_audit, role_required, safe_commit,
                   safe_date, safe_float, safe_int, retry_unique_number)

bp = Blueprint('planning_orders', __name__)

ORDER_STATUSES = {
    'planned': 'Gepland',
    'confirmed': 'Bevestigd',
    'in_progress': 'In behandeling',
    'done': 'Afgerond',
    'cancelled': 'Geannuleerd',
}

STAGE_LABELS = {
    'process': 'Verwerking',
    'pack_manual': 'Handmatig portioneren',
    'pack': 'Verpakken',
    'label': 'Etiketteren',
}

# Какие стадии идут в карту загрузки станка (часы станка).
STAGE_IN_LOAD = ('process', 'pack', 'label')


# ───────────────────────────── helpers ─────────────────────────────

def _gen_order_no():
    d = now_local().strftime('%Y%m%d')
    prefix = f'KO-{d}-'

    def _make():
        like = prefix + '%'
        max_n = 0
        for (val,) in db.session.query(PlanOrder.order_no).filter(
                PlanOrder.order_no.like(like)).all():
            try:
                max_n = max(max_n, int(str(val).rsplit('-', 1)[1]))
            except Exception:
                pass
        return PlanOrder(order_no=f'{prefix}{max_n + 1:04d}', client_name='?')

    return _make


def _order_chain(line):
    """Собрать всю цепочку позиции: закупки → стадии → отгрузки."""
    purchases = PlanPurchase.query.filter_by(order_line_id=line.id).order_by(
        PlanPurchase.planned_date.asc()).all()
    stages = PlanProduction.query.filter_by(order_line_id=line.id).order_by(
        PlanProduction.prod_date.asc(), PlanProduction.id.asc()).all()
    shipments = PlanShipment.query.filter_by(order_line_id=line.id).order_by(
        PlanShipment.ship_date.asc()).all()
    return purchases, stages, shipments


def _free_capacity(machine_id, day, include_weekends=False, default_cap=16.0):
    """Свободные часы станка на день с учётом рабочих дней, статуса, поломок и ТО."""
    from blueprints.planning_helpers import (
        compute_conflicts_range, day_availability, is_working_day,
        machine_daily_capacity, DAY_CAPACITY_HOURS,
    )
    m = db.session.get(Machine, machine_id) if machine_id else None
    d = day.date() if hasattr(day, 'date') else day
    if not is_working_day(d, include_weekends):
        return 0.0
    busy = (db.session.query(db.func.coalesce(db.func.sum(PlanProduction.hours), 0))
            .filter(PlanProduction.machine_id == machine_id,
                    PlanProduction.prod_date == d,
                    PlanProduction.status.in_(['planned', 'in_progress']),
                    PlanProduction.count_in_load.isnot(False))
            .scalar()) or 0
    today = now_local().date()
    faults_by_md, to_by_md, _ = compute_conflicts_range(d, d, today=today)
    f_ent = (faults_by_md.get(machine_id) or {}).get(d, []) if machine_id else []
    t_ent = (to_by_md.get(machine_id) or {}).get(d, []) if machine_id else []
    av = day_availability(m, d, default_cap or DAY_CAPACITY_HOURS, include_weekends, f_ent, t_ent, today)
    return max(0.0, float(av['avail']) - float(busy))


def _line_progress(line, preloaded=None):
    """Сколько закрыто по позиции: план/факт/брак/потери/выход %."""
    if preloaded is not None:
        purchases, stages, shipments = preloaded
    else:
        purchases, stages, shipments = _order_chain(line)
    planned = sum(float(s.qty or 0) for s in stages if s.stage == 'process')
    done = sum(float(s.output_qty or s.qty or 0) for s in stages
               if s.stage == 'process' and s.status == 'done')
    defect = sum(float(s.defect_qty or 0) for s in stages)
    writeoff = sum(float(s.writeoff_qty or 0) for s in stages)
    ret = sum(float(s.return_qty or 0) for s in stages)
    inp = sum(float(s.input_qty or 0) for s in stages if s.input_qty)
    out = sum(float(s.output_qty or 0) for s in stages if s.output_qty)
    yield_pct = (out / inp * 100.0) if inp > 0 else None
    return {
        'purchases': purchases, 'stages': stages, 'shipments': shipments,
        'planned_qty': planned, 'done_qty': done,
        'defect_qty': defect, 'writeoff_qty': writeoff, 'return_qty': ret,
        'input_qty': inp, 'output_qty': out, 'yield_pct': yield_pct,
    }


def _deadline_risk(line, stages, busy_cache=None, conflicts_cache=None):
    """Помещается ли план позиции в ёмкость станков до даты отгрузки (без O(lines*days*machines) взрыва)."""
    if line.fulfilment == 'stock' or not line.ship_date:
        return None
    today = now_local().date()
    ship = line.ship_date.date() if hasattr(line.ship_date, 'date') else line.ship_date
    if ship < today:
        return {'need_hours': 0.0, 'free_hours': 0.0, 'short': 0.0, 'overdue': True}
    need = 0.0
    machine_ids = set()
    for s in stages:
        if s.count_in_load is False or s.status == 'cancelled':
            continue
        need += float(s.hours or 0)
        if s.machine_id:
            machine_ids.add(s.machine_id)
    if not machine_ids:
        return None
    from blueprints.planning_helpers import (
        DAY_CAPACITY_HOURS, compute_conflicts_range, day_availability, is_working_day,
    )
    free = 0.0
    m_objs = {m.id: m for m in Machine.query.filter(Machine.id.in_(list(machine_ids))).all()} if machine_ids else {}
    try:
        faults_by_md, to_by_md, _ = compute_conflicts_range(today, min(ship, today + timedelta(days=180)), today=today)
    except Exception:
        faults_by_md, to_by_md = {}, {}
    d = today
    while d <= ship:
        if is_working_day(d, False):
            for mid in machine_ids:
                if busy_cache is not None:
                    busy = float(busy_cache.get((mid, d), 0.0))
                else:
                    busy = (db.session.query(db.func.coalesce(db.func.sum(PlanProduction.hours), 0))
                            .filter(PlanProduction.machine_id == mid,
                                    PlanProduction.prod_date == d,
                                    PlanProduction.status.in_(['planned', 'in_progress']),
                                    PlanProduction.count_in_load.isnot(False))
                            .scalar()) or 0
                f_ent = (faults_by_md.get(mid) or {}).get(d, [])
                t_ent = (to_by_md.get(mid) or {}).get(d, [])
                av = day_availability(m_objs.get(mid), d, DAY_CAPACITY_HOURS, False, f_ent, t_ent, today)
                free += max(0.0, float(av['avail']) - float(busy))
        d += timedelta(days=1)
    short = max(0.0, need - free)
    return {'need_hours': round(need, 1), 'free_hours': round(free, 1),
            'short': round(short, 1), 'overdue': False}


# ───────────────────────────── заказы ─────────────────────────────

@bp.route('/planning/orders')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def order_list():
    from sqlalchemy.orm import selectinload
    q = PlanOrder.query.options(selectinload(PlanOrder.lines))
    f_client = (request.args.get('client') or '').strip()
    if f_client:
        q = q.filter(PlanOrder.client_name.ilike(f'%{f_client}%'))
    f_status = (request.args.get('status') or '').strip()
    if f_status in ORDER_STATUSES:
        q = q.filter(PlanOrder.status == f_status)
    f_from = safe_date(request.args.get('date_from'))
    f_to = safe_date(request.args.get('date_to'))
    if f_from:
        d = f_from.date() if hasattr(f_from, 'date') else f_from
        q = q.filter(PlanOrder.lines.any(PlanOrderLine.ship_date >= d))
    if f_to:
        d = f_to.date() if hasattr(f_to, 'date') else f_to
        q = q.filter(PlanOrder.lines.any(PlanOrderLine.ship_date <= d))
    orders = q.order_by(PlanOrder.created_at.desc()).limit(300).all()
    return render_template('planning_orders.html', orders=orders,
                           statuses=ORDER_STATUSES,
                           f_client=f_client, f_status=f_status,
                           f_from=f_from.strftime('%Y-%m-%d') if f_from else '',
                           f_to=f_to.strftime('%Y-%m-%d') if f_to else '')


@bp.route('/planning/orders/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_save():
    oid = safe_int(request.form.get('id'))
    if oid:
        order = PlanOrder.query.get_or_404(oid)
    else:
        try:
            order = retry_unique_number(_gen_order_no(), number_attr='order_no')
        except RuntimeError:
            flash(_('Save failed'), 'error')
            return redirect(url_for('planning_orders.order_list'))
        order.created_by = resolve_user_id()
    order.client_name = (request.form.get('client_name') or '').strip() or '?'
    order.contact = (request.form.get('contact') or '').strip()
    order.notes = (request.form.get('notes') or '').strip()
    st = (request.form.get('status') or '').strip()
    if st in ORDER_STATUSES:
        order.status = st
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not oid else 'edit', 'plan_order', order.id, order.order_no)
        flash(_('Saved') + f' {order.order_no}', 'success')
        return redirect(url_for('planning_orders.order_detail', order_id=order.id))
    return redirect(url_for('planning_orders.order_list'))


@bp.route('/planning/orders/<int:order_id>')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def order_detail(order_id):
    from sqlalchemy.orm import joinedload, selectinload
    order = (PlanOrder.query
             .options(selectinload(PlanOrder.lines))
             .get_or_404(order_id))
    line_ids = [l.id for l in order.lines]
    pur_by_line, stg_by_line, shp_by_line = {}, {}, {}
    if line_ids:
        for p in PlanPurchase.query.options(joinedload(PlanPurchase.contractor)).filter(PlanPurchase.order_line_id.in_(line_ids)).order_by(PlanPurchase.planned_date.asc()).all():
            pur_by_line.setdefault(p.order_line_id, []).append(p)
        for s in PlanProduction.query.options(joinedload(PlanProduction.machine), joinedload(PlanProduction.packaging_type)).filter(PlanProduction.order_line_id.in_(line_ids)).order_by(PlanProduction.prod_date.asc(), PlanProduction.id.asc()).all():
            stg_by_line.setdefault(s.order_line_id, []).append(s)
        for sh in PlanShipment.query.filter(PlanShipment.order_line_id.in_(line_ids)).order_by(PlanShipment.ship_date.asc()).all():
            shp_by_line.setdefault(sh.order_line_id, []).append(sh)

    # Один раз на весь заказ: конфликты и занятые часы станков на диапазон дат
    today = now_local().date()
    max_ship = today
    for l in order.lines:
        if l.ship_date:
            sd = l.ship_date.date() if hasattr(l.ship_date, 'date') else l.ship_date
            if sd > max_ship:
                max_ship = min(sd, today + timedelta(days=180))
    from blueprints.planning import _week_conflicts
    try:
        conflicts_cache, _ = _week_conflicts(today, max_ship)
    except Exception:
        conflicts_cache = {}
    busy_cache = {}
    busy_rows = (db.session.query(PlanProduction.machine_id, PlanProduction.prod_date, db.func.sum(PlanProduction.hours))
                 .filter(PlanProduction.machine_id.isnot(None),
                         PlanProduction.prod_date.between(today, max_ship),
                         PlanProduction.status.in_(['planned', 'done']),
                         PlanProduction.count_in_load.isnot(False))
                 .group_by(PlanProduction.machine_id, PlanProduction.prod_date).all())
    for mid, pdt, hrs in busy_rows:
        if mid and pdt:
            busy_cache[(mid, pdt.date() if hasattr(pdt, 'date') else pdt)] = float(hrs or 0)

    chains = []
    for line in order.lines:
        lid = line.id
        pre = (pur_by_line.get(lid, []), stg_by_line.get(lid, []), shp_by_line.get(lid, []))
        p = _line_progress(line, preloaded=pre)
        p['line'] = line
        p['risk'] = _deadline_risk(line, p['stages'], busy_cache=busy_cache, conflicts_cache=conflicts_cache)
        chains.append(p)
    show_all_m = str(request.args.get('all_machines') or '').lower() in ('1', 'true', 'on')
    all_machines = Machine.query.order_by(Machine.name).all()
    if show_all_m:
        machines = all_machines
    else:
        machines = [m for m in all_machines if getattr(m, 'in_planning', True) is not False]
    from blueprints.planning_helpers import get_quick_line_presets, machine_workshop_info
    machines_grouped = {}
    for m in machines:
        _, wlbl, _ = machine_workshop_info(m)
        machines_grouped.setdefault(wlbl, []).append(m)
    presets = get_quick_line_presets(all_machines)
    packagings = PackagingType.query.filter_by(is_active=True).order_by(PackagingType.name).all()
    contractors = Contractor.query.order_by(Contractor.company_name).all()
    return render_template('planning_order_detail.html', order=order, chains=chains,
                           machines=machines, machines_grouped=machines_grouped,
                           show_all_m=show_all_m, presets=presets,
                           packagings=packagings,
                           contractors=contractors,
                           today=today.isoformat(),
                           statuses=ORDER_STATUSES, stage_labels=STAGE_LABELS)


@bp.route('/planning/orders/<int:order_id>/status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_status(order_id):
    order = PlanOrder.query.get_or_404(order_id)
    st = (request.form.get('status') or '').strip()
    if st in ORDER_STATUSES:
        order.status = st
        if safe_commit():
            log_audit('status', 'plan_order', order.id, f'{order.order_no} → {st}')
            flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=order.id))


@bp.route('/planning/orders/<int:order_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_delete(order_id):
    order = db.get_or_404(PlanOrder, order_id)
    no = order.order_no
    line_ids = [l.id for l in order.lines]
    if line_ids:
        PlanPurchase.query.filter(PlanPurchase.order_line_id.in_(line_ids)).delete(synchronize_session=False)
        PlanProduction.query.filter(PlanProduction.order_line_id.in_(line_ids)).delete(synchronize_session=False)
        PlanShipment.query.filter(PlanShipment.order_line_id.in_(line_ids)).delete(synchronize_session=False)
        PlanOrderLinePackaging.query.filter(PlanOrderLinePackaging.order_line_id.in_(line_ids)).delete(synchronize_session=False)
        PlanOrderLine.query.filter(PlanOrderLine.order_id == order.id).delete(synchronize_session=False)
    db.session.delete(order)
    if safe_commit():
        log_audit('delete', 'plan_order', order_id, no)
        flash(_('Deleted'), 'success')
    else:
        flash(_('Save failed'), 'error')
    return redirect(url_for('planning_orders.order_list'))


# ─────────────────────────── позиции заказа ───────────────────────────

@bp.route('/planning/orders/<int:order_id>/line/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def line_save(order_id):
    order = PlanOrder.query.get_or_404(order_id)
    lid = safe_int(request.form.get('line_id'))
    line = PlanOrderLine.query.get(lid) if lid else PlanOrderLine(order_id=order.id)
    if line is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=order.id))
    line.article_code = (request.form.get('article_code') or '').strip()
    line.article_name = (request.form.get('article_name') or '').strip() or line.article_code or '?'
    line.product_kind = (request.form.get('product_kind') or '').strip()
    line.product_type = (request.form.get('product_type') or '').strip()
    line.qty = safe_float(request.form.get('qty'), 0) or 0
    line.unit = (request.form.get('unit') or 'kg').strip()
    d = safe_date(request.form.get('ship_date'))
    line.ship_date = d.date() if hasattr(d, 'date') else d
    line.fulfilment = 'stock' if request.form.get('fulfilment') == 'stock' else 'produce'
    line.work_order = (request.form.get('work_order') or '').strip()
    line.lot = (request.form.get('lot') or '').strip()
    line.notes = (request.form.get('notes') or '').strip()
    if not lid:
        db.session.add(line)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not lid else 'edit', 'plan_order_line', line.id, line.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=order.id))


@bp.route('/planning/orders/<int:order_id>/line/<int:line_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def line_delete(order_id, line_id):
    line = db.get_or_404(PlanOrderLine, line_id)
    if line.order_id != order_id:
        flash(_('Access denied'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=order_id))
    aname = line.article_name
    PlanPurchase.query.filter_by(order_line_id=line.id).delete(synchronize_session=False)
    PlanProduction.query.filter_by(order_line_id=line.id).delete(synchronize_session=False)
    PlanShipment.query.filter_by(order_line_id=line.id).delete(synchronize_session=False)
    PlanOrderLinePackaging.query.filter_by(order_line_id=line.id).delete(synchronize_session=False)
    db.session.delete(line)
    if safe_commit():
        log_audit('delete', 'plan_order_line', line_id, aname)
        flash(_('Deleted'), 'success')
    else:
        flash(_('Save failed'), 'error')
    return redirect(url_for('planning_orders.order_detail', order_id=order_id))


@bp.route('/planning/line/<int:line_id>/packaging/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def packaging_save(line_id):
    """Разветвление позиции по типам упаковки (300 пластик + 200 алюминий)."""
    line = PlanOrderLine.query.get_or_404(line_id)
    pid = safe_int(request.form.get('packaging_id'))
    ptype = PackagingType.query.get(pid)
    if not ptype:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))
    row = PlanOrderLinePackaging(
        order_line_id=line.id, packaging_type_id=ptype.id,
        qty=safe_float(request.form.get('qty'), 0) or 0,
        unit=(request.form.get('unit') or 'kg').strip())
    db.session.add(row)
    if safe_commit():
        log_audit('create', 'plan_order_line_packaging', row.id,
                  f'{line.article_name} → {ptype.name}')
        flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))


@bp.route('/planning/packaging/<int:row_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def packaging_delete(row_id):
    row = PlanOrderLinePackaging.query.get_or_404(row_id)
    oid = row.order_line.order_id
    db.session.delete(row)
    if safe_commit():
        log_audit('delete', 'plan_order_line_packaging', row_id, '')
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=oid))


# ─────────────────────── стадии производства ───────────────────────

@bp.route('/planning/line/<int:line_id>/plan-default', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def line_plan_default(line_id):
    """«Взять заказ в план» — создать базовую стадию process для позиции.

    Дата = дата отгрузки − 1 день (или сегодня), часы ≈ qty / 50 кг·ч (min 1h).
    """
    line = PlanOrderLine.query.get_or_404(line_id)
    exists = PlanProduction.query.filter_by(order_line_id=line.id, stage='process').first()
    if exists:
        flash(_('Already in plan'), 'info')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))

    item = PlanProduction(created_by=resolve_user_id(), order_line_id=line.id)
    item.stage = 'process'
    item.article_code = line.article_code
    item.article_name = line.article_name
    item.work_order = line.work_order
    item.lot = line.lot
    item.qty = line.qty or 0
    item.unit = line.unit or 'kg'
    item.status = 'planned'
    # дата: за 1 рабочий день до отгрузки (не на выходной)
    from datetime import date, timedelta as _td
    d0 = (line.ship_date - _td(days=1)) if line.ship_date else now_local().date()
    while d0.weekday() >= 5:
        d0 -= _td(days=1)
    item.prod_date = d0
    # сначала подберём свободный производственный станок с нормой (или просто минимальной загрузкой)
    from blueprints.planning_helpers import estimate_stage_hours, is_planning_machine
    try:
        machines = [m for m in Machine.query.order_by(Machine.name).all() if is_planning_machine(m) and (m.status or 'active') == 'active']
        best = None
        best_load = None
        day = item.prod_date
        for m in machines:
            busy = (db.session.query(db.func.coalesce(db.func.sum(PlanProduction.hours), 0))
                    .filter(PlanProduction.machine_id == m.id,
                            PlanProduction.prod_date == day,
                            PlanProduction.status.in_(('planned', 'in_progress')))
                    .scalar() or 0)
            if best is None or float(busy) < best_load:
                best, best_load = m, float(busy)
        if best:
            item.machine_id = best.id
            item.machine_name = best.name
    except Exception:
        pass
    # часы: по реальной производительности станка (с проверкой единиц), иначе ориентир 50 кг/ч
    qty = float(line.qty or 0)
    est_h, est_st = estimate_stage_hours(best, qty, line.unit) if best else (None, 'empty')
    if est_h is not None:
        item.hours = est_h
    else:
        item.hours = round(max(1.0, qty / 50.0), 2) if qty else 1.0

    db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))
    log_audit('create', 'plan_production', item.id,
              f"plan-default {line.article_name} → {item.prod_date} {item.machine_name}")
    flash(_('Added to plan') + f': {item.article_name} · {item.prod_date} · {item.hours}h', 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))


@bp.route('/planning/order/<int:order_id>/plan-all', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_plan_all(order_id):
    """Взять ВЕСЬ заказ в план — все позиции без стадий."""
    order = PlanOrder.query.get_or_404(order_id)
    n = 0
    for line in order.lines:
        has = PlanProduction.query.filter_by(order_line_id=line.id, stage='process').first()
        if has:
            continue
        item = PlanProduction(created_by=resolve_user_id(), order_line_id=line.id)
        item.stage = 'process'
        item.article_code = line.article_code
        item.article_name = line.article_name
        item.work_order = line.work_order
        item.lot = line.lot
        item.qty = line.qty or 0
        item.unit = line.unit or 'kg'
        item.status = 'planned'
        from datetime import date as _d, timedelta as _td
        item.prod_date = (line.ship_date - _td(days=1)) if line.ship_date else _d.today()
        qty = float(line.qty or 0)
        item.hours = round(max(1.0, qty / 50.0), 2) if qty else 1.0
        db.session.add(item)
        n += 1
    if n and not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        flash(_('%(count)d lines added to plan', count=n), 'success')
        log_audit('create', 'plan_production', order_id, f'plan-all x{n}')
    return redirect(url_for('planning_orders.order_detail', order_id=order_id))

@bp.route('/planning/line/<int:line_id>/stage/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def stage_save(line_id):
    """Создать/изменить стадию позиции (process / pack_manual / pack / label).

    Вариант А: стадии лежат в PlanProduction. `pack_manual` идёт ПАРАЛЛЕЛЬНО
    с `process` в то же окно (prod_date + shift), поэтому machine_id = NULL и
    count_in_load = False — иначе часы посчитаются дважды.
    """
    line = PlanOrderLine.query.get_or_404(line_id)
    sid = safe_int(request.form.get('stage_id'))
    item = PlanProduction.query.get(sid) if sid else PlanProduction(
        created_by=resolve_user_id(), order_line_id=line.id)
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))

    stage = (request.form.get('stage') or 'process').strip()
    if stage not in STAGE_LABELS:
        stage = 'process'
    item.stage = stage
    item.order_line_id = line.id
    item.article_code = line.article_code
    item.article_name = line.article_name
    item.work_order = line.work_order
    item.lot = line.lot
    item.qty = safe_float(request.form.get('qty'), 0) or line.qty or 0
    item.unit = line.unit or 'kg'

    packaging_id = safe_int(request.form.get('packaging_type_id'))
    item.packaging_type_id = packaging_id or None

    if stage == 'pack_manual':
        # Ручная фасовка: станка нет, часы станка НЕ считаем.
        item.machine_id = None
        item.machine_name = ''
        item.hours = None
        item.count_in_load = False
        item.people_count = safe_int(request.form.get('people_count')) or 0
        item.people_hours = safe_float(request.form.get('people_hours'), 0) or 0
    else:
        item.machine_id = safe_int(request.form.get('machine_id')) or None
        item.machine_name = (request.form.get('machine_name') or '').strip()
        if item.machine_id:
            m = db.session.get(Machine, item.machine_id)
            if m is not None:
                item.machine_name = m.name
        _h = request.form.get('hours')
        item.hours = safe_float(_h, None) if _h not in (None, '') else None
        item.count_in_load = True
        item.people_count = None
        item.people_hours = None

    item.shift = (request.form.get('shift') or '').strip() or None
    d = safe_date(request.form.get('prod_date'))
    item.prod_date = d.date() if hasattr(d, 'date') else (d or item.prod_date)
    if item.prod_date is None:
        item.prod_date = now_local().date()
    item.priority = safe_int(request.form.get('priority')) or 0
    item.notes = (request.form.get('notes') or '').strip()

    # Факт (брак и потери) — если пришёл в форме
    for f in ('input_qty', 'output_qty', 'defect_qty', 'writeoff_qty', 'return_qty'):
        raw = request.form.get(f)
        if raw not in (None, ''):
            setattr(item, f, safe_float(raw, 0) or 0)
    item.defect_reason = (request.form.get('defect_reason') or '').strip()

    if not sid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not sid else 'edit', 'plan_production', item.id,
                  f'{STAGE_LABELS.get(stage, stage)} {item.article_name}')
        flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))


@bp.route('/planning/stage/<int:stage_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def stage_delete(stage_id):
    item = PlanProduction.query.get_or_404(stage_id)
    oid = item.order_line.order_id if item.order_line else None
    db.session.delete(item)
    if safe_commit():
        log_audit('delete', 'plan_production', stage_id, item.article_name)
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=oid)
                    if oid else url_for('planning.planning_production'))


@bp.route('/planning/stage/<int:stage_id>/fact', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def stage_fact(stage_id):
    """Отметить факт: вход/выход/брак/списание/возврат (брак и потери)."""
    item = PlanProduction.query.get_or_404(stage_id)
    for f in ('input_qty', 'output_qty', 'defect_qty', 'writeoff_qty', 'return_qty'):
        raw = request.form.get(f)
        if raw not in (None, ''):
            setattr(item, f, safe_float(raw, 0) or 0)
    item.defect_reason = (request.form.get('defect_reason') or '').strip()
    st = (request.form.get('status') or '').strip()
    if st in ('planned', 'done', 'cancelled'):
        item.status = st
    if safe_commit():
        log_audit('fact', 'plan_production', item.id, item.article_name)
        flash(_('Saved'), 'success')
    oid = item.order_line.order_id if item.order_line else None
    return redirect(url_for('planning_orders.order_detail', order_id=oid)
                    if oid else url_for('planning.planning_production'))


# ─────────────────── перенос нагрузки на другой станок ───────────────────

@bp.route('/planning/stage/<int:stage_id>/reassign', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def stage_reassign(stage_id):
    """Перенести стадию на другой станок / день / смену (поломка, ТО, перегруз).

    Правило владельца 2026-11-28: планировщик видит, что станок неисправен /
    в обслуживании, и переносит нагрузку на другой станок.
    """
    item = PlanProduction.query.get_or_404(stage_id)
    old = (item.machine_name or f'#{item.machine_id}', item.prod_date, item.shift)
    reason = (request.form.get('reason') or '').strip()

    new_machine = safe_int(request.form.get('machine_id')) or None
    d = safe_date(request.form.get('prod_date'))
    new_date = d.date() if hasattr(d, 'date') else d
    new_shift = (request.form.get('shift') or '').strip() or None

    if new_machine:
        item.machine_id = new_machine
        m = db.session.get(Machine, new_machine)
        item.machine_name = m.name if m is not None else item.machine_name
    if new_date:
        item.prod_date = new_date
    if new_shift:
        item.shift = new_shift

    if safe_commit():
        log_audit('reassign', 'plan_production', item.id,
                  f'{old[0]} {old[1]} shift {old[2]} → '
                  f'{item.machine_name} {item.prod_date} shift {item.shift}'
                  + (f' ({reason})' if reason else ''))
        flash(_('Saved'), 'success')
        # уведомление планировщику о переносе (правило владельца)
        try:
            from logs import create_notification
            create_notification(
                resolve_user_id(),
                'Stage moved',
                f'{item.article_name}: {old[0]} {old[1]} → '
                f'{item.machine_name} {item.prod_date}'
                + (f' — {reason}' if reason else ''),
                'info',
                f'/planning/orders/{item.order_line.order_id}' if item.order_line else '/planning/production')
        except Exception:
            pass
    else:
        flash(_('Save failed'), 'error')
    oid = item.order_line.order_id if item.order_line else None
    return redirect(url_for('planning_orders.order_detail', order_id=oid)
                    if oid else url_for('planning.planning_production'))


@bp.route('/planning/stage/<int:stage_id>/reassign/options')
@login_required
@role_required('admin', 'director', 'planner')
def reassign_options(stage_id):
    """JSON: станки со свободной ёмкостью на дату стадии (для модалки переноса)."""
    item = PlanProduction.query.get_or_404(stage_id)
    day = item.prod_date or now_local().date()
    out = []
    for m in Machine.query.order_by(Machine.name).all():
        free = _free_capacity(m.id, day)
        out.append({'id': m.id, 'name': m.name,
                    'free_hours': round(free, 2),
                    'current': m.id == item.machine_id})
    return jsonify({'date': day.isoformat(), 'machines': out,
                    'stage': {'id': item.id, 'hours': item.hours,
                              'machine_id': item.machine_id,
                              'machine_name': item.machine_name}})


@bp.route('/planning/production/bulk-reassign', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def bulk_reassign():
    """Пакетный перенос: несколько стадий разом на другой станок / день / смену.

    Правило владельца 2026-11-28: при поломке/ТО планировщик должен иметь
    возможность сдвинуть не одну стадию, а весь связанный пакет.
    """
    ids_raw = (request.form.get('ids') or '').strip()
    ids = [safe_int(x) for x in ids_raw.split(',') if x.strip()]
    if not ids:
        flash(_('Select items'), 'error')
        return redirect(url_for('planning.planning_production'))
    new_machine = safe_int(request.form.get('machine_id')) or None
    d = safe_date(request.form.get('prod_date'))
    new_date = d.date() if hasattr(d, 'date') else d
    new_shift = (request.form.get('shift') or '').strip() or None
    reason = (request.form.get('reason') or '').strip()

    moved = 0
    m_name = None
    if new_machine:
        m = db.session.get(Machine, new_machine)
        m_name = m.name if m is not None else None
    for sid in ids:
        item = PlanProduction.query.get(sid)
        if item is None:
            continue
        old = (item.machine_name or f'#{item.machine_id}', item.prod_date, item.shift)
        if new_machine:
            item.machine_id = new_machine
            if m_name:
                item.machine_name = m_name
        if new_date:
            item.prod_date = new_date
        if new_shift:
            item.shift = new_shift
        log_audit('reassign', 'plan_production', item.id,
                  f'{old[0]} {old[1]} shift {old[2]} → '
                  f'{item.machine_name} {item.prod_date} shift {item.shift}'
                  + (f' ({reason})' if reason else ''))
        moved += 1

    if safe_commit():
        flash(_('Saved') + f': {moved}', 'success')
        try:
            from logs import create_notification
            create_notification(
                resolve_user_id(),
                'Stages moved',
                f'{moved} × → {m_name or "?"} {new_date or "?"}'
                + (f' — {reason}' if reason else ''),
                'info', '/planning/production')
        except Exception:
            pass
    else:
        flash(_('Save failed'), 'error')
    return redirect(url_for('planning.planning_production'))


# ─────────────────────── закупки и отгрузки по позиции ───────────────────────

@bp.route('/planning/line/<int:line_id>/purchase/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def purchase_save(line_id):
    line = PlanOrderLine.query.get_or_404(line_id)
    pid = safe_int(request.form.get('purchase_id'))
    item = PlanPurchase.query.get(pid) if pid else PlanPurchase(
        created_by=resolve_user_id(), order_line_id=line.id)
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))
    item.order_line_id = line.id
    item.article_code = line.article_code
    item.article_name = (request.form.get('article_name') or '').strip() or line.article_name
    item.qty = safe_float(request.form.get('qty'), 0) or 0
    item.unit = (request.form.get('unit') or 'kg').strip()
    item.contractor_id = safe_int(request.form.get('contractor_id')) or None
    d = safe_date(request.form.get('planned_date'))
    item.planned_date = d.date() if hasattr(d, 'date') else (d or now_local().date())
    item.notes = (request.form.get('notes') or '').strip()
    st = (request.form.get('status') or '').strip()
    if st in ('planned', 'done', 'cancelled'):
        item.status = st
    if not pid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not pid else 'edit', 'plan_purchase', item.id, item.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))


@bp.route('/planning/line/<int:line_id>/shipment/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def shipment_save(line_id):
    line = PlanOrderLine.query.get_or_404(line_id)
    sid = safe_int(request.form.get('shipment_id'))
    item = PlanShipment.query.get(sid) if sid else PlanShipment(
        created_by=resolve_user_id(), order_line_id=line.id)
    if item is None:
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))
    item.order_line_id = line.id
    item.article_code = line.article_code
    item.article_name = line.article_name
    item.product_kind = line.product_kind
    item.product_type = line.product_type
    item.qty = safe_float(request.form.get('qty'), 0) or line.qty or 0
    item.unit = (request.form.get('unit') or 'kg').strip()
    item.client_name = (request.form.get('client_name') or '').strip() or line.order.client_name
    item.transport = (request.form.get('transport') or '').strip()
    d = safe_date(request.form.get('ship_date'))
    item.ship_date = d.date() if hasattr(d, 'date') else (d or line.ship_date or now_local().date())
    item.packaging_type_id = safe_int(request.form.get('packaging_type_id')) or None
    st = (request.form.get('status') or '').strip()
    if st in ('planned', 'done', 'cancelled'):
        item.status = st
    item.notes = (request.form.get('notes') or '').strip()
    if not sid:
        db.session.add(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create' if not sid else 'edit', 'plan_shipment', item.id, item.article_name)
        flash(_('Saved'), 'success')
    return redirect(url_for('planning_orders.order_detail', order_id=line.order_id))


@bp.route('/planning/machine/<int:machine_id>/rate')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def machine_rate(machine_id):
    """JSON: плановая производительность станка (кг/ч) для автосчёта часов.

    Правило владельца 2026-11-28: планировщик вводит только объём и дату,
    часы = количество / производительность. Если нормы нет — часы вводятся
    вручную, как раньше.
    """
    m = db.session.get(Machine, machine_id)
    rate = float(m.plan_rate_kg_per_hour) if (m and m.plan_rate_kg_per_hour) else None
    return jsonify({'machine_id': machine_id,
                    'name': m.name if m else None,
                    'rate_kg_per_hour': rate,
                    'rate_unit': (m.plan_rate_unit if m and m.plan_rate_unit else 'kg')})


# ─────────────────── импорт заказов из Excel/CSV (LISA) ───────────────────
#
# Правило владельца 2026-11-28: LISA умеет выгружать Excel, поэтому
# планировщик НЕ набирает заказы руками, а загружает файл. Импорт создаёт
# ТОЛЬКО каркас (заказ + позиции) — распределение по станкам, стадии, типы
# упаковки и брак остаются работой человека.

@bp.route('/planning/orders/import')
@login_required
@role_required('admin', 'director', 'planner')
def order_import_form():
    batches = PlanImportBatch.query.order_by(PlanImportBatch.id.desc()).limit(15).all()
    return render_template('planning_order_import.html', batch=None,
                           batches=batches, headers=[], rows=[],
                           mapping={}, orders=[], warnings=[], errors=[],
                           summary=None)


@bp.route('/planning/orders/import', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_import_upload():
    """Загрузить файл → распарсить → показать предпросмотр (без записи)."""
    from blueprints.planning_import import read_table, guess_mapping
    import json as _json

    f = request.files.get('file')
    if f is None or not (f.filename or '').strip():
        flash(_('Select a file first'), 'error')
        return redirect(url_for('planning_orders.order_import_form'))
    raw = f.read()
    if not raw:
        flash(_('The file is empty'), 'error')
        return redirect(url_for('planning_orders.order_import_form'))
    try:
        headers, rows = read_table(f.filename, raw)
    except ValueError as e:
        flash(_(str(e)), 'error')
        return redirect(url_for('planning_orders.order_import_form'))
    if len(rows) > 5000:
        flash(_('Too many rows ({}). Split the export by date.').format(len(rows)), 'error')
        return redirect(url_for('planning_orders.order_import_form'))

    mapping = guess_mapping(headers)
    batch = PlanImportBatch(
        filename=(f.filename or '')[:300],
        status='pending',
        payload=_json.dumps({'headers': headers,
                             'rows': [[('' if c is None else str(c)) for c in r]
                                      for r in rows]}, ensure_ascii=False),
        mapping=_json.dumps(mapping),
        created_by=resolve_user_id())
    db.session.add(batch)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_import_form'))
    log_audit('import_preview', 'plan_import_batch', batch.id, batch.filename)
    return redirect(url_for('planning_orders.order_import_preview',
                            batch_id=batch.id))


@bp.route('/planning/orders/import/<int:batch_id>')
@login_required
@role_required('admin', 'director', 'planner')
def order_import_preview(batch_id):
    """Предпросмотр: матрица-календарь (EOY/Lukas) или плоская таблица LISA + маппинг колонок."""
    from blueprints.planning_import import build_orders, preview_summary, detect_matrix_calendar
    import json as _json

    batch = PlanImportBatch.query.get_or_404(batch_id)
    if batch.status == 'applied':
        flash(_('This import has already been applied'), 'info')
        return redirect(url_for('planning_orders.order_list'))
    payload = _json.loads(batch.payload or '{}')
    headers = payload.get('headers') or []
    rows = payload.get('rows') or []
    mapping = _json.loads(batch.mapping or '{}')

    # 1. Автоопределение матрицы-календаря (строки = артикулы, столбцы = даты — как EOY PLANNING LUKASZ.xlsx)
    matrix = detect_matrix_calendar(headers, rows)
    if matrix and request.args.get('mode') != 'table':
        # Помечаем уже существующие записи в plan_production (идемпотентность)
        dates = list({e['prod_date'] for e in matrix['entries']})
        existing_keys = set()
        if dates:
            for p in PlanProduction.query.filter(PlanProduction.prod_date.in_(dates)).all():
                d_v = p.prod_date.date() if hasattr(p.prod_date, 'date') else p.prod_date
                existing_keys.add((d_v, (p.article_code or '').strip().lower(), (p.article_name or '').strip().lower()))
                if p.article_code:
                    existing_keys.add((d_v, (p.article_code or '').strip().lower(), ''))
        new_cnt = 0
        for e in matrix['entries']:
            k1 = (e['prod_date'], (e['article_code'] or '').strip().lower(), (e['article_name'] or '').strip().lower())
            k2 = (e['prod_date'], (e['article_code'] or '').strip().lower(), '')
            e['exists'] = (k1 in existing_keys) or bool(e['article_code'] and k2 in existing_keys)
            if not e['exists']:
                new_cnt += 1
        matrix['new_count'] = new_cnt
        matrix['existing_count'] = len(matrix['entries']) - new_cnt
        machines = Machine.query.filter(Machine.in_planning.isnot(False)).order_by(Machine.name).all()
        return render_template('planning_order_import.html', batch=batch,
                               batches=[], headers=headers, rows=rows[:50],
                               mapping=mapping, orders=[], warnings=[], errors=[],
                               summary=None, matrix=matrix, machines=machines)

    if not mapping or (mapping.get('qty') == 0 and headers and (headers[0] or '').strip().lower() in ('st.', 'st', 'status')):
        from blueprints.planning_import import guess_mapping
        mapping = guess_mapping(headers)
        batch.mapping = _json.dumps(mapping)
        safe_commit()

    # маппинг мог быть поправлен через GET-параметры (выпадающие списки)
    for field in list(mapping.keys()) + ['order_no', 'client', 'work_order',
                                         'article_code', 'article_name',
                                         'product_kind', 'qty', 'unit',
                                         'ship_date', 'lot', 'line_ref']:
        raw = request.args.get('m_' + field)
        if raw is not None:
            mapping[field] = int(raw) if raw.lstrip('-').isdigit() else None
    batch.mapping = _json.dumps(mapping)
    safe_commit()

    orders, warnings, errors = build_orders(headers, rows, mapping)
    # warnings/errors приходят как (msgid, params) — переводим здесь, чтобы
    # пользователь видел только нидерландский (правило владельца).
    warnings = [_(m).format(**p) for m, p in warnings]
    errors = [_(m).format(**p) for m, p in errors]
    summary = preview_summary(orders)

    # уже импортированные заказы (по lisa_ref) — покажем, что они будут пропущены
    refs = [o['lisa_ref'] for o in orders]
    existing = set()
    if refs:
        for (r,) in db.session.query(PlanOrder.lisa_ref).filter(
                PlanOrder.lisa_ref.in_(refs)).all():
            existing.add(r)
    for o in orders:
        o['exists'] = o['lisa_ref'] in existing
    summary['existing'] = sum(1 for o in orders if o['exists'])
    summary['new'] = summary['orders'] - summary['existing']

    return render_template('planning_order_import.html', batch=batch,
                           batches=[], headers=headers, rows=rows[:50],
                           mapping=mapping, orders=orders,
                           warnings=warnings[:40], errors=errors[:40],
                           summary=summary, matrix=None, machines=[])


@bp.route('/planning/orders/import/<int:batch_id>/apply', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_import_apply(batch_id):
    """Записать данные из файла: матрица-календарь → plan_production, таблица LISA → plan_order + plan_order_line."""
    from blueprints.planning_import import build_orders, detect_matrix_calendar
    import json as _json

    batch = PlanImportBatch.query.get_or_404(batch_id)
    if batch.status == 'applied':
        flash(_('This import has already been applied'), 'info')
        return redirect(url_for('planning_orders.order_list'))

    payload = _json.loads(batch.payload or '{}')
    mapping = _json.loads(batch.mapping or '{}')
    headers = payload.get('headers') or []
    rows = payload.get('rows') or []
    imp_mode = (request.form.get('import_mode') or '').strip()

    # 1. Импорт матрицы-календаря прямо в PlanProduction!
    if imp_mode == 'matrix_production':
        matrix = detect_matrix_calendar(headers, rows)
        entries = (matrix or {}).get('entries') or []
        unit = (request.form.get('default_unit') or 'st').strip()[:20] or 'st'
        mid = safe_int(request.form.get('default_machine_id')) or None
        mname = ''
        if mid:
            mobj = db.session.get(Machine, mid)
            mname = mobj.name if mobj else ''
        dates = list({e['prod_date'] for e in entries})
        existing_keys = set()
        if dates:
            for p in PlanProduction.query.filter(PlanProduction.prod_date.in_(dates)).all():
                d_v = p.prod_date.date() if hasattr(p.prod_date, 'date') else p.prod_date
                existing_keys.add((d_v, (p.article_code or '').strip().lower(), (p.article_name or '').strip().lower()))
                if p.article_code:
                    existing_keys.add((d_v, (p.article_code or '').strip().lower(), ''))
        created = skipped = 0
        for e in entries:
            k1 = (e['prod_date'], (e['article_code'] or '').strip().lower(), (e['article_name'] or '').strip().lower())
            k2 = (e['prod_date'], (e['article_code'] or '').strip().lower(), '')
            if k1 in existing_keys or (e['article_code'] and k2 in existing_keys):
                skipped += 1
                continue
            db.session.add(PlanProduction(
                prod_date=e['prod_date'],
                article_code=e['article_code'] or '',
                article_name=e['article_name'],
                qty=e['qty'],
                unit=unit,
                machine_id=mid,
                machine_name=mname,
                status='planned',
                created_by=resolve_user_id(),
                notes=f'Excel: {batch.filename or ""}'[:200],
            ))
            existing_keys.add(k1)
            created += 1
        batch.status = 'applied'
        batch.applied_at = now_local()
        batch.result = _json.dumps({'mode': 'matrix_production', 'created': created, 'skipped': skipped}, ensure_ascii=False)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('planning_orders.order_import_preview', batch_id=batch.id))
        log_audit('import_apply', 'plan_import_batch', batch.id, f'matrix_production created={created} skipped={skipped}')
        flash(f'Productieplanning geïmporteerd: {created} regels ({skipped} overgeslagen)', 'success')
        return redirect(url_for('planning.planning_production'))

    orders, _warnings, _errors = build_orders(headers, rows, mapping)

    created_orders = created_lines = skipped = 0
    for o in orders:
        order = None
        if o['lisa_ref']:
            order = PlanOrder.query.filter_by(lisa_ref=o['lisa_ref']).first()
        if order is None:
            try:
                order = retry_unique_number(_gen_order_no(), number_attr='order_no')
            except RuntimeError:
                continue
            order.lisa_ref = o['lisa_ref']
            order.client_name = o['client'] or '?'
            order.created_by = resolve_user_id()
            order.status = 'planned'
            created_orders += 1
        for ln in o['lines']:
            # позиция уже есть?
            exists = None
            if ln.get('lisa_line_ref'):
                exists = PlanOrderLine.query.filter_by(
                    order_id=order.id,
                    lisa_line_ref=ln['lisa_line_ref']).first()
            if exists is None:
                exists = PlanOrderLine.query.filter_by(
                    order_id=order.id,
                    article_code=ln.get('article_code'),
                    article_name=ln['article_name'],
                    qty=ln.get('qty')).first()
            if exists is not None:
                skipped += 1
                continue
            line = PlanOrderLine(
                order_id=order.id,
                lisa_line_ref=ln.get('lisa_line_ref'),
                article_code=ln.get('article_code'),
                article_name=ln['article_name'],
                product_kind=ln.get('product_kind'),
                product_type=ln.get('product_type'),
                qty=ln.get('qty') or 0,
                unit=ln.get('unit') or '',
                ship_date=ln.get('ship_date'),
                work_order=ln.get('work_order'),
                lot=ln.get('lot'),
                fulfilment='produce')
            db.session.add(line)
            created_lines += 1

    batch.status = 'applied'
    batch.applied_at = now_local()
    batch.result = _json.dumps({
        'created_orders': created_orders,
        'created_lines': created_lines,
        'skipped_lines': skipped}, ensure_ascii=False)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('planning_orders.order_import_preview',
                                batch_id=batch.id))
    log_audit('import_apply', 'plan_import_batch', batch.id,
              'orders=%d lines=%d skipped=%d' % (created_orders, created_lines, skipped))
    flash(_('Import finished') + ': %d / %d (%d)' %
          (created_orders, created_lines, skipped), 'success')
    return redirect(url_for('planning_orders.order_list'))


@bp.route('/planning/orders/import/<int:batch_id>/cancel', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def order_import_cancel(batch_id):
    batch = PlanImportBatch.query.get_or_404(batch_id)
    batch.status = 'cancelled'
    if safe_commit():
        log_audit('import_cancel', 'plan_import_batch', batch.id, batch.filename)
        flash(_('Deleted'), 'success')
    return redirect(url_for('planning_orders.order_import_form'))


# ─────────────── цех: «Начать / Готово» и авто-закрытие стадий ───────────────
#
# Вариант 1 (правило владельца 2026-11-29): планировщик должен ЗНАТЬ, что
# фасовка на одном станке закончена и продукция перешла на следующий. Раньше
# это жило только в голове оператора. Теперь:
#   - у стадии есть состояние «Bezig» (в работе);
#   - оператор на телефоне жмёт «Starten» на следующей стадии;
#   - система сама закрывает предыдущие стадии этой позиции — начало
#     следующей стадии физически означает, что предыдущая закончена.

# Порядок стадий в цепочке. pack_manual идёт ПАРАЛЛЕЛЬНО с process (тот же
# ранг) — поэтому при старте `pack` закрываются обе.
STAGE_RANK = {
    'process': 0,
    'pack_manual': 0,
    'pack': 1,
    'label': 2,
}


def _stage_rank(item):
    return STAGE_RANK.get(item.stage or 'process', 0)


@bp.route('/planning/floor')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def floor():
    """Экран для цеха (телефон/планшет): что сейчас делать по каждой позиции.

    Показывает стадии на сегодня и в ближайшие дни, с большими кнопками
    «Starten» / «Gereed». Планировщик видит тот же экран и понимает, где
    продукция реально находится.
    """
    today = now_local().date()
    horizon = safe_int(request.args.get('days')) or 3
    horizon = min(max(horizon, 1), 14)
    end = today + timedelta(days=horizon)

    # Показываем всю цепочку: и то, что уже сделано (серым), и то, что в
    # работе, и то, что впереди. Готовые стадии берём с вчерашнего дня —
    # старое в цеху не нужно.
    from sqlalchemy.orm import joinedload
    q = PlanProduction.query.options(
        joinedload(PlanProduction.machine),
        joinedload(PlanProduction.packaging_type),
        joinedload(PlanProduction.order_line).joinedload(PlanOrderLine.order),
    ).filter(
        PlanProduction.status.in_(['planned', 'in_progress', 'done']),
        PlanProduction.prod_date >= today - timedelta(days=1),
        PlanProduction.prod_date <= end)
    f_machine = safe_int(request.args.get('machine_id'))
    if f_machine:
        q = q.filter(PlanProduction.machine_id == f_machine)
    items = q.order_by(PlanProduction.prod_date.asc(),
                       PlanProduction.id.asc()).all()

    # группируем по позиции заказа — так видно всю цепочку
    groups = []
    by_line = {}
    for it in items:
        key = it.order_line_id or 0
        g = by_line.get(key)
        if g is None:
            g = {'line': it.order_line, 'stages': []}
            by_line[key] = g
            groups.append(g)
        g['stages'].append(it)
    for g in groups:
        g['stages'].sort(key=lambda s: (_stage_rank(s),
                                        s.prod_date or today, s.id))
        # какая стадия «текущая» — первая незакрытая
        g['current'] = next((s for s in g['stages']
                             if s.status in ('planned', 'in_progress')), None)

    machines = Machine.query.order_by(Machine.name).all()
    return render_template('planning_floor.html', groups=groups,
                           machines=machines, today=today, horizon=horizon,
                           f_machine=f_machine,
                           stage_labels=STAGE_LABELS,
                           rank=_stage_rank)


@bp.route('/planning/stage/<int:stage_id>/start', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def stage_start(stage_id):
    """Оператор начал стадию.

    Автоматически закрываем ВСЕ предыдущие стадии этой позиции заказа,
    которые ещё «planned»: раз следующая началась — предыдущая физически
    закончена (продукция перешла на новый станок).
    """
    item = PlanProduction.query.get_or_404(stage_id)
    oid = item.order_line.order_id if item.order_line else None
    auto_closed = []

    if item.order_line_id:
        for prev in PlanProduction.query.filter_by(
                order_line_id=item.order_line_id).all():
            if prev.id == item.id:
                continue
            if _stage_rank(prev) < _stage_rank(item) and prev.status == 'planned':
                prev.status = 'done'
                auto_closed.append(prev)

    item.status = 'in_progress'
    if safe_commit():
        log_audit('stage_start', 'plan_production', item.id,
                  item.article_name + (
                      ' | auto-closed: %s' % ', '.join(
                          '%s#%d' % (p.stage, p.id) for p in auto_closed)
                      if auto_closed else ''))
        flash(_('Started') + (': ' + _('auto-closed {} previous step(s)').format(
            len(auto_closed)) if auto_closed else ''), 'success')
    else:
        flash(_('Save failed'), 'error')
    return redirect(_floor_or_planning(oid))


@bp.route('/planning/stage/<int:stage_id>/finish', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def stage_finish(stage_id):
    """Стадия закончена — продукция готова перейти на следующий станок."""
    item = PlanProduction.query.get_or_404(stage_id)
    oid = item.order_line.order_id if item.order_line else None
    item.status = 'done'
    if safe_commit():
        log_audit('stage_finish', 'plan_production', item.id, item.article_name)
        flash(_('Done'), 'success')
    else:
        flash(_('Save failed'), 'error')
    return redirect(_floor_or_planning(oid))


@bp.route('/planning/stage/<int:stage_id>/reopen', methods=['POST'])
@login_required
@role_required('admin', 'director', 'planner')
def stage_reopen(stage_id):
    """Вернуть стадию в план (ошибочно закрыли / перенос)."""
    item = PlanProduction.query.get_or_404(stage_id)
    oid = item.order_line.order_id if item.order_line else None
    item.status = 'planned'
    if safe_commit():
        log_audit('stage_reopen', 'plan_production', item.id, item.article_name)
        flash(_('Reopened'), 'success')
    return redirect(_floor_or_planning(oid))


def _floor_or_planning(order_id):
    """Вернуться туда, откуда пришли: карточка заказа или экран цеха."""
    back = (request.form.get('back') or '').strip()
    if back == 'order' and order_id:
        return url_for('planning_orders.order_detail', order_id=order_id)
    return url_for('planning_orders.floor')


@bp.route('/planning/help')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def help_page():
    """Инструкция планировщика на трёх языках.

    Правило владельца 2026-11-29: «инструкцию на русском польском и
    нидерландском языках». Источник один — docs/PLANNER_MANUAL_<lang>.md,
    те же файлы, что и для печати. Язык выбирается параметром ?lang=
    (nl | ru | pl), по умолчанию нидерландский — рабочий язык компании.
    Интерфейс программы при этом остаётся нидерландским.
    """
    import os
    from blueprints.planning_md import md2html

    langs = {
        'nl': ('Nederlands', 'PLANNER_MANUAL_nl.md'),
        'ru': ('Русский', 'PLANNER_MANUAL_ru.md'),
        'pl': ('Polski', 'PLANNER_MANUAL_pl.md'),
    }
    lang = (request.args.get('lang') or 'nl').lower()
    if lang not in langs:
        lang = 'nl'
    label, fname = langs[lang]

    path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'docs', fname)
    try:
        with open(path, encoding='utf-8') as f:
            body = md2html(f.read())
    except Exception:
        body = '<p>%s</p>' % _('The manual could not be loaded.')

    return render_template('planning_help.html', body=body, lang=lang,
                           langs=langs, lang_label=label)


# ───────────────────── PLAN VS WERKELIJK (PLANNEN VS FEIT) ─────────────────────

def _compute_plan_vs_fact(date_from, date_to, machine_id=None):
    """Собрать отчёт «Plan vs Werkelijk» за период: выпуск, брак, списания, загрузка станков, заказы LISA."""
    from collections import defaultdict
    from sqlalchemy.orm import joinedload as _jl

    q = (PlanProduction.query
         .options(_jl(PlanProduction.machine))
         .filter(PlanProduction.prod_date >= date_from,
                 PlanProduction.prod_date <= date_to,
                 PlanProduction.status != 'cancelled'))
    if machine_id:
        q = q.filter(PlanProduction.machine_id == machine_id)
    stages = q.order_by(PlanProduction.prod_date.desc(), PlanProduction.id.desc()).all()

    tot_plan = 0.0
    tot_actual = 0.0
    tot_input = 0.0
    tot_defect = 0.0
    tot_writeoff = 0.0
    tot_return = 0.0
    tot_hours = 0.0
    done_cnt = 0
    planned_cnt = 0
    overdue_cnt = 0
    today = now_local().date()

    by_machine = defaultdict(lambda: {
        'name': '—', 'stages': 0, 'done': 0, 'plan_qty': 0.0, 'actual_qty': 0.0,
        'defect_qty': 0.0, 'writeoff_qty': 0.0, 'hours': 0.0, 'unit': 'kg',
    })
    by_stage = defaultdict(lambda: {'count': 0, 'done': 0, 'plan_qty': 0.0, 'actual_qty': 0.0, 'defect_qty': 0.0})
    by_day = defaultdict(lambda: {'plan_qty': 0.0, 'actual_qty': 0.0, 'defect_qty': 0.0, 'hours': 0.0})

    for s in stages:
        pq = float(s.qty or 0)
        aq = float(s.output_qty) if s.output_qty is not None else (pq if s.status == 'done' else 0.0)
        iq = float(s.input_qty or 0)
        dq = float(s.defect_qty or 0)
        wq = float(s.writeoff_qty or 0)
        rq = float(s.return_qty or 0)
        hr = float(s.hours or 0)

        tot_plan += pq
        tot_actual += aq
        tot_input += iq
        tot_defect += dq
        tot_writeoff += wq
        tot_return += rq
        tot_hours += hr

        if s.status == 'done':
            done_cnt += 1
        else:
            planned_cnt += 1
            if s.prod_date and s.prod_date < today:
                overdue_cnt += 1

        mkey = s.machine_id or 0
        mname = s.machine.name if s.machine else (s.machine_name or 'Handmatig / Geen machine')
        by_machine[mkey]['name'] = mname
        by_machine[mkey]['stages'] += 1
        if s.status == 'done':
            by_machine[mkey]['done'] += 1
        by_machine[mkey]['plan_qty'] += pq
        by_machine[mkey]['actual_qty'] += aq
        by_machine[mkey]['defect_qty'] += dq
        by_machine[mkey]['writeoff_qty'] += wq
        by_machine[mkey]['hours'] += hr
        if s.unit:
            by_machine[mkey]['unit'] = s.unit

        sk = s.stage or 'process'
        by_stage[sk]['count'] += 1
        if s.status == 'done':
            by_stage[sk]['done'] += 1
        by_stage[sk]['plan_qty'] += pq
        by_stage[sk]['actual_qty'] += aq
        by_stage[sk]['defect_qty'] += dq

        if s.prod_date:
            dk = s.prod_date
            by_day[dk]['plan_qty'] += pq
            by_day[dk]['actual_qty'] += aq
            by_day[dk]['defect_qty'] += dq
            by_day[dk]['hours'] += hr

    # Заказы клиентов (LISA / PlanOrder) за тот же период
    order_lines = (PlanOrderLine.query
                   .options(_jl(PlanOrderLine.order), _jl(PlanOrderLine.packagings))
                   .filter(PlanOrderLine.ship_date >= date_from,
                           PlanOrderLine.ship_date <= date_to)
                   .order_by(PlanOrderLine.ship_date.asc()).all())
    lisa_total = len(order_lines)
    lisa_stock = sum(1 for l in order_lines if l.fulfilment == 'stock')
    lisa_produce = sum(1 for l in order_lines if l.fulfilment == 'produce')
    lisa_qty = sum(float(l.qty or 0) for l in order_lines)
    lisa_orders_ids = {l.order_id for l in order_lines}
    shipments_map = {}
    if order_lines:
        lids = [l.id for l in order_lines]
        for sh in PlanShipment.query.filter(PlanShipment.order_line_id.in_(lids)).all():
            shipments_map[sh.order_line_id] = shipments_map.get(sh.order_line_id, 0.0) + float(sh.qty or 0)
    lisa_shipped = sum(shipments_map.values())
    lisa_overdue = sum(1 for l in order_lines if l.ship_date and l.ship_date < today and float(shipments_map.get(l.id, 0)) < float(l.qty or 0))

    # Загрузка станков (часы vs доступная мощность 16ч/день × рабочие дни)
    workdays = max(1, sum(1 for i in range((date_to - date_from).days + 1)
                         if (date_from + timedelta(days=i)).weekday() < 5))
    avail_h_per_machine = float(workdays * 16.0)

    machine_rows = []
    for mid, d in by_machine.items():
        pq = round(d['plan_qty'], 1)
        aq = round(d['actual_qty'], 1)
        dq = round(d['defect_qty'], 1)
        wq = round(d['writeoff_qty'], 1)
        diff_q = round(aq - pq, 1)
        exec_pct = round((aq / pq) * 100.0, 1) if pq > 0 else (100.0 if aq > 0 else 0.0)
        def_pct = round((dq / (aq + dq)) * 100.0, 1) if (aq + dq) > 0 else 0.0
        load_pct = round((d['hours'] / avail_h_per_machine) * 100.0, 1) if (mid and avail_h_per_machine > 0) else None
        machine_rows.append({
            'machine_id': mid, 'name': d['name'], 'stages': d['stages'], 'done': d['done'],
            'plan_qty': pq, 'actual_qty': aq, 'diff_qty': diff_q,
            'defect_qty': dq, 'defect_pct': def_pct, 'writeoff_qty': wq,
            'hours': round(d['hours'], 1), 'load_pct': load_pct, 'unit': d['unit'],
            'exec_pct': exec_pct,
        })
    machine_rows.sort(key=lambda x: (-x['plan_qty'], -x['hours']))

    stage_rows = []
    for sk, d in by_stage.items():
        stage_rows.append({
            'stage': sk, 'label': STAGE_LABELS.get(sk, sk),
            'count': d['count'], 'done': d['done'],
            'plan_qty': round(d['plan_qty'], 1), 'actual_qty': round(d['actual_qty'], 1),
            'defect_qty': round(d['defect_qty'], 1),
        })

    day_rows = [{'date': k, 'plan_qty': round(v['plan_qty'], 1), 'actual_qty': round(v['actual_qty'], 1),
                 'defect_qty': round(v['defect_qty'], 1), 'hours': round(v['hours'], 1)}
                for k, v in sorted(by_day.items(), reverse=True)]

    exec_total_pct = round((tot_actual / tot_plan) * 100.0, 1) if tot_plan > 0 else 0.0
    defect_total_pct = round((tot_defect / (tot_actual + tot_defect)) * 100.0, 1) if (tot_actual + tot_defect) > 0 else 0.0

    return {
        'date_from': date_from, 'date_to': date_to, 'machine_id': machine_id,
        'stages': stages[:200], 'machine_rows': machine_rows, 'stage_rows': stage_rows, 'day_rows': day_rows[:31],
        'workdays': workdays, 'avail_h_per_machine': avail_h_per_machine,
        'totals': {
            'stages_total': len(stages), 'done_cnt': done_cnt, 'planned_cnt': planned_cnt, 'overdue_cnt': overdue_cnt,
            'plan_qty': round(tot_plan, 1), 'actual_qty': round(tot_actual, 1),
            'diff_qty': round(tot_actual - tot_plan, 1), 'exec_pct': exec_total_pct,
            'input_qty': round(tot_input, 1), 'defect_qty': round(tot_defect, 1),
            'defect_pct': defect_total_pct, 'writeoff_qty': round(tot_writeoff, 1),
            'return_qty': round(tot_return, 1), 'hours': round(tot_hours, 1),
        },
        'lisa': {
            'orders_count': len(lisa_orders_ids), 'lines_count': lisa_total,
            'stock_lines': lisa_stock, 'produce_lines': lisa_produce,
            'total_qty': round(lisa_qty, 1), 'shipped_qty': round(lisa_shipped, 1),
            'overdue_lines': lisa_overdue,
        },
    }


@bp.route('/planning/plan-vs-fact')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def plan_vs_fact():
    """Отчёт «План vs Факт» для планировщика (выпуск, брак, списания, загрузка станков, заказы LISA)."""
    today = now_local().date()
    preset = (request.args.get('preset') or '30d').strip()
    if request.args.get('date_from') and request.args.get('date_to'):
        d_from = safe_date(request.args.get('date_from'))
        d_to = safe_date(request.args.get('date_to'))
        if hasattr(d_from, 'date'): d_from = d_from.date()
        if hasattr(d_to, 'date'): d_to = d_to.date()
    elif preset == '7d':
        d_from, d_to = today - timedelta(days=7), today
    elif preset == 'month':
        d_from, d_to = today.replace(day=1), today
    elif preset == '90d':
        d_from, d_to = today - timedelta(days=90), today
    else:
        preset = '30d'
        d_from, d_to = today - timedelta(days=30), today

    machine_id = safe_int(request.args.get('machine_id')) or None
    data = _compute_plan_vs_fact(d_from, d_to, machine_id=machine_id)
    machines = Machine.query.order_by(Machine.name).all()
    return render_template('plan_vs_fact.html', **data, machines=machines, preset=preset, today=today)


@bp.route('/planning/plan-vs-fact/export.xlsx')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def plan_vs_fact_xlsx():
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    today = now_local().date()
    _df = safe_date(request.args.get('date_from')) or (today - timedelta(days=30))
    _dt = safe_date(request.args.get('date_to')) or today
    d_from = _df.date() if hasattr(_df, 'date') else _df
    d_to = _dt.date() if hasattr(_dt, 'date') else _dt
    machine_id = safe_int(request.args.get('machine_id')) or None
    data = _compute_plan_vs_fact(d_from, d_to, machine_id=machine_id)
    tot = data['totals']

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Plan vs Werkelijk'
    ws.append([f'Plan vs Werkelijk ({d_from.strftime("%d-%m-%d")} t/m {d_to.strftime("%d-%m-%d")})'])
    ws['A1'].font = Font(bold=True, size=13)
    ws.append(['Gepland (kg)', tot['plan_qty'], 'Werkelijk (kg)', tot['actual_qty'], 'Uitvoering %', tot['exec_pct'],
               'Branche (kg)', tot['defect_qty'], 'Branche %', tot['defect_pct'], 'Afgeschreven', tot['writeoff_qty'], 'Uren', tot['hours']])
    ws.append([])
    hdr = ['Machine', 'Taken', 'Afgerond', 'Plan (kg/st)', 'Werkelijk (kg/st)', 'Verschil', 'Uitvoering %', 'Branche', 'Branche %', 'Afgeschreven', 'Uren', 'Belasting %']
    ws.append(hdr)
    hdr_fill = PatternFill('solid', fgColor='1A1A2E')
    hdr_font = Font(bold=True, color='FFFFFF')
    for c in ws[4]:
        c.fill = hdr_fill; c.font = hdr_font
    for r in data['machine_rows']:
        ws.append([r['name'], r['stages'], r['done'], r['plan_qty'], r['actual_qty'], r['diff_qty'],
                   r['exec_pct'], r['defect_qty'], r['defect_pct'], r['writeoff_qty'], r['hours'],
                   r['load_pct'] if r['load_pct'] is not None else '—'])
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(36, max(11, max(len(str(c.value or '')) for c in col) + 3))

    ws2 = wb.create_sheet('Dagtotaal')
    ws2.append(['Datum', 'Plan (kg)', 'Werkelijk (kg)', 'Branche (kg)', 'Machine-uren'])
    for c in ws2[1]:
        c.fill = hdr_fill; c.font = hdr_font
    for r in data['day_rows']:
        ws2.append([r['date'].strftime('%d-%m-%Y'), r['plan_qty'], r['actual_qty'], r['defect_qty'], r['hours']])
    for col in ws2.columns:
        ws2.column_dimensions[col[0].column_letter].width = 16

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f'plan_vs_werkelijk_{d_from.strftime("%Y%m%d")}_{d_to.strftime("%Y%m%d")}.xlsx'
    return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name=fname)


@bp.route('/planning/plan-vs-fact/export.pdf')
@login_required
@role_required('admin', 'director', 'planner', 'technician')
def plan_vs_fact_pdf():
    import io
    from utils import ensure_fpdf, find_pdf_font
    today = now_local().date()
    _df = safe_date(request.args.get('date_from')) or (today - timedelta(days=30))
    _dt = safe_date(request.args.get('date_to')) or today
    d_from = _df.date() if hasattr(_df, 'date') else _df
    d_to = _dt.date() if hasattr(_dt, 'date') else _dt
    machine_id = safe_int(request.args.get('machine_id')) or None
    data = _compute_plan_vs_fact(d_from, d_to, machine_id=machine_id)
    tot = data['totals']
    lisa = data['lisa']

    FPDF = ensure_fpdf().FPDF
    font_path = find_pdf_font()
    uni = bool(font_path)
    def t(s):
        s = '' if s is None else str(s).replace('—', '-').replace('–', '-')
        return s if uni else s.encode('latin-1', 'replace').decode('latin-1')

    pdf = FPDF(orientation='L', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=12)
    fn = 'AppFont' if uni else 'Helvetica'
    if uni:
        try:
            pdf.add_font('AppFont', '', font_path)
            pdf.add_font('AppFont', 'B', font_path)
        except Exception:
            uni = False; fn = 'Helvetica'
    pdf.add_page()
    pdf.set_font(fn, 'B', 15)
    pdf.cell(0, 8, t(f'PLAN VS WERKELIJK - Productierapport ({d_from.strftime("%d-%m-%Y")} t/m {d_to.strftime("%d-%m-%Y")})'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 9)
    pdf.cell(0, 5, t(
        f"Plan: {tot['plan_qty']} kg | Werkelijk: {tot['actual_qty']} kg ({tot['exec_pct']}%) | "
        f"Branche: {tot['defect_qty']} kg ({tot['defect_pct']}%) | Afgeschreven: {tot['writeoff_qty']} kg | "
        f"Machine-uren: {tot['hours']}u | LISA orders: {lisa['orders_count']} ({lisa['lines_count']} regels)"
    ), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    cols = [('Machine', 54), ('Taken', 16), ('Gereed', 18), ('Plan', 22), ('Werkelijk', 24),
            ('Verschil', 22), ('Uitv.%', 18), ('Branche', 20), ('Br.%', 16), ('Afgeschr.', 22), ('Uren', 20), ('Belast.%', 22)]
    pdf.set_font(fn, 'B', 8)
    pdf.set_fill_color(26, 26, 46); pdf.set_text_color(255)
    for title, w in cols:
        pdf.cell(w, 7, t(title), border=1, fill=True)
    pdf.ln()
    pdf.set_text_color(30); pdf.set_font(fn, '', 8)
    for r in data['machine_rows'][:35]:
        pdf.cell(54, 6, t(r['name'][:28]), border=1)
        pdf.cell(16, 6, t(r['stages']), border=1)
        pdf.cell(18, 6, t(r['done']), border=1)
        pdf.cell(22, 6, t(r['plan_qty']), border=1)
        pdf.cell(24, 6, t(r['actual_qty']), border=1)
        pdf.cell(22, 6, t(r['diff_qty']), border=1)
        pdf.cell(18, 6, t(f"{r['exec_pct']}%"), border=1)
        pdf.cell(20, 6, t(r['defect_qty']), border=1)
        pdf.cell(16, 6, t(f"{r['defect_pct']}%"), border=1)
        pdf.cell(22, 6, t(r['writeoff_qty']), border=1)
        pdf.cell(20, 6, t(f"{r['hours']}u"), border=1)
        pdf.cell(22, 6, t(f"{r['load_pct']}%" if r['load_pct'] is not None else '-'), border=1)
        pdf.ln()

    raw = bytes(pdf.output())
    fname = f'plan_vs_werkelijk_{d_from.strftime("%Y%m%d")}_{d_to.strftime("%Y%m%d")}.pdf'
    return send_file(io.BytesIO(raw), mimetype='application/pdf', download_name=fname)
