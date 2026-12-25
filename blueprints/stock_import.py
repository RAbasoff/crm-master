# -*- coding: utf-8 -*-
"""stock_import — импорт остатков склада фабрики из Excel/CSV (экспорт из LISA).

Правило владельца 2026-11-29: «Остатки берём из LISA — сделай импорт.
Сначала внесу я, Лукасу пока только просмотр.»

Здесь только чистая логика разбора, без Flask-роутов. Структура повторяет
blueprints/planning_import.py (импорт заказов) — тот же подход:
  - заголовки распознаются по синонимам (нидерл./англ.), несовпадение
    правится руками в предпросмотре;
  - единица измерения берётся из файла, НИКОГДА не угадывается;
  - повторный импорт обновляет ту же позицию, а не плодит дубли.

ВАЖНО: импорт идёт ТОЛЬКО в склады фабрики (Magazijn CM, Inkomende frigo).
Склад техслужбы (запчасти) импортом не трогается вообще.
"""
import csv
import io
import re
from datetime import datetime, date

from blueprints.planning_import import (
    norm_header, _norm_text, read_table, parse_qty, parse_date,
)


# Поля остатков и как их могут называть в выгрузке LISA.
FIELD_SYNONYMS = {
    'name': [
        'omschrijving', 'beschrijving', 'artikel', 'artikelnaam', 'artikelomschrijving',
        'product', 'productnaam', 'productomschrijving', 'naam', 'name', 'description',
        'item', 'itemnaam', 'benaming', 'designation', 'grondstof', 'materiaal',
        'materiaalnaam', 'ingredient', 'ingrediënt', 'ingredienten',
    ],
    'code': [
        'artikelcode', 'artikelnr', 'artikelnummer', 'code', 'productcode', 'productnr',
        'productnummer', 'sku', 'itemcode', 'itemnummer', 'artikel', 'articlecode',
        'articlenumber', 'internenummer', 'internenummer', 'referentie', 'ref',
    ],
    'category': [
        'categorie', 'category', 'groep', 'groepnaam', 'type', 'soort', 'klasse',
        'assortiment', 'productgroep', 'segment',
    ],
    'qty': [
        'hoeveelheid', 'aantal', 'quantity', 'qty', 'voorraad', 'stock', 'voorraadaantal',
        'kg', 'kilo', 'kilogram', 'gewicht', 'gew', 'netto', 'nettogewicht', 'liter',
        'lt', 'stuks', 'st', 'eindvoorraad', 'beginvoorraad', 'beschikbaar', 'balance',
    ],
    'unit': [
        'eenheid', 'eenh', 'eh', 'unit', 'maat', 'meetcode', 'uom', 'basiseenheid',
    ],
    'location': [
        'locatie', 'location', 'plaats', 'plaatsing', 'vak', 'vaknummer', 'rek',
        'reknummer', 'positie', 'magazijnplaats', 'bin', 'storage',
    ],
    'price': [
        'prijs', 'kostprijs', 'inkoopprijs', 'price', 'kost', 'kosten', 'waarde',
        'value', 'eenheidsprijs', 'stukprijs',
    ],
    'minimum': [
        'minimum', 'min', 'minimumvoorraad', 'minvoorraad', 'minstock', 'bestelpunt',
        'reorder', 'reorderlevel', 'drempel', 'veiligheidsvoorraad',
    ],
    'warehouse': [
        'magazijn', 'warehouse', 'wh', 'opslagplaats', 'opslag', 'stockplaats',
        'frigo', 'koeling', 'locatiegroep',
    ],
    'barcode': [
        'barcode', 'streepjescode', 'ean', 'ean13', 'gtin', 'scan',
    ],
}

REQUIRED_FIELDS = ('name',)


def guess_stock_mapping(headers):
    """Как guess_mapping из planning_import, но по словарю остатков."""
    normed = [norm_header(h) for h in headers]
    mapping = {}
    used = set()
    # Проход 1: точное совпадение по всем полям (чтобы 'Artikelcode' досталось code, а не name!)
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
    # Проход 2: частичное совпадение (синонимы >= 4 символов, от длинных к коротким)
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


# Как в файле могут называться наши два склада фабрики
WAREHOUSE_ALIASES = {
    'magazijn cm': 'Magazijn CM',
    'magazijncm': 'Magazijn CM',
    'cm': 'Magazijn CM',
    'centraal magazijn': 'Magazijn CM',
    'magazijn': 'Magazijn CM',
    'inkomende frigo': 'Inkomende frigo',
    'inkomende': 'Inkomende frigo',
    'frigo': 'Inkomende frigo',
    'koeling': 'Inkomende frigo',
    'inkomende koeling': 'Inkomende frigo',
}


def resolve_warehouse(raw):
    """Название склада из файла → ровно одно из двух имён, либо None.

    Сначала точное совпадение, затем совпадение по ЦЕЛОМУ слову (чтобы
    «Onbekend magazijn» не ловилось на подстроке «magazijn»). Самые длинные
    ключи проверяются первыми.
    """
    s = _norm_text(raw).lower()
    if not s:
        return None
    if s in WAREHOUSE_ALIASES:
        return WAREHOUSE_ALIASES[s]
    words = set(re.findall(r'[a-zà-ÿ0-9]+', s))
    best = None
    for key in sorted(WAREHOUSE_ALIASES, key=len, reverse=True):
        if set(key.split()) == words:
            best = WAREHOUSE_ALIASES[key]
            break
    return best


def build_stock_rows(headers, rows, mapping, default_warehouse=None):
    """Собрать позиции остатков.

    Возвращает (items, warnings, errors):
      items — [{name, code, category, qty, unit, location, price, minimum,
                barcode, warehouse, row_no}]
      warnings / errors — (msgid, params) для перевода вызывающим.
    """
    def cell(row, field):
        idx = mapping.get(field)
        if idx is None or idx < 0 or idx >= len(row):
            return None
        return row[idx]

    items = []
    warnings = []
    errors = []

    for n, row in enumerate(rows, start=2):
        if not any(_norm_text(c) for c in row):
            continue
        name = _norm_text(cell(row, 'name'))
        if not name:
            name = _norm_text(cell(row, 'code'))
        if not name:
            errors.append(('Row {row}: no item name — skipped', {'row': n}))
            continue

        wh_raw = cell(row, 'warehouse')
        wh = resolve_warehouse(wh_raw)
        if wh is None and _norm_text(wh_raw):
            # В файле ЕСТЬ колонка склада, но её значение мы не знаем.
            # Молча класть в склад по умолчанию нельзя — позиция уедет не туда.
            errors.append(('Row {row}: warehouse «{name}» is not recognised — '
                           'skipped', {'row': n, 'name': _norm_text(wh_raw)[:40]}))
            continue
        if wh is None:
            wh = default_warehouse
        if not wh:
            errors.append(('Row {row}: warehouse not recognised (Magazijn CM / '
                           'Inkomende frigo) — skipped', {'row': n}))
            continue

        unit = _norm_text(cell(row, 'unit'))[:20]
        if not unit:
            warnings.append(('Row {row}: no unit of measure — fill it in later',
                             {'row': n}))

        qty = parse_qty(cell(row, 'qty'))
        if qty is None:
            warnings.append(('Row {row}: no quantity — stock set to 0',
                             {'row': n}))

        price = parse_qty(cell(row, 'price'))
        minimum = parse_qty(cell(row, 'minimum'))

        items.append({
            'name': name[:300],
            'code': _norm_text(cell(row, 'code'))[:100] or None,
            'category': _norm_text(cell(row, 'category'))[:100] or None,
            'qty': qty,
            'unit': unit,
            'location': _norm_text(cell(row, 'location'))[:100] or None,
            'price': price,
            'minimum': minimum,
            'barcode': _norm_text(cell(row, 'barcode'))[:100] or None,
            'warehouse': wh,
            'row_no': n,
        })

    return items, warnings, errors


def stock_summary(items):
    by_wh = {}
    for it in items:
        d = by_wh.setdefault(it['warehouse'], {'n': 0, 'qty': 0.0})
        d['n'] += 1
        d['qty'] += float(it['qty'] or 0)
    return {'total': len(items), 'by_warehouse': by_wh,
            'no_qty': sum(1 for it in items if it['qty'] is None),
            'no_unit': sum(1 for it in items if not it['unit'])}
