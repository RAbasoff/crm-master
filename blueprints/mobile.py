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

from models import (db, FaultReport, Machine, User, VoorraadItem)
from utils import add_work_report, create_notification, log_audit, resolve_user_id, safe_commit, safe_int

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

        fault = FaultReport(
            title=title, description=description,
            machine_id=machine_id or None,
            priority=priority,
            status='open',
            reporter_id=uid
        )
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
        techs = User.query.filter_by(role='technician', is_active_user=True).all()
        create_notifications([{
            'user_id': tech.id, 'title': 'New fault report',
            'message': f"{_('Machine')}: {target} - {title} ({_('Reporter')}: {who})",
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

        flash(_('Fault reported'), 'success')
        return redirect(url_for('mobile.mobile_dashboard'))

    from security import filter_machines_for_user
    machines = filter_machines_for_user(Machine.query).order_by(Machine.name).all()
    return render_template('mobile_fault_form.html', machines=machines)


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
