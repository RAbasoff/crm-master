# -*- coding: utf-8 -*-
"""Уведомления ProMaster: email + Web Push (SMS полностью удалён).

.env (рядом с программой или в окружении):
  SMTP_HOST=smtp.yandex.ru
  SMTP_PORT=587
  SMTP_USER=robot@domain.ru
  SMTP_PASSWORD=app-password
  SMTP_FROM=robot@domain.ru
  SMTP_TLS=1
  LOG_EMAIL=robot@domain.ru          # куда слать логи (опционально)
"""
import os
import logging
from datetime import datetime
from models import now_local

log = logging.getLogger('app.notify')

def _load_dotenv():
    """Прочитать .env рядом с программой в os.environ (без внешних зависимостей)."""
    try:
        base = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        base = os.getcwd()
    for name in ('.env', '.env.txt'):
        path = os.path.join(base, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    k, v = line.split('=', 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
        except Exception as e:
            log.warning(f'.env load failed: {e}')
        break


_load_dotenv()



def _env(key, default=''):
    return (os.environ.get(key) or default).strip()


def email_configured():
    """Email отключён (2026-12-06: владелец не пользуется почтой)."""
    return False


def send_email(to_addr, subject, body_html):
    """Email отключён — сразу False, без SMTP (раньше timeout 20с вешал ответ)."""
    return False


def _name_of(u):
    return ((getattr(u, 'display_name', '') or '') + ' ' + (getattr(u, 'username', '') or '')).lower()


def fault_notify_recipients():
    """Кому слать уведомления о новой заявке (email):
    механики + начальник ТС + админ + Peter."""
    from models import User
    from security import is_head_of_ts
    result = {}
    for u in User.query.filter(User.is_active_user == True).all():
        n = _name_of(u)
        role = (getattr(u, 'role', '') or '').lower()
        hit_mech = role == 'technician' or any(k in n for k in ('aris', 'aristidis', 'nikita', 'iqbal', 'ruslan', 'abasoff'))
        hit_admin = role == 'admin'
        hit_peter = 'peter' in n or 'petr' in n or 'петр' in n or 'питер' in n
        hit_head = False
        try:
            hit_head = is_head_of_ts(u)
        except Exception:
            pass
        if hit_mech or hit_peter or hit_head or hit_admin:
            result[u.id] = u
    return list(result.values())


def notify_fault_created(fault, mechanics, head_of_ts_users=None):
    """Email отключён (2026-12-06). In-app/push шлёт faults.py."""
    return 0


def notify_fault_done(fault, reporter_user=None, head_users=None):
    """Email отключён (2026-12-06). In-app/push шлёт вызывающий код."""
    return 0




# ─────────────── Получатели: группы Director / механики ───────────────

def group_member_user_ids(group_names):
    """ID пользователей — участников групп ResponsibleGroup (по имени).

    Связь: ResponsibleGroup.members (Verantwoordelijke) -> User.person_id.
    Членство в группе — источник истины: все члены группы получают
    уведомления, даже если аккаунт помечен неактивным.
    """
    from models import ResponsibleGroup, User
    ids = set()
    try:
        groups = ResponsibleGroup.query.filter(
            ResponsibleGroup.name.in_(list(group_names))).all()
        person_ids = [m.id for g in groups for m in g.members]
        if person_ids:
            for u in User.query.filter(User.person_id.in_(person_ids)).all():
                ids.add(u.id)
    except Exception as e:
        log.warning('group_member_user_ids: %s', e)
    return ids


def director_recipients():
    """Директора: все члены группы Director + роль director (активные)."""
    from models import User
    ids = group_member_user_ids(('Director',))
    try:
        for u in User.query.filter(User.role == 'director',
                                   User.is_active_user == True).all():
            ids.add(u.id)
    except Exception:
        pass
    return ids


def technician_recipients():
    """Механики + админы: группа Technician + роли technician/admin (активные)."""
    from models import User
    ids = group_member_user_ids(('Technician',))
    try:
        for u in User.query.filter(User.role.in_(('technician', 'admin')),
                                   User.is_active_user == True).all():
            ids.add(u.id)
    except Exception:
        pass
    return ids


# ─────────────── Ежедневная проверка отправки уведомлений ───────────────

def daily_notify_check(force=False):
    """Самопроверка цепочки уведомлений: библиотека push, живые подписки,
    контрольный push админам. Не чаще 1 раза в 20 часов (воркеров несколько —
    координация через AppSetting). При сбое — уведомление админам.
    """
    from datetime import timedelta
    from models import AppSetting, PushSubscription, User, db
    from logs import create_notification
    now = now_local()
    try:
        rec = AppSetting.query.get('notify_daily_check_at')
        last = None
        if rec and rec.value:
            try:
                last = datetime.fromisoformat(rec.value)
            except Exception:
                last = None
        if not force and last and (now - last) < timedelta(hours=20):
            return None
        if rec:
            rec.value = now.isoformat(timespec='seconds')
        else:
            db.session.add(AppSetting(
                key='notify_daily_check_at',
                value=now.isoformat(timespec='seconds')))
        db.session.commit()
    except Exception as e:
        log.warning('daily_notify_check guard: %s', e)
        return None

    problems = []
    try:
        import push  # noqa: F401  — добавляет user-site в sys.path (воркеры uWSGI не видят его)
        import pywebpush  # noqa: F401
    except Exception as e:
        problems.append('pywebpush: %s' % e)

    subs = []
    try:
        subs = PushSubscription.query.all()
        if not subs:
            problems.append('geen push-abonnementen')
    except Exception as e:
        problems.append('abonnementen: %s' % e)

    sent_ok = sent_err = 0
    try:
        from push import send_web_push
        admin_ids = {u.id for u in User.query.filter(User.role == 'admin').all()}
        for s in subs:
            if s.user_id not in admin_ids:
                continue
            res = send_web_push(
                {'endpoint': s.endpoint, 'keys': {'p256dh': s.p256dh, 'auth': s.auth}},
                'Dagelijkse notificatietest',
                'Automatische controle: meldingen werken.',
                url='/notifications', tag='info')
            if res == 'ok':
                sent_ok += 1
            else:
                sent_err += 1
    except Exception as e:
        problems.append('push: %s' % e)
        sent_err += 1
    if sent_err:
        problems.append('push-fouten: %d' % sent_err)

    status = 'ok subs=%d test-ok=%d' % (len(subs), sent_ok) if not problems \
        else 'FAIL: ' + '; '.join(problems)
    try:
        rec = AppSetting.query.get('notify_daily_check')
        if rec:
            rec.value = status[:190]
        else:
            db.session.add(AppSetting(key='notify_daily_check', value=status[:190]))
        db.session.commit()
    except Exception:
        pass
    if problems:
        log.warning('NOTIFY DAILY CHECK: %s', status)
        try:
            for u in User.query.filter(User.role == 'admin',
                                       User.is_active_user == True).all():
                create_notification(u.id, 'Notification check failed',
                                    status[:300], 'warning', '/notifications')
        except Exception:
            pass
    else:
        log.info('NOTIFY DAILY CHECK: %s', status)
    return status


def start_daily_check(initial_delay=120):
    """Фоновый цикл: самопроверки с расписанием внутри (штампы/троттлинг).

    Тик раз в 10 минут (не в час): все задачи самотроттлятся, а частый тик
    даёт догон ночной проверки сразу после пробуждения воркера — без
    внешней задачи PA Tasks."""
    import threading
    import time

    def _loop():
        time.sleep(initial_delay)
        while True:
            try:
                from app import app as _app
                with _app.app_context():
                    try:
                        daily_notify_check()
                    except Exception as e:
                        log.warning('NOTIFY DAILY CHECK loop: %s', e)
                    try:
                        # износ ножей >= 85% — напоминание техслужбе (раз в 3 часа внутри)
                        from utils import check_tool_wear_notifications
                        check_tool_wear_notifications()
                    except Exception as e:
                        log.warning('TOOL WEAR CHECK loop: %s', e)
                    try:
                        # бэкап БД по расписанию (12:30 и 23:30) + ночная проверка 02:30
                        from app import scheduled_backup, nightly_self_check, weekly_offsite_backup
                        scheduled_backup()
                        weekly_offsite_backup()
                        nightly_self_check()
                    except Exception as e:
                        log.warning('SCHEDULED BACKUP: %s', e)
                    try:
                        # ночная оптимизация БД + отчёт (как проверка уведомлений)
                        from night_optimize import run_night_optimize
                        run_night_optimize()
                    except Exception as e:
                        log.warning('NIGHT OPTIMIZE: %s', e)
            except Exception as e:
                log.warning('daily check ctx: %s', e)
            time.sleep(60 * 10)

    try:
        threading.Thread(target=_loop, daemon=True).start()
    except Exception as e:
        log.warning('start_daily_check: %s', e)


def maybe_email_logs():
    """Email отключён (2026-12-06)."""
    return False
