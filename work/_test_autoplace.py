# -*- coding: utf-8 -*-
"""QA autoPlaceBySection: шаблон рендерится, кнопка есть, расстановка
по цехам записывает станки в instance/map_3d_design_moeskroen.json."""
import sys, os, json, shutil, time
sys.stdout.reconfigure(encoding='utf-8')
ROOT = r'D:\ИИ\CRM_Мастерская'
sys.path.insert(0, ROOT)
os.chdir(ROOT)

# ── 1) шаблон + кнопка (Flask test client, admin без пароля) ──────────────
from app import app as flask_app

cookie = None
with flask_app.test_client() as c:
    with c.session_transaction() as s:
        s['_user_id'] = '1'
        s['_fresh'] = True
        s['last_activity'] = time.time()
    r = c.get('/moeskroen/map')
    html = r.get_data(as_text=True)
    print('GET /moeskroen/map ->', r.status_code, 'len', len(html))
    assert r.status_code == 200, 'page failed'
    assert 'autoPlaceBySection' in html, 'function missing'
    assert ('Auto-arrange by workshop' in html) or ('Autorangschikken' in html), 'button label missing'
    print('template OK: button + function present')
    try:
        ck = c.get_cookie('session')
        cookie = ck.value if ck else None
    except Exception:
        pass
    if not cookie:
        import re
        m = re.search(r'session=([^;]+)', html)
    print('session cookie:', 'yes' if cookie else 'NO')

# ── 2) бэкап дизайна ─────────────────────────────────────────────────────
DESIGN = os.path.join(ROOT, 'instance', 'map_3d_design_moeskroen.json')
BAK = DESIGN + '.pre_autoplace_' + time.strftime('%Y%m%d_%H%M%S')
shutil.copyfile(DESIGN, BAK)
print('backup ->', os.path.basename(BAK))

# ── 3) Playwright: клик авто-расстановки на живом сервере 8080 ───────────
from playwright.sync_api import sync_playwright

errors = []
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context(viewport={'width': 1600, 'height': 1000}, device_scale_factor=1.25)
    pg = ctx.new_page()
    pg.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
    pg.on('pageerror', lambda e: errors.append(str(e)))
    pg.on('dialog', lambda d: (print('dialog:', d.message[:60]), d.accept()))
    if cookie:
        ctx.add_cookies([{'name': 'session', 'value': cookie,
                          'domain': '127.0.0.1', 'path': '/'}])
    pg.goto('http://127.0.0.1:8080/moeskroen/map', wait_until='networkidle', timeout=90000)
    pg.wait_for_timeout(3500)
    ok = pg.evaluate('() => typeof window.autoPlaceBySection === "function"')
    print('autoPlaceBySection in page:', ok)
    assert ok, 'function not on window'
    pg.evaluate('() => window.autoPlaceBySection()')
    pg.wait_for_timeout(2000)  # debounce saveDesignToServer 600ms
    pg.screenshot(path=os.path.join(ROOT, 'screenshots', 'модели_3d', '31_autoplace.png'))
    b.close()

print('console errors:', errors if errors else 'NONE')

# ── 4) проверка файла дизайна ───────────────────────────────────────────
data = json.load(open(DESIGN, encoding='utf-8'))
mach = data.get('machines') or []
placed = [m for m in mach if m.get('db_id')]
print('machines in file:', len(mach), '| placed from catalog:', len(placed))
assert placed, 'no machines placed'
assert all(m.get('style') and m.get('x') is not None and m.get('z') is not None for m in placed)
styles = {}
for m in placed:
    styles[m['style']] = styles.get(m['style'], 0) + 1
print('styles:', dict(sorted(styles.items(), key=lambda kv: -kv[1])))
comp = [m for m in mach if m.get('id') == -1]
print('compressor id:-1 in file:', bool(comp))
xs = [m['x'] for m in placed]; zs = [m['z'] for m in placed]
print('x range: %.1f .. %.1f   z range: %.1f .. %.1f' % (min(xs), max(xs), min(zs), max(zs)))
sec = {}
for m in placed:
    k = m.get('section_id', '?')
print('QA OK')
