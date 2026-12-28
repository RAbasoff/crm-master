from datetime import datetime
from flask import request, redirect, url_for, flash, render_template, jsonify, current_app
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, FaultReport, FaultStatusHistory,
                    User, Contractor, FaultWorkSession, now_local)
from utils import (resolve_user_id, role_required, log_audit, add_work_report,
                   safe_commit, safe_int, safe_float, auto_deduct_parts_and_reorder)
from logs import create_notifications, mechanic_team_ids
from security import director_only

from . import bp
from . import _set_fault_status, _reporter_row, _notify_i18n_row, translate_status
from models import now_local


def _find_open_work_session(user_id):
    """Открытая (не завершённая) сессия работ пользователя — любая заявка."""
    return FaultWorkSession.query.filter_by(user_id=user_id, ended_at=None).first()


@bp.route('/<int:fault_id>/work-start', methods=['POST'])
@login_required
@role_required('technician', 'admin')
def fault_work_start(fault_id):
    """Начать работы по заявке. У механика может быть только одна открытая сессия."""
    f = FaultReport.query.get_or_404(fault_id)
    if f.status == 'closed':
        if request.is_json:
            return jsonify({'error': _('Fault is closed')}), 400
        flash(_('Fault is closed'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    existing = _find_open_work_session(current_user.id)
    if existing:
        if existing.fault_id == f.id:
            msg = _('Work already started on this fault')
        else:
            msg = _('Finish work on fault #{} before starting another').format(existing.fault_id)
        if request.is_json:
            return jsonify({
                'error': msg,
                'open_fault_id': existing.fault_id,
                'started_at': existing.started_at.isoformat() if existing.started_at else None,
            }), 409
        flash(msg, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    sess = FaultWorkSession(fault_id=f.id, user_id=resolve_user_id(), started_at=now_local())
    db.session.add(sess)
    if f.status in ('open', 'accepted'):
        f.status = 'in_progress'
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    log_audit('work_start', 'fault', f.id,
              f'{f.title} — {current_user.display_name or current_user.username}')
    add_work_report(f"{_('Work started')}: #{f.id} {f.title} ({current_user.display_name or current_user.username})")
    if request.is_json:
        return jsonify({
            'ok': True, 'session_id': sess.id,
            'started_at': sess.started_at.isoformat(),
        })
    flash(_('Work started'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/work-end', methods=['POST'])
@login_required
@role_required('technician', 'admin')
def fault_work_end(fault_id):
    """Окончить работы по заявке (снять таймер)."""
    f = FaultReport.query.get_or_404(fault_id)
    sess = FaultWorkSession.query.filter_by(
        fault_id=f.id, user_id=resolve_user_id(), ended_at=None
    ).first()
    if not sess:
        msg = _('No active work session on this fault')
        if request.is_json:
            return jsonify({'error': msg}), 404
        flash(msg, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    data = request.get_json() if request.is_json else request.form
    notes = (data.get('notes') or '').strip() if data else ''
    sess.ended_at = now_local()
    minutes = round(sess.elapsed_seconds / 60.0, 2)
    sess.duration_minutes = minutes
    if notes:
        sess.notes = notes[:2000]
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    log_audit('work_end', 'fault', f.id,
              f'{f.title} - {minutes} min ({current_user.display_name or current_user.username})')
    add_work_report(f"{_('Work finished')}: #{f.id} {f.title} ({minutes} {_('min')})")
    flash(_('Work finished') + f' — {minutes} ' + _('min'), 'success')
    if request.is_json:
        return jsonify({'ok': True, 'duration_minutes': minutes, 'session_id': sess.id})
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/accept', methods=['POST'])
@login_required
@role_required('technician', 'admin', 'director')
@director_only()
def fault_accept(fault_id):
    f = db.get_or_404(FaultReport, fault_id)
    _uid = resolve_user_id()
    _prev_tech = f.technician_id
    ok, err = _set_fault_status(f, 'accepted', current_user, reason='accepted')
    if not ok:
        flash(err, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    f.technician_id = _uid
    f.accepted_at = f.accepted_at or now_local()
    f.first_response_at = f.first_response_at or now_local()
    if _prev_tech and _uid and _prev_tech != _uid:
        try:
            _an = _reporter_row(f, 'assigned',
                                detail=current_user.display_name or current_user.username)
            if _an:
                create_notifications([_an])
        except Exception:
            pass
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    log_audit('accept', 'fault', f.id, f'{f.title} — {f.target_name}')
    flash(_('Fault report accepted'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/assign', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def fault_assign(fault_id):
    f = FaultReport.query.get_or_404(fault_id)
    tech_ids = request.form.getlist('technician_ids')
    contractor_id = request.form.get('contractor_id', '')
    if not tech_ids and not contractor_id:
        flash(_('Select at least one technician or contractor'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    f.assigned_technicians = []
    names = []
    if tech_ids:
        assigned_techs = []
        for tid in tech_ids:
            tid_i = safe_int(tid)
            if not tid_i:
                continue
            tech = db.session.get(User, tid_i)
            if tech and tech.role == 'technician':
                assigned_techs.append(tech)
                names.append(tech.display_name or tech.username)
        if assigned_techs:
            for tech in assigned_techs:
                f.assigned_technicians.append(tech)
            f.technician_id = assigned_techs[0].id
            lead_id = safe_int(request.form.get('lead_technician_id') or request.values.get('lead_technician_id'))
            if lead_id and any(t.id == lead_id for t in assigned_techs):
                f.lead_technician_id = lead_id
            else:
                f.lead_technician_id = assigned_techs[0].id
    cid_i = safe_int(contractor_id)
    if cid_i:
        f.contractor_id = cid_i
        c = db.session.get(Contractor, cid_i)
        if c:
            names.append(f"🏢 {c.company_name}")
    _was_accepted = (f.status == 'accepted')
    if f.status in ('open', 'new'):
        _set_fault_status(f, 'accepted', current_user, reason='assigned')
    elif f.status not in ('closed', 'rejected'):
        f.status = 'accepted'
    f.accepted_at = f.accepted_at or now_local()
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))

    _a_rows = [_notify_i18n_row(tech.id, 'Fault assigned to you',
        lambda _f: f"{_f('Admin assigned fault to you')}: {f.title} ({_f('Machine')}: {f.target_name})",
        url_for('faults.fault_detail', fault_id=f.id)) for tech in f.assigned_technicians
        if tech.id != f.reporter_id]
    # Заявителю — строго из 5: ПРОЧТЕНА (один раз) и НАЗНАЧЕН МЕХАНИК (с именами)
    try:
        if not _was_accepted:
            _ar = _reporter_row(f, 'accepted')
            if _ar:
                _a_rows.append(_ar)
        _as = _reporter_row(f, 'assigned', detail=', '.join(names))
        if _as:
            _a_rows.append(_as)
    except Exception:
        pass
    create_notifications(_a_rows)
    log_audit('assign', 'fault', f.id, f'{f.title} → {", ".join(names)}')
    flash(_('Fault assigned to') + ' ' + (', '.join(names)), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/resolve', methods=['POST'])
@login_required
@role_required('technician', 'admin', 'director')
@director_only()
def fault_resolve(fault_id):
    """RESOLVED — механик после ремонта (закрыть может только начальство)."""
    f = FaultReport.query.get_or_404(fault_id)
    ok, err = _set_fault_status(f, 'resolved', current_user, reason='resolved by mechanic')
    if not ok:
        flash(err, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    log_audit('resolve', 'fault', f.id, f'{f.title} — {f.target_name}')
    # Уведомить админов: заявка ждёт закрытия (директору идёт «РЕШЕНО» из _set_fault_status)
    _h_rows = [{'user_id': head.id, 'title': 'Fault resolved — awaiting close',
                'message': f"#{f.serial_no or f.id} {f.title} — {_('Resolved by')} {current_user.display_name or current_user.username}. {_('Please verify and close')}.",
                'type': 'info',
                'link': url_for('faults.fault_detail', fault_id=f.id)}
               for head in User.query.filter(User.role == 'admin', User.is_active_user == True).all()
               if head.id != current_user.id and head.id != f.reporter_id]
    create_notifications(_h_rows)
    flash(_('Fault report resolved') + '. ' + _('Awaiting close by head'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/status', methods=['POST'])
@login_required
@role_required('technician', 'admin', 'director')
@director_only()
def fault_status_change(fault_id):
    f = db.get_or_404(FaultReport, fault_id)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Invalid JSON'}), 400
    new_status = data.get('status')
    reason = data.get('reason', '')
    pause_reason = data.get('pause_reason', '')
    pause_comment = data.get('pause_comment', '')
    pause_until = data.get('pause_until') or None
    if pause_until:
        try:
            pause_until = datetime.strptime(pause_until, '%Y-%m-%d').date()
        except ValueError:
            pause_until = None

    old_status = f.status
    ok, err = _set_fault_status(
        f, new_status, current_user, reason=reason,
        pause_reason=pause_reason, pause_comment=pause_comment,
        pause_until=pause_until,
    )
    if not ok:
        return jsonify({'error': err}), 400
    if new_status == 'closed':
        try:
            for wr in (f.work_report or []):
                if not wr.parts_deducted and wr.parts_used and wr.parts_used.strip() not in ('', '[]'):
                    res = auto_deduct_parts_and_reorder(
                        wr.parts_used, machine_id=f.machine_id, fault_id=f.id,
                        requester_id=resolve_user_id(), source='from_fault',
                        ref_label=f'Storing #{f.serial_no or f.id} / Rapport #{wr.id}',
                        auto_reorder=True, commit=False,
                    )
                    if res['deducted']:
                        wr.parts_deducted = True
            for two in (f.work_orders or []):
                if not two.parts_deducted and two.parts_used and two.parts_used.strip().startswith('['):
                    res = auto_deduct_parts_and_reorder(
                        two.parts_used, machine_id=f.machine_id, fault_id=f.id,
                        requester_id=resolve_user_id(), source='from_two',
                        ref_label=f'Storing #{f.serial_no or f.id} / {two.number}',
                        auto_reorder=True, commit=False,
                    )
                    if res['deducted']:
                        two.parts_deducted = True
        except Exception:
            pass
    # Подтверждённое время ремонта (с валидацией >= 0 и конечности)
    wh_raw = data.get('work_hours')
    if wh_raw not in (None, ''):
        try:
            import math
            wh_v = float(str(wh_raw).replace(',', '.'))
            if math.isfinite(wh_v) and wh_v >= 0:
                f.work_hours = wh_v
        except ValueError:
            pass
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    log_audit('status_change', 'fault', f.id, f'{old_status} → {new_status}')
    add_work_report(f"#{f.serial_no or f.id} {f.title}: {translate_status(old_status)} → {translate_status(new_status)}")
    return jsonify({'ok': True, 'old': old_status, 'new': new_status})


@bp.route('/<int:fault_id>/close', methods=['POST'])
@login_required
@role_required('admin', 'director')
def fault_close(fault_id):
    """Закрыть заявку — только админ / начальник ТС / главный механик."""
    f = db.get_or_404(FaultReport, fault_id)
    data = (request.get_json(silent=True) or {}) if request.is_json else request.form
    has_report = data.get('has_report', '')
    has_parts = data.get('has_parts', '')
    close_notes = data.get('close_notes', '')
    if has_report == 'no':
        if request.is_json:
            return jsonify({'error': _('Work report is required to close this fault')}), 400
        flash(_('Work report is required to close this fault'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    if f.status == 'closed':
        if request.is_json:
            return jsonify({'error': _('Fault is closed')}), 400
        flash(_('Fault is closed'), 'info')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    # Причина поломки при закрытии заявки (справочник FaultReason)
    from models import FaultReason, VoorraadItem
    _rid = safe_int(data.get('reason_id'))
    if _rid and db.session.get(FaultReason, _rid):
        f.reason_id = _rid
    _rnote = (data.get('reason_note') or '').strip()[:200]
    if _rnote:
        f.reason_note = _rnote
    # Сквозное списание неиспользованных запчастей со склада при закрытии заявки
    auto_req_names = []
    parts_deducted_cnt = 0
    try:
        close_parts_raw = (data.get('parts_used') or '').strip()
        sources_to_deduct = []
        if close_parts_raw and close_parts_raw != '[]':
            sources_to_deduct.append(('from_fault', f'Storing #{f.serial_no or f.id} (sluiten)', close_parts_raw))
        for wr in (f.work_report or []):
            if not wr.parts_deducted and wr.parts_used and wr.parts_used.strip() not in ('', '[]'):
                sources_to_deduct.append(('from_fault', f'Storing #{f.serial_no or f.id} / Rapport #{wr.id}', wr.parts_used))
                wr.parts_deducted = True
        for two in (f.work_orders or []):
            if not two.parts_deducted and two.parts_used and two.parts_used.strip().startswith('['):
                sources_to_deduct.append(('from_two', f'Storing #{f.serial_no or f.id} / {two.number}', two.parts_used))
                two.parts_deducted = True
        for src, lbl, praw in sources_to_deduct:
            res = auto_deduct_parts_and_reorder(
                praw,
                machine_id=f.machine_id,
                fault_id=f.id,
                requester_id=resolve_user_id(),
                source=src,
                ref_label=lbl,
                auto_reorder=True,
                commit=False,
            )
            parts_deducted_cnt += len(res['deducted'])
            auto_req_names.extend(a['part_name'] for a in res['auto_requests'])
            for d in res['deducted']:
                wi = db.session.get(VoorraadItem, d['part_id'])
                if wi and wi.prijs:
                    f.parts_cost = float(f.parts_cost or 0) + float(wi.prijs) * float(d['qty'] or 0)
    except Exception as _de:
        print('fault_close parts deduct:', _de)
    ok, err = _set_fault_status(f, 'closed', current_user,
                                reason=close_notes or 'closed by head')
    if not ok:
        if request.is_json:
            return jsonify({'error': err}), 400
        flash(err, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    # Email отключён (2026-12-06)
    # Заявка закрыта — связанные TWO тоже закрываем
    try:
        from blueprints.two import close_linked_twos
        close_linked_twos(f.id)
        safe_commit()
    except Exception as _te:
        print('two close on fault-close', _te)
    log_audit('close', 'fault', f.id, close_notes)
    add_work_report(f"#{f.serial_no or f.id} {f.title} — {_('Closed')}. {close_notes}")
    if auto_req_names:
        flash(f"🛒 Automatische bestelaanvraag aangemaakt (lage voorraad): {', '.join(auto_req_names)}", 'warning')
    elif parts_deducted_cnt:
        flash(f"📦 {parts_deducted_cnt} onderdeel(en) afgeschreven van magazijn.", 'info')
    flash(_('Fault report closed'), 'success')
    if request.is_json:
        return jsonify({'ok': True, 'auto_requests': auto_req_names})
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/request-part', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def fault_request_part(fault_id):
    """Создать заявку поставщику (PurchaseRequest) прямо из карточки поломки."""
    from models import PurchaseRequest, VoorraadItem
    f = db.get_or_404(FaultReport, fault_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    item_id = safe_int((data or {}).get('warehouse_item_id'))
    part_name = ((data or {}).get('part_name') or '').strip()
    part_catalog = ((data or {}).get('part_catalog') or '').strip()
    unit = ((data or {}).get('unit') or 'st').strip()[:20]
    qty = safe_float((data or {}).get('quantity'), 1) or 1
    urgency = ((data or {}).get('urgency') or ('critical' if f.priority == 'critical' else 'normal')).strip()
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
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    uid = resolve_user_id()
    if uid is None:
        adm = User.query.filter_by(role='admin', is_active_user=True).first()
        uid = adm.id if adm else 1
    machine_serial = (
        (f.machine.serial_number or '') if f.machine
        else ((f.equipment.serial_number or f.equipment.inventory_number or '') if f.equipment else '')
    )
    pr = PurchaseRequest(
        fault_id=f.id,
        machine_id=f.machine_id,
        warehouse_item_id=wi.id if wi else None,
        requester_id=uid,
        machine_serial=machine_serial,
        fault_number=f'#{f.serial_no or f.id}',
        fault_description=f.title or '',
        part_name=part_name[:200],
        part_catalog=part_catalog[:100],
        quantity=max(0.1, float(qty)),
        unit=unit,
        urgency=urgency if urgency in ('low', 'normal', 'high', 'critical') else 'normal',
        reason=reason or f'Aangevraagd bij storing #{f.serial_no or f.id}: {f.title}',
        source='from_fault',
        status='pending',
    )
    db.session.add(pr)
    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    log_audit('create', 'purchase_request', pr.id, f'{pr.part_name} x{pr.quantity} vanuit storing #{f.serial_no or f.id}')
    # Уведомляем админов и директоров
    try:
        admins = User.query.filter(User.role.in_(('admin', 'director')), User.is_active_user == True).all()
        create_notifications([{
            'user_id': a.id,
            'title': 'Nieuwe bestelaanvraag vanuit storing',
            'message': f'#{f.serial_no or f.id} ({f.target_name}): {pr.part_name} x{pr.quantity} {pr.unit}',
            'type': 'warning',
            'link': url_for('purchase.purchase_request_detail', request_id=pr.id),
        } for a in admins])
    except Exception:
        pass
    if request.is_json:
        return jsonify({'ok': True, 'id': pr.id})
    flash(_('Purchase request created'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))


@bp.route('/<int:fault_id>/reopen', methods=['POST'])
@login_required
@role_required('admin', 'director')
def fault_reopen(fault_id):
    """Переоткрыть заявку — только админ / главный механик / начальник ТС. Причина обязательна."""
    f = FaultReport.query.get_or_404(fault_id)
    data = request.get_json() if request.is_json else request.form
    reason = (data.get('reason') or '').strip()
    reopen_date = data.get('reopen_date', now_local().strftime('%Y-%m-%d'))
    if not reason:
        msg = _('Reason is required to reopen a fault')
        if request.is_json:
            return jsonify({'error': msg}), 400
        flash(msg, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    old_status = f.status
    ok, err = _set_fault_status(
        f, 'reopened', current_user,
        reason=f'{reopen_date}: {reason}',
    )
    if not ok:
        if request.is_json:
            return jsonify({'error': err}), 400
        flash(err, 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    if not safe_commit():
        if request.is_json:
            return jsonify({'error': 'Save failed'}), 500
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('faults.fault_detail', fault_id=f.id))
    log_audit('reopen', 'fault', f.id, f'{old_status} → reopened: {reason} ({reopen_date})')
    add_work_report(f"#{f.serial_no or f.id} {f.title} — {_('Reopened')}. {_('Reason')}: {reason}")
    # Обязательное оповещение ВСЕМ механикам (включая работавшего по заявке):
    # заявка снова открыта + причина
    try:
        link = url_for('faults.fault_detail', fault_id=f.id)
        mech_ids = set(mechanic_team_ids(exclude=current_user.id))
        if getattr(f, 'technician_id', None):
            mech_ids.add(f.technician_id)
        for t in (f.assigned_technicians or []):
            if getattr(t, 'id', None):
                mech_ids.add(t.id)
        mech_ids.discard(current_user.id)
        rows = [_notify_i18n_row(
            uid, 'Fault reopened',
            lambda _f: f"{_f('Fault reopened')}: {f.title} — {_f('Reason')}: {reason}",
            link) for uid in sorted(mech_ids)]
        create_notifications(rows)
    except Exception as _ne:
        print('reopen notify', _ne)
    if request.is_json:
        return jsonify({'ok': True})
    flash(_('Fault reopened'), 'success')
    return redirect(url_for('faults.fault_detail', fault_id=f.id))
