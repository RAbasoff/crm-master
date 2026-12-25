"""
Tool wear blueprint — knife/tool wear tracking, warnings API
"""
from datetime import datetime

from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import db, ToolWear, ToolWearActDocument, Notification, now_local
from utils import (role_required, safe_commit, safe_date, safe_int, resolve_user_id, check_tool_wear_notifications,
                   user_has_section_access, log_system, save_uploaded_file, log_audit)

bp = Blueprint('tool_wear', __name__)


@bp.route('/tool-wear')
@login_required
@role_required('admin', 'director', 'technician')
def tool_wear_page():
    tools = ToolWear.query.order_by(ToolWear.machine_name).all()
    default_machines = ['VULBUS 1', 'VULBUS 2', 'Lift Seydelmann', 'Machine BOLDT']
    if not tools:
        for m in default_machines:
            t = ToolWear(machine_name=m, tool_name='Knives / Cutter', cycle_days=14,
                         last_replaced=now_local().date())
            db.session.add(t)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('index'))
        tools = ToolWear.query.order_by(ToolWear.machine_name).all()

    from types import SimpleNamespace
    today = now_local().date()
    view_tools = []
    for t in tools:
        cycle = max(1, int(t.cycle_days or 14))
        if t.last_replaced:
            days = (today - t.last_replaced).days
            wear = min(100.0, round((days / cycle) * 100, 1))
        else:
            wear = 100.0
        view_tools.append(SimpleNamespace(
            id=t.id, machine_name=t.machine_name, tool_name=t.tool_name,
            cycle_days=cycle, last_replaced=t.last_replaced, notes=t.notes,
            wear_percent=wear,
        ))

    acts = ToolWearActDocument.query.order_by(ToolWearActDocument.uploaded_at.desc()).limit(100).all()
    return render_template('tool_wear.html', tools=view_tools, today=today, acts=acts)


@bp.route('/tool-wear/add', methods=['POST'])
@login_required
@role_required('admin', 'director')
def tool_wear_add():
    machine_name = (request.form.get('machine_name') or '').strip()
    tool_name = (request.form.get('tool_name') or '').strip() or 'Messen / Frees'
    cycle_days = max(1, safe_int(request.form.get('cycle_days'), 14) or 14)
    if machine_name:
        t = ToolWear(machine_name=machine_name, tool_name=tool_name, cycle_days=cycle_days,
                     last_replaced=now_local().date())
        db.session.add(t)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('tool_wear.tool_wear_page'))
        flash(_('Tool added'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))


@bp.route('/tool-wear/update/<int:tool_id>', methods=['POST'])
@login_required
@role_required('admin', 'director')
def tool_wear_update(tool_id):
    tool = db.get_or_404(ToolWear, tool_id)
    tool.machine_name = (request.form.get('machine_name') or tool.machine_name).strip()
    tool.tool_name = (request.form.get('tool_name') or tool.tool_name).strip()
    tool.cycle_days = max(1, safe_int(request.form.get('cycle_days'), tool.cycle_days or 14) or 14)
    date_str = request.form.get('last_replaced')
    if date_str:
        d = safe_date(date_str)
        if d:
            tool.last_replaced = d.date() if hasattr(d, 'date') else d
    tool.notes = request.form.get('notes', tool.notes)
    tool.updated_by = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('tool_wear.tool_wear_page'))
    flash(_('Tool updated'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))


@bp.route('/tool-wear/delete/<int:tool_id>', methods=['POST'])
@login_required
@role_required('admin')
def tool_wear_delete(tool_id):
    tool = db.get_or_404(ToolWear, tool_id)
    db.session.delete(tool)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('tool_wear.tool_wear_page'))
    flash(_('Tool deleted'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))


@bp.route('/tool-wear/reset/<int:tool_id>', methods=['POST'])
@login_required
@role_required('admin', 'director')
def tool_wear_reset(tool_id):
    tool = db.get_or_404(ToolWear, tool_id)
    tool.wear_percent = 0
    tool.last_replaced = now_local().date()
    tool.updated_by = resolve_user_id()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('tool_wear.tool_wear_page'))
    Notification.query.filter_by(type='tool_wear', link='/tool-wear').delete()
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('tool_wear.tool_wear_page'))
    log_system('INFO', 'tool_wear', f'Tool replaced: {tool.machine_name} — {tool.tool_name}', source='tool_wear')
    flash(_('Tool replaced, wear reset to 0%'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))


@bp.route('/api/tool-wear/warnings')
@login_required
def api_tool_wear_warnings():
    """Return tools with wear >= 80% — admin/director/masters/responsible with tool_wear."""
    allowed = False
    if current_user.has_role('admin', 'director', 'technician'):
        allowed = True
    else:
        try:
            allowed = user_has_section_access('tool_wear', 'view')
        except Exception:
            allowed = False
    if not allowed:
        return jsonify({'warnings': []})

    today = now_local().date()
    warnings = []
    for t in ToolWear.query.all():
        cycle = t.cycle_days or 14
        if t.last_replaced:
            days = (today - t.last_replaced).days
            wear = min(100.0, round((days / cycle) * 100, 1))
        else:
            wear = 100.0
        if wear >= 80:
            warnings.append({
                'machine': t.machine_name,
                'tool': t.tool_name,
                'wear': wear,
                'last_replaced': t.last_replaced.strftime('%d.%m.%Y') if t.last_replaced else '—'
            })
    return jsonify({'warnings': warnings})


@bp.route('/tool-wear/act-doc', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def act_doc_add():
    """Загрузить акт заточки ножей (один документ на все ножи)."""
    fn = save_uploaded_file(request.files.get('file'), prefix='sharpen_')
    if not fn:
        flash(_('Invalid file'), 'error')
        return redirect(url_for('tool_wear.tool_wear_page'))
    from utils import safe_date
    d = ToolWearActDocument(
        filename=fn,
        description=(request.form.get('description') or '').strip(),
        received_date=(dt := safe_date(request.form.get('received_date'))) and dt.date() or None,
        uploaded_by=resolve_user_id())
    db.session.add(d)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        log_audit('create', 'tool_wear_act_doc', d.id, d.description or fn)
        flash(_('Document added'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))


@bp.route('/tool-wear/act-doc/<int:doc_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def act_doc_delete(doc_id):
    """Удалить акт заточки."""
    import os as _os
    from flask import current_app
    d = db.get_or_404(ToolWearActDocument, doc_id)
    did, fname = d.id, d.filename
    db.session.delete(d)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    else:
        if fname:
            up_dir = _os.path.realpath(current_app.config.get('UPLOAD_FOLDER', 'static/uploads'))
            fp = _os.path.realpath(_os.path.join(up_dir, _os.path.basename(fname)))
            if fp.startswith(up_dir) and _os.path.isfile(fp):
                try: _os.remove(fp)
                except OSError: pass
        log_audit('delete', 'tool_wear_act_doc', did, fname)
        flash(_('Deleted'), 'success')
    return redirect(url_for('tool_wear.tool_wear_page'))
