"""Notifications and audit/system/activity logging."""
from flask import request, session
from flask_login import current_user
from models import db, Notification, AuditLog, UserActivityLog, SystemLog, now_local
from schema import safe_commit
import logging
_log = logging.getLogger(__name__)

# Push отправляем в фоне: синхронная отправка (HTTPS к FCM/Apple на каждую
# подписку) блокировала ответ на 5–30 секунд — «кнопки откликаются медленно».
import threading
from concurrent.futures import ThreadPoolExecutor
# Сеть — параллельно (2 потока). БД-обслуживание подписок — ОДИН поток:
# sqlite держит блокировку на запись, и параллельные коммиты из нескольких
# потоков заставляли ждать сохранение заявки (кнопки тормозили на секунды).
_push_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='webpush')
_db_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pushdb')

# ── Кеш push-подписок ─────────────────────────────────────────────
# Подписки меняются редко (пользователь разрешил уведомления на устройстве),
# а читать их из БД при каждом уведомлении = конфликт с записью: фоновый
# SELECT держал sqlite-лок и заставлял ждать сохранение заявки. Теперь
# диспетчеризация push ходит в кеш, БД трогается только при изменении
# подписки или раз в _SUB_TTL секунд.
_SUB_CACHE = {'at': 0.0, 'by_user': {}}
_SUB_TTL = 60.0


def invalidate_push_cache():
    """Вызывать при подписке/отписке — данные в кеше устарели."""
    _SUB_CACHE['at'] = 0.0
    _SUB_CACHE['by_user'] = {}


def _subs_for_users(ids):
    """{user_id: [(sid, endpoint, p256dh, auth, user_id), ...]} — без запроса,
    если кеш свежий."""
    import time as _t
    ids = set(ids)
    fresh = (_t.time() - _SUB_CACHE['at']) < _SUB_TTL
    if fresh and all(i in _SUB_CACHE['by_user'] for i in ids):
        return {i: _SUB_CACHE['by_user'].get(i, []) for i in ids}
    try:
        from models import PushSubscription
        rows = PushSubscription.query.filter(PushSubscription.user_id.in_(list(ids))).all()
        by_user = dict(_SUB_CACHE['by_user']) if fresh else {}
        for i in ids:
            by_user[i] = []
        for s in rows:
            by_user.setdefault(s.user_id, []).append(
                (s.id, s.endpoint, s.p256dh, s.auth, s.user_id))
        _SUB_CACHE['by_user'] = by_user
        _SUB_CACHE['at'] = _t.time()
    except Exception:
        pass
    return {i: _SUB_CACHE['by_user'].get(i, []) for i in ids}


def _user_language(user_id):
    """Язык уведомлений.

    Жёсткое правило (запрос владельца): ВСЕ уведомления — на нидерландском.
    """
    return 'nl'


# ── Единый слой событийных уведомлений (правило владельца 2026-11-21) ──────
# Одно место: «событие → получатели → строка в локали получателя →
# колокольчик + push». Новые события шлют через notify_row/notify_users,
# чтобы не раскидывать правила по модулям.

def notify_row(user_id, title_msgid, build_msg, link, ntype='info'):
    """Строка уведомления в языке получателя (msgid → перевод в force_locale).

    build_msg — строка или callable(_f) для сборки текста в локали.
    """
    from flask_babel import force_locale, gettext as _f
    try:
        lang = _user_language(user_id)
    except Exception:
        lang = 'nl'
    with force_locale(lang):
        title = _f(title_msgid)
        msg = build_msg(_f) if callable(build_msg) else (build_msg or '')
    return {'user_id': user_id, 'title': title, 'message': msg, 'type': ntype, 'link': link}


def mechanic_team_ids(exclude=None, include_admin=True, include_head=True):
    """Кому шлём служебные события: механики + админ + начальник ТС.

    exclude — id, который не должен получить (обычно автор действия).
    """
    from models import User
    from security import is_head_of_ts
    ids = set()
    for u in User.query.filter(User.is_active_user == True).all():
        role = (getattr(u, 'role', '') or '').lower()
        if role == 'technician' or (include_admin and role == 'admin'):
            ids.add(u.id)
        elif include_head:
            try:
                if is_head_of_ts(u):
                    ids.add(u.id)
            except Exception:
                pass
    if exclude:
        ids.discard(exclude)
    return sorted(ids)


def _send_push_job(row, title, message, ntype, link, lang='nl'):
    """Фоновая задача: ТОЛЬКО сетевая отправка (без БД!).

    Любая работа с БД в потоках держит sqlite-лок и тормозит основной
    запрос (было 20–90 сек на сохранение заявки).
    """
    sid, endpoint, p256dh, auth, user_id = row
    res = 'error'
    try:
        from app import app as _app
        from push import send_web_push
        from flask_babel import force_locale, gettext as _t
        with _app.app_context():  # контекст приложения — без БД
            with force_locale(lang):
                res = send_web_push(
                    {'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}},
                    _t(title), _t(message) if message else '', url=link, tag=ntype or 'info')
    except Exception as e:
        res = 'error'
        try:
            _log.warning('PUSH EXC sub=%s: %s', sid, e)
        except Exception:
            pass
    # Сначала служебные действия, потом логирование: print/logger в фоновых
    # потоках на сервере может бросать OSError — и всё после него не выполнится.
    if res == 'dead':
        _db_pool.submit(_cleanup_dead_sub, sid)
    elif res == 'ok':
        _db_pool.submit(_touch_sub, sid)
    if res != 'ok':
        try:
            _log.warning('PUSH %s sub=%s user=%s', res, sid, user_id)
        except Exception:
            pass


def _cleanup_dead_sub(sid):
    try:
        from app import app as _app
        with _app.app_context():
            from models import PushSubscription, db
            PushSubscription.query.filter_by(id=sid).delete(synchronize_session=False)
            db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass


def _touch_sub(sid):
    """Обновить last_used_at подписки — НЕ чаще раза в 5 минут на подписку.

    Раньше писалось при КАЖДОЙ успешной отправке: одна рассылка на 20
    уведомлений × 8 подписок = 160 записей в sqlite, каждая держала блокировку
    и тормозила сохранение заявки. Теперь счётчик в памяти, запись — по троттлингу.
    """
    import time as _t
    now = _t.time()
    last = _TOUCH_LAST.get(sid, 0.0)
    if now - last < 300:
        return
    _TOUCH_LAST[sid] = now
    try:
        from app import app as _app
        with _app.app_context():
            from models import PushSubscription, db, now_local
            PushSubscription.query.filter_by(id=sid).update(
                {'last_used_at': now_local()}, synchronize_session=False)
            db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass


def create_notifications(rows):
    """Пакетная вставка уведомлений — ОДИН commit на всю пачку.

    rows: [{'user_id', 'title', 'message', 'type', 'link'}, ...]
    Раньше каждое уведомление коммитилось отдельно: при создании заявки
    10-12 получателей = 10-12 физических записей на диск.

    Время сохранения — миллисекунды: в запросе делается ТОЛЬКО вставка и один
    commit. Разбор подписок и отправка push уходят в фоновый поток — раньше
    на каждую строку шёл отдельный SELECT подписок (N+1) и диспетчеризация
    стояла в общем запросе.
    """
    if not rows:
        return
    try:
        from models import Notification
        for r in rows:
            if not r.get('user_id'):
                continue
            db.session.add(Notification(
                user_id=r['user_id'], title=r['title'], message=r.get('message') or '',
                type=r.get('type') or 'info', link=r.get('link')))
        safe_commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        return

    # push — целиком в фоне: запрос не ждёт ни чтения подписок, ни сети
    payload = [dict(r) for r in rows]

    def _dispatch_push(_rows):
        try:
            from app import app as _app
            with _app.app_context():
                ids = {r['user_id'] for r in _rows if r.get('user_id')}
                if not ids:
                    return
                # Кеш подписок: без SELECT на каждое уведомление и вообще без
                # обращения к БД (иначе фоновый чтение держал sqlite-лок и
                # тормозил сохранение следующей заявки)
                by_user = _subs_for_users(ids)
                for r in _rows:
                    uid = r.get('user_id')
                    if not uid:
                        continue
                    lang = _user_language(uid)
                    for sub in by_user.get(uid, ()):
                        _push_pool.submit(_send_push_job, sub, r['title'],
                                          r.get('message') or '',
                                          r.get('type'), r.get('link'), lang)
        except Exception as _pe:
            try:
                _log.warning('create_notifications push dispatch: %s', _pe)
            except Exception:
                pass

    try:
        import threading
        threading.Thread(target=_dispatch_push, args=(payload,), daemon=True).start()
    except Exception:
        pass


def create_notification(user_id, title, message, ntype='info', link=None):
    """Создать уведомление (одиночное — одна запись, один commit).

    title/message хранятся как msgid (англ.) — перевод при показе
    на языке текущего пользователя. Push — на языке получателя.
    Директору отдельные события шлют вызывающие маршруты (см. faults.py).
    """
    if not user_id:
        return
    create_notifications([{'user_id': user_id, 'title': title, 'message': message,
                           'type': ntype, 'link': link}])

def log_audit(action, entity_type=None, entity_id=None, details=None, commit=True):
    try:
        from utils import resolve_user_id
        log = AuditLog(
            user_id=resolve_user_id(),
            action=action, entity_type=entity_type, entity_id=entity_id,
            details=details, ip_address=request.remote_addr
        )
        db.session.add(log)
        if commit:
            safe_commit()
    except Exception:
        if commit:
            db.session.rollback()

# ── Журнал активности: потокобезопасный асинхронный буфер ────────
# Запись в user_activity_log уходит в фоновый поток (_db_pool), чтобы
# SQLite INSERT+fsync не задерживал HTTP-ответ пользователю.
_activity_buf = []
_activity_lock = threading.Lock()
_activity_flushed_at = 0.0
_ACTIVITY_MAX_AGE = 5.0      # сек: держим буфер не дольше
_ACTIVITY_MAX_ROWS = 25      # ...или не больше N строк
_ACTIVITY_FLUSHING = False


def log_user_activity(action, page=None, method=None, entity_type=None, entity_id=None, details=None, duration_ms=None, status_code=None):
    """Log user activity (page views, actions, etc.) — потокобезопасно и в фоне."""
    try:
        from flask import has_request_context
        uid = uname = ip = ua = sid = None
        if has_request_context():
            if current_user.is_authenticated:
                from utils import resolve_user_id
                uid = resolve_user_id()
                uname = getattr(current_user, 'username', None)
            ip = request.remote_addr
            ua = str(request.user_agent)[:300] if request.user_agent else None
            sid = session.get('_id', '') if session else None
            page = page or request.path
            method = method or request.method
        row = dict(
            user_id=uid, username=uname, action=action,
            page=page, method=method,
            entity_type=entity_type, entity_id=entity_id, details=details,
            ip_address=ip, user_agent=ua, session_id=sid,
            duration_ms=duration_ms, status_code=status_code,
        )
        global _activity_flushed_at, _ACTIVITY_FLUSHING
        import time as _time
        now = _time.time()
        should_flush = False
        with _activity_lock:
            _activity_buf.append(row)
            if _activity_flushed_at == 0.0:
                _activity_flushed_at = now
            if len(_activity_buf) >= _ACTIVITY_MAX_ROWS or (now - _activity_flushed_at) >= _ACTIVITY_MAX_AGE:
                should_flush = not _ACTIVITY_FLUSHING
                if should_flush:
                    _ACTIVITY_FLUSHING = True
        if should_flush:
            _db_pool.submit(_async_flush_activity)
    except Exception as e:
        print('log_user_activity ERR:', e)


def _async_flush_activity():
    global _ACTIVITY_FLUSHING
    try:
        flush_activity_buffer(force=True)
    finally:
        with _activity_lock:
            _ACTIVITY_FLUSHING = False


def flush_activity_buffer(age=None, rows=None, force=False):
    """Сброс буфера активности в БД одной вставкой + одним commit.

    force=True — сбросить немедленно (бэкап/выгрузка/тесты/фон).
    При ошибке строки ВОЗВРАЩАЮТСЯ в буфер (не теряются).
    """
    global _activity_flushed_at
    import time as _time
    now = _time.time()
    with _activity_lock:
        if not _activity_buf:
            _activity_flushed_at = now
            return 0
        if not force:
            too_many = rows is not None and len(_activity_buf) >= rows
            too_old = age is not None and (now - _activity_flushed_at) >= age and _activity_flushed_at > 0
            if not (too_many or too_old):
                return 0
        batch = _activity_buf[:]
        del _activity_buf[:len(batch)]
        _activity_flushed_at = now
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            _flush_batch(batch)
        else:
            from app import app as _app
            with _app.app_context():
                _flush_batch(batch)
        return len(batch)
    except Exception as e:
        print('flush_activity_buffer ERR:', e)
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass
        with _activity_lock:
            _activity_buf[:0] = batch
            if len(_activity_buf) > 5000:
                del _activity_buf[:-1000]
        return 0


def _flush_batch(batch):
    from models import UserActivityLog, db
    from schema import safe_commit
    if len(batch) == 1:
        db.session.add(UserActivityLog(**batch[0]))
    else:
        db.session.execute(UserActivityLog.__table__.insert(), batch)
    if not safe_commit():
        raise RuntimeError('commit failed')

def log_system(level, category, message, details=None, source=None):
    """Log system events (errors, warnings, info)"""
    try:
        from models import SystemLog
        from utils import resolve_user_id
        log = SystemLog(
            level=level,
            category=category,
            message=message,
            details=details,
            source=source,
            user_id=resolve_user_id(),
            ip_address=request.remote_addr if request else None
        )
        db.session.add(log)
        safe_commit()
    except Exception:
        db.session.rollback()


def _errors_log_path():
    import os
    base = os.path.dirname(os.path.abspath(__file__))
    d = os.path.join(base, 'logs')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, 'errors.log')


def log_exception(exc, category='http', source=None):
    """Сохранить исключение: traceback в файл + запись ERROR в SystemLog."""
    import traceback
    from datetime import datetime
    tb = traceback.format_exc() if exc else ''
    path = request.path if request else '?'
    method = request.method if request else '?'
    user = ''
    try:
        if current_user.is_authenticated:
            user = getattr(current_user, 'username', '') or str(current_user.id)
    except Exception:
        pass
    msg = f'{method} {path}: {type(exc).__name__ if exc else "Exception"}: {exc}'
    details = tb[-4000:] if tb else str(exc)
    try:
        with open(_errors_log_path(), 'a', encoding='utf-8') as f:
            f.write(f"\n[{now_local().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
            f.write(details or '')
            f.write('\n')
    except Exception:
        pass
    try:
        log_system('ERROR', category, msg[:500], details=details, source=source)
    except Exception:
        pass
