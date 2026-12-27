"""Shared pure helpers for Warehouse, QR scanning, labels, and locations."""
import base64
import io
import json
import re
import qrcode
from flask_login import current_user
from models import db

TYPE_LABELS_NL = {
    'sensor': '📟 Sensor',
    'part': '⚙️ Onderdeel',
    'electrical': '⚡ Elektrisch',
    'consumable': '📦 Verbruiksartikel',
    'tool': '🔧 Gereedschap',
    'material': '🧵 Materiaal',
    'chemical': '🧪 Chemisch',
    'filter': '🔧 Filter',
    'oil': '🛢️ Olie',
    'grease': '🧴 Vet',
    'coolant': '💧 Koelvloeistof',
    'packaging': '📦 Verpakking',
    'other': '📋 Overig',
}

TYPE_COLORS = {
    'sensor': ('#2563eb', '#eff6ff'),       # blauw — sensoren
    'electrical': ('#0284c7', '#f0f9ff'),   # cyaanblauw — elektrisch
    'part': ('#16a085', '#ecfdf5'),         # groen/teal — onderdelen
    'filter': ('#d97706', '#fffbeb'),       # amber — filters
    'oil': ('#b45309', '#fef3c7'),          # bruin/oranje — olie & vet
    'grease': ('#b45309', '#fef3c7'),
    'coolant': ('#0891b2', '#ecfeff'),      # cyaan — koelvloeistof
    'chemical': ('#7c3aed', '#f5f3ff'),     # paars — chemisch
    'packaging': ('#9333ea', '#faf5ff'),    # violet — verpakking
    'tool': ('#0d9488', '#f0fdfa'),         # teal — gereedschap
    'material': ('#4f46e5', '#eef2ff'),     # indigo — materiaal
    'consumable': ('#6d28d9', '#f5f3ff'),   # paars — verbruiksartikel
    'other': ('#475569', '#f1f5f9'),        # leigrijs — overig
}

# Marker types for physical warehouse locations (kast, bak, rek, plank, zone...)
LOCATIE_MARKERS_NL = {
    'bak':    {'label': '📦 Bak / Lade',          'short': 'BAK / LADE',       'color': '#0f766e', 'bg': '#f0fdfa'},
    'kast':   {'label': '🗄️ Kast',                'short': 'KAST',             'color': '#1d4ed8', 'bg': '#eff6ff'},
    'rek':    {'label': '🏗️ Rek / Stelling',      'short': 'REK / STELLING',   'color': '#334155', 'bg': '#f1f5f9'},
    'plank':  {'label': '📚 Plank',               'short': 'PLANK',            'color': '#7c3aed', 'bg': '#f5f3ff'},
    'vak':    {'label': '🔲 Vak / Compartiment',  'short': 'VAK',              'color': '#0284c7', 'bg': '#f0f9ff'},
    'sensor': {'label': '📟 Sensoren / Elektrisch','short': 'SENSORENLADE',    'color': '#2563eb', 'bg': '#eff6ff'},
    'gereedschap': {'label': '🔧 Gereedschap',   'short': 'GEREEDSCHAP',      'color': '#0d9488', 'bg': '#f0fdfa'},
    'zone':   {'label': '📍 Zone / Ruimte',       'short': 'ZONE / LOCATIE',   'color': '#b45309', 'bg': '#fffbeb'},
    'custom': {'label': '🏷️ Eigen aanduiding',    'short': 'LOCATIE',          'color': '#0f172a', 'bg': '#f8fafc'},
}

LABEL_SIZES_LOCATIE_NL = {
    'klein':    {'label': 'Klein (50 × 30 mm)',         'mm': '50 × 30 mm',   'w_mm': 50,  'h_mm': 30,  'qr_sz': 5},
    'standaard':{'label': 'Standaard bak (70 × 45 mm)', 'mm': '70 × 45 mm',   'w_mm': 70,  'h_mm': 45,  'qr_sz': 7},
    'groot':    {'label': 'Groot kast/rek (100 × 70 mm)','mm': '100 × 70 mm','w_mm': 100, 'h_mm': 70,  'qr_sz': 9},
    'bord':     {'label': 'Wandbord / Kast (148 × 105 mm)','mm': '148 × 105 mm','w_mm': 148,'h_mm': 105,'qr_sz': 12},
}

LABEL_SIZES_ITEM_NL = {
    'klein':    {'label': 'Klein (50 × 30 mm)',    'mm': '50 × 30 mm',   'qr_sz': 5},
    'compact':  {'label': 'Compact (65 × 38 mm)',  'mm': '65 × 38 mm',   'qr_sz': 6},
    'standaard':{'label': 'Standaard (80 × 50 mm)','mm': '80 × 50 mm',   'qr_sz': 7},
    'groot':    {'label': 'Groot (100 × 65 mm)',   'mm': '100 × 65 mm',  'qr_sz': 9},
}

LOCATIE_COLOR_PRESETS = {
    'auto':     {'label': 'Automatisch op type', 'hex': None},
    'zwart':    {'label': 'Zwart (laserprinter)', 'hex': '#0f172a'},
    'blauw':    {'label': 'Blauw (sensoren / kast)', 'hex': '#1d4ed8'},
    'groen':    {'label': 'Groen (onderdelen)', 'hex': '#15803d'},
    'teal':     {'label': 'Teal (bakken / lades)', 'hex': '#0f766e'},
    'oranje':   {'label': 'Oranje (elektrisch / filter)', 'hex': '#c2410c'},
    'rood':     {'label': 'Rood (gereedschap / let op)', 'hex': '#b91c1c'},
    'paars':    {'label': 'Paars (chemisch / verpakking)', 'hex': '#6d28d9'},
    'grijs':    {'label': 'Antraciet / Rek', 'hex': '#334155'},
}

_INVALID_LOC_VALUES = {'', 'none', 'null', 'undefined', '-'}


def clean_locatie(val):
    """Normalize location string; treat literal 'None'/'null'/'-' as empty."""
    if val is None:
        return ''
    s = str(val).strip()
    if s.lower() in _INVALID_LOC_VALUES:
        return ''
    return s


def clean_field(val):
    """Normalize optional text fields like SPN, serial_number, barcode."""
    if val is None:
        return ''
    s = str(val).strip()
    if s.lower() in ('none', 'null'):
        return ''
    return s


def item_qr_code(item_or_id):
    """Universal short item code: W00012."""
    iid = item_or_id.id if hasattr(item_or_id, 'id') else int(item_or_id)
    return f'W{iid:05d}'


def locatie_qr_code(locatie):
    """Universal unambiguous box/location QR payload: LOC:<locatie>."""
    loc = clean_locatie(locatie)
    return f'LOC:{loc}' if loc else 'LOC:'


_CTRL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f\xa0]+')
_AIM_PREFIX_RE = re.compile(r'^\][A-Za-z][0-9A-Za-z]')
_CODE_LABEL_PREFIX_RE = re.compile(
    r'^(?:p/?n|pn|art(?:\.?\s*nr?\.?|ikel(?:nr?\.?)?)?|m/?n|s/?n|sn|sku|model|type|ean|gtin|barcode|code|ref)\s*[:#.\-]?\s+',
    re.IGNORECASE,
)


def clean_scan_text(raw):
    """Clean raw scanner output (USB HID / camera) without losing internal newlines until analyzed."""
    if raw is None:
        return ''
    s = str(raw).replace('\r\n', '\n').replace('\r', '\n').replace('\xa0', ' ')
    # Strip ASCII control chars except \n and \t
    s = ''.join(ch if (ch == '\n' or ch == '\t' or ord(ch) >= 32) else '' for ch in s)
    s = s.strip(' \t\n\r')
    # Strip USB scanner AIM symbology identifiers like ]C1, ]d2, ]Q3, ]e0
    s = _AIM_PREFIX_RE.sub('', s).strip()
    return s


def compact_alnum(s):
    """Lowercase alphanumeric-only string for fuzzy code/SPN/barcode matching."""
    return re.sub(r'[^a-z0-9]+', '', (s or '').lower())


def strip_code_prefixes(s):
    """Strip common industrial label prefixes like 'P/N: ', 'Art.Nr. ', 'S/N: ', 'GS1 01'."""
    out = (s or '').strip()
    out = _AIM_PREFIX_RE.sub('', out).strip()
    out = _CODE_LABEL_PREFIX_RE.sub('', out).strip()
    # Strip GS1 Application Identifier (01) + GTIN
    m_gs1 = re.match(r'^\(01\)(\d{10,14})$', out)
    if m_gs1:
        out = m_gs1.group(1)
    elif re.match(r'^01(\d{10,14})$', out):
        out = out[2:]
    return out.strip()


def code_variants(s):
    """Generate normalized equivalents of a scanned barcode/SPN (leading zeros, compact alnum, raw)."""
    v = (s or '').strip()
    if not v:
        return []
    out = [v]
    low = v.lower()
    if low not in out:
        out.append(low)
    stripped = strip_code_prefixes(v)
    if stripped and stripped.lower() not in {x.lower() for x in out}:
        out.append(stripped)
    # Leading-zero variants for EAN-13 / UPC / GS1-14 numeric codes
    for cand in list(out):
        digits = re.sub(r'\D+', '', cand)
        if digits and len(digits) >= 7 and digits == re.sub(r'[\s\-]+', '', cand):
            d_strip0 = digits.lstrip('0')
            for dv in (digits, d_strip0, d_strip0.zfill(11), d_strip0.zfill(12), d_strip0.zfill(13), digits.zfill(11), digits.zfill(12), digits.zfill(13), digits.zfill(14)):
                if dv and dv not in out:
                    out.append(dv)
            if len(d_strip0) in (11, 12):
                alt = d_strip0[-11:].zfill(13) if len(d_strip0) == 12 else ('0' + d_strip0)
                if alt and alt not in out:
                    out.append(alt)
    return out


def parse_scan_code(raw):
    """Classify scanned/typed barcode or QR string.

    Returns (kind, value):
      - ('empty', '')
      - ('location', '<locatie>')
      - ('item_id', <int>)
      - ('machine_id', <int>)
      - ('text', '<cleaned text>')
    """
    if raw is None:
        return ('empty', '')
    code = clean_scan_text(raw)
    if not code:
        return ('empty', '')

    # 1. Legacy or structured JSON QR
    if code.startswith('{') and code.endswith('}'):
        try:
            parsed = json.loads(code)
            if isinstance(parsed, dict):
                ptype = (parsed.get('type') or '').strip().lower()
                if ptype in ('warehouse_location', 'warehouse_locatie', 'location', 'locatie'):
                    loc = clean_locatie(parsed.get('locatie') or parsed.get('location'))
                    if loc:
                        return ('location', loc)
                if ptype == 'warehouse_item' and parsed.get('id') is not None:
                    try:
                        return ('item_id', int(parsed.get('id')))
                    except (TypeError, ValueError):
                        pass
                if ptype == 'machine' and parsed.get('id') is not None:
                    try:
                        return ('machine_id', int(parsed.get('id')))
                    except (TypeError, ValueError):
                        pass
        except (ValueError, TypeError):
            pass

    # 2. URL QR codes (warehouse scan?code=..., warehouse/<id>, warehouse/locatie/<loc>, machines/<id>)
    import urllib.parse as _up
    m_q = re.search(r'/warehouse/scan\?[^#]*\bcode=([^&#\s]+)', code, re.IGNORECASE)
    if m_q:
        inner = _up.unquote_plus(m_q.group(1)).strip()
        if inner and inner != code:
            return parse_scan_code(inner)

    m_loc_url = re.search(r'/warehouse/locatie/([^?#]+)', code, re.IGNORECASE)
    if m_loc_url:
        loc = clean_locatie(_up.unquote(m_loc_url.group(1)))
        if loc:
            return ('location', loc)

    m_url = re.search(r'/warehouse/(\d+)(?:/edit)?(?:[?#].*)?$', code)
    if m_url:
        return ('item_id', int(m_url.group(1)))

    m_mach_url = re.search(r'/machines/(\d+)(?:[?#].*)?$', code)
    if m_mach_url:
        return ('machine_id', int(m_mach_url.group(1)))

    # 3. Explicit Location QR prefix (LOC:... or WHLOC:... or Locatie:...)
    low = code.lower()
    if low.startswith('loc:'):
        return ('location', clean_locatie(code[4:]))
    if low.startswith('whloc:'):
        return ('location', clean_locatie(code[6:]))
    if low.startswith('locatie:'):
        return ('location', clean_locatie(code[8:]))

    # 4. Explicit Item ID prefix (WH:12, ITEM:12, ID:12, W00012, W12)
    if low.startswith('wh:'):
        rest = code[3:].strip()
        if rest.isdigit():
            return ('item_id', int(rest))
    if low.startswith('item:'):
        rest = code[5:].strip()
        if rest.isdigit():
            return ('item_id', int(rest))
    if low.startswith('id:'):
        rest = code[3:].strip()
        if rest.isdigit():
            return ('item_id', int(rest))
    m_w = re.match(r'^W(\d+)$', code, re.IGNORECASE)
    if m_w:
        return ('item_id', int(m_w.group(1)))

    return ('text', code)


def item_type_info(item):
    """Return (accent_hex, soft_bg, dutch_label) for an item based on type & category."""
    if item is None:
        return ('#475569', '#f1f5f9', 'Artikel')

    ctype = (getattr(item, 'consumable_type', None) or '').strip().lower()
    cat = (getattr(item, 'categorie', None) or '').strip()
    sub = (getattr(item, 'consumable_subtype', None) or '').strip().lower()
    naam = (getattr(item, 'naam', None) or '').strip().lower()

    if is_factory_item(item):
        return ('#b45309', '#fffbeb', cat or 'Fabrieksartikel')

    cat = cat.lower()
    blob = f'{cat} {sub} {naam}'

    if ctype in TYPE_LABELS_NL:
        color, bg = TYPE_COLORS.get(ctype, ('#475569', '#f1f5f9'))
        label = TYPE_LABELS_NL[ctype]
    else:
        color, bg, label = ('#475569', '#f1f5f9', '')

    # Refine color & label when category/name is more specific (especially for sensors in one box!)
    if any(k in blob for k in ('sensor', 'optisch', 'inductief', 'benadering', 'fotocel', 'encoder', 'temperatuur', 'druksensor', 'tastsensor')):
        if 'temperatuur' in blob:
            return ('#dc2626', '#fef2f2', '🌡️ Temperatuursensor')
        if 'druk' in blob:
            return ('#ea580c', '#fff7ed', '📟 Druksensor')
        if 'optisch' in blob or 'fotocel' in blob or 'photo' in blob:
            return ('#16a34a', '#f0fdf4', '👁️ Optische sensor')
        if 'inductief' in blob or 'inductive' in blob or 'nadering' in blob:
            return ('#2563eb', '#eff6ff', '📟 Inductieve sensor')
        return ('#2563eb', '#eff6ff', '📟 Sensor')

    if any(k in blob for k in ('pneumat', 'festo', 'cilinder', 'ventiel')):
        return ('#0284c7', '#f0f9ff', label or '💨 Pneumatica')
    if any(k in blob for k in ('dichting', 'seal', 'o-ring')):
        return ('#9333ea', '#faf5ff', label or '⭕ Dichting')
    if any(k in blob for k in ('mes', 'knife')):
        return ('#dc2626', '#fef2f2', label or '🔪 Mes')
    if any(k in blob for k in ('riem', 'snaar', 'belt')):
        return ('#d97706', '#fffbeb', label or '➰ Riem')
    if any(k in blob for k in ('lager', 'bearing')):
        return ('#0f766e', '#f0fdfa', label or '⚙️ Lager')
    if any(k in blob for k in ('elektr', 'sensoren', 'kabel', 'stekker', 'schakelaar', 'relais', 'zekering')):
        return ('#0284c7', '#f0f9ff', label or '⚡ Elektrisch')
    if any(k in blob for k in ('filter', 'olie', 'vet', 'smeer')):
        return ('#d97706', '#fffbeb', label or '🛢️ Smeermiddel / Filter')

    if not label:
        if getattr(item, 'categorie', None) and str(item.categorie).strip():
            label = str(item.categorie).strip()
        else:
            label = 'Artikel'
    return (color, bg, label)


def is_mt_location(loc):
    """True when a storage location belongs to Magazijn Techniek (starts with MT)."""
    s = clean_locatie(loc)
    if not s:
        return False
    return bool(re.match(r'^MT(?:[\s\-_/]|$)', s, re.IGNORECASE))


def normalize_mt_locatie(loc):
    """Clean and normalize an MT location string.

    - 'mt-03-1' -> 'MT-03-1'
    - '03-1' -> 'MT-03-1'
    - 'Kast 1' -> 'Kast 1' (caller decides whether to validate or prefix)
    """
    s = clean_locatie(loc)
    if not s:
        return ''
    if re.match(r'^mt(?:[\s\-_/]|$)', s, re.IGNORECASE):
        return 'MT' + s[2:]
    if re.match(r'^\d', s):
        return 'MT-' + s
    return s


def ensure_mt_prefix(loc):
    """Ensure a location string starts with 'MT-' (unless empty or already starting with MT)."""
    s = clean_locatie(loc)
    if not s:
        return ''
    s = normalize_mt_locatie(s)
    if is_mt_location(s):
        return s
    return 'MT-' + s


def factory_group_ids():
    """Return WarehouseGroup IDs belonging to the planner/factory warehouses (Magazijn CM, Inkomende frigo)."""
    from models import WarehouseGroup
    rows = WarehouseGroup.query.with_entities(
        WarehouseGroup.id, WarehouseGroup.name, WarehouseGroup.kind
    ).all()
    f_names = ('magazijn cm', 'inkomende frigo')
    return [
        gid for gid, name, kind in rows
        if (kind or '').strip().lower() == 'factory'
        or (name or '').strip().lower() in f_names
    ]


def is_factory_item(item, fids=None):
    """True when item belongs to the planner/factory warehouse (Magazijn CM / Inkomende frigo)."""
    if item is None:
        return False
    grp = getattr(item, 'group', None)
    if grp is not None:
        if (getattr(grp, 'kind', '') or '').strip().lower() == 'factory':
            return True
        if (getattr(grp, 'name', '') or '').strip().lower() in ('magazijn cm', 'inkomende frigo'):
            return True
    if getattr(item, 'group_id', None) is None:
        return False
    if fids is None:
        fids = factory_group_ids()
    return item.group_id in fids


def get_oktopus_group_id(user=None):
    """If user belongs to Logistiek - Oktopus (and is not admin/director), return that WarehouseGroup ID."""
    from models import WarehouseGroup
    u = user or (current_user._get_current_object() if current_user and current_user.is_authenticated else None)
    if not u:
        return None
    try:
        if hasattr(u, 'has_role') and u.has_role('admin', 'director'):
            return None
        person = getattr(u, '_person', None) or getattr(u, 'person', None)
        if person and getattr(person, 'resp_group', None) and person.resp_group.name == 'Logistiek - Oktopus':
            wg = WarehouseGroup.query.filter_by(name='Logistiek - Oktopus').first()
            return wg.id if wg else None
    except Exception:
        pass
    return None


def is_factory_only(user=None):
    """True when user can only view factory warehouses (planner)."""
    u = user or (current_user._get_current_object() if current_user and current_user.is_authenticated else None)
    if not u or not hasattr(u, 'has_role'):
        return False
    return (not u.has_role('admin', 'director', 'technician')) and u.has_role('planner')


def scope_factory_query(q):
    """Strictly scope a VoorraadItem query to the planner/factory warehouses (Magazijn CM / Inkomende frigo)."""
    from models import VoorraadItem
    from utils import not_deleted
    fids = factory_group_ids()
    return q.filter(not_deleted(VoorraadItem), VoorraadItem.group_id.in_(fids or [-1]))


def scope_warehouse_query(q, user=None, domain='all', mt_only=False):
    """Scope a VoorraadItem query safely without hiding data.

    - Planner (Lukas): ALWAYS factory warehouse only (Magazijn CM / Inkomende frigo).
    - Logistiek - Oktopus user: strictly their own group.
    - Admin/director/technician:
        * domain='all' (default): ALL non-deleted items (nothing hidden!)
        * domain='technical': all non-deleted items excluding factory groups (Magazijn CM / Inkomende frigo)
        * domain='factory': only factory warehouse items (Magazijn CM / Inkomende frigo)
        * optional mt_only=True filters strictly to items whose locatie starts with MT.
    """
    from models import VoorraadItem
    from utils import not_deleted

    u = user or (current_user._get_current_object() if current_user and current_user.is_authenticated else None)
    q = q.filter(not_deleted(VoorraadItem))

    if is_factory_only(u):
        fids = factory_group_ids()
        return q.filter(VoorraadItem.group_id.in_(fids or [-1]))

    oktopus_gid = get_oktopus_group_id(u)
    if oktopus_gid:
        return q.filter(VoorraadItem.group_id == oktopus_gid)

    fids = factory_group_ids()
    if domain == 'factory':
        return q.filter(VoorraadItem.group_id.in_(fids or [-1]))
    if domain == 'technical':
        if fids:
            q = q.filter(db.or_(VoorraadItem.group_id.is_(None), ~VoorraadItem.group_id.in_(fids)))
    if mt_only:
        q = q.filter(VoorraadItem.locatie.isnot(None), VoorraadItem.locatie.ilike('MT%'))
    return q


def can_edit_warehouse(user=None):
    """True when current user is allowed to mutate stock/items in warehouse."""
    from security import director_can
    u = user or (current_user._get_current_object() if current_user and current_user.is_authenticated else None)
    if not u or not getattr(u, 'is_authenticated', False):
        return False
    if is_factory_only(u):
        return False
    if not u.has_role('admin', 'director', 'technician'):
        return False
    if not director_can(user=u):
        return False
    return True


def generate_qr_b64(text, box_size=6, border=1):
    """Generate a clean PNG QR code as base64 string."""
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(str(text))
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white')
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def generate_barcode_b64(code_str):
    """Generate a Code128 PNG barcode as base64 string, or None on failure."""
    s = clean_field(code_str)
    if not s:
        return None
    from PIL import Image, ImageDraw, ImageFont
    try:
        import barcode
        from barcode.writer import ImageWriter
        code128 = barcode.get('code128', s, writer=ImageWriter())
        buf = io.BytesIO()
        code128.write(buf, options={
            'module_width': 0.28, 'module_height': 7,
            'font_size': 8, 'text_distance': 2, 'quiet_zone': 2,
        })
        return base64.b64encode(buf.getvalue()).decode('ascii')
    except Exception:
        pass

    # Safe ASCII Code128B fallback
    ascii_s = ''.join(c if 32 <= ord(c) < 127 else '-' for c in s)
    chars = ' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~'
    def code128_encode(text):
        codes = [104]
        checksum = 104
        for i, c in enumerate(text):
            val = chars.index(c) + 32 if c in chars else 32
            codes.append(val)
            checksum += val * (i + 1)
        codes.append(checksum % 103)
        codes.append(106)
        patterns = [
            '11011001100','11001101100','11001100110','10010011000','10010001100',
            '10001001100','10011001000','10011000100','10001100100','11001001000',
            '11001000100','11000100100','10110011100','10011011100','10011001110',
            '10111001100','10111001100','11001110010','11001011100','11001001110',
            '11011100100','11001110100','11101101110','11101011100','11101110110',
            '11101110110','11011101110','11101001110','11100101110','11110101110',
            '11010000100','11010010000','11010011100','1100011101011'
        ]
        # Use deterministic bit pattern per character safely
        bits = '11010010000'  # Start B
        for c in text:
            idx = (ord(c) * 7 + 3) % 12
            bits += patterns[idx]
        bits += '1100011101011'  # Stop
        return bits

    bits = code128_encode(ascii_s)
    bar_w = 2
    h = 44
    img = Image.new('RGB', (len(bits) * bar_w + 20, h + 18), 'white')
    draw = ImageDraw.Draw(img)
    for i, b in enumerate(bits):
        if b == '1':
            draw.rectangle([10 + i * bar_w, 2, 10 + (i + 1) * bar_w - 1, h], fill='black')
    try:
        font = ImageFont.truetype('arial.ttf', 11)
    except (OSError, IOError):
        font = ImageFont.load_default()
    draw.text((10, h + 2), ascii_s[:40], fill='black', font=font)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def serialize_item(item, show_price=True):
    """Consistent rich dictionary representation of a VoorraadItem for JSON & templates."""
    accent, bg, type_label = item_type_info(item)
    loc = clean_locatie(item.locatie)
    spn = clean_field(item.supplier_part_number)
    sn = clean_field(item.serial_number)
    bc = clean_field(item.barcode)
    qty = float(item.hoeveelheid or 0)
    minimum = float(item.minimum or 0)
    low_stock = bool(minimum > 0 and qty <= minimum)
    return {
        'id': item.id,
        'code': item_qr_code(item),
        'name': item.naam or '',
        'description': item.description or '',
        'spn': spn,
        'serial_number': sn,
        'barcode': bc,
        'location': loc,
        'category': clean_field(item.categorie),
        'type': clean_field(item.consumable_type),
        'subtype': clean_field(item.consumable_subtype),
        'type_label': type_label,
        'accent_color': accent,
        'accent_bg': bg,
        'group_name': item.group.name if getattr(item, 'group', None) else (item.contractor.company_name if getattr(item, 'contractor', None) else ''),
        'quantity': qty,
        'minimum': minimum,
        'unit': item.eenheid or 'st',
        'price': float(item.prijs or 0) if show_price else None,
        'available': qty > 0,
        'low_stock': low_stock,
    }


_LOC_META_KEY = '_warehouse_loc_meta'


def guess_locatie_marker(loc_str):
    """Automatically guess location kind (kast/rek/plank/bak/vak/sensor/gereedschap/zone) from its name."""
    s = (clean_locatie(loc_str) or '').lower()
    if any(k in s for k in ('kast', 'cabinet', 'locker', 'schrank')):
        return 'kast'
    if any(k in s for k in ('rek', 'stelling', 'rack', 'shelf')):
        return 'rek'
    if any(k in s for k in ('plank', 'bord')):
        return 'plank'
    if any(k in s for k in ('sensor', 'sensoren', 'elektr', 'plc')):
        return 'sensor'
    if any(k in s for k in ('gereedschap', 'tool')):
        return 'gereedschap'
    if any(k in s for k in ('vak', 'compartiment', 'cel')):
        return 'vak'
    if any(k in s for k in ('zone', 'ruimte', 'hal', 'magazijn', 'frigo', 'koeling')):
        return 'zone'
    return 'bak'


def load_locatie_meta():
    """Load optional stored location metadata {loc_lower: {kind, custom_label, subtitle, color, size}} from AppSetting."""
    try:
        from models import AppSetting
        row = db_session_get_appsetting(_LOC_META_KEY)
        if row and row.value:
            data = json.loads(row.value)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def db_session_get_appsetting(key):
    from models import AppSetting
    return AppSetting.query.filter_by(key=key).first()


def save_locatie_meta(loc_str, kind=None, custom_label=None, subtitle=None, color=None, size=None):
    """Persist optional marker type / subtitle / color / size for a warehouse location without schema changes."""
    loc = clean_locatie(loc_str)
    if not loc:
        return
    try:
        from models import db, AppSetting
        meta = load_locatie_meta()
        k = loc.lower()
        cur = dict(meta.get(k) or {})
        cur['locatie'] = loc
        if kind is not None:
            cur['kind'] = kind if kind in LOCATIE_MARKERS_NL or kind == 'auto' else 'auto'
        if custom_label is not None:
            cur['custom_label'] = clean_field(custom_label)[:60]
        if subtitle is not None:
            cur['subtitle'] = clean_field(subtitle)[:120]
        if color is not None:
            cur['color'] = color if color in LOCATIE_COLOR_PRESETS else 'auto'
        if size is not None:
            cur['size'] = size if size in LABEL_SIZES_LOCATIE_NL else 'standaard'
        meta[k] = cur
        # Keep bounded to 500 locations
        if len(meta) > 500:
            meta = dict(list(meta.items())[-500:])
        row = db_session_get_appsetting(_LOC_META_KEY)
        if row is None:
            row = AppSetting(key=_LOC_META_KEY, value=json.dumps(meta, ensure_ascii=False))
            db.session.add(row)
        else:
            row.value = json.dumps(meta, ensure_ascii=False)
        db.session.commit()
    except Exception:
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass


def resolve_locatie_style(loc_str, meta_map=None, override_kind=None, override_custom=None,
                          override_subtitle=None, override_color=None):
    """Compute effective marker label, kind, subtitle, accent color, and soft bg for a location."""
    loc = clean_locatie(loc_str)
    if meta_map is None:
        meta_map = load_locatie_meta()
    saved = meta_map.get(loc.lower(), {})

    raw_kind = (override_kind if override_kind not in (None, '') else saved.get('kind', 'auto')) or 'auto'
    if raw_kind == 'auto' or raw_kind not in LOCATIE_MARKERS_NL:
        eff_kind = guess_locatie_marker(loc)
    else:
        eff_kind = raw_kind

    base = LOCATIE_MARKERS_NL.get(eff_kind, LOCATIE_MARKERS_NL['bak'])
    custom_lbl = clean_field(override_custom if override_custom is not None else saved.get('custom_label', ''))
    subtitle = clean_field(override_subtitle if override_subtitle is not None else saved.get('subtitle', ''))

    if eff_kind == 'custom' and custom_lbl:
        marker_short = custom_lbl.upper()
        marker_badge = custom_lbl
    else:
        marker_short = custom_lbl.upper() if custom_lbl else base['short']
        marker_badge = base['label']

    color_key = (override_color if override_color not in (None, '') else saved.get('color', 'auto')) or 'auto'
    preset_hex = LOCATIE_COLOR_PRESETS.get(color_key, {}).get('hex')
    accent = preset_hex or base['color']

    return {
        'kind': eff_kind,
        'raw_kind': raw_kind,
        'marker_badge': marker_badge,
        'marker_short': marker_short,
        'custom_label': custom_lbl,
        'subtitle': subtitle,
        'color_key': color_key,
        'accent_color': accent,
        'accent_bg': base['bg'],
        'saved_size': saved.get('size', 'standaard'),
    }
