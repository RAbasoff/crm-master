"""
purchase blueprint — bestelaanvragen (handmatig, uit storing/TWO, en automatisch bij lage voorraad)
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
from sqlalchemy.orm import joinedload
import os, io, json

from models import (db, FaultReport, Machine, PurchaseRequest, User, VoorraadItem, now_local)
from utils import (resolve_user_id, add_work_report, create_notification,
                   safe_int, log_audit, role_required, safe_commit, safe_float, not_deleted)
from security import director_only

bp = Blueprint('purchase', __name__)


def _pr_target_label(pr):
    if pr.machine:
        return pr.machine.name
    if pr.fault and pr.fault.equipment:
        return pr.fault.equipment.name
    if pr.warehouse_item:
        return pr.warehouse_item.naam
    return 'Algemeen magazijn'


@bp.route('/purchase-requests')
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_requests_list():
    status_f = (request.args.get('status') or '').strip().lower()
    source_f = (request.args.get('source') or '').strip().lower()
    q = PurchaseRequest.query.options(
        joinedload(PurchaseRequest.machine),
        joinedload(PurchaseRequest.fault).joinedload(FaultReport.equipment),
        joinedload(PurchaseRequest.warehouse_item),
        joinedload(PurchaseRequest.requester),
    )
    if not current_user.has_role('admin', 'director'):
        q = q.filter_by(requester_id=resolve_user_id())
    if status_f and status_f != 'all':
        q = q.filter(PurchaseRequest.status == status_f)
    if source_f and source_f != 'all':
        q = q.filter(PurchaseRequest.source == source_f)
    requests = q.order_by(PurchaseRequest.created_at.desc()).limit(250).all()

    # Счётчики для шапки
    counts = {
        'total': PurchaseRequest.query.count(),
        'pending': PurchaseRequest.query.filter_by(status='pending').count(),
        'approved': PurchaseRequest.query.filter_by(status='approved').count(),
        'auto_low': PurchaseRequest.query.filter_by(source='auto_low_stock', status='pending').count(),
    }
    low_stock_count = VoorraadItem.query.filter(
        not_deleted(VoorraadItem), VoorraadItem.minimum > 0, VoorraadItem.hoeveelheid <= VoorraadItem.minimum
    ).count()
    return render_template('purchase_requests.html', requests=requests,
                           status_f=status_f, source_f=source_f,
                           counts=counts, low_stock_count=low_stock_count)


@bp.route('/purchase-requests/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only('tim')
def purchase_request_new():
    if request.method == 'POST':
        machine_id = safe_int(request.form.get('machine_id')) or None
        item_id = safe_int(request.form.get('warehouse_item_id')) or None
        part_name = (request.form.get('part_name') or request.form.get('part_name_manual') or '').strip()
        part_catalog = (request.form.get('part_catalog') or request.form.get('part_catalog_manual') or '').strip()
        wi = db.session.get(VoorraadItem, item_id) if item_id else None
        if wi:
            part_name = part_name or wi.naam
            part_catalog = part_catalog or (wi.supplier_part_number or '')
        if not part_name:
            flash(_('Part name is required'), 'error')
            return redirect(url_for('purchase.purchase_request_new'))
        fid = safe_int(request.form.get('fault_id')) or None
        src = (request.form.get('source') or 'manual').strip()
        if src not in ('manual', 'auto_low_stock', 'from_fault', 'from_two'):
            src = 'from_fault' if fid else 'manual'
        uid = resolve_user_id()
        if uid is None:
            adm = User.query.filter_by(role='admin', is_active_user=True).first()
            uid = adm.id if adm else 1
        m = db.session.get(Machine, machine_id) if machine_id else None
        pr = PurchaseRequest(
            fault_id=fid,
            machine_id=machine_id,
            warehouse_item_id=wi.id if wi else None,
            requester_id=uid,
            machine_serial=(request.form.get('machine_serial') or (m.serial_number if m else '') or ''),
            fault_number=request.form.get('fault_number', ''),
            fault_description=request.form.get('fault_description', ''),
            part_name=part_name[:200],
            part_catalog=part_catalog[:100],
            quantity=max(0.1, safe_float(request.form.get('quantity'), 1) or 1),
            unit=(request.form.get('unit') or (wi.eenheid if wi else 'st') or 'st')[:20],
            urgency=request.form.get('urgency', 'normal'),
            reason=request.form.get('reason', ''),
            source=src,
        )
        db.session.add(pr)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('purchase.purchase_request_new'))

        target = _pr_target_label(pr)
        req_name = pr.requester.name if pr.requester else '?'
        log_audit('create', 'purchase_request', pr.id,
                  f'{pr.part_name} x{pr.quantity} - {target} (urgentie: {pr.urgency}, aanvrager: {req_name})')
        add_work_report(f'🛒 Nieuwe aanvraag: {pr.part_name} x{pr.quantity} - {target} (urgentie: {pr.urgency}, aanvrager: {req_name})')

        from logs import create_notifications
        admins = User.query.filter(User.role.in_(('admin', 'director')), User.is_active_user == True).all()
        create_notifications([{
            'user_id': admin.id, 'title': 'Nieuwe bestelaanvraag',
            'message': f"{pr.part_name} x{pr.quantity} — {target} ({_('Requester')}: {req_name})",
            'type': 'fault',
            'link': url_for('purchase.purchase_request_detail', request_id=pr.id)
        } for admin in admins])

        flash(_('Purchase request created'), 'success')
        if current_user.has_role('admin', 'director'):
            return redirect(url_for('purchase.purchase_requests_list'))
        return redirect(request.form.get('next') or url_for('index'))

    if current_user.has_role('admin', 'director', 'technician'):
        machines = Machine.query.order_by(Machine.name).all()
    else:
        machines = current_user.assigned_machines
    uid = resolve_user_id()
    faults = FaultReport.query.filter(
        not_deleted(FaultReport),
        (FaultReport.reporter_id == uid) | (FaultReport.technician_id == uid)
    ).order_by(FaultReport.created_at.desc()).limit(20).all() if uid is not None else []
    pre_item = None
    pre_item_id = safe_int(request.args.get('item_id'))
    if pre_item_id:
        pre_item = db.session.get(VoorraadItem, pre_item_id)
    return render_template('purchase_request_form.html', machines=machines, faults=faults, pre_item=pre_item)


@bp.route('/purchase-requests/<int:request_id>')
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_detail(request_id):
    pr = db.get_or_404(PurchaseRequest, request_id)
    return render_template('purchase_request_detail.html', pr=pr)


@bp.route('/purchase-requests/<int:request_id>/approve', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_approve(request_id):
    pr = db.get_or_404(PurchaseRequest, request_id)
    pr.status = 'approved'
    pr.reviewed_at = now_local()
    pr.reviewer_id = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))

    target = _pr_target_label(pr)
    log_audit('approve', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} — {target}')
    add_work_report(f'✅ Aanvraag goedgekeurd: {pr.part_name} x{pr.quantity} - {target}')

    if pr.requester_id:
        create_notification(pr.requester_id, 'Bestelaanvraag goedgekeurd',
            f"{pr.part_name} x{pr.quantity} — {target}",
            'info',
            url_for('purchase.purchase_request_detail', request_id=pr.id)
        )

    flash(_('Purchase request approved'), 'success')
    return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))


@bp.route('/purchase-requests/<int:request_id>/order', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_order(request_id):
    """Отметить заявку как заказанную у поставщика."""
    pr = db.get_or_404(PurchaseRequest, request_id)
    pr.status = 'ordered'
    pr.reviewed_at = now_local()
    pr.reviewer_id = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))
    target = _pr_target_label(pr)
    log_audit('order', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} — {target}')
    add_work_report(f'📦 Besteld bij leverancier: {pr.part_name} x{pr.quantity} - {target}')
    flash(_('Marked as ordered'), 'success')
    return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))


@bp.route('/purchase-requests/<int:request_id>/reject', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only('tim')
def purchase_request_reject(request_id):
    pr = db.get_or_404(PurchaseRequest, request_id)
    pr.status = 'rejected'
    pr.reviewed_at = now_local()
    pr.reviewer_id = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))

    target = _pr_target_label(pr)
    log_audit('reject', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} — {target}')
    add_work_report(f'❌ Aanvraag geweigerd: {pr.part_name} x{pr.quantity} - {target}')

    if pr.requester_id:
        create_notification(pr.requester_id, 'Bestelaanvraag geweigerd',
            f"{pr.part_name} x{pr.quantity} — {target}",
            'warning',
            url_for('purchase.purchase_request_detail', request_id=pr.id)
        )

    flash(_('Purchase request rejected'), 'error')
    return redirect(url_for('purchase.purchase_request_detail', request_id=pr.id))
