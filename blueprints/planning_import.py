# -*- coding: utf-8 -*-
"""planning_import — разбор Excel/CSV-выгрузки из LISA (или любого другого ERP).

Правило владельца 2026-11-28: «LISA может экспортировать файлы эксель и чтобы
не вводить всё вручную, планер может просто импортировать все данные из этого
файла». Поэтому импорт должен:

  1. принимать .xlsx / .csv без привязки к ТОЧНЫМ именам колонок —
     заголовки распознаются по синонимам (нидерл./англ.), а несовпадение
     можно поправить руками в экране предпросмотра;
  2. единицу измерения брать из файла, НИКОГДА не думать что это кг
     (в LISA «dubbele eenheden»: кг / шт / паллета);
  3. быть идемпотентным — повторный импорт того же файла не плодит дубли.

Здесь только чистая логика разбора, без Flask-роутов.
"""
import csv
import io
import re
from datetime import datetime, date

# ───────────────────────────── нормализация ─────────────────────────────

def norm_header(s):
    """Заголовок → плоский ключ: 'Leverdatum (kg.)' -> 'leverdatumkg'."""
    s = (s or '').strip().lower()
    s = s.replace('ё', 'е')
    for ch in ' \t_-\\./()[]{},:;\'"`+*&%$#@!?|<>~=^':
        s = s.replace(ch, '')
    return s


def _norm_text(s):
    return ' '.join(str(s or '').split()).strip()


# Поля, которые мы хотим вытащить из файла, и как их могут называть.
# Порядок важен: первая колонка, совпавшая с любым синонимом, побеждает.
FIELD_SYNONYMS = {
    'order_no': [
        'ordernummer', 'ordernr', 'orderno', 'ordernum', 'order', 'orderreference',
        'referentie', 'referentienummer', 'ref', 'refnummer', 'document',
        'documentnummer', 'bon', 'bonnummer', 'klantorder', 'klantordernummer',
        'lisa', 'lisareferentie', 'bestelnummer', 'bestelling', 'purchaseorder',
        'ponummer', 'po',
    ],
    'client': [
        'klant', 'klantnaam', 'klantnummer', 'klantcode', 'customer', 'customername',
        'client', 'clientnaam', 'debiteur', 'debi', 'debiteurnaam', 'naamklant',
        'leveranciersnaam', 'account',
    ],
    'work_order': [
        'werkorder', 'werkordernummer', 'workorder', 'wono', 'wo', 'productieorder',
        'productienummer', 'productieordernummer', 'opdracht', 'opdrachtnummer',
        'job', 'jobnummer',
    ],
    'article_code': [
        'artikel', 'artikelcode', 'artikelnr', 'artikelnummer', 'artikelnr.',
        'article', 'articlecode', 'articlenumber', 'code', 'productcode',
        'productnr', 'productnummer', 'sku', 'itemcode', 'itemnummer',
    ],
    'article_name': [
        'omschrijving', 'beschrijving', 'artikelnaam', 'artikelomschrijving',
        'product', 'productnaam', 'productomschrijving', 'description',
        'naam', 'name', 'item', 'itemnaam', 'benaming', 'designation',
    ],
    'product_kind': [
        'soort', 'soortnaam', 'variety', 'variëteit', 'varieteit', 'kind',
        'type', 'producttype', 'productsoort', 'assortiment', 'range',
    ],
    'qty': [
        'aantal', 'aantalstuks', 'hoeveelheid', 'quantity', 'qty', 'kg', 'kilo',
        'kilogram', 'gewicht', 'gew', 'netto', 'nettogewicht', 'bruto',
        'brutogewicht', 'weight', 'volume', 'liter', 'lt', 'stuks', 'st',
    ],
    'unit': [
        'eenheid', 'eenh', 'eh', 'unit', 'maat', 'meetcode', 'uom', 'basiseenheid',
    ],
    'ship_date': [
        'leverdatum', 'afleverdatum', 'bezorgdatum', 'leveringsdatum', 'levering',
        'deliverydate', 'delivery', 'aflevering', 'verzenddatum', 'verzending',
        'shipmentdate', 'shipdate', 'datum', 'datumlevering', 'planneddate',
        'plandatum', 'gewensteleverdatum', 'gevraagdeleverdatum',
    ],
    'lot': [
        'lot', 'lotnummer', 'batch', 'batchnummer', 'partij', 'partijnummer',
        'traceernummer', 'traceability',
    ],
    'line_ref': [
        'regel', 'regelnummer', 'pos', 'positie', 'positienummer', 'line',
        'linenr', 'linenumber', 'volgnr', 'volgnummer', 'itemno', 'itemnr',
    ],
}

# Поля, без которых строка не имеет смысла
REQUIRED_FIELDS = ('article_name',)

# Поля, по которым строки группируются в заказ
GROUP_FIELD = 'order_no'


# ───────────────────────────── чтение файла ─────────────────────────────

def read_table(filename, raw_bytes):
    """Вернуть (headers, rows) из .xlsx / .xlsm / .csv.

    rows — список списков строк (всё как текст), headers — список заголовков.
    Ошибки — ValueError с msgid на английском; перевод делает вызывающий (_()).
    """
    name = (filename or '').lower()
    if name.endswith(('.xlsx', '.xlsm')):
        return _read_xlsx(raw_bytes)
    if name.endswith('.csv') or name.endswith('.txt'):
        return _read_csv(raw_bytes)
    if name.endswith('.xls'):
        raise ValueError('Old XLS format is not supported — save the file as .xlsx first')
    raise ValueError('Unknown file format — use .xlsx, .xlsm or .csv')


def _read_xlsx(raw_bytes):
    try:
        import openpyxl
    except ImportError:
        raise ValueError('Reading .xlsx is not available (openpyxl missing)')
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows_raw = []
    for row in ws.iter_rows(values_only=True):
        rows_raw.append(list(row))
    wb.close()
    # отрезаем пустые строки снизу и полностью пустые
    rows_raw = [r for r in rows_raw if any(_norm_text(c) for c in r)]
    if not rows_raw:
        raise ValueError('The file is empty')
    headers = [_norm_text(c) for c in rows_raw[0]]
    body = [list(r) for r in rows_raw[1:]]
    return headers, body


def _read_csv(raw_bytes):
    text = None
    for enc in ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError('Could not read the file encoding')
    # определяем разделитель: точка с запятой — бельгийский стандарт, иначе запятая
    first_line = text.splitlines()[0] if text.splitlines() else ''
    delim = ';' if first_line.count(';') > first_line.count(',') else ','
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows_raw = [list(r) for r in reader]
    rows_raw = [r for r in rows_raw if any(_norm_text(c) for c in r)]
    if not rows_raw:
        raise ValueError('The file is empty')
    headers = [_norm_text(c) for c in rows_raw[0]]
    body = [list(r) for r in rows_raw[1:]]
    return headers, body


# ───────────────────────────── маппинг колонок ─────────────────────────────

def guess_mapping(headers):
    """Попробовать определить колонки по заголовкам.

    Возвращает {field: column_index or None} — для нераспознанных полей None,
    их пользователь выберет сам на экране предпросмотра.
    """
    normed = [norm_header(h) for h in headers]
    mapping = {}
    used = set()
    for field, syns in FIELD_SYNONYMS.items():
        best = None
        for idx, nh in enumerate(normed):
            if idx in used or not nh:
                continue
            # точное совпадение — лучший вариант
            if nh in syns:
                best = idx
                break
    # Проход 1: точное совпадение по всем полям (чтобы 'Status' не крало 'st' -> qty!)
    for field, syns in FIELD_SYNONYMS.items():
        best = None
        for idx, nh in enumerate(normed):
            if idx in used or not nh:
                continue
            if nh in syns:
                best = idx
                break
        mapping[field] = best
        if best is not None:
            used.add(best)
    # Проход 2: частичное совпадение (только синонимы >= 4 символов, от длинных к коротким)
    for field, syns in FIELD_SYNONYMS.items():
        if mapping.get(field) is not None:
            continue
        sorted_syns = sorted([s for s in syns if s and len(s) >= 4], key=len, reverse=True)
        best = None
        for syn in sorted_syns:
            for idx, nh in enumerate(normed):
                if idx in used or not nh:
                    continue
                if nh.startswith(syn) or nh.endswith(syn):
                    best = idx
                    break
            if best is not None:
                break
        mapping[field] = best
        if best is not None:
            used.add(best)
    return mapping


# ───────────────────────────── значения ─────────────────────────────

def parse_date(v):
    """Дата из ячейки Excel или из строки CSV → date|None."""
    if v is None or v == '':
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s:
        return None
    if re.fullmatch(r'\d{5}(\.0+)?', s):
        try:
            n = int(float(s))
            if 1 < n < 80000:
                from datetime import timedelta
                return (date(1899, 12, 30) + timedelta(days=n))
        except Exception:
            pass
    s_norm = s.replace('T', ' ').strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%d-%m-%Y %H:%M:%S', '%d/%m/%Y %H:%M:%S',
                '%Y-%m-%d %H:%M', '%d-%m-%Y %H:%M',
                '%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d', '%d.%m.%Y', '%Y%m%d'):
        try:
            return datetime.strptime(s_norm, fmt).date()
        except Exception:
            continue
    if '.' in s_norm:
        try:
            return datetime.strptime(s_norm.split('.')[0], '%Y-%m-%d %H:%M:%S').date()
        except Exception:
            pass
    return None


def parse_qty(v):
    """Число из ячейки: '1.234,56', '1234.56', '1234,56' → float|None."""
    if v is None or v == '':
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    s = s.replace('\xa0', '').replace(' ', '')
    # бельгийский формат: точка — разделитель тысяч, запятая — десятичная
    if ',' in s and '.' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    else:
        s = s.replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return None


def parse_unit(v, qty=None):
    """Единица измерения. Пусто → не угадываем, а оставляем пусто.

    Правило: единица ОБЯЗАНА приходить из файла. Если её нет — возвращаем
    '' и показываем предупреждение в предпросмотре, чтобы планировщик сам
    указал (в LISA бывают кг / шт / паллета одновременно).
    """
    s = _norm_text(v)
    return s[:20] if s else ''


# ───────────────────────────── сборка заказов ─────────────────────────────

def build_orders(headers, rows, mapping):
    """Собрать из строк файла список заказов с позициями.

    Возвращает (orders, warnings, errors), где warnings/errors — списки
    (msgid, params): msgid на английском, перевод делает вызывающий через _().
    Это принцип всего приложения: то, что видит пользователь, идёт через gettext,
    а не захардкоженной строкой.
    """
    def cell(row, field):
        idx = mapping.get(field)
        if idx is None or idx < 0 or idx >= len(row):
            return None
        return row[idx]

    orders = []
    by_ref = {}
    warnings = []
    errors = []

    for n, row in enumerate(rows, start=2):  # 1 = заголовок
        if not any(_norm_text(c) for c in row):
            continue
        ref = _norm_text(cell(row, 'order_no'))
        name = _norm_text(cell(row, 'article_name'))
        if not name:
            name = _norm_text(cell(row, 'article_code'))
        if not name:
            errors.append(('Row {row}: no product name — skipped', {'row': n}))
            continue
        if not ref:
            errors.append(('Row {row}: no order number — skipped', {'row': n}))
            continue

        qty = parse_qty(cell(row, 'qty'))
        unit = parse_unit(cell(row, 'unit'))
        if not unit:
            warnings.append(('Row {row}: no unit of measure (kg/pc/pallet?) — '
                             'fill it in on the line card', {'row': n}))

        line = {
            'lisa_line_ref': _norm_text(cell(row, 'line_ref')) or None,
            'article_code': _norm_text(cell(row, 'article_code'))[:50] or None,
            'article_name': name[:300],
            'product_kind': _norm_text(cell(row, 'product_kind'))[:100] or None,
            'product_type': _norm_text(cell(row, 'product_kind'))[:100] or None,
            'qty': qty,
            'unit': unit or '',
            'ship_date': parse_date(cell(row, 'ship_date')),
            'work_order': _norm_text(cell(row, 'work_order'))[:50] or None,
            'lot': _norm_text(cell(row, 'lot'))[:50] or None,
            'row_no': n,
        }

        o = by_ref.get(ref)
        if o is None:
            o = {
                'lisa_ref': ref[:100],
                'client': _norm_text(cell(row, 'client'))[:200] or '?',
                'lines': [],
            }
            by_ref[ref] = o
            orders.append(o)
        # клиент заполняем первым непустым
        if o['client'] in ('', '?'):
            c = _norm_text(cell(row, 'client'))[:200]
            if c:
                o['client'] = c
        o['lines'].append(line)

    return orders, warnings, errors


def preview_summary(orders):
    """Счётчики для экрана предпросмотра."""
    return {
        'orders': len(orders),
        'lines': sum(len(o['lines']) for o in orders),
        'no_qty': sum(1 for o in orders for l in o['lines'] if l['qty'] is None),
        'no_date': sum(1 for o in orders for l in o['lines'] if l['ship_date'] is None),
        'no_unit': sum(1 for o in orders for l in o['lines'] if not l['unit']),
    }
