"""
Notifications blueprint — notifications + reminders pages
"""
from datetime import datetime, timedelta

from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import db, Notification, MachinePart, VoorraadItem, User, UserReminder, PushSubscription, now_local
from utils import resolve_user_id
from utils import role_required, safe_commit, create_notification
from logs import create_notifications

bp = Blueprint('notifications', __name__)


@bp.route('/notifications')
@login_required
def notifications_list():
    uid = resolve_user_id()
    notifications = Notification.query.filter_by(user_id=uid).order_by(Notification.created_at.desc()).limit(50).all() if uid is not None else []
    push_count = PushSubscription.query.filter_by(user_id=uid).count() if uid is not None else 0
    return render_template('notifications.html', notifications=notifications, push_count=push_count)


@bp.route('/notifications/recent')
@login_required
def notifications_recent():
    """Лёгкий JSON для выпадающего списка колокольчика (вместо парсинга всей HTML-страницы)."""
    uid = resolve_user_id()
    if uid is None:
        return jsonify([])
    limit = max(1, min(int(request.args.get('limit', 15) or 15), 50))
    rows = (Notification.query
            .filter_by(user_id=uid)
            .order_by(Notification.created_at.desc())
            .limit(limit).all())
    return jsonify([{
        'id': n.id,
        'title': n.title or '',
        'message': n.message or '',
        'link': n.link or '',
        'type': n.type or 'info',
        'is_read': bool(n.is_read),
        'time': n.created_at.strftime('%d-%m %H:%M') if n.created_at else '',
    } for n in rows])

@bp.route('/notifications/unread')
@login_required
def notifications_unread():
    uid = resolve_user_id()
    if uid is None:
        return jsonify({'count': 0, 'latest': None})
    q = Notification.query.filter(
        Notification.user_id == uid,
        db.or_(Notification.is_read == False, Notification.is_read.is_(None)))  # noqa: E712
    count = q.count()
    latest = q.order_by(Notification.id.desc()).first()
    return jsonify({
        'count': count,
        'latest': {
            'id': latest.id,
            'title': latest.title,
            'message': latest.message,
            'link': latest.link,
            'type': latest.type or 'info',
        } if latest else None,
    })

@bp.route('/notifications/<int:notif_id>/read', methods=['POST'])
@login_required
def notification_read(notif_id):
    n = db.get_or_404(Notification, notif_id)
    if n.user_id != resolve_user_id():
        return jsonify({'error': 'Forbidden'}), 403
    n.is_read = True
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'success': True})

@bp.route('/notifications/read-all', methods=['POST'])
@login_required
def notifications_read_all():
    Notification.query.filter(
        Notification.user_id == resolve_user_id(),
        db.or_(Notification.is_read == False, Notification.is_read.is_(None))  # noqa: E712
    ).update({'is_read': True}, synchronize_session=False)
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'success': True})

@bp.route('/reminders')
@login_required
def reminders():
    """Unified reminders page — maintenance + consumables + overdue."""
    from sqlalchemy.orm import joinedload
    from sqlalchemy import or_, and_
    today = now_local().date()
    soon_30 = today + timedelta(days=30)
    uid = resolve_user_id()

    # Machine parts with upcoming maintenance — фильтр в SQL, а не full-table scan!
    part_q = MachinePart.query.options(joinedload(MachinePart.machine)).filter(
        or_(
            and_(MachinePart.next_replacement.isnot(None), MachinePart.next_replacement <= soon_30),
            and_(MachinePart.next_maintenance.isnot(None), MachinePart.next_maintenance <= soon_30),
        )
    )
    is_staff = current_user.has_role('admin', 'director', 'technician')
    if not is_staff:
        from security import filter_machines_for_user
        vis_ids = [m.id for m in filter_machines_for_user(Machine.query.with_entities(Machine.id)).all()]
        part_q = part_q.filter(MachinePart.machine_id.in_(vis_ids)) if vis_ids else part_q.filter(False)

    overdue_parts = []
    upcoming_parts = []
    for p in part_q.all():
        if p.next_replacement and p.next_replacement <= soon_30:
            entry = {'type': 'replacement', 'part': p, 'machine': p.machine,
                     'date': p.next_replacement, 'days': (p.next_replacement - today).days}
            if p.next_replacement < today:
                overdue_parts.append(entry)
            else:
                upcoming_parts.append(entry)
        if p.next_maintenance and p.next_maintenance <= soon_30:
            entry = {'type': 'maintenance', 'part': p, 'machine': p.machine,
                     'date': p.next_maintenance, 'days': (p.next_maintenance - today).days}
            if p.next_maintenance < today:
                overdue_parts.append(entry)
            else:
                upcoming_parts.append(entry)

    # Consumables & Low stock — только сотрудникам
    consumables = []
    low_stock = []
    if is_staff:
        consumables = VoorraadItem.query.filter(
            VoorraadItem.consumable_type.isnot(None),
            VoorraadItem.next_replacement.isnot(None),
            VoorraadItem.next_replacement <= soon_30
        ).order_by(VoorraadItem.next_replacement).all()
        low_stock = VoorraadItem.query.filter(
            VoorraadItem.minimum > 0,
            VoorraadItem.hoeveelheid <= VoorraadItem.minimum
        ).limit(100).all()

    overdue_consumables = [c for c in consumables if c.next_replacement < today]
    upcoming_consumables = [c for c in consumables if today <= c.next_replacement <= soon_30]

    overdue_parts.sort(key=lambda x: x['date'])
    upcoming_parts.sort(key=lambda x: x['date'])

    # Личные / общие напоминания
    mine_q = UserReminder.query.filter(
        or_(UserReminder.created_by == uid,
            UserReminder.targets.any(User.id == uid))
    ).order_by(UserReminder.is_done.asc(), UserReminder.due_at.asc().nullslast(),
               UserReminder.created_at.desc()).all() if uid is not None else []
    all_users = (User.query.filter(User.is_active_user == True).order_by(User.display_name, User.username).all()
                 if (current_user.has_role('admin', 'director') or len(mine_q) > 0) else [])

    return render_template('reminders.html',
        overdue_parts=overdue_parts, upcoming_parts=upcoming_parts,
        overdue_consumables=overdue_consumables, upcoming_consumables=upcoming_consumables,
        low_stock=low_stock, today=today,
        my_reminders=mine_q, all_users=all_users)


@bp.route('/reminders/new', methods=['POST'])
@login_required
def reminder_new():
    """Создать напоминание: себе (видит только автор) или выбранным пользователям."""
    title = (request.form.get('title') or '').strip()
    body = (request.form.get('body') or '').strip()
    due_raw = (request.form.get('due_at') or '').strip()
    if not title:
        flash(_('Title is required'), 'error')
        return redirect(url_for('notifications.reminders'))
    due_at = None
    if due_raw:
        try:
            due_at = datetime.strptime(due_raw, '%Y-%m-%dT%H:%M')
        except ValueError:
            try:
                due_at = datetime.strptime(due_raw, '%Y-%m-%d')
            except ValueError:
                due_at = None
    r = UserReminder(created_by=resolve_user_id(), title=title, body=body, due_at=due_at)
    target_ids = request.form.getlist('target_ids')
    for tid in target_ids:
        try:
            u = db.session.get(User, int(tid))
        except (ValueError, TypeError):
            continue
        if u:
            r.targets.append(u)
    db.session.add(r)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('notifications.reminders'))

    # Уведомления получателям (заголовок «Напоминание») — одной пачкой
    create_notifications([{'user_id': u.id, 'title': 'Reminder', 'message': title,
                           'type': 'info', 'link': '/reminders'}
                          for u in r.targets if u.id != resolve_user_id()])
    flash(_('Reminder created'), 'success')
    return redirect(url_for('notifications.reminders'))


@bp.route('/reminders/<int:rem_id>/done', methods=['POST'])
@login_required
def reminder_done(rem_id):
    r = db.get_or_404(UserReminder, rem_id)
    uid = resolve_user_id()
    allowed = r.created_by == uid or any(t.id == uid for t in r.targets)
    if not allowed and not current_user.has_role('admin', 'director'):
        flash(_('Access denied'), 'error')
        return redirect(url_for('notifications.reminders'))
    r.is_done = not r.is_done
    if not safe_commit():
        flash(_('Save failed'), 'error')
    return redirect(url_for('notifications.reminders'))


@bp.route('/reminders/<int:rem_id>/delete', methods=['POST'])
@login_required
def reminder_delete(rem_id):
    r = db.get_or_404(UserReminder, rem_id)
    if r.created_by != resolve_user_id() and not current_user.has_role('admin', 'director'):
        flash(_('Access denied'), 'error')
        return redirect(url_for('notifications.reminders'))
    db.session.delete(r)
    if not safe_commit():
        flash(_('Save failed'), 'error')
    return redirect(url_for('notifications.reminders'))


@bp.route('/consumable-reminders')
@login_required
@role_required('admin', 'director', 'technician')
def consumable_reminders():
    """Show upcoming consumable replacements"""
    today = now_local().date()
    soon = today + timedelta(days=30)
    
    # Get all consumables with replacement dates
    upcoming = VoorraadItem.query.filter(
        VoorraadItem.consumable_type.isnot(None),
        VoorraadItem.consumable_type != '',
        VoorraadItem.next_replacement.isnot(None),
        VoorraadItem.next_replacement <= soon
    ).order_by(VoorraadItem.next_replacement).all()
    
    overdue = [c for c in upcoming if c.next_replacement < today]
    soon_list = [c for c in upcoming if today <= c.next_replacement <= soon]
    
    return render_template('consumable_reminders.html', 
        overdue=overdue, soon=soon_list, today=today)

@bp.route('/notifications/test', methods=['POST', 'GET'])
@login_required
def notifications_test():
    """Тестовое уведомление текущему пользователю."""
    uid = resolve_user_id()
    if uid is not None:
        create_notification(
            uid,
            'Test notification',
            'Hallo! Dit is een testmelding van ProMaster. Als u dit ziet, werken pop-up, geluid en trilling.',
            'info',
            '/',
        )
    if request.method == 'POST' or request.headers.get('X-Requested-With') or request.is_json:
        return jsonify({'ok': True, 'message': 'Test notification sent'})
    flash(_('Test notification sent'), 'success')
    return redirect(url_for('notifications.notifications_list'))
