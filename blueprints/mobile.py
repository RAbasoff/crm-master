"""
mobile blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, FaultReport, FaultReason, Machine, User, VoorraadItem, now_local)
from utils import (add_work_report, create_notification, log_audit, resolve_user_id,
                   safe_commit, safe_int, detect_repeat_fault, list_fault_reasons, not_deleted)

bp = Blueprint('mobile', __name__)

@bp.route('/mobile')
@login_required
def mobile_dashboard():
    """Lightweight mobile dashboard for workers."""
    from sqlalchemy.orm import joinedload
    from sqlalchemy import or_
    uid = resolve_user_id()
    if uid is not None:
        my_faults = (FaultReport.query
                     .options(joinedload(FaultReport.machine))
                     .filter(
                         or_(FaultReport.technician_id == uid,
                             FaultReport.reporter_id == uid,
                             FaultReport.assigned_technicians.any(User.id == uid)),
                         or_(FaultReport.status.is_(None), FaultReport.status.notin_(('closed', 'rejected')))
                     ).order_by(FaultReport.created_at.desc()).limit(10).all())
    else:
        my_faults = []

    my_twos = []
    try:
        from app import _get_user_two_plan
        my_twos = _get_user_two_plan(current_user, limit=10)
    except Exception:
        my_twos = []

    my_machines = current_user.assigned_machines[:12] if getattr(current_user, 'assigned_machines', None) else []

    active_faults, critical_faults = db.session.query(
        db.func.count(FaultReport.id),
        db.func.coalesce(db.func.sum(db.case((FaultReport.priority == 'critical', 1), else_=0)), 0),
    ).filter(or_(FaultReport.status.is_(None), FaultReport.status.notin_(('closed', 'rejected')))).one()
    low_stock = VoorraadItem.query.filter(VoorraadItem.minimum > 0, VoorraadItem.hoeveelheid <= VoorraadItem.minimum).count()

    return render_template('mobile_dashboard.html',
        my_faults=my_faults,
        my_twos=my_twos,
        my_machines=my_machines,
        active_faults=int(active_faults or 0),
        critical_faults=int(critical_faults or 0),
        low_stock=low_stock)


@bp.route('/mobile/fault', methods=['GET', 'POST'])
@login_required
def mobile_fault_new():
    """Quick fault report from mobile — minimal form."""
    uid = resolve_user_id()
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        description = (request.form.get('description') or '').strip()
        machine_id = safe_int(request.form.get('machine_id'))
        priority = request.form.get('priority', 'normal')
        if priority not in ('low', 'normal', 'high', 'critical'):
            priority = 'normal'

        if not title or not description:
            flash(_('Title and description required'), 'error')
            return redirect(url_for('mobile.mobile_fault_new'))

        reason_id = safe_int(request.form.get('reason_id')) or None
        if reason_id and not db.session.get(FaultReason, reason_id):
            reason_id = None
        fault = FaultReport(
            title=title, description=description,
            machine_id=machine_id or None,
            priority=priority,
            status='open',
            reporter_id=uid,
            reason_id=reason_id,
        )
        if fault.machine_id:
            _prev = detect_repeat_fault(fault.machine_id, fault.created_at)
            if _prev:
                fault.is_repeat = True
                fault.parent_fault_id = _prev.id
        rname = (request.form.get('reporter_name') or '').strip()
        if rname:
            fault.reporter_name = rname[:200]
        db.session.add(fault)
        if not safe_commit():
            flash(_('Error saving fault report. Please try again.'), 'error')
            return redirect(url_for('mobile.mobile_fault_new'))

        target = fault.target_name
        who = fault.reporter_label
        log_audit('create', 'fault_report', fault.id, f'Mobiel: {title} - {target} (melder: {who})')
        add_work_report(f'⚠️ Nieuwe storing (mob.): {title} - {target} (prioriteit: {priority}, melder: {who})')

        from logs import create_notifications
        _rtag = ' [HERHALING <14d!]' if fault.is_repeat else ''
        techs = User.query.filter_by(role='technician', is_active_user=True).all()
        create_notifications([{
            'user_id': tech.id, 'title': 'Herhaalde storing!' if fault.is_repeat else 'New fault report',
            'message': f"{_('Machine')}: {target} - {title}{_rtag} ({_('Reporter')}: {who})",
            'type': 'fault',
            'link': url_for('faults.fault_detail', fault_id=fault.id)
        } for tech in techs if tech.id != fault.reporter_id])
        try:
            from blueprints.faults import _notify_reporter_status, _notify_director_status
            _notify_reporter_status(fault, 'created')
            _notify_director_status(fault, 'created')
        except Exception:
            pass

        try:
            from blueprints.two import auto_two_for_fault
            if auto_two_for_fault(fault) is not None:
                safe_commit()
        except Exception:
            pass

        if fault.is_repeat:
            flash(_('Fault reported (repeat fault within 14 days!)'), 'warning')
        else:
            flash(_('Fault reported'), 'success')
        return redirect(url_for('mobile.mobile_dashboard'))

    from security import filter_machines_for_user
    machines = filter_machines_for_user(Machine.query).order_by(Machine.name).all()
    preselected_machine_id = safe_int(request.args.get('machine_id') or request.args.get('machine'))
    fault_reasons = list_fault_reasons()
    return render_template('mobile_fault_form.html', machines=machines,
                           preselected_machine_id=preselected_machine_id,
                           fault_reasons=fault_reasons)


@bp.route('/mobile/qr/<int:machine_id>')
@login_required
def machine_qr_page(machine_id):
    """Machine info page via QR code scan (с проверкой видимости)."""
    from sqlalchemy.orm import joinedload
    from security import machine_visible_for_user
    m = db.get_or_404(Machine, machine_id)
    if not machine_visible_for_user(m):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('mobile.mobile_dashboard'))
    faults = (FaultReport.query
              .options(joinedload(FaultReport.reporter))
              .filter(FaultReport.machine_id == m.id,
                      db.or_(FaultReport.status.is_(None), FaultReport.status.notin_(('closed', 'rejected'))))
              .order_by(FaultReport.created_at.desc()).limit(5).all())
    return render_template('machine_qr.html', machine=m, faults=faults)


@bp.route('/mobile/scan-machine')
@login_required
def mobile_scan_machine():
    """Быстрая поломка по QR/штрих-коду станка с телефона для цеха (2 касания)."""
    from security import filter_machines_for_user
    machines = filter_machines_for_user(Machine.query).order_by(Machine.name).all()
    return render_template('mobile_scan_machine.html', machines=machines)


@bp.route('/mobile/maintenance')
@login_required
def mobile_maintenance_list():
    """Мобильный чек-лист ТО: список открытых и ближайших ТО."""
    from sqlalchemy.orm import joinedload
    from models import MaintenancePlan
    today = now_local().date()
    plans = (MaintenancePlan.query
             .options(joinedload(MaintenancePlan.machine),
                      joinedload(MaintenancePlan.mule),
                      joinedload(MaintenancePlan.equipment))
             .filter(MaintenancePlan.status.in_(('planned', 'in_progress')))
             .order_by(MaintenancePlan.planned_start.asc())
             .limit(40).all())
    recent_done = (MaintenancePlan.query
                   .options(joinedload(MaintenancePlan.machine))
                   .filter(MaintenancePlan.status == 'done')
                   .order_by(MaintenancePlan.actual_end.desc(), MaintenancePlan.planned_start.desc())
                   .limit(10).all())
    return render_template('mobile_maintenance.html', plans=plans, recent_done=recent_done, today=today)


@bp.route('/mobile/maintenance/<int:plan_id>')
@login_required
def mobile_maintenance_detail(plan_id):
    """Мобильная карточка выполнения ТО с чек-листом и фото."""
    from models import MaintenancePlan, MachineTOChecklist
    plan = db.get_or_404(MaintenancePlan, plan_id)
    checklist = []
    if plan.machine_id:
        rows = (MachineTOChecklist.query
                .filter_by(machine_id=plan.machine_id, is_active=True)
                .order_by(MachineTOChecklist.sort_order, MachineTOChecklist.id).all())
        checklist = [r.text for r in rows]
    if not checklist:
        checklist = [
            'Visuele inspectie van de machine / apparatuur',
            'Smering en olie/peil gecontroleerd',
            'Lekkages (lucht, water, gas) gecontroleerd',
            'Reiniging en hygiëne gecontroleerd',
            'Beveiliging en noodstop getest',
        ]
    wh_items = VoorraadItem.query.filter(not_deleted(VoorraadItem)).order_by(VoorraadItem.naam).limit(200).all()
    return render_template('mobile_maintenance_detail.html', plan=plan, checklist=checklist, warehouse_items=wh_items)


@bp.route('/mobile/maintenance/<int:plan_id>/complete', methods=['POST'])
@login_required
def mobile_maintenance_complete(plan_id):
    """Завершить ТО с телефона: отметить чек-лист, загрузить фото, списать запчасти."""
    from models import MaintenancePlan, MaintenancePhoto, MaintenanceRecord
    from utils import save_uploaded_file, safe_float
    plan = db.get_or_404(MaintenancePlan, plan_id)
    uid = resolve_user_id()
    today = now_local().date()
    checked = request.form.getlist('checked_items')
    report_txt = (request.form.get('report') or '').strip()
    hrs = safe_float(request.form.get('hours'), 1.0) or 1.0
    parts_text = (request.form.get('parts_text') or '').strip()

    lines = []
    if checked:
        lines.append('Afgevinkt: ' + '; '.join(checked))
    if report_txt:
        lines.append(report_txt)
    full_report = '\n'.join(lines)

    plan.status = 'done'
    plan.actual_start = plan.actual_start or today
    plan.actual_end = today
    plan.report = full_report
    if parts_text:
        plan.parts_used = parts_text
    if hrs:
        try:
            plan.cost = float(plan.cost or 0)
        except Exception:
            pass

    # Сквозное списание запчасти со склада, если выбрана
    wh_id = safe_int(request.form.get('warehouse_item_id'))
    wh_qty = safe_float(request.form.get('warehouse_qty'), 1) or 1
    if wh_id and wh_qty > 0:
        from utils import auto_deduct_parts_and_reorder
        res = auto_deduct_parts_and_reorder(
            [{'part_id': wh_id, 'quantity': wh_qty}],
            machine_id=plan.machine_id,
            requester_id=uid,
            source='manual',
            ref_label=f'TO: {(plan.title or "")[:40]}',
            auto_reorder=True,
            commit=False,
        )
        if res['deducted']:
            names = ', '.join(f"{d['name']} ×{d['qty']:g}" for d in res['deducted'])
            plan.parts_used = (f"{plan.parts_used}\n" if plan.parts_used else '') + names
        if res['auto_requests']:
            flash(f"🛒 Automatische bestelaanvraag aangemaakt: {', '.join(a['part_name'] for a in res['auto_requests'])}", 'warning')

    # Фото → MaintenancePhoto (если есть maintenance_id через MaintenanceRecord или сохраняем рядом с MaintenanceRecord)
    mr = None
    if plan.machine_id:
        mr = MaintenanceRecord(
            machine_id=plan.machine_id,
            maintenance_type=plan.maintenance_type or 'preventive',
            description=f"{plan.title}\n{full_report}".strip(),
            performed_by=uid,
            date_performed=now_local(),
            parts_used=plan.parts_used or '',
            notes=f'Mobiel TO #{plan.id}',
        )
        db.session.add(mr)
        db.session.flush()

    if 'photos' in request.files and mr:
        for ph in request.files.getlist('photos'):
            if ph and ph.filename:
                fn = save_uploaded_file(ph, prefix=f'to_mobile_{plan.id}_')
                if fn:
                    db.session.add(MaintenancePhoto(maintenance_id=mr.id, filename=fn, description='Mobiel onderhoud'))

    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('mobile.mobile_maintenance_detail', plan_id=plan.id))
    log_audit('complete', 'maintenance_plan', plan.id, f'Mobiel afgerond: {plan.title}')
    flash('✅ Onderhoud (TO) opgeslagen en afgerond!', 'success')
    return redirect(url_for('mobile.mobile_maintenance_list'))
