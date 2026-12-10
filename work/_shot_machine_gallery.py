# -*- coding: utf-8 -*-
"""Screenshot the machine-model gallery: 1 overview + one close-up per style."""
import sys, os
sys.stdout.reconfigure(encoding='utf-8')
from playwright.sync_api import sync_playwright

ROOT = r'D:\ИИ\CRM_Мастерская'
OUT = os.path.join(ROOT, 'screenshots', 'модели_3d')
os.makedirs(OUT, exist_ok=True)

URL = 'http://127.0.0.1:8080/static/machine_gallery.html'

errors = []
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page(viewport={'width': 1600, 'height': 1000}, device_scale_factor=1.5)
    pg.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
    pg.on('pageerror', lambda e: errors.append(str(e)))
    pg.goto(URL, wait_until='networkidle', timeout=60000)
    pg.wait_for_timeout(2500)

    info = pg.evaluate('() => window.__gallery ? {count: window.__gallery.count, styles: window.__gallery.styles} : null')
    print('gallery:', info)

    pg.evaluate('() => window.__gallery.showAll()')
    pg.wait_for_timeout(1200)
    pg.screenshot(path=os.path.join(OUT, '00_обзор.png'))
    print('saved overview')

    styles = info['styles'] if info else []
    for i, st in enumerate(styles):
        pg.evaluate('(i) => window.__gallery.focus(i)', i)
        pg.wait_for_timeout(420)
        fn = os.path.join(OUT, '%02d_%s.png' % (i + 1, st))
        pg.screenshot(path=fn)
        print('saved', os.path.basename(fn))

    b.close()

print('console errors:', errors if errors else 'NONE')
print('OUT =', OUT)
