"""
TWO blueprint — technical work orders
"""
from datetime import datetime, timedelta

from flask import (Blueprint, request, redirect, url_for, flash, render_template,
                   jsonify, send_file, current_app)
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, TechnicalWorkOrder, TWOChecklistItem, TWOSignature, TWOAssignment, Equipment,
                    two_workers, Monteur, Machine, FactorySection, User, FaultReport,
                    WorkSchedule, WeekendShift, Vacation, MaintenancePlan, PartMaintenanceLog,
                    ResponsibleGroup, TWOPhoto, now_local)
from utils import resolve_user_id
from utils import (role_required, safe_commit, safe_int, safe_float, safe_date,
                   is_work_date, WORK_SHIFT_TYPES, OFF_SHIFT_TYPES, get_day_shift,
                   is_working_shift_type,
                   get_belgian_holidays, save_uploaded_file, log_audit, create_notification,
                   add_work_report, auto_deduct_parts_and_reorder, not_deleted)
from security import director_only
from models import now_local

bp = Blueprint('two', __name__)


def _notify_two_users(two, title, message):
    """Push + in-app уведомление назначенным механикам TWO (телефон).

    Monteur.user_id → User → Notification + Web Push (logs.create_notifications).
    """
    try:
        from logs import create_notifications
        rows = []
        seen = set()
        for w in (two.workers or []):
            uid = getattr(w, 'user_id', None)
            if not uid or uid in seen:
                continue
            seen.add(uid)
            rows.append({
                'user_id': uid,
                'title': title,
                'message': message,
                'type': 'info',
                'link': f'/two/{two.id}',
            })
        if rows:
            create_notifications(rows)
    except Exception:
        pass


def gen_two_number():
    day = now_local().strftime('%Y%m%d')
    year = day[:4]
    # Порядковый номер обнуляется 1 января: NNNN — счётчик в пределах ГОДА.
    mx = 0
    for (num_s,) in TechnicalWorkOrder.query.with_entities(TechnicalWorkOrder.number).filter(
            TechnicalWorkOrder.number.like('TWO-' + year + '%')).all():
        tail = (num_s or '').rsplit('-', 1)[-1]
        if tail.isdigit():
            mx = max(mx, int(tail))
    num = max(mx + 1, 1)
    candidate = f'TWO-{day}-{num:04d}'
    while TechnicalWorkOrder.query.filter_by(number=candidate).first():
        num += 1
        candidate = f'TWO-{day}-{num:04d}'
    return candidate


def auto_two_for_fault(fault):
    """Авто-TWO на заявку: создаётся для приоритетов кроме low (решение владельца).

    Подписанного наряда нет — просто рабочий документ in_progress,
    закрывается подписью (приёмка) или вместе с заявкой.
    """
    if not fault or (fault.priority or '').lower() == 'low':
        return None
    two = TechnicalWorkOrder(
        number=gen_two_number(),
        fault_id=fault.id,
        machine_id=fault.machine_id,
        section_id=(fault.machine.section_id if fault.machine else None),
        description=(fault.title or '') + '\n\n' + (fault.description or ''),
        status='in_progress',
        created_by=fault.reporter_id,
    )
    db.session.add(two)
    return two


def close_linked_twos(fault_id):
    """Закрыть TWO, связанные с заявкой (при закрытии заявки админом/ТС)."""
    if not fault_id:
        return
    for two in TechnicalWorkOrder.query.filter_by(fault_id=fault_id).all():
        if two.status not in ('completed', 'cancelled'):
            two.status = 'completed'
            two.completed_at = now_local()
        if not two.parts_deducted and two.parts_used and two.parts_used.strip().startswith('['):
            try:
                res = auto_deduct_parts_and_reorder(
                    two.parts_used,
                    machine_id=two.machine_id,
                    fault_id=fault_id,
                    source='from_two',
                    ref_label=f'{two.number}',
                    auto_reorder=True,
                    commit=False,
                )
                if res['deducted']:
                    two.parts_deducted = True
            except Exception:
                pass

def _load_machine_to_checklist(machine_id, period=None):
    """Чек-лист ТО для машины из machine_to_checklist (по виду обслуживания)."""
    try:
        from models import db as _db
        sql = "SELECT text FROM machine_to_checklist WHERE machine_id=:m AND is_active=1"
        params = {'m': machine_id}
        if period:
            sql += " AND period=:p"
            params['p'] = period
        sql += " ORDER BY sort_order, id"
        rows = _db.session.execute(_db.text(sql), params).fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []


@bp.route('/two')
@login_required
@role_required('admin', 'director', 'technician', 'user', 'responsible')
def two_list():
    status_f = (request.args.get('status') or '').strip()
    mine = (request.args.get('mine') == '1')
    # joinedload — иначе каждая строка списка тянула machine/workers/fault
    # отдельным запросом (N+1) и страница тормозила с ростом истории
    from sqlalchemy.orm import joinedload, selectinload
    from sqlalchemy import case as _case
    q = TechnicalWorkOrder.query.options(
        joinedload(TechnicalWorkOrder.machine),
        joinedload(TechnicalWorkOrder.section),
        joinedload(TechnicalWorkOrder.fault),
        joinedload(TechnicalWorkOrder.creator),
        selectinload(TechnicalWorkOrder.workers),
        selectinload(TechnicalWorkOrder.photos),
        selectinload(TechnicalWorkOrder.assignments).joinedload(TWOAssignment.section),
        selectinload(TechnicalWorkOrder.assignments).joinedload(TWOAssignment.machine),
    ).filter(not_deleted(TechnicalWorkOrder))
    if status_f:
        q = q.filter(TechnicalWorkOrder.status == status_f)
    uid = resolve_user_id()
    if mine and uid is not None:
        from models import Monteur, two_workers
        monteur = Monteur.query.filter_by(user_id=uid).first()
        if monteur:
            q = q.join(two_workers, two_workers.c.two_id == TechnicalWorkOrder.id).filter(
                two_workers.c.worker_id == monteur.id)
    is_staff = current_user.has_role('admin', 'director', 'technician')
    if not is_staff:
        # Цеховые/обычные пользователи видят ТОЛЬКО созданные ими TWO (исправлен IDOR!)
        q = q.filter_by(created_by=uid if uid is not None else -1)
    _OPEN_ST = ('completed', 'cancelled', 'done', 'closed', 'finished')
    orders = q.order_by(
        _case((TechnicalWorkOrder.status.in_(_OPEN_ST), 1), else_=0),
        TechnicalWorkOrder.number.desc(),
    ).limit(300).all()

    # Группировка: сначала блок «Открытые», затем по году → месяцу.
    from collections import OrderedDict
    MONTHS_RU = {1: 'Januari', 2: 'Februari', 3: 'Maart', 4: 'April', 5: 'Mei', 6: 'Juni',
                 7: 'Juli', 8: 'Augustus', 9: 'September', 10: 'Oktober', 11: 'November', 12: 'December'}
    OPEN_ST = ('completed', 'cancelled', 'done', 'closed', 'finished')
    open_orders = [o for o in orders if (o.status or '').lower() not in OPEN_ST]
    closed_orders = [o for o in orders if (o.status or '').lower() in OPEN_ST]

    groups = OrderedDict()
    if open_orders:
        groups['open'] = {'label': _('Open TWO'), 'orders': open_orders}
    # Собираем месяцы, затем: декабрь сверху, январь снизу; пустые месяцы не показываем
    month_map = {}
    for o in closed_orders:
        dt = o.planned_date or (o.created_at.date() if o.created_at else None)
        if not dt:
            year, month = None, None
        else:
            year, month = dt.year, dt.month
        month_map.setdefault((year, month), []).append(o)
    # Сортировка ключей: свежие сверху (год DESC, месяц DESC), без даты — в конец
    def _mk(k):
        y, m = k
        if y is None:
            return (0, 0)
        return (y, m or 0)
    for key in sorted(month_map.keys(), key=_mk, reverse=True):
        year, month = key
        if year not in groups:
            groups[year] = OrderedDict()
        groups[year][month] = {
            'label': MONTHS_RU.get(month, '—') if month else _('No date'),
            'orders': month_map[key],
        }
    # Внутри года — месяцы 12→1
    for y in list(groups.keys()):
        if y == 'open':
            continue
        groups[y] = OrderedDict(sorted(groups[y].items(), key=lambda kv: kv[0] or 0, reverse=True))

    return render_template('two_list.html', orders=orders, groups=groups,
                           status_f=status_f, mine=mine)

@bp.route('/two/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_new():
    if request.method == 'POST':
        fault_id = safe_int(request.form.get('fault_id')) or None
        machine_id = safe_int(request.form.get('machine_id')) or None
        if not machine_id and fault_id:
            _fr = FaultReport.query.get(fault_id)
            machine_id = (_fr.machine_id if _fr else None)
        two = TechnicalWorkOrder(
            number=gen_two_number(),
            fault_id=fault_id,
            machine_id=machine_id,
            section_id=safe_int(request.form.get('section_id')) or None,
            description=request.form['description'],
            additional_work=request.form.get('additional_work', ''),
            planned_date=(d := safe_date(request.form.get('planned_date'))) and d.date() or None,
            status=request.form.get('status', 'draft'),
            notes=request.form.get('notes', ''),
            created_by=resolve_user_id()
        )
        # Assign workers (сначала add в сессию — иначе SQLAlchemy Warning)
        worker_ids = request.form.getlist('worker_ids')
        db.session.add(two)
        for wid in worker_ids:
            w = Monteur.query.get(int(wid))
            if w:
                two.workers.append(w)
        db.session.flush()

        # Process section assignments
        section_ids = request.form.getlist('section_ids')
        section_descs = request.form.getlist('section_descriptions')
        for i, sid in enumerate(section_ids):
            work_items = request.form.getlist(f'section_work_{i}')
            if not sid:
                # Отдел не выбран — сохраняем работы в общий чек-лист, не теряем
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                section_id=int(sid),
                description=section_descs[i] if i < len(section_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            # Add checklist items for this section
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))

        # Process machine assignments
        machine_ids = request.form.getlist('machine_ids')
        machine_descs = request.form.getlist('machine_descriptions')
        for i, mid in enumerate(machine_ids):
            work_items = request.form.getlist(f'machine_work_{i}')
            if not mid:
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                machine_id=int(mid),
                description=machine_descs[i] if i < len(machine_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            # Add checklist items for this machine
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))

        # Process equipment assignments BEFORE single safe_commit (fixes lost equipment assignments when no photos!)
        equipment_ids = request.form.getlist('equipment_ids')
        equipment_descs = request.form.getlist('equipment_descriptions')
        for i, eid in enumerate(equipment_ids):
            work_items = request.form.getlist(f'equipment_work_{i}')
            if not eid:
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            eid_i = safe_int(eid)
            if not eid_i:
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                equipment_id=eid_i,
                description=equipment_descs[i] if i < len(equipment_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))

        # Handle photos
        if 'photos' in request.files:
            for photo in request.files.getlist('photos'):
                if photo.filename:
                    fn = save_uploaded_file(photo, prefix=f"two_{two.id}_")
                    if fn:
                        db.session.add(TWOPhoto(two_id=two.id, filename=fn))
                    else:
                        flash(_('File type not allowed') + f': {photo.filename}', 'error')
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('two.two_list'))
        log_audit('create', 'two', two.id, two.number)
        # Механику в телефон сразу при назначении
        if two.workers:
            _mchn = (two.machine.name if two.machine else '') or (two.equipment.name if getattr(two, 'equipment', None) else '') or ''
            _notify_two_users(
                two, 'TWO assigned to you',
                f"{two.number} — {(two.description or '')[:120]}"
                + (f" ({_mchn})" if _mchn else '')
                + (f" · {two.planned_date}" if two.planned_date else '')
            )
        flash(_('TWO created') + f': {two.number}', 'success')
        return redirect(url_for('two.two_detail', two_id=two.id))
    faults = FaultReport.query.filter(FaultReport.status.in_(['open', 'accepted', 'in_progress', 'paused'])).order_by(FaultReport.created_at.desc()).all()
    # Only workers from technical service (Technician group or linked user with technician role)
    workers = Monteur.query.filter_by(actief=True).filter(
        (Monteur.group_id != None) & (Monteur.group_id.in_(
            db.session.query(ResponsibleGroup.id).filter_by(access_level='technician')
        )) | (Monteur.user_id != None) & (Monteur.user_id.in_(
            db.session.query(User.id).filter_by(role='technician', is_active_user=True)
        ))
    ).order_by(Monteur.naam).all()
    machines = Machine.query.order_by(Machine.name).all()
    equipment_list = Equipment.query.order_by(Equipment.name).all()
    sections = FactorySection.query.order_by(FactorySection.name).all()
    return render_template('two_form.html', two=None, faults=faults, workers=workers, machines=machines, equipment_list=equipment_list, sections=sections)

@bp.route('/api/check-worker-availability')
@login_required
def check_worker_availability():
    """Check if a worker is available on a given date."""
    worker_id = request.args.get('worker_id', type=int)
    date_str = request.args.get('date', '')
    if not worker_id or not date_str:
        return jsonify({'available': True})
    date = datetime.strptime(date_str, '%Y-%m-%d').date()
    
    # Check weekend shifts (off, sick) / working Saturday
    shift = get_day_shift(worker_id, date)
    if shift and shift.shift_type in OFF_SHIFT_TYPES:
        worker = User.query.get(worker_id)
        # Find alternative workers
        alternatives = suggest_available_workers(date, [worker_id])
        next_dates = suggest_available_dates(worker_id, date)
        return jsonify({
            'available': False,
            # сам тип смены: off / sick / dayoff / vacation — фронт подписывает
            'reason': shift.shift_type,
            'worker': worker.display_name if worker else '',
            'date': date.strftime('%d-%m-%Y'),
            'alternatives': alternatives,
            'next_dates': next_dates
        })
    # Working weekend (Sat chosen by mechanic / set by head of tech service)
    if shift and is_working_shift_type(shift.shift_type):
        return jsonify({'available': True, 'weekend_work': True, 'shift_type': shift.shift_type})
    
    # Check Belgian holidays
    holidays = get_belgian_holidays(date.year)
    if date in holidays:
        alternatives = suggest_available_workers(date, [worker_id])
        next_dates = suggest_available_dates(worker_id, date)
        return jsonify({
            'available': False,
            'reason': 'holiday',
            'holiday': holidays[date],
            'date': date.strftime('%d-%m-%Y'),
            'alternatives': alternatives,
            'next_dates': next_dates
        })
    
    # Check work schedule - is this a working day for the worker?
    weekday = date.isoweekday()  # 1=Monday, 7=Sunday
    schedule = WorkSchedule.query.filter_by(user_id=worker_id, is_active=True).first()
    if schedule:
        work_days = [int(d.strip()) for d in schedule.work_days.split(',')]
        if weekday not in work_days:
            worker = User.query.get(worker_id)
            alternatives = suggest_available_workers(date, [worker_id])
            next_dates = suggest_available_dates(worker_id, date)
            day_names = {1:'Mon',2:'Tue',3:'Wed',4:'Thu',5:'Fri',6:'Sat',7:'Sun'}
            work_day_names = ', '.join(day_names.get(d, str(d)) for d in work_days)
            return jsonify({
                'available': False,
                'reason': 'not_work_day',
                'worker': worker.display_name if worker else '',
                'date': date.strftime('%d-%m-%Y'),
                'schedule': f"{schedule.shift_start}-{schedule.shift_end}",
                'work_days': work_day_names,
                'alternatives': alternatives,
                'next_dates': next_dates
            })
    else:
        # No schedule = assume Mon-Fri working week
        if weekday >= 6:  # Saturday or Sunday
            worker = User.query.get(worker_id)
            alternatives = suggest_available_workers(date, [worker_id])
            next_dates = suggest_available_dates(worker_id, date)
            return jsonify({
                'available': False,
                'reason': 'weekend',
                'worker': worker.display_name if worker else '',
                'date': date.strftime('%d-%m-%Y'),
                'alternatives': alternatives,
                'next_dates': next_dates
            })
    
    return jsonify({'available': True})

def suggest_available_workers(date, exclude_ids=None):
    """Find workers available on a given date."""
    if exclude_ids is None:
        exclude_ids = []
    
    holidays = get_belgian_holidays(date.year)
    if date in holidays:
        return []
    
    weekday = date.isoweekday()
    workers = Monteur.query.filter_by(actief=True).all()
    if not workers:
        return []
    
    worker_user_ids = [w.user_id for w in workers if w.user_id and w.user_id not in exclude_ids]
    if not worker_user_ids:
        return []
    
    # Batch-fetch shifts (1 query instead of N)
    shifts = WeekendShift.query.filter(
        WeekendShift.user_id.in_(worker_user_ids),
        WeekendShift.date == date
    ).all()
    off_user_ids = {s.user_id for s in shifts if s.shift_type in OFF_SHIFT_TYPES}
    work_shift_user_ids = {s.user_id for s in shifts if is_working_shift_type(s.shift_type)}
    
    # Batch-fetch schedules (1 query instead of N)
    schedules = WorkSchedule.query.filter(
        WorkSchedule.user_id.in_(worker_user_ids),
        WorkSchedule.is_active == True
    ).all()
    schedule_map = {s.user_id: s for s in schedules}
    
    available = []
    for w in workers:
        if not w.user_id or w.user_id in exclude_ids:
            continue
        if w.user_id in off_user_ids:
            continue
        # Explicit working Saturday/Sunday (set by head of tech service / admin)
        if w.user_id in work_shift_user_ids:
            available.append({'id': w.id, 'user_id': w.user_id, 'name': w.naam, 'specialty': w.specialisatie or ''})
            continue
        
        schedule = schedule_map.get(w.user_id)
        if schedule and schedule.work_days:
            work_days = [int(d.strip()) for d in schedule.work_days.split(',')]
            if weekday not in work_days:
                continue
        else:
            if weekday >= 6:
                continue
        
        available.append({'id': w.id, 'user_id': w.user_id, 'name': w.naam, 'specialty': w.specialisatie or ''})
    
    return available[:5]

def suggest_available_dates(worker_id, from_date, count=5):
    """Find next available dates for a worker."""
    dates = []
    end_date = from_date + timedelta(days=31)
    
    # Get holidays for both years (in case we span year boundary)
    holidays = get_belgian_holidays(from_date.year)
    if end_date.year != from_date.year:
        holidays.update(get_belgian_holidays(end_date.year))
    
    # Batch-fetch shifts for the whole range (1 query instead of 30)
    shifts = WeekendShift.query.filter(
        WeekendShift.user_id == worker_id,
        WeekendShift.date > from_date,
        WeekendShift.date <= end_date
    ).all()
    shift_map = {s.date: s for s in shifts}
    
    # Fetch schedule once (constant for this worker)
    schedule = WorkSchedule.query.filter_by(user_id=worker_id, is_active=True).first()
    work_days = None
    if schedule and schedule.work_days:
        work_days = [int(d.strip()) for d in schedule.work_days.split(',')]
    
    current = from_date + timedelta(days=1)
    for _ in range(31):
        if len(dates) >= count:
            break
        
        if current in holidays:
            current += timedelta(days=1)
            continue
        
        shift = shift_map.get(current)
        if shift and shift.shift_type in OFF_SHIFT_TYPES:
            current += timedelta(days=1)
            continue
        # Working Saturday/Sunday (WeekendShift work type) overrides calendar weekend
        if shift and is_working_shift_type(shift.shift_type):
            dates.append(current.strftime('%Y-%m-%d'))
            current += timedelta(days=1)
            continue
        
        weekday = current.isoweekday()
        if work_days:
            if weekday not in work_days:
                current += timedelta(days=1)
                continue
        else:
            if weekday >= 6:
                current += timedelta(days=1)
                continue
        
        dates.append(current.strftime('%Y-%m-%d'))
        current += timedelta(days=1)
    
    return dates

@bp.route('/two/<int:two_id>')
@login_required
@role_required('admin', 'director', 'technician', 'user', 'responsible')
def two_detail(two_id):
    from sqlalchemy.orm import joinedload, selectinload
    two = (TechnicalWorkOrder.query
           .options(joinedload(TechnicalWorkOrder.fault),
                    joinedload(TechnicalWorkOrder.machine),
                    joinedload(TechnicalWorkOrder.section),
                    joinedload(TechnicalWorkOrder.approver),
                    selectinload(TechnicalWorkOrder.workers),
                    selectinload(TechnicalWorkOrder.photos),
                    selectinload(TechnicalWorkOrder.signatures),
                    selectinload(TechnicalWorkOrder.checklist_items).joinedload(TWOChecklistItem.done_user),
                    selectinload(TechnicalWorkOrder.assignments).joinedload(TWOAssignment.section),
                    selectinload(TechnicalWorkOrder.assignments).joinedload(TWOAssignment.machine),
                    selectinload(TechnicalWorkOrder.assignments).joinedload(TWOAssignment.equipment),
                    selectinload(TechnicalWorkOrder.assignments).selectinload(TWOAssignment.checklist_items).joinedload(TWOChecklistItem.done_user))
           .get_or_404(two_id))
    if not current_user.has_role('admin', 'director', 'technician'):
        uid = resolve_user_id()
        if two.created_by != uid:
            flash(_('Access denied. Insufficient rights.'), 'error')
            return redirect(url_for('two.two_list'))
    from models import VoorraadItem
    wh_items = (VoorraadItem.query.filter(not_deleted(VoorraadItem))
                .order_by(VoorraadItem.naam).limit(300).all()
                if current_user.has_role('admin', 'director', 'technician') else [])
    return render_template('two_detail.html', two=two, warehouse_items=wh_items)

@bp.route('/two/<int:two_id>/checklist/add', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_checklist_add(two_id):
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    text = request.form.get('text', '').strip()
    if text:
        max_order = max([i.sort_order for i in two.checklist_items], default=0)
        item = TWOChecklistItem(two_id=two_id, text=text, sort_order=max_order + 1)
        db.session.add(item)
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('two.two_detail', two_id=two_id))
    return redirect(url_for('two.two_detail', two_id=two_id))

@bp.route('/two/checklist/<int:item_id>/toggle', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_checklist_toggle(item_id):
    item = TWOChecklistItem.query.get_or_404(item_id)
    item.is_done = not item.is_done
    item.done_at = now_local() if item.is_done else None
    item.done_by = current_user.id if item.is_done else None
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True, 'is_done': item.is_done, 'done_at': item.done_at.strftime('%d.%m.%Y %H:%M') if item.done_at else None})

@bp.route('/two/checklist/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_checklist_delete(item_id):
    item = TWOChecklistItem.query.get_or_404(item_id)
    two_id = item.two_id
    db.session.delete(item)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_detail', two_id=two_id))
    return redirect(url_for('two.two_detail', two_id=two_id))

@bp.route('/two/<int:two_id>/approve', methods=['POST'])
@login_required
@role_required('admin', 'director')
def two_approve(two_id):
    """Согласование TWO начальником ТС / админом."""
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    data = request.get_json() if request.is_json else request.form
    comment = (data.get('comment') or '').strip()
    action = data.get('action', 'approve')

    if action == 'reject':
        if not comment:
            msg = _('Reason is required for rejection')
            if request.is_json:
                return jsonify({'error': msg}), 400
            flash(msg, 'error')
            return redirect(url_for('two.two_detail', two_id=two.id))
        two.status = 'rejected'
        two.approved_by = None
        two.approved_at = None
        two.approval_comment = comment
    else:
        two.status = 'assigned' if two.workers else 'draft'
        two.approved_by = current_user.id
        two.approved_at = now_local()
        two.approval_comment = comment

    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_detail', two_id=two.id))

    log_audit('two_approval', 'two', two.id,
              f'{two.number}: {action} by {current_user.username} {comment[:80]}')
    for w in two.workers:
        if w.user_id:
            create_notification(w.user_id, 'TWO approved' if action != 'reject' else 'TWO rejected',
                f'{two.number}: {two.description[:80]}',
                'info' if action != 'reject' else 'warning',
                url_for('two.two_detail', two_id=two.id)
            )
    if request.is_json:
        return jsonify({'ok': True, 'status': two.status})
    flash(_('TWO approved') if action != 'reject' else _('TWO rejected'), 'success' if action != 'reject' else 'warning')
    return redirect(url_for('two.two_detail', two_id=two.id))


@bp.route('/two/<int:two_id>/submit', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_submit(two_id):
    """Отправить TWO на согласование."""
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    two.status = 'pending_approval'
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_detail', two_id=two.id))
    log_audit('two_submit', 'two', two.id, two.number)
    for head in User.query.filter(User.role.in_(['admin', 'director']), User.is_active_user == True).all():
        create_notification(head.id, 'TWO awaiting approval',
            f'{two.number}: {two.description[:80]}',
            'info',
            url_for('two.two_detail', two_id=two.id)
        )
    flash(_('TWO sent for approval'), 'success')
    return redirect(url_for('two.two_detail', two_id=two.id))


def _apply_two_parts_and_deduct(two, form_data, uid):
    """Обновить parts_used в TWO и сквозным образом списать запчасти со склада (+автозаказ при низком остатке)."""
    import json as _json
    from models import VoorraadItem
    text_parts = (form_data.get('parts_used') or '').strip()
    wh_json = (form_data.get('warehouse_parts_json') or '').strip()
    do_deduct = (form_data.get('auto_deduct_parts') or '1') != '0'
    auto_requests = []
    deducted = []

    if wh_json and wh_json not in ('', '[]'):
        try:
            parsed = _json.loads(wh_json)
            if isinstance(parsed, list) and parsed:
                names_txt = []
                for p in parsed:
                    wi = db.session.get(VoorraadItem, safe_int(p.get('part_id')))
                    nm = (wi.naam if wi else p.get('name') or 'Onderdeel')
                    un = (wi.eenheid if wi else 'st')
                    qty = safe_float(p.get('quantity'), 1) or 1
                    names_txt.append(f'{nm} ×{qty:g} {un}')
                summary = ', '.join(names_txt)
                if text_parts and summary not in text_parts:
                    two.parts_used = f'{text_parts}\n{summary}'
                elif summary:
                    two.parts_used = summary
                if do_deduct and not two.parts_deducted:
                    res = auto_deduct_parts_and_reorder(
                        parsed,
                        machine_id=two.machine_id,
                        fault_id=two.fault_id,
                        requester_id=uid,
                        source='from_two',
                        ref_label=two.number or f'TWO #{two.id}',
                        auto_reorder=True,
                        commit=False,
                    )
                    deducted = res['deducted']
                    auto_requests = res['auto_requests']
                    if deducted:
                        two.parts_deducted = True
                        added_cost = 0.0
                        for d in deducted:
                            wi = db.session.get(VoorraadItem, d['part_id'])
                            if wi and wi.prijs:
                                added_cost += float(wi.prijs) * float(d['qty'] or 0)
                        if added_cost > 0 and two.fault:
                            two.fault.parts_cost = float(two.fault.parts_cost or 0) + added_cost
        except Exception as _pe:
            current_app.logger.warning('two parts parse/deduct: %s', _pe)
    elif text_parts:
        two.parts_used = text_parts
        if do_deduct and not two.parts_deducted and text_parts.startswith('['):
            try:
                res = auto_deduct_parts_and_reorder(
                    text_parts,
                    machine_id=two.machine_id,
                    fault_id=two.fault_id,
                    requester_id=uid,
                    source='from_two',
                    ref_label=two.number or f'TWO #{two.id}',
                    auto_reorder=True,
                    commit=False,
                )
                deducted = res['deducted']
                auto_requests = res['auto_requests']
                if deducted:
                    two.parts_deducted = True
            except Exception:
                pass
    return deducted, auto_requests


@bp.route('/two/<int:two_id>/signature', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def two_add_signature(two_id):
    """Подпись = приёмка работы. Подписывают механики, начальник ТС, админ.

    Заявитель принимает работу подписью на устройстве механика (signer_name).
    Для связанной заявки подпись закрывает заявку и TWO сразу.
    """
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    signer_name = request.form.get('signer_name', '').strip()
    signature_data = request.form.get('signature_data', '')
    if signer_name and signature_data:
        sig = TWOSignature(two_id=two_id, signer_name=signer_name, signature_data=signature_data)
        db.session.add(sig)
        two.status = 'completed'
        two.completed_at = now_local()
        two.result = request.form.get('result') or two.result
        two.notes = request.form.get('notes') or two.notes
        deducted, auto_reqs = _apply_two_parts_and_deduct(two, request.form, resolve_user_id())
        ts_raw = (request.form.get('time_spent_hours') or '').strip()
        if ts_raw != '':
            ts = safe_float(ts_raw)
            if ts is not None:
                two.time_spent_hours = ts
        # фото из той же формы
        if 'photos' in request.files:
            for photo in request.files.getlist('photos'):
                if photo and photo.filename:
                    fn = save_uploaded_file(photo, prefix=f"two_{two.id}_")
                    if fn:
                        db.session.add(TWOPhoto(two_id=two.id, filename=fn))
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('two.two_detail', two_id=two_id))
        flash(_('Signature saved'), 'success')
        if deducted:
            flash(f"📦 {len(deducted)} onderdeel(en) afgeschreven van magazijn.", 'info')
        if auto_reqs:
            flash(f"🛒 Automatische bestelaanvraag aangemaakt (lage voorraad): {', '.join(a['part_name'] for a in auto_reqs)}", 'warning')
        # Подпись = работа принята: связанная заявка тоже закрывается
        if two.fault_id:
            try:
                from blueprints.faults import _set_fault_status
                f = FaultReport.query.get(two.fault_id)
                if f and f.status != 'closed':
                    ok, _err = _set_fault_status(f, 'closed', current_user,
                                                 reason=f'accepted and signed by {signer_name}')
                    if ok and safe_commit():
                        add_work_report(f"#{f.serial_no or f.id} {f.title} — {_('Closed')}. accepted and signed by {signer_name}")
            except Exception as _fe:
                try:
                    current_app.logger.warning('fault close on two-sign: %s', _fe)
                except Exception:
                    pass
    return redirect(url_for('two.two_detail', two_id=two_id))

@bp.route('/two/<int:two_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_edit(two_id):
    # Директор НЕ редактирует TWO — только создать/просмотреть
    from security import is_head_of_ts
    if not is_head_of_ts(current_user):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('two.two_detail', two_id=two_id))
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    from utils import acquire_lock, release_lock
    if request.method == 'POST':
        ok, lock_info = acquire_lock('two', two_id, current_user.id, current_user.username)
        if not ok:
            flash(_('Record is being edited by %(user)s. Try again later.', user=lock_info.get('user_name', '?')), 'error')
            return redirect(url_for('two.two_detail', two_id=two_id))
        # Заявку НЕ отвязываем при сохранении: селект заполняется только
        # незакрытыми заявками, и когда связанная заявка решается/закрывается,
        # её нет в <option> — форма шлёт «» и раньше связь молча терялась.
        _fid = safe_int(request.form.get('fault_id'))
        if _fid:
            two.fault_id = _fid
        # Машину НЕ стираем при сохранении: пустое поле = оставить как есть,
        # а если её нет — подтянуть из заявки (иначе форма без select убивала machine_id).
        _mid = safe_int(request.form.get('machine_id'))
        if _mid:
            two.machine_id = _mid
        elif not two.machine_id and two.fault:
            two.machine_id = two.fault.machine_id
        two.section_id = safe_int(request.form.get('section_id')) or two.section_id or (
            two.fault.machine.section_id if two.fault and two.fault.machine else None)
        two.description = request.form['description']
        two.additional_work = request.form.get('additional_work', '')
        two.planned_date = (d := safe_date(request.form.get('planned_date'))) and d.date() or None
        two.status = request.form.get('status', two.status)
        two.result = request.form.get('result', '')
        two.parts_used = request.form.get('parts_used', '')
        two.time_spent_hours = safe_float(request.form.get('time_spent_hours'), 0)
        two.notes = request.form.get('notes', '')
        if request.form.get('started_at'):
            try:
                two.started_at = datetime.strptime(request.form['started_at'], '%Y-%m-%dT%H:%M')
            except ValueError:
                flash(_('Invalid start date format'), 'error')
        if request.form.get('completed_at'):
            try:
                two.completed_at = datetime.strptime(request.form['completed_at'], '%Y-%m-%dT%H:%M')
            except ValueError:
                flash(_('Invalid completion date format'), 'error')
        # Update workers
        two.workers = []
        for wid in request.form.getlist('worker_ids'):
            w = Monteur.query.get(int(wid))
            if w:
                two.workers.append(w)
        # Update assignments — delete old, create new
        for a in two.assignments:
            db.session.delete(a)
        db.session.flush()
        # Process section assignments
        section_ids = request.form.getlist('section_ids')
        section_descs = request.form.getlist('section_descriptions')
        for i, sid in enumerate(section_ids):
            work_items = request.form.getlist(f'section_work_{i}')
            if not sid:
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                section_id=int(sid),
                description=section_descs[i] if i < len(section_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))
        # Process machine assignments
        machine_ids = request.form.getlist('machine_ids')
        machine_descs = request.form.getlist('machine_descriptions')
        for i, mid in enumerate(machine_ids):
            work_items = request.form.getlist(f'machine_work_{i}')
            if not mid:
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                machine_id=int(mid),
                description=machine_descs[i] if i < len(machine_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))
        # Process equipment assignments (Other equipment)
        equipment_ids = request.form.getlist('equipment_ids')
        equipment_descs = request.form.getlist('equipment_descriptions')
        for i, eid in enumerate(equipment_ids):
            work_items = request.form.getlist(f'equipment_work_{i}')
            if not eid:
                for j, text in enumerate(work_items):
                    if text.strip():
                        db.session.add(TWOChecklistItem(
                            two_id=two.id, assignment_id=None,
                            text=text.strip(), sort_order=j
                        ))
                continue
            assignment = TWOAssignment(
                two_id=two.id,
                equipment_id=int(eid),
                description=equipment_descs[i] if i < len(equipment_descs) else '',
                sort_order=i
            )
            db.session.add(assignment)
            db.session.flush()
            for j, text in enumerate(work_items):
                if text.strip():
                    db.session.add(TWOChecklistItem(
                        two_id=two.id, assignment_id=assignment.id,
                        text=text.strip(), sort_order=j
                    ))
        # Handle photos
        if 'photos' in request.files:
            saved = 0
            for photo in request.files.getlist('photos'):
                if photo.filename:
                    fn = save_uploaded_file(photo, prefix=f"two_{two.id}_")
                    if fn:
                        db.session.add(TWOPhoto(two_id=two.id, filename=fn))
                        saved += 1
                    else:
                        flash(_('File type not allowed') + f': {photo.filename}', 'error')
            # фиксируем всё: оборудование, чек-листы, фото
            if not safe_commit():
                flash(_('Save failed'), 'error')
                return redirect(url_for('two.two_detail', two_id=two.id))
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('two.two_detail', two_id=two.id))
        release_lock('two', two_id, current_user.id)
        log_audit('update', 'two', two.id, two.number)
        if two.workers:
            _notify_two_users(two, 'TWO assigned to you', f"{two.number} — {(two.description or '')[:120]}")
        flash(_('TWO updated'), 'success')
        return redirect(url_for('two.two_detail', two_id=two.id))
    ok, lock_info = acquire_lock('two', two_id, current_user.id, current_user.username)
    if not ok:
        flash(_('⚠️ This record is being edited by %(user)s (since %(time)s). You cannot edit it now.', user=lock_info.get('user_name', '?'), time=lock_info.get('locked_at', '?')), 'error')
        return redirect(url_for('two.two_detail', two_id=two_id))
    faults = FaultReport.query.filter(FaultReport.status.in_(['open', 'accepted', 'in_progress', 'paused'])).order_by(FaultReport.created_at.desc()).all()
    # Only workers from technical service (Technician group or linked user with technician role)
    workers = Monteur.query.filter_by(actief=True).filter(
        (Monteur.group_id != None) & (Monteur.group_id.in_(
            db.session.query(ResponsibleGroup.id).filter_by(access_level='technician')
        )) | (Monteur.user_id != None) & (Monteur.user_id.in_(
            db.session.query(User.id).filter_by(role='technician', is_active_user=True)
        ))
    ).order_by(Monteur.naam).all()
    machines = Machine.query.order_by(Machine.name).all()
    sections = FactorySection.query.order_by(FactorySection.name).all()
    return render_template('two_form.html', two=two, faults=faults, workers=workers, machines=machines, equipment_list=Equipment.query.order_by(Equipment.name).all(), sections=sections)

@bp.route('/two/<int:two_id>/complete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_complete(two_id):
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    two.status = 'completed'
    two.completed_at = now_local()
    two.result = request.form.get('result', two.result)
    two.notes = request.form.get('notes', two.notes)
    deducted, auto_reqs = _apply_two_parts_and_deduct(two, request.form, resolve_user_id())
    ts = safe_float(request.form.get('time_spent_hours'))
    if ts is not None:
        two.time_spent_hours = ts
    # photos from work report
    if 'photos' in request.files:
        for photo in request.files.getlist('photos'):
            if photo and photo.filename:
                fn = save_uploaded_file(photo, prefix=f"two_{two.id}_")
                if fn:
                    try:
                        from models import TWOPhoto
                        db.session.add(TWOPhoto(two_id=two.id, filename=fn))
                    except Exception:
                        pass
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_detail', two_id=two.id))
    log_audit('complete', 'two', two.id, two.number)
    # Механику в телефон: TWO закрыт
    _notify_two_users(two, 'TWO closed', f"{two.number} — {(two.description or '')[:120]}")
    if deducted:
        flash(f"📦 {len(deducted)} onderdeel(en) afgeschreven van magazijn.", 'info')
    if auto_reqs:
        flash(f"🛒 Automatische bestelaanvraag aangemaakt (lage voorraad): {', '.join(a['part_name'] for a in auto_reqs)}", 'warning')
    flash(_('TWO completed'), 'success')
    return redirect(url_for('two.two_detail', two_id=two.id))


@bp.route('/two/<int:two_id>/request-part', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_request_part(two_id):
    """Создать заявку поставщику (PurchaseRequest) прямо из карточки TWO."""
    from models import PurchaseRequest, VoorraadItem
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    item_id = safe_int((data or {}).get('warehouse_item_id'))
    part_name = ((data or {}).get('part_name') or '').strip()
    part_catalog = ((data or {}).get('part_catalog') or '').strip()
    unit = ((data or {}).get('unit') or 'st').strip()[:20]
    qty = safe_float((data or {}).get('quantity'), 1) or 1
    urgency = ((data or {}).get('urgency') or 'normal').strip()
    reason = ((data or {}).get('reason') or '').strip()

    wi = db.session.get(VoorraadItem, item_id) if item_id else None
    if wi:
        part_name = part_name or wi.naam
        part_catalog = part_catalog or (wi.supplier_part_number or '')
        unit = wi.eenheid or unit
    if not part_name:
        if request.is_json:
            return jsonify({'error': 'Part name required'}), 400
        flash(_('Part name is required'), 'error')
        return redirect(url_for('two.two_detail', two_id=two.id))
    uid = resolve_user_id()
    if uid is None:
        adm = User.query.filter_by(role='admin', is_active_user=True).first()
        uid = adm.id if adm else 1
    machine_serial = (
        (two.machine.serial_number or '') if two.machine
        else ((two.fault.equipment.serial_number or two.fault.equipment.inventory_number or '') if (two.fault and two.fault.equipment) else '')
    )
    pr = PurchaseRequest(
        fault_id=two.fault_id,
        machine_id=two.machine_id or (two.fault.machine_id if two.fault else None),
        warehouse_item_id=wi.id if wi else None,
        requester_id=uid,
        machine_serial=machine_serial,
        fault_number=two.number or '',
        fault_description=(two.description or '')[:200],
        part_name=part_name[:200],
        part_catalog=part_catalog[:100],
        quantity=max(0.1, float(qty)),
        unit=unit,
        urgency=urgency if urgency in ('low', 'normal', 'high', 'critical') else 'normal',
        reason=reason or f'Aangevraagd bij {two.number}',
        source='from_two',
        status='pending',
    )
    db.session.add(pr)
    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_detail', two_id=two.id))
    log_audit('create', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} vanuit {two.number}')
    try:
        admins = User.query.filter(User.role.in_(('admin', 'director')), User.is_active_user == True).all()
        from logs import create_notifications
        create_notifications([{
            'user_id': a.id,
            'title': 'Nieuwe bestelaanvraag vanuit TWO',
            'message': f'{two.number}: {pr.part_name} x{pr.quantity} {pr.unit}',
            'type': 'warning',
            'link': url_for('purchase.purchase_request_detail', request_id=pr.id),
        } for a in admins])
    except Exception:
        pass
    if request.is_json:
        return jsonify({'ok': True, 'id': pr.id})
    flash(_('Purchase request created'), 'success')
    return redirect(url_for('two.two_detail', two_id=two.id))


@bp.route('/two/<int:two_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def two_delete(two_id):
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    if request.args.get('hard') != '1' and request.form.get('hard') != '1':
        two.is_deleted = True
        two.deleted_at = now_local()
        two.deleted_by = resolve_user_id()
        if not safe_commit():
            flash(_('Save failed'), 'error')
            return redirect(url_for('two.two_list'))
        log_audit('soft_delete', 'two', two.id, two.number)
        flash(_('TWO moved to trash (can be restored)'), 'info')
        return redirect(url_for('two.two_list'))
    db.session.delete(two)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('two.two_list'))
    flash(_('TWO deleted'), 'success')
    return redirect(url_for('two.two_list'))

@bp.route('/two/merge', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def two_merge():
    """Merge multiple TWOs with the same planned_date into one combined work order."""
    two_ids = request.form.getlist('two_ids')
    if not two_ids or len(two_ids) < 2:
        flash(_('Select at least 2 TWOs to merge'), 'error')
        return redirect(url_for('two.two_list'))

    twos = []
    for tid in two_ids:
        t = TechnicalWorkOrder.query.get(int(tid))
        if t:
            twos.append(t)

    if len(twos) < 2:
        flash(_('Not enough valid TWOs to merge'), 'error')
        return redirect(url_for('two.two_list'))

    # Use the first TWO as the target, merge others into it
    target = twos[0]
    merged_descriptions = []
    merged_workers = set()
    merged_assignments = []
    merged_notes = []
    orphan_checklists = []  # checklist items without assignment_id
    earliest_date = target.planned_date

    for two in twos:
        if two.planned_date and (earliest_date is None or two.planned_date < earliest_date):
            earliest_date = two.planned_date
        if two.id != target.id:
            merged_descriptions.append(two.description)
            if two.additional_work:
                merged_descriptions.append(two.additional_work)
            if two.notes:
                merged_notes.append(f'[{two.number}] {two.notes}')
            for w in two.workers:
                merged_workers.add(w.id)
            # Copy assignments (sections + machines)
            for a in two.assignments:
                merged_assignments.append({
                    'section_id': a.section_id,
                    'machine_id': a.machine_id,
                    'description': a.description,
                    'checklist': [ci.text for ci in a.checklist_items]
                })
            # Checklist items without assignment
            for ci in two.checklist_items:
                if ci.assignment_id is None:
                    orphan_checklists.append(ci.text)
            # Transfer photos and signatures to target (before delete cascades them)
            for photo in list(two.photos):
                photo.two_id = target.id
            for sig in list(two.signatures):
                sig.two_id = target.id

    # Merge into target
    if merged_descriptions:
        target.description = target.description + '\n\n--- Merged from ---\n' + '\n'.join(merged_descriptions)
    if merged_notes:
        existing_notes = target.notes or ''
        target.notes = existing_notes + '\n' + '\n'.join(merged_notes) if existing_notes else '\n'.join(merged_notes)
    if earliest_date:
        target.planned_date = earliest_date

    # Merge workers
    for wid in merged_workers:
        w = Monteur.query.get(wid)
        if w and w not in target.workers:
            target.workers.append(w)

    # Merge assignments - add new ones, combine checklist items for matching sections/machines
    for ma in merged_assignments:
        # Check if target already has an assignment for this section/machine
        existing = None
        for ta in target.assignments:
            if ma['section_id'] and ta.section_id == ma['section_id']:
                existing = ta
                break
            if ma['machine_id'] and ta.machine_id == ma['machine_id']:
                existing = ta
                break

        if existing:
            # Merge checklist items into existing assignment
            existing_texts = {ci.text for ci in existing.checklist_items}
            next_order = max([ci.sort_order for ci in existing.checklist_items], default=0) + 1
            for ci_text in ma['checklist']:
                if ci_text not in existing_texts:
                    existing_texts.add(ci_text)
                    db.session.add(TWOChecklistItem(
                        two_id=target.id,
                        assignment_id=existing.id,
                        text=ci_text,
                        sort_order=next_order
                    ))
                    next_order += 1
        else:
            # Create new assignment
            new_assignment = TWOAssignment(
                two_id=target.id,
                section_id=ma['section_id'],
                machine_id=ma['machine_id'],
                description=ma['description'],
                sort_order=len(target.assignments)
            )
            db.session.add(new_assignment)
            db.session.flush()
            for j, ci_text in enumerate(ma['checklist']):
                db.session.add(TWOChecklistItem(
                    two_id=target.id,
                    assignment_id=new_assignment.id,
                    text=ci_text,
                    sort_order=j
                ))

    # Add orphan checklist items (not tied to any assignment)
    if orphan_checklists:
        existing_texts = {ci.text for ci in target.checklist_items}
        next_order = max([ci.sort_order for ci in target.checklist_items], default=0) + 1
        for ci_text in orphan_checklists:
            if ci_text not in existing_texts:
                existing_texts.add(ci_text)
                db.session.add(TWOChecklistItem(
                    two_id=target.id,
                    text=ci_text,
                    sort_order=next_order
                ))
                next_order += 1

    # Delete merged twos (not the target)
    for two in twos:
        if two.id != target.id:
            db.session.delete(two)

    db.session.flush()
    if not safe_commit():
        flash(_('Merge failed'), 'error')
        return redirect(url_for('two.two_list'))

    log_audit('merge', 'two', target.id, f'Merged {len(twos)} TWOs into {target.number}')
    flash(_('Merged {} TWOs into {}').format(len(twos), target.number), 'success')
    return redirect(url_for('two.two_detail', two_id=target.id))

@bp.route('/two/<int:two_id>/print')
@login_required
@role_required('admin', 'director', 'technician')
def two_print(two_id):
    two = TechnicalWorkOrder.query.get_or_404(two_id)
    return render_template('two_print.html', two=two)

@bp.route('/api/two/from-fault/<int:fault_id>')
@login_required
@role_required('admin', 'director', 'technician')
def two_from_fault(fault_id):
    """Get fault data for pre-filling TWO form"""
    f = FaultReport.query.get_or_404(fault_id)
    return jsonify({
        'id': f.id,
        'title': f.title,
        'description': f.description,
        'machine_id': f.machine_id,
        'machine_name': f.target_name,
        'section_id': f.machine.section_id if f.machine else None,
        'section_name': f.machine.section.name if f.machine and f.machine.section else '',
        'priority': f.priority,
        'reporter': f.reporter_label
    })

