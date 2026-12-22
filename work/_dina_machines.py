# -*- coding: utf-8 -*-
"""Dina: ТОЛЬКО техника Koude Bereiding, БЕЗ CAVECO 1/2/3."""
import sys, os
ROOT = "/home/rabasoff/crm-master" if os.path.isdir("/home/rabasoff/crm-master") else r"D:\ИИ\CRM_Мастерская"
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
os.chdir(ROOT)
from app import app
from models import db, User, Machine, FactorySection
from sqlalchemy import text


def is_caveco(name):
    return "caveco" in (name or "").lower()


with app.app_context():
    dina = User.query.filter(User.username.ilike("dina")).first()
    sec = FactorySection.query.filter(FactorySection.name.ilike("Koude Bereiding")).first()
    km = Machine.query.filter(Machine.section_id == sec.id).all()
    keep_ids = set()
    for m in km:
        if not is_caveco(m.name):
            keep_ids.add(m.id)

    have = {r[0] for r in db.session.execute(text(
        "SELECT machine_id FROM user_machine WHERE user_id=:u"
    ), {"u": dina.id}).fetchall()}

    # удалить всё лишнее (другие отделы и CAVECO)
    for mid in list(have):
        if mid not in keep_ids:
            m = db.session.get(Machine, mid)
            db.session.execute(text(
                "DELETE FROM user_machine WHERE user_id=:u AND machine_id=:m"
            ), {"u": dina.id, "m": mid})
            print("  REMOVED", mid, m.name if m else "?")
    # добавить нужные
    added = 0
    for mid in sorted(keep_ids):
        if mid not in have:
            db.session.execute(text(
                "INSERT INTO user_machine (user_id, machine_id) VALUES (:u, :m)"
            ), {"u": dina.id, "m": mid})
            added += 1
    db.session.commit()

    ids = [r[0] for r in db.session.execute(text(
        "SELECT machine_id FROM user_machine WHERE user_id=:u"
    ), {"u": dina.id}).fetchall()]
    machines = Machine.query.filter(Machine.id.in_(ids)).all() if ids else []
    print("---- DINA machines now:", len(machines))
    for m in sorted(machines, key=lambda x: x.name or ""):
        print(" ", m.id, m.name, "sec", m.section_id)
    print("added", added)
