"""
reports blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, AuditLog, CylinderLog, CylinderOrder, FactorySection, FaultReport, GasCylinder, Machine, Monteur, Opdracht, SystemLog, User, UserActivityLog, Verantwoordelijke, VoorraadMutatie, now_local)
from utils import role_required, safe_date, safe_int
from security import director_only

bp = Blueprint('reports', __name__)

@bp.route('/reports')
@login_required
@role_required('admin', 'director', 'technician')
def reports():
    return render_template('reports.html')


@bp.route('/reports/advanced')
@login_required
@role_required('admin', 'director')
@director_only()
def reports_advanced():
    report_type = request.args.get('type', 'activity')
    date_from = request.args.get('date_from', (now_local() - timedelta(days=30)).strftime('%Y-%m-%d'))
    date_to = request.args.get('date_to', now_local().strftime('%Y-%m-%d'))
    user_id = request.args.get('user_id', '')
    section_id = request.args.get('section_id', '')
    
    d_from = (safe_date(date_from) or (now_local() - timedelta(days=30))).replace(hour=0, minute=0, second=0, microsecond=0)
    d_to = (safe_date(date_to) or now_local()).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    from sqlalchemy.orm import joinedload
    users = User.query.filter(User.is_active_user == True).order_by(User.display_name).all()
    sections = FactorySection.query.order_by(FactorySection.name).all()

    data = []
    stats = {}

    if report_type == 'activity':
        q = UserActivityLog.query.options(joinedload(UserActivityLog.user)).filter(UserActivityLog.created_at >= d_from, UserActivityLog.created_at < d_to)
        if user_id and safe_int(user_id):
            q = q.filter_by(user_id=safe_int(user_id))
        data = q.order_by(UserActivityLog.created_at.desc()).limit(500).all()
        stats['total_actions'] = q.count()
        stats['unique_users'] = db.session.query(db.func.count(db.distinct(UserActivityLog.user_id))).filter(UserActivityLog.created_at >= d_from, UserActivityLog.created_at < d_to).scalar()

    elif report_type == 'faults':
        q = FaultReport.query.options(joinedload(FaultReport.machine), joinedload(FaultReport.reporter)).filter(FaultReport.created_at >= d_from, FaultReport.created_at < d_to)
        if user_id and safe_int(user_id):
            q = q.filter_by(reporter_id=safe_int(user_id))
        if section_id and safe_int(section_id):
            q = q.filter(FaultReport.machine.has(Machine.section_id == safe_int(section_id)))
        data = q.order_by(FaultReport.created_at.desc()).limit(500).all()
        f_tot, f_open, f_res, f_crit = db.session.query(
            db.func.count(FaultReport.id),
            db.func.coalesce(db.func.sum(db.case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)), 0),
            db.func.coalesce(db.func.sum(db.case((FaultReport.status == 'resolved', 1), else_=0)), 0),
            db.func.coalesce(db.func.sum(db.case((FaultReport.priority == 'critical', 1), else_=0)), 0),
        ).filter(FaultReport.created_at >= d_from, FaultReport.created_at < d_to).one()
        stats['total'] = int(f_tot or 0)
        stats['open'] = int(f_open or 0)
        stats['resolved'] = int(f_res or 0)
        stats['critical'] = int(f_crit or 0)

    elif report_type == 'warehouse':
        q = VoorraadMutatie.query.options(joinedload(VoorraadMutatie.item)).filter(VoorraadMutatie.aangemaakt >= d_from, VoorraadMutatie.aangemaakt < d_to)
        data = q.order_by(VoorraadMutatie.aangemaakt.desc()).limit(500).all()
        w_tot, w_in, w_out = db.session.query(
            db.func.count(VoorraadMutatie.id),
            db.func.coalesce(db.func.sum(db.case((VoorraadMutatie.type == 'inkomend', 1), else_=0)), 0),
            db.func.coalesce(db.func.sum(db.case((VoorraadMutatie.type == 'uitgaand', 1), else_=0)), 0),
        ).filter(VoorraadMutatie.aangemaakt >= d_from, VoorraadMutatie.aangemaakt < d_to).one()
        stats['total_movements'] = int(w_tot or 0)
        stats['incoming'] = int(w_in or 0)
        stats['outgoing'] = int(w_out or 0)

    elif report_type == 'errors':
        q = SystemLog.query.options(joinedload(SystemLog.user)).filter(SystemLog.created_at >= d_from, SystemLog.created_at < d_to)
        if user_id and safe_int(user_id):
            q = q.filter_by(user_id=safe_int(user_id))
        data = q.order_by(SystemLog.created_at.desc()).limit(500).all()
        e_tot, e_err, e_warn = db.session.query(
            db.func.count(SystemLog.id),
            db.func.coalesce(db.func.sum(db.case((SystemLog.level == 'ERROR', 1), else_=0)), 0),
            db.func.coalesce(db.func.sum(db.case((SystemLog.level == 'WARNING', 1), else_=0)), 0),
        ).filter(SystemLog.created_at >= d_from, SystemLog.created_at < d_to).one()
        stats['total'] = int(e_tot or 0)
        stats['errors'] = int(e_err or 0)
        stats['warnings'] = int(e_warn or 0)

    elif report_type == 'users':
        q = AuditLog.query.options(joinedload(AuditLog.user)).filter(AuditLog.created_at >= d_from, AuditLog.created_at < d_to)
        if user_id and safe_int(user_id):
            q = q.filter_by(user_id=safe_int(user_id))
        data = q.order_by(AuditLog.created_at.desc()).limit(500).all()
        stats['total'] = q.count()

    elif report_type == 'responsible':
        uid_f = safe_int(user_id)
        persons_q = Verantwoordelijke.query.filter(Verantwoordelijke.is_active == True).order_by(Verantwoordelijke.naam)
        if uid_f:
            persons_q = persons_q.filter(Verantwoordelijke.id == uid_f)
        persons = persons_q.all()
        p_ids = [p.id for p in persons]
        # Один batch-запрос FaultReport вместо N+1
        u_to_p = dict(db.session.query(User.id, User.person_id).filter(User.person_id.in_(p_ids)).all()) if p_ids else {}
        f_by_p = {}
        if u_to_p:
            for f in (FaultReport.query
                      .options(joinedload(FaultReport.machine))
                      .filter(FaultReport.reporter_id.in_(list(u_to_p.keys())),
                              FaultReport.created_at >= d_from,
                              FaultReport.created_at < d_to)
                      .order_by(FaultReport.created_at.desc()).all()):
                pid = u_to_p.get(f.reporter_id)
                if pid:
                    f_by_p.setdefault(pid, []).append(f)
        responsible_data = []
        for p in persons:
            faults = f_by_p.get(p.id, [])
            if faults or not uid_f:
                responsible_data.append({
                    'person': p,
                    'faults': faults,
                    'total': len(faults),
                    'open': len([f for f in faults if f.status in ['open', 'accepted', 'in_progress']]),
                    'resolved': len([f for f in faults if f.status == 'resolved']),
                })
        data = responsible_data
        stats['total_persons'] = len(responsible_data)
        stats['total_faults'] = sum(r['total'] for r in responsible_data)

    elif report_type == 'machines':
        machines_q = Machine.query.options(joinedload(Machine.section)).order_by(Machine.name)
        if section_id and safe_int(section_id):
            machines_q = machines_q.filter_by(section_id=safe_int(section_id))
        machines_list = machines_q.all()
        m_ids = [m.id for m in machines_list]
        # 2 batch-запроса вместо 3*N+1!
        tot_by_m = dict(
            db.session.query(FaultReport.machine_id, db.func.count(FaultReport.id))
            .filter(FaultReport.machine_id.in_(m_ids) if m_ids else False)
            .group_by(FaultReport.machine_id).all()
        ) if m_ids else {}
        per_by_m = {}
        if m_ids:
            for f in (FaultReport.query
                      .filter(FaultReport.machine_id.in_(m_ids),
                              FaultReport.created_at >= d_from,
                              FaultReport.created_at < d_to)
                      .order_by(FaultReport.created_at.desc()).all()):
                per_by_m.setdefault(f.machine_id, []).append(f)
        machine_data = []
        for m in machines_list:
            faults = per_by_m.get(m.id, [])
            machine_data.append({
                'machine': m,
                'faults': faults,
                'period_count': len(faults),
                'total_count': int(tot_by_m.get(m.id, 0)),
                'open': len([f for f in faults if f.status in ['open', 'accepted', 'in_progress']]),
                'critical': len([f for f in faults if f.priority == 'critical']),
            })
        data = machine_data
        stats['total_machines'] = len(machine_data)
        stats['total_faults'] = sum(r['period_count'] for r in machine_data)
        stats['machines_with_faults'] = len([r for r in machine_data if r['period_count'] > 0])

    elif report_type == 'gas':
        from models import GasCylinder, CylinderLog, CylinderOrder
        _delivered_when = db.func.coalesce(CylinderOrder.delivered_at, CylinderOrder.ordered_at)
        delivered = CylinderOrder.query.filter(
            CylinderOrder.status == 'delivered',
            _delivered_when >= d_from, _delivered_when < d_to
        ).all()
        n2_received = sum(int(o.quantity or 0) for o in delivered if o.gas_type == 'nitrogen')
        co2_received = sum(int(o.quantity or 0) for o in delivered if o.gas_type == 'co2')

        consumed_logs = CylinderLog.query.filter(
            CylinderLog.action.like('%_to_empty%'),
            CylinderLog.date >= d_from, CylinderLog.date < d_to
        ).all()
        consumed_ids = set(l.cylinder_id for l in consumed_logs if l.cylinder_id)
        gas_by_id = dict(db.session.query(GasCylinder.id, GasCylinder.gas_type).all())
        n2_consumed = sum(1 for cid in consumed_ids if gas_by_id.get(cid) == 'nitrogen')
        co2_consumed = sum(1 for cid in consumed_ids if gas_by_id.get(cid) == 'co2')

        # Monthly breakdown (6 точных календарных месяцев без дрейфа и 12 SQL!)
        chart_data = []
        today_first = now_local().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        m_bounds = []
        y, mo = today_first.year, today_first.month
        months_rev = []
        for _ in range(6):
            months_rev.append((y, mo))
            mo -= 1
            if mo == 0:
                mo = 12
                y -= 1
        months_rev.reverse()
        y0, m0 = months_rev[0]
        six_start = datetime(y0, m0, 1)
        deliv_all = db.session.query(
            CylinderOrder.delivered_at, CylinderOrder.ordered_at, CylinderOrder.quantity
        ).filter(
            CylinderOrder.status == 'delivered',
            _delivered_when >= six_start, _delivered_when < d_to
        ).all()
        clogs_all = db.session.query(CylinderLog.cylinder_id, CylinderLog.date).filter(
            CylinderLog.action.like('%_to_empty%'),
            CylinderLog.date >= six_start, CylinderLog.date < d_to
        ).all()
        for my, mmo in months_rev:
            ms = datetime(my, mmo, 1)
            me = datetime(my + 1, 1, 1) if mmo == 12 else datetime(my, mmo + 1, 1)
            m_key = ms.strftime('%Y-%m')
            r_qty = sum(int(qty or 0) for d_at, o_at, qty in deliv_all if (d_at or o_at) and ms <= (d_at or o_at) < me)
            c_ids = {cid for cid, dt in clogs_all if cid and dt and ms <= dt < me}
            chart_data.append({'month': m_key, 'received': int(r_qty), 'consumed': len(c_ids)})

        orders = CylinderOrder.query.filter(
            CylinderOrder.ordered_at >= d_from, CylinderOrder.ordered_at < d_to
        ).order_by(CylinderOrder.ordered_at.desc()).all()
        all_logs = CylinderLog.query.options(joinedload(CylinderLog.cylinder), joinedload(CylinderLog.performer)).filter(
            CylinderLog.date >= d_from, CylinderLog.date < d_to
        ).order_by(CylinderLog.date.desc()).limit(200).all()

        stats['n2_received'] = n2_received
        stats['co2_received'] = co2_received
        stats['n2_consumed'] = n2_consumed
        stats['co2_consumed'] = co2_consumed
        stats['total_received'] = n2_received + co2_received
        stats['total_consumed'] = n2_consumed + co2_consumed
        stats['total_orders'] = len(orders)
        stats['chart_data'] = chart_data
        # Текущая установка баллонов со сторонами (left/right)
        installed = (GasCylinder.query
                     .filter(GasCylinder.status.in_(('in_use', 'full')),
                             GasCylinder.installed_at.isnot(None),
                             GasCylinder.gas_type.in_(('nitrogen', 'co2')))
                     .order_by(GasCylinder.gas_type, GasCylinder.side)
                     .all())
        stats['installed'] = [
            {'number': c.cylinder_number, 'gas': c.gas_type, 'side': c.side or '',
             'status': c.status}
            for c in installed
        ]
        data = all_logs

    return render_template('reports_advanced.html',
        report_type=report_type, data=data, stats=stats,
        users=users, sections=sections,
        date_from=date_from, date_to=date_to,
        user_id=user_id, section_id=section_id)


@bp.route('/reports/advanced/export')
@login_required
@role_required('admin', 'director')
@director_only()
def reports_export():
    report_type = request.args.get('type', 'activity')
    format_type = request.args.get('format', 'csv')
    date_from = request.args.get('date_from', (now_local() - timedelta(days=30)).strftime('%Y-%m-%d'))
    date_to = request.args.get('date_to', now_local().strftime('%Y-%m-%d'))
    user_id = request.args.get('user_id', '')
    section_id = request.args.get('section_id', '')
    import io
    from flask import send_file
    
    d_from = safe_date(date_from) or (now_local() - timedelta(days=30))
    d_to = (safe_date(date_to) or now_local()) + timedelta(days=1)
    
    # Collect data
    headers = []
    rows = []
    title = ''
    
    if report_type == 'activity':
        title = 'Gebruikersactiviteit'
        headers = ['Datum', 'Gebruiker', 'Actie', 'Pagina', 'Details', 'IP']
        q = UserActivityLog.query.filter(UserActivityLog.created_at >= d_from, UserActivityLog.created_at < d_to)
        if user_id: q = q.filter_by(user_id=safe_int(user_id))
        for r in q.order_by(UserActivityLog.created_at.desc()).limit(1000).all():
            rows.append([r.created_at.strftime('%Y-%m-%d %H:%M'), r.username or '', r.action or '', r.page or '', r.details or '', r.ip_address or ''])
    elif report_type == 'faults':
        title = 'Storingsmeldingen'
        headers = ['ID', 'Datum', 'Titel', 'Machine', 'Prioriteit', 'Status', 'Melder']
        q = FaultReport.query.filter(FaultReport.created_at >= d_from, FaultReport.created_at < d_to)
        if user_id: q = q.filter_by(reporter_id=safe_int(user_id))
        for f in q.order_by(FaultReport.created_at.desc()).all():
            rows.append([str(f.id), f.created_at.strftime('%Y-%m-%d %H:%M'), f.title or '', f.machine.name if f.machine else '', f.priority or '', f.status or '', f.reporter_label])
    elif report_type == 'warehouse':
        title = 'Voorraadmutaties'
        headers = ['Datum', 'Artikel', 'Type', 'Aantal', 'Opmerking']
        q = VoorraadMutatie.query.filter(VoorraadMutatie.aangemaakt >= d_from, VoorraadMutatie.aangemaakt < d_to)
        for m in q.order_by(VoorraadMutatie.aangemaakt.desc()).limit(1000).all():
            rows.append([m.aangemaakt.strftime('%Y-%m-%d %H:%M'), m.item.naam if m.item else '', m.type or '', str(m.hoeveelheid), m.opmerking or ''])
    elif report_type == 'errors':
        title = 'Fouten en waarschuwingen'
        headers = ['Datum', 'Niveau', 'Categorie', 'Bericht', 'Bron', 'Gebruiker']
        q = SystemLog.query.filter(SystemLog.created_at >= d_from, SystemLog.created_at < d_to)
        if user_id: q = q.filter_by(user_id=safe_int(user_id))
        for r in q.order_by(SystemLog.created_at.desc()).limit(1000).all():
            rows.append([r.created_at.strftime('%Y-%m-%d %H:%M'), r.level or '', r.category or '', r.message or '', r.source or '', r.user.display_name if r.user else ''])
    elif report_type == 'users':
        title = 'Auditlogboek'
        headers = ['Datum', 'Gebruiker', 'Actie', 'Type', 'Details', 'IP']
        q = AuditLog.query.filter(AuditLog.created_at >= d_from, AuditLog.created_at < d_to)
        if user_id: q = q.filter_by(user_id=safe_int(user_id))
        for r in q.order_by(AuditLog.created_at.desc()).limit(1000).all():
            rows.append([r.created_at.strftime('%Y-%m-%d %H:%M'), r.user.display_name if r.user else '', r.action or '', r.entity_type or '', r.details or '', r.ip_address or ''])
    elif report_type == 'responsible':
        title = 'Rapport verantwoordelijken'
        headers = ['Verantwoordelijke', 'Functie', 'Telefoon', 'Intern nummer', 'E-mail', 'Totaal meldingen', 'Open', 'Opgelost']
        persons = Verantwoordelijke.query.filter(Verantwoordelijke.is_active == True).order_by(Verantwoordelijke.naam).all()
        for p in persons:
            fault_count = FaultReport.query.filter(
                FaultReport.reporter_id.in_(db.session.query(User.id).filter(User.person_id == p.id)),
                FaultReport.created_at >= d_from, FaultReport.created_at < d_to
            ).count()
            open_count = FaultReport.query.filter(
                FaultReport.reporter_id.in_(db.session.query(User.id).filter(User.person_id == p.id)),
                FaultReport.created_at >= d_from, FaultReport.created_at < d_to,
                FaultReport.status.in_(['open', 'accepted', 'in_progress'])
            ).count()
            resolved_count = FaultReport.query.filter(
                FaultReport.reporter_id.in_(db.session.query(User.id).filter(User.person_id == p.id)),
                FaultReport.created_at >= d_from, FaultReport.created_at < d_to,
                FaultReport.status == 'resolved'
            ).count()
            rows.append([p.naam or '', p.position or '', p.telefoon or '', p.internal_phone or '', p.email or '', str(fault_count), str(open_count), str(resolved_count)])
    elif report_type == 'machines':
        title = 'Machinerapport'
        headers = ['Machine', 'Type', 'Serienummer', 'Afdeling', 'Meldingen in periode', 'Totaal meldingen', 'Open', 'Kritiek']
        machines_q = Machine.query.order_by(Machine.name)
        if section_id: machines_q = machines_q.filter_by(section_id=safe_int(section_id))
        for m in machines_q.all():
            period_count = FaultReport.query.filter(FaultReport.machine_id == m.id, FaultReport.created_at >= d_from, FaultReport.created_at < d_to).count()
            total_count = FaultReport.query.filter(FaultReport.machine_id == m.id).count()
            open_count = FaultReport.query.filter(FaultReport.machine_id == m.id, FaultReport.status.in_(['open', 'accepted', 'in_progress'])).count()
            critical_count = FaultReport.query.filter(FaultReport.machine_id == m.id, FaultReport.priority == 'critical').count()
            rows.append([m.name or '', m.machine_type or '', m.serial_number or '', m.section.name if m.section else '', str(period_count), str(total_count), str(open_count), str(critical_count)])
    
    period = f'{date_from} — {date_to}'
    filename = f'report_{report_type}_{date_from}_{date_to}'
    
    # === CSV ===
    if format_type == 'csv':
        import csv, io
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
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
        ws.title = title[:31]
        
        # Title
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        ws['A1'] = title
        ws['A1'].font = Font(bold=True, size=14)
        ws['A2'] = f'Periode: {period}'
        ws['A2'].font = Font(size=10, color='666666')
        
        # Headers
        header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
        header_font = Font(bold=True, color='FFFFFF', size=11)
        thin_border = Border(
            left=Side(style='thin'), right=Side(style='thin'),
            top=Side(style='thin'), bottom=Side(style='thin'))
        
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=4, column=col, value=h)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center')
            cell.border = thin_border
        
        # Data
        for row_idx, row_data in enumerate(rows, 5):
            for col_idx, val in enumerate(row_data, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                cell.border = thin_border
                cell.alignment = Alignment(wrap_text=True)
        
        # Auto-width
        for col in range(1, len(headers) + 1):
            max_len = len(headers[col-1])
            for row in range(5, len(rows) + 5):
                cell_val = str(ws.cell(row=row, column=col).value or '')
                max_len = max(max_len, min(len(cell_val), 40))
            ws.column_dimensions[ws.cell(row=4, column=col).column_letter].width = max_len + 4
        
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            download_name=f'{filename}.xlsx', as_attachment=True)
    
    # === WORD ===
    elif format_type == 'word':
        from docx import Document
        from docx.shared import Inches, Pt, RGBColor
        from docx.enum.table import WD_TABLE_ALIGNMENT
        doc = Document()
        
        # Title
        doc.add_heading(title, level=1)
        doc.add_paragraph(f'Periode: {period}')
        doc.add_paragraph(f'Gegenereerd: {now_local().strftime("%d.%m.%Y %H:%M")}')
        
        # Table
        table = doc.add_table(rows=1, cols=len(headers))
        table.style = 'Light Grid Accent 1'
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        
        # Headers
        for i, h in enumerate(headers):
            cell = table.rows[0].cells[i]
            cell.text = h
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.font.bold = True
                    run.font.size = Pt(9)
        
        # Data
        for row_data in rows:
            row = table.add_row()
            for i, val in enumerate(row_data):
                row.cells[i].text = str(val)
                for paragraph in row.cells[i].paragraphs:
                    for run in paragraph.runs:
                        run.font.size = Pt(8)
        
        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            download_name=f'{filename}.docx', as_attachment=True)
    
    # === PDF ===
    elif format_type == 'pdf':
        from utils import ensure_fpdf, find_pdf_font
        from html import escape as h
        try:
            FPDF = ensure_fpdf().FPDF
        except Exception:
            # Fallback: HTML that can be printed as PDF
            html = f'''<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>
            <h1>{h(title)}</h1><p>{h(period)}</p><table border="1"><tr>{''.join(f'<th>{h(str(x))}</th>' for x in headers)}</tr>
            {''.join('<tr>' + ''.join(f'<td>{h(str(v))}</td>' for v in row) + '</tr>' for row in rows)}
            </table></body></html>'''
            from flask import Response
            return Response(html, mimetype='text/html',
                headers={'Content-Disposition': f'attachment;filename={filename}.html'})

        font_path = find_pdf_font()
        unicode_font = bool(font_path)

        def pdf_text(s):
            s = str(s if s is not None else '')
            return s if unicode_font else s.encode('latin-1', 'replace').decode('latin-1')

        class RepPDF(FPDF):
            def header(self):
                fn = 'AppFont' if unicode_font else 'Helvetica'
                self.set_font(fn, 'B', 12)
                self.cell(0, 8, pdf_text(title), new_x='LMARGIN', new_y='NEXT')
                self.set_font(fn, '', 8)
                self.cell(0, 5, pdf_text(period), new_x='LMARGIN', new_y='NEXT')
                self.ln(2)

            def footer(self):
                fn = 'AppFont' if unicode_font else 'Helvetica'
                self.set_y(-12)
                self.set_font(fn, '', 7)
                self.set_text_color(128)
                self.cell(0, 8, pdf_text(f'CRM — {self.page_no()}/{{nb}}'), align='C')

        pdf = RepPDF(orientation='L', unit='mm', format='A4')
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

        n = max(len(headers), 1)
        col_w = [277.0 / n] * n  # A4 landscape usable ~277mm
        pdf.set_font(base_font, 'B', 8)
        pdf.set_fill_color(44, 62, 80)
        pdf.set_text_color(255)
        for i, hdr in enumerate(headers):
            pdf.cell(col_w[i], 7, pdf_text(str(hdr)[:40]), border=1, fill=True)
        pdf.ln()
        pdf.set_text_color(51)
        pdf.set_font(base_font, '', 7.5)
        for row in rows:
            for i, val in enumerate(row):
                pdf.cell(col_w[i], 6, pdf_text(str(val)[:60]), border=1)
            pdf.ln()

        import io
        buf = io.BytesIO()
        pdf.output(buf)
        buf.seek(0)
        return send_file(buf, mimetype='application/pdf',
                         download_name=f'{filename}.pdf', as_attachment=True)

    return jsonify({'error': 'Unknown format'}), 400


@bp.route('/reports/period', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def report_period():
    from sqlalchemy.orm import joinedload
    if request.method == 'POST':
        try:
            d_from = datetime.strptime(request.form['date_from'], '%Y-%m-%d')
            d_to = datetime.strptime(request.form['date_to'], '%Y-%m-%d') + timedelta(days=1)
        except (ValueError, KeyError):
            flash(_('Invalid date format'), 'error')
            return redirect(url_for('reports.report_period'))
    else:
        d_to = now_local().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        d_from = d_to - timedelta(days=30)
    orders = (Opdracht.query
              .options(joinedload(Opdracht.verantwoordelijke))
              .filter(Opdracht.aangemaakt >= d_from, Opdracht.aangemaakt < d_to)
              .order_by(Opdracht.aangemaakt.desc()).all())
    omzet = sum(float(o.totaal or 0) for o in orders if o.status == 'afgeleverd')
    voltooid = len([o for o in orders if o.status == 'afgeleverd'])
    geannuleerd = len([o for o in orders if o.status == 'geannuleerd'])
    monteur_ids = list(set(o.monteur_id for o in orders if o.monteur_id))
    monteurs_map = {m.id: m.naam for m in Monteur.query.filter(Monteur.id.in_(monteur_ids)).all()} if monteur_ids else {}
    ws = {}
    for o in orders:
        if o.monteur_id:
            if o.monteur_id not in ws:
                ws[o.monteur_id] = {'naam': monteurs_map.get(o.monteur_id, 'Onbekend'), 'orders': 0, 'omzet': 0, 'voltooid': 0}
            ws[o.monteur_id]['orders'] += 1
            if o.status == 'afgeleverd':
                ws[o.monteur_id]['omzet'] += float(o.totaal or 0)
                ws[o.monteur_id]['voltooid'] += 1
    return render_template('report_period.html', orders=orders,
                         date_from=d_from.strftime('%Y-%m-%d'),
                         date_to=(d_to - timedelta(days=1)).strftime('%Y-%m-%d'),
                         total_revenue=omzet, total_orders=len(orders),
                         completed=voltooid, cancelled=geannuleerd, worker_stats=ws)


@bp.route('/reports/worker/<int:worker_id>')
@login_required
@role_required('admin', 'director', 'technician')
def report_worker(worker_id):
    from sqlalchemy.orm import joinedload
    w = db.get_or_404(Monteur, worker_id)
    df = request.args.get('date_from', (now_local() - timedelta(days=30)).strftime('%Y-%m-%d'))
    dt = request.args.get('date_to', now_local().strftime('%Y-%m-%d'))
    d_from = (safe_date(df) or (now_local() - timedelta(days=30))).replace(hour=0, minute=0, second=0, microsecond=0)
    d_to = (safe_date(dt) or now_local()).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    df, dt = d_from.strftime('%Y-%m-%d'), (d_to - timedelta(days=1)).strftime('%Y-%m-%d')
    orders = (Opdracht.query
              .options(joinedload(Opdracht.verantwoordelijke))
              .filter(Opdracht.monteur_id == worker_id,
                      Opdracht.aangemaakt >= d_from,
                      Opdracht.aangemaakt < d_to)
              .order_by(Opdracht.aangemaakt.desc()).all())
    omzet = sum(float(o.totaal or 0) for o in orders if o.status == 'afgeleverd')
    voltooid = len([o for o in orders if o.status == 'afgeleverd'])
    avg = 0
    gereed = [o for o in orders if o.gereed and o.gestart]
    if gereed: avg = sum((o.gereed - o.gestart).total_seconds()/3600 for o in gereed) / len(gereed)
    return render_template('report_worker.html', worker=w, orders=orders, date_from=df, date_to=dt,
                         total_revenue=omzet, completed=voltooid, avg_time=round(avg,1))


# ───────────────────── MAANDRAPPORT DIRECTIE (1-KLIK PDF + EXCEL) ─────────────────────

def _compute_monthly_director(year, month):
    """Собрать помесячный сводный отчёт для директоров: часы механиков, ущерб €, простои, запчасти, причины."""
    from collections import defaultdict
    from sqlalchemy.orm import joinedload, selectinload
    from models import (Machine, TechnicalWorkOrder, FaultWorkSession, MaintenanceRecord,
                        MaintenancePlan, WorkReport, VoorraadItem, AppSetting, PlanProduction)
    from utils import safe_float, not_deleted
    from blueprints.damage import _downtime_working_hours, get_setting

    first_day = datetime(year, month, 1)
    d_from = first_day
    d_to = datetime(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
    today = now_local()

    labor_rate = safe_float(get_setting('mechanic_hourly_rate', '45')) or 45.0

    faults = (FaultReport.query
              .options(joinedload(FaultReport.machine),
                       joinedload(FaultReport.reason),
                       selectinload(FaultReport.work_sessions),
                       selectinload(FaultReport.work_orders))
              .filter(not_deleted(FaultReport),
                      FaultReport.created_at >= d_from,
                      FaultReport.created_at < d_to)
              .order_by(FaultReport.created_at.asc()).all())

    umap = {u.id: u for u in User.query.all()}

    tot_faults = len(faults)
    closed_faults = sum(1 for f in faults if f.status in ('closed', 'resolved'))
    crit_faults = sum(1 for f in faults if f.priority == 'critical')
    repeat_faults = sum(1 for f in faults if f.is_repeat)

    tot_downtime_h = 0.0
    tot_downtime_cost = 0.0
    tot_labor_h = 0.0
    tot_labor_cost = 0.0
    tot_parts_fault_cost = 0.0

    by_machine = defaultdict(lambda: {
        'name': '—', 'faults': 0, 'repeat': 0, 'downtime_h': 0.0,
        'downtime_cost': 0.0, 'labor_h': 0.0, 'parts_cost': 0.0, 'total_cost': 0.0,
    })
    by_mechanic = defaultdict(lambda: {'name': '—', 'hours': 0.0, 'rate': labor_rate, 'cost': 0.0, 'reports': 0})
    by_reason = defaultdict(lambda: {'name': 'Onbekend', 'count': 0, 'repeat': 0, 'downtime_h': 0.0, 'machines': set()})

    for f in faults:
        st = f.created_at
        en = f.resolved_at or (today if f.status != 'rejected' else (f.accepted_at or st))
        dh = _downtime_working_hours(st, en)
        rate = safe_float(f.machine.loss_per_hour) if f.machine else 0.0
        dc = dh * (rate or 0.0)
        pc = safe_float(f.parts_cost) or 0.0

        s_min = sum((s.duration_minutes or 0) for s in (f.work_sessions or []))
        t_h = sum((t.time_spent_hours or 0) for t in (f.work_orders or []))
        lh = s_min / 60.0 + t_h
        lc = lh * labor_rate

        tot_downtime_h += dh
        tot_downtime_cost += dc
        tot_labor_h += lh
        tot_labor_cost += lc
        tot_parts_fault_cost += pc

        mkey = f.machine_id or 0
        by_machine[mkey]['name'] = f.machine.name if f.machine else (f.equipment.name if f.equipment else 'Overig')
        by_machine[mkey]['faults'] += 1
        if f.is_repeat:
            by_machine[mkey]['repeat'] += 1
        by_machine[mkey]['downtime_h'] += dh
        by_machine[mkey]['downtime_cost'] += dc
        by_machine[mkey]['labor_h'] += lh
        by_machine[mkey]['parts_cost'] += pc
        by_machine[mkey]['total_cost'] += dc + lc + pc

        rk = f.reason_id or 0
        by_reason[rk]['name'] = f.reason.name_nl if f.reason else 'Niet ingevuld / Onbekend'
        by_reason[rk]['count'] += 1
        if f.is_repeat:
            by_reason[rk]['repeat'] += 1
        by_reason[rk]['downtime_h'] += dh
        if f.machine_id:
            by_reason[rk]['machines'].add(f.machine_id)

    # Часы механиков: FaultWorkSession + WorkReport + TimeEntry
    sessions = FaultWorkSession.query.options(joinedload(FaultWorkSession.user)).filter(
        FaultWorkSession.started_at >= d_from, FaultWorkSession.started_at < d_to
    ).all()
    for s in sessions:
        uid = s.user_id
        hrs = float(s.duration_minutes or 0) / 60.0
        u = s.user or umap.get(uid)
        nm = (u.display_name or u.username) if u else f'User #{uid}'
        r = safe_float(getattr(u, 'hourly_rate', None)) or labor_rate
        by_mechanic[uid]['name'] = nm
        by_mechanic[uid]['rate'] = r
        by_mechanic[uid]['hours'] += hrs
        by_mechanic[uid]['cost'] += hrs * r

    wrs = WorkReport.query.options(joinedload(WorkReport.technician)).filter(
        WorkReport.created_at >= d_from, WorkReport.created_at < d_to
    ).all()
    for wr in wrs:
        uid = wr.technician_id
        hrs = float(wr.time_spent_hours or 0)
        u = wr.technician or umap.get(uid)
        nm = (u.display_name or u.username) if u else f'User #{uid}'
        r = safe_float(getattr(u, 'hourly_rate', None)) or labor_rate
        by_mechanic[uid]['name'] = nm
        by_mechanic[uid]['rate'] = r
        by_mechanic[uid]['hours'] += hrs
        by_mechanic[uid]['cost'] += hrs * r
        by_mechanic[uid]['reports'] += 1

    # Также TimeEntry (фактическая урэнрегистрация за месяц, если нет сессий)
    try:
        from models import TimeEntry
        te_rows = TimeEntry.query.options(joinedload(TimeEntry.user)).filter(
            TimeEntry.date >= first_day.date(), TimeEntry.date < d_to.date()
        ).all()
        for te in te_rows:
            uid = te.user_id
            u = te.user or umap.get(uid)
            nm = (u.display_name or u.username) if u else f'User #{uid}'
            if by_mechanic[uid]['name'] == '—':
                by_mechanic[uid]['name'] = nm
    except Exception:
        pass

    # Списанные запчасти со склада (VoorraadMutatie type='uitgaand')
    muts = (VoorraadMutatie.query
            .options(joinedload(VoorraadMutatie.item))
            .filter(VoorraadMutatie.type == 'uitgaand',
                    VoorraadMutatie.aangemaakt >= d_from,
                    VoorraadMutatie.aangemaakt < d_to)
            .order_by(VoorraadMutatie.aangemaakt.desc()).limit(300).all())
    parts_by_item = defaultdict(lambda: {'name': '—', 'unit': 'st', 'qty': 0.0, 'unit_price': 0.0, 'total_eur': 0.0, 'moves': 0})
    tot_wh_parts_eur = 0.0
    for mu in muts:
        it = mu.item
        nm = it.naam if it else f'Item #{mu.item_id}'
        un = (it.eenheid or 'st') if it else 'st'
        pr = safe_float(it.prijs) if it else 0.0
        qty = float(mu.hoeveelheid or 0)
        cost = qty * (pr or 0.0)
        parts_by_item[mu.item_id]['name'] = nm
        parts_by_item[mu.item_id]['unit'] = un
        parts_by_item[mu.item_id]['qty'] += qty
        parts_by_item[mu.item_id]['unit_price'] = pr or 0.0
        parts_by_item[mu.item_id]['total_eur'] += cost
        parts_by_item[mu.item_id]['moves'] += 1
        tot_wh_parts_eur += cost

    # TWO и ТО за месяц
    two_total = TechnicalWorkOrder.query.filter(not_deleted(TechnicalWorkOrder), TechnicalWorkOrder.created_at >= d_from, TechnicalWorkOrder.created_at < d_to).count()
    two_done = TechnicalWorkOrder.query.filter(not_deleted(TechnicalWorkOrder), TechnicalWorkOrder.status == 'completed', TechnicalWorkOrder.completed_at >= d_from, TechnicalWorkOrder.completed_at < d_to).count()
    to_done = MaintenancePlan.query.filter(MaintenancePlan.status == 'done', MaintenancePlan.actual_end >= first_day.date(), MaintenancePlan.actual_end < d_to.date()).count()
    to_recs = MaintenanceRecord.query.filter(MaintenanceRecord.date_performed >= d_from, MaintenanceRecord.date_performed < d_to).count()

    machine_rows = sorted(
        [{**v, 'downtime_h': round(v['downtime_h'], 1), 'downtime_cost': round(v['downtime_cost'], 2),
          'labor_h': round(v['labor_h'], 1), 'parts_cost': round(v['parts_cost'], 2), 'total_cost': round(v['total_cost'], 2)}
         for v in by_machine.values()],
        key=lambda x: (-x['total_cost'], -x['faults'])
    )
    mechanic_rows = sorted(
        [{**v, 'hours': round(v['hours'], 2), 'cost': round(v['cost'], 2), 'rate': round(v['rate'], 2)}
         for v in by_mechanic.values()],
        key=lambda x: (-x['hours'], -x['reports'])
    )
    parts_rows = sorted(
        [{**v, 'qty': round(v['qty'], 2), 'unit_price': round(v['unit_price'], 2), 'total_eur': round(v['total_eur'], 2)}
         for v in parts_by_item.values()],
        key=lambda x: (-x['total_eur'], -x['qty'])
    )
    reason_rows = sorted(
        [{'name': v['name'], 'count': v['count'], 'repeat': v['repeat'], 'downtime_h': round(v['downtime_h'], 1), 'machines_count': len(v['machines'])}
         for v in by_reason.values()],
        key=lambda x: -x['count']
    )

    return {
        'year': year, 'month': month, 'month_label': first_day.strftime('%m-%Y'),
        'kpis': {
            'faults_total': tot_faults, 'faults_closed': closed_faults,
            'faults_crit': crit_faults, 'faults_repeat': repeat_faults,
            'downtime_h': round(tot_downtime_h, 1),
            'downtime_cost': round(tot_downtime_cost, 2),
            'labor_h': round(tot_labor_h, 1),
            'labor_cost': round(tot_labor_cost, 2),
            'parts_fault_cost': round(tot_parts_fault_cost, 2),
            'wh_parts_eur': round(tot_wh_parts_eur, 2),
            'total_damage_eur': round(tot_downtime_cost + tot_labor_cost + tot_parts_fault_cost, 2),
            'two_total': two_total, 'two_done': two_done,
            'to_done': to_done + to_recs,
            'labor_rate': labor_rate,
        },
        'machine_rows': machine_rows,
        'mechanic_rows': mechanic_rows,
        'parts_rows': parts_rows,
        'reason_rows': reason_rows,
    }


@bp.route('/reports/monthly-director')
@login_required
@role_required('admin', 'director')
def monthly_director_report():
    today = now_local()
    year = safe_int(request.args.get('year'), today.year) or today.year
    month = safe_int(request.args.get('month'), today.month) or today.month
    if month < 1 or month > 12:
        month = today.month
    data = _compute_monthly_director(year, month)
    return render_template('monthly_director_report.html', **data, today=today)


@bp.route('/reports/monthly-director/export.xlsx')
@login_required
@role_required('admin', 'director')
def monthly_director_xlsx():
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    today = now_local()
    year = safe_int(request.args.get('year'), today.year) or today.year
    month = safe_int(request.args.get('month'), today.month) or today.month
    if month < 1 or month > 12:
        month = today.month
    data = _compute_monthly_director(year, month)
    k = data['kpis']

    wb = openpyxl.Workbook()
    hdr_fill = PatternFill('solid', fgColor='1A1A2E')
    hdr_font = Font(bold=True, color='FFFFFF')

    ws = wb.active
    ws.title = 'Samenvatting'
    ws.append([f'Maandrapport Directie — ProMaster ({data["month_label"]})'])
    ws['A1'].font = Font(bold=True, size=14)
    for label, val in [
        ('Storingen totaal', k['faults_total']), ('Afgerond / gesloten', k['faults_closed']),
        ('Kritieke storingen', k['faults_crit']), ('Herhaalde storingen (<14d)', k['faults_repeat']),
        ('Stilstand (uren)', k['downtime_h']), ('Kosten stilstand (EUR)', k['downtime_cost']),
        ('Arbeidsuren monteurs', k['labor_h']), ('Arbeidskosten monteurs (EUR)', k['labor_cost']),
        ('Onderdelen bij storingen (EUR)', k['parts_fault_cost']),
        ('Magazijnverbruik onderdelen (EUR)', k['wh_parts_eur']),
        ('Totale economische schade (EUR)', k['total_damage_eur']),
        ('TWO totaal / afgerond', f"{k['two_total']} / {k['two_done']}"),
        ('Onderhoud (TO) uitgevoerd', k['to_done']),
    ]:
        ws.append([label, val])
    ws.column_dimensions['A'].width = 36
    ws.column_dimensions['B'].width = 20

    ws_m = wb.create_sheet('Machines & Schade')
    ws_m.append(['Machine', 'Storingen', 'Herhaald (<14d)', 'Stilstand (u)', 'Stilstand EUR', 'Arbeid (u)', 'Onderdelen EUR', 'Totaal schade EUR'])
    for c in ws_m[1]: c.fill = hdr_fill; c.font = hdr_font
    for r in data['machine_rows']:
        ws_m.append([r['name'], r['faults'], r['repeat'], r['downtime_h'], r['downtime_cost'], r['labor_h'], r['parts_cost'], r['total_cost']])
    for col in ws_m.columns: ws_m.column_dimensions[col[0].column_letter].width = 18

    ws_u = wb.create_sheet('Uren Monteurs')
    ws_u.append(['Monteur', 'Rapporten', 'Uren', 'Tarief EUR/u', 'Kosten EUR'])
    for c in ws_u[1]: c.fill = hdr_fill; c.font = hdr_font
    for r in data['mechanic_rows']:
        ws_u.append([r['name'], r['reports'], r['hours'], r['rate'], r['cost']])
    for col in ws_u.columns: ws_u.column_dimensions[col[0].column_letter].width = 20

    ws_p = wb.create_sheet('Verbruikte Onderdelen')
    ws_p.append(['Onderdeel', 'Aantal', 'Eenheid', 'Stukprijs EUR', 'Totaal EUR', 'Mutaties'])
    for c in ws_p[1]: c.fill = hdr_fill; c.font = hdr_font
    for r in data['parts_rows']:
        ws_p.append([r['name'], r['qty'], r['unit'], r['unit_price'], r['total_eur'], r['moves']])
    for col in ws_p.columns: ws_p.column_dimensions[col[0].column_letter].width = 22

    ws_r = wb.create_sheet('Storingsoorzaken')
    ws_r.append(['Oorzaak', 'Aantal', 'Herhaald', 'Stilstand (u)', 'Machines'])
    for c in ws_r[1]: c.fill = hdr_fill; c.font = hdr_font
    for r in data['reason_rows']:
        ws_r.append([r['name'], r['count'], r['repeat'], r['downtime_h'], r['machines_count']])
    for col in ws_r.columns: ws_r.column_dimensions[col[0].column_letter].width = 26

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f'maandrapport_directie_{year}_{month:02d}.xlsx'
    return send_file(buf, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name=fname)


@bp.route('/reports/monthly-director/export.pdf')
@login_required
@role_required('admin', 'director')
def monthly_director_pdf():
    from utils import ensure_fpdf, find_pdf_font
    today = now_local()
    year = safe_int(request.args.get('year'), today.year) or today.year
    month = safe_int(request.args.get('month'), today.month) or today.month
    if month < 1 or month > 12:
        month = today.month
    data = _compute_monthly_director(year, month)
    k = data['kpis']

    FPDF = ensure_fpdf().FPDF
    font_path = find_pdf_font()
    uni = bool(font_path)
    def t(s):
        s = '' if s is None else str(s).replace('—', '-').replace('–', '-')
        return s if uni else s.encode('latin-1', 'replace').decode('latin-1')

    pdf = FPDF(orientation='P', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=14)
    fn = 'AppFont' if uni else 'Helvetica'
    if uni:
        try:
            pdf.add_font('AppFont', '', font_path)
            pdf.add_font('AppFont', 'B', font_path)
        except Exception:
            uni = False; fn = 'Helvetica'
    pdf.add_page()
    pdf.set_font(fn, 'B', 15)
    pdf.cell(0, 9, t(f'MAANDRAPPORT DIRECTIE - ProMaster ({data["month_label"]})'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 9)
    pdf.cell(0, 5, t(f'Gegenereerd op: {today.strftime("%d-%m-%Y %H:%M")}'), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    # 1. KPI Samenvatting
    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 7, t('1. KERNCIJFERS'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, '', 9)
    pdf.cell(95, 6, t(f"Storingen totaal: {k['faults_total']} (afgerond: {k['faults_closed']})"), border=1)
    pdf.cell(95, 6, t(f"Kritiek: {k['faults_crit']} | Herhaald (<14d): {k['faults_repeat']}"), border=1); pdf.ln()
    pdf.cell(95, 6, t(f"Stilstand: {k['downtime_h']}u (EUR {k['downtime_cost']:.2f})"), border=1)
    pdf.cell(95, 6, t(f"Arbeid monteurs: {k['labor_h']}u (EUR {k['labor_cost']:.2f})"), border=1); pdf.ln()
    pdf.cell(95, 6, t(f"Onderdelen storingen: EUR {k['parts_fault_cost']:.2f}"), border=1)
    pdf.cell(95, 6, t(f"Magazijnverbruik: EUR {k['wh_parts_eur']:.2f}"), border=1); pdf.ln()
    pdf.set_font(fn, 'B', 10)
    pdf.cell(190, 7, t(f"TOTALE ECONOMISCHE SCHADE: EUR {k['total_damage_eur']:.2f}   |   TWO: {k['two_done']}/{k['two_total']}   |   TO uitgevoerd: {k['to_done']}"), border=1, fill=False); pdf.ln()
    pdf.ln(4)

    # 2. Machines & Schade
    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 7, t('2. STILOOPSTAND & SCHADE PER MACHINE'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, 'B', 8); pdf.set_fill_color(26, 26, 46); pdf.set_text_color(255)
    for title, w in [('Machine', 62), ('Stor.', 18), ('Herh.', 18), ('Stilstand', 28), ('Arbeid u', 26), ('Schade EUR', 38)]:
        pdf.cell(w, 6, t(title), border=1, fill=True)
    pdf.ln(); pdf.set_text_color(30); pdf.set_font(fn, '', 8)
    for r in data['machine_rows'][:15]:
        pdf.cell(62, 6, t(r['name'][:30]), border=1)
        pdf.cell(18, 6, t(r['faults']), border=1)
        pdf.cell(18, 6, t(r['repeat']), border=1)
        pdf.cell(28, 6, t(f"{r['downtime_h']}u"), border=1)
        pdf.cell(26, 6, t(f"{r['labor_h']}u"), border=1)
        pdf.cell(38, 6, t(f"EUR {r['total_cost']:.2f}"), border=1); pdf.ln()
    pdf.ln(4)

    # 3. Uren Monteurs
    pdf.set_font(fn, 'B', 11)
    pdf.cell(0, 7, t('3. UREN MONTEURS'), new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(fn, 'B', 8); pdf.set_fill_color(26, 26, 46); pdf.set_text_color(255)
    for title, w in [('Monteur', 75), ('Rapporten', 30), ('Uren', 35), ('Kosten EUR', 50)]:
        pdf.cell(w, 6, t(title), border=1, fill=True)
    pdf.ln(); pdf.set_text_color(30); pdf.set_font(fn, '', 8)
    for r in data['mechanic_rows'][:15]:
        pdf.cell(75, 6, t(r['name'][:32]), border=1)
        pdf.cell(30, 6, t(r['reports']), border=1)
        pdf.cell(35, 6, t(f"{r['hours']}u"), border=1)
        pdf.cell(50, 6, t(f"EUR {r['cost']:.2f}"), border=1); pdf.ln()
    pdf.ln(4)

    # 4. Verbruikte onderdelen (top 12)
    if data['parts_rows']:
        pdf.set_font(fn, 'B', 11)
        pdf.cell(0, 7, t('4. VERBRUIKTE ONDERDELEN (TOP 12)'), new_x='LMARGIN', new_y='NEXT')
        pdf.set_font(fn, 'B', 8); pdf.set_fill_color(26, 26, 46); pdf.set_text_color(255)
        for title, w in [('Onderdeel', 95), ('Hoev.', 30), ('Stukprijs', 30), ('Totaal EUR', 35)]:
            pdf.cell(w, 6, t(title), border=1, fill=True)
        pdf.ln(); pdf.set_text_color(30); pdf.set_font(fn, '', 8)
        for r in data['parts_rows'][:12]:
            pdf.cell(95, 6, t(r['name'][:44]), border=1)
            pdf.cell(30, 6, t(f"{r['qty']} {r['unit']}"), border=1)
            pdf.cell(30, 6, t(f"EUR {r['unit_price']:.2f}"), border=1)
            pdf.cell(35, 6, t(f"EUR {r['total_eur']:.2f}"), border=1); pdf.ln()

    raw = bytes(pdf.output())
    fname = f'maandrapport_directie_{year}_{month:02d}.pdf'
    return send_file(io.BytesIO(raw), mimetype='application/pdf', download_name=fname)
