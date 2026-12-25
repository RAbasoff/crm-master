"""
workers blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, Monteur, ResponsibleGroup, User)
from utils import log_audit, role_required, safe_commit, safe_date, safe_float, safe_int

bp = Blueprint('workers', __name__)


def _ensure_default_schedule(worker):
    """Стандартный график Пн–Пт 09:00–18:00 (Day Shift), если у механика есть учётка и нет активного графика."""
    if not worker or not worker.user_id or not worker.actief:
        return
    from models import WorkSchedule
    from utils import invalidate_shift_cache
    if WorkSchedule.query.filter_by(user_id=worker.user_id, is_active=True).first():
        return
    name = 'Day Shift'
    db.session.add(WorkSchedule(
        user_id=worker.user_id,
        name=name,
        shift_start='09:00',
        shift_end='18:00',
        break_minutes=60,
        work_days='1,2,3,4,5',
        is_active=True,
    ))
    if safe_commit():
        invalidate_shift_cache()

@bp.route('/workers')
@login_required
@role_required('admin', 'director')
def workers_list():
    from sqlalchemy.orm import joinedload
    workers = (Monteur.query
               .options(joinedload(Monteur.user), joinedload(Monteur.resp_group))
               .order_by(Monteur.naam).all())
    return render_template('workers.html', workers=workers)


@bp.route('/workers/new', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def worker_new():
    if request.method == 'POST':
        naam = (request.form.get('naam') or '').strip()
        if not naam:
            flash(_('Name is required'), 'error')
            return redirect(url_for('workers.worker_new'))
        w = Monteur(naam=naam, telefoon=request.form.get('telefoon',''),
                    specialisatie=request.form.get('specialisatie',''),
                    tarief_per_uur=safe_float(request.form.get('tarief_per_uur'), 0),
                    hire_date=(d := safe_date(request.form.get('hire_date'))) and d.date() or None,
                    fire_date=(d := safe_date(request.form.get('fire_date'))) and d.date() or None,
                    sick_paid=('sick_paid' in request.form) if 'sick_paid_present' in request.form else True,
                    vacation_paid=('vacation_paid' in request.form) if 'vacation_paid_present' in request.form else True,
                    user_id=safe_int(request.form.get('user_id')) or None,
                    group_id=safe_int(request.form.get('group_id')) or None)
        db.session.add(w)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('workers.workers_list'))
        _ensure_default_schedule(w)
        flash(_('Worker added') + f': {w.naam}', 'success')
        return redirect(url_for('workers.workers_list'))
    users = User.query.filter(User.is_active_user == True, User.role.in_(['technician', 'user'])).order_by(User.display_name).all()
    groups = ResponsibleGroup.query.order_by(ResponsibleGroup.name).all()
    return render_template('worker_form.html', worker=None, users=users, groups=groups)


@bp.route('/workers/<int:worker_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def worker_edit(worker_id):
    w = Monteur.query.get_or_404(worker_id)
    if request.method == 'POST':
        w.naam = request.form['naam']; w.telefoon = request.form.get('telefoon','')
        w.specialisatie = request.form.get('specialisatie','')
        w.tarief_per_uur = safe_float(request.form.get('tarief_per_uur'), 0)
        w.hire_date = (d.date() if hasattr(d, 'date') else d) if request.form.get('hire_date') and (d := safe_date(request.form.get('hire_date'))) else None
        w.fire_date = (d := safe_date(request.form.get('fire_date'))) and d.date() or None
        w.actief = 'actief' in request.form
        if 'sick_paid_present' in request.form:
            w.sick_paid = 'sick_paid' in request.form
        if 'vacation_paid_present' in request.form:
            w.vacation_paid = 'vacation_paid' in request.form
        if w.actief and w.fire_date and w.fire_date < datetime.today().date():
            w.fire_date = None
        w.user_id = safe_int(request.form.get('user_id')) or None
        w.group_id = safe_int(request.form.get('group_id')) or None
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('workers.workers_list'))
        if w.user_id:
            from utils import invalidate_shift_cache
            invalidate_shift_cache()
        _ensure_default_schedule(w)
        flash(_('Worker updated'), 'success')
        return redirect(url_for('workers.workers_list'))
    users = User.query.filter(User.is_active_user == True, User.role.in_(['technician', 'user'])).order_by(User.display_name).all()
    groups = ResponsibleGroup.query.order_by(ResponsibleGroup.name).all()
    return render_template('worker_form.html', worker=w, users=users, groups=groups)


@bp.route('/workers/<int:worker_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def worker_delete(worker_id):
    w = Monteur.query.get_or_404(worker_id)
    name = w.naam
    # Unlink and clean FKs so delete does not fail
    try:
        from models import TechnicalWorkOrder, two_workers, Verantwoordelijke, plan_workers
        db.session.execute(two_workers.delete().where(two_workers.c.worker_id == w.id))
        db.session.execute(plan_workers.delete().where(plan_workers.c.worker_id == w.id))
        Verantwoordelijke.query.filter_by(monteur_id=w.id).update({'monteur_id': None}, synchronize_session=False)
        if w.user_id:
            TechnicalWorkOrder.query.filter_by(created_by=w.user_id).update({'created_by': None}, synchronize_session=False)
    except Exception:
        db.session.rollback()
    if w.user_id:
        # Keep the login account but detach; admin can delete user separately
        w.user_id = None
        db.session.flush()
    # Keep work orders: unassign instead of cascading delete
    from models import Opdracht
    Opdracht.query.filter_by(monteur_id=w.id).update({'monteur_id': None}, synchronize_session=False)
    db.session.delete(w)
    if not safe_commit():
        flash(_('Save failed — worker may be linked to orders. Unlink first.'), 'error')
        return redirect(url_for('workers.workers_list'))
    log_audit('delete', 'worker', worker_id, name)
    flash(_('Worker deleted') + f': {name}', 'success')
    return redirect(url_for('workers.workers_list'))


@bp.route('/workers/<int:worker_id>/create-user', methods=['POST'])
@login_required
@role_required('admin')
def worker_create_user(worker_id):
    """Create a User account with technician role for a worker."""
    w = Monteur.query.get_or_404(worker_id)
    if w.user_id:
        flash(_('Worker already linked to a user'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))
    
    username = request.form.get('username', '').strip()
    password = request.form.get('password', '').strip()
    
    if not username or not password:
        flash(_('Username and password required'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))
    
    if User.query.filter_by(username=username).first():
        flash(_('Username already exists'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))
    
    parts = (w.naam or '').split(None, 1)
    u = User(
        username=username,
        display_name=w.naam or username,
        first_name=parts[0] if parts else '',
        last_name=parts[1] if len(parts) > 1 else '',
        role='technician',
        is_active_user=True,
    )
    u.ensure_display_name()
    if not u.display_name:
        u.display_name = w.naam or username
    u.set_password(password)
    db.session.add(u)
    db.session.flush()
    
    w.user_id = u.id
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))
    _ensure_default_schedule(w)

    log_audit('create', 'user_from_worker', u.id, f'{w.naam} -> {username} (technician)')
    flash(_('Login created for') + f' {w.naam}: {username}', 'success')
    return redirect(url_for('workers.worker_edit', worker_id=worker_id))


@bp.route('/workers/<int:worker_id>/reset-password', methods=['POST'])
@login_required
@role_required('admin')
def worker_reset_password(worker_id):
    """Reset password for the worker's linked system user."""
    w = Monteur.query.get_or_404(worker_id)
    if not w.user_id:
        flash(_('Worker has no system login yet. Create login first.'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))
    u = User.query.get(w.user_id)
    if not u:
        flash(_('Linked user not found'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))

    new_pass = (request.form.get('new_password') or '').strip()
    gen = request.form.get('generate') == '1'
    # Смена пароля при входе — только если явно отмечено (opt-in)
    force = request.form.get('force_change') == '1'

    if gen or not new_pass:
        import secrets, string
        alphabet = string.ascii_letters + string.digits
        new_pass = ''.join(secrets.choice(alphabet) for _ in range(10))

    if len(new_pass) < 6:
        flash(_('Password must be at least 6 characters'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))

    u.set_password(new_pass)
    if force:
        u.force_change_password = True
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('workers.worker_edit', worker_id=worker_id))

    log_audit('reset_password', 'user', u.id, f'Password reset for {u.name} by {current_user.username}')
    flash(_('Password reset for %(name)s: %(pw)s', name=w.naam, pw=new_pass), 'success')
    return redirect(url_for('workers.worker_edit', worker_id=worker_id))
