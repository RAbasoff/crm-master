"""
Chat blueprint — real-time messaging with delivery/read status
WhatsApp-style: gray checks (delivered), blue checks (read)
"""
import json
from datetime import datetime
from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import db, User, ChatRoom, ChatParticipant, ChatMessage, now_local
from utils import resolve_user_id
from utils import role_required, safe_commit, safe_int, create_notification
from logs import create_notifications

bp = Blueprint('chat', __name__, url_prefix='/chat')


@bp.before_request
@login_required
def check_auth():
    pass


def get_or_create_dm(user1_id, user2_id):
    """Get or create a 1:1 chat room between two users (BOTH must be participants)."""
    if not user1_id or not user2_id or user1_id == user2_id:
        return None
    r1 = {p.room_id for p in ChatParticipant.query.filter_by(user_id=user1_id).all()}
    r2 = {p.room_id for p in ChatParticipant.query.filter_by(user_id=user2_id).all()}
    common_ids = r1 & r2
    if common_ids:
        existing = (db.session.query(ChatRoom)
                    .join(ChatParticipant)
                    .filter(ChatRoom.id.in_(common_ids), ChatRoom.is_group == False)
                    .group_by(ChatRoom.id)
                    .having(db.func.count(ChatParticipant.id) == 2)
                    .first())
        if existing:
            return existing

    room = ChatRoom(is_group=False, created_by=user1_id)
    db.session.add(room)
    db.session.flush()
    db.session.add(ChatParticipant(room_id=room.id, user_id=user1_id))
    db.session.add(ChatParticipant(room_id=room.id, user_id=user2_id))
    if not safe_commit():
        return None
    return room


_unread_cache = {}  # user_id -> (expires_at, count)


def invalidate_unread_cache(*user_ids):
    if not user_ids:
        _unread_cache.clear()
    else:
        for uid in user_ids:
            _unread_cache.pop(uid, None)


def get_unread_count(user_id):
    """Count unread messages across all rooms for a user (cached 15s)."""
    import time as _time
    now = _time.time()
    hit = _unread_cache.get(user_id)
    if hit and hit[0] > now:
        return hit[1]
    total = 0
    try:
        from sqlalchemy import func, and_
        q = (db.session.query(func.count(ChatMessage.id))
             .join(ChatParticipant,
                   and_(ChatParticipant.room_id == ChatMessage.room_id,
                        ChatParticipant.user_id == user_id))
             .filter(ChatMessage.sender_id != user_id,
                     ChatMessage.created_at > func.coalesce(ChatParticipant.last_read_at, datetime.min)))
        total = int(q.scalar() or 0)
    except Exception:
        total = 0
    if len(_unread_cache) > 500:
        _unread_cache.clear()
    _unread_cache[user_id] = (now + 15, total)
    return total


@bp.route('/')
@login_required
def chat_list():
    """Chat list — batch-loaded (no N+1)."""
    from sqlalchemy.orm import joinedload
    from sqlalchemy import func, and_
    uid = resolve_user_id()
    participations = ChatParticipant.query.options(joinedload(ChatParticipant.room)).filter_by(user_id=uid).all()
    room_ids = [p.room_id for p in participations]
    rooms = []
    if room_ids:
        all_parts = ChatParticipant.query.options(joinedload(ChatParticipant.user)).filter(ChatParticipant.room_id.in_(room_ids)).all()
        parts_by_room = {}
        for pp in all_parts:
            parts_by_room.setdefault(pp.room_id, []).append(pp)

        unread_by_room = dict(
            db.session.query(ChatMessage.room_id, func.count(ChatMessage.id))
            .join(ChatParticipant, and_(ChatParticipant.room_id == ChatMessage.room_id, ChatParticipant.user_id == uid))
            .filter(ChatMessage.room_id.in_(room_ids),
                    ChatMessage.sender_id != uid,
                    ChatMessage.created_at > func.coalesce(ChatParticipant.last_read_at, datetime.min))
            .group_by(ChatMessage.room_id).all()
        )

        max_ids_sub = (db.session.query(func.max(ChatMessage.id))
                       .filter(ChatMessage.room_id.in_(room_ids))
                       .group_by(ChatMessage.room_id).all())
        max_ids = [r[0] for r in max_ids_sub if r[0] is not None]
        last_by_room = {}
        if max_ids:
            for m in ChatMessage.query.filter(ChatMessage.id.in_(max_ids)).all():
                last_by_room[m.room_id] = m

        for p in participations:
            room = p.room
            if not room:
                continue
            last_msg = last_by_room.get(room.id)
            unread = int(unread_by_room.get(room.id, 0))
            others = [pp.user for pp in parts_by_room.get(room.id, []) if pp.user_id != uid and pp.user]
            rooms.append({'room': room, 'last_msg': last_msg, 'unread': unread, 'others': others})
    rooms.sort(key=lambda x: x['last_msg'].created_at if x['last_msg'] else datetime.min, reverse=True)

    users = User.query.filter(User.id != uid, User.is_active_user == True).order_by(User.display_name).all()
    return render_template('chat/list.html', rooms=rooms, users=users)


@bp.route('/room/<int:room_id>')
@login_required
def chat_room(room_id):
    """Chat room — view messages (latest 200, eager loaded)."""
    from sqlalchemy.orm import joinedload
    uid = resolve_user_id()
    room = db.get_or_404(ChatRoom, room_id)
    participant = ChatParticipant.query.filter_by(room_id=room_id, user_id=uid).first()
    if not participant:
        flash(_('Not a member of this chat'), 'error')
        return redirect(url_for('chat.chat_list'))

    participant.last_read_at = now_local()
    msgs_desc = (ChatMessage.query
                 .options(joinedload(ChatMessage.sender))
                 .filter_by(room_id=room_id)
                 .order_by(ChatMessage.id.desc())
                 .limit(200).all())
    messages = list(reversed(msgs_desc))
    for m in messages:
        if m.sender_id != uid:
            try:
                status = json.loads(m.status_json or '{}')
                if status.get(str(uid)) != 'read':
                    status[str(uid)] = 'read'
                    m.status_json = json.dumps(status)
            except (json.JSONDecodeError, ValueError):
                pass
    safe_commit()
    invalidate_unread_cache(uid)

    all_participants = [p.user for p in ChatParticipant.query.options(joinedload(ChatParticipant.user)).filter_by(room_id=room_id).all() if p.user]
    others = [u for u in all_participants if u.id != uid]
    users = User.query.filter(User.id != uid, User.is_active_user == True).order_by(User.display_name).all()

    return render_template('chat/room.html', room=room, messages=messages, others=others,
                          all_participants=all_participants, users=users, participant=participant)


@bp.route('/start/<int:user_id>')
@login_required
def chat_start(user_id):
    """Start a 1:1 chat with a user."""
    uid = resolve_user_id()
    if user_id == uid:
        flash(_('Cannot chat with yourself'), 'error')
        return redirect(url_for('chat.chat_list'))
    other = db.get_or_404(User, user_id)
    room = get_or_create_dm(uid, user_id)
    if not room:
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('chat.chat_list'))
    return redirect(url_for('chat.chat_room', room_id=room.id))


@bp.route('/group/new', methods=['POST'])
@login_required
def chat_group_new():
    """Create a group chat."""
    uid = resolve_user_id()
    name = (request.form.get('name') or '').strip()
    member_ids = request.form.getlist('members')
    if not name:
        flash(_('Group name required'), 'error')
        return redirect(url_for('chat.chat_list'))
    if len(member_ids) < 1:
        flash(_('Select at least one member'), 'error')
        return redirect(url_for('chat.chat_list'))

    room = ChatRoom(name=name, is_group=True, created_by=uid)
    db.session.add(room)
    db.session.flush()

    seen = set()
    if uid is not None:
        db.session.add(ChatParticipant(room_id=room.id, user_id=uid))
        seen.add(uid)
    for mid_raw in member_ids:
        mid = safe_int(mid_raw)
        if mid and mid not in seen:
            seen.add(mid)
            db.session.add(ChatParticipant(room_id=room.id, user_id=mid))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('chat.chat_list'))

    flash(_('Group created'), 'success')
    return redirect(url_for('chat.chat_room', room_id=room.id))


@bp.route('/api/send', methods=['POST'])
@login_required
def api_send():
    """Send a message via AJAX."""
    uid = resolve_user_id()
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not data:
        return jsonify({'error': 'No data'}), 400

    room_id = safe_int(data.get('room_id'))
    body = (data.get('body') or '').strip()
    if not room_id or not body:
        return jsonify({'error': 'Missing room_id or body'}), 400

    participant = ChatParticipant.query.filter_by(room_id=room_id, user_id=uid).first()
    if not participant:
        return jsonify({'error': 'Not a member'}), 403

    msg = ChatMessage(
        room_id=room_id,
        sender_id=uid,
        body=body,
        status_json='{}'
    )
    db.session.add(msg)
    db.session.flush()

    status = {}
    _chat_rows = []
    _other_ids = []
    for p in ChatParticipant.query.filter_by(room_id=room_id).all():
        if p.user_id != uid:
            status[str(p.user_id)] = 'delivered'
            _other_ids.append(p.user_id)
            _chat_rows.append({'user_id': p.user_id, 'title': 'New message',
                'message': f"{current_user.display_name}: {body[:50]}",
                'type': 'chat',
                'link': url_for('chat.chat_room', room_id=room_id)})
    msg.status_json = json.dumps(status)
    participant.last_read_at = now_local()
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    invalidate_unread_cache(uid, *_other_ids)
    create_notifications(_chat_rows)

    return jsonify({
        'ok': True,
        'msg_id': msg.id,
        'created_at': msg.created_at.strftime('%H:%M'),
        'status': status
    })


@bp.route('/api/messages/<int:room_id>')
@login_required
def api_messages(room_id):
    """Get new messages for a room (polling) — no write lock when unchanged."""
    from sqlalchemy.orm import joinedload
    uid = resolve_user_id()
    after_id = safe_int(request.args.get('after', 0)) or 0
    participant = ChatParticipant.query.filter_by(room_id=room_id, user_id=uid).first()
    if not participant:
        return jsonify({'error': 'Not a member'}), 403

    if after_id:
        messages = (ChatMessage.query
                     .options(joinedload(ChatMessage.sender))
                     .filter(ChatMessage.room_id == room_id, ChatMessage.id > after_id)
                     .order_by(ChatMessage.id.asc()).limit(50).all())
    else:
        msgs_desc = (ChatMessage.query
                     .options(joinedload(ChatMessage.sender))
                     .filter_by(room_id=room_id)
                     .order_by(ChatMessage.id.desc()).limit(50).all())
        messages = list(reversed(msgs_desc))

    now = now_local()
    changed = False
    if not participant.last_read_at or (now - participant.last_read_at).total_seconds() > 3:
        participant.last_read_at = now
        changed = True
    uid_key = str(uid)
    for m in messages:
        if m.sender_id != uid:
            try:
                status = json.loads(m.status_json or '{}')
                if status.get(uid_key) != 'read':
                    status[uid_key] = 'read'
                    m.status_json = json.dumps(status)
                    changed = True
            except (json.JSONDecodeError, ValueError):
                pass
    if changed and (db.session.dirty or db.session.modified):
        safe_commit()
        invalidate_unread_cache(uid)

    result = []
    for m in messages:
        try:
            status = json.loads(m.status_json or '{}')
        except (json.JSONDecodeError, ValueError):
            status = {}
        result.append({
            'id': m.id,
            'sender_id': m.sender_id,
            'sender_name': m.sender.display_name if m.sender else '?',
            'body': m.body,
            'created_at': m.created_at.strftime('%H:%M') if m.created_at else '',
            'status': status
        })

    return jsonify({'messages': result})


@bp.route('/api/unread')
@login_required
def api_unread():
    """Get total unread count for badge."""
    uid = resolve_user_id()
    count = get_unread_count(uid) if uid is not None else 0
    return jsonify({'count': count})


@bp.route('/api/rooms/<int:room_id>/add', methods=['POST'])
@login_required
def api_add_member(room_id):
    """Add member to group chat (only room member or admin)."""
    uid = resolve_user_id()
    room = db.get_or_404(ChatRoom, room_id)
    if not room.is_group:
        return jsonify({'error': 'Not a group chat'}), 400
    if not current_user.has_role('admin'):
        caller_p = ChatParticipant.query.filter_by(room_id=room_id, user_id=uid).first()
        if not caller_p:
            return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Invalid JSON'}), 400
    user_id = safe_int(data.get('user_id'))
    if not user_id:
        return jsonify({'error': 'No user_id'}), 400
    existing = ChatParticipant.query.filter_by(room_id=room_id, user_id=user_id).first()
    if existing:
        return jsonify({'ok': True, 'msg': 'Already a member'})
    db.session.add(ChatParticipant(room_id=room_id, user_id=user_id))
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})
