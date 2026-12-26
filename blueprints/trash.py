# -*- coding: utf-8 -*-
"""Prullenbak (Soft-delete корзина) для администратора: восстановление и окончательное удаление."""
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from flask_babel import gettext as _
from sqlalchemy.orm import joinedload

from models import (db, FaultReport, TechnicalWorkOrder, VoorraadItem, now_local)
from utils import role_required, safe_commit, log_audit

bp = Blueprint('trash', __name__, url_prefix='/trash')


def trash_count():
    """Количество объектов в корзине (для бейджа в меню админа)."""
    try:
        return (
            FaultReport.query.filter(FaultReport.is_deleted == True).count()
            + TechnicalWorkOrder.query.filter(TechnicalWorkOrder.is_deleted == True).count()
            + VoorraadItem.query.filter(VoorraadItem.is_deleted == True).count()
        )
    except Exception:
        return 0


@bp.route('/')
@login_required
@role_required('admin')
def trash_list():
    """Корзина администратора (Prullenbak): мягко удалённые заявки, TWO и позиции склада."""
    faults = (FaultReport.query
              .options(joinedload(FaultReport.machine), joinedload(FaultReport.deleter))
              .filter(FaultReport.is_deleted == True)
              .order_by(FaultReport.deleted_at.desc()).limit(200).all())
    twos = (TechnicalWorkOrder.query
            .options(joinedload(TechnicalWorkOrder.machine), joinedload(TechnicalWorkOrder.deleter))
            .filter(TechnicalWorkOrder.is_deleted == True)
            .order_by(TechnicalWorkOrder.deleted_at.desc()).limit(200).all())
    items = (VoorraadItem.query
             .options(joinedload(VoorraadItem.deleter))
             .filter(VoorraadItem.is_deleted == True)
             .order_by(VoorraadItem.deleted_at.desc()).limit(200).all())
    return render_template('trash.html', faults=faults, twos=twos, items=items)


@bp.route('/restore/<kind>/<int:obj_id>', methods=['POST'])
@login_required
@role_required('admin')
def trash_restore(kind, obj_id):
    if kind == 'fault':
        obj = db.get_or_404(FaultReport, obj_id)
        label = f'Storing #{obj.serial_no or obj.id}: {obj.title}'
    elif kind == 'two':
        obj = db.get_or_404(TechnicalWorkOrder, obj_id)
        label = f'TWO {obj.number}'
    elif kind == 'warehouse':
        obj = db.get_or_404(VoorraadItem, obj_id)
        label = f'Magazijn: {obj.naam}'
    else:
        flash(_('Unknown item type'), 'error')
        return redirect(url_for('trash.trash_list'))

    obj.is_deleted = False
    obj.deleted_at = None
    obj.deleted_by = None
    if not safe_commit():
        flash(_('Restore failed'), 'error')
        return redirect(url_for('trash.trash_list'))
    log_audit('restore', kind, obj_id, label)
    flash(f'↩ Hersteld: {label}', 'success')
    return redirect(url_for('trash.trash_list'))


@bp.route('/purge/<kind>/<int:obj_id>', methods=['POST'])
@login_required
@role_required('admin')
def trash_purge(kind, obj_id):
    """Окончательное удаление из корзины."""
    if kind == 'fault':
        obj = db.get_or_404(FaultReport, obj_id)
        label = f'Storing #{obj.serial_no or obj.id}: {obj.title}'
        from models import PurchaseRequest, Message, FaultPhoto, FaultVideo
        TechnicalWorkOrder.query.filter_by(fault_id=obj.id).update({'fault_id': None}, synchronize_session=False)
        PurchaseRequest.query.filter_by(fault_id=obj.id).update({'fault_id': None}, synchronize_session=False)
        Message.query.filter_by(fault_id=obj.id).update({'fault_id': None}, synchronize_session=False)
        FaultPhoto.query.filter_by(fault_id=obj.id).delete(synchronize_session=False)
        FaultVideo.query.filter_by(fault_id=obj.id).delete(synchronize_session=False)
        db.session.delete(obj)
    elif kind == 'two':
        obj = db.get_or_404(TechnicalWorkOrder, obj_id)
        label = f'TWO {obj.number}'
        db.session.delete(obj)
    elif kind == 'warehouse':
        obj = db.get_or_404(VoorraadItem, obj_id)
        label = f'Magazijn: {obj.naam}'
        from models import MachineConsumable, MachineSparePart, WarehouseReservation
        MachineConsumable.query.filter_by(warehouse_item_id=obj.id).delete(synchronize_session=False)
        MachineSparePart.query.filter_by(warehouse_item_id=obj.id).delete(synchronize_session=False)
        WarehouseReservation.query.filter_by(item_id=obj.id).delete(synchronize_session=False)
        if obj.mutaties:
            # Сохраняем историю движений, нельзя удалить жёстко — оставляем в корзине
            flash(_('Cannot permanently delete item with movement history'), 'warning')
            return redirect(url_for('trash.trash_list'))
        db.session.delete(obj)
    else:
        flash(_('Unknown item type'), 'error')
        return redirect(url_for('trash.trash_list'))

    if not safe_commit():
        flash(_('Delete failed'), 'error')
        return redirect(url_for('trash.trash_list'))
    log_audit('purge', kind, obj_id, label)
    flash(f'🗑 Definitief verwijderd: {label}', 'info')
    return redirect(url_for('trash.trash_list'))
