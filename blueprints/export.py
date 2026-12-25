"""
export blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from models import (db, FaultReport, Machine, MaintenanceRecord, User, VoorraadItem, VoorraadMutatie, now_local)
from utils import role_required, safe_int

bp = Blueprint('export', __name__)


def _csv_safe(val):
    s = '' if val is None else str(val)
    if s and s[0] in ('=', '+', '-', '@'):
        return "'" + s
    return s


@bp.route('/export/machines')
@login_required
@role_required('admin', 'director')
def export_machines():
    import csv, io
    from sqlalchemy.orm import joinedload
    machines = Machine.query.options(joinedload(Machine.section), joinedload(Machine.contractor_rel)).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Name', 'Type', 'Manufacturer', 'Serial', 'Status', 'Section', 'Contractor'])
    for m in machines:
        writer.writerow([m.id, _csv_safe(m.name), _csv_safe(m.machine_type), _csv_safe(m.manufacturer), _csv_safe(m.serial_number),
                         _csv_safe(m.status), _csv_safe(m.section.name if m.section else ''),
                         _csv_safe(m.contractor_rel.company_name if m.contractor_rel else '')])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                     mimetype='text/csv', as_attachment=True,
                     download_name=f'machines_{now_local().strftime("%Y%m%d")}.csv')


@bp.route('/export/warehouse')
@login_required
@role_required('admin', 'director')
def export_warehouse():
    import csv, io
    from sqlalchemy.orm import joinedload
    items = VoorraadItem.query.options(joinedload(VoorraadItem.group)).order_by(VoorraadItem.naam).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Name', 'Category', 'Group', 'Quantity', 'Unit', 'Min', 'Price', 'Location'])
    for i in items:
        writer.writerow([i.id, _csv_safe(i.naam), _csv_safe(i.categorie), _csv_safe(i.group.name if i.group else ''),
                         i.hoeveelheid, _csv_safe(i.eenheid), i.minimum, i.prijs, _csv_safe(i.locatie)])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                     mimetype='text/csv', as_attachment=True,
                     download_name=f'warehouse_{now_local().strftime("%Y%m%d")}.csv')


@bp.route('/export/movements')
@login_required
@role_required('admin', 'director')
def export_movements():
    import csv, io
    from sqlalchemy.orm import joinedload
    item_id = safe_int(request.args.get('item'))
    move_type = request.args.get('type', '')
    q = VoorraadMutatie.query.options(joinedload(VoorraadMutatie.item), joinedload(VoorraadMutatie.opdracht))
    if item_id:
        q = q.filter_by(item_id=item_id)
    if move_type:
        q = q.filter_by(type=move_type)
    movements = q.order_by(VoorraadMutatie.aangemaakt.desc()).limit(5000).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Date', 'Type', 'Item', 'Quantity', 'Unit', 'Order', 'Comment'])
    for m in movements:
        writer.writerow([
            m.aangemaakt.strftime('%Y-%m-%d %H:%M') if m.aangemaakt else '',
            _csv_safe(m.type),
            _csv_safe(m.item.naam if m.item else ''),
            m.hoeveelheid,
            _csv_safe(m.item.eenheid if m.item else ''),
            _csv_safe(m.opdracht.nummer if m.opdracht else ''),
            _csv_safe(m.opmerking or '')
        ])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                     mimetype='text/csv', as_attachment=True,
                     download_name=f'movements_{now_local().strftime("%Y%m%d")}.csv')


@bp.route('/export/maintenance')
@login_required
@role_required('admin', 'director')
def export_maintenance():
    import csv, io
    from sqlalchemy.orm import joinedload
    records = (MaintenanceRecord.query
               .options(joinedload(MaintenanceRecord.machine), joinedload(MaintenanceRecord.performer))
               .order_by(MaintenanceRecord.date_performed.desc()).all())
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Machine', 'Type', 'Description', 'Date', 'Cost', 'Next', 'Performed By'])
    for r in records:
        writer.writerow([r.id, _csv_safe(r.machine.name if r.machine else ''), _csv_safe(r.maintenance_type), _csv_safe(r.description),
                         r.date_performed.strftime('%Y-%m-%d') if r.date_performed else '', r.cost,
                         r.next_maintenance.strftime('%Y-%m-%d') if r.next_maintenance else '',
                         _csv_safe(r.performer.display_name if r.performer else '')])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                     mimetype='text/csv', as_attachment=True,
                     download_name=f'maintenance_{now_local().strftime("%Y%m%d")}.csv')


@bp.route('/export/faults')
@login_required
@role_required('admin', 'director')
def export_faults():
    import csv, io
    from sqlalchemy.orm import joinedload
    faults = (FaultReport.query
              .options(joinedload(FaultReport.machine), joinedload(FaultReport.equipment),
                       joinedload(FaultReport.reporter), joinedload(FaultReport.technician))
              .order_by(FaultReport.created_at.desc()).all())
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Title', 'Machine', 'Priority', 'Status', 'Reporter', 'Technician', 'Created', 'Resolved'])
    for f in faults:
        writer.writerow([f.id, _csv_safe(f.title), _csv_safe(f.target_name), _csv_safe(f.priority), _csv_safe(f.status),
                         _csv_safe(f.reporter_label),
                         _csv_safe(f.technician.display_name if f.technician else ''),
                         f.created_at.strftime('%Y-%m-%d') if f.created_at else '',
                         f.resolved_at.strftime('%Y-%m-%d') if f.resolved_at else ''])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                     mimetype='text/csv', as_attachment=True,
                     download_name=f'faults_{now_local().strftime("%Y%m%d")}.csv')
