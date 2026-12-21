# -*- coding: utf-8 -*-
"""
release.py — один релиз в одну команду.

  python release.py "описание изменений"

Что делает:
  1. Поднимает версию (4-я группа — каждый релиз; 3-я — если --major)
  2. Пишет CHANGELOG, whats_new.json, VERSION.txt
  3. Коммит + push в GitHub
  4. Деплой на PA (git pull + touch wsgi.py)
  5. Проверяет /api/version — что PA отвечает НОВОЙ версией

Правило версий 2.X.Y.ZZ:
  X  — крупный релиз (новый модуль / большая фича)
  Y  — группа обновления (крупные изменения, видны старым апдейтерам)
  ZZ — каждый релиз подряд (01, 02, 03…) — автоинкремент

  --major  : поднять Y (обязательно для фиксов, которые должны увидеть
             старые ПК с трёхразрядным сравнением версий)
"""
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # корень проекта (над СЕРВЕР/)
PA_HOST = 'rabasoff@ssh.pythonanywhere.com'
PA_DIR = '/home/rabasoff/crm-master'
PA_URL = 'https://rabasoff.pythonanywhere.com/api/version'


def sh(args, cwd=None):
    print('$', ' '.join(args))
    p = subprocess.run(args, cwd=str(cwd or ROOT), capture_output=True, text=True, encoding='utf-8', errors='replace')
    if p.stdout:
        print(p.stdout.strip()[-2000:])
    if p.returncode != 0:
        print('STDERR:', (p.stderr or '')[-1500:])
    return p.returncode == 0, p.stdout


def read_version():
    t = (ROOT / 'config.py').read_text(encoding='utf-8')
    m = re.search(r"APP_VERSION\s*=\s*'([^']+)'", t)
    return m.group(1) if m else '2.20.5.01'


def bump(v, major=False):
    parts = v.split('.')
    while len(parts) < 4:
        parts.append('0')
    if major:
        parts[2] = str(int(parts[2]) + 1)
        parts[3] = '01'
    else:
        parts[3] = str(int(parts[3]) + 1).zfill(2)
    return '.'.join(parts)


def set_version(old, new):
    for rel in ('config.py', 'installer.iss', 'СЕРВЕР/server_setup.iss', 'СЕРВЕР/VERSION.txt'):
        p = ROOT / rel
        if not p.exists():
            continue
        t = p.read_text(encoding='utf-8')
        nt = t.replace(old, new)
        nt = re.sub(r'#define MyAppVersion "[^"]+"', f'#define MyAppVersion "{new}"', nt)
        if rel.endswith('VERSION.txt'):
            nt = new + '\n'
        p.write_text(nt, encoding='utf-8', newline='')
        print('ver file', rel)


def add_changelog(new, desc):
    from datetime import datetime
    p = ROOT / 'СЕРВЕР' / 'CHANGELOG.txt'
    old = p.read_text(encoding='utf-8') if p.exists() else ''
    line = f'{new} | {datetime.now().strftime("%Y-%m-%d %H:%M")}\n{desc.strip()}\n\n'
    p.write_text(line + old, encoding='utf-8')
    print('CHANGELOG ok')


def add_whats_new(new, desc):
    p = ROOT / 'static' / 'whats_new.json'
    data = json.loads(p.read_text(encoding='utf-8'))
    note = desc.strip().splitlines()[0][:120] if desc.strip() else 'Update'
    data[new] = {
        'ru': [note],
        'nl': [note],
        'en': [note],
    }
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    print('whats_new ok')


def update_restore_guide():
    """Обновить файл ВОССТАНОВЛЕНИЕ с новой датой/версией (перед деплоем)."""
    script = ROOT / 'ВОССТАНОВЛЕНИЕ' / 'update_restore_guide.py'
    if not script.exists():
        print('restore guide script not found')
        return True
    ok, out = sh([sys.executable, str(script), '--pa'])
    print('restore guide:', out.strip()[-400:] if out else '(no output)')
    return ok


def backup_pa():
    """Автобэкап БД на PA ДЕПЛОЯ (держим 14 последних predeploy)."""
    script = (
        "set -e; "
        "cd /home/rabasoff; "
        "B=backups; mkdir -p $B; "
        "TS=$(date +%Y%m%d_%H%M); "
        "SRC=crm-master/instance/werkplaats.db; "
        "if [ -f \"$SRC\" ]; then "
        "  cp \"$SRC\" \"$B/werkplaats_${TS}_predeploy.db\"; "
        "  echo BACKUP_OK $B/werkplaats_${TS}_predeploy.db; "
        "  ls -1t $B/werkplaats_*_predeploy.db 2>/dev/null | tail -n +15 | xargs -r rm -f; "
        "else "
        "  echo BACKUP_SKIP no_db; "
        "fi"
    )
    ok, out = sh(['ssh', PA_HOST, script])
    print('PA backup:', out.strip()[-300:] if out else '(no output)')
    return ok


def deploy_pa():
    # 0) файл-инструкция восстановления (дата + версия)
    update_restore_guide()
    # 1) Бэкап БД до обновления кода
    if not backup_pa():
        print('WARNING: PA backup failed — continue deploy anyway')
    # 2) Обновление кода
    ok, _ = sh(['ssh', PA_HOST, f'cd {PA_DIR} && git pull && touch wsgi.py /var/www/rabasoff_pythonanywhere_com_wsgi.py'])
    return ok


def verify(new):
    # /api/version требует логин — проверяем сам код на РА
    ok, out = sh(['ssh', PA_HOST, f'cd {PA_DIR} && grep APP_VERSION config.py'])
    m = re.search(r"APP_VERSION = '([^']+)'", out or '')
    got = m.group(1) if m else ''
    print('PA config.py ->', got or '(не найдено)')
    if got == new:
        print('VERIFY OK: PA runs', new)
        return True
    print(f'VERIFY FAIL: expected {new}, got {got}')
    return False


def main():
    desc = sys.argv[1] if len(sys.argv) > 1 else ''
    major = '--major' in sys.argv
    if not desc:
        print('Использование: python release.py "описание" [--major]')
        sys.exit(1)

    old = read_version()
    new = bump(old, major=major)
    print(f'Version: {old} -> {new}{"  (MAJOR: 3rd group)" if major else ""}')
    set_version(old, new)
    add_changelog(new, desc)
    add_whats_new(new, desc)

    sh(['git', 'add', '-A', 'config.py', 'installer.iss', 'static/', 'templates/',
        'СЕРВЕР/CHANGELOG.txt', 'СЕРВЕР/VERSION.txt', 'СЕРВЕР/server_setup.iss',
        'blueprints/', 'models.py', 'schema.py', 'app.py', 'github_update.py'])
    if not sh(['git', 'commit', '-m', f'{new}: {desc.splitlines()[0][:80]}'])[0]:
        print('commit failed — нечего коммитить или ошибка')
    if not sh(['git', 'push', 'origin', 'master'])[0]:
        print('push FAILED')
        sys.exit(2)

    print('--- deploy PA ---')
    if not deploy_pa():
        print('deploy FAILED')
        sys.exit(3)

    if not verify(new):
        sys.exit(4)
    print('=== RELEASE OK ===', new)


if __name__ == '__main__':
    main()
