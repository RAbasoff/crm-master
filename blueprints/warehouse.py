"""
Warehouse blueprint — inventory, groups, movements, prices, import, labels, reports
"""
import os, csv, io
from datetime import datetime, timedelta
from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify, send_file, current_app
from flask_login import login_required, current_user
from flask_babel import gettext as _

from models import (db, VoorraadItem, VoorraadMutatie, WarehouseGroup, WarehouseReservation,
                    SupplierPrice, Machine, Contractor, PlanImportBatch, PurchaseRequest, User, now_local)
from utils import resolve_user_id
from utils import (role_required, log_audit, sanitize_like, safe_commit, safe_int,
                   safe_float, safe_date, adjust_stock, set_stock, not_deleted)
from security import director_only, is_mechanic
from blueprints.warehouse_helpers import (
    TYPE_LABELS_NL, LOCATIE_MARKERS_NL, LABEL_SIZES_LOCATIE_NL, LABEL_SIZES_ITEM_NL,
    LOCATIE_COLOR_PRESETS, clean_locatie, clean_field, item_qr_code, locatie_qr_code,
    item_type_info, scope_warehouse_query, scope_factory_query, can_edit_warehouse,
    generate_qr_b64, generate_barcode_b64, get_oktopus_group_id, serialize_item,
    load_locatie_meta, save_locatie_meta, resolve_locatie_style,
    is_mt_location, normalize_mt_locatie, ensure_mt_prefix,
    factory_group_ids, is_factory_item,
)

bp = Blueprint('warehouse', __name__, url_prefix='/warehouse')


# ── ВИДИМОСТЬ СКЛАДОВ: СТРОГОЕ РАЗДЕЛЕНИЕ MT И СКЛАДА ПЛАНЕРА ─────
#
# Правило владельца (2026-11-29 и уточнение 2026-12-27):
#   1) Magazijn Techniek (MT) — склад владельца и техслужбы:
#        - ВСЕ хранения/локации начинаются с MT (напр. MT-03-1, MT-01-03-RXL).
#        - Товары склада планировщика (Magazijn CM, Inkomende frigo, локации A-01/F-01/B-04)
#          и позиции без MT в склад MT НЕ попадают и НЕ смешиваются!
#   2) Magazijn Planning (factory) — склад планировщика (Lukas):
#        - Magazijn CM и Inkomende frigo со своей маркировкой (A-01, F-01, Grondstof…).
#        - Полностью отделён от MT.

FACTORY_ONLY_ROLES = ('planner',)


def _factory_group_ids():
    return factory_group_ids()


def _is_factory_only_user():
    return (not current_user.has_role('admin', 'director', 'technician')
            and current_user.has_role(*FACTORY_ONLY_ROLES))


def _filter_items(q):
    """Ограничить выборку складами фабрики, если их видит планировщик (Lukas)."""
    return scope_warehouse_query(q, domain='all')


def _filter_groups(q):
    """Ограничить группы складами фабрики только для планировщика (Lukas). Все остальные видят ВСЕ группы!"""
    if _is_factory_only_user():
        return q.filter(WarehouseGroup.kind == 'factory')
    return q


def _all_visible_groups():
    q = WarehouseGroup.query.order_by(WarehouseGroup.name)
    if _is_factory_only_user():
        return q.filter(WarehouseGroup.kind == 'factory').all()
    oktopus_gid = _get_logistiek_warehouse_group_id()
    if oktopus_gid:
        return q.filter(WarehouseGroup.id == oktopus_gid).all()
    return q.all()


# ── GROUPS ──────────────────────────────────────────────────

@bp.route('/groups')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_groups():
    groups = _all_visible_groups()
    for g in groups:
        g.is_factory = ((g.kind or '').strip().lower() == 'factory')
    manufacturers = [m[0] for m in db.session.query(Machine.manufacturer).distinct().all() if m[0]]
    return render_template('warehouse_groups.html', groups=groups, manufacturers=manufacturers)


@bp.route('/groups/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def warehouse_group_new():
    if request.method == 'POST':
        g = WarehouseGroup(
            name=request.form['name'],
            manufacturer=request.form.get('manufacturer', ''),
            description=request.form.get('description', '')
        )
        db.session.add(g)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_group_new'))
        flash(_('Group created'), 'success')
        return redirect(url_for('warehouse.warehouse_groups'))
    manufacturers = [m[0] for m in db.session.query(Machine.manufacturer).distinct().all() if m[0]]
    return render_template('warehouse_group_form.html', group=None, manufacturers=manufacturers)


@bp.route('/groups/<int:group_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
def warehouse_group_edit(group_id):
    g = WarehouseGroup.query.get_or_404(group_id)
    if request.method == 'POST':
        g.name = request.form['name']
        g.manufacturer = request.form.get('manufacturer', '')
        g.description = request.form.get('description', '')
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_group_edit', group_id=group_id))
        flash(_('Group updated'), 'success')
        return redirect(url_for('warehouse.warehouse_groups'))
    manufacturers = [m[0] for m in db.session.query(Machine.manufacturer).distinct().all() if m[0]]
    return render_template('warehouse_group_form.html', group=g, manufacturers=manufacturers)


@bp.route('/groups/<int:group_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def warehouse_group_delete(group_id):
    g = WarehouseGroup.query.get_or_404(group_id)
    for item in g.items:
        item.group_id = None
    db.session.delete(g)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_groups'))
    flash(_('Group deleted'), 'success')
    return redirect(url_for('warehouse.warehouse_groups'))


@bp.route('/groups/auto-create', methods=['POST'])
@login_required
@role_required('admin')
def warehouse_groups_auto():
    created = 0
    manufacturers = [m[0] for m in db.session.query(Machine.manufacturer).distinct().all() if m[0]]
    for mfg in manufacturers:
        existing = WarehouseGroup.query.filter_by(manufacturer=mfg).first()
        if not existing:
            g = WarehouseGroup(name=mfg, manufacturer=mfg, description=f'Auto-created from manufacturer: {mfg}')
            db.session.add(g)
            created += 1
    contractors = Contractor.query.filter(Contractor.company_name.isnot(None), Contractor.company_name != '').all()
    for c in contractors:
        existing = WarehouseGroup.query.filter_by(name=c.company_name).first()
        if not existing:
            g = WarehouseGroup(name=c.company_name, manufacturer=c.company_name, description=f'Contractor: {c.company_name} - {c.service_type or ""}')
            db.session.add(g)
            created += 1
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_groups'))
    flash(_('{} groups created').format(created), 'success')
    return redirect(url_for('warehouse.warehouse_groups'))


# ── CATEGORIES (VoorraadItem.categorie) ─────────────────────
# Правило 2026-12-10: категорию можно переименовать целиком и
# переносить товары между категориями без открытия карточки.

def _category_counts():
    """[(categorie, count)] — ВСЕ непустые категории без скрытий."""
    from sqlalchemy import func
    rows = (db.session.query(VoorraadItem.categorie, func.count(VoorraadItem.id))
            .filter(not_deleted(VoorraadItem), VoorraadItem.categorie.isnot(None), VoorraadItem.categorie != '')
            .group_by(VoorraadItem.categorie)
            .order_by(VoorraadItem.categorie)
            .all())
    return rows


@bp.route('/categories')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_categories():
    cats = _category_counts()
    items_no_cat = _filter_items(VoorraadItem.query).filter(
        (VoorraadItem.categorie.is_(None)) | (VoorraadItem.categorie == '')
    ).count()
    return render_template('warehouse_categories.html', cats=cats,
                           items_no_cat=items_no_cat, all_cats=[c for c, _ in cats])


@bp.route('/categories/rename', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_category_rename():
    old = (request.form.get('old') or '').strip()
    new = (request.form.get('new') or '').strip()
    if not old or not new:
        flash(_('Invalid category name'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    if old == new:
        flash(_('Category updated'), 'success')
        return redirect(url_for('warehouse.warehouse_categories'))
    n = (VoorraadItem.query.filter_by(categorie=old)
         .update({'categorie': new}, synchronize_session=False))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    log_audit('warehouse_category_rename', 'category', None,
              details=f'{old} -> {new} ({n} items)')
    flash(_('Category updated') + f': {old} → {new} ({n})', 'success')
    return redirect(url_for('warehouse.warehouse_categories'))


@bp.route('/categories/merge', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_category_merge():
    source = (request.form.get('source') or '').strip()
    target = (request.form.get('target') or '').strip()
    if not source or not target or source == target:
        flash(_('Invalid category name'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    n = (VoorraadItem.query.filter_by(categorie=source)
         .update({'categorie': target}, synchronize_session=False))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    log_audit('warehouse_category_merge', 'category', None,
              details=f'{source} -> {target} ({n} items)')
    flash(_('Items moved') + f': {source} → {target} ({n})', 'success')
    return redirect(url_for('warehouse.warehouse_categories'))


@bp.route('/categories/delete', methods=['POST'])
@login_required
@role_required('admin')
def warehouse_category_delete():
    name = (request.form.get('name') or '').strip()
    if not name:
        flash(_('Invalid category name'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    n = (VoorraadItem.query.filter_by(categorie=name)
         .update({'categorie': ''}, synchronize_session=False))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_categories'))
    log_audit('warehouse_category_delete', 'category', None,
              details=f'{name} ({n} items cleared)')
    flash(_('Category deleted') + f': {name} ({n})', 'success')
    return redirect(url_for('warehouse.warehouse_categories'))


@bp.route('/<int:item_id>/category', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_item_category(item_id):
    """Перенос одной позиции в другую категорию (или очистка)."""
    item = VoorraadItem.query.get_or_404(item_id)
    new_cat = (request.form.get('categorie') or '').strip()
    old = item.categorie or ''
    item.categorie = new_cat
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    log_audit('warehouse_item_category', 'warehouse_item', item.id,
              details=f'{item.naam}: {old!r} -> {new_cat!r}')
    flash(_('Category updated') + f': {item.naam} → {new_cat or "—"}', 'success')
    return redirect(url_for('warehouse.warehouse_list'))


@bp.route('/categories/bulk-move', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def warehouse_category_bulk_move():
    """Перенос выбранных позиций в одну категорию."""
    ids_raw = (request.form.get('ids') or '').strip()
    cat = (request.form.get('categorie') or '').strip()
    ids = []
    for part in ids_raw.split(','):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    if not ids:
        flash(_('Select items first'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    n = (VoorraadItem.query.filter(VoorraadItem.id.in_(ids))
         .update({'categorie': cat}, synchronize_session=False))
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    log_audit('warehouse_category_bulk_move', 'warehouse_item', None,
              details=f'{n} items -> {cat!r}')
    flash(_('Items moved') + f': {n} → {cat or "—"}', 'success')
    return redirect(url_for('warehouse.warehouse_list'))


# ── ITEMS ───────────────────────────────────────────────────

def _addr_sort_key(a):
    """Натуральная сортировка адресов: MT-4-2-10 после MT-4-2-6."""
    import re as _re
    return [int(x) if x.isdigit() else x.lower() for x in _re.split(r'(\d+)', a)]


def _scoped_items_query(domain='all', mt_only=False):
    """Non-deleted warehouse items (ALL visible by default, strictly scoped only for planner/Oktopus)."""
    q = scope_warehouse_query(VoorraadItem.query, domain=domain, mt_only=mt_only)
    logistiek_group_id = _get_logistiek_warehouse_group_id()
    if logistiek_group_id and not current_user.has_role('admin', 'director'):
        return q.filter(VoorraadItem.group_id == logistiek_group_id)
    return q


def _enrich_item(item):
    """Attach clean display metadata onto item attributes (read-only view helpers)."""
    accent, bg, type_label = item_type_info(item)
    item.accent_color = accent
    item.accent_bg = bg
    item.type_label = type_label
    item.clean_loc = clean_locatie(item.locatie)
    item.is_mt = is_mt_location(item.clean_loc)
    item.is_factory = is_factory_item(item)
    item.clean_spn = clean_field(item.supplier_part_number)
    item.clean_sn = clean_field(item.serial_number)
    item.clean_bc = clean_field(item.barcode)
    item.qr_code = item_qr_code(item)
    item.low_stock = bool((item.minimum or 0) > 0 and float(item.hoeveelheid or 0) <= float(item.minimum or 0))
    return item


def _all_clean_locations(scoped=True, mt_only=False):
    q = _scoped_items_query(mt_only=mt_only) if scoped else scope_warehouse_query(VoorraadItem.query, domain='all', mt_only=mt_only)
    raw_locs = [r[0] for r in q.with_entities(VoorraadItem.locatie).distinct().all()]
    uniq = {}
    is_oktopus_only = bool(_get_logistiek_warehouse_group_id() and not current_user.has_role('admin', 'director'))
    for r in raw_locs:
        cl = clean_locatie(r)
        if not cl:
            continue
        if mt_only and not is_oktopus_only and not is_mt_location(cl):
            continue
        if cl.lower() not in uniq:
            uniq[cl.lower()] = cl
    # MT locations first, then other technical, then factory
    flocs = {clean_locatie(r[0]).lower() for r in scope_factory_query(VoorraadItem.query).with_entities(VoorraadItem.locatie).all() if clean_locatie(r[0])}
    return sorted(uniq.values(), key=lambda a: (0 if is_mt_location(a) else (2 if a.lower() in flocs else 1), _addr_sort_key(a)))


def _all_clean_categories():
    raw = [r[0] for r in _scoped_items_query().with_entities(VoorraadItem.categorie).distinct().all()]
    return sorted({clean_field(c) for c in raw if clean_field(c)}, key=lambda s: s.lower())


def _get_logistiek_warehouse_group_id():
    """If current user belongs to Logistiek group, return the Oktopus warehouse group ID."""
    try:
        if current_user.has_role('admin', 'director'):
            return None
        person = getattr(current_user, '_person', None) or getattr(current_user, 'person', None)
        if person and getattr(person, 'resp_group', None) and person.resp_group.name == 'Logistiek - Oktopus':
            wg = WarehouseGroup.query.filter_by(name='Logistiek - Oktopus').first()
            return wg.id if wg else None
    except Exception:
        pass
    return None


def _get_scoped_item_or_404(item_id):
    item = (scope_warehouse_query(
        VoorraadItem.query.options(
            __import__('sqlalchemy.orm', fromlist=['joinedload']).joinedload(VoorraadItem.group),
            __import__('sqlalchemy.orm', fromlist=['joinedload']).joinedload(VoorraadItem.contractor),
        ), domain='all').filter(VoorraadItem.id == item_id).first())
    from flask import abort
    if not item:
        abort(404)
    logistiek_group_id = _get_logistiek_warehouse_group_id()
    if logistiek_group_id and not current_user.has_role('admin', 'director') and item.group_id != logistiek_group_id:
        abort(403)
    return item


@bp.route('/planner-voorraad')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_planner_stock():
    """Afgescheiden magazijn van de planning (Magazijn CM / Inkomende frigo) — volledig los van Magazijn Techniek (MT)."""
    from security import is_head_of_ts
    from flask import abort
    if not (current_user.has_role('admin') or is_head_of_ts(current_user)):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('index'))
    from sqlalchemy.orm import joinedload
    items = (scope_factory_query(
        VoorraadItem.query.options(joinedload(VoorraadItem.group)))
        .order_by(VoorraadItem.naam).all())
    items.sort(key=lambda x: (x.group.name.lower() if x.group else '', (x.naam or '').lower()))
    enriched = [_enrich_item(i) for i in items]
    groups = (WarehouseGroup.query.filter(WarehouseGroup.id.in_(factory_group_ids() or [-1]))
              .order_by(WarehouseGroup.name).all())
    f_group = safe_int(request.args.get('group'))
    q_text = (request.args.get('q') or '').strip().lower()
    if f_group:
        enriched = [i for i in enriched if i.group_id == f_group]
    if q_text:
        enriched = [i for i in enriched if q_text in (i.naam or '').lower()
                     or q_text in (i.clean_loc or '').lower()
                     or q_text in (i.clean_spn or '').lower()
                     or q_text in (i.categorie or '').lower()]
    return render_template(
        'warehouse_planner_stock.html',
        items=enriched,
        groups=groups,
        f_group=f_group,
        q_text=request.args.get('q') or '',
    )


@bp.route('/locations')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_locations():
    """Overzicht van alle fysieke locaties / bakken met inhoud en directe QR-knoppen."""
    from sqlalchemy.orm import joinedload
    items = (_scoped_items_query()
             .options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
             .order_by(VoorraadItem.naam).all())
    is_oktopus_only = bool(_get_logistiek_warehouse_group_id() and not current_user.has_role('admin', 'director'))
    fids = set(factory_group_ids())
    by_loc = {}
    for it in items:
        loc = clean_locatie(it.locatie)
        if not loc:
            continue
        key = loc.lower()
        if key not in by_loc:
            by_loc[key] = {'locatie': loc, 'items': [], 'total_qty': 0.0, 'low_count': 0, 'categories': set(), 'is_factory': False}
        _enrich_item(it)
        by_loc[key]['items'].append(it)
        if it.group_id in fids or is_factory_item(it, fids):
            by_loc[key]['is_factory'] = True
        by_loc[key]['total_qty'] += float(it.hoeveelheid or 0)
        if it.low_stock:
            by_loc[key]['low_count'] += 1
        if it.categorie:
            by_loc[key]['categories'].add(it.categorie.strip())

    meta_map = load_locatie_meta()
    locations = []
    for entry in sorted(by_loc.values(), key=lambda e: (0 if is_mt_location(e['locatie']) or is_oktopus_only else (2 if e['is_factory'] else 1), _addr_sort_key(e['locatie']))):
        loc_str = entry['locatie']
        style = resolve_locatie_style(loc_str, meta_map=meta_map)
        if entry['is_factory']:
            style['marker_badge'] = '🏭 Planning-magazijn'
            style['accent_color'] = '#d97706'
        elif not is_oktopus_only and not is_mt_location(loc_str):
            style['marker_badge'] = '⚠ Geen MT-locatie'
            style['accent_color'] = '#d97706'
        search_parts = [loc_str, style['marker_badge'], style['subtitle']] + sorted(entry['categories'])
        for it in entry['items']:
            search_parts.append(it.naam or '')
            search_parts.append(it.clean_spn or '')
            search_parts.append(it.clean_sn or '')
            search_parts.append(it.categorie or '')
        locations.append({
            'locatie': loc_str,
            'is_mt': is_mt_location(loc_str),
            'is_factory': entry['is_factory'],
            'style': style,
            'item_list': entry['items'],
            'item_count': len(entry['items']),
            'total_qty': entry['total_qty'],
            'low_count': entry['low_count'],
            'categories': sorted(entry['categories']),
            'search_blob': ' '.join(search_parts).lower(),
            'qr_b64': generate_qr_b64(locatie_qr_code(loc_str), box_size=5, border=1),
            'qr_code': locatie_qr_code(loc_str),
        })
    no_loc_count = sum(1 for it in items if not clean_locatie(it.locatie))
    return render_template(
        'warehouse_locations.html',
        locations=locations,
        total_boxes=len(locations),
        total_items=sum(l['item_count'] for l in locations),
        no_loc_count=no_loc_count,
        can_edit=can_edit_warehouse(),
        loc_markers=LOCATIE_MARKERS_NL,
        label_sizes_locatie=LABEL_SIZES_LOCATIE_NL,
        color_presets=LOCATIE_COLOR_PRESETS,
    )


@bp.route('/locatie/<path:locatie>')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_location_detail(locatie):
    """Inhoud van één specifieke bak / kast / locatie."""
    from sqlalchemy.orm import joinedload
    target = clean_locatie(locatie)
    from flask import abort
    if not target:
        abort(404)
    items = (_scoped_items_query()
             .options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
             .order_by(VoorraadItem.naam).all())
    matched = []
    canonical = target
    any_factory = False
    for it in items:
        cl = clean_locatie(it.locatie)
        if target and cl.lower() == target.lower():
            _enrich_item(it)
            matched.append(it)
            canonical = cl
            if it.is_factory:
                any_factory = True
    if not matched:
        abort(404)
    matched.sort(key=lambda x: (x.naam or '').lower())
    total_qty = sum(float(i.hoeveelheid or 0) for i in matched)
    low_count = sum(1 for i in matched if i.low_stock)
    qr_b64 = generate_qr_b64(locatie_qr_code(canonical), box_size=6, border=2) if canonical else ''
    style = resolve_locatie_style(canonical) if canonical else None
    if style and any_factory:
        style['marker_badge'] = '🏭 Planning-magazijn'
        style['accent_color'] = '#d97706'
    elif style and not is_mt_location(canonical) and not (_get_logistiek_warehouse_group_id() and not current_user.has_role('admin', 'director')):
        style['marker_badge'] = '⚠ Geen MT-locatie'
        style['accent_color'] = '#d97706'
    return render_template(
        'warehouse_location_detail.html',
        locatie=canonical,
        style=style,
        items=matched,
        item_count=len(matched),
        total_qty=total_qty,
        low_count=low_count,
        qr_b64=qr_b64,
        qr_code=locatie_qr_code(canonical) if canonical else '',
        can_edit=can_edit_warehouse(),
        is_mechanic=is_mechanic(current_user),
    )


@bp.route('/qr-codes')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_qr():
    """Print QR labels for physical warehouse locations / boxes / cabinets (bakken, kasten, rekken) in multiple sizes."""
    from sqlalchemy.orm import joinedload
    items = (_scoped_items_query()
             .options(joinedload(VoorraadItem.group))
             .order_by(VoorraadItem.naam).all())
    is_oktopus_only = bool(_get_logistiek_warehouse_group_id() and not current_user.has_role('admin', 'director'))
    per_addr = {}
    total_qty_addr = {}
    canonical_addr = {}
    for i in items:
        a = clean_locatie(i.locatie)
        if not a:
            continue
        k = a.lower()
        if k not in canonical_addr:
            canonical_addr[k] = a
            per_addr[k] = 0
            total_qty_addr[k] = 0.0
        per_addr[k] += 1
        total_qty_addr[k] += float(i.hoeveelheid or 0)

    loc_param = clean_locatie(request.args.get('locatie') or '')
    locs_param = (request.args.get('locations') or '').strip()
    custom_param = (request.args.get('custom') or '').strip()
    mt_prefix = request.args.get('mt_prefix', '1') != '0'

    raw_size = (request.args.get('size') or '').strip().lower()
    size_aliases = {'compact': 'klein', 'normal': 'standaard', 'groot': 'groot'}
    size_mode = size_aliases.get(raw_size, raw_size) if raw_size else ''
    if size_mode not in LABEL_SIZES_LOCATIE_NL:
        size_mode = ''

    marker_kind = (request.args.get('kind') or '').strip().lower()
    custom_label = clean_field(request.args.get('custom_label') or '')
    subtitle = clean_field(request.args.get('subtitle') or '')
    color_key = (request.args.get('color') or '').strip().lower()
    save_meta = request.args.get('save_meta') == '1'
    copies = max(1, min(20, safe_int(request.args.get('copies'), 1)))
    show_count = request.args.get('show_count', '1') != '0'

    def _fmt_addr(val):
        cl = clean_locatie(val)
        if not cl:
            return ''
        if mt_prefix and not is_oktopus_only:
            return ensure_mt_prefix(cl)
        return cl

    selected_addrs = []
    if loc_param:
        fa = _fmt_addr(loc_param)
        if fa:
            selected_addrs.append(fa)
    if locs_param:
        for part in locs_param.split(','):
            fa = _fmt_addr(part)
            if fa:
                selected_addrs.append(fa)
    if custom_param:
        for part in custom_param.replace('\n', ',').split(','):
            fa = _fmt_addr(part)
            if fa:
                selected_addrs.append(fa)

    if selected_addrs:
        seen = {}
        final_addrs = []
        for a in selected_addrs:
            k = a.lower()
            if k not in seen:
                seen[k] = canonical_addr.get(k, a)
                final_addrs.append(seen[k])
        final_addrs.sort(key=_addr_sort_key)
    else:
        final_addrs = sorted(canonical_addr.values(), key=_addr_sort_key)

    if not size_mode:
        if len(final_addrs) == 1:
            st0 = resolve_locatie_style(final_addrs[0])
            s0 = st0.get('saved_size', 'standaard')
            size_mode = s0 if s0 in LABEL_SIZES_LOCATIE_NL else 'standaard'
        else:
            size_mode = 'standaard'

    if save_meta and can_edit_warehouse() and (selected_addrs or len(final_addrs) == 1):
        for a in final_addrs:
            save_locatie_meta(
                a,
                kind=marker_kind or 'auto',
                custom_label=custom_label,
                subtitle=subtitle,
                color=color_key or 'auto',
                size=size_mode,
            )

    meta_map = load_locatie_meta()
    size_spec = LABEL_SIZES_LOCATIE_NL[size_mode]
    qr_sz = size_spec['qr_sz']

    labels = []
    for a in final_addrs:
        k = a.lower()
        cnt = per_addr.get(k, 0)
        tqty = total_qty_addr.get(k, 0.0)
        style = resolve_locatie_style(
            a,
            meta_map=meta_map,
            override_kind=marker_kind if marker_kind and marker_kind != '' else None,
            override_custom=custom_label if custom_label else None,
            override_subtitle=subtitle if subtitle else None,
            override_color=color_key if color_key and color_key != '' else None,
        )
        qr_b64 = generate_qr_b64(locatie_qr_code(a), box_size=qr_sz, border=2)
        for _ in range(copies):
            labels.append({
                'addr': a,
                'img': qr_b64,
                'qr_code': locatie_qr_code(a),
                'item_count': cnt,
                'total_qty': tqty,
                'is_empty': cnt == 0,
                'style': style,
            })

    all_existing = sorted(canonical_addr.values(), key=_addr_sort_key)
    first_style = labels[0]['style'] if labels else None
    eff_kind = marker_kind or (first_style['raw_kind'] if first_style else 'auto')
    eff_custom = custom_label or (first_style['custom_label'] if first_style else '')
    eff_subtitle = subtitle or (first_style['subtitle'] if first_style else '')
    eff_color = color_key or (first_style['color_key'] if first_style else 'auto')

    return render_template(
        'warehouse_qr.html',
        labels=labels,
        all_locations=all_existing,
        size_mode=size_mode,
        size_spec=size_spec,
        size_specs=LABEL_SIZES_LOCATIE_NL,
        loc_markers=LOCATIE_MARKERS_NL,
        color_presets=LOCATIE_COLOR_PRESETS,
        copies=copies,
        show_count=show_count,
        loc_param=loc_param,
        custom_param=custom_param,
        mt_prefix=mt_prefix,
        kind_param=eff_kind,
        custom_label_param=eff_custom,
        subtitle_param=eff_subtitle,
        color_param=eff_color,
        can_edit=can_edit_warehouse(),
    )


@bp.route('/')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_list():
    from sqlalchemy.orm import joinedload
    page = request.args.get('page', 1, type=int)
    cat = (request.args.get('categorie') or '').strip()
    group_id = (request.args.get('group') or '').strip()
    locatie_filter = clean_locatie(request.args.get('locatie') or '')
    q_text = (request.args.get('q') or '').strip()
    scope_f = (request.args.get('scope') or 'all').strip().lower()
    if scope_f not in ('all', 'technical', 'factory'):
        scope_f = 'all'
    mt_only = request.args.get('mt_only') == '1'

    base_q = _scoped_items_query(domain='all').options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
    all_items = base_q.all()
    fids = set(factory_group_ids())
    total_all_count = len(all_items)
    total_factory_count = sum(1 for it in all_items if is_factory_item(it, fids))
    total_tech_count = total_all_count - total_factory_count
    mt_tech_count = sum(1 for it in all_items if is_mt_location(it.locatie))

    eff_domain = 'technical' if mt_only else scope_f
    q = _scoped_items_query(domain=eff_domain, mt_only=mt_only).options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))

    logistiek_group_id = _get_logistiek_warehouse_group_id()
    if logistiek_group_id and not current_user.has_role('admin', 'director'):
        group_id = str(logistiek_group_id)

    gid_i = safe_int(group_id)
    if cat:
        q = q.filter(VoorraadItem.categorie == cat)
    if gid_i:
        q = q.filter(VoorraadItem.group_id == gid_i)
    else:
        if logistiek_group_id and current_user.has_role('admin', 'director'):
            q = q.filter((VoorraadItem.group_id != logistiek_group_id) | (VoorraadItem.group_id.is_(None)))

    if locatie_filter:
        target_loc = locatie_filter.lower()
        matched_ids = [
            r[0] for r in q.with_entities(VoorraadItem.id, VoorraadItem.locatie).all()
            if clean_locatie(r[1]).lower() == target_loc
        ]
        q = q.filter(VoorraadItem.id.in_(matched_ids or [-1]))

    if q_text:
        like = f'%{sanitize_like(q_text)}%'
        conds = [
            VoorraadItem.naam.ilike(like, escape='\\'),
            VoorraadItem.supplier_part_number.ilike(like, escape='\\'),
            VoorraadItem.serial_number.ilike(like, escape='\\'),
            VoorraadItem.barcode.ilike(like, escape='\\'),
            VoorraadItem.locatie.ilike(like, escape='\\'),
            VoorraadItem.categorie.ilike(like, escape='\\'),
            VoorraadItem.description.ilike(like, escape='\\'),
        ]
        import re as _re
        mw = _re.match(r'^[Ww](\d+)$', q_text)
        if mw:
            conds.append(VoorraadItem.id == int(mw.group(1)))
        q = q.filter(db.or_(*conds))

    per_page = 200 if (locatie_filter or mt_only or scope_f != 'all') else 25
    pagination = q.order_by(VoorraadItem.naam).paginate(page=page, per_page=per_page, error_out=False)
    items = [_enrich_item(i) for i in pagination.items]

    locations = _all_clean_locations(scoped=True, mt_only=False)
    cats = _all_clean_categories()
    groups = _all_visible_groups()
    for g in groups:
        g.is_factory = ((g.kind or '').strip().lower() == 'factory')
    laag = [i for i in items if i.low_stock]

    location_info = None
    if locatie_filter:
        all_in_loc = [
            it for it in _scoped_items_query().with_entities(VoorraadItem.hoeveelheid).add_columns(VoorraadItem.locatie).all()
            if clean_locatie(it[1]).lower() == locatie_filter.lower()
        ]
        location_info = {
            'locatie': locatie_filter,
            'is_mt': is_mt_location(locatie_filter),
            'item_count': len(all_in_loc),
            'total_qty': sum(float(r[0] or 0) for r in all_in_loc),
        }

    oktopus_items = []
    oktopus_low = []
    if logistiek_group_id and current_user.has_role('admin', 'director'):
        oktopus_items = [
            _enrich_item(i) for i in (
                VoorraadItem.query
                .options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
                .filter(not_deleted(VoorraadItem))
                .filter_by(group_id=logistiek_group_id).order_by(VoorraadItem.naam).limit(200).all()
            )
        ]
        oktopus_low = [i for i in oktopus_items if i.low_stock]

    new_qr_item = None
    new_qr_id = safe_int(request.args.get('new_qr'))
    if new_qr_id:
        new_qr_item = scope_warehouse_query(
            VoorraadItem.query.options(joinedload(VoorraadItem.group)),
            domain='all'
        ).filter(VoorraadItem.id == new_qr_id).first()
        if new_qr_item:
            _enrich_item(new_qr_item)

    return render_template(
        'warehouse.html',
        items=items, categories=cats, category_filter=cat,
        groups=groups, group_filter=gid_i, low_stock=laag, pagination=pagination,
        oktopus_items=oktopus_items, oktopus_low=oktopus_low, logistiek_group_id=logistiek_group_id,
        locations=locations, locatie_filter=locatie_filter, location_info=location_info,
        q_text=q_text, new_qr_item=new_qr_item,
        scope_f=scope_f, mt_only=mt_only,
        total_all_count=total_all_count, total_tech_count=total_tech_count,
        total_factory_count=total_factory_count, mt_tech_count=mt_tech_count,
        can_edit=can_edit_warehouse(),
        is_mechanic=is_mechanic(current_user),
    )


@bp.route('/<int:item_id>')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_item_detail(item_id):
    """Artikelpas — duidelijke kaart met alle gegevens, QR, locatie, inhoud van dezelfde bak en mutaties."""
    from sqlalchemy.orm import joinedload
    item = _get_scoped_item_or_404(item_id)
    _enrich_item(item)

    movements = (VoorraadMutatie.query
                 .options(joinedload(VoorraadMutatie.user), joinedload(VoorraadMutatie.opdracht))
                 .filter_by(item_id=item.id)
                 .order_by(VoorraadMutatie.aangemaakt.desc())
                 .limit(25).all())
    reservations = (WarehouseReservation.query
                    .options(joinedload(WarehouseReservation.user))
                    .filter_by(item_id=item.id)
                    .order_by(WarehouseReservation.reserved_at.desc()).all())
    reserved_qty = sum(float(r.quantity or 0) for r in reservations)
    available_qty = max(0.0, float(item.hoeveelheid or 0) - reserved_qty)

    same_location_items = []
    if item.clean_loc:
        target = item.clean_loc.lower()
        candidates = (_scoped_items_query()
                      .options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
                      .order_by(VoorraadItem.naam).all())
        for c in candidates:
            if c.id != item.id and clean_locatie(c.locatie).lower() == target:
                same_location_items.append(_enrich_item(c))

    qr_b64 = generate_qr_b64(item.qr_code, box_size=6, border=2)
    barcode_b64 = generate_barcode_b64(item.clean_bc or item.clean_spn or item.qr_code)
    created_flag = request.args.get('created') == '1'

    return render_template(
        'warehouse_item_detail.html',
        item=item,
        movements=movements,
        reservations=reservations,
        reserved_qty=reserved_qty,
        available_qty=available_qty,
        same_location_items=same_location_items,
        qr_b64=qr_b64,
        barcode_b64=barcode_b64,
        can_edit=can_edit_warehouse(),
        is_mechanic=is_mechanic(current_user),
        created_flag=created_flag,
    )


@bp.route('/api/box-items')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_api_box_items():
    """Live preview of items already stored in a given technical location (for form hints)."""
    loc = clean_locatie(request.args.get('locatie') or '')
    exclude_id = safe_int(request.args.get('exclude_id'))
    if not loc:
        return jsonify({'locatie': loc, 'items': []})
    target = loc.lower()
    rows = (_scoped_items_query().order_by(VoorraadItem.naam).all())
    found = []
    for it in rows:
        if exclude_id and it.id == exclude_id:
            continue
        if clean_locatie(it.locatie).lower() == target:
            found.append(serialize_item(it, show_price=False))
    return jsonify({'locatie': loc, 'items': found})


@bp.route('/new', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def warehouse_new():
    logistiek_wh_id = _get_logistiek_warehouse_group_id()
    if request.method == 'POST':
        raw_group = request.form.get('group_id', '')
        group_id = None
        contractor_id = None
        if raw_group.startswith('g_'):
            gid = safe_int(raw_group[2:])
            if gid and gid not in factory_group_ids():
                group_id = gid
        elif raw_group.startswith('c_'):
            contractor_id = safe_int(raw_group[2:])
        if logistiek_wh_id and not current_user.has_role('admin', 'director'):
            group_id = logistiek_wh_id
            contractor_id = None

        raw_loc = clean_locatie(request.form.get('locatie', ''))
        if logistiek_wh_id and not current_user.has_role('admin', 'director'):
            loc_val = raw_loc
        else:
            loc_val = normalize_mt_locatie(raw_loc)
            # Auto-prefix MT- if user typed a non-factory location without MT, or warn if non-MT
            if loc_val and not is_mt_location(loc_val):
                low_l = loc_val.lower()
                if low_l not in ('a-01', 'a-02', 'a-03', 'b-04', 'b-05', 'f-01', 'f-02'):
                    loc_val = ensure_mt_prefix(loc_val)

        d_last = safe_date(request.form.get('last_replacement'))
        d_next = safe_date(request.form.get('next_replacement'))
        spn_val = clean_field(request.form.get('supplier_part_number', '')) or None
        sn_val = clean_field(request.form.get('serial_number', '')) or None
        bc_val = clean_field(request.form.get('barcode', '')) or None
        i = VoorraadItem(
            naam=(request.form.get('naam') or '').strip(),
            description=(request.form.get('description') or '').strip(),
            categorie=clean_field(request.form.get('categorie', '')),
            group_id=group_id,
            contractor_id=contractor_id,
            supplier_part_number=spn_val,
            serial_number=sn_val,
            barcode=bc_val,
            eenheid=(request.form.get('eenheid') or 'st').strip() or 'st',
            hoeveelheid=safe_float(request.form.get('hoeveelheid'), 0),
            minimum=safe_float(request.form.get('minimum'), 0),
            prijs=safe_float(request.form.get('prijs'), 0),
            locatie=loc_val,
            consumable_type=(request.form.get('consumable_type') or '').strip(),
            consumable_subtype=(request.form.get('consumable_subtype') or '').strip(),
            volume=(request.form.get('volume') or '').strip(),
            compatible_machines=(request.form.get('compatible_machines') or '').strip(),
            replacement_interval=(request.form.get('replacement_interval') or '').strip(),
            last_replacement=d_last.date() if d_last else None,
            next_replacement=d_next.date() if d_next else None,
        )
        db.session.add(i)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_new'))
        log_audit('warehouse_create', 'warehouse_item', i.id, f'{i.naam} ({loc_val})')
        flash('Artikel toegevoegd: ' + i.naam, 'success')
        return redirect(url_for('warehouse.warehouse_item_detail', item_id=i.id, created=1))
    groups = _all_visible_groups()
    contractors = Contractor.query.order_by(Contractor.company_name).all()
    prefill_barcode = (request.args.get('barcode') or '').strip()
    raw_pre = clean_locatie(request.args.get('locatie') or '')
    if raw_pre:
        prefill_locatie = normalize_mt_locatie(raw_pre) if (is_mt_location(raw_pre) or (logistiek_wh_id and not current_user.has_role('admin', 'director'))) else raw_pre
    else:
        prefill_locatie = '' if (logistiek_wh_id and not current_user.has_role('admin', 'director')) else 'MT-'
    return render_template(
        'warehouse_form.html',
        item=None,
        form_data=None,
        groups=groups,
        contractors=contractors,
        prefill_barcode=prefill_barcode,
        prefill_locatie=prefill_locatie,
        locations=_all_clean_locations(scoped=True, mt_only=False),
        categories=_all_clean_categories(),
        type_labels_nl=TYPE_LABELS_NL,
    )


@bp.route('/<int:item_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def warehouse_edit(item_id):
    item = _get_scoped_item_or_404(item_id)
    from utils import acquire_lock, release_lock
    logistiek_wh_id = _get_logistiek_warehouse_group_id()
    if request.method == 'POST':
        raw_loc = clean_locatie(request.form.get('locatie', ''))
        loc_val = raw_loc if (logistiek_wh_id and not current_user.has_role('admin', 'director')) else normalize_mt_locatie(raw_loc)
        uid_lock = resolve_user_id()
        ok, lock_info = acquire_lock('warehouse', item_id, uid_lock, current_user.username)
        if not ok:
            flash(_('Record is being edited by %(user)s. Try again later.', user=lock_info.get('user_name', '?')), 'error')
            return redirect(url_for('warehouse.warehouse_list'))
        item.naam = (request.form.get('naam') or item.naam).strip() or item.naam
        item.description = (request.form.get('description') or '').strip()
        item.categorie = clean_field(request.form.get('categorie', ''))
        raw_group = request.form.get('group_id', '')
        if raw_group.startswith('g_'):
            gid = safe_int(raw_group[2:])
            if gid and gid not in factory_group_ids():
                item.group_id = gid
            item.contractor_id = None
        elif raw_group.startswith('c_'):
            item.group_id = None
            item.contractor_id = safe_int(raw_group[2:])
        else:
            item.group_id = None
            item.contractor_id = None
        item.supplier_part_number = clean_field(request.form.get('supplier_part_number', '')) or None
        item.serial_number = clean_field(request.form.get('serial_number', '')) or None
        item.barcode = clean_field(request.form.get('barcode', '')) or None
        item.eenheid = (request.form.get('eenheid') or 'st').strip() or 'st'
        item.hoeveelheid = safe_float(request.form.get('hoeveelheid'), 0)
        item.minimum = safe_float(request.form.get('minimum'), 0)
        item.prijs = safe_float(request.form.get('prijs'), 0)
        item.locatie = loc_val
        item.consumable_type = (request.form.get('consumable_type') or '').strip()
        item.consumable_subtype = (request.form.get('consumable_subtype') or '').strip()
        item.volume = (request.form.get('volume') or '').strip()
        item.compatible_machines = (request.form.get('compatible_machines') or '').strip()
        item.replacement_interval = (request.form.get('replacement_interval') or '').strip()
        d = safe_date(request.form.get('last_replacement'))
        item.last_replacement = d.date() if d else None
        d = safe_date(request.form.get('next_replacement'))
        item.next_replacement = d.date() if d else None
        release_lock('warehouse', item_id, current_user.id, commit=False)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_edit', item_id=item_id))
        auto_pr = _maybe_auto_reorder_item(item, user_id=uid_lock)
        if auto_pr:
            safe_commit()
            flash(f"🛒 Automatische bestelaanvraag aangemaakt voor {item.naam} (voorraad ≤ minimum)", 'warning')
        flash('Artikel opgeslagen', 'success')
        return redirect(url_for('warehouse.warehouse_item_detail', item_id=item.id))
    ok, lock_info = acquire_lock('warehouse', item_id, current_user.id, current_user.username)
    if not ok:
        flash(_('⚠️ This record is being edited by %(user)s (since %(time)s). You cannot edit it now.', user=lock_info.get('user_name', '?'), time=lock_info.get('locked_at', '?')), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    groups = _all_visible_groups()
    contractors = Contractor.query.order_by(Contractor.company_name).all()
    return render_template(
        'warehouse_form.html',
        item=item,
        form_data=None,
        groups=groups,
        contractors=contractors,
        prefill_barcode='',
        prefill_locatie='',
        locations=_all_clean_locations(scoped=True, mt_only=False),
        categories=_all_clean_categories(),
        type_labels_nl=TYPE_LABELS_NL,
    )


@bp.route('/duplicates')
@login_required
@role_required('admin')
def warehouse_duplicates():
    from sqlalchemy import func
    fids = factory_group_ids()
    base = scope_warehouse_query(VoorraadItem.query, domain='all')
    def _no_fac(q):
        return q.filter(db.or_(VoorraadItem.group_id.is_(None), ~VoorraadItem.group_id.in_(fids))) if fids else q
    dupes_name = (_no_fac(db.session.query(func.lower(VoorraadItem.naam).label('name'), func.count().label('cnt')))
                  .filter(not_deleted(VoorraadItem))
                  .group_by(func.lower(VoorraadItem.naam)).having(func.count() > 1).all())
    dupe_groups = []
    for name, cnt in dupes_name:
        items = base.filter(func.lower(VoorraadItem.naam) == name).order_by(VoorraadItem.id).all()
        dupe_groups.append({'name': name, 'count': cnt, 'item_list': items})
    dupes_spn = (_no_fac(db.session.query(VoorraadItem.supplier_part_number.label('spn'), func.count().label('cnt')))
                 .filter(not_deleted(VoorraadItem), VoorraadItem.supplier_part_number.isnot(None), VoorraadItem.supplier_part_number != '')
                 .group_by(VoorraadItem.supplier_part_number).having(func.count() > 1).all())
    spn_groups = []
    for spn, cnt in dupes_spn:
        items = base.filter_by(supplier_part_number=spn).order_by(VoorraadItem.id).all()
        spn_groups.append({'spn': spn, 'count': cnt, 'item_list': items})
    return render_template('warehouse_duplicates.html', dupe_groups=dupe_groups, spn_groups=spn_groups)


def _maybe_auto_reorder_item(item, user_id=None):
    """Создать черновик PurchaseRequest (source='auto_low_stock'), если остаток <= minimum и нет свежего дубля."""
    if not item or is_factory_item(item) or not item.minimum or float(item.minimum or 0) <= 0:
        return None
    cur = float(item.hoeveelheid or 0)
    mn = float(item.minimum or 0)
    if cur > mn:
        return None
    cutoff = now_local() - timedelta(days=7)
    dup = PurchaseRequest.query.filter(
        PurchaseRequest.warehouse_item_id == item.id,
        PurchaseRequest.status.in_(('pending', 'approved')),
        PurchaseRequest.created_at >= cutoff,
    ).first()
    if dup:
        return None
    uid = user_id if user_id is not None else resolve_user_id()
    if uid is None:
        adm = User.query.filter_by(role='admin', is_active_user=True).first()
        uid = adm.id if adm else None
    if uid is None:
        return None
    order_qty = max(1.0, round((mn * 2.0) - cur, 2))
    urg = 'critical' if cur <= 0 else 'high'
    pr = PurchaseRequest(
        warehouse_item_id=item.id,
        requester_id=uid,
        part_name=(item.naam or 'Onderdeel')[:200],
        part_catalog=(item.supplier_part_number or '')[:100],
        quantity=order_qty,
        unit=item.eenheid or 'st',
        urgency=urg,
        reason=f'Automatische bestelaanvraag (lage voorraad): resterend {cur:g} {item.eenheid or ""}, minimum {mn:g}.',
        source='auto_low_stock',
        status='pending',
    )
    db.session.add(pr)
    db.session.flush()
    return pr


@bp.route('/auto-reorder', methods=['POST'])
@login_required
@role_required('admin', 'director')
def warehouse_auto_reorder():
    """Пакетно создать черновики заявок поставщику по всем позициям ниже минимального остатка."""
    uid = resolve_user_id()
    q = _scoped_items_query().filter(VoorraadItem.minimum > 0, VoorraadItem.hoeveelheid <= VoorraadItem.minimum)
    low_items = q.order_by(VoorraadItem.naam).all()
    created = []
    for it in low_items:
        pr = _maybe_auto_reorder_item(it, user_id=uid)
        if pr:
            created.append(it.naam)
    if created:
        if not safe_commit():
            flash(_('Save failed'), 'error')
        else:
            log_audit('auto_reorder', 'warehouse', None, f'{len(created)} aanvragen aangemaakt: {", ".join(created[:10])}')
            flash(f"🛒 {len(created)} automatische bestelaanvraag/aanvragen aangemaakt: {', '.join(created[:5])}" + ('…' if len(created) > 5 else ''), 'success')
    else:
        flash(_('No new low-stock purchase requests needed (all already requested or stock OK)'), 'info')
    nxt = (request.form.get('next') or '').strip()
    if nxt.startswith('/'):
        return redirect(nxt)
    return redirect(url_for('warehouse.warehouse_list'))


@bp.route('/<int:item_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def warehouse_delete(item_id):
    item = _get_scoped_item_or_404(item_id)
    name = item.naam
    if request.args.get('hard') != '1' and request.form.get('hard') != '1':
        item.is_deleted = True
        item.deleted_at = now_local()
        item.deleted_by = resolve_user_id()
        if not safe_commit():
            flash(_('Delete failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_edit', item_id=item_id))
        log_audit('soft_delete', 'warehouse_item', item_id, name)
        flash('Artikel verplaatst naar prullenbak: ' + name, 'info')
        return redirect(url_for('warehouse.warehouse_list'))
    if item.mutaties:
        flash(_('Cannot delete item with movement history. Deactivate instead.'), 'error')
        return redirect(url_for('warehouse.warehouse_edit', item_id=item.id))
    # Чистим связи (consumables/spare parts) перед удалением — колонки NOT NULL, поэтому .delete()!
    try:
        from models import MachineConsumable, MachineSparePart, WarehouseReservation
        MachineConsumable.query.filter_by(warehouse_item_id=item.id).delete(synchronize_session=False)
        MachineSparePart.query.filter_by(warehouse_item_id=item.id).delete(synchronize_session=False)
        WarehouseReservation.query.filter_by(item_id=item.id).delete(synchronize_session=False)
    except Exception:
        db.session.rollback()
    db.session.delete(item)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_edit', item_id=item_id))
    log_audit('delete', 'warehouse_item', item_id, name)
    flash(_('Item deleted') + f': {name}', 'success')
    return redirect(url_for('warehouse.warehouse_duplicates'))


# ── MOVEMENTS ───────────────────────────────────────────────

@bp.route('/<int:item_id>/move', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_move(item_id):
    item = _get_scoped_item_or_404(item_id)
    mt = request.form.get('type', '')
    if mt not in ('inkomend', 'uitgaand'):
        flash(_('Invalid movement type'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    try:
        qty = float(request.form.get('hoeveelheid', 0))
    except (ValueError, TypeError):
        flash(_('Invalid quantity'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    if qty <= 0:
        flash(_('Quantity must be positive'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    if mt == 'uitgaand' and qty > item_available_qty(item):
        flash(_('Insufficient stock!') + f' ({_("Available")}: {item_available_qty(item)})', 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    opdr_id = safe_int(request.form.get('opdracht_id')) or None
    adjust_stock(item_id, qty if mt == 'inkomend' else -qty, mt=mt,
                 opdracht_id=opdr_id,
                 opmerking=request.form.get('opmerking', ''),
                 user_id=resolve_user_id())
    if not safe_commit():
        flash(_('Movement failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    _maybe_notify_low_stock(item)
    flash(f'{mt.capitalize()} {qty:g} {item.eenheid} — {item.naam}', 'success')
    nxt = (request.form.get('next') or '').strip()
    if nxt.startswith('/'):
        return redirect(nxt)
    return redirect(url_for('warehouse.warehouse_item_detail', item_id=item.id))


@bp.route('/movements')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_movements():
    from sqlalchemy.orm import joinedload
    item_id = request.args.get('item', '')
    move_type = request.args.get('type', '')
    mt_item_ids = [r[0] for r in _scoped_items_query().with_entities(VoorraadItem.id).all()]
    q = (VoorraadMutatie.query
         .options(joinedload(VoorraadMutatie.item), joinedload(VoorraadMutatie.opdracht))
         .filter(VoorraadMutatie.item_id.in_(mt_item_ids or [-1])))
    iid = safe_int(item_id)
    if iid: q = q.filter_by(item_id=iid)
    if move_type: q = q.filter_by(type=move_type)
    movements = q.order_by(VoorraadMutatie.aangemaakt.desc()).limit(200).all()
    items = _scoped_items_query().order_by(VoorraadItem.naam).limit(300).all()
    return render_template('warehouse_movements.html', movements=movements, items=items,
                         item_filter=iid, type_filter=move_type)


# ── RESERVATIONS ────────────────────────────────────────────

def item_reserved_qty(item_id):
    """Сумма активных резервов по позиции."""
    from sqlalchemy import func
    return float(db.session.query(func.coalesce(func.sum(WarehouseReservation.quantity), 0))
                 .filter(WarehouseReservation.item_id == item_id).scalar() or 0)


def item_available_qty(item):
    """Свободный остаток = склад − резервы (не может быть меньше 0)."""
    if not item:
        return 0
    return max(0, float(item.hoeveelheid or 0) - item_reserved_qty(item.id))


@bp.route('/reserve/<int:item_id>', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_reserve(item_id):
    item = _get_scoped_item_or_404(item_id)
    qty = safe_float(request.form.get('quantity'), 1) or 0
    if qty <= 0:
        flash(_('Quantity must be positive'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    available = item_available_qty(item)
    if qty > available:
        flash(_('Insufficient stock for reservation!') + f' ({_("Available")}: {available})', 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    r = WarehouseReservation(
        item_id=item_id, quantity=qty,
        reserved_for=request.form.get('reserved_for', ''),
        reserved_by=resolve_user_id(),
        notes=request.form.get('notes', '')
    )
    db.session.add(r)
    if not safe_commit():
        flash(_('Reservation failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    flash(_('Reserved {} {} for {}').format(qty, item.eenheid, r.reserved_for), 'success')
    return redirect(url_for('warehouse.warehouse_list'))


@bp.route('/reserve/<int:res_id>/release', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_release(res_id):
    r = WarehouseReservation.query.get_or_404(res_id)
    db.session.delete(r)
    if not safe_commit():
        flash(_('Release failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    flash(_('Reservation released'), 'success')
    return redirect(url_for('warehouse.warehouse_list'))


# ── INVENTORY ───────────────────────────────────────────────

@bp.route('/inventory')
@login_required
@role_required('admin', 'director')
@director_only()
def warehouse_inventory():
    items = [_enrich_item(i) for i in _scoped_items_query().order_by(VoorraadItem.locatie, VoorraadItem.naam).all()]
    locations = _all_clean_locations(scoped=True)
    return render_template('warehouse_inventory.html', items=items, locations=locations)


@bp.route('/inventory/check', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def warehouse_inventory_check():
    data = request.get_json() or {}
    item_id = data.get('item_id')
    actual_qty = safe_float(data.get('quantity'), 0)
    item = _get_scoped_item_or_404(safe_int(item_id))
    diff = actual_qty - float(item.hoeveelheid or 0)
    if diff != 0:
        m = VoorraadMutatie(
            item_id=item.id,
            type='inkomend' if diff > 0 else 'uitgaand',
            hoeveelheid=abs(diff),
            opmerking=f'Inventarisatie: was {item.hoeveelheid}, is {actual_qty}',
            user_id=resolve_user_id()
        )
        item.hoeveelheid = actual_qty
        db.session.add(m)
        if not safe_commit():
            return jsonify({'error': 'Save failed'}), 500
    return jsonify({'ok': True, 'diff': diff})


# ── PRICES ──────────────────────────────────────────────────

@bp.route('/<int:item_id>/prices')
@login_required
@role_required('admin', 'director')
def warehouse_prices(item_id):
    item = _get_scoped_item_or_404(item_id)
    prices = SupplierPrice.query.filter_by(item_id=item_id).order_by(SupplierPrice.price).all()
    contractors = Contractor.query.order_by(Contractor.company_name).all()
    return render_template('warehouse_prices.html', item=item, prices=prices, contractors=contractors)


@bp.route('/<int:item_id>/prices/add', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def warehouse_price_add(item_id):
    item = _get_scoped_item_or_404(item_id)
    try:
        price = float(request.form.get('price', 0))
    except (ValueError, TypeError):
        flash(_('Invalid price'), 'error')
        return redirect(url_for('warehouse.warehouse_prices', item_id=item_id))
    # Поставщик — только из справочника контрагентов (единый справочник)
    contractor_id = safe_int(request.form.get('contractor_id'))
    supplier_name = ''
    if contractor_id:
        c = Contractor.query.get(contractor_id)
        supplier_name = (c.company_name if c else '') or ''
    if not supplier_name:
        flash(_('Supplier') + ': ' + _('Select...'), 'error')
        return redirect(url_for('warehouse.warehouse_prices', item_id=item_id))
    p = SupplierPrice(
        item_id=item_id,
        contractor_id=contractor_id,
        supplier_name=supplier_name,
        price=price,
        delivery_days=safe_int(request.form.get('delivery_days')) or None,
        min_order=(safe_float(request.form.get('min_order'), 0)
                   if (request.form.get('min_order') or '').strip() else None),
        notes=request.form.get('notes', '')
    )
    db.session.add(p)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_prices', item_id=item_id))
    flash(_('Price added'), 'success')
    return redirect(url_for('warehouse.warehouse_prices', item_id=item_id))


# ── IMPORT ──────────────────────────────────────────────────
#
# Раньше здесь был простой CSV-импорт (warehouse_import) без предпросмотра
# и без выбора склада — позиции уходили в склад техслужбы без группы.
# Он заменён двухшаговым импортом ниже (stock_import_*): предпросмотр с
# маппингом колонок, выбор склада, идемпотентность по артикулу/названию.


# ── REPORT / SEARCH ─────────────────────────────────────────

@bp.route('/report')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_search_report():
    from sqlalchemy import func, and_, or_
    q_text = request.args.get('q', '').strip()
    spn = request.args.get('spn', '').strip()
    locatie = request.args.get('locatie', '').strip()
    categorie = request.args.get('categorie', '').strip()
    move_type = request.args.get('move_type', '').strip()
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    group_id = request.args.get('group', '')
    report_mode = request.args.get('report', '')

    item_q = _scoped_items_query()
    if q_text:
        item_q = item_q.filter(or_(
            VoorraadItem.naam.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadItem.description.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadItem.supplier_part_number.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadItem.locatie.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadItem.serial_number.ilike(f'%{sanitize_like(q_text)}%')
        ))
    if spn: item_q = item_q.filter(VoorraadItem.supplier_part_number.ilike(f'%{sanitize_like(spn)}%'))
    if locatie: item_q = item_q.filter(VoorraadItem.locatie.ilike(f'%{sanitize_like(locatie)}%'))
    if categorie: item_q = item_q.filter_by(categorie=categorie)
    if group_id: item_q = item_q.filter_by(group_id=int(group_id))
    items = item_q.order_by(VoorraadItem.naam).all()

    mt_ids = [x.id for x in items] if (q_text or spn or locatie or categorie or group_id) else [r[0] for r in _scoped_items_query().with_entities(VoorraadItem.id).all()]
    mov_q = VoorraadMutatie.query.join(VoorraadItem).filter(VoorraadMutatie.item_id.in_(mt_ids or [-1]))
    if q_text:
        mov_q = mov_q.filter(or_(
            VoorraadItem.naam.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadItem.supplier_part_number.ilike(f'%{sanitize_like(q_text)}%'),
            VoorraadMutatie.opmerking.ilike(f'%{sanitize_like(q_text)}%')
        ))
    if spn: mov_q = mov_q.filter(VoorraadItem.supplier_part_number.ilike(f'%{sanitize_like(spn)}%'))
    if locatie: mov_q = mov_q.filter(VoorraadItem.locatie.ilike(f'%{sanitize_like(locatie)}%'))
    if categorie: mov_q = mov_q.filter(VoorraadItem.categorie == categorie)
    if group_id: mov_q = mov_q.filter(VoorraadItem.group_id == int(group_id))
    if move_type: mov_q = mov_q.filter(VoorraadMutatie.type == move_type)
    if date_from:
        try:
            dt = datetime.strptime(date_from, '%Y-%m-%d')
            mov_q = mov_q.filter(VoorraadMutatie.aangemaakt >= dt)
        except ValueError: flash(_('Invalid date format'), 'error')
    if date_to:
        try:
            dt = datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)
            mov_q = mov_q.filter(VoorraadMutatie.aangemaakt < dt)
        except ValueError: flash(_('Invalid date format'), 'error')
    movements = mov_q.order_by(VoorraadMutatie.aangemaakt.desc()).limit(500).all()

    total_in = sum(m.hoeveelheid for m in movements if m.type == 'inkomend')
    total_out = sum(m.hoeveelheid for m in movements if m.type == 'uitgaand')
    total_in_value = sum(float(m.hoeveelheid) * float(m.item.prijs or 0) for m in movements if m.type == 'inkomend')
    total_out_value = sum(float(m.hoeveelheid) * float(m.item.prijs or 0) for m in movements if m.type == 'uitgaand')

    item_report = {}
    for m in movements:
        key = m.item_id
        if key not in item_report:
            item_report[key] = {'item': m.item, 'in_qty': 0, 'out_qty': 0, 'in_val': 0, 'out_val': 0}
        if m.type == 'inkomend':
            item_report[key]['in_qty'] += float(m.hoeveelheid or 0)
            item_report[key]['in_val'] += float(m.hoeveelheid or 0) * float(m.item.prijs or 0)
        else:
            item_report[key]['out_qty'] += float(m.hoeveelheid or 0)
            item_report[key]['out_val'] += float(m.hoeveelheid or 0) * float(m.item.prijs or 0)
    item_report = sorted(item_report.values(), key=lambda x: x['item'].naam)

    cats = _all_clean_categories()
    groups = _all_visible_groups()

    return render_template('warehouse_search.html',
        items=items, movements=movements, item_report=item_report,
        total_in=total_in, total_out=total_out,
        total_in_value=total_in_value, total_out_value=total_out_value,
        cats=cats, groups=groups,
        f_q=q_text, f_spn=spn, f_locatie=locatie, f_categorie=categorie,
        f_move_type=move_type, f_date_from=date_from, f_date_to=date_to,
        f_group=group_id, report_mode=report_mode)


# ── QUICK QTY EDIT ──────────────────────────────────────────

@bp.route('/api/qty', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_qty_update():
    from flask import jsonify
    data = request.get_json() or {}
    item_id = safe_int(data.get('item_id'))
    qty = safe_float(data.get('quantity'), 0)
    try:
        item = _get_scoped_item_or_404(item_id)
    except Exception:
        return jsonify({'error': 'Not found'}), 404
    old_qty = item.hoeveelheid
    item.hoeveelheid = qty
    # Log movement
    diff = qty - old_qty
    if diff != 0:
        m = VoorraadMutatie(
            item_id=item_id,
            type='inkomend' if diff > 0 else 'uitgaand',
            hoeveelheid=abs(diff),
            opmerking=f'Quick edit: {old_qty} → {qty}',
            user_id=resolve_user_id()
        )
        db.session.add(m)
    if not safe_commit():
        return jsonify({'error': 'Save failed'}), 500
    # Low-stock: одна проверка с анти-спамом (12ч на позицию) + авто-черновик закупки
    _maybe_notify_low_stock(item)
    auto_pr = _maybe_auto_reorder_item(item)
    if auto_pr:
        safe_commit()
    return jsonify({'ok': True, 'min_warning': qty <= item.minimum, 'auto_request_id': auto_pr.id if auto_pr else None})


# ── LABELS ──────────────────────────────────────────────────

@bp.route('/labels')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_labels():
    """Printbare QR- en streepjesbarcode-labels in meerdere fysieke formaten (mm)."""
    from sqlalchemy.orm import joinedload
    ids = (request.args.get('ids') or '').strip()
    locatie = clean_locatie(request.args.get('locatie') or '')
    group_id = safe_int(request.args.get('group'))
    categorie = clean_field(request.args.get('categorie') or '')
    fmt = (request.args.get('format') or 'compact').strip().lower()
    if fmt not in ('klein', 'compact', 'standaard', 'standard', 'groot', 'both'):
        fmt = 'compact'
    if fmt == 'standard':
        fmt = 'standaard'
    use_color = request.args.get('color', '1') != '0'
    show_sn = request.args.get('show_sn', '1') != '0'
    copies = max(1, min(20, safe_int(request.args.get('copies'), 1)))

    q = _scoped_items_query().options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor))
    if ids:
        item_ids = [safe_int(x) for x in ids.split(',') if x.strip()]
        items = q.filter(VoorraadItem.id.in_(item_ids or [-1])).order_by(VoorraadItem.naam).all()
    elif locatie:
        target = locatie.lower()
        all_it = q.order_by(VoorraadItem.naam).all()
        items = [i for i in all_it if clean_locatie(i.locatie).lower() == target]
    elif group_id:
        items = q.filter(VoorraadItem.group_id == group_id).order_by(VoorraadItem.naam).all()
    elif categorie:
        items = q.filter(VoorraadItem.categorie == categorie).order_by(VoorraadItem.naam).all()
    else:
        items = q.order_by(VoorraadItem.naam).all()

    enriched = []
    qr_sz = LABEL_SIZES_ITEM_NL.get(fmt, LABEL_SIZES_ITEM_NL['compact'])['qr_sz']
    for it in items:
        _enrich_item(it)
        qr_b64 = generate_qr_b64(it.qr_code, box_size=qr_sz, border=1)
        bar_b64 = generate_barcode_b64(it.clean_bc or it.clean_spn or it.qr_code) if fmt == 'both' else None
        for _ in range(copies):
            enriched.append({
                'item': it,
                'qr_b64': qr_b64,
                'bar_b64': bar_b64,
            })

    return render_template(
        'warehouse_labels.html',
        labels=enriched,
        item_count=len(items),
        fmt=fmt,
        size_specs=LABEL_SIZES_ITEM_NL,
        use_color=use_color,
        show_sn=show_sn,
        copies=copies,
        locatie=locatie,
        categorie=categorie,
        ids=ids,
        locations=_all_clean_locations(scoped=True),
        categories=_all_clean_categories(),
    )


@bp.route('/transfer-print')
@login_required
@role_required('admin', 'director', 'technician')
def warehouse_transfer_print():
    """Print selected MT items for transfer to a responsible person."""
    ids = request.args.get('ids', '')
    if not ids:
        flash(_('Select items first'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    item_ids = [safe_int(x) for x in ids.split(',') if x.strip()]
    items = _scoped_items_query().filter(VoorraadItem.id.in_(item_ids or [-1])).all()
    return render_template('warehouse_transfer.html', items=items, now=now_local())


@bp.route('/<int:item_id>/transfer', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_transfer(item_id):
    """Transfer item quantity to a responsible person."""
    from models import Verantwoordelijke
    item = _get_scoped_item_or_404(item_id)
    persons = Verantwoordelijke.query.filter_by(is_active=True).order_by(Verantwoordelijke.naam).all()

    if request.method == 'POST':
        person_id = safe_int(request.form.get('person_id'))
        qty = safe_float(request.form.get('quantity'), 0)
        notes = request.form.get('notes', '')

        if not person_id:
            flash(_('Select a responsible person'), 'error')
            return redirect(url_for('warehouse.warehouse_transfer', item_id=item_id))
        if qty <= 0:
            flash(_('Quantity must be positive'), 'error')
            return redirect(url_for('warehouse.warehouse_transfer', item_id=item_id))
        avail = item_available_qty(item)
        if qty > avail:
            flash(_('Insufficient stock! Available: {} {}').format(avail, item.eenheid), 'error')
            return redirect(url_for('warehouse.warehouse_transfer', item_id=item_id))

        person = db.session.get(Verantwoordelijke, person_id)
        if not person:
            flash(_('Person not found'), 'error')
            return redirect(url_for('warehouse.warehouse_transfer', item_id=item_id))

        # Списание со склада (резерв НЕ добавляем повторно, чтобы не вычитать дважды!)
        adjust_stock(item_id, -qty, mt='uitgaand',
                     opmerking=f'Transfer to: {person.naam}' + (f' — {notes}' if notes else ''),
                     user_id=resolve_user_id())
        if not safe_commit():
            flash(_('Transfer failed. Please try again.'), 'error')
            return redirect(url_for('warehouse.warehouse_transfer', item_id=item_id))

        # Low-stock: одна проверка с анти-спамом (12ч на позицию)
        _maybe_notify_low_stock(item)

        flash(_('Transferred {} {} {} to {}').format(qty, item.eenheid, item.naam, person.naam), 'success')
        return redirect(url_for('warehouse.warehouse_list'))

    return render_template('warehouse_transfer_form.html', item=item, persons=persons)


def _get_logistiek_group_id():
    """Return the Logistiek - Oktopus WarehouseGroup ID."""
    wg = WarehouseGroup.query.filter_by(name='Logistiek - Oktopus').first()
    return wg.id if wg else None


def _notify_logistiek_low_stock(item):
    """Notify Logistiek-Oktopus responsible persons about low stock. Возвращает rows."""
    from models import Verantwoordelijke, User, ResponsibleGroup
    logistiek_group_id = _get_logistiek_group_id()
    if not logistiek_group_id or item.group_id != logistiek_group_id:
        return []
    logistiek_resp = ResponsibleGroup.query.filter_by(name='Logistiek - Oktopus').first()
    if not logistiek_resp:
        return []
    persons = Verantwoordelijke.query.filter_by(group_id=logistiek_resp.id).all()
    level = 'critical' if float(item.hoeveelheid or 0) <= float(item.minimum or 0) * 0.5 else 'low'
    msg = f'[{level.upper()}] {item.naam}: {item.hoeveelheid} {item.eenheid} (min: {item.minimum})'
    rows = []
    for p in persons:
        if p.username:
            user = User.query.filter_by(username=p.username).first()
            if user:
                rows.append({'user_id': user.id, 'title': 'Low stock',
                             'message': f'⚠️ Magazijn Oktopus: {msg}',
                             'type': 'warning', 'link': '/warehouse/'})
    return rows


# Анти-спам: «ниже минимума» — одно уведомление на позицию за 12 часов
# (раньше каждый приход/расход/перенос ниже минимума слал новое).
_lowstock_cache = {}


def _maybe_notify_low_stock(item):
    if not item or is_factory_item(item) or not item.minimum:
        return
    try:
        if float(item.hoeveelheid or 0) > float(item.minimum or 0):
            return
    except Exception:
        return
    import time as _t
    from datetime import timedelta
    now_ts = _t.time()
    if _lowstock_cache.get(item.id, 0) > now_ts - 12 * 3600:
        return
    from models import Notification, User, now_local
    from logs import create_notifications
    link = f'/warehouse/?item={item.id}'
    try:
        cutoff = now_local() - timedelta(hours=12)
        exists = Notification.query.filter(
            Notification.title == 'Low stock',
            Notification.link == link,
            Notification.created_at >= cutoff
        ).first()
        if exists:
            _lowstock_cache[item.id] = now_ts
            return
    except Exception:
        pass
    _lowstock_cache[item.id] = now_ts
    level = 'critical' if float(item.hoeveelheid or 0) <= float(item.minimum or 0) * 0.5 else 'low'
    msg = f'[{level.upper()}] {item.naam}: {item.hoeveelheid} {item.eenheid} (min: {item.minimum})'
    try:
        rows = []
        admins = User.query.filter_by(role='admin', is_active_user=True).all()
        for a in admins:
            rows.append({'user_id': a.id, 'title': 'Low stock', 'message': msg,
                         'type': 'warning', 'link': link})
        rows.extend(_notify_logistiek_low_stock(item))
        # Один commit на всю пачку (раньше по одному fsync на каждого админа)
        create_notifications(rows)
    except Exception:
        pass


@bp.route('/transfer-to-oktopus', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def warehouse_transfer_to_oktopus():
    """Transfer items from main warehouse to Logistiek-Oktopus."""
    ids = request.form.get('ids', '')
    if not ids:
        flash(_('Select items first'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    logistiek_id = _get_logistiek_group_id()
    if not logistiek_id:
        flash(_('Logistiek-Oktopus group not found'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    item_ids = [safe_int(x) for x in ids.split(',') if x.strip()]
    count = 0
    for item_id in item_ids:
        item = VoorraadItem.query.get(item_id)
        if item and item.group_id != logistiek_id:
            item.group_id = logistiek_id
            count += 1
    if not safe_commit():
        flash(_('Transfer failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    flash(_('{} items transferred to Logistiek-Oktopus').format(count), 'success')
    return redirect(url_for('warehouse.warehouse_list'))


@bp.route('/transfer-from-oktopus', methods=['POST'])
@login_required
@role_required('admin', 'director')
@director_only()
def warehouse_transfer_from_oktopus():
    """Transfer items from Logistiek-Oktopus back to main warehouse."""
    ids = request.form.get('ids', '')
    if not ids:
        flash(_('Select items first'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    logistiek_id = _get_logistiek_group_id()
    item_ids = [safe_int(x) for x in ids.split(',') if x.strip()]
    count = 0
    for item_id in item_ids:
        item = VoorraadItem.query.get(item_id)
        if item and item.group_id == logistiek_id:
            item.group_id = None
            count += 1
    if not safe_commit():
        flash(_('Transfer failed. Please try again.'), 'error')
        return redirect(url_for('warehouse.warehouse_list'))
    flash(_('{} items returned to main warehouse').format(count), 'success')
    return redirect(url_for('warehouse.warehouse_list'))


# ── ИМПОРТ ОСТАТКОВ ИЗ EXCEL/CSV (LISA) ─────────────────────
#
# Правило владельца 2026-11-29: «Остатки берём из LISA — сделай импорт.
# Сначала внесу я, Лукасу пока только просмотр.»
#
# Импорт идёт ТОЛЬКО в склады фабрики (Magazijn CM, Inkomende frigo).
# Склад техслужбы (запчасти) импортом не трогается вообще.

FACTORY_WAREHOUSES = ('Magazijn CM', 'Inkomende frigo')


@bp.route('/import')
@login_required
@role_required('admin', 'director')
def stock_import_form():
    batches = (PlanImportBatch.query.filter_by(kind='stock')
               .order_by(PlanImportBatch.id.desc()).limit(15).all())
    groups = (WarehouseGroup.query
              .order_by(WarehouseGroup.kind.desc(), WarehouseGroup.name).all())
    return render_template('warehouse_import.html', batch=None, batches=batches,
                           groups=groups, headers=[], rows=[], mapping={},
                           items=[], warnings=[], errors=[], summary=None,
                           default_wh='')


@bp.route('/import', methods=['POST'])
@login_required
@role_required('admin', 'director')
def stock_import_upload():
    from blueprints.stock_import import guess_stock_mapping
    from blueprints.planning_import import read_table
    import json as _json

    f = request.files.get('file')
    if f is None or not (f.filename or '').strip():
        flash(_('Select a file first'), 'error')
        return redirect(url_for('warehouse.stock_import_form'))
    raw = f.read()
    if not raw:
        flash(_('The file is empty'), 'error')
        return redirect(url_for('warehouse.stock_import_form'))
    try:
        headers, rows = read_table(f.filename, raw)
    except ValueError as e:
        flash(_(str(e)), 'error')
        return redirect(url_for('warehouse.stock_import_form'))
    if len(rows) > 5000:
        flash(_('Too many rows ({}). Split the export by date.').format(len(rows)), 'error')
        return redirect(url_for('warehouse.stock_import_form'))

    default_wh = (request.form.get('warehouse') or '').strip()
    if default_wh not in FACTORY_WAREHOUSES:
        default_wh = FACTORY_WAREHOUSES[0]

    mapping = guess_stock_mapping(headers)
    batch = PlanImportBatch(
        kind='stock',
        filename=(f.filename or '')[:300],
        status='pending',
        payload=_json.dumps({'headers': headers,
                             'default_warehouse': default_wh,
                             'rows': [[('' if c is None else str(c)) for c in r]
                                      for r in rows]}, ensure_ascii=False),
        mapping=_json.dumps(mapping),
        created_by=resolve_user_id())
    db.session.add(batch)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('warehouse.stock_import_form'))
    log_audit('stock_import_preview', 'plan_import_batch', batch.id, batch.filename)
    return redirect(url_for('warehouse.stock_import_preview', batch_id=batch.id))


@bp.route('/import/<int:batch_id>')
@login_required
@role_required('admin', 'director')
def stock_import_preview(batch_id):
    from blueprints.stock_import import build_stock_rows, stock_summary
    import json as _json

    batch = PlanImportBatch.query.get_or_404(batch_id)
    if batch.kind != 'stock':
        flash(_('Save failed'), 'error')
        return redirect(url_for('warehouse.stock_import_form'))
    if batch.status == 'applied':
        flash(_('This import has already been applied'), 'info')
        return redirect(url_for('warehouse.warehouse_list'))
    payload = _json.loads(batch.payload or '{}')
    headers = payload.get('headers') or []
    rows = payload.get('rows') or []
    default_wh = payload.get('default_warehouse') or FACTORY_WAREHOUSES[0]
    mapping = _json.loads(batch.mapping or '{}')

    fields = list(mapping.keys()) + list(
        __import__('blueprints.stock_import', fromlist=['FIELD_SYNONYMS']
                   ).FIELD_SYNONYMS.keys())
    for field in fields:
        raw = request.args.get('m_' + field)
        if raw is not None:
            mapping[field] = int(raw) if raw.lstrip('-').isdigit() else None
    batch.mapping = _json.dumps(mapping)
    safe_commit()

    items, warnings, errors = build_stock_rows(headers, rows, mapping, default_wh)
    warnings = [_(m).format(**p) for m, p in warnings]
    errors = [_(m).format(**p) for m, p in errors]
    summary = stock_summary(items)

    # что уже есть на складе — покажем, что будет обновлено
    for it in items:
        g = WarehouseGroup.query.filter_by(name=it['warehouse']).first()
        it['group_id'] = g.id if g else None
        exists = None
        if g is not None:
            if it['code']:
                exists = VoorraadItem.query.filter_by(
                    group_id=g.id, supplier_part_number=it['code']).first()
            if exists is None:
                exists = VoorraadItem.query.filter_by(
                    group_id=g.id, naam=it['name']).first()
        it['exists'] = exists is not None
        it['current_qty'] = exists.hoeveelheid if exists is not None else None
    summary['new'] = sum(1 for it in items if not it['exists'])
    summary['update'] = sum(1 for it in items if it['exists'])

    groups = (WarehouseGroup.query
              .order_by(WarehouseGroup.kind.desc(), WarehouseGroup.name).all())
    return render_template('warehouse_import.html', batch=batch, batches=[],
                           groups=groups, headers=headers, rows=rows[:50],
                           mapping=mapping, items=items,
                           warnings=warnings[:40], errors=errors[:40],
                           summary=summary, default_wh=default_wh)


@bp.route('/import/<int:batch_id>/apply', methods=['POST'])
@login_required
@role_required('admin', 'director')
def stock_import_apply(batch_id):
    from blueprints.stock_import import build_stock_rows
    import json as _json

    batch = PlanImportBatch.query.get_or_404(batch_id)
    if batch.status == 'applied':
        flash(_('This import has already been applied'), 'info')
        return redirect(url_for('warehouse.warehouse_list'))
    payload = _json.loads(batch.payload or '{}')
    mapping = _json.loads(batch.mapping or '{}')
    items, _w, _e = build_stock_rows(
        payload.get('headers') or [], payload.get('rows') or [], mapping,
        payload.get('default_warehouse') or FACTORY_WAREHOUSES[0])

    created = updated = skipped = 0
    for it in items:
        g = WarehouseGroup.query.filter_by(name=it['warehouse']).first()
        if g is None:
            skipped += 1
            continue
        # позиция уже есть? Тогда обновляем остаток — импорт это снимок из LISA
        row = None
        if it['code']:
            row = VoorraadItem.query.filter_by(
                group_id=g.id, supplier_part_number=it['code']).first()
        if row is None:
            row = VoorraadItem.query.filter_by(
                group_id=g.id, naam=it['name']).first()
        if row is None:
            row = VoorraadItem(group_id=g.id, naam=it['name'])
            db.session.add(row)
            created += 1
        else:
            updated += 1
        row.naam = it['name']
        if it['code']:
            row.supplier_part_number = it['code']
        if it['category']:
            row.categorie = it['category']
        if it['unit']:
            row.eenheid = it['unit']
        if it['qty'] is not None:
            row.hoeveelheid = it['qty']
        if it['location']:
            row.locatie = clean_locatie(it['location'])
        else:
            row.locatie = clean_locatie(row.locatie)
        if it['price'] is not None:
            row.prijs = it['price']
        if it['minimum'] is not None:
            row.minimum = it['minimum']
        if it['barcode']:
            row.barcode = it['barcode']

    batch.status = 'applied'
    batch.applied_at = now_local()
    batch.result = _json.dumps({'created': created, 'updated': updated,
                                'skipped': skipped}, ensure_ascii=False)
    if not safe_commit():
        flash(_('Save failed'), 'error')
        return redirect(url_for('warehouse.stock_import_preview', batch_id=batch.id))
    log_audit('stock_import_apply', 'plan_import_batch', batch.id,
              'created=%d updated=%d skipped=%d' % (created, updated, skipped))
    flash(_('Import finished') + ': %d / %d (%d)' % (created, updated, skipped),
          'success')
    return redirect(url_for('warehouse.warehouse_list'))


@bp.route('/import/<int:batch_id>/cancel', methods=['POST'])
@login_required
@role_required('admin', 'director')
def stock_import_cancel(batch_id):
    batch = PlanImportBatch.query.get_or_404(batch_id)
    batch.status = 'cancelled'
    if safe_commit():
        log_audit('stock_import_cancel', 'plan_import_batch', batch.id, batch.filename)
        flash(_('Deleted'), 'success')
    return redirect(url_for('warehouse.stock_import_form'))
