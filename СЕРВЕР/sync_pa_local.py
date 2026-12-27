"""Синхронизация базы данных между локальной версией (D:\\ИИ\\CRM_Мастерская) и боевым сервером PythonAnywhere.

Использование:
    python СЕРВЕР/sync_pa_local.py status         — сравнить локальную БД и БД на PA (только чтение)
    python СЕРВЕР/sync_pa_local.py pull           — скачать свежую БД с PA в локальную (с автобэкапом и проверкой)
    python СЕРВЕР/sync_pa_local.py push           — загрузить локальную БД на PA (с автобэкапами и защитой от потери данных)
    python СЕРВЕР/sync_pa_local.py pull --force   — принудительно заменить локальную БД даже при меньшем числе записей на PA
    python СЕРВЕР/sync_pa_local.py push --force   — принудительно заменить БД на PA даже при меньшем числе записей локально

Правило проекта (2026-12-27):
    Локальная база (instance/werkplaats.db) и боевая база на PA (/home/rabasoff/crm-master/instance/werkplaats.db)
    должны быть идентичны. Сначала работаем и проверяем локально, затем синхронизируем с PA.
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_DB = os.path.join(PROJECT_DIR, "instance", "werkplaats.db")
BACKUP_DIR = os.path.join(PROJECT_DIR, "backups")
PA_HOST = "rabasoff@ssh.pythonanywhere.com"
PA_DB = "/home/rabasoff/crm-master/instance/werkplaats.db"
PA_WSGI = "/var/www/rabasoff_pythonanywhere_com_wsgi.py"

KEY_TABLES = [
    "warehouse_item",
    "warehouse_group",
    "warehouse_movement",
    "contractor",
    "machine",
    "fault_report",
    "technical_work_order",
    "maintenance_record",
    "plan_production",
    "user",
]


def inspect_db(path):
    """Read integrity check and row counts for key tables (non-destructive)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tbls = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        counts = {}
        for t in KEY_TABLES:
            if t in tbls:
                try:
                    if t == "warehouse_item":
                        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()}
                        if "is_deleted" in cols:
                            counts[t] = conn.execute(f"SELECT count(*) FROM {t} WHERE coalesce(is_deleted,0)=0").fetchone()[0]
                        else:
                            counts[t] = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    else:
                        counts[t] = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                except Exception:
                    counts[t] = -1
            else:
                counts[t] = -1
        cats = 0
        if "warehouse_item" in tbls:
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(warehouse_item)").fetchall()}
                where = "coalesce(is_deleted,0)=0 AND " if "is_deleted" in cols else ""
                cats = conn.execute(f"SELECT count(DISTINCT categorie) FROM warehouse_item WHERE {where}categorie IS NOT NULL AND categorie!=''").fetchone()[0]
            except Exception:
                cats = -1
        counts["warehouse_categories"] = cats
        return {
            "integrity": integrity,
            "size": os.path.getsize(path),
            "counts": counts,
        }
    finally:
        conn.close()


def inspect_pa_db():
    """Read-only inspection of PA production database over SSH."""
    code = (
        "import sqlite3, json, os\n"
        f"p = {PA_DB!r}\n"
        "c = sqlite3.connect(f'file:{p}?mode=ro', uri=True)\n"
        "ic = c.execute('PRAGMA integrity_check').fetchone()[0]\n"
        "tbls = {r[0] for r in c.execute('SELECT name FROM sqlite_master WHERE type=\"table\"').fetchall()}\n"
        f"tables = {KEY_TABLES!r}\n"
        "counts = {}\n"
        "for t in tables:\n"
        "    if t in tbls:\n"
        "        if t == 'warehouse_item':\n"
        "            cols = {r[1] for r in c.execute(f'PRAGMA table_info({t})').fetchall()}\n"
        "            q = f'SELECT count(*) FROM {t} WHERE coalesce(is_deleted,0)=0' if 'is_deleted' in cols else f'SELECT count(*) FROM {t}'\n"
        "            counts[t] = c.execute(q).fetchone()[0]\n"
        "        else:\n"
        "            counts[t] = c.execute(f'SELECT count(*) FROM {t}').fetchone()[0]\n"
        "    else:\n"
        "        counts[t] = -1\n"
        "cats = 0\n"
        "if 'warehouse_item' in tbls:\n"
        "    cols = {r[1] for r in c.execute('PRAGMA table_info(warehouse_item)').fetchall()}\n"
        "    where = 'coalesce(is_deleted,0)=0 AND ' if 'is_deleted' in cols else ''\n"
        "    cats = c.execute(f'SELECT count(DISTINCT categorie) FROM warehouse_item WHERE {where}categorie IS NOT NULL AND categorie!=\"\"').fetchone()[0]\n"
        "counts['warehouse_categories'] = cats\n"
        "print(json.dumps({'integrity': ic, 'size': os.path.getsize(p), 'counts': counts}))\n"
    )
    res = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", PA_HOST, "python3.10", "-"],
        input=code.encode("utf-8"),
        capture_output=True,
        check=True,
    )
    out = res.stdout.decode("utf-8", errors="replace").strip()
    # Last non-empty JSON line (SSH banner may precede it)
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            import json
            return json.loads(line)
    raise RuntimeError(f"Не удалось прочитать ответ от PA:\n{out}\n{res.stderr.decode('utf-8', errors='replace')}")


def format_report(loc_info, pa_info):
    print("\n" + "=" * 74)
    print("СРАВНЕНИЕ БАЗЫ: ЛОКАЛЬНАЯ vs PYTHONANYWHERE")
    print("=" * 74)
    print(f"{'Таблица':<24} | {'Локально':>10} | {'PA сервер':>10} | Статус")
    print("-" * 74)
    all_match = True
    keys = list(loc_info["counts"].keys())
    for k in keys:
        lv = loc_info["counts"].get(k, -1)
        pv = pa_info["counts"].get(k, -1)
        same = (lv == pv)
        if not same:
            all_match = False
        mark = "OK (идентично)" if same else "РАСХОЖДЕНИЕ"
        print(f"{k:<24} | {lv:>10} | {pv:>10} | {mark}")
    print("-" * 74)
    print(f"Размер БД: локально {loc_info['size']:,} байт (integrity={loc_info['integrity']}) | "
          f"PA {pa_info['size']:,} байт (integrity={pa_info['integrity']})")
    print("ИТОГ:", "БАЗЫ ИДЕНТИЧНЫ" if all_match else "ЕСТЬ РАСХОЖДЕНИЯ — выполните pull или push!")
    print("=" * 74 + "\n")
    return all_match


def backup_local_db(tag):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(BACKUP_DIR, f"werkplaats_{tag}_{ts}.db")
    src = sqlite3.connect(LOCAL_DB)
    dst = sqlite3.connect(bak)
    src.backup(dst)
    dst.close()
    src.close()
    print(f"[OK] Локальный бэкап создан: {bak} ({os.path.getsize(bak):,} байт)")
    return bak


def stop_local_server():
    subprocess.run(
        ["powershell", "-Command",
         "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
        capture_output=True,
    )
    import time
    time.sleep(0.6)


def start_local_server():
    subprocess.Popen(
        [sys.executable, "run_server.py"],
        cwd=PROJECT_DIR,
        creationflags=0x00000008 | 0x00000200,
        close_fds=True,
    )
    import time, urllib.request
    for _ in range(25):
        try:
            r = urllib.request.urlopen("http://127.0.0.1:8080/login", timeout=2)
            if r.status == 200:
                print("[OK] Локальный сервер http://127.0.0.1:8080 перезапущен (200 OK)")
                return
        except Exception:
            time.sleep(0.4)
    print("[WARN] Локальный сервер :8080 не ответил за 10 сек, проверьте вручную.")


def sync_pull(force=False, restart_server=True):
    """Скачать боевую БД с PythonAnywhere -> локальную instance/werkplaats.db."""
    print("=== СИНХРОНИЗАЦИЯ: PA -> ЛОКАЛЬНАЯ (pull) ===")
    loc_info = inspect_db(LOCAL_DB) if os.path.exists(LOCAL_DB) else None
    pa_info = inspect_pa_db()
    print(f"PA БД: {pa_info['size']:,} байт, warehouse_item={pa_info['counts']['warehouse_item']}, warehouse_group={pa_info['counts']['warehouse_group']}, integrity={pa_info['integrity']}")
    assert pa_info["integrity"] == "ok", f"БД на PA повреждена: {pa_info['integrity']}"

    if loc_info and not force:
        for crit in ("warehouse_item", "warehouse_group", "machine"):
            if loc_info["counts"].get(crit, 0) > pa_info["counts"].get(crit, 0):
                print(f"[ЗАЩИТА ОТ ПОТЕРИ] В локальной базе {crit}={loc_info['counts'][crit]}, а на PA={pa_info['counts'][crit]}! "
                      f"Отмена. Если хотите перезаписать локальную базу с PA, добавьте --force.")
                sys.exit(2)

    if os.path.exists(LOCAL_DB):
        backup_local_db("pre_pa_pull")

    tmp_db = os.path.join(tempfile.gettempdir(), "pa_pull_sync.db")
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    print("[..] Скачиваю актуальную БД с PythonAnywhere...")
    subprocess.check_call(["scp", "-o", "BatchMode=yes", f"{PA_HOST}:{PA_DB}", tmp_db])
    dl_info = inspect_db(tmp_db)
    assert dl_info["integrity"] == "ok", f"Скачанная БД повреждена: {dl_info['integrity']}"

    stop_local_server()
    for ext in ("-wal", "-shm"):
        p = LOCAL_DB + ext
        if os.path.exists(p):
            os.remove(p)
    os.makedirs(os.path.dirname(LOCAL_DB), exist_ok=True)
    shutil.copy2(tmp_db, LOCAL_DB)
    os.remove(tmp_db)
    print("[OK] Локальная instance/werkplaats.db обновлена с PA!")

    new_loc_info = inspect_db(LOCAL_DB)
    format_report(new_loc_info, pa_info)
    if restart_server:
        start_local_server()


def sync_push(force=False):
    """Загрузить локальную БД на PythonAnywhere (с автобэкапом на PA и защитой от потери данных)."""
    print("=== СИНХРОНИЗАЦИЯ: ЛОКАЛЬНАЯ -> PA (push) ===")
    assert os.path.exists(LOCAL_DB), f"Локальная БД не найдена: {LOCAL_DB}"
    loc_info = inspect_db(LOCAL_DB)
    pa_info = inspect_pa_db()
    assert loc_info["integrity"] == "ok", f"Локальная БД повреждена: {loc_info['integrity']}"

    if not force:
        for crit in ("warehouse_item", "warehouse_group", "machine"):
            if loc_info["counts"].get(crit, 0) < pa_info["counts"].get(crit, 0):
                print(f"[ЗАЩИТА ОТ ПОТЕРИ] В локальной базе {crit}={loc_info['counts'][crit]}, а на PA={pa_info['counts'][crit]}! "
                      f"Отправка остановлена, чтобы не стереть данные на PA. Если уверены, добавьте --force.")
                sys.exit(2)

    # 1. Consistent snapshot of local DB via SQLite online backup API
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap = os.path.join(BACKUP_DIR, f"werkplaats_pre_pa_push_{ts}.db")
    src = sqlite3.connect(LOCAL_DB)
    dst = sqlite3.connect(snap)
    src.backup(dst)
    dst.close()
    src.close()
    print(f"[OK] Локальный бэкап/снимок создан: {snap} ({os.path.getsize(snap):,} байт)")

    # 2. Pre-deploy backup on PA before replacing
    print("[..] Создаю резервную копию текущей БД на PythonAnywhere...")
    pa_bak_cmd = (
        "import shutil, os, sqlite3; "
        "ts = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M'); "
        "os.makedirs('/home/rabasoff/backups', exist_ok=True); "
        "c = sqlite3.connect('/home/rabasoff/crm-master/instance/werkplaats.db'); "
        "d = sqlite3.connect(f'/home/rabasoff/backups/werkplaats_{ts}_presync.db'); "
        "c.backup(d); d.close(); c.close(); "
        f"print('PA backup OK:', f'/home/rabasoff/backups/werkplaats_{ts}_presync.db')"
    )
    subprocess.check_call(["ssh", "-o", "BatchMode=yes", PA_HOST, "python3.10", "-c", pa_bak_cmd])

    # 3. Upload snapshot to temp file on PA, verify integrity, replace atomically, reload web app
    remote_tmp = "/home/rabasoff/werkplaats_sync_upload.db"
    print("[..] Загружаю локальную БД на PythonAnywhere...")
    subprocess.check_call(["scp", "-o", "BatchMode=yes", snap, f"{PA_HOST}:{remote_tmp}"])

    swap_cmd = (
        "import sqlite3, os, shutil; "
        f"ic = sqlite3.connect({remote_tmp!r}).execute('PRAGMA integrity_check').fetchone()[0]; "
        "assert ic == 'ok', f'Integrity fail: {ic}'; "
        f"shutil.copy2({remote_tmp!r}, {PA_DB!r}); "
        f"os.remove({remote_tmp!r}); "
        f"open({PA_WSGI!r}, 'a').close(); "
        "print('PA DB replaced & WSGI reloaded OK')"
    )
    subprocess.check_call(["ssh", "-o", "BatchMode=yes", PA_HOST, "python3.10", "-c", swap_cmd])
    print("[OK] Боевая БД на PA обновлена и приложение перезапущено!")

    new_pa_info = inspect_pa_db()
    format_report(inspect_db(LOCAL_DB), new_pa_info)


def main():
    ap = argparse.ArgumentParser(description="Синхронизация БД между локальной версией и PythonAnywhere")
    ap.add_argument("action", choices=["status", "pull", "push"], help="status | pull (PA->local) | push (local->PA)")
    ap.add_argument("--force", action="store_true", help="Разрешить перезапись даже при уменьшении количества записей")
    ap.add_argument("--no-restart", action="store_true", help="Не перезапускать локальный run_server.py после pull")
    args = ap.parse_args()

    if args.action == "status":
        format_report(inspect_db(LOCAL_DB), inspect_pa_db())
    elif args.action == "pull":
        sync_pull(force=args.force, restart_server=not args.no_restart)
    elif args.action == "push":
        sync_push(force=args.force)


if __name__ == "__main__":
    main()
