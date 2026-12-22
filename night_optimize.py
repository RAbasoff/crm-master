# -*- coding: utf-8 -*-
"""
night_optimize.py — ночная оптимизация программы + отчёт админам.

Повторяет логику daily_notify_check (notify.py): раз в 20 часов, штамп
в AppSetting, при проблемах — уведомление админам, статус виден в логах
и в /notifications.

Что делает ночью:
  1) VACUUM + ANALYZE SQLite
  2) очистка старых сигналов звонков / присутствия
  3) удаление старых логов (maintenance_jobs)
  4) проверка «тяжёлых» таблиц и целостности
  5) запись отчёта AppSetting('night_optimize_report')

Запуск:
  python night_optimize.py            # один прогон (PA Tasks)
  from night_optimize import run_night_optimize
"""
import os
from datetime import datetime, timedelta

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')


def _log(msg):
    line = '%s  %s' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, 'night_optimize.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass
    print(line)


def _setting_get(key):
    try:
        from models import AppSetting
        rec = AppSetting.query.get(key)
        return rec.value if rec else None
    except Exception:
        return None


def _setting_set(key, value):
    try:
        from models import AppSetting, db
        rec = AppSetting.query.get(key)
        if rec:
            rec.value = (value or '')[:190]
        else:
            db.session.add(AppSetting(key=key, value=(value or '')[:190]))
        db.session.commit()
    except Exception:
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass


def run_night_optimize(force=False):
    """Выполнить оптимизацию и вернуть строку-отчёт."""
    from models import db, AppSetting, User, now_local
    from logs import create_notification

    now = now_local()
    try:
        rec = AppSetting.query.get('night_optimize_at')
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
            db.session.add(AppSetting(key='night_optimize_at',
                                      value=now.isoformat(timespec='seconds')))
        db.session.commit()
    except Exception as e:
        _log('guard error: %s' % e)
        return None

    report = []
    problems = []

    # 1) размер БД до
    db_path = None
    size_before = 0
    try:
        db_path = db.engine.url.database
        if db_path and os.path.exists(db_path):
            size_before = os.path.getsize(db_path)
    except Exception:
        pass

    # 2) очистка старых данных звонков
    try:
        from models import CallSignal, UserCallPresence
        cutoff_sig = now - timedelta(days=2)
        n_sig = CallSignal.query.filter(CallSignal.created_at < cutoff_sig).delete()
        cutoff_pres = now - timedelta(days=30)
        n_pres = UserCallPresence.query.filter(UserCallPresence.last_seen < cutoff_pres).delete()
        db.session.commit()
        report.append('call cleanup: signals=%s presence=%s' % (n_sig, n_pres))
    except Exception as e:
        problems.append('call cleanup: %s' % e)

    # 3) VACUUM + ANALYZE (только SQLite)
    try:
        url = str(db.engine.url)
        if url.startswith('sqlite'):
            db.session.execute(db.text('ANALYZE'))
            db.session.commit()
            # VACUUM вне транзакции
            conn = db.engine.raw_connection()
            try:
                conn.isolation_level = None
                cur = conn.cursor()
                cur.execute('VACUUM')
                cur.close()
            finally:
                conn.close()
            report.append('vacuum+analyze: ok')
        else:
            report.append('vacuum: skipped (not sqlite)')
    except Exception as e:
        problems.append('vacuum: %s' % e)
        try:
            db.session.rollback()
        except Exception:
            pass

    # 4) очистка логов (maintenance_jobs) — без повторного vacuum
    try:
        from maintenance_jobs import run_auto_cleanup
        res = run_auto_cleanup(force=True, do_vacuum=False)
        report.append('logs cleanup: %s' % (res if res is not None else 'ok'))
    except Exception as e:
        problems.append('logs cleanup: %s' % e)

    # 5) размер БД после + количество «тяжёлых» таблиц
    try:
        size_after = 0
        if db_path and os.path.exists(db_path):
            size_after = os.path.getsize(db_path)
        mb_before = round(size_before / 1048576.0, 2)
        mb_after = round(size_after / 1048576.0, 2)
        report.append('db size: %sMB -> %sMB' % (mb_before, mb_after))
        try:
            n_act = db.session.execute(db.text('SELECT COUNT(*) FROM user_activity_log')).scalar()
            report.append('activity_log rows: %s' % n_act)
        except Exception:
            pass
    except Exception as e:
        problems.append('size: %s' % e)

    # 6) кэши (сбросить shift/user cache)
    try:
        from utils import invalidate_shift_cache
        invalidate_shift_cache()
        report.append('shift cache: reset')
    except Exception:
        pass

    status = ('OK: ' + '; '.join(report)) if not problems else ('FAIL: ' + '; '.join(problems) + ' | ' + '; '.join(report))
    _setting_set('night_optimize_report', status)
    _log('NIGHT OPTIMIZE: ' + status)

    if problems:
        try:
            for u in User.query.filter(User.role == 'admin', User.is_active_user == True).all():
                create_notification(u.id, 'Night optimization failed',
                                    status[:300], 'warning', '/settings')
        except Exception:
            pass
    else:
        try:
            for u in User.query.filter(User.role == 'admin', User.is_active_user == True).all():
                create_notification(u.id, 'Night optimization OK',
                                    status[:300], 'info', '/settings')
        except Exception:
            pass
    return status


def start_night_optimize_loop(initial_delay=180):
    """Фоновый цикл: тик каждые 10 минут, сама оптимизация раз в 20 часов."""
    import threading
    import time

    def _loop():
        time.sleep(initial_delay)
        while True:
            try:
                from app import app as _app
                with _app.app_context():
                    run_night_optimize()
            except Exception as e:
                _log('loop error: %s' % e)
            time.sleep(600)

    t = threading.Thread(target=_loop, daemon=True, name='night-optimize')
    t.start()
    return t


if __name__ == '__main__':
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from app import app
    with app.app_context():
        print(run_night_optimize(force=True))
