# -*- coding: utf-8 -*-
"""Create user Architect (view-only: Moeskroen 3D map + all machines).
Usage: python work/_seed_architect.py
"""
import os, sys
BASE = os.environ.get('CRM_BASE') or (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if '__file__' in globals()
    else os.path.expanduser('~/crm-master')
)
if not os.path.isfile(os.path.join(BASE, 'app.py')):
    BASE = os.path.expanduser('~/crm-master')
sys.path.insert(0, BASE)
os.chdir(BASE)

from werkzeug.security import generate_password_hash
from app import app, db
from models import User, ResponsibleGroup, GroupPermission
from security import invalidate_group_perm_cache

USERNAME = 'Architect'
DISPLAY = 'Architect'
PASSWORD = 'Architect123'
ROLE = 'architect'
SECTIONS = [
    # section_key, view, create, edit, delete
    ('machines', True, False, False, False),
    ('moeskroen', True, False, False, False),
]

with app.app_context():
    grp = ResponsibleGroup.query.filter_by(access_level=ROLE).first()
    if not grp:
        grp = ResponsibleGroup(name='Architect', access_level=ROLE,
                               description='View-only: 3D-kaart Moeskroen + machines')
        db.session.add(grp)
        db.session.flush()
        print('group created id', grp.id)
    else:
        print('group exists id', grp.id)

    for key, v, c, e, d in SECTIONS:
        perm = GroupPermission.query.filter_by(group_id=grp.id, section_key=key).first()
        if not perm:
            perm = GroupPermission(group_id=grp.id, section_key=key)
            db.session.add(perm)
        perm.can_view, perm.can_create, perm.can_edit, perm.can_delete = v, c, e, d
        print('perm', key, 'view', v)

    u = User.query.filter(db.func.lower(User.username) == USERNAME.lower()).first()
    if not u:
        u = User(username=USERNAME, display_name=DISPLAY, role=ROLE)
        db.session.add(u)
        print('user created')
    else:
        print('user exists id', u.id)
    u.display_name = DISPLAY
    u.role = ROLE
    u.password_hash = generate_password_hash(PASSWORD)
    u.password_plain = None
    if hasattr(u, 'is_active_user'):
        u.is_active_user = True
    if hasattr(u, 'access_level') and u.access_level in (None, '', 'limited'):
        u.access_level = 'limited'
    if hasattr(u, 'preferred_language') and not u.preferred_language:
        u.preferred_language = 'nl'
    db.session.commit()
    invalidate_group_perm_cache()
    print('OK user id', u.id, 'username', u.username, 'role', u.role, 'password set')

    # verify perms
    from security import get_user_group_permissions
    print('perms', get_user_group_permissions(u))
