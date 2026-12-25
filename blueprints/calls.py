# -*- coding: utf-8 -*-
"""
calls.py — WebRTC-звонки между пользователями CRM (LAN + интернет).

Сигналинг хранится в БД (call_signal), т.к. на PA несколько uWSGI-воркеров.
Голос идёт напрямую peer-to-peer (WebRTC), сервер только сводит адреса.
"""
import json
from datetime import datetime, timedelta

from flask import Blueprint, request, render_template, jsonify
from flask_login import login_required, current_user
from flask_babel import gettext as _
from flask_wtf.csrf import generate_csrf
from sqlalchemy import func

from models import db, User, UserCallPresence, CallSignal, CallLog, now_local
from utils import resolve_user_id, safe_commit, safe_int, role_required

bp = Blueprint('calls', __name__)
_PUSHED_CALLS = {}


def _uid():
    return safe_int(resolve_user_id() or getattr(current_user, 'id', None))


def _touch_presence(user_id, in_call=None, call_with=None, client='web'):
    now = now_local()
    row = UserCallPresence.query.filter_by(user_id=user_id).first()
    if not row:
        row = UserCallPresence(user_id=user_id)
        db.session.add(row)
        row.last_seen = now
        row.client = client or 'web'
        if in_call is not None:
            row.in_call = bool(in_call)
            row.call_with = call_with
        return True
    new_client = client or row.client or 'web'
    new_in_call = row.in_call if in_call is None else bool(in_call)
    new_call_with = row.call_with if in_call is None else call_with
    fresh = bool(row.last_seen and (now - row.last_seen).total_seconds() < 10)
    if (fresh and row.client == new_client and row.in_call == new_in_call and row.call_with == new_call_with):
        return False
    row.last_seen = now
    row.client = new_client
    row.in_call = new_in_call
    row.call_with = new_call_with
    return True


@bp.route('/calls')
@login_required
def calls_page():
    """Страница звонков: онлайн, история, виджет вызова."""
    return render_template('calls.html')


@bp.route('/calls/api/users')
@login_required
def api_users():
    """Список пользователей + онлайн-статус."""
    me = _uid()
    now = now_local()
    online_rows = {
        p.user_id: p for p in UserCallPresence.query.filter(
            UserCallPresence.last_seen >= now - timedelta(seconds=65)
        ).all()
    }
    stale_call_cutoff = now - timedelta(minutes=5)
    out = []
    for u in User.query.filter(User.is_active_user == True).order_by(User.display_name, User.username).all():
        if u.id == me:
            continue
        pres = online_rows.get(u.id)
        is_in_call = bool(pres and pres.in_call and pres.last_seen and pres.last_seen >= stale_call_cutoff)
        out.append({
            'id': u.id,
            'name': u.display_name or u.username,
            'role': u.role,
            'online': bool(pres),
            'in_call': is_in_call,
            'call_with': pres.call_with if (pres and is_in_call) else None,
            'last_seen': pres.last_seen.isoformat(timespec='seconds') if pres else None,
        })
    # история последних 30
    history = []
    try:
        rows = (CallLog.query
                .filter((CallLog.from_user == me) | (CallLog.to_user == me))
                .order_by(CallLog.started_at.desc()).limit(30).all())
        names = {u.id: (u.display_name or u.username) for u in User.query.all()}
        for c in rows:
            other = c.to_user if c.from_user == me else c.from_user
            history.append({
                'id': c.id,
                'call_id': c.call_id,
                'with': names.get(other, '?'),
                'direction': 'out' if c.from_user == me else 'in',
                'kind': c.kind,
                'status': c.status,
                'started_at': c.started_at.isoformat(timespec='seconds') if c.started_at else None,
                'duration_sec': c.duration_sec or 0,
            })
    except Exception:
        pass
    return jsonify({'ok': True, 'users': out, 'history': history, 'me': me})


@bp.route('/calls/api/heartbeat', methods=['POST'])
@login_required
def api_heartbeat():
    """Пульс присутствия (раз в ~20-25с)."""
    data = request.get_json(silent=True) or {}
    me = _uid()
    if not me:
        return jsonify({'ok': False, 'error': 'no user id'}), 400
    in_call = data.get('in_call')
    call_with = safe_int(data.get('call_with')) if in_call else None
    dirty = _touch_presence(me, in_call=in_call, call_with=call_with,
                            client=data.get('client') or 'web')
    if dirty and not safe_commit():
        return jsonify({'ok': False}), 500
    return jsonify({'ok': True, 'now': now_local().isoformat(timespec='seconds')})


@bp.route('/calls/api/signal', methods=['POST'])
@login_required
def api_signal_send():
    """Отправить сигнал (offer/answer/ice/ring/accept/reject/hangup/busy)."""
    data = request.get_json(silent=True) or {}
    me = _uid()
    to_user = safe_int(data.get('to_user'))
    kind = (data.get('kind') or '').strip()
    call_id = (data.get('call_id') or '').strip()
    if not me or not to_user or kind not in ('offer', 'answer', 'ice', 'ring', 'accept', 'reject', 'hangup', 'busy'):
        return jsonify({'ok': False, 'error': 'bad request'}), 400
    if not call_id:
        call_id = 'c%d_%d' % (me or 0, int(datetime.utcnow().timestamp() * 1000) % 10**9)
    payload = data.get('payload')
    if payload is not None and not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    sig = CallSignal(call_id=call_id, from_user=me, to_user=to_user, kind=kind, payload=payload)
    db.session.add(sig)
    # статус звонка в presence
    if kind in ('offer', 'ring', 'accept'):
        _touch_presence(me, in_call=True, call_with=to_user)
    elif kind in ('hangup', 'reject', 'busy'):
        _touch_presence(me, in_call=False, call_with=None)
    if not safe_commit():
        return jsonify({'ok': False}), 500
    if kind == 'ring' and not data.get('no_push'):
        # Нативный Web Push на телефон (iPhone PWA / Android): системная вибрация и звук даже в фоне
        now_ts = datetime.utcnow().timestamp()
        # Чистим старые записи анти-дубля
        if len(_PUSHED_CALLS) > 200:
            cutoff_p = now_ts - 300
            for k in [k for k, v in _PUSHED_CALLS.items() if v < cutoff_p]:
                _PUSHED_CALLS.pop(k, None)
        if _PUSHED_CALLS.get(call_id, 0) < now_ts - 15:
            _PUSHED_CALLS[call_id] = now_ts
            caller = db.session.get(User, me) if me else None
            caller_name = (caller.display_name or caller.username) if caller else 'ProMaster'
            is_vid = bool(isinstance(data.get('payload'), dict) and data.get('payload').get('video'))
            title_p = '📹 Входящий видеозвонок' if is_vid else '📞 Входящий звонок'
            body_p = f'{caller_name} звонит вам (ProMaster)'
            to_uid = to_user
            cid = call_id
            from flask import current_app
            _app = current_app._get_current_object()
            import threading
            def _send_call_push(_a=_app, uid=to_uid, t=title_p, b=body_p, c=cid):
                try:
                    with _a.app_context():
                        from push import push_to_user
                        push_to_user(
                            uid, t, b, url='/', tag=f'promaster-call-{c}',
                            vibrate=[400, 150, 400, 150, 400, 150, 600], renotify=True
                        )
                except Exception:
                    pass
            try:
                threading.Thread(target=_send_call_push, name='call-push', daemon=True).start()
            except Exception:
                pass
    return jsonify({'ok': True, 'call_id': call_id, 'id': sig.id})


@bp.route('/calls/api/signal')
@login_required
def api_signal_poll():
    """Получить новые сигналы для текущего пользователя."""
    me = _uid()
    if not me:
        return jsonify({'ok': False, 'error': 'no user id'}), 400
    now = now_local()
    since = safe_int(request.args.get('since_id')) or 0
    latest_id = db.session.query(func.max(CallSignal.id)).filter(CallSignal.to_user == me).scalar() or 0
    q = CallSignal.query.filter(CallSignal.to_user == me)
    if since <= 0:
        # При загрузке страницы отдаём только свежие недоставленные (не старше 90с),
        # чтобы не звонить повторно по старым вызовам.
        q = q.filter(
            CallSignal.id <= latest_id,
            CallSignal.delivered_at.is_(None),
            CallSignal.created_at >= now - timedelta(seconds=90),
        )
    else:
        q = q.filter(
            CallSignal.id > since,
            CallSignal.created_at >= now - timedelta(minutes=10),
        )
    rows = q.order_by(CallSignal.id.asc()).limit(50).all()
    out = []
    if rows:
        names = {u.id: (u.display_name or u.username) for u in User.query.all()}
        for s in rows:
            try:
                payload = json.loads(s.payload) if s.payload else None
            except Exception:
                payload = s.payload
            out.append({
                'id': s.id,
                'call_id': s.call_id,
                'from_user': s.from_user,
                'from_name': names.get(s.from_user, '?'),
                'kind': s.kind,
                'payload': payload,
                'at': s.created_at.isoformat(timespec='seconds') if s.created_at else None,
            })
            s.delivered_at = now
        safe_commit()
    return jsonify({
        'ok': True,
        'signals': out,
        'now': now.isoformat(timespec='seconds'),
        'me': me,
        'latest_id': latest_id,
        'csrf_token': generate_csrf(),
    })


@bp.route('/calls/api/log', methods=['POST'])
@login_required
def api_call_log():
    """Записать завершённый/пропущенный звонок."""
    data = request.get_json(silent=True) or {}
    me = _uid()
    other = safe_int(data.get('to_user') or data.get('from_user'))
    call_id = (data.get('call_id') or '').strip() or ('c%d' % int(datetime.utcnow().timestamp()))
    if not me or not other:
        return jsonify({'ok': False, 'error': 'no user'}), 400
    direction = 'out' if data.get('direction', 'out') == 'out' else 'in'
    from_u = me if direction == 'out' else other
    to_u = other if direction == 'out' else me
    status = (data.get('status') or 'completed').strip()
    if status not in ('completed', 'missed', 'rejected', 'failed', 'busy'):
        status = 'completed'
    # Защита от дублей в истории (например, при reject с двух сторон)
    if call_id:
        dup = CallLog.query.filter_by(call_id=call_id, from_user=from_u, to_user=to_u, status=status).first()
        if dup:
            _touch_presence(me, in_call=False, call_with=None)
            return jsonify({'ok': True, 'id': dup.id})
    rec = CallLog(
        call_id=call_id,
        from_user=from_u,
        to_user=to_u,
        kind=(data.get('kind') or 'audio'),
        status=status,
        duration_sec=safe_int(data.get('duration_sec')) or 0,
        ended_at=now_local(),
    )
    db.session.add(rec)
    # сбросить in_call
    _touch_presence(me, in_call=False, call_with=None)
    if not safe_commit():
        return jsonify({'ok': False}), 500
    return jsonify({'ok': True, 'id': rec.id})


@bp.route('/calls/api/cleanup', methods=['POST'])
@login_required
def api_cleanup():
    """Удалить старые сигналы (держать таблицу чистой)."""
    me = _uid()
    if not current_user.has_role('admin'):
        return jsonify({'ok': False}), 403
    days = safe_int((request.get_json(silent=True) or {}).get('days')) or 2
    cutoff = now_local() - timedelta(days=days)
    n = CallSignal.query.filter(CallSignal.created_at < cutoff).delete()
    safe_commit()
    return jsonify({'ok': True, 'deleted': n})
