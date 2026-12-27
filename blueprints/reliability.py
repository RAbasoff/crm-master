# -*- coding: utf-8 -*-
"""Machine Reliability blueprint — Betrouwbaarheid van machines (MTBF, Health Score, Top-10, Oorzaken, Schade, TO/Messen)."""
from collections import defaultdict
from datetime import datetime, timedelta

from flask import Blueprint, render_template, request, Response
from flask_login import login_required, current_user
from flask_babel import gettext as _
from sqlalchemy.orm import joinedload, selectinload

from models import (db, Machine, FactorySection, FaultReport, FaultWorkSession,
                    TechnicalWorkOrder, MaintenancePlan, MaintenanceRecord,
                    MachinePart, ToolWear, PlanProduction, AppSetting, now_local)
from utils import (role_required, safe_int, safe_float, ensure_fpdf, find_pdf_font,
                   list_fault_reasons, not_deleted)
from blueprints.damage import _downtime_working_hours, get_setting

bp = Blueprint('reliability', __name__, url_prefix='/reliability')

WORK_HOURS_PER_DAY = 8.0


def _match_tool_to_machine(tool_name, machine_name):
    """Сопоставить запись ToolWear (строковое machine_name) со станком (с учётом номеров 1/2)."""
    if not tool_name or not machine_name:
        return False
    t = tool_name.strip().lower()
    m = machine_name.strip().lower()
    if t == m:
        return True
    t_toks = [w for w in t.replace('-', ' ').split() if w]
    m_toks = [w for w in m.replace('-', ' ').split() if w]
    # Если в обоих названиях есть номера/цифры — они должны совпадать (vulbus 1 != vulbus 2)
    t_nums = [w for w in t_toks if any(ch.isdigit() for ch in w)]
    m_nums = [w for w in m_toks if any(ch.isdigit() for ch in w)]
    if t_nums and m_nums and t_nums != m_nums:
        return False
    if t in m or m in t:
        return True
    # Частые сокращения (vulbus 1 <-> vleesmolen vulbus 1, boldt <-> machine boldt)
    words = [w for w in t_toks if len(w) >= 3 or w.isdigit()]
    if words and all(w in m_toks for w in words):
        return True
    return False


def compute_reliability_data(days=90, section_id=None, status_filter='all'):
    """Рассчитать полную аналитику надёжности по всем станкам за N дней (пакетные SQL, без N+1)."""
    now = now_local()
    today = now.date()
    period_start = now - timedelta(days=days)
    prev_period_start = period_start - timedelta(days=days)
    d365_start = now - timedelta(days=365)

    labor_rate = safe_float(get_setting('mechanic_hourly_rate', '45')) or 45.0

    # 1. Станки (+ секция)
    m_q = Machine.query.options(joinedload(Machine.section)).order_by(Machine.name)
    if section_id:
        m_q = m_q.filter(Machine.section_id == section_id)
    machines = m_q.all()
    m_ids = [m.id for m in machines]
    mmap = {m.id: m for m in machines}

    if not m_ids:
        return {
            'machines': [], 'top_problem': [], 'reasons_breakdown': [],
            'category_breakdown': [], 'knife_items': [], 'overdue_parts': [],
            'totals': {}, 'days': days, 'sections': FactorySection.query.order_by(FactorySection.name).all(),
        }

    # 2. Все заявки за 365 дней по выбранным станкам (1 запрос + eager work_sessions/work_orders/reason)
    faults_365 = (FaultReport.query
                  .options(joinedload(FaultReport.reason),
                           selectinload(FaultReport.work_sessions),
                           selectinload(FaultReport.work_orders))
                  .filter(FaultReport.machine_id.in_(m_ids),
                          FaultReport.created_at >= d365_start,
                          not_deleted(FaultReport))
                  .order_by(FaultReport.created_at.asc()).all())

    # 3. Просроченные детали/узлы (MachinePart с next_replacement / next_maintenance)
    all_parts = (MachinePart.query
                 .filter(MachinePart.machine_id.in_(m_ids))
                 .order_by(MachinePart.next_replacement.asc()).all())
    parts_by_m = defaultdict(list)
    for p in all_parts:
        parts_by_m[p.machine_id].append(p)

    # 4. Планы ТО (MaintenancePlan) за 180 дней
    d180 = today - timedelta(days=180)
    maint_plans = (MaintenancePlan.query
                   .filter(MaintenancePlan.machine_id.in_(m_ids),
                           MaintenancePlan.planned_start >= d180)
                   .all())
    plans_by_m = defaultdict(list)
    for mp in maint_plans:
        if mp.machine_id:
            plans_by_m[mp.machine_id].append(mp)

    # 5. Записи ТО (MaintenanceRecord) за 180 дней
    maint_recs = (MaintenanceRecord.query
                  .filter(MaintenanceRecord.machine_id.in_(m_ids),
                          MaintenanceRecord.date_performed >= (now - timedelta(days=180)))
                  .all())
    recs_by_m = defaultdict(list)
    for mr in maint_recs:
        recs_by_m[mr.machine_id].append(mr)

    # 6. Износ ножей (ToolWear)
    tools = ToolWear.query.order_by(ToolWear.machine_name).all()
    knife_by_m = defaultdict(list)
    knife_items = []
    for t in tools:
        cyc = max(1, int(t.cycle_days or 14))
        if t.last_replaced:
            elapsed = max(0, (today - t.last_replaced).days)
            wear_pct = min(100.0, round((elapsed / cyc) * 100.0, 1))
            overdue = elapsed > cyc
        else:
            elapsed = cyc
            wear_pct = 100.0
            overdue = True
        info = {
            'id': t.id, 'machine_name': t.machine_name, 'tool_name': t.tool_name,
            'cycle_days': cyc, 'last_replaced': t.last_replaced,
            'wear_percent': wear_pct, 'overdue': overdue, 'elapsed_days': elapsed,
        }
        knife_items.append(info)
        for m in machines:
            if _match_tool_to_machine(t.machine_name, m.name):
                knife_by_m[m.id].append(info)

    # 7. Фактическая выпущенная продукция (PlanProduction) за выбранный период и за 30 дней (для наработки кг)
    prod_rows = (db.session.query(
        PlanProduction.machine_id,
        db.func.coalesce(db.func.sum(PlanProduction.qty), 0),
        db.func.coalesce(db.func.sum(PlanProduction.hours), 0),
        db.func.coalesce(db.func.sum(PlanProduction.defect_qty), 0),
    ).filter(PlanProduction.machine_id.in_(m_ids),
             PlanProduction.prod_date >= period_start.date(),
             PlanProduction.status != 'cancelled')
     .group_by(PlanProduction.machine_id).all())
    prod_by_m = {int(r[0]): {'qty': float(r[1] or 0), 'hours': float(r[2] or 0), 'defect': float(r[3] or 0)}
                 for r in prod_rows if r[0]}

    # Группировка заявок по станку
    faults_all_by_m = defaultdict(list)
    faults_per_by_m = defaultdict(list)
    faults_prev_by_m = defaultdict(list)
    reason_counts = defaultdict(lambda: {'count': 0, 'repeat': 0, 'downtime_h': 0.0, 'machines': set(), 'name': '', 'category': 'other'})
    cat_counts = defaultdict(lambda: {'count': 0, 'repeat': 0, 'downtime_h': 0.0})

    for f in faults_365:
        mid = f.machine_id
        faults_all_by_m[mid].append(f)
        if f.created_at and f.created_at >= period_start and f.status != 'rejected':
            faults_per_by_m[mid].append(f)
            st = f.created_at
            en = f.resolved_at or (now if f.status not in ('rejected',) else (f.accepted_at or st))
            dt_h = _downtime_working_hours(st, en)
            if f.reason:
                rk = f.reason.id
                reason_counts[rk]['name'] = f.reason.name_nl
                reason_counts[rk]['category'] = f.reason.category or 'other'
            else:
                rk = 0
                reason_counts[rk]['name'] = 'Niet ingevuld / Onbekend'
                reason_counts[rk]['category'] = 'other'
            reason_counts[rk]['count'] += 1
            if f.is_repeat:
                reason_counts[rk]['repeat'] += 1
            reason_counts[rk]['downtime_h'] += dt_h
            reason_counts[rk]['machines'].add(mid)
            cat_counts[reason_counts[rk]['category']]['count'] += 1
            if f.is_repeat:
                cat_counts[reason_counts[rk]['category']]['repeat'] += 1
            cat_counts[reason_counts[rk]['category']]['downtime_h'] += dt_h
        elif f.created_at and prev_period_start <= f.created_at < period_start and f.status != 'rejected':
            faults_prev_by_m[mid].append(f)

    # Агрегация по каждому станку
    rows = []
    overdue_parts_list = []
    fleet_health_sum = 0.0
    fleet_faults = 0
    fleet_repeats = 0
    fleet_downtime_h = 0.0
    fleet_damage_eur = 0.0
    fleet_labor_h = 0.0
    fleet_overdue_maint = 0
    mtbf_values = []

    for m in machines:
        f_all = [x for x in faults_all_by_m[m.id] if x.status != 'rejected']
        f_per = faults_per_by_m[m.id]
        f_prev = faults_prev_by_m[m.id]

        n_per = len(f_per)
        n_prev = len(f_prev)
        n_total_365 = len(f_all)
        n_open = sum(1 for x in f_all if x.status in ('open', 'accepted', 'in_progress', 'paused', 'waiting_parts', 'parts_ordered', 'reopened') or not x.status)
        n_crit = sum(1 for x in f_all if (x.priority == 'critical') and (x.status or '') not in ('closed', 'resolved', 'rejected'))
        n_repeat = sum(1 for x in f_per if x.is_repeat)

        # Простой и ущерб за период
        dt_h = 0.0
        dmg_dt = 0.0
        labor_h = 0.0
        labor_cost = 0.0
        parts_cost = 0.0
        rate = safe_float(m.loss_per_hour) or 0.0
        for f in f_per:
            st = f.created_at
            en = f.resolved_at or (now if f.status != 'rejected' else st)
            fh = _downtime_working_hours(st, en)
            dt_h += fh
            dmg_dt += fh * rate
            s_min = sum((s.duration_minutes or 0) for s in (f.work_sessions or []))
            t_h = sum((t.time_spent_hours or 0) for t in (f.work_orders or []))
            lh = s_min / 60.0 + t_h
            labor_h += lh
            labor_cost += lh * labor_rate
            parts_cost += safe_float(f.parts_cost) or 0.0
        total_dmg = round(dmg_dt + labor_cost + parts_cost, 2)

        # Время до устранения (MTTR) за период
        res_hours = []
        for f in f_per:
            if f.resolved_at and f.created_at and f.resolved_at >= f.created_at:
                res_hours.append((f.resolved_at - f.created_at).total_seconds() / 3600.0)
        mttr_h = round(sum(res_hours) / len(res_hours), 1) if res_hours else None

        # MTBF (Mean Time Between Failures) по истории поломок за 365 дней
        mtbf_days = None
        days_since_last = None
        last_fault_at = f_all[-1].created_at if f_all else None
        if last_fault_at:
            days_since_last = max(0, (now - last_fault_at).days)
        if len(f_all) >= 2:
            span_days = max(1.0, (f_all[-1].created_at - f_all[0].created_at).total_seconds() / 86400.0)
            mtbf_days = round(span_days / (len(f_all) - 1), 1)
            mtbf_values.append(mtbf_days)

        # Просроченные узлы/детали станка (MachinePart)
        m_parts = parts_by_m[m.id]
        overdue_parts = []
        for p in m_parts:
            p_rep_overdue = bool(p.next_replacement and p.next_replacement <= today)
            p_maint_overdue = bool(p.next_maintenance and p.next_maintenance <= today)
            if p_rep_overdue or p_maint_overdue:
                overdue_parts.append(p)
                overdue_parts_list.append({
                    'part_id': p.id, 'part_name': p.name, 'machine_id': m.id,
                    'machine_name': m.name, 'next_replacement': p.next_replacement,
                    'next_maintenance': p.next_maintenance, 'rep_overdue': p_rep_overdue,
                })

        # ТО: планы (просроченные / запланированные) и последнее выполненное ТО
        m_plans = plans_by_m[m.id]
        m_recs = recs_by_m[m.id]

        def _plan_is_overdue(mp):
            if mp.status != 'planned' or not mp.planned_start or mp.planned_start >= today:
                return False
            if mp.recurrence and mp.recurrence != 'none':
                # Повторяющийся план: если выполнение уже отмечено позже/в дату плана — не просрочен
                for mr in m_recs:
                    if not mr.date_performed:
                        continue
                    mr_d = mr.date_performed.date() if hasattr(mr.date_performed, 'date') else mr.date_performed
                    if mr_d >= mp.planned_start and (mp.title or '').lower() in (mr.description or '').lower():
                        return False
            return True

        overdue_plans = [mp for mp in m_plans if _plan_is_overdue(mp)]
        done_plans = [mp for mp in m_plans if mp.status in ('done', 'completed')]
        last_to_date = None
        if m_recs:
            last_to_date = max((r.date_performed.date() if hasattr(r.date_performed, 'date') else r.date_performed)
                               for r in m_recs if r.date_performed)
        elif done_plans:
            ds = [mp.actual_end or mp.planned_start for mp in done_plans if (mp.actual_end or mp.planned_start)]
            last_to_date = max(ds) if ds else None

        next_plan = min([mp.planned_start for mp in m_plans if mp.status == 'planned' and mp.planned_start and mp.planned_start >= today], default=None)

        # Ножи / износ инструмента (плановая замена ножей — норма, не снижает индекс здоровья безпроблемного станка)
        m_knives = knife_by_m[m.id]
        max_knife_wear = max((k['wear_percent'] for k in m_knives), default=0.0)
        knife_overdue = any(k['overdue'] or k['wear_percent'] >= 80 for k in m_knives)

        # Индекс здоровья (0..100) — прозрачная формула на реальных данных
        score = 100.0
        score -= min(40.0, n_per * 4.5 + n_repeat * 7.0)
        if n_crit > 0:
            score -= 16.0
        elif n_open > 0:
            score -= 8.0
        if (m.status or '').lower() == 'broken':
            score -= 14.0
        elif (m.status or '').lower() == 'maintenance':
            score -= 4.0
        score -= min(18.0, (dt_h / 8.0) * 2.0)
        if overdue_plans:
            score -= min(12.0, len(overdue_plans) * 6.0)
        if overdue_parts:
            score -= min(10.0, len(overdue_parts) * 4.0)
        score = max(5.0, min(100.0, round(score)))

        if score >= 80:
            health_band = 'good'
            health_label = 'Gezond'
            health_icon = '🟢'
        elif score >= 60:
            health_band = 'warn'
            health_label = 'Aandacht'
            health_icon = '🟡'
        else:
            health_band = 'crit'
            health_label = 'Kritiek'
            health_icon = '🔴'

        # Тренд по сравнению с предыдущим таким же периодом
        if n_per > n_prev:
            trend = 'up'
        elif n_per < n_prev:
            trend = 'down'
        else:
            trend = 'flat'

        # Прозрачные сигналы риска (rule-based)
        risk_flags = []
        if n_crit > 0:
            risk_flags.append('Kritieke storing actief')
        if n_repeat > 0:
            risk_flags.append(f'{n_repeat}× herhaling (<14d)')
        if n_per >= 5:
            risk_flags.append(f'{n_per} storingen in {days}d')
        elif n_per >= 3 and days >= 90:
            risk_flags.append(f'{n_per} storingen in {days}d')
        if (m.status or '').lower() == 'broken':
            risk_flags.append('Status: defect')
        if overdue_plans:
            risk_flags.append(f'{len(overdue_plans)}× TO achterstallig')
        if overdue_parts:
            risk_flags.append(f'{len(overdue_parts)}× slijtdeel over tijd')
        if not risk_flags:
            if next_plan:
                risk_flags.append(f'OK · volgende TO {next_plan.strftime("%d-%m")}')
            elif last_fault_at:
                risk_flags.append(f'Stabil · laatste storing {days_since_last}d geleden')
            else:
                risk_flags.append('Geen storingen geregistreerd')

        # Выпуск / наработка (PlanProduction)
        pr = prod_by_m.get(m.id) or {'qty': 0.0, 'hours': 0.0, 'defect': 0.0}
        output_kg_per_fault = round(pr['qty'] / n_per, 1) if (n_per > 0 and pr['qty'] > 0) else None

        # Главная причина поломок этого станка за период
        m_reason_c = defaultdict(int)
        for f in f_per:
            m_reason_c[f.reason.name_nl if f.reason else 'Onbekend'] += 1
        top_reason = max(m_reason_c.items(), key=lambda kv: kv[1])[0] if m_reason_c else '—'

        row = {
            'machine': m,
            'machine_id': m.id,
            'machine_name': m.name,
            'manufacturer': m.manufacturer or '',
            'section_name': m.section.name if m.section else '—',
            'status': m.status or 'active',
            'faults_period': n_per,
            'faults_prev': n_prev,
            'faults_365': n_total_365,
            'faults_open': n_open,
            'faults_crit': n_crit,
            'repeat_count': n_repeat,
            'trend': trend,
            'downtime_h': round(dt_h, 1),
            'labor_h': round(labor_h, 1),
            'damage_eur': total_dmg,
            'mtbf_days': mtbf_days,
            'mttr_h': mttr_h,
            'days_since_last': days_since_last,
            'last_fault_at': last_fault_at,
            'overdue_plans': len(overdue_plans),
            'overdue_parts': len(overdue_parts),
            'overdue_parts_list': overdue_parts,
            'last_to_date': last_to_date,
            'next_plan': next_plan,
            'max_knife_wear': max_knife_wear,
            'knife_overdue': knife_overdue,
            'prod_qty': round(pr['qty'], 1),
            'prod_hours': round(pr['hours'], 1),
            'prod_defect': round(pr['defect'], 1),
            'output_kg_per_fault': output_kg_per_fault,
            'top_reason': top_reason,
            'health_score': int(score),
            'health_band': health_band,
            'health_label': health_label,
            'health_icon': health_icon,
            'risk_flags': risk_flags,
        }
        rows.append(row)

        fleet_health_sum += score
        fleet_faults += n_per
        fleet_repeats += n_repeat
        fleet_downtime_h += dt_h
        fleet_damage_eur += total_dmg
        fleet_labor_h += labor_h
        if overdue_plans or overdue_parts:
            fleet_overdue_maint += 1

    # Фильтрация по светофору
    if status_filter == 'crit':
        filtered_rows = [r for r in rows if r['health_band'] == 'crit']
    elif status_filter == 'warn':
        filtered_rows = [r for r in rows if r['health_band'] == 'warn']
    elif status_filter == 'problem':
        filtered_rows = [r for r in rows if r['health_band'] in ('crit', 'warn')]
    elif status_filter == 'good':
        filtered_rows = [r for r in rows if r['health_band'] == 'good']
    else:
        filtered_rows = list(rows)

    # Сортировка таблицы: сначала худший индекс здоровья (меньше = хуже), потом больше поломок
    filtered_rows.sort(key=lambda r: (r['health_score'], -r['faults_period'], -r['damage_eur']))

    # Топ-10 проблемных станков (по реальному числу поломок + низкий health_score + ущерб)
    problem_rows = [r for r in rows if r['faults_period'] > 0 or r['faults_365'] > 0 or r['health_score'] < 80]
    problem_rows.sort(key=lambda r: (-r['faults_period'], r['health_score'], -r['damage_eur']))
    top_problem = problem_rows[:10]

    # Топ причин поломок за период
    reasons_breakdown = []
    for rk, d in reason_counts.items():
        reasons_breakdown.append({
            'reason_id': rk,
            'name': d['name'],
            'category': d['category'],
            'count': d['count'],
            'repeat': d['repeat'],
            'downtime_h': round(d['downtime_h'], 1),
            'machines_count': len(d['machines']),
        })
    reasons_breakdown.sort(key=lambda x: (-x['count'], -x['downtime_h']))

    CAT_NL = {
        'mechanical': 'Mechanisch', 'electrical': 'Elektrisch', 'pneumatic': 'Pneumatiek',
        'wear': 'Slijtage', 'hygiene': 'Hygiëne / Water', 'operator': 'Bediening',
        'other': 'Overig',
    }
    category_breakdown = []
    for ck, d in cat_counts.items():
        category_breakdown.append({
            'category': ck, 'label': CAT_NL.get(ck, ck),
            'count': d['count'], 'repeat': d['repeat'],
            'downtime_h': round(d['downtime_h'], 1),
        })
    category_breakdown.sort(key=lambda x: -x['count'])

    n_m = len(rows)
    totals = {
        'machines_total': n_m,
        'machines_crit': sum(1 for r in rows if r['health_band'] == 'crit'),
        'machines_warn': sum(1 for r in rows if r['health_band'] == 'warn'),
        'machines_good': sum(1 for r in rows if r['health_band'] == 'good'),
        'avg_health': round(fleet_health_sum / n_m, 1) if n_m else 100.0,
        'avg_mtbf': round(sum(mtbf_values) / len(mtbf_values), 1) if mtbf_values else None,
        'faults_period': fleet_faults,
        'faults_prev': sum(r['faults_prev'] for r in rows),
        'repeat_faults': fleet_repeats,
        'repeat_pct': round((fleet_repeats / fleet_faults) * 100.0, 1) if fleet_faults else 0.0,
        'downtime_h': round(fleet_downtime_h, 1),
        'labor_h': round(fleet_labor_h, 1),
        'damage_eur': round(fleet_damage_eur, 2),
        'overdue_maint': fleet_overdue_maint,
        'top_reason_name': reasons_breakdown[0]['name'] if reasons_breakdown else '—',
        'top_reason_count': reasons_breakdown[0]['count'] if reasons_breakdown else 0,
    }

    sections = FactorySection.query.order_by(FactorySection.name).all()
    return {
        'machines': filtered_rows,
        'all_rows_count': n_m,
        'top_problem': top_problem,
        'reasons_breakdown': reasons_breakdown,
        'category_breakdown': category_breakdown,
        'knife_items': knife_items,
        'overdue_parts': overdue_parts_list,
        'totals': totals,
        'days': days,
        'section_id': section_id,
        'status_filter': status_filter,
        'sections': sections,
    }


@bp.route('/')
@login_required
@role_required('admin', 'director', 'technician')
def reliability_dashboard():
    """Раздел «Надёжность станков» (Betrouwbaarheid machines)."""
    days = safe_int(request.args.get('days'), 90) or 90
    if days not in (30, 90, 180, 365):
        days = 90
    section_id = safe_int(request.args.get('section_id')) or None
    status_filter = (request.args.get('filter') or 'all').strip().lower()
    if status_filter not in ('all', 'problem', 'crit', 'warn', 'good'):
        status_filter = 'all'
    data = compute_reliability_data(days=days, section_id=section_id, status_filter=status_filter)
    return render_template('reliability.html', **data, today=now_local().date())


@bp.route('/export.xlsx')
@login_required
@role_required('admin', 'director', 'technician')
def reliability_export_xlsx():
    """Экспорт отчёта «Betrouwbaarheid machines» в Excel (.xlsx)."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    days = safe_int(request.args.get('days'), 90) or 90
    section_id = safe_int(request.args.get('section_id')) or None
    data = compute_reliability_data(days=days, section_id=section_id, status_filter='all')

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Betrouwbaarheid'
    headers = [
        'Machine', 'Afdeling', 'Status', 'Gezondheid (0-100)', 'Classe',
        f'Storingen ({days}d)', 'Vorige periode', 'Herhaling (<14d)', 'Open',
        'MTBF (dagen)', 'MTTR (uren)', 'Stilstand (u)', 'Schade (EUR)',
        'Achterstallig TO', 'Slijtdelen over tijd', 'Messen slijtage %',
        'Hoofdoorzaak', 'Signalen / Risico',
    ]
    ws.append(headers)
    hdr_fill = PatternFill('solid', fgColor='1A1A2E')
    hdr_font = Font(bold=True, color='FFFFFF')
    for cell in ws[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal='center')

    for r in data['machines']:
        ws.append([
            r['machine_name'], r['section_name'], r['status'], r['health_score'], r['health_label'],
            r['faults_period'], r['faults_prev'], r['repeat_count'], r['faults_open'],
            r['mtbf_days'] if r['mtbf_days'] is not None else '—',
            r['mttr_h'] if r['mttr_h'] is not None else '—',
            r['downtime_h'], r['damage_eur'],
            r['overdue_plans'], r['overdue_parts'], r['max_knife_wear'],
            r['top_reason'], '; '.join(r['risk_flags']),
        ])
    for col in ws.columns:
        w = max(len(str(c.value or '')) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(42, max(10, w + 3))

    # Лист 2: Oorzaken
    ws2 = wb.create_sheet('Storingsoorzaken')
    ws2.append(['Oorzaak', 'Categorie', 'Aantal storingen', 'Herhaling (<14d)', 'Stilstand (u)', 'Aantal machines'])
    for c in ws2[1]:
        c.fill = hdr_fill
        c.font = hdr_font
    for rb in data['reasons_breakdown']:
        ws2.append([rb['name'], rb['category'], rb['count'], rb['repeat'], rb['downtime_h'], rb['machines_count']])
    for col in ws2.columns:
        w = max(len(str(c.value or '')) for c in col)
        ws2.column_dimensions[col[0].column_letter].width = min(36, max(12, w + 3))

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f'betrouwbaarheid_machines_{days}d_{now_local().strftime("%Y%m%d")}.xlsx'
    return Response(
        buf.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{fname}"'},
    )


@bp.route('/export.pdf')
@login_required
@role_required('admin', 'director', 'technician')
def reliability_export_pdf():
    """Экспорт отчёта «Betrouwbaarheid machines» в PDF (A4 liggend)."""
    FPDF = ensure_fpdf().FPDF
    days = safe_int(request.args.get('days'), 90) or 90
    section_id = safe_int(request.args.get('section_id')) or None
    data = compute_reliability_data(days=days, section_id=section_id, status_filter='all')
    tot = data['totals']

    font_path = find_pdf_font()
    uni = bool(font_path)
    def t(s):
        s = '' if s is None else str(s)
        s = s.replace('—', '-').replace('–', '-').replace('🟢', '+').replace('🟡', '!').replace('🔴', '!!')
        return s if uni else s.encode('latin-1', 'replace').decode('latin-1')

    pdf = FPDF(orientation='L', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=12)
    fn = 'AppFont' if uni else 'Helvetica'
    if uni:
        try:
            pdf.add_font('AppFont', '', font_path)
            pdf.add_font('AppFont', 'B', font_path)
        except Exception:
            uni = False
            fn = 'Helvetica'
    pdf.add_page()
    pdf.set_font(fn, 'B', 15)
    pdf.cell(0, 8, t(f'BETROUWBAARHEID MACHINES - ProMaster ({days} dagen)'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 9)
    pdf.cell(0, 5, t(
        f"Datum: {now_local().strftime('%d-%m-%Y %H:%M')} | Machines: {tot.get('machines_total', 0)} "
        f"| Gem. gezondheid: {tot.get('avg_health', 0)}/100 | Storingen: {tot.get('faults_period', 0)} "
        f"| Herhaling (<14d): {tot.get('repeat_faults', 0)} ({tot.get('repeat_pct', 0)}%) "
        f"| Stilstand: {tot.get('downtime_h', 0)}u | Schade: EUR {tot.get('damage_eur', 0):.2f}"
    ), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    # Top 15 machines tabel
    cols = [('Machine', 52), ('Afdeling', 34), ('Score', 16), ('Klasse', 22), ('Stor.', 16),
            ('Herh.', 15), ('MTBF', 18), ('Stilstand', 20), ('Schade EUR', 22), ('Hoofdoorzaak', 56)]
    pdf.set_font(fn, 'B', 8)
    pdf.set_fill_color(26, 26, 46)
    pdf.set_text_color(255)
    for title, w in cols:
        pdf.cell(w, 7, t(title), border=1, fill=True)
    pdf.ln()
    pdf.set_text_color(30)
    pdf.set_font(fn, '', 8)

    for r in data['machines'][:40]:
        pdf.cell(52, 6, t(r['machine_name'][:28]), border=1)
        pdf.cell(34, 6, t(r['section_name'][:18]), border=1)
        pdf.cell(16, 6, t(f"{r['health_score']}/100"), border=1)
        pdf.cell(22, 6, t(r['health_label']), border=1)
        pdf.cell(16, 6, t(r['faults_period']), border=1)
        pdf.cell(15, 6, t(r['repeat_count']), border=1)
        pdf.cell(18, 6, t(f"{r['mtbf_days']}d" if r['mtbf_days'] is not None else '-'), border=1)
        pdf.cell(20, 6, t(f"{r['downtime_h']}u"), border=1)
        pdf.cell(22, 6, t(f"{r['damage_eur']:.2f}"), border=1)
        pdf.cell(56, 6, t(r['top_reason'][:32]), border=1)
        pdf.ln()

    if data['reasons_breakdown']:
        pdf.ln(4)
        pdf.set_font(fn, 'B', 11)
        pdf.cell(0, 7, t('TOP STORINGSOORZAKEN'), new_x='LMARGIN', new_y='NEXT')
        pdf.set_font(fn, '', 8)
        for rb in data['reasons_breakdown'][:12]:
            pdf.cell(120, 6, t(f"• {rb['name']} ({rb['category']})"), border=1)
            pdf.cell(35, 6, t(f"{rb['count']} storingen"), border=1)
            pdf.cell(35, 6, t(f"{rb['repeat']} herhaling"), border=1)
            pdf.cell(35, 6, t(f"{rb['downtime_h']}u stilstand"), border=1)
            pdf.ln()

    raw = bytes(pdf.output())
    fname = f'betrouwbaarheid_machines_{days}d_{now_local().strftime("%Y%m%d")}.pdf'
    return Response(
        raw,
        mimetype='application/pdf',
        headers={'Content-Disposition': f'inline; filename="{fname}"'},
    )
