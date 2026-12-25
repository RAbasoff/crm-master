"""
settings blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json

from config import SECTIONS_TREE
from models import (db, FactorySection, FaultReport, Machine, ResponsibleGroup, User, UserSectionAccess, Verantwoordelijke, UserActivityLog, AuditLog, FloorMapLine, SystemLog, now_local)
from utils import resolve_user_id
from utils import log_audit, role_required, safe_commit
from security import director_only
from sqlalchemy import func, case

bp = Blueprint('settings', __name__)


@bp.route('/settings/audit-log')
@login_required
@role_required('admin')
def audit_log_page():
    """Журнал аудита: кто, что и когда менял (админ)."""
    page = request.args.get('page', 1, type=int)
    action = (request.args.get('action') or '').strip()
    q = AuditLog.query.order_by(AuditLog.id.desc())
    if action:
        q = q.filter(AuditLog.action == action)
    pagination = q.paginate(page=page, per_page=100, error_out=False)
    return render_template('audit_log.html', logs=pagination.items,
                           pagination=pagination, action=action)


@bp.route('/settings/activity')
@login_required
@role_required('admin')
def settings_activity():
    """Подробный журнал: кто онлайн, что смотрит и делает (без 3N+1 запросов)."""
    from sqlalchemy.orm import joinedload
    now = now_local()
    online_window = now - timedelta(minutes=5)
    users = User.query.filter(User.is_active_user == True).order_by(User.display_name, User.username).all()
    uids = [u.id for u in users]

    # Последние записи по каждому пользователю — 3 batch-запроса вместо 3*N
    last_by_u, view_by_u, write_by_u = {}, {}, {}
    if uids:
        latest_ids = [r[0] for r in db.session.query(func.max(UserActivityLog.id)).filter(UserActivityLog.user_id.in_(uids)).group_by(UserActivityLog.user_id).all() if r[0]]
        if latest_ids:
            for r in UserActivityLog.query.filter(UserActivityLog.id.in_(latest_ids)).all():
                last_by_u[r.user_id] = r
        view_ids = [r[0] for r in db.session.query(func.max(UserActivityLog.id)).filter(UserActivityLog.user_id.in_(uids), UserActivityLog.action == 'view').group_by(UserActivityLog.user_id).all() if r[0]]
        if view_ids:
            for r in UserActivityLog.query.filter(UserActivityLog.id.in_(view_ids)).all():
                view_by_u[r.user_id] = r
        write_ids = [r[0] for r in db.session.query(func.max(UserActivityLog.id)).filter(UserActivityLog.user_id.in_(uids), UserActivityLog.method.in_(['POST', 'PUT', 'PATCH', 'DELETE'])).group_by(UserActivityLog.user_id).all() if r[0]]
        if write_ids:
            for r in UserActivityLog.query.filter(UserActivityLog.id.in_(write_ids)).all():
                write_by_u[r.user_id] = r

    rows = []
    for u in users:
        last = last_by_u.get(u.id)
        last_act = view_by_u.get(u.id)
        last_write = write_by_u.get(u.id)
        is_online = bool(last and last.created_at and last.created_at >= online_window)
        rows.append({
            'user': u,
            'online': is_online,
            'last': last,
            'last_view': last_act,
            'last_write': last_write,
        })
    rows.sort(key=lambda r: (0 if r['online'] else 1,
                             -(r['last'].created_at.timestamp() if r['last'] and r['last'].created_at else 0)))

    feed = UserActivityLog.query.options(joinedload(UserActivityLog.user)).order_by(UserActivityLog.id.desc()).limit(120).all()
    audit = AuditLog.query.options(joinedload(AuditLog.user)).order_by(AuditLog.id.desc()).limit(40).all()
    return render_template('settings_activity.html', rows=rows, feed=feed, audit=audit, now=now)

@bp.route('/settings')
@login_required
@role_required('admin')
def settings():
    from sqlalchemy.orm import joinedload, selectinload
    users = User.query.options(
        joinedload(User.person),
        selectinload(User.worker_profile),
        selectinload(User.allowed_sections),
        selectinload(User.visible_sections),
        selectinload(User.hidden_machines),
        selectinload(User.assigned_machines),
    ).order_by(User.display_name).all()
    mechanics = [u for u in users if u.role == 'technician']
    sections = FactorySection.query.options(
        selectinload(FactorySection.responsible_persons)
    ).order_by(FactorySection.name).all()
    factory_sections = sections
    groups = ResponsibleGroup.query.options(
        selectinload(ResponsibleGroup.members),
        selectinload(ResponsibleGroup.permissions),
    ).order_by(ResponsibleGroup.name).all()
    responsible = Verantwoordelijke.query.options(
        selectinload(Verantwoordelijke.resp_sections)
    ).order_by(Verantwoordelijke.naam).all()
    machines = Machine.query.options(
        joinedload(Machine.section), joinedload(Machine.responsible_person), joinedload(Machine.responsible_user)
    ).order_by(Machine.name).all()
    all_machines = machines

    # Fault statistics — 2 GROUP BY вместо 12 COUNT(*)
    active_st = ['open', 'accepted', 'in_progress', 'parts_ordered', 'waiting_parts', 'reopened']
    prio_counts = dict(
        db.session.query(FaultReport.priority, func.count())
        .filter(FaultReport.status.in_(active_st))
        .group_by(FaultReport.priority).all()
    )
    faults_by_priority = {p: int(prio_counts.get(p, 0)) for p in ('low', 'normal', 'high', 'critical')}

    st_counts = dict(
        db.session.query(FaultReport.status, func.count())
        .group_by(FaultReport.status).all()
    )
    faults_by_status = {s: int(st_counts.get(s, 0)) for s in ('open', 'accepted', 'in_progress', 'parts_ordered', 'waiting_parts', 'resolved', 'closed', 'reopened')}

    top_machines_faults = []
    fault_stats = db.session.query(
        FaultReport.machine_id,
        func.count().label('fault_count'),
        func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)).label('open_count'),
        func.sum(case((FaultReport.priority == 'critical', 1), else_=0)).label('critical_count')
    ).filter(FaultReport.machine_id.isnot(None)).group_by(FaultReport.machine_id).all()
    _f_all = dict(
        db.session.query(FaultReport.machine_id, func.count(FaultReport.id))
        .filter(FaultReport.machine_id.isnot(None))
        .group_by(FaultReport.machine_id).all()
    )
    machine_map = {m.id: m for m in machines}
    for mid, fc, oc, cc in fault_stats:
        m = machine_map.get(mid)
        if m and fc > 0:
            m.fault_count = fc
            m.open_count = oc or 0
            m.critical_count = cc or 0
            top_machines_faults.append(m)
    top_machines_faults.sort(key=lambda x: x.fault_count, reverse=True)

    # Responsible access matrix — читаем РЕАЛЬНО из UserSectionAccess (user_id=0, resp_{id}:{key})!
    responsible_list = [r for r in responsible if r.is_active]
    resp_access_rows = UserSectionAccess.query.filter(
        UserSectionAccess.user_id == 0,
        UserSectionAccess.section_key.like('resp_%')
    ).all()
    resp_access_map = {}
    for row in resp_access_rows:
        sk = row.section_key or ''
        if sk.startswith('resp_') and ':' in sk:
            rid_s, sec_k = sk[5:].split(':', 1)
            if rid_s.isdigit():
                resp_access_map.setdefault(int(rid_s), []).append(sec_k)
    responsible_access = {r.id: resp_access_map.get(r.id, []) for r in responsible_list}

    # Предзагружаем все права групп одним махом (убирает 150+ SQL-запросов в цикле по users!)
    from models import GroupPermission, Verantwoordelijke as _Ver
    all_gp = GroupPermission.query.all()
    gp_by_gid = {}
    for p in all_gp:
        gp_by_gid.setdefault(p.group_id, {})[p.section_key] = p
    grp_by_level = {g.access_level: gp_by_gid.get(g.id, {}) for g in groups if g.access_level}
    person_gid = {p.id: p.group_id for p in responsible}

    def _fast_user_access(u, entries):
        if u.role == 'admin':
            return {k: True for (k, _, _) in entries}
        ind = {a.section_key for a in (u.allowed_sections or [])}
        gperms = None
        pid = getattr(u, 'person_id', None)
        if pid and pid in person_gid and person_gid[pid]:
            gperms = gp_by_gid.get(person_gid[pid])
        if gperms is None and u.role and u.role != 'admin':
            gperms = grp_by_level.get(u.role)
        if gperms:
            out = {}
            for (k, _, _) in entries:
                p = gperms.get(k)
                if p is not None:
                    out[k] = bool(p.can_view)
                elif k in ind:
                    out[k] = True
                else:
                    out[k] = False
            return out
        al = u.access_level
        if al == 'full':
            return {k: True for (k, _, _) in entries}
        if al == 'limited':
            return {k: (k in ind) for (k, _, _) in entries}
        return {k: (k in ind) for (k, _, _) in entries}

    # License + version for System tab
    from license import load_license, parse_license
    from config import APP_VERSION
    lic_key = load_license()
    lic_ok, lic_info = parse_license(lic_key)
    license_info = {
        'active': bool(lic_ok),
        'key': lic_key or '',
        'key_masked': (lic_key[:12] + '…' + lic_key[-6:]) if lic_key and len(lic_key) > 20 else (lic_key or '—'),
        'error': '' if lic_ok else (lic_info if isinstance(lic_info, str) else ''),
        'client': (lic_info or {}).get('client', '') if lic_ok else '',
        'seats': (lic_info or {}).get('seats', '') if lic_ok else '',
        'expire': (lic_info or {}).get('expire', '') if lic_ok else '',
        'version': APP_VERSION,
    }
    if license_info['expire']:
        try:
            exp_d = datetime.strptime(license_info['expire'], '%Y-%m-%d').date()
            license_info['days_left'] = (exp_d - now_local().date()).days
        except ValueError:
            license_info['days_left'] = None
    else:
        license_info['days_left'] = None

    _entries = [(k, n, i) for sec in SECTIONS_TREE for (k, n, i) in sec.get('entries', [])]
    access_json = {
        'tree': [{'icon': s.get('icon'), 'group': s.get('group'),
                  'entries': [list(e) for e in s.get('entries', [])]} for s in SECTIONS_TREE],
        'factory_sections': [[s.id, s.name] for s in factory_sections],
        'machines': [[m.id, m.name, (m.section.name if m.section else '')] for m in all_machines],
        'users': {},
        'responsible': {},
    }
    for u in users:
        if u.role == 'admin':
            continue
        access_json['users'][u.id] = {
            'access': _fast_user_access(u, _entries),
            'sections': [s.id for s in (u.visible_sections or [])],
            'hidden': [m.id for m in (u.hidden_machines or [])],
        }
    for r in responsible_list:
        r_acc_set = set(responsible_access.get(r.id, []))
        access_json['responsible'][r.id] = {
            'sections': [s.id for s in (r.resp_sections or [])],
            'access': {k: (k in r_acc_set) for (k, n, i) in _entries},
        }

    # Push-подписки одним запросом
    from models import PushSubscription
    _subs = {}
    for s in PushSubscription.query.all():
        d = _subs.setdefault(s.user_id, {'n': 0, 'last': None})
        d['n'] += 1
        if s.last_used_at and (d['last'] is None or s.last_used_at > d['last']):
            d['last'] = s.last_used_at
    push_users = []
    for u in users:
        st = _subs.get(u.id, {'n': 0, 'last': None})
        push_users.append({
            'id': u.id,
            'name': u.display_name or u.username,
            'role': u.role,
            'active': bool(u.is_active_user),
            'subs': st['n'],
            'last': st['last'],
        })
    push_users.sort(key=lambda r: (r['subs'] > 0, r['name'] or ''))

    # Системные проверки — 1 запрос вместо 4
    from models import AppSetting
    _keys = ('notify_daily_check', 'notify_daily_check_at', 'night_optimize_report', 'night_optimize_at')
    _st_map = {r.key: r.value for r in AppSetting.query.filter(AppSetting.key.in_(_keys)).all()}
    system_checks = {
        'notify_status': _st_map.get('notify_daily_check') or '—',
        'notify_at': _st_map.get('notify_daily_check_at') or '—',
        'optimize_status': _st_map.get('night_optimize_report') or '—',
        'optimize_at': _st_map.get('night_optimize_at') or '—',
    }

    return render_template('settings.html', users=users, mechanics=mechanics, sections=sections, groups=groups,
        responsible=responsible, responsible_list=responsible_list,
        responsible_access=responsible_access, machines=machines,
        faults_by_priority=faults_by_priority, faults_by_status=faults_by_status,
        top_machines_faults=top_machines_faults,
        sections_tree=SECTIONS_TREE, factory_sections=factory_sections, all_machines=all_machines,
        access_json=access_json, push_users=push_users,
        license_info=license_info, system_checks=system_checks,
        machine_fault_counts=_f_all)


@bp.route('/settings/run-optimize', methods=['POST'])
@login_required
@role_required('admin')
def settings_run_optimize():
    """Запустить ночную оптимизацию вручную и показать отчёт."""
    try:
        from night_optimize import run_night_optimize
        report = run_night_optimize(force=True)
        flash(_('Optimization report: {}').format(report or '—'), 'success')
    except Exception as e:
        flash(_('Optimization failed: {}').format(e), 'error')
    return redirect(url_for('settings.settings'))


@bp.route('/settings/backup', methods=['POST'])
@login_required
@role_required('admin')
def settings_backup():
    """Create database backup"""
    from app import backup_database
    path = backup_database(force=True)
    if path:
        flash(_('Backup created: {}').format(os.path.basename(path)), 'success')
    else:
        flash(_('Backup failed'), 'error')
    return redirect(url_for('settings.settings'))


@bp.route('/settings/push-remind/<int:user_id>', methods=['POST'])
@login_required
@role_required('admin')
def settings_push_remind(user_id):
    """Напомнить сотруднику включить уведомления на телефоне.

    Подписку создаёт браузер на устройстве — принудительно с сервера её не
    сделать. Поэтому шлём уведомление в программу: человек заходит с телефона,
    тикает по экрану, и автоподписка (base-app.js) сама оформит подписку.
    """
    from logs import create_notification
    u = User.query.get_or_404(user_id)
    create_notification(
        u.id,
        _('Turn on phone notifications'),
        _('Open the program on your phone and tap the screen once — '
          'notifications will be enabled automatically.'),
        'info',
        '/settings',
    )
    log_audit('push_remind', f'target_user_id={u.id} target={u.username}')
    flash(_('Reminder sent to {}').format(u.display_name or u.username), 'success')
    return redirect(url_for('settings.settings'))


@bp.route('/settings/user/<int:user_id>/access', methods=['POST'])
@login_required
@role_required('admin')
def settings_user_access(user_id):
    u = db.get_or_404(User, user_id)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Invalid JSON'}), 400
    if 'role' in data:
        u.role = data['role']
    if 'sections' in data:
        u.allowed_sections = []
        for key in data['sections']:
            db.session.add(UserSectionAccess(user_id=u.id, section_key=key))
    if 'is_active' in data:
        u.is_active_user = bool(data['is_active'])
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    u.invalidate_perm_cache()
    try:
        from security import invalidate_group_perm_cache
        invalidate_group_perm_cache(user_id)
    except Exception:
        pass
    log_audit('update', 'user_access', u.id, f'Updated access for {u.username}')
    return jsonify({'ok': True})


@bp.route('/settings/responsible-access', methods=['POST'])
@login_required
@role_required('admin')
def settings_responsible_access():
    """Save access rights for responsible persons (Verantwoordelijke)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({'error': 'No data'}), 400

    for resp_id_str, sections in data.items():
        if not str(resp_id_str).isdigit():
            continue
        resp_id = int(resp_id_str)
        person = db.session.get(Verantwoordelijke, resp_id)
        if not person:
            continue
        UserSectionAccess.query.filter(
            UserSectionAccess.user_id == 0,
            UserSectionAccess.section_key.like(f'resp_{resp_id}:%')
        ).delete(synchronize_session=False)
        for section_key in (sections or []):
            db.session.add(UserSectionAccess(
                user_id=0,
                section_key=f'resp_{resp_id}:{section_key}'
            ))
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    try:
        from security import invalidate_group_perm_cache
        invalidate_group_perm_cache()
    except Exception:
        pass
    log_audit('update', 'responsible_access', 0, f'Updated access for {len(data)} responsible persons')
    return jsonify({'ok': True})


@bp.route('/settings/section/<int:section_id>/update', methods=['POST'])
@login_required
@role_required('admin')
def settings_section_update(section_id):
    s = db.get_or_404(FactorySection, section_id)
    data = request.get_json(silent=True) or {}
    if 'name' in data:
        s.name = data['name']
    if 'color' in data:
        s.color = data['color']
    if 'floor_x' in data:
        s.floor_x = data['floor_x']
    if 'floor_y' in data:
        s.floor_y = data['floor_y']
    if 'width' in data:
        s.width = data['width']
    if 'height' in data:
        s.height = data['height']
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


@bp.route('/settings/machine/<int:machine_id>/move-section', methods=['POST'])
@login_required
@role_required('admin')
def settings_machine_move_section(machine_id):
    """Move machine to a different section"""
    m = db.get_or_404(Machine, machine_id)
    data = request.get_json(silent=True) or {}
    new_section_id = data.get('section_id')
    if new_section_id and str(new_section_id).isdigit():
        m.section_id = int(new_section_id)
    else:
        m.section_id = None
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    log_audit('move', 'machine', m.id, f'{m.name} → section {new_section_id}')
    return jsonify({'ok': True})


@bp.route('/settings/machine/<int:machine_id>/assign-user', methods=['POST'])
@login_required
@role_required('admin')
def settings_machine_assign_user(machine_id):
    """Assign machine to a user"""
    m = db.get_or_404(Machine, machine_id)
    data = request.get_json(silent=True) or {}
    user_id = data.get('user_id')
    action = data.get('action', 'add')
    uid = int(user_id) if user_id and str(user_id).isdigit() else None
    if action == 'add' and uid:
        u = db.session.get(User, uid)
        if u and m not in u.assigned_machines:
            u.assigned_machines.append(m)
    elif action == 'remove' and uid:
        u = db.session.get(User, uid)
        if u and m in u.assigned_machines:
            u.assigned_machines.remove(m)
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


@bp.route('/api/map/lines', methods=['GET'])
@login_required
@role_required('admin', 'director', 'technician')
def map_lines_list():
    lines = FloorMapLine.query.order_by(FloorMapLine.id).all()
    out = []
    for ln in lines:
        try:
            pts = json.loads(ln.points_json or '[]')
        except Exception:
            pts = []
        out.append({
            'id': ln.id, 'name': ln.name, 'description': ln.description or '',
            'color': ln.color, 'width': ln.width or 3,
            'label_x': ln.label_x, 'label_y': ln.label_y,
            'points': pts,
        })
    return jsonify(out)


@bp.route('/api/map/lines', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def map_line_save():
    data = request.get_json() or {}
    pts = data.get('points') or []
    if not pts or len(pts) < 2:
        return jsonify({'error': 'Need at least 2 points'}), 400
    try:
        width = int(data.get('width') or 3)
    except (TypeError, ValueError):
        width = 3
    width = max(1, min(width, 20))
    ln = FloorMapLine(
        name=(data.get('name') or 'Line')[:120],
        description=(data.get('description') or '')[:2000],
        color=data.get('color') or '#2980b9',
        width=width,
        points_json=json.dumps(pts),
        created_by=resolve_user_id(),
    )
    db.session.add(ln)
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True, 'id': ln.id})


@bp.route('/api/map/lines/<int:line_id>/meta', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def map_line_meta(line_id):
    """Update name/description/color/width/label position of a drawn line."""
    ln = FloorMapLine.query.get_or_404(line_id)
    data = request.get_json() or {}
    if 'name' in data:
        ln.name = (data.get('name') or 'Line')[:120]
    if 'description' in data:
        ln.description = (data.get('description') or '')[:2000]
    if 'color' in data and data.get('color'):
        ln.color = data['color'][:20]
    if 'width' in data:
        try:
            ln.width = max(1, min(int(data.get('width') or 3), 20))
        except (TypeError, ValueError):
            pass
    if 'label_x' in data or 'label_y' in data:
        try:
            if data.get('label_x') is None or data.get('label_y') is None:
                ln.label_x = None
                ln.label_y = None
            else:
                ln.label_x = float(data['label_x'])
                ln.label_y = float(data['label_y'])
        except (TypeError, ValueError):
            pass
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({
        'ok': True, 'id': ln.id, 'name': ln.name,
        'description': ln.description or '',
        'label_x': ln.label_x, 'label_y': ln.label_y,
    })


@bp.route('/api/map/lines/<int:line_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def map_line_delete(line_id):
    ln = FloorMapLine.query.get_or_404(line_id)
    db.session.delete(ln)
    if not safe_commit():
        return jsonify({'error': 'Delete failed'}), 500
    return jsonify({'ok': True})


@bp.route('/api/map/save-section', methods=['POST'])
@login_required
@role_required('admin')
def api_map_save_section():
    data = request.get_json()
    section_id = data.get('id')
    if section_id:
        s = FactorySection.query.get_or_404(section_id)
        s.name = data.get('name', s.name)
        s.description = data.get('description', s.description)
        s.section_type = data.get('section_type', s.section_type)
        s.color = data.get('color', s.color)
        s.floor_x = data.get('x', s.floor_x)
        s.floor_y = data.get('y', s.floor_y)
        s.width = data.get('w', s.width)
        s.height = data.get('h', s.height)
        resp_ids = data.get('responsible_ids', [])
        s.responsible_persons = [Verantwoordelijke.query.get(int(pid)) for pid in resp_ids if pid]
    else:
        s = FactorySection(
            name=data.get('name', 'New Section'),
            description=data.get('description', ''),
            section_type=data.get('section_type', 'workshop'),
            color=data.get('color', '#3498db'),
            floor_x=data.get('x', 10),
            floor_y=data.get('y', 10),
            width=data.get('w', 25),
            height=data.get('h', 25),
        )
        db.session.add(s)
        db.session.flush()
        resp_ids = data.get('responsible_ids', [])
        s.responsible_persons = [Verantwoordelijke.query.get(int(pid)) for pid in resp_ids if pid]
    # Линия-граница: привязываем к секции (визуал секции — линия, не рамка)
    line_id = data.get('line_id')
    if line_id:
        try:
            from models import FloorMapLine
            ln = db.session.get(FloorMapLine, int(line_id))
            if ln:
                ln.section_id = s.id
        except Exception:
            pass
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True, 'id': s.id})


@bp.route('/api/map/equipment-position', methods=['POST'])
@login_required
@role_required('admin', 'technician')
def api_map_equipment_position():
    """Перетаскивание маркера прочего оборудования (ворота и т.п.) на карте."""
    data = request.get_json() or {}
    from models import Equipment
    try:
        e = db.session.get(Equipment, int(data.get('id') or 0))
    except (TypeError, ValueError):
        e = None
    if not e:
        return jsonify({'error': 'Equipment not found'}), 404
    try:
        e.floor_x = float(data.get('x'))
        e.floor_y = float(data.get('y'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Bad coordinates'}), 400
    if 'section_id' in data:
        e.section_id = int(data['section_id']) if data.get('section_id') else None
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


@bp.route('/api/map/delete-section', methods=['POST'])
@login_required
@role_required('admin')
def api_map_delete_section():
    data = request.get_json()
    s = FactorySection.query.get_or_404(data['id'])
    for m in s.machines:
        m.section_id = None
    db.session.delete(s)
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


@bp.route('/api/map/save-machine-pos', methods=['POST'])
@login_required
@role_required('admin')
def api_map_save_machine_pos():
    data = request.get_json() or {}
    m = Machine.query.get_or_404(data.get('machine_id') or data.get('id'))
    # 0.0 — валидная координата, не «пусто»
    try:
        if data.get('floor_x') is not None:
            m.floor_x = float(data['floor_x'])
        elif data.get('x') is not None:
            m.floor_x = float(data['x'])
        if data.get('floor_y') is not None:
            m.floor_y = float(data['floor_y'])
        elif data.get('y') is not None:
            m.floor_y = float(data['y'])
        if data.get('marker_size') is not None:
            m.marker_size = max(12, min(int(float(data['marker_size'])), 200))
        if data.get('marker_shape') in ('circle', 'square', 'rectangle', 'hexagon', 'diamond'):
            m.marker_shape = data['marker_shape']
    except (TypeError, ValueError):
        return jsonify({'error': 'Bad coordinates'}), 400
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True, 'x': m.floor_x, 'y': m.floor_y, 'size': m.marker_size})


@bp.route('/api/map/assign-machine', methods=['POST'])
@login_required
@role_required('admin')
def api_map_assign_machine():
    data = request.get_json()
    m = Machine.query.get_or_404(data['machine_id'])
    m.section_id = data.get('section_id')
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True})


@bp.route('/api/map/all')
@login_required
def api_map_all():
    import json as _json
    from sqlalchemy.orm import joinedload, selectinload
    from models import FloorMapLine, Equipment, User
    from security import filter_machines_for_user, get_user_section_ids

    sec_ids = get_user_section_ids(current_user)

    lines_by_sec = {}
    all_lines = []
    for ln in FloorMapLine.query.all():
        try:
            pts = _json.loads(ln.points_json or '[]')
        except Exception:
            pts = []
        entry = {'id': ln.id, 'points': pts, 'label_x': ln.label_x, 'label_y': ln.label_y,
                 'color': ln.color, 'width': ln.width, 'name': ln.name,
                 'section_id': ln.section_id}
        all_lines.append(entry)
        if ln.section_id:
            lines_by_sec.setdefault(ln.section_id, []).append(entry)

    # Один запрос станков с учётом видимости пользователя (не грузим дважды!)
    visible_machines = filter_machines_for_user(Machine.query).all()
    machines_by_sec = {}
    machines_out = []
    for m in visible_machines:
        if m.section_id:
            machines_by_sec.setdefault(m.section_id, []).append({'id': m.id, 'name': m.name})
        machines_out.append({
            'id': m.id, 'name': m.name, 'status': m.status,
            'type': m.machine_type or '', 'serial': m.serial_number or '',
            'x': m.floor_x, 'y': m.floor_y, 'section_id': m.section_id,
            'marker_size': m.marker_size or 30,
        })

    mechs_by_sec = {}
    for u in User.query.options(selectinload(User.assigned_machines)).filter(User.role == 'technician', User.is_active_user == True).all():
        for m in (u.assigned_machines or []):
            if m.section_id:
                mechs_by_sec.setdefault(m.section_id, set()).add(u.display_name or u.username)

    is_priv = current_user.has_role('admin', 'director', 'technician')
    access_by_sec = {}
    users_by_id = {}
    if is_priv:
        for u in User.query.options(selectinload(User.visible_sections)).filter(User.is_active_user == True).all():
            users_by_id[u.id] = u
            for s in (u.visible_sections or []):
                access_by_sec.setdefault(s.id, []).append(u.display_name or u.username)

    equip_by_sec = {}
    equip_all = []
    eq_q = Equipment.query
    if sec_ids is not None:
        eq_q = eq_q.filter(Equipment.section_id.in_(list(sec_ids))) if sec_ids else eq_q.filter(False)
    for e in eq_q.all():
        item = {'id': e.id, 'name': e.name, 'type': e.equipment_type or '',
                'x': e.floor_x, 'y': e.floor_y, 'section_id': e.section_id}
        equip_all.append(item)
        if e.section_id:
            equip_by_sec.setdefault(e.section_id, []).append(item)

    sec_q = FactorySection.query.options(
        selectinload(FactorySection.responsible_persons),
        joinedload(FactorySection.responsible_user),
    )
    if sec_ids is not None:
        sec_q = sec_q.filter(FactorySection.id.in_(list(sec_ids))) if sec_ids else sec_q.filter(False)

    sections = []
    for s in sec_q.all():
        resp_users = []
        if s.responsible_user:
            resp_users.append(s.responsible_user.display_name or s.responsible_user.username)
        elif s.responsible_user_id and s.responsible_user_id in users_by_id:
            ru = users_by_id[s.responsible_user_id]
            resp_users.append(ru.display_name or ru.username)
        resp_persons = [p.naam for p in (s.responsible_persons or [])]
        resp_ids = [p.id for p in (s.responsible_persons or [])]
        ln_first = (lines_by_sec.get(s.id) or [{}])[0]
        sections.append({
            'id': s.id, 'name': s.name, 'description': s.description or '',
            'type': s.section_type, 'color': s.color,
            'x': s.floor_x, 'y': s.floor_y, 'w': s.width, 'h': s.height,
            'responsible_ids': resp_ids,
            'responsible': ', '.join(resp_persons) if resp_persons else None,
            'line_points': ln_first.get('points', []),
            'line_id': ln_first.get('id'),
            'label_x': ln_first.get('label_x'),
            'label_y': ln_first.get('label_y'),
            'machines': machines_by_sec.get(s.id, []),
            'mechanics': sorted(mechs_by_sec.get(s.id, [])),
            'resp_users': resp_users,
            'resp_person_names': resp_persons,
            'access_users': sorted(access_by_sec.get(s.id, [])),
            'equipment': equip_by_sec.get(s.id, []),
        })
    return jsonify({'sections': sections, 'machines': machines_out,
                    'lines': all_lines, 'equipment': equip_all})


# ============================================================
# SYSTEM: license info + GitHub updates
# ============================================================

@bp.route('/settings/check-updates', methods=['POST'])
@login_required
@role_required('admin')
def settings_check_updates():
    """Проверить обновления на GitHub (без изменения файлов)."""
    try:
        from github_update import check_updates
        info = check_updates()
        return jsonify(info)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)[:200]}), 500


@bp.route('/settings/run-update', methods=['POST'])
@login_required
@role_required('admin')
def settings_run_update():
    """Установить обновление кода с GitHub (данные не трогаются)."""
    try:
        from github_update import apply_update, restart_hint
        res = apply_update()
        res['restart_hint'] = restart_hint()
        log_audit('update', 'system', None, res.get('message', ''))
        return jsonify(res)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)[:200]}), 500


@bp.route('/settings/restart-app', methods=['POST'])
@login_required
@role_required('admin')
def settings_restart_app():
    """Перезапустить процесс приложения (run_server.py), чтобы подхватился новый код.

    location.reload() в браузере НЕ перезапускает Python — APP_VERSION остаётся
    старым в памяти, окно обновления зацикливается. Здесь — настоящий рестарт
    через os.execv (для локального run_server.py). На PA — подсказка touch wsgi.
    """
    import sys
    argv = [str(a or '') for a in sys.argv]
    is_local = any('run_server' in a for a in argv) or 'python' in (argv[0] or '').lower()
    # uWSGI / PA / frozen service / gunicorn — execv небезопасен
    if (not is_local or getattr(sys, 'frozen', False)
            or any('uwsgi' in a.lower() or 'gunicorn' in a.lower() for a in argv)
            or os.environ.get('SERVER_SOFTWARE', '').startswith('PythonAnywhere')):
        return jsonify({'ok': True, 'manual': True,
                        'hint': 'touch wsgi.py (PythonAnywhere) or restart run_server.py manually'})
    try:
        import threading, time
        def _do_restart():
            time.sleep(0.6)
            os.execv(sys.executable, [sys.executable] + sys.argv)
        threading.Thread(target=_do_restart, daemon=True).start()
        log_audit('restart', 'system', None, f'argv={argv[:3]}')
        return jsonify({'ok': True, 'manual': False, 'pid': os.getpid()})
    except Exception as e:
        return jsonify({'ok': True, 'manual': True,
                        'hint': f'restart run_server.py manually ({e})'})


@bp.route('/settings/logs')
@login_required
@role_required('admin')
def settings_logs_page():
    """Страница логов ошибок (видна сразу)."""
    return render_template('settings_logs.html', logs=_load_error_logs())


@bp.route('/api/settings/logs')
@login_required
@role_required('admin')
def api_settings_logs():
    return jsonify({'ok': True, 'logs': _load_error_logs()})


def _load_error_logs(limit=40):
    """Последние ошибки: SystemLog ERROR/WARNING + хвост logs/*.log."""
    from sqlalchemy.orm import joinedload
    rows = SystemLog.query.options(joinedload(SystemLog.user)).filter(
        SystemLog.level.in_(('ERROR', 'CRITICAL', 'WARNING', 'error', 'warn', 'warning'))
    ).order_by(SystemLog.id.desc()).limit(limit).all()
    logs = []
    for r in rows:
        logs.append({
            'when': r.created_at.strftime('%Y-%m-%d %H:%M:%S') if r.created_at else '',
            'level': r.level,
            'category': r.category or '',
            'message': (r.message or '')[:500],
            'source': r.source or '',
            'details': (r.details or '')[-1500:],
            'user': r.user.username if r.user else '',
        })
    file_tail = []
    try:
        from logs_util import read_log_tail, log_file_path
        app_tail = read_log_tail('app.log', 30)
        err_tail = read_log_tail('error.log', 30)
        errors_txt_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs', 'errors.log')
        if not os.path.exists(errors_txt_path):
            errors_txt_path = log_file_path('errors.log')
        if app_tail:
            file_tail.extend(['--- app.log ---'] + app_tail)
        if err_tail:
            file_tail.extend(['--- error.log ---'] + err_tail)
        if os.path.exists(errors_txt_path):
            with open(errors_txt_path, 'rb') as f:
                f.seek(0, os.SEEK_END)
                sz = f.tell()
                chunk = min(sz, 32768)
                f.seek(sz - chunk)
                elns = f.read().decode('utf-8', errors='ignore').splitlines()[-25:]
            if elns:
                file_tail.extend(['--- errors.log ---'] + elns)
    except Exception:
        pass
    return {'db': logs, 'file_tail': file_tail}

@bp.route('/settings/logs/file/<filename>')
@login_required
@role_required('admin')
def settings_logs_file(filename):
    from flask import send_file
    import os
    fn = os.path.basename(filename)
    if fn not in ('app.log', 'error.log'):
        return jsonify({'error': 'not allowed'}), 400
    from logs_util import log_file_path
    path = log_file_path(fn)
    if not os.path.exists(path):
        return jsonify({'error': 'not found'}), 404
    return send_file(path, as_attachment=True, download_name=fn)


@bp.route('/api/settings/user/<int:user_id>/object-access', methods=['GET'])
@login_required
@role_required('admin')
def api_user_object_access_get(user_id):
    u = User.query.get_or_404(user_id)
    return jsonify({
        'ok': True,
        'section_ids': [s.id for s in (getattr(u, 'visible_sections', None) or [])],
        'hidden_machine_ids': [m.id for m in (getattr(u, 'hidden_machines', None) or [])],
    })


@bp.route('/api/settings/user/<int:user_id>/object-access', methods=['POST'])
@login_required
@role_required('admin')
def api_user_object_access(user_id):
    from models import FactorySection, Machine
    u = User.query.get_or_404(user_id)
    data = request.get_json() or {}
    sec_ids = [int(x) for x in (data.get('section_ids') or []) if str(x).isdigit()]
    hid_ids = [int(x) for x in (data.get('hidden_machine_ids') or []) if str(x).isdigit()]
    u.visible_sections = FactorySection.query.filter(FactorySection.id.in_(sec_ids)).all() if sec_ids else []
    u.hidden_machines = Machine.query.filter(Machine.id.in_(hid_ids)).all() if hid_ids else []
    if not safe_commit():
        return jsonify({'ok': False, 'error': 'save failed'}), 500
    log_audit('update', 'user_access', u.id, f'object-access sections={sec_ids} hidden={hid_ids}')
    return jsonify({'ok': True})


@bp.route('/test-push', methods=['POST'])
@login_required
def test_push():
    """Отправить тестовое уведомление себе (проверка push на телефоне)."""
    if not current_user.has_role('admin', 'director'):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect('/settings')
    try:
        from logs import create_notifications
        from models import Notification
        before = Notification.query.filter_by(user_id=resolve_user_id()).count()
        create_notifications([{'user_id': current_user.id,
                               'title': 'Testmelding',
                               'message': 'Push notifications are working / Pushmeldingen werken',
                               'type': 'info', 'link': '/settings'}])
        after = Notification.query.filter_by(user_id=resolve_user_id()).count()
        if after > before:
            flash(_('Test notification sent') + ' (✓ ' + _('Notifications') + ')', 'success')
        else:
            flash(_('Save failed') + ': notification not created', 'error')
    except Exception as e:
        flash(_('Save failed') + ': %s' % e, 'error')
    return redirect('/settings')
