# -*- coding: utf-8 -*-
"""Smoke: Architect view-only access."""
import os, sys
sys.stdout.reconfigure(encoding='utf-8')
ROOT = r'D:\ИИ\CRM_Мастерская'
sys.path.insert(0, ROOT)
os.chdir(ROOT)
from app import app
app.config['WTF_CSRF_ENABLED'] = False

c = app.test_client()
r = c.post('/login', data={'username': 'Architect', 'password': 'Architect123'}, follow_redirects=False)
print('login', r.status_code)

def get(path):
    r = c.get(path, follow_redirects=False)
    loc = r.headers.get('Location', '')
    print(f'GET {path:35s} {r.status_code} -> {loc[:60]}')
    return r

def post(path, data=None):
    r = c.post(path, data=data or {}, follow_redirects=False)
    loc = r.headers.get('Location', '')
    print(f'POST {path:34s} {r.status_code} -> {loc[:60]}')
    return r

get('/machines/')
get('/machines/1')
get('/moeskroen/map')
get('/moeskroen/map3d')
get('/moeskroen/api/map/all')
get('/moeskroen/api/3d-design')
# denied
get('/warehouse')
get('/faults')
get('/settings')
post('/moeskroen/api/3d-design', data={'walls': '[]'})
print('done')
