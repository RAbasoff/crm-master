# -*- coding: utf-8 -*-
"""Сборка пакета для сервера компании в папку СЕРВЕР/CRM_Server.

Источник — текущий проект. В папку СЕРВЕР кладётся ТОЛЬКО рантайм
(без .git, тестов, архивов, локальных данных). Сам проект остаётся
работоспособным — файлы копируются, не перемещаются.
"""
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'СЕРВЕР' / 'CRM_Server'

INCLUDE = [
    'app.py', 'models.py', 'schema.py', 'config.py', 'utils.py',
    'security.py', 'logs.py', 'logs_util.py', 'pdf_utils.py', 'push.py',
    'notify.py', 'wsgi.py',
    'run_server.py',
    'license.py',
    'maintenance_jobs.py',
    'github_update.py',
    'briefing.py', 'daily_backup.py', 'night_optimize.py',
    'nightly_check.py', 'nightly_smoke.py', 'restore_backup.py',
    'auto_update.py', 'launcher.py',
    'requirements.txt', 'runtime.txt',
    'blueprints', 'templates', 'translations', 'vendor_fpdf',
]
# static: без uploads (данные компании)
STATIC_EXCLUDE = {'uploads'}

EXCLUDE_DIRS = {
    '__pycache__', '.git', 'node_modules', 'instance', 'backups',
    'work', 'СЕРВЕР', 'история_сессий', 'ВОССТАНОВЛЕНИЕ',
    'presentations', 'docs', 'dist', 'installer', '_archive',
}


def copy_tree(src: Path, dst: Path, exclude_dirs=(), static_skip=None):
    if src.is_dir():
        dst.mkdir(parents=True, exist_ok=True)
        for item in src.iterdir():
            if item.name in exclude_dirs or item.name.startswith('.'):
                continue
            if static_skip and item.name in static_skip:
                continue
            copy_tree(item, dst / item.name, exclude_dirs, static_skip)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)

    for name in INCLUDE:
        src = ROOT / name
        if not src.exists():
            print('skip (missing)', name)
            continue
        if name == 'static':
            copy_tree(src, OUT / 'static', EXCLUDE_DIRS, STATIC_EXCLUDE)
        else:
            copy_tree(src, OUT / name, EXCLUDE_DIRS)
        print('copied', name)

    # static отдельно (без uploads)
    copy_tree(ROOT / 'static', OUT / 'static', EXCLUDE_DIRS, STATIC_EXCLUDE)
    (OUT / 'static' / 'uploads').mkdir(parents=True, exist_ok=True)

    # шаблон .env для сервера
    env = OUT / '.env.example'
    env.write_text(
        'SECRET_KEY=CHANGE_ME_long_random_string\n'
        'VAPID_PUBLIC_KEY=\n'
        'VAPID_PRIVATE_KEY=\n'
        'APP_TIMEZONE=Europe/Brussels\n'
        'DATABASE_URL=\n', encoding='utf-8')

    # install helper
    (OUT / 'install_server.sh').write_text(
        '#!/usr/bin/env bash\n'
        '# Установка на Linux-сервер компании\n'
        'set -e\n'
        'DEST=${1:-/opt/crm}\n'
        'mkdir -p "$DEST" /var/lib/crm/static/uploads\n'
        'cp -r ./* "$DEST/"\n'
        '[ -f "$DEST/.env" ] || cp "$DEST/.env.example" "$DEST/.env"\n'
        'pip install -r "$DEST/requirements.txt"\n'
        'echo "Installed to $DEST. Edit .env, point nginx->gunicorn wsgi:app"\n',
        encoding='utf-8')

    (OUT / 'install.bat').write_text(
        '@echo off\r\n'
        'REM ProMaster — install/update code on Windows server (run as Admin)\r\n'
        'set DEST=C:\\ProMasterServer\r\n'
        'echo Installing ProMaster to %DEST% ...\r\n'
        'if not exist "%DEST%" mkdir "%DEST%"\r\n'
        'if not exist "%DEST%\\instance" mkdir "%DEST%\\instance"\r\n'
        'if not exist "%DEST%\\static\\uploads" mkdir "%DEST%\\static\\uploads"\r\n'
        'if not exist "%DEST%\\backups" mkdir "%DEST%\\backups"\r\n'
        'xcopy /E /Y /I "%~dp0*" "%DEST%"\r\n'
        'if not exist "%DEST%\\.env" copy "%DEST%\\.env.example" "%DEST%\\.env"\r\n'
        'pip install -r "%DEST%\\requirements.txt"\r\n'
        'echo Done. Edit %DEST%\\.env then run: python wsgi.py\r\n'
        'echo Next updates: open System tab in app or run update_from_github.bat\r\n'
        'pause\r\n', encoding='utf-8')

    # GitHub updater launcher (server self-update without new EXE)
    (OUT / 'update_from_github.bat').write_text(
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'title ProMaster — Update from GitHub\r\n'
        'cd /d "%~dp0"\r\n'
        'echo Checking updates on GitHub...\r\n'
        'python github_update.py --check\r\n'
        'echo.\r\n'
        'set /p DOIT=Install update now? [Y/N] \r\n'
        'if /I "%DOIT%"=="Y" (\r\n'
        '  python github_update.py\r\n'
        '  echo.\r\n'
        '  echo Restart the service / run_server.py to apply.\r\n'
        ')\r\n'
        'pause\r\n', encoding='utf-8')

    (OUT / 'README_SERVER.txt').write_text(
        'ProMaster CRM — Установка на сервер компании\n'
        '============================================\n'
        '1. Python 3.11+, nginx (HTTPS).\n'
        '2. Папка: C:\\ProMasterServer (или install.bat).\n'
        '3. .env.example -> .env: SECRET_KEY, APP_TIMEZONE, VAPID.\n'
        '4. Данные: instance\\werkplaats.db, static\\uploads\\, backups\\\n'
        '5. pip install -r requirements.txt\n'
        '6. Запуск: python wsgi.py  или  gunicorn wsgi:app --bind 127.0.0.1:8080\n'
        '7. nginx proxy_pass -> 127.0.0.1:8080, HTTPS обязателен.\n'
        'Обновление: только код. Не трогать instance, uploads, .env, backups.\n',
        encoding='utf-8')

    print('---')
    print('PACKAGE', OUT)
    print('files', sum(1 for _ in OUT.rglob('*') if _.is_file()))


if __name__ == '__main__':
    main()
