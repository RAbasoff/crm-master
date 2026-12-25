"""
Electricity blueprint — electrical cabinets, breakers, schematic, switch log, documents
"""
import os
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename

from models import db, ElectricalCabinet, CircuitBreaker, ElectricalSwitchLog, ElectricalDocument, PowerOutlet, PowerOutletPhoto, FactorySection
from utils import resolve_user_id
from utils import role_required, safe_commit, safe_int, safe_float, safe_date, save_uploaded_file, log_audit
from security import director_only
from sqlalchemy.orm import subqueryload, joinedload

bp = Blueprint('electricity', __name__, url_prefix='/electricity')


@bp.before_request
def check_electricity_access():
    """Check electricity section access."""
    if not current_user.is_authenticated:
        return redirect(url_for('login'))
    from utils import user_has_section_access
    if not user_has_section_access('electricity'):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('index'))


@bp.route('/')
@login_required
def electricity_list():
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    cab_map = {c.id: c for c in cabinets}
    all_breakers = [b for cab in cabinets for b in cab.breakers]
    stats = {
        'total': len(all_breakers),
        'on': sum(1 for b in all_breakers if b.status == 'on'),
        'off': sum(1 for b in all_breakers if b.status == 'off'),
    }
    panels = [
        {'name': 'Panel 1 — VRACHTWAGEN / VERPAKKING / WERKVOORBEREIDING',
         'cabinet_ids': [3, 4, 5, 6]},
        {'name': 'Panel 2 — CANALIS / KOUDE / WATER / TECHNIEKEN',
         'cabinet_ids': [7, 8, 9, 10, 11]},
        {'name': 'Panel 3 — LOGISTIEK',
         'cabinet_ids': [12, 13]},
        {'name': 'Panel 4 — DISTRIBUTIE / UGL / ALGEMEEN / WB',
         'cabinet_ids': [14, 15, 16, 17, 18]},
    ]
    for p in panels:
        p['cabinets'] = [cab_map[cid] for cid in p['cabinet_ids'] if cid in cab_map]
        p['total_breakers'] = sum(len(c.breakers) for c in p['cabinets'])
        p['on_count'] = sum(1 for c in p['cabinets'] for b in c.breakers if b.status == 'on')
    switch_logs = ElectricalSwitchLog.query.order_by(ElectricalSwitchLog.created_at.desc()).limit(20).all()
    documents = ElectricalDocument.query.order_by(ElectricalDocument.uploaded_at.desc()).all()
    return render_template('electricity.html', cabinets=cabinets, stats=stats, panels=panels,
                           switch_logs=switch_logs, documents=documents)


@bp.route('/cabinet/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def cabinet_new():
    if request.method == 'POST':
        c = ElectricalCabinet(
            name=request.form['name'],
            location=request.form.get('location', ''),
            cabinet_type=request.form.get('cabinet_type', 'distribution'),
            description=request.form.get('description', ''),
            manufacturer=request.form.get('manufacturer', ''),
            serial_number=request.form.get('serial_number', ''),
            main_fuse_amps=safe_int(request.form.get('main_fuse_amps')) or None,
            voltage=request.form.get('voltage', '400V/230V'),
            schematic_x=safe_int(request.form.get('schematic_x'), 0),
            schematic_y=safe_int(request.form.get('schematic_y'), 0)
        )
        if 'photo' in request.files and request.files['photo'].filename:
            filename = save_uploaded_file(request.files['photo'], prefix='cabinet_')
            if filename:
                c.photo = filename
        db.session.add(c)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.cabinet_new'))
        flash(_('Cabinet created'), 'success')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    return render_template('cabinet_form.html', cabinet=None)


@bp.route('/cabinet/<int:cabinet_id>')
@login_required
def cabinet_detail(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    return render_template('cabinet_detail.html', cabinet=c)


@bp.route('/cabinet/<int:cabinet_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def cabinet_edit(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    if request.method == 'POST':
        c.name = request.form['name']
        c.location = request.form.get('location', '')
        c.cabinet_type = request.form.get('cabinet_type', 'distribution')
        c.description = request.form.get('description', '')
        c.manufacturer = request.form.get('manufacturer', '')
        c.serial_number = request.form.get('serial_number', '')
        c.main_fuse_amps = safe_int(request.form.get('main_fuse_amps')) or None
        c.voltage = request.form.get('voltage', '400V/230V')
        c.schematic_x = safe_int(request.form.get('schematic_x'), 0)
        c.schematic_y = safe_int(request.form.get('schematic_y'), 0)
        if 'photo' in request.files and request.files['photo'].filename:
            filename = save_uploaded_file(request.files['photo'], prefix='cabinet_')
            if filename:
                c.photo = filename
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.cabinet_edit', cabinet_id=c.id))
        flash(_('Cabinet updated'), 'success')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    return render_template('cabinet_form.html', cabinet=c)


@bp.route('/cabinet/<int:cabinet_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
@director_only()
def cabinet_delete(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    c.is_active = False
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('electricity.electricity_list'))
    flash(_('Cabinet deleted'), 'success')
    return redirect(url_for('electricity.electricity_list'))


@bp.route('/cabinet/<int:cabinet_id>/breaker/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def breaker_new(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    if request.method == 'POST':
        b = CircuitBreaker(
            cabinet_id=c.id,
            label=request.form['label'],
            description=request.form.get('description', ''),
            breaker_type=request.form.get('breaker_type', 'MCB'),
            amperage=safe_int(request.form.get('amperage')) or None,
            poles=safe_int(request.form.get('poles'), 1),
            curve_type=request.form.get('curve_type', 'C'),
            phase=request.form.get('phase', ''),
            status=request.form.get('status', 'on'),
            connected_to=request.form.get('connected_to', ''),
            notes=request.form.get('notes', ''),
            row=safe_int(request.form.get('row'), 1),
            position=safe_int(request.form.get('position'), 1)
        )
        db.session.add(b)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
        flash(_('Breaker added'), 'success')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    return render_template('breaker_form.html', cabinet=c, breaker=None)


@bp.route('/breaker/<int:breaker_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def breaker_edit(breaker_id):
    b = CircuitBreaker.query.get_or_404(breaker_id)
    if request.method == 'POST':
        b.label = request.form['label']
        b.description = request.form.get('description', '')
        b.breaker_type = request.form.get('breaker_type', 'MCB')
        b.amperage = safe_int(request.form.get('amperage')) or None
        b.poles = safe_int(request.form.get('poles'), 1)
        b.curve_type = request.form.get('curve_type', 'C')
        b.phase = request.form.get('phase', '')
        b.status = request.form.get('status', 'on')
        b.connected_to = request.form.get('connected_to', '')
        b.notes = request.form.get('notes', '')
        b.row = safe_int(request.form.get('row'), 1)
        b.position = safe_int(request.form.get('position'), 1)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.breaker_edit', breaker_id=breaker_id))
        flash(_('Breaker updated'), 'success')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=b.cabinet_id))
    return render_template('breaker_form.html', cabinet=b.cabinet, breaker=b)


@bp.route('/breaker/<int:breaker_id>/toggle', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def breaker_toggle(breaker_id):
    b = CircuitBreaker.query.get_or_404(breaker_id)
    b.status = 'off' if b.status == 'on' else 'on'
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'status': b.status})


@bp.route('/breaker/<int:breaker_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
@director_only()
def breaker_delete(breaker_id):
    b = CircuitBreaker.query.get_or_404(breaker_id)
    cabinet_id = b.cabinet_id
    db.session.delete(b)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=cabinet_id))
    flash(_('Breaker deleted'), 'success')
    return redirect(url_for('electricity.cabinet_detail', cabinet_id=cabinet_id))


@bp.route('/schematic')
@login_required
def electricity_schematic():
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    return render_template('electricity_schematic.html', cabinets=cabinets)


@bp.route('/floorplan')
@login_required
def electricity_floorplan():
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    return render_template('electricity_floorplan.html', cabinets=cabinets)


@bp.route('/cabinet/<int:cabinet_id>/position', methods=['POST'])
@login_required
@role_required('admin')
def cabinet_position(cabinet_id):
    """Save cabinet position on floor plan (drag & drop)"""
    from flask import request, jsonify
    data = request.get_json(silent=True) or {}
    c = db.get_or_404(ElectricalCabinet, cabinet_id)
    x = safe_float(data.get('x'))
    y = safe_float(data.get('y'))
    if x is not None:
        c.schematic_x = int(round(x))
    if y is not None:
        c.schematic_y = int(round(y))
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


# ── SWITCH LOG ──────────────────────────────────────────────

@bp.route('/cabinet/<int:cabinet_id>/switch-log')
@login_required
def switch_log(cabinet_id):
    from sqlalchemy.orm import joinedload
    c = db.get_or_404(ElectricalCabinet, cabinet_id)
    logs = (ElectricalSwitchLog.query
            .options(joinedload(ElectricalSwitchLog.from_breaker),
                     joinedload(ElectricalSwitchLog.to_breaker),
                     joinedload(ElectricalSwitchLog.performer))
            .filter_by(cabinet_id=c.id)
            .order_by(ElectricalSwitchLog.created_at.desc()).limit(200).all())
    all_breakers = (CircuitBreaker.query
                    .options(joinedload(CircuitBreaker.cabinet))
                    .join(ElectricalCabinet).filter(ElectricalCabinet.is_active == True)
                    .order_by(ElectricalCabinet.name, CircuitBreaker.label).all())
    return render_template('switch_log.html', cabinet=c, logs=logs, all_breakers=all_breakers)


@bp.route('/cabinet/<int:cabinet_id>/switch-log/add', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def switch_log_add(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    from_id = safe_int(request.form.get('from_breaker_id')) or None
    to_id = safe_int(request.form.get('to_breaker_id')) or None
    reason = request.form.get('reason', '').strip()
    if not reason:
        flash(_('Reason is required'), 'error')
        return redirect(url_for('electricity.switch_log', cabinet_id=c.id))
    log = ElectricalSwitchLog(
        cabinet_id=c.id,
        from_breaker_id=from_id,
        to_breaker_id=to_id,
        reason=reason,
        notes=request.form.get('notes', ''),
        performed_by=resolve_user_id()
    )
    db.session.add(log)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('electricity.switch_log', cabinet_id=c.id))
    flash(_('Switch logged'), 'success')
    return redirect(url_for('electricity.switch_log', cabinet_id=c.id))


@bp.route('/switch-log/<int:log_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
@director_only()
def switch_log_delete(log_id):
    log = ElectricalSwitchLog.query.get_or_404(log_id)
    db.session.delete(log)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('electricity.switch_log_global'))
    flash(_('Log entry deleted'), 'success')
    return redirect(url_for('electricity.switch_log_global'))


# ── DOCUMENTS ───────────────────────────────────────────────

@bp.route('/cabinet/<int:cabinet_id>/document/upload', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def document_upload(cabinet_id):
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    if 'document' not in request.files or not request.files['document'].filename:
        flash(_('No file selected'), 'error')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    file = request.files['document']
    filename = save_uploaded_file(file, prefix=f"elec_{c.id}_")
    if not filename:
        flash(_('File type not allowed'), 'error')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    doc = ElectricalDocument(
        cabinet_id=c.id,
        doc_type=request.form.get('doc_type', 'schematic'),
        title=request.form.get('title', file.filename),
        filename=filename,
        uploaded_by=current_user.id
    )
    db.session.add(doc)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    flash(_('Document uploaded'), 'success')
    return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))


@bp.route('/document/<int:doc_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
@director_only()
def document_delete(doc_id):
    doc = ElectricalDocument.query.get_or_404(doc_id)
    filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], doc.filename)
    if os.path.exists(filepath):
        os.remove(filepath)
    db.session.delete(doc)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('electricity.electricity_list'))
    flash(_('Document deleted'), 'success')
    return redirect(url_for('electricity.electricity_list'))


# ── GLOBAL: upload + switch log from main page ─────────────

@bp.route('/document/upload', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def document_upload_global():
    cabinet_id = safe_int(request.form.get('cabinet_id'), 0)
    if not cabinet_id:
        flash(_('Select a cabinet'), 'error')
        return redirect(url_for('electricity.electricity_list'))
    c = ElectricalCabinet.query.get_or_404(cabinet_id)
    if 'document' not in request.files or not request.files['document'].filename:
        flash(_('No file selected'), 'error')
        return redirect(url_for('electricity.electricity_list'))
    file = request.files['document']
    filename = save_uploaded_file(file, prefix=f"elec_{c.id}_")
    if not filename:
        flash(_('File type not allowed'), 'error')
        return redirect(url_for('electricity.cabinet_detail', cabinet_id=c.id))
    doc = ElectricalDocument(
        cabinet_id=c.id,
        doc_type=request.form.get('doc_type', 'schematic'),
        title=request.form.get('title', file.filename),
        filename=filename,
        uploaded_by=current_user.id
    )
    db.session.add(doc)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('electricity.electricity_list'))
    flash(_('Document uploaded for {}').format(c.name), 'success')
    return redirect(url_for('electricity.electricity_list'))


@bp.route('/switch-log')
@login_required
def switch_log_global():
    logs = ElectricalSwitchLog.query.order_by(ElectricalSwitchLog.created_at.desc()).limit(100).all()
    all_breakers = CircuitBreaker.query.join(ElectricalCabinet).filter(ElectricalCabinet.is_active == True).order_by(ElectricalCabinet.name, CircuitBreaker.label).all()
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    return render_template('switch_log.html', cabinet=None, logs=logs, all_breakers=all_breakers, cabinets=cabinets)


@bp.route('/switch-log/add', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def switch_log_add_global():
    cabinet_id = safe_int(request.form.get('cabinet_id'), 0)
    if not cabinet_id:
        flash(_('Select a cabinet'), 'error')
        return redirect(url_for('electricity.switch_log_global'))
    from_id = safe_int(request.form.get('from_breaker_id')) or None
    to_id = safe_int(request.form.get('to_breaker_id')) or None
    reason = request.form.get('reason', '').strip()
    if not reason:
        flash(_('Reason is required'), 'error')
        return redirect(url_for('electricity.switch_log_global'))
    log = ElectricalSwitchLog(
        cabinet_id=cabinet_id,
        from_breaker_id=from_id,
        to_breaker_id=to_id,
        reason=reason,
        notes=request.form.get('notes', ''),
        performed_by=resolve_user_id()
    )
    db.session.add(log)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('electricity.switch_log_global'))
    flash(_('Switch logged'), 'success')
    return redirect(url_for('electricity.switch_log_global'))


# ── POWER OUTLETS (розетки 220В / 380В) ─────────────────────

@bp.route('/outlets')
@login_required
def outlets_list():
    """Summary of 220V/380V outlets per factory section + full list."""
    sections = FactorySection.query.order_by(FactorySection.name).all()
    outlets = PowerOutlet.query.options(
        joinedload(PowerOutlet.section),
        joinedload(PowerOutlet.photos),
        joinedload(PowerOutlet.breaker).joinedload(CircuitBreaker.cabinet),
    ).order_by(PowerOutlet.section_id, PowerOutlet.voltage, PowerOutlet.location).all()

    summary = []
    for s in sections:
        items = [o for o in outlets if o.section_id == s.id]
        q220 = sum(o.quantity or 0 for o in items if o.voltage == '220')
        q380 = sum(o.quantity or 0 for o in items if o.voltage == '380')
        broken = sum(o.quantity or 0 for o in items if o.voltage in ('220', '380') and o.status == 'broken')
        summary.append({
            'section': s,
            'count_220': q220,
            'count_380': q380,
            'count_total': q220 + q380,
            'count_broken': broken,
            'count_ok': max(0, q220 + q380 - broken),
            'entries': len(items),
        })
    no_sec = [o for o in outlets if not o.section_id]
    if no_sec:
        q220 = sum(o.quantity or 0 for o in no_sec if o.voltage == '220')
        q380 = sum(o.quantity or 0 for o in no_sec if o.voltage == '380')
        broken = sum(o.quantity or 0 for o in no_sec if o.voltage in ('220', '380') and o.status == 'broken')
        summary.append({
            'section': None,
            'count_220': q220,
            'count_380': q380,
            'count_total': q220 + q380,
            'count_broken': broken,
            'count_ok': max(0, q220 + q380 - broken),
            'entries': len(no_sec),
        })

    totals = {
        'count_220': sum(s['count_220'] for s in summary),
        'count_380': sum(s['count_380'] for s in summary),
        'count_broken': sum(s['count_broken'] for s in summary),
    }
    totals['count_total'] = totals['count_220'] + totals['count_380']
    totals['count_ok'] = totals['count_total'] - totals['count_broken']

    return render_template('outlets.html',
                           summary=summary, outlets=outlets, totals=totals,
                           sections=sections)


@bp.route('/outlets/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def outlet_new():
    if request.method == 'POST':
        voltage = request.form.get('voltage', '220')
        if voltage not in ('220', '380'):
            voltage = '220'
        qty = max(1, safe_int(request.form.get('quantity'), 1))
        o = PowerOutlet(
            section_id=safe_int(request.form.get('section_id')) or None,
            voltage=voltage,
            location=request.form.get('location', '').strip(),
            breaker_id=safe_int(request.form.get('breaker_id')) or None,
            quantity=qty,
            status=request.form.get('status', 'ok') if request.form.get('status') in ('ok', 'broken') else 'ok',
            notes=request.form.get('notes', '').strip(),
        )
        db.session.add(o)
        db.session.flush()
        for f in request.files.getlist('photos'):
            filename = save_uploaded_file(f, prefix=f'outlet_{o.id}_')
            if filename:
                db.session.add(PowerOutletPhoto(outlet_id=o.id, filename=filename))
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.outlet_new'))
        log_audit('create', 'power_outlet', o.id, f'{voltage}V x{qty} @ {o.location or "-"}')
        flash(_('Outlet added'), 'success')
        return redirect(url_for('electricity.outlets_list'))
    sections = FactorySection.query.order_by(FactorySection.name).all()
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    return render_template('outlet_form.html', outlet=None, sections=sections, cabinets=cabinets)


@bp.route('/outlets/<int:outlet_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def outlet_edit(outlet_id):
    o = PowerOutlet.query.get_or_404(outlet_id)
    if request.method == 'POST':
        voltage = request.form.get('voltage', '220')
        if voltage not in ('220', '380'):
            voltage = '220'
        o.section_id = safe_int(request.form.get('section_id')) or None
        o.voltage = voltage
        o.location = request.form.get('location', '').strip()
        o.breaker_id = safe_int(request.form.get('breaker_id')) or None
        o.quantity = max(1, safe_int(request.form.get('quantity'), 1))
        status = request.form.get('status', 'ok')
        o.status = status if status in ('ok', 'broken') else 'ok'
        o.notes = request.form.get('notes', '').strip()
        for f in request.files.getlist('photos'):
            filename = save_uploaded_file(f, prefix=f'outlet_{o.id}_')
            if filename:
                db.session.add(PowerOutletPhoto(outlet_id=o.id, filename=filename))
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('electricity.outlet_edit', outlet_id=outlet_id))
        log_audit('update', 'power_outlet', o.id, f'{o.voltage}V status={o.status}')
        flash(_('Outlet saved'), 'success')
        return redirect(url_for('electricity.outlets_list'))
    sections = FactorySection.query.order_by(FactorySection.name).all()
    cabinets = ElectricalCabinet.query.options(
        subqueryload(ElectricalCabinet.breakers)
    ).filter_by(is_active=True).order_by(ElectricalCabinet.name).all()
    return render_template('outlet_form.html', outlet=o, sections=sections, cabinets=cabinets)


@bp.route('/outlets/<int:outlet_id>/toggle-status', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def outlet_toggle_status(outlet_id):
    o = PowerOutlet.query.get_or_404(outlet_id)
    o.status = 'broken' if o.status == 'ok' else 'ok'
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
    else:
        log_audit('update', 'power_outlet', o.id, f'status={o.status}')
        flash(_('Status: {}').format(_('Defective') if o.status == 'broken' else _('Working')), 'success')
    return redirect(request.referrer or url_for('electricity.outlets_list'))


@bp.route('/outlets/<int:outlet_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def outlet_delete(outlet_id):
    o = PowerOutlet.query.get_or_404(outlet_id)
    for p in list(o.photos):
        try:
            os.remove(os.path.join(current_app.config['UPLOAD_FOLDER'], p.filename))
        except OSError:
            pass
    name = o.location or f'{o.voltage}V'
    db.session.delete(o)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('electricity.outlets_list'))
    log_audit('delete', 'power_outlet', outlet_id, name)
    flash(_('Outlet deleted'), 'success')
    return redirect(url_for('electricity.outlets_list'))


@bp.route('/outlets/photo/<int:photo_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def outlet_photo_delete(photo_id):
    p = PowerOutletPhoto.query.get_or_404(photo_id)
    outlet_id = p.outlet_id
    try:
        os.remove(os.path.join(current_app.config['UPLOAD_FOLDER'], p.filename))
    except OSError:
        pass
    db.session.delete(p)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
    else:
        flash(_('Photo deleted'), 'success')
    return redirect(request.referrer or url_for('electricity.outlet_edit', outlet_id=outlet_id))
