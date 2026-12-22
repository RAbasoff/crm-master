# -*- coding: utf-8 -*-
"""Dina: выставить права как у Bartek/Safa + техника Koude Bereiding."""
import sys, os
ROOT = "/home/rabasoff/crm-master" if os.path.isdir("/home/rabasoff/crm-master") else r"D:\ИИ\CRM_Мастерская"
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
os.chdir(ROOT)
from app import app
from models import db, User, Verantwoordelijke, Machine, FactorySection
from sqlalchemy import text

with app.app_context():
    dina = User.query.filter(User.username.ilike("dina")).first()
    bartek = User.query.filter(User.username.ilike("bartek")).first()
    safa = User.query.filter(User.username.ilike("safa")).first()
    assert dina and bartek and safa

    # 1) права уровня доступа — идентичны Bartek/Safa
    dina.role = "user"
    dina.access_level = "floor"
    dina.is_active_user = True
    p = db.session.get(Verantwoordelijke, dina.person_id) if dina.person_id else None
    if not p:
        p = Verantwoordelijke.query.filter(Verantwoordelijke.naam.ilike("dina")).first()
        dina.person_id = p.id if p else dina.person_id
    if p:
        p.access_level = "floor"
        # та же группа ответственных, что у Bartek/Safa
        bg = db.session.get(Verantwoordelijke, bartek.person_id) if bartek.person_id else None
        sg = db.session.get(Verantwoordelijke, safa.person_id) if safa.person_id else None
        gid = (bg.group_id if bg else None) or (sg.group_id if sg else None)
        if gid:
            p.group_id = gid
            print("group_id ->", gid)
    db.session.flush()

    # 2) отдел Koude Bereiding (основной)
    sec = FactorySection.query.filter(FactorySection.name.ilike("Koude Bereiding")).first()
    if not sec:
        print("Koude Bereiding NOT FOUND")
        sys.exit(1)
    print("section", sec.id, sec.name)

    # section_responsible: Koude Bereiding
    exists = db.session.execute(text(
        "SELECT 1 FROM section_responsible WHERE person_id=:p AND section_id=:s"
    ), {"p": p.id, "s": sec.id}).fetchone()
    if not exists:
        db.session.execute(text(
            "INSERT INTO section_responsible (section_id, person_id) VALUES (:s, :p)"
        ), {"s": sec.id, "p": p.id})
        print("+ section_responsible", sec.name)

    # 3) user_machine: техника Koude Bereiding (как у Bartek/Safa по своим отделам)
    km = Machine.query.filter(Machine.section_id == sec.id).all()
    print("machines in Koude Bereiding:", len(km), [m.name for m in km][:12])
    have = {r[0] for r in db.session.execute(text(
        "SELECT machine_id FROM user_machine WHERE user_id=:u"
    ), {"u": dina.id}).fetchall()}
    added = 0
    for m in km:
        if m.id not in have:
            db.session.execute(text(
                "INSERT INTO user_machine (user_id, machine_id) VALUES (:u, :m)"
            ), {"u": dina.id, "m": m.id})
            added += 1
    print("user_machine added", added)

    # 4) плюс машины, которые есть у Bartek и Safa — такие же права
    extra_ids = set()
    for name in ("bartek", "safa"):
        u = User.query.filter(User.username.ilike(name)).first()
        if not u:
            continue
        ids = [r[0] for r in db.session.execute(text(
            "SELECT machine_id FROM user_machine WHERE user_id=:u"
        ), {"u": u.id}).fetchall()]
        print(name, "machines", len(ids), ids[:12])
        extra_ids.update(ids)
    have = {r[0] for r in db.session.execute(text(
        "SELECT machine_id FROM user_machine WHERE user_id=:u"
    ), {"u": dina.id}).fetchall()}
    added2 = 0
    for mid in sorted(extra_ids):
        if mid not in have:
            db.session.execute(text(
                "INSERT INTO user_machine (user_id, machine_id) VALUES (:u, :m)"
            ), {"u": dina.id, "m": mid})
            added2 += 1
    print("user_machine added from Bartek/Safa", added2, "total now", len(have) + added2)

    db.session.commit()
    print("DONE: dina role=%s access=%s group=%s section=%s" % (
        dina.role, dina.access_level, getattr(p, "group_id", None), sec.name))
