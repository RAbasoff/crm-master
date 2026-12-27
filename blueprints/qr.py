"""
qr blueprint
"""
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   jsonify, send_file, session, g)
from flask_login import login_required, current_user
from flask_babel import gettext as _
from werkzeug.utils import secure_filename
import os, io, json
import qrcode

from models import (db, Opdracht, Verantwoordelijke)
from utils import safe_int, sanitize_like

bp = Blueprint('qr', __name__)

@bp.route('/qr/scan')
@login_required
def qr_scan():
    return render_template('qr_scan.html')


@bp.route('/warehouse/scan')
@login_required
def warehouse_scan_page():
    """Dedicated warehouse barcode scanner"""
    return render_template('warehouse_scan.html')


@bp.route('/qr/generate/<int:order_id>')
@login_required
def qr_generate(order_id):
    order = Opdracht.query.get_or_404(order_id)
    data = {
        'type': 'opdracht',
        'id': order.id,
        'nummer': order.nummer,
        'apparaat': order.apparaat,
        'model': order.model or '',
        'serienummer': order.serienummer or '',
        'klant': order.verantwoordelijke.naam if order.verantwoordelijke else '',
        'status': order.status
    }
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(json.dumps(data, ensure_ascii=False))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', download_name=f'QR_{order.nummer}.png')


@bp.route('/qr/product', methods=['POST'])
@login_required
def qr_product():
    data = request.get_json()
    if not data:
        return jsonify({'error': 'Geen data'}), 400
    klant = None
    if data.get('klant'):
        klant = Verantwoordelijke.query.filter(Verantwoordelijke.naam.ilike(f"%{sanitize_like(data['klant'])}%")).first()
    if not klant and data.get('telefoon'):
        klant = Verantwoordelijke.query.filter(Verantwoordelijke.telefoon.like(f"%{sanitize_like(data['telefoon'])}%")).first()
    result = {
        'apparaat': data.get('apparaat', ''),
        'model': data.get('model', ''),
        'serienummer': data.get('serienummer', ''),
        'probleem': data.get('probleem', ''),
        'klant_id': klant.id if klant else None,
        'klant_naam': klant.naam if klant else data.get('klant', '')
    }
    return jsonify(result)


@bp.route('/api/qr/lookup', methods=['POST'])
@login_required
def qr_lookup():
    data = request.get_json(silent=True) or {}
    code = data.get('code', '')
    if not isinstance(code, str) or not code.strip():
        return jsonify({'error': 'Code is required'}), 400
    code = code.strip()
    try:
        parsed = json.loads(code)
        if isinstance(parsed, dict) and parsed.get('type') == 'opdracht':
            oid = safe_int(parsed.get('id'))
            order = db.session.get(Opdracht, oid) if oid else None
            if order:
                return jsonify({
                    'found': True, 'type': 'opdracht',
                    'id': order.id, 'nummer': order.nummer,
                    'apparaat': order.apparaat, 'model': order.model,
                    'klant': order.verantwoordelijke.naam if order.verantwoordelijke else '', 'status': order.status,
                    'totaal': order.totaal
                })
    except (json.JSONDecodeError, AttributeError):
        pass
    order = Opdracht.query.filter_by(serienummer=code).order_by(Opdracht.aangemaakt.desc()).first()
    if order:
        return jsonify({
            'found': True, 'type': 'serienummer',
            'id': order.id, 'nummer': order.nummer,
            'apparaat': order.apparaat, 'model': order.model,
            'klant': order.verantwoordelijke.naam if order.verantwoordelijke else '', 'status': order.status
        })
    klant = Verantwoordelijke.query.filter(Verantwoordelijke.telefoon.like(f"%{sanitize_like(code)}%", escape='\\')).first()
    if klant:
        orders = Opdracht.query.filter_by(responsible_id=klant.id).order_by(Opdracht.aangemaakt.desc()).limit(5).all()
        return jsonify({
            'found': True, 'type': 'klant',
            'klant': klant.naam, 'telefoon': klant.telefoon,
            'orders': [{'id': o.id, 'nummer': o.nummer, 'apparaat': o.apparaat, 'status': o.status} for o in orders]
        })
    # Also search warehouse (items and locations) with the same smart matching as /api/warehouse/scan
    try:
        from models import VoorraadItem
        from blueprints.warehouse_helpers import (
            parse_scan_code, clean_locatie, clean_field, scope_warehouse_query,
            clean_scan_text, strip_code_prefixes, code_variants,
        )
        from blueprints.api import _match_single_token_exact, _match_location_exact
        kind, val = parse_scan_code(code)
        wh_all = scope_warehouse_query(VoorraadItem.query, domain='all').order_by(VoorraadItem.naam).all()
        if kind == 'item_id':
            it = next((x for x in wh_all if x.id == val), None)
            if it:
                return jsonify({
                    'found': True, 'type': 'warehouse_item',
                    'id': it.id, 'name': it.naam, 'locatie': clean_locatie(it.locatie),
                    'spn': clean_field(it.supplier_part_number), 'serial_number': clean_field(it.serial_number),
                    'categorie': clean_field(it.categorie), 'quantity': float(it.hoeveelheid or 0),
                    'unit': it.eenheid or 'st',
                })
        elif kind == 'location':
            canonical, loc_items = _wh_loc = (val, [x for x in wh_all if clean_locatie(x.locatie).lower() == (val or '').lower()])
            if not loc_items and val:
                loc_hit = _match_location_exact(val, wh_all)
                if loc_hit:
                    canonical = loc_hit
                    loc_items = [x for x in wh_all if clean_locatie(x.locatie).lower() == loc_hit.lower()]
            if loc_items:
                return jsonify({
                    'found': True, 'type': 'warehouse_location',
                    'locatie': clean_locatie(loc_items[0].locatie), 'count': len(loc_items),
                    'items': [{'id': x.id, 'name': x.naam, 'quantity': float(x.hoeveelheid or 0), 'unit': x.eenheid or 'st'} for x in loc_items[:20]],
                })
        else:
            cleaned_v = clean_scan_text(code)
            wh_hits = _match_single_token_exact(val, wh_all)
            if not wh_hits and '\n' in cleaned_v:
                for ln in sorted([l.strip() for l in cleaned_v.split('\n') if l.strip()], key=len, reverse=True):
                    wh_hits = _match_single_token_exact(ln, wh_all)
                    if wh_hits:
                        break
            if len(wh_hits) >= 1:
                it = wh_hits[0]
                return jsonify({
                    'found': True, 'type': 'warehouse_item',
                    'id': it.id, 'name': it.naam, 'locatie': clean_locatie(it.locatie),
                    'spn': clean_field(it.supplier_part_number), 'serial_number': clean_field(it.serial_number),
                    'barcode': clean_field(it.barcode),
                    'categorie': clean_field(it.categorie), 'quantity': float(it.hoeveelheid or 0),
                    'unit': it.eenheid or 'st',
                })
            loc_hit = _match_location_exact(val, wh_all)
            if loc_hit:
                loc_items = [x for x in wh_all if clean_locatie(x.locatie).lower() == loc_hit.lower()]
                return jsonify({
                    'found': True, 'type': 'warehouse_location',
                    'locatie': loc_hit, 'count': len(loc_items),
                    'items': [{'id': x.id, 'name': x.naam, 'quantity': float(x.hoeveelheid or 0), 'unit': x.eenheid or 'st'} for x in loc_items[:20]],
                })
            ql = strip_code_prefixes(val).lower()
            norm_ws = ' '.join(cleaned_v.lower().split())
            part = [x for x in wh_all if (x.naam and (ql in x.naam.lower() or norm_ws == ' '.join(x.naam.lower().split()))) or (x.supplier_part_number and ql in x.supplier_part_number.lower())]
            if len(part) == 1:
                it = part[0]
                return jsonify({
                    'found': True, 'type': 'warehouse_item',
                    'id': it.id, 'name': it.naam, 'locatie': clean_locatie(it.locatie),
                    'spn': clean_field(it.supplier_part_number), 'serial_number': clean_field(it.serial_number),
                    'categorie': clean_field(it.categorie), 'quantity': float(it.hoeveelheid or 0),
                    'unit': it.eenheid or 'st',
                })
    except Exception:
        pass
    return jsonify({'found': False, 'code': code})
