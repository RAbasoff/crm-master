"""
api blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json, re
import qrcode

from models import (db, Contractor, FaultReport, Machine, Monteur, Opdracht, TechnicalWorkOrder, User, Verantwoordelijke, VoorraadItem, VoorraadMutatie, now_local)
from utils import role_required, sanitize_like, translate_text, not_deleted, safe_int, safe_float, adjust_stock
from security import is_mechanic, director_only
from blueprints.warehouse_helpers import (
    clean_locatie, clean_field, item_qr_code, locatie_qr_code, parse_scan_code,
    scope_warehouse_query, can_edit_warehouse, serialize_item, generate_qr_b64,
    generate_barcode_b64, get_oktopus_group_id, is_mt_location, scope_factory_query,
    clean_scan_text, strip_code_prefixes, code_variants, compact_alnum,
)
from sqlalchemy import func, case
from sqlalchemy.orm import joinedload

bp = Blueprint('api', __name__)
_WHATS_NEW_CACHE = {'mtime': 0.0, 'data': {}}


@bp.route('/api/version')
@login_required
def api_version():
    """Версия системы и описание обновлений новее since= (для окна обновлений)."""
    from config import APP_VERSION
    since = request.args.get('since') or ''
    # Анонс/окно обновлений: ТОЛЬКО нидерландский. Русский — только admin.
    lang = 'nl'
    try:
        if current_user.is_authenticated:
            _uname = (getattr(current_user, 'username', '') or '').lower()
            _role = getattr(current_user, 'role', '') or ''
            _pref = (getattr(current_user, 'preferred_language', '') or '').lower()
            if (_uname == 'admin' or _role == 'admin') and _pref == 'ru':
                lang = 'ru'
    except Exception:
        lang = 'nl'

    def vkey(v):
        try:
            return tuple(int(x) for x in str(v).split('.'))
        except Exception:
            return ()

    import json as _json
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'whats_new.json')
    try:
        mt = os.path.getmtime(path)
        if mt != _WHATS_NEW_CACHE['mtime']:
            with open(path, encoding='utf-8') as f:
                _WHATS_NEW_CACHE['data'] = _json.load(f)
            _WHATS_NEW_CACHE['mtime'] = mt
        data = _WHATS_NEW_CACHE['data']
    except Exception:
        data = {}
    updates = []
    cur = vkey(APP_VERSION)
    since_k = vkey(since) if since else ()
    for ver, notes in (data or {}).items():
        vk = vkey(ver)
        if vk > since_k and vk <= cur:
            _nn = notes.get(lang) if lang == 'ru' else notes.get('nl')
            if not _nn and lang != 'ru':
                _nn = notes.get('nl') or []
            updates.append({'version': ver, 'notes': _nn or []})
    updates.sort(key=lambda u: vkey(u['version']))
    return jsonify({'version': APP_VERSION, 'updates': updates})

@bp.route('/machines/<int:machine_id>/qr')
@login_required
def machine_qr_generate(machine_id):
    """Generate QR code for a machine — links to /mobile/qr/<id>."""
    m = Machine.query.get_or_404(machine_id)
    url = request.host_url.rstrip('/') + url_for('mobile.machine_qr_page', machine_id=m.id)
    qr = qrcode.QRCode(version=None, box_size=8, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', download_name=f'QR_{m.name.replace(" ", "_")}.png')


@bp.route('/machines/qr/batch')
@login_required
@role_required('admin', 'director')
def machines_qr_batch():
    """Generate printable page with QR codes for all active machines."""
    machines = Machine.query.filter_by(status='active').order_by(Machine.name).all()
    return render_template('machines_qr_batch.html', machines=machines)


@bp.route('/api/machines/search')
@login_required
def api_machines_search():
    """Search machines by name, serial number, or barcode (filtered by user visibility)"""
    from security import filter_machines_for_user
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify([])
    like = f'%{sanitize_like(q)}%'
    machines = filter_machines_for_user(Machine.query).filter(
        db.or_(
            Machine.name.ilike(like, escape='\\'),
            Machine.serial_number.ilike(like, escape='\\'),
            Machine.machine_type.ilike(like, escape='\\')
        )
    ).limit(10).all()
    return jsonify([{
        'id': m.id,
        'name': m.name,
        'type': m.machine_type or '',
        'serial': m.serial_number or '',
        'status': m.status
    } for m in machines])


@bp.route('/api/machines/catalog')
@login_required
def api_machines_catalog():
    """Полный список станков для расстановки на 3D-карте.

    Имена берутся как в модуле «Станки» — из той же таблицы `machine`.
    """
    rows = (Machine.query
            .order_by(Machine.section_id.is_(None), Machine.section_id, Machine.name)
            .all())
    return jsonify([{
        'id': m.id,
        'name': m.name,
        'manufacturer': m.manufacturer or '',
        'type': m.machine_type or '',
        'serial': m.serial_number or '',
        'description': m.description or '',
        'status': m.status or 'active',
        'section_id': m.section_id,
        'length': m.dim_length_mm,
        'width': m.dim_width_mm,
        'height': m.dim_height_mm,
    } for m in rows])


@bp.route('/api/machine/<int:machine_id>/faults')
@login_required
def api_machine_faults(machine_id):
    """Return faults and stats for a machine (used by floor plan)"""
    m = Machine.query.get_or_404(machine_id)
    faults = FaultReport.query.filter_by(machine_id=m.id).order_by(FaultReport.created_at.desc()).limit(10).all()

    # Single aggregated query for stats
    stats = db.session.query(
        func.count().label('total'),
        func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)).label('open'),
        func.sum(case((FaultReport.status == 'resolved', 1), else_=0)).label('resolved'),
        func.sum(case((FaultReport.priority == 'critical', 1), else_=0)).label('critical'),
    ).filter(FaultReport.machine_id == m.id).first()

    faults_data = [{
        'id': f.id,
        'title': f.title or '',
        'status': f.status or '',
        'priority': f.priority or '',
        'date': f.created_at.strftime('%d-%m-%Y') if f.created_at else '',
    } for f in faults]

    return jsonify({
        'total': stats.total if stats else 0,
        'open': int(stats.open or 0) if stats else 0,
        'resolved': int(stats.resolved or 0) if stats else 0,
        'critical': int(stats.critical or 0) if stats else 0,
        'faults': faults_data
    })


@bp.route('/api/machines/faults-batch')
@login_required
def api_machines_faults_batch():
    """Return fault stats for all machines in one query (replaces N+1 calls on floor plan)."""
    stats = db.session.query(
        FaultReport.machine_id,
        func.count().label('total'),
        func.sum(case((FaultReport.status.in_(['open', 'accepted', 'in_progress']), 1), else_=0)).label('open'),
        func.sum(case((FaultReport.status == 'resolved', 1), else_=0)).label('resolved'),
        func.sum(case((FaultReport.priority == 'critical', 1), else_=0)).label('critical'),
    ).filter(FaultReport.machine_id.isnot(None)).group_by(FaultReport.machine_id).all()
    result = {}
    for row in stats:
        result[str(row.machine_id)] = {
            'total': row.total,
            'open': int(row.open or 0),
            'resolved': int(row.resolved or 0),
            'critical': int(row.critical or 0),
        }
    return jsonify(result)


@bp.route('/api/machines/<int:machine_id>/qr')
@login_required
def machine_qr(machine_id):
    m = Machine.query.get_or_404(machine_id)
    data = {
        'type': 'machine',
        'id': m.id,
        'name': m.name,
        'serial': m.serial_number or '',
        'manufacturer': m.manufacturer or '',
        'location': m.installation_location or '',
        'section': m.section.name if m.section else ''
    }
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(json.dumps(data, ensure_ascii=False))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', download_name=f'QR_{m.name}.png')


@bp.route('/api/machines/<int:machine_id>/barcode')
@login_required
def machine_barcode(machine_id):
    from PIL import Image, ImageDraw, ImageFont
    m = Machine.query.get_or_404(machine_id)
    code_str = f"M{m.id:05d}"
    
    try:
        import barcode
        from barcode.writer import ImageWriter
        code128 = barcode.get('code128', code_str, writer=ImageWriter())
        buf = io.BytesIO()
        code128.write(buf, options={'module_width': 0.3, 'module_height': 8, 'font_size': 8, 'text_distance': 2, 'quiet_zone': 2})
        buf.seek(0)
        return send_file(buf, mimetype='image/png', download_name=f'BAR_{m.name}.png')
    except ImportError:
        pass
    
    # Fallback: generate with Pillow
    def code128_encode(text):
        chars = ' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~'
        codes = [104]
        checksum = 104
        for i, c in enumerate(text):
            if c in chars:
                val = chars.index(c) + 32
                codes.append(val)
                checksum += val * (i + 1)
        codes.append(checksum % 103)
        codes.append(106)
        patterns = [
            '11011001100','11001101100','11001100110','10010011000','10010001100',
            '10001001100','10011001000','10011000100','10001100100','11001001000',
            '11001000100','11000100100','10110011100','10011011100','10011001110',
            '10111001100','10011101100','10011100110','11001110010','11001011100',
            '11001001110','11011100100','11001110100','11101101110','11101001100',
            '11100101100','11100100110','11101100100','11100110100','11100110010',
            '11011011000','11011000110','11000110110','10100011000','10001011000',
            '10001000110','10110001000','10001101000','10001100010','11010001000',
            '11000101000','11000100010','10110111000','10110001110','10001101110',
            '10111011000','10111000110','10001110110','11101110110','11010001110',
            '11000101110','11011101000','11011100010','11011101110','11101011000',
            '11101000110','11100010110','11101101000','11101100010','11100011010',
            '11101111010','11001000010','11110001010','10100110000','10100001100',
            '10010110000','10010000110','10000101100','10000100110','10110010000',
            '10110000100','10011010000','10011000010','10000110100','10000110010',
            '11000010010','11001010000','11110111010','11000010100','10001111010',
            '10100111100','10010111100','10010011110','10111100100','10011110100',
            '10011110010','11110100100','11110010100','11110010010','11011011110',
            '11011110110','11110110110','10101111000','10100011110','10001011110',
            '10111101000','10111100010','11110101000','11110100010','10111011110',
            '10111101110','11101011110','11110101110','11010000100','11010010000',
            '11010011100','1100011101011'
        ]
        bars = []
        for c in codes:
            if c < len(patterns):
                bars.append(patterns[c])
        return bars
    
    bar_width = 2
    height = 60
    text_height = 16
    bars = code128_encode(code_str)
    total_width = sum(len(b) for b in bars) * bar_width + 20
    img = Image.new('RGB', (total_width, height + text_height + 4), 'white')
    draw = ImageDraw.Draw(img)
    x = 10
    for bar_pattern in bars:
        for bit in bar_pattern:
            if bit == '1':
                draw.rectangle([x, 0, x + bar_width - 1, height - 1], fill='black')
            x += bar_width
    try:
        font = ImageFont.truetype("arial.ttf", 12)
    except (OSError, IOError):
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), code_str, font=font)
    tw = bbox[2] - bbox[0]
    draw.text(((total_width - tw) // 2, height + 2), code_str, fill='black', font=font)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', download_name=f'BAR_{m.name}.png')


@bp.route('/machines/<int:machine_id>/qr-label')
@login_required
def machine_qr_label(machine_id):
    m = Machine.query.get_or_404(machine_id)
    return render_template('machine_qr_label.html', machine=m)


def _show_wh_price():
    try:
        return not is_mechanic(current_user)
    except Exception:
        return True


def _wh_items_in_location(loc_str):
    target = clean_locatie(loc_str)
    if not target:
        return '', []
    t_low = target.lower()
    t_comp = compact_alnum(target)
    all_items = (scope_warehouse_query(
        VoorraadItem.query.options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor)),
        domain='all').order_by(VoorraadItem.naam).all())
    matched = [
        i for i in all_items
        if clean_locatie(i.locatie).lower() == t_low
        or (t_comp and compact_alnum(clean_locatie(i.locatie)) == t_comp)
    ]
    canonical = clean_locatie(matched[0].locatie) if matched else target
    return canonical, matched


def _wh_same_location_items(item, show_price):
    loc = clean_locatie(item.locatie)
    if not loc:
        return []
    _, items = _wh_items_in_location(loc)
    return [serialize_item(x, show_price=show_price) for x in items if x.id != item.id]


def _wh_find_item_by_id(iid):
    return (scope_warehouse_query(
        VoorraadItem.query.options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor)),
        domain='all').filter(VoorraadItem.id == iid).first())


def _wh_all_visible():
    return (scope_warehouse_query(
        VoorraadItem.query.options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor)),
        domain='all').order_by(VoorraadItem.naam).all())


def _match_single_token_exact(tok, all_visible):
    """Match a single candidate token against barcode, serial_number, supplier_part_number (exact + variants + split SPN)."""
    t = strip_code_prefixes(clean_scan_text(tok))
    if not t:
        return []
    variants = code_variants(t)
    var_lows = {v.lower() for v in variants}
    t_comp = compact_alnum(t)

    # 1a. Exact match on barcode / serial_number / supplier_part_number
    hits = []
    for i in all_visible:
        bc = clean_field(i.barcode)
        sn = clean_field(i.serial_number)
        spn = clean_field(i.supplier_part_number)
        bc_l, sn_l, spn_l = bc.lower(), sn.lower(), spn.lower()
        if (bc_l and bc_l in var_lows) or (sn_l and sn_l in var_lows) or (spn_l and spn_l in var_lows):
            hits.append(i)
    if hits:
        return hits

    # 1b. Whitespace-normalized match (e.g. "1A1392 MA01363" == "1A1392  MA01363")
    t_ws = ' '.join(t.lower().split())
    for i in all_visible:
        for fld in (clean_field(i.barcode), clean_field(i.serial_number), clean_field(i.supplier_part_number)):
            if fld and ' '.join(fld.lower().split()) == t_ws:
                hits.append(i)
                break
    if hits:
        return hits

    # 1c. Split multi-token SPN fields (e.g. "3FRD720SSC042      F81K9M072        20180106T76" or comma/semicolon separated)
    if len(t) >= 3:
        for i in all_visible:
            spn = clean_field(i.supplier_part_number)
            if not spn:
                continue
            parts = [p.strip() for p in re.split(r'[\s,;|]+', spn) if p.strip()]
            part_lows = {p.lower() for p in parts}
            if var_lows & part_lows:
                hits.append(i)
                continue
            # Also compact alnum match on whole SPN or individual parts (handles spaces/hyphens/leading zeros)
            spn_comp = compact_alnum(spn)
            if t_comp and len(t_comp) >= 4 and (spn_comp == t_comp or any(compact_alnum(p) == t_comp for p in parts)):
                hits.append(i)
                continue
            bc_comp = compact_alnum(clean_field(i.barcode))
            sn_comp = compact_alnum(clean_field(i.serial_number))
            if t_comp and len(t_comp) >= 4 and ((bc_comp and bc_comp == t_comp) or (sn_comp and sn_comp == t_comp)):
                hits.append(i)
    return hits


def _match_location_exact(tok, all_visible):
    t = clean_locatie(tok)
    if not t:
        return ''
    t_low = t.lower()
    t_comp = compact_alnum(t)
    matched = [
        i for i in all_visible
        if clean_locatie(i.locatie).lower() == t_low
        or (t_comp and len(t_comp) >= 3 and compact_alnum(clean_locatie(i.locatie)) == t_comp)
    ]
    return clean_locatie(matched[0].locatie) if matched else ''


def _is_planner_code(kind, val):
    """True if scanned code clearly belongs to the separate planner/factory warehouse."""
    if kind == 'item_id':
        return scope_factory_query(VoorraadItem.query).filter(VoorraadItem.id == val).first() is not None
    low = clean_locatie(val).lower()
    if low:
        for it in scope_factory_query(VoorraadItem.query).all():
            if (clean_locatie(it.locatie).lower() == low
                    or (it.naam and it.naam.strip().lower() == low)
                    or (it.supplier_part_number and it.supplier_part_number.strip().lower() == low)):
                return True
    return False


@bp.route('/api/warehouse/search')
@login_required
def warehouse_search():
    q = (request.args.get('q') or '').strip()
    show_price = _show_wh_price()
    base = scope_warehouse_query(
        VoorraadItem.query.options(joinedload(VoorraadItem.group), joinedload(VoorraadItem.contractor)),
        domain='all')
    if not q:
        items = base.order_by(VoorraadItem.naam).limit(50).all()
    else:
        kind, val = parse_scan_code(q)
        if kind == 'item_id':
            items = base.filter(VoorraadItem.id == val).all()
        elif kind == 'location':
            _, items = _wh_items_in_location(val)
        else:
            like = f'%{sanitize_like(val)}%'
            conds = [
                VoorraadItem.naam.ilike(like, escape='\\'),
                VoorraadItem.categorie.ilike(like, escape='\\'),
                VoorraadItem.supplier_part_number.ilike(like, escape='\\'),
                VoorraadItem.serial_number.ilike(like, escape='\\'),
                VoorraadItem.barcode.ilike(like, escape='\\'),
                VoorraadItem.locatie.ilike(like, escape='\\'),
                VoorraadItem.consumable_subtype.ilike(like, escape='\\'),
                VoorraadItem.description.ilike(like, escape='\\'),
            ]
            items = base.filter(db.or_(*conds)).order_by(VoorraadItem.naam).limit(100).all()
    return jsonify([serialize_item(i, show_price=show_price) for i in items])


@bp.route('/api/warehouse/qr/<int:item_id>')
@login_required
def warehouse_qr(item_id):
    item = _wh_find_item_by_id(item_id)
    if not item:
        return jsonify({'error': 'Not found'}), 404
    legacy = request.args.get('legacy') == '1'
    if legacy:
        payload = json.dumps({
            'type': 'warehouse_item',
            'id': item.id,
            'name': item.naam,
            'category': clean_field(item.categorie),
            'location': clean_locatie(item.locatie),
            'quantity': item.hoeveelheid,
            'unit': item.eenheid,
        }, ensure_ascii=False)
    else:
        payload = item_qr_code(item)
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white')
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', download_name=f'QR_{item_qr_code(item)}.png')


@bp.route('/api/warehouse/qr-location')
@login_required
def warehouse_qr_location():
    loc = clean_locatie(request.args.get('locatie') or '')
    if not loc:
        return jsonify({'error': 'Locatie is verplicht'}), 400
    box_size = max(4, min(14, safe_int(request.args.get('size'), 8)))
    b64 = generate_qr_b64(locatie_qr_code(loc), box_size=box_size, border=2)
    import base64 as _b64
    buf = io.BytesIO(_b64.b64decode(b64))
    return send_file(buf, mimetype='image/png', download_name=f'QR_LOC_{secure_filename(loc) or "bak"}.png')


@bp.route('/api/warehouse/barcode/<int:item_id>')
@login_required
def warehouse_barcode(item_id):
    import base64 as _b64
    item = _wh_find_item_by_id(item_id)
    if not item:
        return jsonify({'error': 'Not found'}), 404
    code_str = clean_field(item.barcode) or clean_field(item.supplier_part_number) or item_qr_code(item)
    b64 = generate_barcode_b64(code_str)
    buf = io.BytesIO(_b64.b64decode(b64))
    return send_file(buf, mimetype='image/png', download_name=f'BAR_{item_qr_code(item)}.png')


@bp.route('/api/warehouse/scan', methods=['POST'])
@login_required
def warehouse_scan():
    data = request.get_json(silent=True) or {}
    code = data.get('code', '')
    if not isinstance(code, str) or not code.strip():
        return jsonify({'found': False, 'result_type': 'not_found', 'code': ''}), 400
    raw = code.strip()
    cleaned = clean_scan_text(raw)
    show_price = _show_wh_price()
    can_edit = can_edit_warehouse()
    kind, val = parse_scan_code(raw)

    # 0. Machine QR accidentally scanned in warehouse scanner
    if kind == 'machine_id':
        m = db.session.get(Machine, val)
        if m:
            return jsonify({
                'found': False,
                'result_type': 'machine',
                'code': raw,
                'machine_id': m.id,
                'machine_name': m.name,
                'message': f'Dit is een machine-QR ({m.name}), geen magazijnartikel.',
            })

    # 1. Explicit Location QR (LOC:... or JSON warehouse_location)
    if kind == 'location':
        if not val:
            return jsonify({'found': False, 'result_type': 'not_found', 'code': raw})
        canonical, items = _wh_items_in_location(val)
        if not items and _is_planner_code('location', val):
            return jsonify({
                'found': False,
                'result_type': 'planner_only',
                'code': raw,
                'message': f'Locatie {val} hoort bij het magazijn van de planning (CM / Inkomende frigo), niet bij Magazijn Techniek (MT).',
            })
        return jsonify({
            'found': True,
            'result_type': 'location',
            'locatie': canonical,
            'count': len(items),
            'items': [serialize_item(i, show_price=show_price) for i in items],
            'can_edit': can_edit,
        })

    # 2. Explicit Item ID (W00012, WH:12, legacy JSON warehouse_item, legacy URL)
    if kind == 'item_id':
        item = _wh_find_item_by_id(val)
        if item:
            return jsonify({
                'found': True,
                'result_type': 'item',
                'id': item.id,
                'name': item.naam,
                'category': item.categorie or '',
                'quantity': item.hoeveelheid,
                'unit': item.eenheid or 'st',
                'available': float(item.hoeveelheid or 0) > 0,
                'item': serialize_item(item, show_price=show_price),
                'same_location_items': _wh_same_location_items(item, show_price),
                'can_edit': can_edit,
            })
        if _is_planner_code('item_id', val):
            return jsonify({
                'found': False,
                'result_type': 'planner_only',
                'code': raw,
                'message': f'Code {raw} hoort bij het magazijn van de planning (CM / Inkomende frigo), niet bij Magazijn Techniek (MT).',
            })
        return jsonify({
            'found': False,
            'result_type': 'not_found',
            'code': raw,
            'hint': f'Code {raw} (ID {val}) bestaat niet in de huidige magazijndatabase. Mogelijk een oude of verwijderde code.',
        })

    # 3. Plain text / industrial barcode / multi-line supplier QR
    val_str = val
    all_visible = _wh_all_visible()

    def _item_resp(item):
        return jsonify({
            'found': True,
            'result_type': 'item',
            'id': item.id,
            'name': item.naam,
            'category': item.categorie or '',
            'quantity': item.hoeveelheid,
            'unit': item.eenheid or 'st',
            'available': float(item.hoeveelheid or 0) > 0,
            'item': serialize_item(item, show_price=show_price),
            'same_location_items': _wh_same_location_items(item, show_price),
            'can_edit': can_edit,
        })

    def _multi_resp(found_items):
        return jsonify({
            'found': True,
            'result_type': 'multiple',
            'query': raw,
            'count': len(found_items),
            'items': [serialize_item(i, show_price=show_price) for i in found_items[:30]],
            'can_edit': can_edit,
        })

    # 3a. Exact / variant / GS1 / leading-zero / split-SPN match on full code
    exact_items = _match_single_token_exact(val_str, all_visible)
    if len(exact_items) == 1:
        return _item_resp(exact_items[0])
    if len(exact_items) > 1:
        return _multi_resp(exact_items)

    # 3b. Exact / normalized match on locatie (supports "MT-5-5-4", "MT-5 5 4", legacy plain box QRs)
    loc_hit = _match_location_exact(val_str, all_visible)
    if loc_hit:
        _, loc_items = _wh_items_in_location(loc_hit)
        return jsonify({
            'found': True,
            'result_type': 'location',
            'locatie': loc_hit,
            'count': len(loc_items),
            'items': [serialize_item(i, show_price=show_price) for i in loc_items],
            'can_edit': can_edit,
        })

    # 3c. Name exact match (case-insensitive, whitespace-normalized — e.g. "Omron\nE2E-X10MY2" -> "Omron E2E-X10MY2")
    joined_lines = ' '.join(ln.strip() for ln in cleaned.split('\n') if ln.strip())
    norm_ws = ' '.join(joined_lines.lower().split())
    if norm_ws:
        name_exact = [i for i in all_visible if i.naam and ' '.join(i.naam.lower().split()) == norm_ws]
        if len(name_exact) == 1:
            return _item_resp(name_exact[0])
        if len(name_exact) > 1:
            return _multi_resp(name_exact)

    # 3d. Multi-line QR / supplier label parsing (e.g. "IFM electronic\nIFM204\nS/N 12345")
    lines = [ln.strip() for ln in cleaned.split('\n') if ln.strip()]
    if len(lines) > 1:
        # Prefer longest/most-specific lines first (part numbers / barcodes / models)
        for ln in sorted(lines, key=len, reverse=True):
            ln_hits = _match_single_token_exact(ln, all_visible)
            if len(ln_hits) == 1:
                return _item_resp(ln_hits[0])
            if len(ln_hits) > 1:
                return _multi_resp(ln_hits)
            ln_loc = _match_location_exact(ln, all_visible)
            if ln_loc:
                _, loc_items = _wh_items_in_location(ln_loc)
                return jsonify({
                    'found': True,
                    'result_type': 'location',
                    'locatie': ln_loc,
                    'count': len(loc_items),
                    'items': [serialize_item(i, show_price=show_price) for i in loc_items],
                    'can_edit': can_edit,
                })
        # Also check tokens inside lines
        for ln in lines:
            for tok in re.split(r'[\s,;|]+', ln):
                if len(tok) >= 4:
                    tok_hits = _match_single_token_exact(tok, all_visible)
                    if len(tok_hits) == 1:
                        return _item_resp(tok_hits[0])

    # 3e. Partial search across all warehouse fields (including stripped prefix & joined lines)
    candidates_q = []
    for q_cand in (val_str, strip_code_prefixes(val_str), joined_lines):
        if q_cand and q_cand.lower() not in {x.lower() for x in candidates_q}:
            candidates_q.append(q_cand)

    partial_ids = []
    for q_cand in candidates_q:
        ql = q_cand.lower()
        qc = compact_alnum(q_cand)
        for i in all_visible:
            if i.id in partial_ids:
                continue
            if (
                (i.naam and ql in i.naam.lower())
                or (i.supplier_part_number and ql in i.supplier_part_number.lower())
                or (i.serial_number and ql in i.serial_number.lower())
                or (i.barcode and ql in i.barcode.lower())
                or (i.locatie and clean_locatie(i.locatie) and ql in clean_locatie(i.locatie).lower())
                or (i.categorie and ql in i.categorie.lower())
                or (i.consumable_subtype and ql in i.consumable_subtype.lower())
                or (i.description and ql in i.description.lower())
                or (len(qc) >= 5 and i.supplier_part_number and qc in compact_alnum(i.supplier_part_number))
            ):
                partial_ids.append(i.id)
    partial = [i for i in all_visible if i.id in partial_ids]

    if len(partial) == 1:
        return _item_resp(partial[0])
    if len(partial) > 1:
        return _multi_resp(partial)

    # 3f. Check if it's a machine code (e.g. M00005)
    if re.match(r'^M\d{3,6}$', cleaned, re.IGNORECASE):
        m = db.session.get(Machine, int(cleaned[1:]))
        if m:
            return jsonify({
                'found': False,
                'result_type': 'machine',
                'code': raw,
                'machine_id': m.id,
                'machine_name': m.name,
                'message': f'Dit is een machine-code ({m.name}), geen magazijnartikel.',
            })

    # 3g. Check if it belongs to planner/factory warehouse
    if _is_planner_code('text', val_str):
        return jsonify({
            'found': False,
            'result_type': 'planner_only',
            'code': raw,
            'message': f'"{raw}" hoort bij het magazijn van de planning (CM / Inkomende frigo), niet bij Magazijn Techniek (MT).',
        })

    # 3h. Still not found — return helpful details + any fuzzy suggestions for partial tokens
    suggestions = []
    tokens = [t for t in re.split(r'[\s,;|]+', joined_lines) if len(t) >= 3]
    seen_s = set()
    for tok in sorted(tokens, key=len, reverse=True)[:4]:
        tl = tok.lower()
        for i in all_visible:
            if i.id in seen_s:
                continue
            if (i.naam and tl in i.naam.lower()) or (i.supplier_part_number and tl in i.supplier_part_number.lower()) or (i.locatie and tl in clean_locatie(i.locatie).lower()):
                seen_s.add(i.id)
                suggestions.append(serialize_item(i, show_price=show_price))
                if len(suggestions) >= 5:
                    break
        if len(suggestions) >= 5:
            break

    return jsonify({
        'found': False,
        'result_type': 'not_found',
        'code': raw,
        'cleaned_code': cleaned,
        'suggestions': suggestions,
    })


@bp.route('/api/warehouse/move', methods=['POST'])
@login_required
@role_required('admin', 'director', 'technician')
@director_only()
def warehouse_api_move():
    """Fast in/out stock movement directly from scanner, item passport, or location view."""
    from blueprints.warehouse import item_available_qty, _maybe_notify_low_stock, _maybe_auto_reorder_item
    from utils import resolve_user_id, safe_commit, log_audit
    from flask_babel import gettext as _gt

    data = request.get_json(silent=True) or {}
    item_id = safe_int(data.get('item_id'))
    mt = (data.get('type') or '').strip()
    qty = safe_float(data.get('quantity'), 0)
    note = (data.get('note') or '').strip()[:500]

    item = _wh_find_item_by_id(item_id)
    if not item:
        return jsonify({'ok': False, 'error': _gt('Item not found')}), 404
    oktopus_gid = get_oktopus_group_id()
    if oktopus_gid and not current_user.has_role('admin', 'director') and item.group_id != oktopus_gid:
        return jsonify({'ok': False, 'error': _gt('Access denied')}), 403
    if mt not in ('inkomend', 'uitgaand'):
        return jsonify({'ok': False, 'error': _gt('Invalid movement type')}), 400
    if qty <= 0:
        return jsonify({'ok': False, 'error': _gt('Quantity must be positive')}), 400
    if mt == 'uitgaand' and qty > item_available_qty(item):
        return jsonify({
            'ok': False,
            'error': f"{_gt('Insufficient stock!')} ({_gt('Available')}: {item_available_qty(item):g})",
        }), 400

    adjust_stock(
        item.id,
        qty if mt == 'inkomend' else -qty,
        mt=mt,
        opmerking=note or ('Scan in' if mt == 'inkomend' else 'Scan uit'),
        user_id=resolve_user_id(),
    )
    if not safe_commit():
        return jsonify({'ok': False, 'error': _gt('Movement failed. Please try again.')}), 500
    db.session.refresh(item)
    _maybe_notify_low_stock(item)
    auto_pr = _maybe_auto_reorder_item(item, user_id=resolve_user_id())
    if auto_pr:
        safe_commit()
    log_audit('warehouse_move_api', 'warehouse_item', item.id, f'{mt} {qty:g} {item.eenheid} {note}'.strip())
    return jsonify({
        'ok': True,
        'item_id': item.id,
        'quantity': float(item.hoeveelheid or 0),
        'minimum': float(item.minimum or 0),
        'unit': item.eenheid or 'st',
        'low_stock': bool((item.minimum or 0) > 0 and float(item.hoeveelheid or 0) <= float(item.minimum or 0)),
        'auto_request_id': auto_pr.id if auto_pr else None,
    })


@bp.route('/api/warehouse/qty', methods=['POST'])
@login_required
@role_required('admin', 'technician')
@director_only()
def warehouse_api_qty():
    """Alias for quick inline quantity edit in warehouse list."""
    from blueprints.warehouse import warehouse_qty_update
    return warehouse_qty_update()


@bp.route('/api/translate', methods=['POST'])
@login_required
def api_translate():
    data = request.get_json()
    if not data or 'text' not in data:
        return jsonify({'error': 'No text provided'}), 400
    text = data['text']
    target = data.get('target', g.lang)
    translated = translate_text(text, target)
    return jsonify({'translated': translated, 'original': text})


@bp.route('/api/search')
@login_required
def api_search():
    from sqlalchemy.orm import joinedload
    from security import filter_machines_for_user, is_floor_user, is_mechanic, is_architect_user
    from utils import user_has_section_access, resolve_user_id
    q = request.args.get('q', '').strip()
    if not q or len(q) < 2:
        return jsonify({'results': []})
    like = f'%{sanitize_like(q)}%'
    is_priv = current_user.has_role('admin', 'director')
    is_mech = is_mechanic()
    is_fl = is_floor_user()
    is_arch = is_architect_user()
    results = []
    limit = 20

    if not is_fl and user_has_section_access('machines'):
        machines = filter_machines_for_user(Machine.query).filter(
            (Machine.name.ilike(like, escape='\\')) |
            (Machine.serial_number.ilike(like, escape='\\')) |
            (Machine.description.ilike(like, escape='\\'))
        ).limit(5).all()
        for m in machines:
            results.append({
                'type': 'machine', 'icon': '⚙️', 'title': m.name,
                'subtitle': f'{m.machine_type or ""} {m.serial_number or ""}'.strip(),
                'url': f'/machines/{m.id}', 'status': m.status
            })

    if is_priv or is_mech or current_user.has_role('planner') or user_has_section_access('faults'):
        fq = FaultReport.query.options(joinedload(FaultReport.machine), joinedload(FaultReport.equipment)).filter(
            not_deleted(FaultReport),
            (FaultReport.title.ilike(like, escape='\\')) |
            (FaultReport.description.ilike(like, escape='\\'))
        )
        if is_fl:
            fq = fq.filter(FaultReport.reporter_id == (resolve_user_id() or -1))
        for f in fq.limit(5).all():
            results.append({
                'type': 'fault', 'icon': '⚠️', 'title': f.title,
                'subtitle': f'{getattr(f, "target_name", None) or (f.machine.name if f.machine else "")} - {f.priority}',
                'url': f'/faults/{f.id}', 'status': f.status
            })

    if not is_fl and not is_arch and not is_mech and user_has_section_access('orders'):
        orders = Opdracht.query.options(joinedload(Opdracht.verantwoordelijke)).filter(
            (Opdracht.nummer.ilike(like, escape='\\')) |
            (Opdracht.apparaat.ilike(like, escape='\\')) |
            (Opdracht.model.ilike(like, escape='\\')) |
            (Opdracht.serienummer.ilike(like, escape='\\'))
        ).limit(5).all()
        for o in orders:
            results.append({
                'type': 'order', 'icon': '📋', 'title': f'{o.nummer} - {o.apparaat}',
                'subtitle': f'{o.model or ""} | {o.verantwoordelijke.naam if o.verantwoordelijke else ""}',
                'url': f'/orders/{o.id}', 'status': o.status
            })

    if not is_fl and not is_arch and not current_user.has_role('planner') and (is_priv or is_mech or user_has_section_access('warehouse')):
        items = scope_warehouse_query(VoorraadItem.query, domain='all').filter(
            db.or_(
                (VoorraadItem.naam.ilike(like, escape='\\')) |
                (VoorraadItem.categorie.ilike(like, escape='\\')) |
                (VoorraadItem.supplier_part_number.ilike(like, escape='\\')) |
                (VoorraadItem.serial_number.ilike(like, escape='\\')) |
                (VoorraadItem.barcode.ilike(like, escape='\\')) |
                (VoorraadItem.locatie.ilike(like, escape='\\'))
            )
        ).limit(5).all()
        for i in items:
            loc = clean_locatie(i.locatie)
            parts_sub = []
            if loc:
                parts_sub.append(f'📍 {loc}')
            if clean_field(i.supplier_part_number):
                parts_sub.append(f'Art: {clean_field(i.supplier_part_number)}')
            if clean_field(i.serial_number):
                parts_sub.append(f'S/N: {clean_field(i.serial_number)}')
            parts_sub.append(f'{i.hoeveelheid:g} {i.eenheid or "st"}')
            results.append({
                'type': 'warehouse', 'icon': '📦', 'title': i.naam,
                'subtitle': ' · '.join(parts_sub),
                'url': f'/warehouse/{i.id}',
                'status': 'low' if (i.minimum or 0) and i.hoeveelheid <= i.minimum else 'ok'
            })

    if not is_fl and not is_arch and not current_user.has_role('planner') and user_has_section_access('clients'):
        clients = Verantwoordelijke.query.filter(
            (Verantwoordelijke.naam.ilike(like, escape='\\')) |
            (Verantwoordelijke.company.ilike(like, escape='\\')) |
            (Verantwoordelijke.telefoon.ilike(like, escape='\\')) |
            (Verantwoordelijke.email.ilike(like, escape='\\'))
        ).limit(5).all()
        for c in clients:
            results.append({
                'type': 'client', 'icon': '👤', 'title': c.naam,
                'subtitle': f'{c.company or ""} {c.telefoon or ""}'.strip(),
                'url': f'/responsible/{c.id}', 'status': 'active'
            })

    if is_priv:
        workers = Monteur.query.filter(
            (Monteur.naam.ilike(like, escape='\\')) |
            (Monteur.specialisatie.ilike(like, escape='\\'))
        ).limit(3).all()
        for w in workers:
            results.append({
                'type': 'worker', 'icon': '🔧', 'title': w.naam,
                'subtitle': w.specialisatie or '',
                'url': f'/workers/{w.id}/edit',
                'status': 'active' if w.actief else 'inactive'
            })
        contractors = Contractor.query.filter(
            (Contractor.company_name.ilike(like, escape='\\')) |
            (Contractor.service_type.ilike(like, escape='\\'))
        ).limit(3).all()
        for c in contractors:
            results.append({
                'type': 'contractor', 'icon': '🏢', 'title': c.company_name,
                'subtitle': c.service_type or '', 'url': f'/contractors/{c.id}',
                'status': 'active' if c.is_active else 'inactive'
            })

    if is_priv or is_mech or user_has_section_access('two'):
        tq = TechnicalWorkOrder.query.filter(
            (TechnicalWorkOrder.number.ilike(like, escape='\\')) |
            (TechnicalWorkOrder.description.ilike(like, escape='\\'))
        )
        if is_fl:
            tq = tq.filter(TechnicalWorkOrder.created_by == (resolve_user_id() or -1))
        for t in tq.limit(3).all():
            results.append({
                'type': 'two', 'icon': '🔧', 'title': t.number,
                'subtitle': t.description[:50] if t.description else '',
                'url': f'/two/{t.id}', 'status': t.status
            })

    if current_user.has_role('admin'):
        users = User.query.filter(
            (User.username.ilike(like, escape='\\')) |
            (User.display_name.ilike(like, escape='\\')) |
            (User.first_name.ilike(like, escape='\\')) |
            (User.last_name.ilike(like, escape='\\'))
        ).limit(3).all()
        for u in users:
            results.append({
                'type': 'user', 'icon': '👥', 'title': u.display_name or u.username,
                'subtitle': f'{u.role} | {u.username}', 'url': f'/users/{u.id}',
                'status': 'active' if u.is_active_user else 'inactive'
            })

    return jsonify({'results': results[:limit], 'total': len(results)})
