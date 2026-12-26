# -*- coding: utf-8 -*-
"""Справочник причин поломок (FaultReason) + API проверки повторных поломок (<14 дней)."""
from datetime import timedelta
from flask import request, redirect, url_for, flash, render_template, jsonify
from flask_login import login_required, current_user
from flask_babel import gettext as _
from sqlalchemy import func

from models import db, FaultReason, FaultReport, Machine, now_local
from utils import (role_required, safe_commit, safe_int, log_audit,
                   list_fault_reasons, invalidate_fault_reason_cache,
                   not_deleted, REPEAT_FAULT_WINDOW_DAYS)

from . import bp

REASON_CATEGORIES = (
    ('mechanical', 'Mechanisch'),
    ('electrical', 'Elektrisch / Besturing'),
    ('pneumatic', 'Pneumatiek'),
    ('wear', 'Slijtage'),
    ('hygiene', 'Hygiëne / Water / Reiniging'),
    ('operator', 'Bediening / Afstelling'),
    ('other', 'Overig'),
)
REASON_CATEGORY_NL = dict(REASON_CATEGORIES)


@bp.route('/reasons')
@login_required
@role_required('admin', 'director', 'technician')
def fault_reasons_list():
    """Справочник причин поломок (Storingsoorzaken)."""
    reasons = FaultReason.query.order_by(FaultReason.sort_order, FaultReason.id).all()
    counts = dict(
        db.session.query(FaultReport.reason_id, func.count(FaultReport.id))
        .filter(FaultReport.reason_id.isnot(None), not_deleted(FaultReport))
        .group_by(FaultReport.reason_id).all()
    )
    repeat_total = FaultReport.query.filter(FaultReport.is_repeat == True, not_deleted(FaultReport)).count()
    unclassified = FaultReport.query.filter(FaultReport.reason_id.is_(None), not_deleted(FaultReport)).count()
    return render_template(
        'fault_reasons.html',
        reasons=reasons,
        counts=counts,
        categories=REASON_CATEGORIES,
        category_labels=REASON_CATEGORY_NL,
        repeat_total=repeat_total,
        unclassified=unclassified,
    )


@bp.route('/reasons/new', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def fault_reason_new():
    name_nl = (request.form.get('name_nl') or '').strip()[:120]
    code = (request.form.get('code') or '').strip().lower()[:40]
    category = (request.form.get('category') or 'mechanical').strip()
    sort_order = safe_int(request.form.get('sort_order'), 150) or 150
    if not name_nl:
        flash(_('Name is required'), 'error')
        return redirect(url_for('faults.fault_reasons_list'))
    if not code:
        import re
        code = re.sub(r'[^a-z0-9_]+', '_', name_nl.lower()).strip('_')[:36] or f'reason_{int(now_local().timestamp())}'
    if FaultReason.query.filter_by(code=code).first():
        flash(_('Code already exists'), 'warning')
        return redirect(url_for('faults.fault_reasons_list'))
    r = FaultReason(
        code=code,
        name_nl=name_nl,
        name_ru=(request.form.get('name_ru') or name_nl).strip()[:120],
        category=category if category in REASON_CATEGORY_NL else 'other',
        sort_order=sort_order,
        is_active=True,
    )
    db.session.add(r)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('faults.fault_reasons_list'))
    invalidate_fault_reason_cache()
    log_audit('create', 'fault_reason', r.id, f'{r.code}: {r.name_nl}')
    flash(_('Fault reason added'), 'success')
    return redirect(url_for('faults.fault_reasons_list'))


@bp.route('/reasons/<int:reason_id>/toggle', methods=['POST'])
@login_required
@role_required('admin', 'director')
def fault_reason_toggle(reason_id):
    r = db.get_or_404(FaultReason, reason_id)
    r.is_active = not bool(r.is_active)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('faults.fault_reasons_list'))
    invalidate_fault_reason_cache()
    flash(_('Updated'), 'success')
    return redirect(url_for('faults.fault_reasons_list'))


@bp.route('/reasons/<int:reason_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def fault_reason_delete(reason_id):
    r = db.get_or_404(FaultReason, reason_id)
    used = FaultReport.query.filter_by(reason_id=r.id).count()
    if used > 0:
        r.is_active = False
        if safe_commit():
            invalidate_fault_reason_cache()
            flash(_('Reason is used in faults and was deactivated instead of deleted'), 'info')
        return redirect(url_for('faults.fault_reasons_list'))
    db.session.delete(r)
    if not safe_commit():
        flash(_('Delete failed'), 'error')
        return redirect(url_for('faults.fault_reasons_list'))
    invalidate_fault_reason_cache()
    flash(_('Fault reason deleted'), 'success')
    return redirect(url_for('faults.fault_reasons_list'))


@bp.route('/<int:fault_id>/set-reason', methods=['POST'])
@login_required
@role_required('technician', 'admin', 'director')
def fault_set_reason(fault_id):
    """Назначить/изменить причину поломки и отметку повтора (<14 дней) в карточке заявки."""
    f = db.get_or_404(FaultReport, fault_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    rid = safe_int((data or {}).get('reason_id'))
    if rid and not db.session.get(FaultReason, rid):
        rid = None
    f.reason_id = rid
    if 'reason_note' in (data or {}):
        f.reason_note = ((data.get('reason_note') or '').strip())[:200] or None
    if 'is_repeat' in (data or {}):
        v = data.get('is_repeat')
        f.is_repeat = v in (True, '1', 'true', 'on', 'yes')
    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    rname = f.reason.name_nl if f.reason else '—'
    log_audit('update', 'fault', f.id, f'Oorzaak: {rname}' + (f' ({f.reason_note})' if f.reason_note else ''))
    if request.is_json:
        return jsonify({'ok': True, 'reason_id': f.reason_id, 'reason_name': rname, 'is_repeat': bool(f.is_repeat)})
    flash(_('Fault reason saved'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/api/machine/<int:machine_id>/recent-faults')
@login_required
def api_machine_recent_faults(machine_id):
    """Проверить, были ли поломки станка за последние 14 дней (для предупреждения при создании заявки)."""
    m = db.session.get(Machine, machine_id)
    if not m:
        return jsonify({'ok': False, 'recent': []}), 404
    days = REPEAT_FAULT_WINDOW_DAYS
    cutoff = now_local() - timedelta(days=days)
    rows = (FaultReport.query
            .filter(FaultReport.machine_id == m.id,
                    FaultReport.status != 'rejected',
                    not_deleted(FaultReport),
                    FaultReport.created_at >= cutoff)
            .order_by(FaultReport.created_at.desc())
            .limit(5).all())
    recent = [{
        'id': r.id,
        'serial_no': r.serial_no or r.id,
        'title': r.title or '',
        'status': r.status or '',
        'created_at': r.created_at.strftime('%d-%m-%Y %H:%M') if r.created_at else '',
        'days_ago': max(0, (now_local() - r.created_at).days) if r.created_at else 0,
        'reason': r.reason.name_nl if r.reason else '',
        'url': url_for('faults.fault_detail', fault_id=r.id),
    } for r in rows]
    return jsonify({
        'ok': True,
        'machine_id': m.id,
        'machine_name': m.name,
        'window_days': days,
        'is_repeat': len(recent) > 0,
        'recent': recent,
    })
