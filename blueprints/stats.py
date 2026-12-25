"""
Stats blueprint — statistics pages and export
"""
from datetime import datetime, timedelta

from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify, send_file, Response
from flask_login import login_required, current_user
from flask_babel import gettext as _
from sqlalchemy import func, case

import io

from models import (db, FaultReport, Machine, MachinePart, VoorraadItem, VoorraadMutatie,
                    User, TechnicalWorkOrder, WorkReport, TimeEntry, MaintenancePlan,
                    Opdracht, Monteur, FactorySection, GasCylinder, ResponsibleGroup,
                    UserActivityLog, now_local)
from utils import role_required, safe_int, safe_date
from models import now_local

bp = Blueprint('stats', __name__)


@bp.route('/stats/faults')
@login_required
@role_required('admin', 'director', 'technician')
def stats_faults():
    from sqlalchemy.orm import joinedload, selectinload
    from models import FaultStatusHistory
    from datetime import timedelta as _td
    total, open_count, in_progress, resolved = db.session.query(
        func.count(FaultReport.id),
        func.coalesce(func.sum(case((FaultReport.status == 'open', 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.status.in_(['accepted', 'in_progress']), 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.status == 'resolved', 1), else_=0)), 0),
    ).one()

    by_machine = db.session.query(
        Machine.name, db.func.count(FaultReport.id)
    ).join(FaultReport).group_by(Machine.name).all()

    by_priority = db.session.query(
        FaultReport.priority, db.func.count(FaultReport.id)
    ).group_by(FaultReport.priority).all()

    # Среднее время ремонта — с eager loading и предзагруженным status_history (0 N+1!)
    from blueprints.faults import fault_work_hours
    done = (FaultReport.query
            .options(joinedload(FaultReport.technician),
                     joinedload(FaultReport.machine),
                     selectinload(FaultReport.assigned_technicians),
                     selectinload(FaultReport.status_history))
            .filter(FaultReport.status.in_(['resolved', 'closed']))
            .order_by(FaultReport.id.desc()).limit(200).all())
    mech_hours, mach_hours, all_hours = {}, {}, []
    now_t = now_local()
    for f in done:
        h = fault_work_hours(f, hist=f.status_history, now=now_t)
        if h is None:
            continue
        all_hours.append(h)
        t = f.technician or (f.assigned_technicians[0] if f.assigned_technicians else None)
        name = ((t.display_name or t.username) if t else '?')
        mech_hours.setdefault(name, []).append(h)
        mach_hours.setdefault((f.machine.name if f.machine else f.target_name or '?'), []).append(h)

    def _avg_rows(d):
        return sorted(((k, round(sum(v) / len(v), 1), len(v)) for k, v in d.items()),
                      key=lambda x: -x[1])
    avg_repair_time = round(sum(all_hours) / len(all_hours), 1) if all_hours else None
    by_mechanic_time = _avg_rows(mech_hours)
    by_machine_time = _avg_rows(mach_hours)

    return render_template('stats_faults.html',
        total=total, open_count=open_count, in_progress=in_progress, resolved=resolved,
        by_machine=by_machine, by_priority=by_priority,
        avg_repair_time=avg_repair_time,
        by_mechanic_time=by_mechanic_time, by_machine_time=by_machine_time)

@bp.route('/stats/full')
@login_required
@role_required('admin', 'director')
def stats_full():
    """Full statistics page with all metrics"""
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    
    d_from_p = safe_date(date_from) if date_from else None
    d_to_p = safe_date(date_to) if date_to else None
    if d_from_p and d_to_p:
        d_from = datetime.combine(d_from_p.date() if hasattr(d_from_p, 'date') else d_from_p, datetime.min.time())
        d_to = datetime.combine(d_to_p.date() if hasattr(d_to_p, 'date') else d_to_p, datetime.min.time()) + timedelta(days=1)
        period = max(1, (d_to - d_from).days)
    else:
        period = max(1, safe_int(request.args.get('period'), 30))
        d_from = (now_local() - timedelta(days=period)).replace(hour=0, minute=0, second=0, microsecond=0)
        d_to = now_local() + timedelta(days=1)
        date_from = d_from.strftime('%Y-%m-%d')
        date_to = (d_to - timedelta(days=1)).strftime('%Y-%m-%d')

    # Faults stats (объединяем где возможно и учитываем d_to!)
    f_tot, f_per, f_open, f_res, f_crit = db.session.query(
        func.count(FaultReport.id),
        func.coalesce(func.sum(case((db.and_(FaultReport.created_at >= d_from, FaultReport.created_at < d_to), 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.status == 'resolved', 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.priority == 'critical', 1), else_=0)), 0),
    ).one()
    faults_total, faults_period, faults_open, faults_resolved, faults_critical = int(f_tot or 0), int(f_per or 0), int(f_open or 0), int(f_res or 0), int(f_crit or 0)

    faults_by_priority = db.session.query(
        FaultReport.priority, db.func.count(FaultReport.id)
    ).filter(FaultReport.created_at >= d_from, FaultReport.created_at < d_to).group_by(FaultReport.priority).all()

    faults_by_status = db.session.query(
        FaultReport.status, db.func.count(FaultReport.id)
    ).group_by(FaultReport.status).all()

    top_machines = db.session.query(
        Machine.name, db.func.count(FaultReport.id).label('cnt')
    ).join(FaultReport).filter(FaultReport.created_at >= d_from, FaultReport.created_at < d_to).group_by(Machine.name).order_by(db.desc('cnt')).limit(10).all()

    # Warehouse stats (2 агрегата вместо 5 COUNT)
    warehouse_total, warehouse_low = db.session.query(
        func.count(VoorraadItem.id),
        func.coalesce(func.sum(case((db.and_(VoorraadItem.minimum > 0, VoorraadItem.hoeveelheid <= VoorraadItem.minimum), 1), else_=0)), 0),
    ).one()
    warehouse_total, warehouse_low = int(warehouse_total or 0), int(warehouse_low or 0)
    warehouse_incoming, warehouse_outgoing = db.session.query(
        func.coalesce(func.sum(case((VoorraadMutatie.type == 'inkomend', 1), else_=0)), 0),
        func.coalesce(func.sum(case((VoorraadMutatie.type == 'uitgaand', 1), else_=0)), 0),
    ).filter(VoorraadMutatie.aangemaakt >= d_from, VoorraadMutatie.aangemaakt < d_to).one()
    warehouse_incoming, warehouse_outgoing = int(warehouse_incoming or 0), int(warehouse_outgoing or 0)

    # Users stats
    users_total = User.query.filter(User.is_active_user == True).count()
    users_online = UserActivityLog.query.filter(UserActivityLog.action == 'login', UserActivityLog.created_at >= now_local() - timedelta(hours=1)).count()

    # TWO stats одним агрегатом
    two_total, two_active, two_completed, two_cancelled = db.session.query(
        func.count(TechnicalWorkOrder.id),
        func.coalesce(func.sum(case((TechnicalWorkOrder.status.in_(['draft', 'assigned', 'in_progress', 'pending_approval']), 1), else_=0)), 0),
        func.coalesce(func.sum(case((TechnicalWorkOrder.status == 'completed', 1), else_=0)), 0),
        func.coalesce(func.sum(case((TechnicalWorkOrder.status == 'cancelled', 1), else_=0)), 0),
    ).one()
    two_total, two_active, two_completed, two_cancelled = int(two_total or 0), int(two_active or 0), int(two_completed or 0), int(two_cancelled or 0)

    from models import Monteur, two_workers
    # Один GROUP BY вместо N+1 по механикам
    two_stat_rows = (db.session.query(
        two_workers.c.worker_id,
        TechnicalWorkOrder.status,
        func.count(TechnicalWorkOrder.id),
    ).join(TechnicalWorkOrder, TechnicalWorkOrder.id == two_workers.c.two_id)
     .group_by(two_workers.c.worker_id, TechnicalWorkOrder.status).all())
    two_by_wid = {}
    for wid, st, cnt in two_stat_rows:
        d = two_by_wid.setdefault(wid, {'open': 0, 'completed': 0, 'cancelled': 0, 'total': 0})
        d['total'] += int(cnt or 0)
        if st == 'completed':
            d['completed'] += int(cnt or 0)
        elif st == 'cancelled':
            d['cancelled'] += int(cnt or 0)
        elif (st or '') not in ('done', 'closed'):
            d['open'] += int(cnt or 0)
    two_by_mechanic = []
    for m in Monteur.query.order_by(Monteur.naam).all():
        d = two_by_wid.get(m.id, {'open': 0, 'completed': 0, 'cancelled': 0, 'total': 0})
        two_by_mechanic.append({'name': m.naam, **d})

    # Gas cylinder stats одним GROUP BY
    cyl_rows = {
        (gt, st): int(cnt or 0)
        for gt, st, cnt in db.session.query(GasCylinder.gas_type, GasCylinder.status, func.count(GasCylinder.id))
        .filter(GasCylinder.status.in_(['full', 'in_use']))
        .group_by(GasCylinder.gas_type, GasCylinder.status).all()
    }
    cyl_n2_full = int(cyl_rows.get(('nitrogen', 'full'), 0))
    cyl_n2_in_use = int(cyl_rows.get(('nitrogen', 'in_use'), 0))
    cyl_co2_full = int(cyl_rows.get(('co2', 'full'), 0))
    cyl_co2_in_use = int(cyl_rows.get(('co2', 'in_use'), 0))

    section_filter = request.args.get('section', '')
    group_filter = request.args.get('group', '')

    from sqlalchemy.orm import joinedload
    machines_q = Machine.query.options(joinedload(Machine.section)).order_by(Machine.name)
    sec_id_int = safe_int(section_filter)
    if sec_id_int:
        machines_q = machines_q.filter_by(section_id=sec_id_int)

    all_machines = machines_q.all()
    sections = FactorySection.query.order_by(FactorySection.name).all()
    groups = ResponsibleGroup.query.order_by(ResponsibleGroup.name).all()

    machine_report = []
    m_ids = [m.id for m in all_machines]
    fault_stats = db.session.query(
        FaultReport.machine_id,
        func.count().label('total_faults'),
        func.sum(case((db.and_(FaultReport.created_at >= d_from, FaultReport.created_at < d_to), 1), else_=0)).label('period_faults'),
        func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)).label('open_faults'),
        func.sum(case((FaultReport.priority == 'critical', 1), else_=0)).label('critical_faults')
    ).filter(FaultReport.machine_id.isnot(None), FaultReport.machine_id.in_(m_ids) if m_ids else False).group_by(FaultReport.machine_id).all()
    fault_map = {mid: (tf, pf, of_, cf) for mid, tf, pf, of_, cf in fault_stats}

    # Последнее замечание по каждому станку одним запросом (вместо N+1!)
    last_faults = {}
    if fault_map:
        max_fids = [r[0] for r in db.session.query(func.max(FaultReport.id)).filter(FaultReport.machine_id.in_(list(fault_map.keys()))).group_by(FaultReport.machine_id).all() if r[0]]
        if max_fids:
            for lf in FaultReport.query.filter(FaultReport.id.in_(max_fids)).all():
                last_faults[lf.machine_id] = lf

    machine_map = {m.id: m for m in all_machines}
    for mid, (tf, pf, of_, cf) in fault_map.items():
        m = machine_map.get(mid)
        if m:
            machine_report.append({
                'machine': m,
                'total_faults': tf,
                'period_faults': pf or 0,
                'open_faults': of_ or 0,
                'critical_faults': cf or 0,
                'last_fault': last_faults.get(mid),
            })
    # Add machines with no faults
    fault_machine_ids = set(fault_map.keys())
    for m in all_machines:
        if m.id not in fault_machine_ids:
            machine_report.append({
                'machine': m, 'total_faults': 0, 'period_faults': 0,
                'open_faults': 0, 'critical_faults': 0, 'last_fault': None,
            })
    
    # Sort by period faults descending
    machine_report.sort(key=lambda x: x['period_faults'], reverse=True)
    
    return render_template('stats_full.html',
        period=period, d_from=d_from, date_from=date_from, date_to=date_to,
        faults_total=faults_total, faults_period=faults_period, faults_open=faults_open,
        faults_resolved=faults_resolved, faults_critical=faults_critical,
        faults_by_priority=faults_by_priority, faults_by_status=faults_by_status,
        top_machines=top_machines,
        warehouse_total=warehouse_total, warehouse_low=warehouse_low,
        warehouse_incoming=warehouse_incoming, warehouse_outgoing=warehouse_outgoing,
        users_total=users_total, users_online=users_online,
        cyl_n2_full=cyl_n2_full, cyl_n2_in_use=cyl_n2_in_use,
        cyl_co2_full=cyl_co2_full, cyl_co2_in_use=cyl_co2_in_use,
        two_total=two_total, two_active=two_active, two_completed=two_completed,
        two_cancelled=two_cancelled, two_by_mechanic=two_by_mechanic,
        machine_report=machine_report, sections=sections, groups=groups,
        section_filter=section_filter, group_filter=group_filter)

@bp.route('/stats/full/export')
@login_required
@role_required('admin', 'director')
def stats_export():
    """Export full statistics in various formats"""
    format_type = request.args.get('format', 'pdf')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    import io
    from flask import send_file
    
    if date_from and date_to:
        d_from = datetime.strptime(date_from, '%Y-%m-%d')
        d_to = datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)
        period = (d_to - d_from).days
    else:
        period = safe_int(request.args.get('period'), 30)
        d_from = now_local() - timedelta(days=period)
        d_to = now_local() + timedelta(days=1)
        date_from = d_from.strftime('%Y-%m-%d')
        date_to = (d_to - timedelta(days=1)).strftime('%Y-%m-%d')
    
    # Collect all stats
    stats = {
        'period': f'{date_from} — {date_to}',
        'date': now_local().strftime('%d.%m.%Y %H:%M'),
        'faults': {
            'total': FaultReport.query.count(),
            'period': FaultReport.query.filter(FaultReport.created_at >= d_from).count(),
            'open': FaultReport.query.filter(FaultReport.status.in_(['open', 'accepted', 'in_progress'])).count(),
            'resolved': FaultReport.query.filter(FaultReport.status == 'resolved').count(),
            'critical': FaultReport.query.filter(FaultReport.priority == 'critical').count(),
        },
        'warehouse': {
            'total': VoorraadItem.query.count(),
            'low_stock': VoorraadItem.query.filter(VoorraadItem.hoeveelheid <= VoorraadItem.minimum).count(),
            'incoming': VoorraadMutatie.query.filter(VoorraadMutatie.type == 'inkomend', VoorraadMutatie.aangemaakt >= d_from).count(),
            'outgoing': VoorraadMutatie.query.filter(VoorraadMutatie.type == 'uitgaand', VoorraadMutatie.aangemaakt >= d_from).count(),
        },
        'users': {
            'total': User.query.filter(User.is_active_user == True).count(),
        },
        'two': {
            'total': TechnicalWorkOrder.query.count(),
            'active': TechnicalWorkOrder.query.filter(TechnicalWorkOrder.status.in_(['draft', 'assigned', 'in_progress'])).count(),
            'completed': TechnicalWorkOrder.query.filter_by(status='completed').count(),
        }
    }
    
    # Machine report — 1 GROUP BY вместо 4N+1 запросов
    section_id_e = safe_int(request.args.get('section', ''))
    from sqlalchemy.orm import joinedload as _jl
    machines_q = Machine.query.options(_jl(Machine.section)).order_by(Machine.name)
    if section_id_e:
        machines_q = machines_q.filter_by(section_id=section_id_e)
    m_list = machines_q.all()
    m_ids = [m.id for m in m_list]
    f_rows = db.session.query(
        FaultReport.machine_id,
        func.count(FaultReport.id),
        func.coalesce(func.sum(case((db.and_(FaultReport.created_at >= d_from, FaultReport.created_at < d_to), 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)), 0),
        func.coalesce(func.sum(case((FaultReport.priority == 'critical', 1), else_=0)), 0),
    ).filter(FaultReport.machine_id.in_(m_ids) if m_ids else False).group_by(FaultReport.machine_id).all()
    fmap = {mid: (int(tf or 0), int(pf or 0), int(of_ or 0), int(cf or 0)) for mid, tf, pf, of_, cf in f_rows}
    machine_data = []
    for m in m_list:
        tf, pf, of_, cf = fmap.get(m.id, (0, 0, 0, 0))
        machine_data.append({
            'name': m.name, 'type': m.machine_type or '', 'serial': m.serial_number or '',
            'section': m.section.name if m.section else '',
            'total': tf, 'period': pf, 'open': of_, 'critical': cf
        })
    machine_data.sort(key=lambda x: x['period'], reverse=True)
    
    # Top machines
    top_machines = db.session.query(
        Machine.name, db.func.count(FaultReport.id).label('cnt')
    ).join(FaultReport).filter(FaultReport.created_at >= d_from).group_by(Machine.name).order_by(db.desc('cnt')).limit(10).all()
    
    # By priority
    by_priority = db.session.query(
        FaultReport.priority, db.func.count(FaultReport.id)
    ).filter(FaultReport.created_at >= d_from).group_by(FaultReport.priority).all()
    
    filename = f'statistics_{period}days_{now_local().strftime("%Y%m%d")}'
    
    # === TXT ===
    if format_type == 'txt':
        lines = []
        lines.append('=' * 60)
        lines.append('STATISTIEK — CRM WERKPLAATS')
        lines.append(f'Periode: {stats["period"]}')
        lines.append(f'Datum: {stats["date"]}')
        lines.append('=' * 60)
        lines.append('')
        lines.append('--- STORINGSMELDINGEN ---')
        lines.append(f'Totaal: {stats["faults"]["total"]}')
        lines.append(f'In periode: {stats["faults"]["period"]}')
        lines.append(f'Open: {stats["faults"]["open"]}')
        lines.append(f'Opgelost: {stats["faults"]["resolved"]}')
        lines.append(f'Kritiek: {stats["faults"]["critical"]}')
        lines.append('')
        lines.append('Per prioriteit:')
        for p, c in by_priority:
            lines.append(f'  {p}: {c}')
        lines.append('')
        lines.append('Top machines per meldingen:')
        for name, cnt in top_machines:
            lines.append(f'  {name}: {cnt}')
        lines.append('')
        lines.append('--- VOORRAAD ---')
        lines.append(f'Totaal artikelen: {stats["warehouse"]["total"]}')
        lines.append(f'Lage voorraad: {stats["warehouse"]["low_stock"]}')
        lines.append(f'Invoer in periode: {stats["warehouse"]["incoming"]}')
        lines.append(f'Uitvoer in periode: {stats["warehouse"]["outgoing"]}')
        lines.append('')
        lines.append('--- TWO (WERKORDERS) ---')
        lines.append(f'Totaal: {stats["two"]["total"]}')
        lines.append(f'Actief: {stats["two"]["active"]}')
        lines.append(f'Voltooid: {stats["two"]["completed"]}')
        lines.append('')
        lines.append('--- GEBRUIKERS ---')
        lines.append(f'Actief: {stats["users"]["total"]}')
        lines.append('')
        lines.append('--- MACHINERAPPORT ---')
        lines.append(f'Totaal machines: {len(machine_data)}')
        lines.append('')
        lines.append(f'{"Machine":<25} {"Type":<15} {"Afdeling":<15} {"Totaal":>6} {"Periode":>7} {"Open":>5} {"Krt":>5}')
        lines.append('-' * 80)
        for m in machine_data:
            lines.append(f'{m["name"]:<25} {m["type"]:<15} {m["section"]:<15} {m["total"]:>6} {m["period"]:>7} {m["open"]:>5} {m["critical"]:>5}')
        lines.append('')
        lines.append('=' * 60)
        lines.append('ProMaster CRM - TechnicheDienst — Statistiek')
        
        from flask import Response
        return Response('\n'.join(lines), mimetype='text/plain',
            headers={'Content-Disposition': f'attachment;filename={filename}.txt'})
    
    # === CSV ===
    elif format_type == 'csv':
        import csv, io
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['ProMaster CRM - TechnicheDienst — Statistiek', stats['period'], stats['date']])
        writer.writerow([])
        writer.writerow(['MELDINGEN', 'Aantal'])
        writer.writerow(['Totaal', stats['faults']['total']])
        writer.writerow(['In periode', stats['faults']['period']])
        writer.writerow(['Open', stats['faults']['open']])
        writer.writerow(['Opgelost', stats['faults']['resolved']])
        writer.writerow(['Kritiek', stats['faults']['critical']])
        writer.writerow([])
        writer.writerow(['Prioriteit', 'Aantal'])
        for p, c in by_priority:
            writer.writerow([p, c])
        writer.writerow([])
        writer.writerow(['Machine', 'Meldingen'])
        for name, cnt in top_machines:
            writer.writerow([name, cnt])
        writer.writerow([])
        writer.writerow(['VOORRAAD', 'Aantal'])
        writer.writerow(['Totaal artikelen', stats['warehouse']['total']])
        writer.writerow(['Lage voorraad', stats['warehouse']['low_stock']])
        writer.writerow(['Invoer', stats['warehouse']['incoming']])
        writer.writerow(['Uitvoer', stats['warehouse']['outgoing']])
        writer.writerow([])
        writer.writerow(['MACHINERAPPORT'])
        writer.writerow(['Machine', 'Type', 'Serienummer', 'Afdeling', 'Totaal meldingen', 'In periode', 'Open', 'Kritiek'])
        for m in machine_data:
            writer.writerow([m['name'], m['type'], m['serial'], m['section'], m['total'], m['period'], m['open'], m['critical']])
        output.seek(0)
        from flask import Response
        return Response(output.getvalue(), mimetype='text/csv',
            headers={'Content-Disposition': f'attachment;filename={filename}.csv'})
    
    # === EXCEL ===
    elif format_type in ('excel', 'xlsx'):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        wb = Workbook()
        ws = wb.active
        ws.title = 'Statistiek'
        
        header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
        header_font = Font(bold=True, color='FFFFFF', size=11)
        title_font = Font(bold=True, size=14)
        section_font = Font(bold=True, size=12, color='2C3E50')
        thin_border = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
        
        ws['A1'] = 'Statistiek — ProMaster CRM - TechnicheDienst'
        ws['A1'].font = title_font
        ws['A2'] = f'Periode: {stats["period"]}'
        ws['A3'] = f'Datum: {stats["date"]}'
        
        row = 5
        ws.cell(row=row, column=1, value='STORINGSMELDINGEN').font = section_font
        row += 1
        for label, val in [('Totaal', stats['faults']['total']), ('In periode', stats['faults']['period']),
                           ('Open', stats['faults']['open']), ('Opgelost', stats['faults']['resolved']),
                           ('Kritiek', stats['faults']['critical'])]:
            ws.cell(row=row, column=1, value=label).border = thin_border
            ws.cell(row=row, column=2, value=val).border = thin_border
            row += 1
        
        row += 1
        ws.cell(row=row, column=1, value='Per prioriteit').font = section_font
        row += 1
        for p, c in by_priority:
            ws.cell(row=row, column=1, value=p).border = thin_border
            ws.cell(row=row, column=2, value=c).border = thin_border
            row += 1
        
        row += 1
        ws.cell(row=row, column=1, value='Top machines').font = section_font
        row += 1
        for name, cnt in top_machines:
            ws.cell(row=row, column=1, value=name).border = thin_border
            ws.cell(row=row, column=2, value=cnt).border = thin_border
            row += 1
        
        row += 1
        ws.cell(row=row, column=1, value='VOORRAAD').font = section_font
        row += 1
        for label, val in [('Totaal artikelen', stats['warehouse']['total']), ('Lage voorraad', stats['warehouse']['low_stock']),
                           ('Invoer', stats['warehouse']['incoming']), ('Uitvoer', stats['warehouse']['outgoing'])]:
            ws.cell(row=row, column=1, value=label).border = thin_border
            ws.cell(row=row, column=2, value=val).border = thin_border
            row += 1
        
        row += 1
        ws.cell(row=row, column=1, value='MACHINERAPPORT').font = section_font
        row += 1
        machine_headers = ['Machine', 'Type', 'Serienummer', 'Afdeling', 'Totaal meldingen', 'In periode', 'Open', 'Kritiek']
        for col, h in enumerate(machine_headers, 1):
            cell = ws.cell(row=row, column=col, value=h)
            cell.fill = header_fill
            cell.font = header_font
            cell.border = thin_border
        row += 1
        for m in machine_data:
            ws.cell(row=row, column=1, value=m['name']).border = thin_border
            ws.cell(row=row, column=2, value=m['type']).border = thin_border
            ws.cell(row=row, column=3, value=m['serial']).border = thin_border
            ws.cell(row=row, column=4, value=m['section']).border = thin_border
            ws.cell(row=row, column=5, value=m['total']).border = thin_border
            ws.cell(row=row, column=6, value=m['period']).border = thin_border
            ws.cell(row=row, column=7, value=m['open']).border = thin_border
            ws.cell(row=row, column=8, value=m['critical']).border = thin_border
            row += 1
        
        ws.column_dimensions['A'].width = 25
        ws.column_dimensions['B'].width = 15
        ws.column_dimensions['C'].width = 18
        ws.column_dimensions['D'].width = 15
        
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            download_name=f'{filename}.xlsx', as_attachment=True)
    
    # === WORD ===
    elif format_type == 'word':
        from docx import Document
        from docx.shared import Pt, RGBColor
        doc = Document()
        doc.add_heading('Statistiek — ProMaster CRM - TechnicheDienst', level=1)
        doc.add_paragraph(f'Periode: {stats["period"]}')
        doc.add_paragraph(f'Datum: {stats["date"]}')
        
        doc.add_heading('Storingsmeldingen', level=2)
        table = doc.add_table(rows=6, cols=2)
        table.style = 'Light Grid Accent 1'
        table.rows[0].cells[0].text = 'Kenmerk'
        table.rows[0].cells[1].text = 'Aantal'
        for i, (label, val) in enumerate([('Totaal', stats['faults']['total']), ('In periode', stats['faults']['period']),
                                           ('Open', stats['faults']['open']), ('Opgelost', stats['faults']['resolved']),
                                           ('Kritiek', stats['faults']['critical'])], 1):
            table.rows[i].cells[0].text = label
            table.rows[i].cells[1].text = str(val)
        
        doc.add_heading('Top machines per meldingen', level=2)
        table2 = doc.add_table(rows=len(top_machines)+1, cols=2)
        table2.style = 'Light Grid Accent 1'
        table2.rows[0].cells[0].text = 'Machine'
        table2.rows[0].cells[1].text = 'Meldingen'
        for i, (name, cnt) in enumerate(top_machines, 1):
            table2.rows[i].cells[0].text = name
            table2.rows[i].cells[1].text = str(cnt)
        
        doc.add_heading('Voorraad', level=2)
        table3 = doc.add_table(rows=5, cols=2)
        table3.style = 'Light Grid Accent 1'
        table3.rows[0].cells[0].text = 'Kenmerk'
        table3.rows[0].cells[1].text = 'Aantal'
        for i, (label, val) in enumerate([('Totaal artikelen', stats['warehouse']['total']), ('Lage voorraad', stats['warehouse']['low_stock']),
                                           ('Invoer', stats['warehouse']['incoming']), ('Uitvoer', stats['warehouse']['outgoing'])], 1):
            table3.rows[i].cells[0].text = label
            table3.rows[i].cells[1].text = str(val)
        
        doc.add_heading('Machinerapport', level=2)
        table5 = doc.add_table(rows=len(machine_data)+1, cols=8)
        table5.style = 'Light Grid Accent 1'
        for i, h in enumerate(['Machine', 'Type', 'Serienummer', 'Afdeling', 'Totaal', 'Periode', 'Open', 'Kritiek']):
            table5.rows[0].cells[i].text = h
        for i, m in enumerate(machine_data, 1):
            table5.rows[i].cells[0].text = m['name']
            table5.rows[i].cells[1].text = m['type']
            table5.rows[i].cells[2].text = m['serial']
            table5.rows[i].cells[3].text = m['section']
            table5.rows[i].cells[4].text = str(m['total'])
            table5.rows[i].cells[5].text = str(m['period'])
            table5.rows[i].cells[6].text = str(m['open'])
            table5.rows[i].cells[7].text = str(m['critical'])
        
        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            download_name=f'{filename}.docx', as_attachment=True)
    
    # === PDF ===
    elif format_type == 'pdf':
        from utils import ensure_fpdf, find_pdf_font
        try:
            FPDF = ensure_fpdf().FPDF
        except Exception:
            return jsonify({'error': 'PDF unavailable'}), 500
        font_path = find_pdf_font()
        unicode_font = bool(font_path)

        def pdf_text(s):
            s = str(s if s is not None else '')
            return s if unicode_font else s.encode('latin-1', 'replace').decode('latin-1')

        class StatsPDF(FPDF):
            def header(self):
                fn = 'AppFont' if unicode_font else 'Helvetica'
                self.set_font(fn, 'B', 14)
                self.cell(0, 8, pdf_text('Statistiek — ProMaster CRM - TechnicheDienst'), new_x='LMARGIN', new_y='NEXT')
                self.set_font(fn, '', 9)
                self.cell(0, 5, pdf_text(f'{stats["period"]} | {stats["date"]}'), new_x='LMARGIN', new_y='NEXT')
                self.ln(2)

            def footer(self):
                fn = 'AppFont' if unicode_font else 'Helvetica'
                self.set_y(-12)
                self.set_font(fn, '', 7)
                self.set_text_color(128)
                self.cell(0, 8, pdf_text(f'CRM — {self.page_no()}/{{nb}}'), align='C')

        pdf = StatsPDF(orientation='L', unit='mm', format='A4')
        pdf.alias_nb_pages()
        pdf.set_auto_page_break(auto=True, margin=15)
        if unicode_font:
            try:
                pdf.add_font('AppFont', '', font_path)
                pdf.add_font('AppFont', 'B', font_path)
                base_font = 'AppFont'
            except Exception:
                unicode_font = False
                base_font = 'Helvetica'
        else:
            base_font = 'Helvetica'
        pdf.add_page()

        def section(t):
            pdf.set_font(base_font, 'B', 11)
            pdf.set_text_color(44, 62, 80)
            pdf.cell(0, 8, pdf_text(t), new_x='LMARGIN', new_y='NEXT')
            pdf.set_text_color(51)

        def kv_table(pairs):
            pdf.set_font(base_font, '', 9)
            for label, val in pairs:
                pdf.cell(80, 6, pdf_text(label), border=1)
                pdf.cell(30, 6, pdf_text(str(val)), border=1, new_x='LMARGIN', new_y='NEXT')
            pdf.ln(2)

        def data_table(headers, rows, widths):
            pdf.set_font(base_font, 'B', 8)
            pdf.set_fill_color(44, 62, 80)
            pdf.set_text_color(255)
            for i, h in enumerate(headers):
                pdf.cell(widths[i], 7, pdf_text(h), border=1, fill=True)
            pdf.ln()
            pdf.set_text_color(51)
            pdf.set_font(base_font, '', 8)
            for row in rows:
                for i, val in enumerate(row):
                    pdf.cell(widths[i], 6, pdf_text(val), border=1)
                pdf.ln()
            pdf.ln(2)

        section('Storingsmeldingen')
        kv_table([
            ('Totaal', stats['faults']['total']),
            ('In periode', stats['faults']['period']),
            ('Open', stats['faults']['open']),
            ('Opgelost', stats['faults']['resolved']),
            ('Kritiek', stats['faults']['critical']),
        ])
        section('Per prioriteit')
        data_table(['Prioriteit', 'Aantal'], [(str(p), str(c)) for p, c in by_priority], [80, 40])
        section('Top machines per meldingen')
        data_table(['Machine', 'Meldingen'], [(str(n), str(c)) for n, c in top_machines], [120, 40])
        section('Voorraad')
        kv_table([
            ('Totaal artikelen', stats['warehouse']['total']),
            ('Lage voorraad', stats['warehouse']['low_stock']),
            ('Invoer', stats['warehouse']['incoming']),
            ('Uitvoer', stats['warehouse']['outgoing']),
        ])
        section('TWO (werkorders)')
        kv_table([
            ('Totaal', stats['two']['total']),
            ('Actief', stats['two']['active']),
            ('Voltooid', stats['two']['completed']),
        ])
        section('Machinerapport')
        data_table(
            ['Machine', 'Type', 'Afdeling', 'Totaal', 'Periode', 'Open', 'Kritiek'],
            [(m['name'], m['type'], m['section'], str(m['total']), str(m['period']),
              str(m['open']), str(m['critical'])) for m in machine_data],
            [55, 35, 40, 25, 25, 30, 30],
        )

        import io
        buf = io.BytesIO()
        pdf.output(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/pdf',
                         download_name=f'{filename}.pdf', as_attachment=True)

    return jsonify({'error': 'Unknown format'}), 400

@bp.route('/stats/parts')
@login_required
@role_required('admin', 'director')
def stats_parts():
    from sqlalchemy.orm import joinedload
    low_stock = VoorraadItem.query.filter(VoorraadItem.minimum > 0, VoorraadItem.hoeveelheid <= VoorraadItem.minimum).limit(200).all()
    recent_usage = VoorraadMutatie.query.options(joinedload(VoorraadMutatie.item)).filter_by(type='uitgaand').order_by(VoorraadMutatie.aangemaakt.desc()).limit(20).all()
    return render_template('stats_parts.html', low_stock=low_stock, recent_usage=recent_usage)

@bp.route('/api/stats')
@login_required
@role_required('admin', 'director')
def api_stats():
    today = now_local().date()
    start_d = today - timedelta(days=29)
    end_dt = datetime.combine(today + timedelta(days=1), datetime.min.time())
    start_dt = datetime.combine(start_d, datetime.min.time())
    # 3 групповых запроса вместо 30+6+2N+1!
    day_rows = dict(
        db.session.query(func.date(Opdracht.aangemaakt), func.count(Opdracht.id))
        .filter(Opdracht.aangemaakt >= start_dt, Opdracht.aangemaakt < end_dt)
        .group_by(func.date(Opdracht.aangemaakt)).all()
    )
    days = []
    for i in range(29, -1, -1):
        dag = today - timedelta(days=i)
        key = dag.isoformat()
        days.append({'date': dag.strftime('%d.%m'), 'count': int(day_rows.get(key, 0))})
    st_counts = dict(db.session.query(Opdracht.status, func.count(Opdracht.id)).group_by(Opdracht.status).all())
    statuses = {s: int(st_counts.get(s, 0)) for s in ('aangenomen', 'diagnose', 'in behandeling', 'gereed', 'afgeleverd', 'geannuleerd')}
    w_rows = dict(
        db.session.query(Opdracht.monteur_id, func.count(Opdracht.id))
        .filter(Opdracht.status == 'afgeleverd')
        .group_by(Opdracht.monteur_id).all()
    )
    w_rev = dict(
        db.session.query(Opdracht.monteur_id, func.coalesce(func.sum(Opdracht.totaal), 0))
        .filter(Opdracht.status == 'afgeleverd')
        .group_by(Opdracht.monteur_id).all()
    )
    wdata = []
    for w in Monteur.query.filter_by(actief=True).all():
        wdata.append({'id': w.id, 'name': w.naam, 'orders': int(w_rows.get(w.id, 0)), 'revenue': float(w_rev.get(w.id, 0) or 0)})
    return jsonify({'days': days, 'statuses': statuses, 'workers': wdata})

