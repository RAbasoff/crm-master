# -*- coding: utf-8 -*-
"""
update_restore_guide.py — обновляет файл-инструкцию восстановления
с актуальной датой и версией приложения.

Запуск:
    python ВОССТАНОВЛЕНИЕ/update_restore_guide.py

Что делает:
  1. Читает APP_VERSION из config.py (корень проекта)
  2. Берёт текущую дату
  3. Пишет файл:
        ВОССТАНОВЛЕНИЕ/ВОССТАНОВЛЕНИЕ ЕСЛИ ЧТО ТО НЕ ТАК НА YYYY-MM-DD_VERSION.txt
  4. (опционально --pa) копирует файл на PA в /home/rabasoff/backups/

Вызывается автоматически при деплое (СЕРВЕР/release.py, СЕРВЕР/pa_deploy.py).
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = Path(__file__).resolve().parent
PA_HOST = "rabasoff@ssh.pythonanywhere.com"
PA_BACKUP_DIR = "/home/rabasoff/backups"
FILENAME_TPL = "ВОССТАНОВЛЕНИЕ ЕСЛИ ЧТО ТО НЕ ТАК НА {date}_{version}.txt"

TEMPLATE = """================================================================================
ВОССТАНОВЛЕНИЕ ЕСЛИ ЧТО-ТО НЕ ТАК
Дата: {date}
Версия ПО: {version}
Сервер: PythonAnywhere (rabasoff.pythonanywhere.com)
================================================================================

Если после деплоя/обновления что-то сломалось — восстановите БД по шагам ниже.
Код (git) откатывается отдельно, данные (база) — файлом бэкапа.


--------------------------------------------------------------------------------
1. ГДЕ ЛЕЖАТ БЭКАПЫ БАЗЫ НА СЕРВЕРЕ (PA)
--------------------------------------------------------------------------------

Папка:
    /home/rabasoff/backups/

Имена файлов (создаются ПЕРЕД каждым деплоем):
    werkplaats_ГГГГММДД_ЧЧММ_predeploy.db
    например: werkplaats_20261221_0851_predeploy.db

Хранится 14 последних копий (старые удаляются автоматически).

Также есть ежедневные бэкапы (cron 23:59) в той же папке:
    werkplaats_ГГГГММДД.db

Актуальная рабочая база:
    /home/rabasoff/crm-master/instance/werkplaats.db


--------------------------------------------------------------------------------
2. КАК ПОСМОТРЕТЬ БЭКАПЫ НА СЕРВЕРЕ
--------------------------------------------------------------------------------

ssh rabasoff@ssh.pythonanywhere.com

    ls -lt /home/rabasoff/backups/ | head -20
    du -h /home/rabasoff/backups/werkplaats_*_predeploy.db | tail -5


--------------------------------------------------------------------------------
3. ВОССТАНОВЛЕНИЕ БАЗЫ (ЕСЛИ ВСЁ СЛОМАЛОСЬ)
--------------------------------------------------------------------------------

ВНИМАНИЕ: восстановление ЗАМЕНИТ текущую базу данными из бэкапа.
Закоммиченный код (git) можно не трогать.

    ssh rabasoff@ssh.pythonanywhere.com

    # 1) остановить приложение
    touch /var/www/rabasoff_pythonanywhere_com_wsgi.py

    # 2) СНАЧАЛА сохранить текущую базу (на всякий случай)
    cd /home/rabasoff
    cp crm-master/instance/werkplaats.db backups/werkplaats_BEFORE_RESTORE.db

    # 3) взять нужный бэкап (подставьте имя файла из списка!)
    ls -t backups/werkplaats_*_predeploy.db | head -1

    cp backups/werkplaats_20261221_0851_predeploy.db \\
       crm-master/instance/werkplaats.db
    # (замените имя файла на нужное из ls -lt backups/)

    # 4) перезапустить приложение
    touch /var/www/rabasoff_pythonanywhere_com_wsgi.py

    # 5) проверить
    #    https://rabasoff.pythonanywhere.com/login


--------------------------------------------------------------------------------
4. ЕСЛИ НУЖЕН БОЛЕЕ СТАРЫЙ БЭКАП
--------------------------------------------------------------------------------

    ssh rabasoff@ssh.pythonanywhere.com
    ls -lt /home/rabasoff/backups/
    # скопируйте файл с нужной датой вместо werkplaats.db (шаг 3)


--------------------------------------------------------------------------------
5. ОТКАТ ТОЛЬКО КОДА (БЕЗ БАЗЫ)
--------------------------------------------------------------------------------

    ssh rabasoff@ssh.pythonanywhere.com
    cd /home/rabasoff/crm-master
    git log --oneline -10
    git reset --hard <хеш-коммита>
    touch wsgi.py /var/www/rabasoff_pythonanywhere_com_wsgi.py


--------------------------------------------------------------------------------
6. ДЕПЛОЙ С БЭКАПОМ (НОРМАЛЬНЫЙ ПОРЯДОК)
--------------------------------------------------------------------------------

    python СЕРВЕР\\pa_deploy.py
    # или
    python СЕРВЕР\\release.py "описание изменений"

Бэкап БД выполняется АВТОМАТИЧЕСКИ перед git pull.
Скрипт сам обновляет этот файл (дата + версия).


--------------------------------------------------------------------------------
7. ЛОКАЛЬНАЯ РАЗРАБОТКА (D:\\ИИ\\CRM_Мастерская)
--------------------------------------------------------------------------------

Локальные бэкапы:
    D:\\ИИ\\CRM_Мастерская\\backups\\werkplaats_ГГГГММДД.db

Рабочая база:
    D:\\ИИ\\CRM_Мастерская\\instance\\werkplaats.db


================================================================================
Файл создан автоматически: {date}, версия {version}
================================================================================
"""


def read_version() -> str:
    t = (ROOT / "config.py").read_text(encoding="utf-8")
    m = re.search(r"APP_VERSION\s*=\s*'([^']+)'", t)
    return m.group(1) if m else "0.0.0"


def write_guide(date: str, version: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / FILENAME_TPL.format(date=date, version=version)
    path.write_text(TEMPLATE.format(date=date, version=version), encoding="utf-8")
    print("guide written:", path)
    prune_guides()
    return path


def prune_guides(keep: int = 5):
    """Оставить только 5 последних файлов восстановления."""
    files = sorted(
        OUT_DIR.glob("ВОССТАНОВЛЕНИЕ ЕСЛИ ЧТО ТО НЕ ТАК НА *.txt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[keep:]:
        try:
            old.unlink()
            print("pruned:", old.name)
        except OSError as e:
            print("prune failed:", old.name, e)
    print(f"guides kept: {min(len(files), keep)}")


def copy_to_pa(path: Path) -> bool:
    remote = f"{PA_BACKUP_DIR}/{path.name}"
    try:
        p = subprocess.run(
            ["scp", "-o", "BatchMode=yes", str(path), f"{PA_HOST}:{remote}"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if p.returncode == 0:
            print("copied to PA:", remote)
            return True
        print("scp failed:", (p.stderr or "")[-300:])
    except Exception as e:
        print("scp error:", e)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pa", action="store_true", help="также скопировать файл на PA")
    args = ap.parse_args()

    version = read_version()
    date = datetime.now().strftime("%Y-%m-%d")
    path = write_guide(date, version)
    if args.pa:
        copy_to_pa(path)
    print(f"RESTORE GUIDE OK: {path.name}")


if __name__ == "__main__":
    main()
