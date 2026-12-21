# -*- coding: utf-8 -*-
"""
pa_deploy.py — деплой на PythonAnywhere с обязательным бэкапом БД.

  python СЕРВЕР/pa_deploy.py

Порядок:
  1. Бэкап instance/werkplaats.db → /home/rabasoff/backups/werkplaats_TS_predeploy.db
  2. git pull + touch wsgi
  3. Проверка /login и версии
"""
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

PA_HOST = "rabasoff@ssh.pythonanywhere.com"
PA_DIR = "/home/rabasoff/crm-master"
ROOT = Path(__file__).resolve().parent.parent


def sh(args):
    print("$", " ".join(args))
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.stdout:
        print(p.stdout.strip()[-2500:])
    if p.returncode != 0:
        print("STDERR:", (p.stderr or "")[-1500:])
    return p.returncode == 0, p.stdout


def update_restore_guide():
    """Обновить файл восстановления (дата + версия) и скопировать на PA."""
    script = ROOT / "ВОССТАНОВЛЕНИЕ" / "update_restore_guide.py"
    if not script.exists():
        print("restore guide script not found")
        return True
    ok, out = sh([sys.executable, str(script), "--pa"])
    return ok and "RESTORE GUIDE OK" in (out or "")


def backup_pa():
    script = (
        "set -e; "
        "cd /home/rabasoff; "
        "B=backups; mkdir -p $B; "
        "TS=$(date +%Y%m%d_%H%M); "
        "SRC=crm-master/instance/werkplaats.db; "
        "if [ -f \"$SRC\" ]; then "
        "  cp \"$SRC\" \"$B/werkplaats_${TS}_predeploy.db\"; "
        "  echo BACKUP_OK $(du -h \"$B/werkplaats_${TS}_predeploy.db\" | cut -f1); "
        "  ls -1t $B/werkplaats_*_predeploy.db 2>/dev/null | tail -n +15 | xargs -r rm -f; "
        "  ls -1t $B/werkplaats_*_predeploy.db | head -5; "
        "else "
        "  echo BACKUP_SKIP no_db; "
        "fi"
    )
    ok, out = sh(["ssh", PA_HOST, script])
    return ok and "BACKUP_OK" in (out or "")


def deploy():
    ok, _ = sh(["ssh", PA_HOST, f"cd {PA_DIR} && git pull origin master && touch wsgi.py /var/www/rabasoff_pythonanywhere_com_wsgi.py"])
    return ok


def verify():
    try:
        st = urllib.request.urlopen("https://rabasoff.pythonanywhere.com/login", timeout=30).status
    except Exception as e:
        print("verify error", e)
        return False
    ok, out = sh(["ssh", PA_HOST, f"cd {PA_DIR} && grep APP_VERSION config.py"])
    m = re.search(r"APP_VERSION = '([^']+)'", out or "")
    print("PA version:", m.group(1) if m else "?", "HTTP", st)
    return st == 200


def main():
    print("=== PA deploy with DB backup ===")
    print("--- restore guide ---")
    if not update_restore_guide():
        print("WARNING: restore guide update failed — continue")
    print("--- backup ---")
    if not backup_pa():
        print("BACKUP FAILED — deploy aborted")
        sys.exit(1)
    print("--- pull ---")
    if not deploy():
        print("DEPLOY FAILED")
        sys.exit(2)
    print("--- verify ---")
    if not verify():
        print("VERIFY FAILED")
        sys.exit(3)
    print("=== PA DEPLOY OK ===")


if __name__ == "__main__":
    main()
