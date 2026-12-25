"""
Messages blueprint — internal messages
"""
from flask import Blueprint, request, redirect, url_for, flash, render_template
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import db, Message, User, Verantwoordelijke
from utils import role_required, safe_commit, safe_int, resolve_user_id, log_audit, create_notification
from logs import create_notifications

bp = Blueprint('messages', __name__)


@bp.route('/messages')
@login_required
def messages_list():
    from sqlalchemy.orm import joinedload
    uid = resolve_user_id()
    received = (Message.query.options(joinedload(Message.sender), joinedload(Message.receiver))
                .filter_by(receiver_id=uid).order_by(Message.created_at.desc()).limit(150).all()) if uid is not None else []
    sent = (Message.query.options(joinedload(Message.sender), joinedload(Message.receiver))
            .filter_by(sender_id=uid).order_by(Message.created_at.desc()).limit(150).all()) if uid is not None else []
    all_messages = []
    if current_user.has_role('admin', 'director'):
        all_messages = Message.query.options(joinedload(Message.sender), joinedload(Message.receiver)).order_by(Message.created_at.desc()).limit(150).all()
    return render_template('messages.html', received=received, sent=sent, all_messages=all_messages)

@bp.route('/messages/new', methods=['GET', 'POST'])
@login_required
def message_new():
    if request.method == 'POST':
        uid = resolve_user_id()
        receiver_ids = list(request.form.getlist('receiver_ids'))
        verant_ids = request.form.getlist('verant_ids')
        subject = (request.form.get('subject') or '').strip()
        body = (request.form.get('body') or '').strip()
        if not body:
            flash(_('Message text is required'), 'error')
            return redirect(url_for('messages.message_new'))
        fault_id = safe_int(request.form.get('fault_id')) or None
        skipped = []
        v_ints = [safe_int(v) for v in verant_ids if safe_int(v)]
        if v_ints:
            v_map = {v.id: v for v in Verantwoordelijke.query.filter(Verantwoordelijke.id.in_(v_ints)).all()}
            u_by_pid = {u.person_id: u for u in User.query.filter(User.person_id.in_(v_ints), User.is_active_user == True).all()}
            for vid in v_ints:
                v = v_map.get(vid)
                if not v:
                    continue
                linked_user = u_by_pid.get(v.id)
                if linked_user and str(linked_user.id) not in receiver_ids:
                    receiver_ids.append(str(linked_user.id))
                elif not linked_user:
                    skipped.append(v.naam)
        if not receiver_ids:
            all_users = User.query.filter(User.is_active_user == True).order_by(User.role, User.id).all()
            receiver_ids = [str(u.id) for u in all_users]
        seen = set()
        uniq = []
        for rid in receiver_ids:
            ri = safe_int(rid)
            if ri and ri not in seen and ri != uid:
                seen.add(ri)
                uniq.append(ri)
        if not current_user.has_role('admin'):
            admin = User.query.filter_by(role='admin', is_active_user=True).first()
            if admin and admin.id not in seen and admin.id != uid:
                uniq.append(admin.id)
                seen.add(admin.id)

        sent = 0
        link = url_for('messages.messages_list')
        _msg_rows = []
        for rid in uniq:
            m = Message(
                sender_id=uid,
                receiver_id=rid,
                subject=subject,
                body=body,
                fault_id=fault_id
            )
            db.session.add(m)
            _msg_rows.append({'user_id': rid, 'title': 'New message',
                'message': f"{_('From')}: {current_user.display_name or current_user.username} - {subject}",
                'type': 'message', 'link': link})
            sent += 1
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('messages.message_new'))
        create_notifications(_msg_rows)
        msg = _('Message sent to') + f' {sent} ' + _('users')
        if skipped:
            msg += f'. {_("No user account for")}: {", ".join(skipped)}'
        flash(msg, 'success')
        return redirect(url_for('messages.messages_list'))
    
    users = User.query.filter(User.is_active_user == True).order_by(User.role, User.id).all()
    verantwoordelijken = Verantwoordelijke.query.order_by(Verantwoordelijke.naam).all()
    fault_id = request.args.get('fault_id')
    return render_template('message_form.html', users=users, fault_id=fault_id, verantwoordelijken=verantwoordelijken)

@bp.route('/messages/<int:message_id>')
@login_required
def message_detail(message_id):
    m = Message.query.get_or_404(message_id)
    # Admin sees every message; participants see their own
    if not current_user.has_role('admin'):
        if m.sender_id != current_user.id and m.receiver_id != current_user.id:
            from flask import abort
            abort(403)
    if m.receiver_id == current_user.id and not m.is_read:
        m.is_read = True
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('messages.messages_list'))
    return render_template('message_detail.html', message=m)

@bp.route('/messages/<int:message_id>/delete', methods=['POST'])
@login_required
def message_delete(message_id):
    m = Message.query.get_or_404(message_id)
    if not current_user.has_role('admin'):
        if m.sender_id != current_user.id and m.receiver_id != current_user.id:
            from flask import abort
            abort(403)
    db.session.delete(m)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('messages.messages_list'))
    flash(_('Message deleted'), 'success')
    return redirect(url_for('messages.messages_list'))

@bp.route('/messages/test-broadcast', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def test_broadcast():
    """Тестовое сообщение всем пользователям. Язык: auto = язык пользователя."""
    from models import User
    from utils import create_notification
    if request.method == 'POST':
        text = (request.form.get('text') or '').strip()
        lang = (request.form.get('lang') or 'auto').strip()
        if not text:
            flash(_('Message text is required'), 'error')
            return redirect(url_for('messages.test_broadcast'))
        users = User.query.filter(User.is_active_user == True).all()
        sent = 0
        # перевод по языкам, если выбран auto
        templates = {
            'nl': 'Testbericht: ',
            'en': 'Test message: ',
            'pl': 'Test: ',
            'ru': 'Testbericht: ',
        }
        for u in users:
            if lang == 'auto':
                ul = (getattr(u, 'preferred_language', '') or 'nl').lower()
                prefix = templates.get(ul, templates['nl'])
            else:
                prefix = templates.get(lang, '') or ''
            create_notification(
                u.id,
                'Testbericht' if (getattr(u, 'preferred_language', 'nl') or 'nl') == 'nl' else 'Test message',
                prefix + text,
                'info',
                '/messages',
            )
            sent += 1
        flash(_('%(n)s test messages sent', n=sent), 'success')
        return redirect(url_for('messages.messages_list'))
    return render_template('messages_test_broadcast.html')

