# -*- coding: utf-8 -*-
"""
Создать пользователя Dina (цеховой, права как Bartek/Safa)
и назначить ответственной за отдел Koude Bereiding.

Запуск локально:  python work/_create_dina.py
Запуск на PA:     python3 work/_create_dina.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app
from models import db, User, Verantwoordelijke, FactorySection
from sqlalchemy import text

SECTION_NAME = "Koude Bereiding"


def ensure_person():
    p = Verantwoordelijke.query.filter(
        Verantwoordelijke.naam.ilike("dina")
    ).first()
    if not p:
        p = Verantwoordelijke(naam="Dina", username="dina", access_level="floor")
        db.session.add(p)
        db.session.flush()
        print("person created", p.id, p.naam)
    else:
        if not p.access_level:
            p.access_level = "floor"
        if not p.username:
            p.username = "dina"
        print("person exists", p.id, p.naam, p.access_level)
    return p


def ensure_user(p):
    u = User.query.filter(User.username.ilike("dina")).first()
    if not u:
        u = User.query.filter_by(person_id=p.id).first()
    if not u:
        u = User(
            username="Dina",
            display_name="Dina",
            role="user",
            access_level="floor",
            person_id=p.id,
            is_active_user=True,
        )
        u.set_password("Dina123")
        db.session.add(u)
        db.session.flush()
        print("user created", u.id, u.username)
    else:
        u.username = "Dina"
        u.is_active_user = True
        u.access_level = "floor"
        u.role = "user"
        if not u.person_id:
            u.person_id = p.id
        u.set_password("Dina123")
        print("user exists", u.id, u.username, "password set to Dina123")
    return u


def ensure_section(p, u):
    sec = FactorySection.query.filter(
        FactorySection.name.ilike(SECTION_NAME)
    ).first()
    if not sec:
        print("SECTION NOT FOUND:", SECTION_NAME)
        return None
    # section_responsible (person)
    exists = db.session.execute(
        text("SELECT 1 FROM section_responsible WHERE person_id=:p AND section_id=:s"),
        {"p": p.id, "s": sec.id},
    ).fetchone()
    if not exists:
        db.session.execute(
            text("INSERT INTO section_responsible (section_id, person_id) VALUES (:s, :p)"),
            {"s": sec.id, "p": p.id},
        )
        print("section_responsible +", sec.id, sec.name)
    else:
        print("section_responsible already set")
    # user_section_allow
    exists = db.session.execute(
        text("SELECT 1 FROM user_section_allow WHERE user_id=:u AND section_id=:s"),
        {"u": u.id, "s": sec.id},
    ).fetchone()
    if not exists:
        db.session.execute(
            text("INSERT INTO user_section_allow (user_id, section_id) VALUES (:u, :s)"),
            {"u": u.id, "s": sec.id},
        )
        print("user_section_allow +", sec.id, sec.name)
    else:
        print("user_section_allow already set")
    return sec


with app.app_context():
    print("=== create Dina ===")
    p = ensure_person()
    u = ensure_user(p)
    sec = ensure_section(p, u)
    db.session.commit()
    print("OK:", u.username, u.role, u.access_level, "person", p.id,
          "section", sec.name if sec else None)
    print("LOGIN: username=Dina / dina password=Dina123")
