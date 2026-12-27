# -*- coding: utf-8 -*-
"""Утренняя сводка в 07:30 для начальника ТС и директоров + карточка «Vandaag in de werkplaats» на главной."""
import time as _time
from datetime import datetime, timedelta

_CACHE = {'at': 0.0, 'date': None, 'data': None}


def build_daily_briefing(force=False):
    """Собрать утреннюю оперативную сводку по цеху (кэш 30 сек, пакетные запросы)."""
    from models import (db, FaultReport, TechnicalWorkOrder, MaintenancePlan,
                        WeekendShift, Vacation, VoorraadItem, PurchaseRequest,
                        Monteur, User, GasCylinder, now_local)
    from utils import not_deleted, OFF_SHIFT_TYPES

    now = now_local()
    today = now.date()
    if not force and _CACHE['data'] is not None and _CACHE['date'] == today and (_time.time() - _CACHE['at'] < 30.0):
        return _CACHE['data']

    open_states = ('open', 'accepted', 'in_progress', 'paused', 'waiting_parts', 'parts_ordered', 'reopened')
    f_row = db.session.query(
        db.func.coalesce(db.func.sum(db.case((FaultReport.status.in_(open_states) | FaultReport.status.is_(None), 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((FaultReport.priority == 'critical', 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((FaultReport.is_repeat == True, 1), else_=0)), 0),
    ).filter(not_deleted(FaultReport), FaultReport.status.notin_(('closed', 'resolved', 'rejected'))).one()

    active_two_states = ('draft', 'assigned', 'in_progress', 'pending_approval')
    overdue_twos = TechnicalWorkOrder.query.filter(
        not_deleted(TechnicalWorkOrder),
        TechnicalWorkOrder.status.in_(active_two_states),
        TechnicalWorkOrder.planned_date.isnot(None),
        TechnicalWorkOrder.planned_date < today,
    ).count()

    overdue_maint = MaintenancePlan.query.filter(
        MaintenancePlan.status == 'planned',
        MaintenancePlan.planned_start < today,
    ).count()

    # Отсутствующие сегодня механики (болезнь / отпуск / отгул)
    abs_codes = tuple(OFF_SHIFT_TYPES)
    ws_abs = (WeekendShift.query
              .filter(WeekendShift.date == today, WeekendShift.shift_type.in_(abs_codes))
              .all())
    vac_abs = (Vacation.query
               .filter(Vacation.status == 'approved',
                       Vacation.date_from <= today,
                       Vacation.date_to >= today)
               .all())
    abs_uids = set()
    abs_reason = {}
    for s in ws_abs:
        abs_uids.add(s.user_id)
        lbl = {'sick': 'Ziek', 'vacation': 'Vakantie', 'dayoff': 'Vrije dag', 'off': 'Vrij'}.get(s.shift_type, s.shift_type)
        abs_reason[s.user_id] = lbl
    for v in vac_abs:
        abs_uids.add(v.user_id)
        lbl = 'Ziek' if v.vacation_type == 'sick' else 'Verlof'
        abs_reason[v.user_id] = lbl

    absent_mechanics = []
    if abs_uids:
        # Ищем только тех, кто является механиком (Monteur)
        m_rows = Monteur.query.filter(Monteur.user_id.in_(abs_uids)).all()
        m_by_uid = {m.user_id: m.naam for m in m_rows}
        u_rows = User.query.filter(User.id.in_(abs_uids)).all()
        for u in u_rows:
            if u.id in m_by_uid or u.role == 'technician':
                absent_mechanics.append({
                    'user_id': u.id,
                    'name': m_by_uid.get(u.id) or u.display_name or u.username,
                    'reason': abs_reason.get(u.id, 'Afwezig'),
                })

    # Склад ниже минимума (только Magazijn Techniek — не склад планировщика)
    try:
        from blueprints.warehouse_helpers import scope_warehouse_query as _swq
        low_items = (_swq(VoorraadItem.query, user=None, domain='technical')
                     .filter(VoorraadItem.minimum > 0,
                             VoorraadItem.hoeveelheid <= VoorraadItem.minimum)
                     .order_by(VoorraadItem.naam).limit(50).all())
    except Exception:
        low_items = []
    low_stock_count = len(low_items)
    low_stock_names = [i.naam for i in low_items[:5]]

    pending_purchases = PurchaseRequest.query.filter_by(status='pending').count()

    # Баллоны газа: пустые / требующие заказа
    empty_cylinders = 0
    try:
        empty_cylinders = GasCylinder.query.filter(GasCylinder.status.in_(('empty', 'defect'))).count()
    except Exception:
        empty_cylinders = 0

    data = {
        'date': today,
        'open_faults': int(f_row[0] or 0),
        'critical_faults': int(f_row[1] or 0),
        'repeat_open': int(f_row[2] or 0),
        'absent_mechanics': absent_mechanics,
        'overdue_twos': int(overdue_twos or 0),
        'overdue_maint': int(overdue_maint or 0),
        'low_stock_count': low_stock_count,
        'low_stock_names': low_stock_names,
        'pending_purchases': int(pending_purchases or 0),
        'empty_cylinders': int(empty_cylinders or 0),
    }
    data['has_alerts'] = bool(
        data['critical_faults'] > 0 or data['overdue_twos'] > 0
        or data['overdue_maint'] > 0 or data['low_stock_count'] > 0
        or data['absent_mechanics'] or data['empty_cylinders'] > 0
    )
    _CACHE['at'] = _time.time()
    _CACHE['date'] = today
    _CACHE['data'] = data
    return data


def send_morning_briefing_if_due():
    """Отправить утреннюю push-сводку в 07:30 (раз в день, для админов и директоров)."""
    now = datetime.now()
    if (now.hour, now.minute) < (7, 30):
        return False
    today_str = now.strftime('%Y-%m-%d')
    try:
        from models import db, AppSetting, User
        from logs import create_notifications
        from utils import safe_commit

        rec = db.session.get(AppSetting, '_morning_brief_date')
        if rec and rec.value == today_str:
            return False
        # Сразу фиксируем дату, чтобы не отправить дважды
        if rec:
            rec.value = today_str
        else:
            db.session.add(AppSetting(key='_morning_brief_date', value=today_str))
        if not safe_commit():
            return False

        b = build_daily_briefing(force=True)
        parts = [
            f"Storingen: {b['open_faults']} open ({b['critical_faults']} kritiek)"
            + (f", {b['repeat_open']} herhaling" if b['repeat_open'] else ""),
            f"Achterstallig: {b['overdue_twos']} TWO, {b['overdue_maint']} TO",
            f"Lage voorraad: {b['low_stock_count']}",
        ]
        if b['absent_mechanics']:
            ab = ', '.join(f"{a['name']} ({a['reason']})" for a in b['absent_mechanics'][:4])
            parts.append(f"Afwezig: {ab}")
        if b['empty_cylinders']:
            parts.append(f"Gas cilinders leeg/defect: {b['empty_cylinders']}")
        body = ' · '.join(parts)

        recipients = User.query.filter(
            User.role.in_(('admin', 'director')),
            User.is_active_user == True,
        ).all()
        rows = [{
            'user_id': u.id,
            'title': f"☀️ Ochtendoverzicht {now.strftime('%d-%m-%Y')} (07:30)",
            'message': body,
            'type': 'info',
            'link': '/',
        } for u in recipients]
        if rows:
            create_notifications(rows)
            print(f"MORNING BRIEFING sent to {len(rows)} users: {body}")
        return True
    except Exception as e:
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass
        print('morning briefing skip:', e)
        return False
