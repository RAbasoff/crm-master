"""
purchase blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, FaultReport, Machine, PurchaseRequest, User, now_local)
from utils import resolve_user_id
from utils import add_work_report, create_notification, safe_int, log_audit, role_required, safe_commit, safe_float
from security import director_only

bp = Blueprint('purchase', __name__)

@bp.route('/purchase-requests')
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_requests_list():
    from sqlalchemy.orm import joinedload
    q = PurchaseRequest.query.options(joinedload(PurchaseRequest.machine), joinedload(PurchaseRequest.requester))
    if current_user.has_role('admin', 'director'):
        requests = q.order_by(PurchaseRequest.created_at.desc()).limit(200).all()
    else:
        requests = q.filter_by(requester_id=resolve_user_id()).order_by(PurchaseRequest.created_at.desc()).limit(200).all()
    return render_template('purchase_requests.html', requests=requests)


@bp.route('/purchase-requests/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_new():
    if request.method == 'POST':
        machine_id = safe_int(request.form.get('machine_id'))
        if not machine_id:
            flash(_('Invalid machine'), 'error')
            return redirect(url_for('purchase.purchase_request_new'))
        fid = safe_int(request.form.get('fault_id')) or None
        pr = PurchaseRequest(
            fault_id=fid,
            machine_id=machine_id,
            requester_id=resolve_user_id(),
            machine_serial=request.form.get('machine_serial', ''),
            fault_number=request.form.get('fault_number', ''),
            fault_description=request.form.get('fault_description', ''),
            part_name=(request.form.get('part_name') or '').strip() or 'Part',
            part_catalog=request.form.get('part_catalog', ''),
            quantity=safe_float(request.form.get('quantity'), 1),
            unit=request.form.get('unit', 'st'),
            urgency=request.form.get('urgency', 'normal'),
            reason=request.form.get('reason', '')
        )
        db.session.add(pr)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('purchase.purchase_request_new'))
        
        log_audit('create', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} - {pr.machine.name} (urgentie: {pr.urgency}, aanvrager: {pr.requester.name if pr.requester else "?"})')
        add_work_report(f'🛒 Nieuwe aanvraag: {pr.part_name} x{pr.quantity} - {pr.machine.name} (urgentie: {pr.urgency}, aanvrager: {pr.requester.name if pr.requester else "?"})')

        from logs import create_notifications
        admins = User.query.filter(User.role.in_(['admin', 'director']), User.is_active_user == True).all()
        create_notifications([{
            'user_id': admin.id, 'title': 'New purchase request',
            'message': f"{pr.part_name} x{pr.quantity} — {pr.machine.name} ({_('Requester')}: {pr.requester.name if pr.requester else '?'})",
            'type': 'fault',
            'link': url_for('purchase.purchase_request_detail', request_id=pr.id)
        } for admin in admins])
        
        flash(_('Purchase request created'), 'success')
        return redirect(url_for('purchase.purchase_requests_list'))
    
    if current_user.has_role('admin', 'director', 'technician'):
        machines = Machine.query.order_by(Machine.name).all()
    else:
        machines = current_user.assigned_machines
    uid = resolve_user_id()
    faults = FaultReport.query.filter(
        (FaultReport.reporter_id == uid) | (FaultReport.technician_id == uid)
    ).order_by(FaultReport.created_at.desc()).limit(20).all() if uid is not None else []
    return render_template('purchase_request_form.html', machines=machines, faults=faults)


@bp.route('/purchase-requests/<int:request_id>')
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_detail(request_id):
    pr = PurchaseRequest.query.get_or_404(request_id)
    return render_template('purchase_request_detail.html', pr=pr)


@bp.route('/purchase-requests/<int:request_id>/approve', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_approve(request_id):
    pr = PurchaseRequest.query.get_or_404(request_id)
    pr.status = 'approved'
    pr.reviewed_at = now_local()
    pr.reviewer_id = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))
    
    log_audit('approve', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} — {pr.machine.name}')
    add_work_report(f'✅ Aanvraag goedgekeurd: {pr.part_name} x{pr.quantity} - {pr.machine.name}')
    
    create_notification(pr.requester_id, 'Purchase request approved',
        f"{pr.part_name} x{pr.quantity} — {pr.machine.name}",
        'info',
        url_for('purchase.purchase_request_detail', request_id=pr.id)
    )
    
    flash(_('Purchase request approved'), 'success')
    return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))


@bp.route('/purchase-requests/<int:request_id>/reject', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_reject(request_id):
    pr = PurchaseRequest.query.get_or_404(request_id)
    pr.status = 'rejected'
    pr.reviewed_at = now_local()
    pr.reviewer_id = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))
    
    log_audit('reject', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} — {pr.machine.name}')
    add_work_report(f'❌ Aanvraag geweigerd: {pr.part_name} x{pr.quantity} - {pr.machine.name}')
    
    create_notification(pr.requester_id, 'Purchase request rejected',
        f"{pr.part_name} x{pr.quantity} — {pr.machine.name}",
        'warning',
        url_for('purchase.purchase_request_detail', request_id=pr.id)
    )
    
    flash(_('Purchase request rejected'), 'error')
    return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))
