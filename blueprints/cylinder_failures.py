"""Неисправности баллонов — Gassysteem / Apparatuur Reparatie."""
import os
from datetime import datetime

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, send_file, current_app, jsonify)
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, CylinderFailure, CylinderFailurePhoto, CylinderFailureVideo,
                    GasCylinder, User, now_local)
from utils import (role_required, safe_commit, safe_date, safe_int, log_audit,
                   save_uploaded_file, resolve_user_id, ensure_fpdf, find_pdf_font)

bp = Blueprint('cylinder_failures', __name__)

STATUS_LABELS = {
    'open': 'Open',
    'in_progress': 'In progress',
    'resolved': 'Resolved',
    'written_off': 'Written off',
}
STATUS_COLORS = {
    'open': '#e74c3c',
    'in_progress': '#f39c12',
    'resolved': '#27ae60',
    'written_off': '#7f8c8d',
}
GAS_LABELS = {'nitrogen': 'N₂', 'co2': 'CO₂', 'mixed': 'Mixed'}


def _parse_date_broken(raw):
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(raw, fmt)
        except (ValueError, TypeError):
            continue
    return None


def _save_media(failure):
    if 'photos' in request.files:
        for photo in request.files.getlist('photos'):
            if photo and photo.filename:
                fn = save_uploaded_file(photo, prefix=f'cylfail_{failure.id}_')
                if fn:
                    db.session.add(CylinderFailurePhoto(
                        failure_id=failure.id, filename=fn,
                        description=request.form.get('photo_desc', '')))
    if 'videos' in request.files:
        for video in request.files.getlist('videos'):
            if video and video.filename:
                fn = save_uploaded_file(video, prefix=f'cylfail_{failure.id}_v_')
                if fn:
                    db.session.add(CylinderFailureVideo(
                        failure_id=failure.id, filename=fn,
                        description=request.form.get('video_desc', '')))


@bp.route('/repairs/cylinder-failures')
@login_required
@role_required('admin', 'director', 'technician')
def cylinder_failures_list():
    status = request.args.get('status', '')
    gas = request.args.get('gas', '')
    q = request.args.get('q', '').strip()
    query = CylinderFailure.query
    if status:
        query = query.filter_by(status=status)
    if gas:
        query = query.filter_by(gas_type=gas)
    if q:
        like = f'%{q}%'
        query = query.filter(db.or_(
            CylinderFailure.cylinder_number.ilike(like, escape='\\'),
            CylinderFailure.fault_description.ilike(like, escape='\\'),
            CylinderFailure.remediation.ilike(like, escape='\\')))
    failures = query.order_by(CylinderFailure.date_broken.desc()).limit(300).all()
    return render_template('cylinder_failures.html', failures=failures,
                           status_filter=status, gas_filter=gas, q=q,
                           status_labels=STATUS_LABELS, status_colors=STATUS_COLORS,
                           gas_labels=GAS_LABELS)


@bp.route('/repairs/cylinder-failures/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def cylinder_failure_new():
    if request.method == 'POST':
        number = (request.form.get('cylinder_number') or '').strip()
        fault = (request.form.get('fault_description') or '').strip()
        date_broken = _parse_date_broken(request.form.get('date_broken', ''))
        if not number or not fault or not date_broken:
            flash(_('Cylinder number, fault description and date are required'), 'error')
            return redirect(url_for('cylinder_failures.cylinder_failure_new'))
        cyl = GasCylinder.query.filter_by(cylinder_number=number).first()
        f = CylinderFailure(
            cylinder_id=cyl.id if cyl else None,
            cylinder_number=number,
            gas_type=cyl.gas_type if cyl else (request.form.get('gas_type') or None),
            fault_description=fault,
            date_broken=date_broken,
            remediation=request.form.get('remediation', ''),
            status=request.form.get('status', 'open'),
            notes=request.form.get('notes', ''),
            created_by=resolve_user_id(),
        )
        if f.status == 'resolved':
            f.date_resolved = now_local()
        db.session.add(f)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('cylinder_failures.cylinder_failure_new'))
        _save_media(f)
        if not safe_commit():
            flash(_('Saved, but media upload failed'), 'warning')
        log_audit('create', 'cylinder_failure', f.id, f'#{number}')
        flash(_('Cylinder failure record created'), 'success')
        return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=f.id))
    cylinders = GasCylinder.query.order_by(GasCylinder.gas_type, GasCylinder.cylinder_number).all()
    return render_template('cylinder_failure_form.html', failure=None, cylinders=cylinders,
                           status_labels=STATUS_LABELS, now=now_local())


@bp.route('/repairs/cylinder-failures/<int:failure_id>')
@login_required
@role_required('admin', 'director', 'technician')
def cylinder_failure_detail(failure_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    return render_template('cylinder_failure_detail.html', failure=f,
                           status_labels=STATUS_LABELS, status_colors=STATUS_COLORS,
                           gas_labels=GAS_LABELS)


@bp.route('/repairs/cylinder-failures/<int:failure_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def cylinder_failure_edit(failure_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    if request.method == 'POST':
        number = (request.form.get('cylinder_number') or '').strip()
        fault = (request.form.get('fault_description') or '').strip()
        date_broken = _parse_date_broken(request.form.get('date_broken', ''))
        if not number or not fault or not date_broken:
            flash(_('Cylinder number, fault description and date are required'), 'error')
            return redirect(url_for('cylinder_failures.cylinder_failure_edit', failure_id=f.id))
        cyl = GasCylinder.query.filter_by(cylinder_number=number).first()
        f.cylinder_id = cyl.id if cyl else None
        f.cylinder_number = number
        f.gas_type = cyl.gas_type if cyl else (request.form.get('gas_type') or f.gas_type)
        f.fault_description = fault
        f.date_broken = date_broken
        f.remediation = request.form.get('remediation', '')
        new_status = request.form.get('status', f.status)
        if new_status == 'resolved' and f.status != 'resolved':
            f.date_resolved = now_local()
        elif new_status != 'resolved':
            f.date_resolved = None
        f.status = new_status
        f.notes = request.form.get('notes', '')
        _save_media(f)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('cylinder_failures.cylinder_failure_edit', failure_id=f.id))
        log_audit('update', 'cylinder_failure', f.id, f'#{number}')
        flash(_('Cylinder failure record updated'), 'success')
        return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=f.id))
    cylinders = GasCylinder.query.order_by(GasCylinder.gas_type, GasCylinder.cylinder_number).all()
    return render_template('cylinder_failure_form.html', failure=f, cylinders=cylinders,
                           status_labels=STATUS_LABELS, now=now_local())


@bp.route('/repairs/cylinder-failures/<int:failure_id>/status', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def cylinder_failure_status(failure_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    new_status = request.form.get('status')
    if new_status in STATUS_LABELS:
        f.status = new_status
        if new_status == 'resolved':
            f.date_resolved = now_local()
        else:
            f.date_resolved = None
        if not safe_commit():
            flash(_('Save failed'), 'error')
        else:
            flash(_('Status updated'), 'success')
    return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=f.id))


@bp.route('/repairs/cylinder-failures/<int:failure_id>/photo/<int:photo_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def cylinder_failure_photo_delete(failure_id, photo_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    photo = CylinderFailurePhoto.query.filter_by(id=photo_id, failure_id=f.id).first_or_404()
    try:
        p = os.path.join(current_app.config['UPLOAD_FOLDER'], photo.filename)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass
    db.session.delete(photo)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    return redirect(url_for('cylinder_failures.cylinder_failure_edit', failure_id=f.id))


@bp.route('/repairs/cylinder-failures/<int:failure_id>/video/<int:video_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def cylinder_failure_video_delete(failure_id, video_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    video = CylinderFailureVideo.query.filter_by(id=video_id, failure_id=f.id).first_or_404()
    try:
        p = os.path.join(current_app.config['UPLOAD_FOLDER'], video.filename)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass
    db.session.delete(video)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    return redirect(url_for('cylinder_failures.cylinder_failure_edit', failure_id=f.id))


@bp.route('/repairs/cylinder-failures/<int:failure_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def cylinder_failure_delete(failure_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    for media in list(f.photos) + list(f.videos):
        try:
            p = os.path.join(current_app.config['UPLOAD_FOLDER'], media.filename)
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    num = f.cylinder_number
    db.session.delete(f)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=failure_id))
    log_audit('delete', 'cylinder_failure', failure_id, f'#{num}')
    flash(_('Record deleted'), 'success')
    return redirect(url_for('cylinder_failures.cylinder_failures_list'))


@bp.route('/repairs/cylinder-failures/<int:failure_id>/print')
@login_required
@role_required('admin', 'director', 'technician')
def cylinder_failure_print(failure_id):
    f = CylinderFailure.query.get_or_404(failure_id)
    return render_template('cylinder_failure_print.html', failure=f,
                           status_labels=STATUS_LABELS, gas_labels=GAS_LABELS)


@bp.route('/repairs/cylinder-failures/<int:failure_id>/pdf')
@login_required
@role_required('admin', 'director', 'technician')
def cylinder_failure_pdf(failure_id):
    """Итоговый PDF-документ по неисправности баллона (с фото)."""
    f = CylinderFailure.query.get_or_404(failure_id)
    try:
        FPDF = ensure_fpdf().FPDF
    except Exception:
        flash(_('PDF export is temporarily unavailable'), 'error')
        return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=f.id))
    from io import BytesIO
    font_path = find_pdf_font()
    uni = bool(font_path)

    def t(s):
        s = '' if s is None else str(s)
        s = s.replace('₂', '2').replace('—', '-').replace('–', '-')
        return s if uni else s.encode('latin-1', 'replace').decode('latin-1')

    pdf = FPDF(orientation='P', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=14)
    fn = 'AppFont' if uni else 'Helvetica'
    if uni:
        try:
            pdf.add_font('AppFont', '', font_path)
            pdf.add_font('AppFont', 'B', font_path)
        except Exception:
            uni = False
            fn = 'Helvetica'
    pdf.add_page()
    pdf.set_font(fn, 'B', 14)
    pdf.cell(0, 8, t('CYLINDER FAILURE REPORT / RAPPORT BALLOONSTORING'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 10)
    pdf.cell(0, 6, t(f"Doc No: CF-{f.id:04d}    Created: {f.created_at.strftime('%d-%m-%Y %H:%M') if f.created_at else ''}"),
             new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 6, t('CYLINDER / BALLOON'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 10)
    pdf.cell(0, 5, t(f"Number: {f.cylinder_number}"), new_x='LMARGIN', new_y='NEXT')
    gas_lbl = GAS_LABELS.get(f.gas_type or '', f.gas_type or '-')
    pdf.cell(0, 5, t(f"Gas type: {gas_lbl}"), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)

    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 6, t('WHAT FAILED / WAT IS STUK'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 10)
    pdf.multi_cell(0, 5, t(f.fault_description))
    pdf.ln(1)
    pdf.cell(0, 5, t(f"Date of failure: {f.date_broken.strftime('%d-%m-%Y %H:%M') if f.date_broken else ''}"),
             new_x='LMARGIN', new_y='NEXT')
    pdf.cell(0, 5, t(f"Status: {STATUS_LABELS.get(f.status, f.status)}"), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)

    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 6, t('REMEDIATION / MAATREGELEN'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 10)
    pdf.multi_cell(0, 5, t(f.remediation or '-'))
    if f.date_resolved:
        pdf.cell(0, 5, t(f"Resolved: {f.date_resolved.strftime('%d-%m-%Y %H:%M')}"), new_x='LMARGIN', new_y='NEXT')
    if f.notes:
        pdf.ln(1)
        pdf.set_font(fn, 'B', 11)
        pdf.cell(0, 6, t('NOTES'), new_x='LMARGIN', new_y='NEXT')
        pdf.set_font(fn, '', 10)
        pdf.multi_cell(0, 5, t(f.notes))

    photo_paths = []
    for ph in f.photos:
        p = os.path.join(current_app.config['UPLOAD_FOLDER'], ph.filename)
        if os.path.exists(p):
            photo_paths.append(p)
    if photo_paths:
        pdf.add_page()
        pdf.set_font(fn, 'B', 12)
        pdf.cell(0, 8, t('PHOTOS'), new_x='LMARGIN', new_y='NEXT')
        pdf.ln(2)
        col = 0
        y0 = 20.0
        for p in photo_paths:
            try:
                if col == 0:
                    y0 = pdf.get_y()
                    if y0 > 200:
                        pdf.add_page()
                        y0 = 20.0
                x = 12 + col * 62
                try:
                    pdf.image(p, x=x, y=y0, w=58, h=42)
                except Exception:
                    pdf.image(p, x=x, y=y0, w=58)
                col += 1
                if col >= 3:
                    col = 0
                    pdf.set_y(y0 + 44)
            except Exception:
                continue

    if f.videos:
        pdf.ln(6)
        pdf.set_font(fn, 'B', 11)
        pdf.cell(0, 6, t('VIDEOS (see system record)'), new_x='LMARGIN', new_y='NEXT')
        pdf.set_font(fn, '', 9)
        for v in f.videos:
            pdf.cell(0, 5, t(f"- {v.filename}"), new_x='LMARGIN', new_y='NEXT')

    pdf.ln(10)
    pdf.set_font(fn, '', 9)
    pdf.cell(0, 6, t('Reported by _______________     Resolved by _______________     Date _______________'),
             new_x='LMARGIN', new_y='NEXT')

    try:
        out = pdf.output()
        data = bytes(out) if out else None
    except Exception:
        buf = BytesIO()
        pdf.output(buf)
        data = buf.getvalue()
    if not data:
        flash(_('PDF export failed'), 'error')
        return redirect(url_for('cylinder_failures.cylinder_failure_detail', failure_id=f.id))
    return send_file(BytesIO(data), mimetype='application/pdf',
                     download_name=f'cylinder_failure_{f.cylinder_number}_CF-{f.id:04d}.pdf',
                     as_attachment=False)
