"""Machine parts, documents, maintenance records, transfer acts."""
import html as _html
import json
import os
from datetime import datetime, timedelta

from flask import (Response, current_app, flash, jsonify, redirect,
                   render_template, request, send_file, send_from_directory,
                   url_for)
from flask_babel import gettext as _
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from models import (Machine, MachineDocument, MachinePart, MaintenancePhoto,
                    MaintenanceRecord, PartMaintenanceLog, SavedDocument, User, Verantwoordelijke,
                    db, now_local)
from security import director_only, machine_visible_for_user
from utils import (log_audit, next_document_number, resolve_user_id,
                   role_required, safe_commit, safe_date, safe_float,
                   safe_int, save_uploaded_file)
from utils import next_document_number as _next_no

from . import _build_act_pdf, bp


def _recalc_part_dates(p):
    base = p.installed_date.date() if hasattr(p.installed_date, 'date') else p.installed_date
    if base:
        if p.replacement_interval_days and p.replacement_interval_days > 0:
            p.next_replacement = base + timedelta(days=int(p.replacement_interval_days))
        if p.maintenance_interval_days and p.maintenance_interval_days > 0:
            p.next_maintenance = base + timedelta(days=int(p.maintenance_interval_days))


@bp.route('/<int:machine_id>/parts')
@login_required
def machine_parts(machine_id):
    from sqlalchemy.orm import joinedload, selectinload
    m = db.get_or_404(Machine, machine_id)
    if not machine_visible_for_user(m):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('machines.machines_list'))
    parts = (MachinePart.query
             .options(joinedload(MachinePart.responsible_user), selectinload(MachinePart.logs))
             .filter_by(machine_id=m.id).all())
    users = User.query.filter(User.is_active_user == True).order_by(User.display_name).all()
    return render_template('machine_parts.html', machine=m, parts=parts,
                           today=now_local().date(), users=users)


@bp.route('/<int:machine_id>/parts/<int:part_id>/log', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def machine_part_log_add(machine_id, part_id):
    m = db.get_or_404(Machine, machine_id)
    p = MachinePart.query.filter_by(id=part_id, machine_id=m.id).first_or_404()
    action_type = (request.form.get('action_type') or 'maintenance').strip()
    desc = (request.form.get('description') or '').strip()
    d = safe_date(request.form.get('performed_date')) or now_local()
    try:
        db.session.add(PartMaintenanceLog(
            part_id=p.id,
            action_type=action_type,
            description=desc,
            performed_by=resolve_user_id(),
            date_performed=d,
        ))
        if action_type == 'replacement':
            p.installed_date = d.date() if hasattr(d, 'date') else d
            p.last_replaced_date = p.installed_date
            _recalc_part_dates(p)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
        else:
            flash(_('Log entry added'), 'success')
    except Exception:
        db.session.rollback()
        flash(_('Save failed. Please try again.'), 'error')
    return redirect(url_for('machines.machine_parts', machine_id=m.id))


def _part_form_ctx(m, p=None):
    users = User.query.filter(User.is_active_user == True).order_by(User.display_name).all()
    return render_template('part_form.html', machine=m, part=p, users=users)


@bp.route('/<int:machine_id>/parts/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def machine_new_part(machine_id):
    m = db.get_or_404(Machine, machine_id)
    if request.method == 'POST':
        p = MachinePart(
            machine_id=m.id,
            name=request.form.get('name', '').strip() or 'Part',
            part_number=request.form.get('part_number', ''),
            description=request.form.get('description', ''),
            category=request.form.get('category', 'mechanical'),
            status=request.form.get('status', 'ok'),
            installed_date=safe_date(request.form.get('installed_date')),
            replacement_interval_days=safe_int(request.form.get('replacement_interval_days')) or None,
            maintenance_interval_days=safe_int(request.form.get('maintenance_interval_days')) or None,
            responsible_user_id=safe_int(request.form.get('responsible_user_id')) or None,
            notes=request.form.get('notes', ''),
        )
        _recalc_part_dates(p)
        db.session.add(p)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return _part_form_ctx(m)
        flash(_('Part added'), 'success')
        return redirect(url_for('machines.machine_parts', machine_id=m.id))
    return _part_form_ctx(m)


@bp.route('/<int:machine_id>/parts/add', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def machine_add_part(machine_id):
    """Legacy POST endpoint — same as parts/new."""
    return machine_new_part(machine_id)


@bp.route('/<int:machine_id>/parts/<int:part_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def machine_edit_part(machine_id, part_id):
    m = db.get_or_404(Machine, machine_id)
    p = MachinePart.query.filter_by(id=part_id, machine_id=m.id).first_or_404()
    if request.method == 'POST':
        p.name = request.form.get('name', '').strip() or p.name
        p.part_number = request.form.get('part_number', '')
        p.description = request.form.get('description', '')
        p.category = request.form.get('category', p.category)
        p.status = request.form.get('status', p.status)
        p.installed_date = safe_date(request.form.get('installed_date'))
        p.replacement_interval_days = safe_int(request.form.get('replacement_interval_days')) or None
        p.maintenance_interval_days = safe_int(request.form.get('maintenance_interval_days')) or None
        p.responsible_user_id = safe_int(request.form.get('responsible_user_id')) or None
        p.notes = request.form.get('notes', '')
        _recalc_part_dates(p)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
        else:
            flash(_('Part updated'), 'success')
        return redirect(url_for('machines.machine_parts', machine_id=m.id))
    return _part_form_ctx(m, p)


@bp.route('/<int:machine_id>/parts/<int:part_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def machine_delete_part(machine_id, part_id):
    m = db.get_or_404(Machine, machine_id)
    p = MachinePart.query.filter_by(id=part_id, machine_id=m.id).first_or_404()
    PartMaintenanceLog.query.filter_by(part_id=p.id).delete(synchronize_session=False)
    db.session.delete(p)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
    else:
        flash(_('Part deleted'), 'success')
    return redirect(url_for('machines.machine_parts', machine_id=m.id))


@bp.route('/<int:machine_id>/upload-document', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def machine_upload_document(machine_id):
    m = Machine.query.get_or_404(machine_id)
    if 'document' not in request.files or not request.files['document'].filename:
        flash(_('No file selected'), 'error')
        return redirect(url_for('machines.machine_detail', machine_id=m.id))
    file = request.files['document']
    filename = save_uploaded_file(file, prefix=f"doc_{m.id}_")
    if not filename:
        flash(_('File type not allowed'), 'error')
        return redirect(url_for('machines.machine_detail', machine_id=m.id))
    doc = MachineDocument(
        machine_id=m.id,
        doc_type=request.form.get('doc_type', 'other'),
        title=request.form.get('title', file.filename),
        filename=filename,
        uploaded_by=resolve_user_id()
    )
    db.session.add(doc)
    if not safe_commit():
        flash(_('Upload failed. Please try again.'), 'error')
    else:
        flash(_('Document uploaded'), 'success')
    return redirect(url_for('machines.machine_detail', machine_id=m.id))


@bp.route('/<int:machine_id>/add-maintenance', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def machine_add_maintenance(machine_id):
    m = Machine.query.get_or_404(machine_id)
    if request.method == 'POST':
        try:
            date_performed = datetime.strptime(request.form['date_performed'], '%Y-%m-%d')
        except (ValueError, KeyError):
            flash(_('Invalid date format'), 'error')
            return redirect(url_for('machines.machine_add_maintenance', machine_id=m.id))
        mr = MaintenanceRecord(
            machine_id=m.id,
            maintenance_type=request.form['maintenance_type'],
            description=request.form['description'],
            performed_by=resolve_user_id(),
            date_performed=date_performed,
            next_maintenance=safe_date(request.form.get('next_maintenance')),
            cost=safe_float(request.form.get('cost'), 0),
            parts_used=request.form.get('parts_used', '[]'),
            notes=request.form.get('notes', '')
        )
        db.session.add(mr)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('machines.machine_add_maintenance', machine_id=m.id))
        if 'photos' in request.files:
            for photo in request.files.getlist('photos'):
                if photo.filename:
                    fn = save_uploaded_file(photo, prefix=f"maint_{mr.id}_")
                    if fn:
                        mp = MaintenancePhoto(maintenance_id=mr.id, filename=fn)
                        db.session.add(mp)
            safe_commit()
        flash(_('Maintenance record added'), 'success')
        return redirect(url_for('machines.machine_detail', machine_id=m.id))
    return render_template('maintenance_form.html', machine=m, now=now_local())


@bp.route('/<int:machine_id>/transfer-act')
@login_required
def machine_transfer_act(machine_id):
    """Printable transfer act of material assets (ТМЦ) for a machine."""
    m = Machine.query.get_or_404(machine_id)
    users = User.query.filter(User.is_active_user == True).order_by(User.username).all()
    persons = Verantwoordelijke.query.filter_by(is_active=True).order_by(Verantwoordelijke.naam).all()
    items_total = 1 + len(m.parts) + len([sp for sp in m.spare_parts if sp.warehouse_item]) \
                  + len([mc for mc in m.consumables if mc.warehouse_item])
    act_no = next_document_number('ACT')
    return render_template('machine_transfer_act.html',
                           machine=m, users=users, persons=persons,
                           items_total=items_total, now=now_local(),
                           act_no=act_no)


@bp.route('/<int:machine_id>/transfer-act/save', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only('tim', 'peter')
def machine_transfer_act_save(machine_id):
    """Сохранить заполненный акт передачи (form-data + JSON + CSRF)."""
    m = db.get_or_404(Machine, machine_id)
    is_json = request.is_json
    payload_json = (request.get_json(silent=True) or {}) if is_json else {}
    if is_json:
        html = (payload_json.get('html') or '').strip()
        number = (payload_json.get('number') or payload_json.get('act_no') or '').strip()
        title = (payload_json.get('title') or '').strip()
    else:
        html = (request.form.get('html') or '').strip()
        number = (request.form.get('number') or request.form.get('act_no') or '').strip()
        title = (request.form.get('title') or '').strip()
    if not html and not number and not request.files.get('photo_0') and not (payload_json.get('items') or request.form.get('items_json')):
        return jsonify({'ok': False, 'error': 'empty'}), 400
    if is_json and isinstance(payload_json.get('items'), list):
        items = payload_json['items']
    else:
        try:
            items = json.loads(request.form.get('items_json') or '[]')
        except Exception:
            items = []
    src = payload_json if is_json else request.form
    data = {
        'date': src.get('act_date') or src.get('date') or '',
        'location': src.get('act_location') or src.get('location') or '',
        'giver': src.get('giver') or '',
        'giver_pos': src.get('giver_pos') or '',
        'receiver': src.get('receiver') or '',
        'receiver_pos': src.get('receiver_pos') or '',
        'reason': src.get('reason') or '',
        'notes': src.get('notes') or '',
        'items': items,
    }
    photo_files = []
    for key in list(request.files.keys()):
        if key.startswith('photo_'):
            photo_files.append(request.files[key])

    if number and SavedDocument.query.filter_by(number=number).first():
        number = next_document_number('ACT')
    elif not number:
        number = next_document_number('ACT')
    title = title or f"Transfer Act {m.name}"

    # PDF — путь: static/uploads/docs/ГГГГ/НОМЕР.pdf
    year = now_local().strftime('%Y')
    abs_dir = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'static/uploads'), 'docs', year)
    os.makedirs(abs_dir, exist_ok=True)
    pdf_name = f'{number}.pdf'
    pdf_rel = os.path.join('uploads', 'docs', year, pdf_name)
    pdf_path = os.path.join(abs_dir, pdf_name)
    pdf_bytes = None
    try:
        pdf_bytes = _build_act_pdf(data, m, photo_files, number)
        if pdf_bytes:
            with open(pdf_path, 'wb') as f:
                f.write(pdf_bytes)
    except Exception as e:
        print('ACT PDF ERROR', e)
        pdf_bytes = None
    if not html:
        html = f"<html><body><h1>{_html.escape(number)}</h1><p>{_html.escape(m.name)}</p></body></html>"

    # Гонка номеров: при дубле пересчитываем номер и переименовываем PDF
    doc = None
    for _try in range(5):
        doc = SavedDocument(
            number=number,
            doc_type='transfer_act',
            module='machines',
            title=title,
            machine_id=m.id,
            content_html=html,
            pdf_file=pdf_rel if pdf_bytes else None,
            created_by=resolve_user_id(),
        )
        db.session.add(doc)
        try:
            db.session.flush()
            break
        except IntegrityError:
            db.session.rollback()
            doc = None
            old_path = pdf_path
            number = _next_no('ACT')
            pdf_name = f'{number}.pdf'
            pdf_path = os.path.join(abs_dir, pdf_name)
            pdf_rel = os.path.join('uploads', 'docs', year, pdf_name)
            if pdf_bytes:
                try:
                    if os.path.exists(old_path):
                        os.replace(old_path, pdf_path)
                    else:
                        with open(pdf_path, 'wb') as f:
                            f.write(pdf_bytes)
                except OSError:
                    pass
    if doc is None:
        return jsonify({'ok': False, 'error': 'duplicate number'}), 409
    try:
        if not safe_commit():
            return jsonify({'ok': False, 'error': 'save failed'}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)[:200]}), 500
    log_audit('save_document', 'machine', m.id, f'{number} transfer_act')
    return jsonify({'ok': True, 'number': number, 'id': doc.id,
                    'pdf': f'/static/{pdf_rel}' if pdf_bytes else None,
                    'file': doc.pdf_file})


@bp.route('/documents/act/<int:doc_id>/pdf')
@login_required
@role_required('admin', 'director', 'technician', 'architect')
def saved_act_pdf(doc_id):
    """Отдать PDF акта (с защитой от path traversal и проверкой существования)."""
    d = db.get_or_404(SavedDocument, doc_id)
    if not d.pdf_file:
        return jsonify({'error': 'no pdf'}), 404
    rel = d.pdf_file.replace('\\', '/').lstrip('/')
    if rel.startswith('uploads/'):
        rel = rel[len('uploads/'):]
    upload_root = os.path.realpath(current_app.config.get('UPLOAD_FOLDER', 'static/uploads'))
    directory = os.path.realpath(os.path.join(upload_root, rel))
    if not directory.startswith(upload_root) or not os.path.isfile(directory):
        return jsonify({'error': 'file not found'}), 404
    return send_file(directory, mimetype='application/pdf', download_name=f'{d.number}.pdf', as_attachment=False)


@bp.route('/<int:machine_id>/documents/acts')
@login_required
def machine_saved_acts(machine_id):
    """Список сохранённых актов по станку."""
    m = db.get_or_404(Machine, machine_id)
    if not current_user.has_role('admin', 'director', 'technician', 'architect') and not machine_visible_for_user(m):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('machines.machines_list'))
    acts = SavedDocument.query.filter_by(
        machine_id=m.id, doc_type='transfer_act'
    ).order_by(SavedDocument.created_at.desc()).all()
    return render_template('machine_acts.html', machine=m, acts=acts)


@bp.route('/documents/act/<int:doc_id>')
@login_required
@role_required('admin', 'director', 'technician', 'architect')
def saved_act_view(doc_id):
    d = db.get_or_404(SavedDocument, doc_id)
    # Защита от Stored XSS: sandbox CSP запрещает исполнение скриптов внутри HTML-акта
    resp = Response(d.content_html or '<html><body>empty</body></html>', mimetype='text/html; charset=utf-8')
    resp.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; sandbox"
    return resp

