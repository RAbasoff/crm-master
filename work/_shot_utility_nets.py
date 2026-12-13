# -*- coding: utf-8 -*-
"""Clear visual QA: wait for design load, hide shell, shoot networks + machines."""
import sys, time, os, json
sys.stdout.reconfigure(encoding='utf-8')
ROOT = r'D:\ИИ\CRM_Мастерская'
sys.path.insert(0, ROOT)
os.chdir(ROOT)
from app import app as flask_app

cookie = None
with flask_app.test_client() as c:
    with c.session_transaction() as s:
        s['_user_id'] = '1'
        s['_fresh'] = True
        s['last_activity'] = time.time()
    try:
        ck = c.get_cookie('session')
        cookie = ck.value if ck else None
    except Exception:
        cookie = None

from playwright.sync_api import sync_playwright

errors = []
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context(viewport={'width': 1600, 'height': 1000}, device_scale_factor=1.5)
    pg = ctx.new_page()
    pg.on('console', lambda m: errors.append(m.text[:200]) if m.type == 'error' else None)
    pg.on('pageerror', lambda e: errors.append(str(e)[:250]))
    if cookie:
        ctx.add_cookies([{'name': 'session', 'value': cookie, 'domain': '127.0.0.1', 'path': '/'}])
    pg.goto('http://127.0.0.1:8080/moeskroen/map', wait_until='domcontentloaded', timeout=60000)

    # wait until the loading overlay is gone AND the machine list is filled
    pg.wait_for_function('''() => {
        const el = document.getElementById('sceneLoading');
        if (!el) return true;
        const st = getComputedStyle(el);
        return st.display === 'none' || st.visibility === 'hidden' || !el.offsetParent;
    }''', timeout=45000)
    pg.wait_for_timeout(2500)

    loaded = pg.evaluate('''() => {
        const el = document.getElementById('sceneLoading');
        return {
            loadingVisible: !!(el && el.offsetParent),
            hasUtility: typeof window.UtilityNets === 'object',
            hasAir: typeof window.AirNetwork === 'object'
        };
    }''')
    print('state:', loaded)

    shotdir = os.path.join(ROOT, 'screenshots', 'модели_3d')
    os.makedirs(shotdir, exist_ok=True)

    # 1) default view, machines list collapsed for a clean shot
    pg.evaluate('''() => {
        const t = document.getElementById('machListToggle');
        if (t && t.checked) { t.checked = false; if (window.toggleMachList) window.toggleMachList(false); }
    }''')
    pg.wait_for_timeout(500)
    pg.screenshot(path=os.path.join(shotdir, '32_utility_nets.png'))
    print('shot 32 default')

    # 2) hide walls + ceiling so machines & pipes read clearly
    pg.evaluate('() => { window.toggleWalls && window.toggleWalls(); window.toggleCeil && window.toggleCeil(); }')
    pg.wait_for_timeout(600)
    pg.screenshot(path=os.path.join(shotdir, '33_utility_nowalls.png'))
    print('shot 33 no walls')

    # 3) top view without shell
    pg.evaluate('() => window.topView && window.topView()')
    pg.wait_for_timeout(800)
    pg.screenshot(path=os.path.join(shotdir, '34_utility_top.png'))
    print('shot 34 top')

    # 4) perspective back
    pg.evaluate('() => window.resetCam && window.resetCam()')
    pg.wait_for_timeout(600)
    # zoom toward the machine strip
    pg.evaluate('''() => {
        // walk to the canvas and simulate a wheel zoom
        const cv = document.querySelector('#scene3d canvas');
        if (cv) {
            const r = cv.getBoundingClientRect();
            const ev = new WheelEvent('wheel', { deltaY: -240, clientX: r.left + r.width/2, clientY: r.top + r.height/2, bubbles: true });
            cv.dispatchEvent(ev);
        }
    }''')
    pg.wait_for_timeout(600)
    pg.screenshot(path=os.path.join(shotdir, '35_utility_persp.png'))
    print('shot 35 persp')

    print('errors:', errors if errors else 'NONE')
    b.close()

d = json.load(open(os.path.join(ROOT, 'instance', 'map_3d_design_moeskroen.json'), encoding='utf-8-sig'))
print('machines:', len(d.get('machines') or []))
real = [e for e in errors if '404' not in e and 'favicon' not in e]
assert not real
print('PASS')
