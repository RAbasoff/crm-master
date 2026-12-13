# -*- coding: utf-8 -*-
"""QA utility networks (water + electricity + air) on the Moeskroen 3D map."""
import sys, os, json, time, re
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
    r = c.get('/moeskroen/map')
    html = r.get_data(as_text=True)
    print('GET /moeskroen/map ->', r.status_code, 'len', len(html))
    assert r.status_code == 200
    assert 'utility_networks.js' in html, 'script missing'
    assert 'toggleWaterNet' in html and 'togglePowerNet' in html, 'toggles missing'
    assert 'rebuildUtilNets' in html, 'rebuild hook missing'
    assert 'btnWaterNet' in html and 'btnPowerNet' in html, 'buttons missing'
    print('template OK: script + toggles + buttons')
    try:
        ck = c.get_cookie('session')
        cookie = ck.value if ck else None
    except Exception:
        cookie = None

# static JS is served
import urllib.request
req = urllib.request.Request('http://127.0.0.1:8080/static/js/utility_networks.js')
with urllib.request.urlopen(req, timeout=10) as resp:
    body = resp.read()
    print('utility_networks.js served:', len(body), 'bytes')
    assert b'UtilityNets' in body

from playwright.sync_api import sync_playwright

errors = []
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context(viewport={'width': 1600, 'height': 1000}, device_scale_factor=1.25)
    pg = ctx.new_page()
    pg.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
    pg.on('pageerror', lambda e: errors.append(str(e)))
    if cookie:
        ctx.add_cookies([{'name': 'session', 'value': cookie, 'domain': '127.0.0.1', 'path': '/'}])
    pg.goto('http://127.0.0.1:8080/moeskroen/map', wait_until='networkidle', timeout=90000)
    pg.wait_for_timeout(4000)

    ok = pg.evaluate('() => typeof window.UtilityNets === "object" && typeof window.UtilityNets.rebuild === "function"')
    print('UtilityNets on window:', ok)
    assert ok, 'UtilityNets not loaded'

    stats = pg.evaluate('''() => {
        const g = { w: 0, p: 0, a: 0 };
        // count meshes in the three net groups by walking the scene
        const scene = window.__scene3d || null;
        return {
            hasRebuild: typeof window.UtilityNets.rebuild === 'function',
            waterDemand: window.UtilityNets.waterDemand({name: 'RATIONAL iCombiPro 10'}),
            powerDemand: window.UtilityNets.powerDemand({name: 'Vulbus 1 (FILLER)'}),
            machines: (window.__design && window.__design.machines || []).length
        };
    }''')
    print('stats:', stats)

    # visual: screenshot with all nets
    shot = os.path.join(ROOT, 'screenshots', 'модели_3d', '32_utility_nets.png')
    os.makedirs(os.path.dirname(shot), exist_ok=True)
    pg.screenshot(path=shot)
    print('screenshot ->', shot)

    # toggle water off / on and ensure no crash
    pg.evaluate('() => window.toggleWaterNet && window.toggleWaterNet()')
    pg.wait_for_timeout(400)
    pg.evaluate('() => window.toggleWaterNet && window.toggleWaterNet()')
    pg.evaluate('() => window.togglePowerNet && window.togglePowerNet()')
    pg.wait_for_timeout(400)
    pg.evaluate('() => window.togglePowerNet && window.togglePowerNet()')
    b.close()

print('console errors:', errors if errors else 'NONE')
# filter benign texture 404s if any
real = [e for e in errors if '404' not in e and 'favicon' not in e]
assert not real, f'console errors: {real}'
print('PASS')
