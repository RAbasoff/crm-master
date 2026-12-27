# -*- coding: utf-8 -*-
"""Shared planning helpers — single source of truth for machine load,
workshops, working days, fault/TO availability, stage hour estimation,
quick line presets, and the planner dashboard.
"""
from datetime import datetime, timedelta

from flask import session

from models import (db, EquipmentMaintenance, FaultReport, Machine,
                    MaintenancePlan, PlanOrder, PlanOrderLine, PlanProduction,
                    now_local)

DAY_CAPACITY_HOURS = 16.0
BLOCKED_HOURS_PER_CONFLICT_DAY = 8.0

WORKSHOP_LABELS = {
    'voorbereiding': ('Werkvoorbereiding', '🥩'),
    'warme':         ('Warme bereiding', '🔥'),
    'koude':         ('Koude bereiding', '❄️'),
    'inpak':         ('Warm inpak & verpakking', '📦'),
    'logistiek':     ('Logistiek & etikettering', '🏷️'),
    'overig':        ('Overig', '⚙️'),
}
WORKSHOP_ORDER = ['voorbereiding', 'warme', 'koude', 'inpak', 'logistiek', 'overig']

NL_WD_SHORT = ['ma', 'di', 'wo', 'do', 'vr', 'za', 'zo']
NL_WD_LONG = ['maandag', 'dinsdag', 'woensdag', 'donderdag', 'vrijdag', 'zaterdag', 'zondag']
NL_MONTHS = ['', 'januari', 'februari', 'maart', 'april', 'mei', 'juni',
             'juli', 'augustus', 'september', 'oktober', 'november', 'december']


def nl_date_short(d):
    d = d.date() if hasattr(d, 'date') else d
    return f'{NL_WD_SHORT[d.weekday()].upper()} {d.strftime("%d.%m")}'


def nl_date_long(d):
    d = d.date() if hasattr(d, 'date') else d
    return f'{NL_WD_LONG[d.weekday()]} {d.day} {NL_MONTHS[d.month]} {d.year}'

# 1-click presets for Moeskroen production lines/machines (matched against DB machines)
QUICK_LINE_PRESETS = [
    ('CAVECO 1',     'caveco - 1'),
    ('CAVECO 2',     'caveco - 2'),
    ('CAVECO 3',     'caveco - 3'),
    ('CAVECO 4',     'caveco - 4'),
    ('CAVECO 5',     'caveco - 5'),
    ('CAVECO Skin',  'caveco skin'),
    ('ProSeal',      'proseal'),
    ('Oktopus 3',    'oktopus max [3]'),
    ('Oktopus 4',    'oktopus max [4]'),
    ('Vulbus 1',     'vulbus 1'),
    ('Vulbus 2',     'vulbus 2'),
    ('Seydelman',    'seydelman'),
    ('Gunter 1',     'ghunter trommel 1'),
    ('Gunter 2',     'ghunter trommel 2'),
    ('TREIF Argon',  'treif argon'),
    ('TREIF Argon+', 'treif argon+'),
    ('Ishida',       'ishida'),
    ('MHS Slicer',   'mhs slicer'),
    ('CRETEL',       'cretel'),
    ('Boldt',        'boldt'),
]


def is_planning_machine(m):
    """True if machine should appear in planner's default production list."""
    if m is None:
        return False
    val = getattr(m, 'in_planning', None)
    if val is not None:
        return bool(val)
    # Fallback heuristic before migration runs
    nm = (m.name or '').strip().lower()
    st = (m.status or '').strip().lower()
    if st in ('offline', 'retired', 'disposed'):
        return False
    for bad in ('test machine', 'lift ', 'draaitafel', 'metaaldetector',
                'loma ', 'snelport', 'vriestoen', 'steen'):
        if bad in nm or nm == 'steen':
            return False
    return True


def machine_workshop_key(m):
    """Classify a Machine into one of 5 Moeskroen production workshops."""
    nm = ((m.name if m else '') or '').strip().lower()
    tp = ((m.machine_type if m else '') or '').strip().lower()
    loc = ((m.installation_location if m else '') or '').strip().lower()
    blob = f'{nm} {tp} {loc}'

    if any(k in blob for k in ('logistiek', 'oktopus', 'labeling', 'band all')):
        return 'logistiek'
    if any(k in blob for k in ('warm inpak', 'warme inpak', 'proseal', 'ishida', 'treif argon', 'pentavac')):
        return 'inpak'
    if any(k in blob for k in ('warme bereiding', 'rational', 'oven', 'cretel', 'henkelman', 'caveco skin', 'skin machine')):
        return 'warme'
    if any(k in blob for k in ('koude bereiding', 'koude bereiding', 'caveco - 1', 'caveco - 2', 'caveco - 3', 'magic', 'ypsilon')):
        return 'koude'
    if any(k in blob for k in ('voorbereiding', 'seydelman', 'sey delman', 'boldt', 'trommel', 'ghunter', 'rhule',
                               'mhs', 'slicer', 'gehak', 'guillo', 'hamburger', 'vulbus', 'worst snij',
                               'worstsnij', 'cutting machine', 'meat slicer', 'verbufa')):
        return 'voorbereiding'
    return 'overig'


def machine_workshop_info(m):
    k = machine_workshop_key(m)
    lbl, icon = WORKSHOP_LABELS.get(k, WORKSHOP_LABELS['overig'])
    return k, lbl, icon


def get_quick_line_presets(machines=None):
    """Resolve 1-click line presets to real Machine rows in DB."""
    if machines is None:
        machines = Machine.query.order_by(Machine.name).all()
    out = []
    used_ids = set()
    for label, needle in QUICK_LINE_PRESETS:
        hit = None
        for m in machines:
            if m.id in used_ids:
                continue
            mn = (m.name or '').strip().lower()
            if needle == mn:
                hit = m
                break
        if hit is None:
            for m in machines:
                if m.id in used_ids:
                    continue
                mn = (m.name or '').strip().lower()
                if needle in mn:
                    hit = m
                    break
        if hit is not None:
            used_ids.add(hit.id)
            wk, wlbl, wicon = machine_workshop_info(hit)
            out.append({
                'label': label,
                'machine_id': hit.id,
                'machine_name': hit.name,
                'rate': float(hit.plan_rate_kg_per_hour) if hit.plan_rate_kg_per_hour else None,
                'rate_unit': (hit.plan_rate_unit or 'kg').strip().lower(),
                'status': hit.status or 'active',
                'workshop_key': wk,
                'workshop_label': wlbl,
                'workshop_icon': wicon,
            })
    return out


def normalize_unit_family(u):
    u = (u or 'kg').strip().lower()
    if u in ('st', 'stuks', 'pc', 'pcs', 'stuk', 'unit', 'units'):
        return 'pcs'
    if u in ('kg', 'kilogram', 'kilo'):
        return 'kg'
    if u in ('pallet', 'pallets', 'pal'):
        return 'pallet'
    return u


def units_compatible(qty_unit, rate_unit):
    if not qty_unit:
        return True
    return normalize_unit_family(qty_unit) == normalize_unit_family(rate_unit or 'kg')


def estimate_stage_hours(machine, qty, qty_unit=None):
    """Return (hours_or_None, status_code):
      - ('ok') -> computed float hours
      - ('unit_mismatch') -> machine has rate, but unit differs from qty unit
      - ('no_rate') -> machine has no plan_rate configured
      - ('empty') -> missing machine or qty
    """
    if not machine or not qty or float(qty) <= 0:
        return None, 'empty'
    rate = float(machine.plan_rate_kg_per_hour) if machine.plan_rate_kg_per_hour else 0.0
    if rate <= 0:
        return None, 'no_rate'
    if not units_compatible(qty_unit, machine.plan_rate_unit):
        return None, 'unit_mismatch'
    hrs = max(0.25, round(float(qty) / rate, 2))
    return hrs, 'ok'


def is_working_day(day, include_weekends=False):
    d = day.date() if hasattr(day, 'date') else day
    if include_weekends:
        return True
    return d.weekday() < 5


def machine_daily_capacity(machine, default_cap=DAY_CAPACITY_HOURS, include_weekends=False):
    if machine is not None:
        custom = getattr(machine, 'planning_hours_per_day', None)
        if custom and float(custom) > 0:
            return min(24.0, max(1.0, float(custom)))
    return min(24.0, max(1.0, float(default_cap or DAY_CAPACITY_HOURS)))


def get_planner_prefs(args=None):
    """Read planner load preferences (capacity, weekends, only_busy, workshop, only_planning)."""
    args = args or {}
    def _get(k):
        return args.get(k) if hasattr(args, 'get') else None

    raw_cap = _get('cap')
    if raw_cap is not None and str(raw_cap).strip() != '':
        try:
            cap = float(raw_cap)
        except Exception:
            cap = float(session.get('planning_cap') or DAY_CAPACITY_HOURS)
        cap = min(24.0, max(4.0, cap))
        session['planning_cap'] = cap
    else:
        cap = float(session.get('planning_cap') or DAY_CAPACITY_HOURS)
        cap = min(24.0, max(4.0, cap))

    raw_wk = _get('weekends')
    if raw_wk is not None and str(raw_wk).strip() != '':
        inc_wk = str(raw_wk).lower() in ('1', 'true', 'on', 'yes')
        session['planning_weekends'] = inc_wk
    else:
        inc_wk = bool(session.get('planning_weekends', False))

    show_all = str(_get('all_machines') or '').lower() in ('1', 'true', 'on')
    only_busy = str(_get('only_busy') or '').lower() in ('1', 'true', 'on')
    workshop = (_get('workshop') or '').strip().lower()
    if workshop not in WORKSHOP_LABELS:
        workshop = ''

    return {
        'cap': cap,
        'include_weekends': inc_wk,
        'show_all': show_all,
        'only_busy': only_busy,
        'workshop': workshop,
    }


def compute_conflicts_range(start_date, end_date, today=None):
    """Batch-fetch faults, TO plans, and equipment maintenance for [start_date, end_date].

    Returns (faults_by_md, to_by_md, alerts_by_m):
      - faults_by_md: {machine_id: {date: [{'open': bool, 'label': str, 'planned_date': date|None}]}}
      - to_by_md:     {machine_id: {date: [label_str]}}
      - alerts_by_m:  {machine_id: {'faults': [str], 'to': [str]}}
    """
    today = today or now_local().date()
    faults_by_md, to_by_md, alerts_by_m = {}, {}, {}

    def _alert(mid, kind, text):
        bucket = alerts_by_m.setdefault(mid, {'faults': [], 'to': []})
        if text not in bucket[kind]:
            bucket[kind].append(text)

    from utils import not_deleted as _not_deleted

    ws_dt = datetime.combine(start_date, datetime.min.time())
    we_dt = datetime.combine(end_date + timedelta(days=1), datetime.min.time())

    for f in (FaultReport.query
              .filter(_not_deleted(FaultReport),
                      FaultReport.machine_id.isnot(None),
                      FaultReport.status != 'rejected',
                      FaultReport.created_at < we_dt,
                      db.or_(FaultReport.resolved_at.is_(None), FaultReport.resolved_at >= ws_dt))
              .all()):
        st = (f.status or '').lower()
        if st in ('rejected', 'cancelled'):
            continue
        mid = f.machine_id
        c_dt = f.created_at.date() if f.created_at else None
        if c_dt is None:
            continue
        r_dt = f.resolved_at.date() if f.resolved_at else None
        open_f = r_dt is None and st not in ('closed', 'resolved', 'done', 'cancelled')
        pl_dt = f.pause_until.date() if (getattr(f, 'pause_until', None) and hasattr(f.pause_until, 'date')) else getattr(f, 'pause_until', None)
        is_crit = (f.priority or '').lower() == 'critical'
        lbl = f'#{f.serial_no or f.id} {f.title or ""} ({st})'.strip()

        if open_f:
            is_paused = (st == 'paused')
            prefix = 'Gepauzeerd' if is_paused else 'Open'
            _alert(mid, 'faults', f'{lbl} · {prefix} sinds {c_dt.strftime("%d.%m")}')
            if is_paused:
                # Gepauzeerde storing: tonen als waarschuwing, niet elke toekomstige dag rood blokkeren
                d = max(c_dt, start_date)
                while d <= min(c_dt, end_date):
                    faults_by_md.setdefault(mid, {}).setdefault(d, []).append({
                        'open': False, 'paused': True, 'label': f'⏸ {lbl}', 'planned_date': pl_dt,
                    })
                    d += timedelta(days=1)
            else:
                # Actieve open storing: blokkeer tot pause_until (indien bekend), anders aanmaakdag + vandaag (+1 dag bij kritiek)
                if pl_dt and pl_dt >= c_dt:
                    end_dt = pl_dt
                elif is_crit:
                    end_dt = max(c_dt, today + timedelta(days=1)) if c_dt <= today else c_dt
                else:
                    end_dt = max(c_dt, today) if c_dt <= today else c_dt
                d = max(c_dt, start_date)
                while d <= min(end_dt, end_date):
                    faults_by_md.setdefault(mid, {}).setdefault(d, []).append({
                        'open': True, 'paused': False, 'label': lbl, 'planned_date': pl_dt,
                    })
                    d += timedelta(days=1)
        else:
            end_dt = r_dt or c_dt
            d = max(c_dt, start_date)
            while d <= min(end_dt, end_date):
                faults_by_md.setdefault(mid, {}).setdefault(d, []).append({
                    'open': (d < end_dt), 'label': lbl, 'planned_date': None,
                })
                d += timedelta(days=1)

    for pl in (MaintenancePlan.query
               .filter(MaintenancePlan.machine_id.isnot(None),
                       MaintenancePlan.status.notin_(['cancelled', 'done', 'completed']),
                       MaintenancePlan.planned_start <= end_date)
               .all()):
        if not pl.planned_start:
            continue
        mid = pl.machine_id
        st_d = pl.planned_start.date() if hasattr(pl.planned_start, 'date') else pl.planned_start
        if pl.planned_end:
            en_d = pl.planned_end.date() if hasattr(pl.planned_end, 'date') else pl.planned_end
        elif pl.window_days:
            en_d = st_d + timedelta(days=max(int(pl.window_days or 0) - 1, 0))
        else:
            en_d = st_d
        if en_d < start_date or st_d > end_date:
            continue
        lbl = f'#{pl.id} {pl.title or "Onderhoud"} ({st_d.strftime("%d.%m")})'.strip()
        _alert(mid, 'to', lbl)
        d = max(st_d, start_date)
        while d <= min(en_d, end_date):
            to_by_md.setdefault(mid, {}).setdefault(d, []).append(lbl)
            d += timedelta(days=1)

    for em in (EquipmentMaintenance.query
               .filter(EquipmentMaintenance.machine_id.isnot(None),
                       db.or_(EquipmentMaintenance.date.between(start_date, end_date),
                              EquipmentMaintenance.next_date.between(start_date, end_date)))
               .all()):
        mid = em.machine_id
        for raw_d in (em.date, em.next_date):
            if not raw_d:
                continue
            dd = raw_d.date() if hasattr(raw_d, 'date') else raw_d
            if start_date <= dd <= end_date:
                lbl = f'#{em.number or em.id} {em.name or "Apparatuur OH"} ({dd.strftime("%d.%m")})'.strip()
                to_by_md.setdefault(mid, {}).setdefault(dd, []).append(lbl)
                _alert(mid, 'to', lbl)

    return faults_by_md, to_by_md, alerts_by_m


def day_availability(machine, day, default_cap, include_weekends, fault_entries, to_entries, today):
    """Compute honest available capacity for a machine on a single day.

    Returns dict: {cap, avail, blocked, tags, status_reasons}
    """
    d = day.date() if hasattr(day, 'date') else day
    base_cap = machine_daily_capacity(machine, default_cap, include_weekends)
    tags = []
    reasons = []

    if not is_working_day(d, include_weekends):
        return {
            'cap': 0.0, 'avail': 0.0, 'blocked': 0.0,
            'tags': ['weekend'], 'status_reasons': ['Weekend (geen standaarddienst)'],
        }

    avail = base_cap
    mstatus = ((machine.status if machine else 'active') or 'active').strip().lower()

    # Machine card status (offline / broken / maintenance)
    if mstatus in ('offline', 'retired', 'disposed'):
        if d >= today:
            avail = 0.0
            tags.append('offline')
            reasons.append('Buiten gebruik')
    elif mstatus in ('broken', 'maintenance'):
        # Блокируем сегодня и ближайший рабочий день (пока статус не сменён на active), но не месяцы вперёд
        next_wd = today + timedelta(days=1)
        while next_wd.weekday() >= 5:
            next_wd += timedelta(days=1)
        if d == today or d == next_wd:
            avail = 0.0
            tags.append('fault' if mstatus == 'broken' else 'to')
            reasons.append('Status: Defect' if mstatus == 'broken' else 'Status: Onderhoud')
        elif d > next_wd:
            has_planned_fault = any(fe.get('open') and fe.get('planned_date') and fe['planned_date'] >= d for fe in (fault_entries or []))
            if has_planned_fault:
                avail = 0.0
                tags.append('fault' if mstatus == 'broken' else 'to')
                reasons.append('Status: Defect' if mstatus == 'broken' else 'Status: Onderhoud')

    # Explicit faults on day
    if fault_entries:
        if any(fe.get('open') for fe in fault_entries):
            avail = 0.0
            if 'fault' not in tags:
                tags.append('fault')
            reasons.extend([fe['label'] for fe in fault_entries[:2]])
        else:
            # Resolved earlier today -> half day lost (max 8h), available again tomorrow!
            if avail > 0:
                avail = max(0.0, avail - min(8.0, avail * 0.5))
            if 'fault' not in tags:
                tags.append('fault')
            reasons.extend([f"Opgelost: {fe['label']}" for fe in fault_entries[:2]])

    # Explicit TO / maintenance on day
    if to_entries:
        if len(to_entries) >= 2 or avail <= 8.0:
            avail = 0.0
        else:
            avail = max(0.0, avail - 8.0)
        if 'to' not in tags:
            tags.append('to')
        reasons.extend(to_entries[:2])

    blocked = max(0.0, base_cap - avail)
    return {
        'cap': round(base_cap, 2),
        'avail': round(avail, 2),
        'blocked': round(blocked, 2),
        'tags': tags,
        'status_reasons': reasons,
    }


def compute_load_grid(days, default_cap=DAY_CAPACITY_HOURS, include_weekends=False,
                      only_planning=True, workshop_filter='', only_busy=False,
                      show_empty_machines=True):
    """Single unified engine for Machine Load, Forecast, Live Load API, and Planner Dashboard."""
    today = now_local().date()
    week_start, week_end = days[0], days[-1]
    faults_by_md, to_by_md, alerts_by_m = compute_conflicts_range(week_start, week_end, today=today)

    plans = (PlanProduction.query
             .filter(PlanProduction.prod_date.between(week_start, week_end),
                     PlanProduction.status != 'cancelled',
                     PlanProduction.count_in_load.isnot(False))
             .order_by(PlanProduction.priority.desc(), PlanProduction.id.asc())
             .all())

    # Determine machines to display
    all_machines = Machine.query.order_by(Machine.name).all()
    machine_by_id = {m.id: m for m in all_machines}
    planned_mid = {p.machine_id for p in plans if p.machine_id}

    selected_machines = []
    for m in all_machines:
        if only_planning and not is_planning_machine(m) and m.id not in planned_mid:
            continue
        wk = machine_workshop_key(m)
        if workshop_filter and wk != workshop_filter and m.id not in planned_mid:
            continue
        selected_machines.append(m)

    # Group plans by (machine_key, date)
    cells_by_key = {}
    free_names = {}
    for p in plans:
        if p.machine_id:
            key = ('m', p.machine_id)
        else:
            nm = (p.machine_name or '').strip()
            if not nm:
                continue
            key = ('n', nm.lower())
            free_names.setdefault(nm.lower(), nm)
        cells_by_key.setdefault(key, {}).setdefault(p.prod_date, []).append(p)

    rows_raw = []
    for m in selected_machines:
        wk, wlbl, wicon = machine_workshop_info(m)
        rows_raw.append({
            'label': m.name, 'key': ('m', m.id), 'machine': m,
            'machine_id': m.id, 'free_name': None,
            'workshop_key': wk, 'workshop_label': wlbl, 'workshop_icon': wicon,
            'status': (m.status or 'active').lower(),
            'alerts': alerts_by_m.get(m.id, {'faults': [], 'to': []}),
            'rate': float(m.plan_rate_kg_per_hour) if m.plan_rate_kg_per_hour else None,
            'rate_unit': (m.plan_rate_unit or 'kg').strip().lower(),
            'is_planning': is_planning_machine(m),
        })
    # Include free-text machine names used in plans (e.g. KRUID, V9FR, ALU)
    for nm_low in sorted(free_names):
        rows_raw.append({
            'label': free_names[nm_low], 'key': ('n', nm_low), 'machine': None,
            'machine_id': None, 'free_name': free_names[nm_low],
            'workshop_key': 'overig', 'workshop_label': 'Vrije naam / Overig', 'workshop_icon': '📝',
            'status': 'active',
            'alerts': {'faults': [], 'to': []},
            'rate': None, 'rate_unit': 'kg', 'is_planning': True,
        })

    grid = []
    totals = {'planned_hours': 0.0, 'avail_hours': 0.0, 'active_machines': 0,
              'busy_cells': 0, 'overload_cells': 0, 'conflict_cells': 0, 'down_machines': 0}

    for row in rows_raw:
        m = row['machine']
        wk_hours = 0.0
        wk_done_hours = 0.0
        wk_avail = 0.0
        wk_overload = 0.0
        wk_free_days = 0
        has_any_plan = False
        cells = []

        for d in days:
            raw_items = cells_by_key.get(row['key'], {}).get(d, [])
            if m is not None:
                f_ent = (faults_by_md.get(m.id) or {}).get(d, [])
                t_ent = (to_by_md.get(m.id) or {}).get(d, [])
                av_info = day_availability(m, d, default_cap, include_weekends, f_ent, t_ent, today)
            else:
                cap_d = float(default_cap) if is_working_day(d, include_weekends) else 0.0
                av_info = {'cap': cap_d, 'avail': cap_d, 'blocked': 0.0,
                           'tags': [] if cap_d > 0 else ['weekend'],
                           'status_reasons': [] if cap_d > 0 else ['Weekend']}

            # Honest split: future/today active load = planned + in_progress; past days include done
            is_past = d < today
            active_items = [p for p in raw_items if (p.status in ('planned', 'in_progress') or (is_past and p.status == 'done'))]
            done_items = [p for p in raw_items if p.status == 'done' and not is_past]

            total = sum(float(p.hours or 0) for p in active_items)
            done_today_h = sum(float(p.hours or 0) for p in done_items)
            s1_h = sum(float(p.hours or 0) for p in active_items if (p.shift or '') == '1')
            s2_h = sum(float(p.hours or 0) for p in active_items if (p.shift or '') == '2')
            free_sh_h = sum(float(p.hours or 0) for p in active_items if (p.shift or '') not in ('1', '2'))

            avail = av_info['avail']
            cap = av_info['cap']
            blocked = av_info['blocked']
            tags = list(av_info['tags'])
            status_reasons = list(av_info['status_reasons'])

            if total > avail + 0.01 and (total > 0):
                tags.append('overload')

            wo_counts = {}
            for p in active_items:
                if p.work_order:
                    wo_counts[p.work_order] = wo_counts.get(p.work_order, 0) + 1
            if any(v > 1 for v in wo_counts.values()):
                tags.append('duplicate')

            pct = round(total / avail * 100.0, 1) if avail > 0 else (100.0 if total > 0 else 0.0)
            free_h = max(0.0, avail - total)
            overload_h = max(0.0, total - avail)

            if raw_items:
                has_any_plan = True
            if total > 0:
                wk_hours += total
            wk_done_hours += done_today_h
            wk_avail += avail
            wk_overload += overload_h
            if avail >= 4.0 and free_h >= 4.0 and not any(t in tags for t in ('fault', 'to', 'offline')):
                wk_free_days += 1

            conflict_tags = [t for t in tags if t in ('fault', 'to', 'offline')]
            hot = bool(active_items) and bool(conflict_tags)
            is_down_cell = any(t in tags for t in ('fault', 'to', 'offline'))

            if total > 0:
                totals['busy_cells'] += 1
            if overload_h > 0:
                totals['overload_cells'] += 1
            if hot:
                totals['conflict_cells'] += 1

            cells.append({
                'date': d,
                'plans': raw_items,
                'active_plans': active_items,
                'done_plans': done_items,
                'total': round(total, 2),
                'done_today_h': round(done_today_h, 2),
                's1_h': round(s1_h, 2),
                's2_h': round(s2_h, 2),
                'free_sh_h': round(free_sh_h, 2),
                'tags': tags,
                'status_reasons': status_reasons,
                'hot': hot,
                'is_down': is_down_cell,
                'is_weekend': not is_working_day(d, include_weekends),
                'avail': avail,
                'cap': cap,
                'blocked': blocked,
                'pct': pct,
                'free_h': round(free_h, 2),
                'overload_h': round(overload_h, 2),
                'used': round(total, 2),
            })

        is_down_machine = row['status'] in ('broken', 'maintenance', 'offline')
        if is_down_machine:
            totals['down_machines'] += 1
        if has_any_plan or is_down_machine or row['alerts']['faults'] or row['alerts']['to']:
            totals['active_machines'] += 1

        if only_busy and not (has_any_plan or is_down_machine or row['alerts']['faults'] or row['alerts']['to']):
            continue
        if not show_empty_machines and not (has_any_plan or row['alerts']['faults'] or row['alerts']['to']):
            continue

        row['cells'] = cells
        row['week_hours'] = round(wk_hours, 2)
        row['week_done_hours'] = round(wk_done_hours, 2)
        row['week_avail'] = round(wk_avail, 2)
        row['week_pct'] = round(wk_hours / wk_avail * 100.0, 1) if wk_avail > 0 else (100.0 if wk_hours > 0 else 0.0)
        row['week_overload'] = round(wk_overload, 2)
        row['week_free_days'] = wk_free_days
        row['has_any_plan'] = has_any_plan
        row['is_down'] = is_down_machine
        grid.append(row)

        totals['planned_hours'] += wk_hours
        totals['avail_hours'] += wk_avail

    # Sort: workshop order first, then machines with plans/alerts first, then alphabetical
    wk_idx = {k: i for i, k in enumerate(WORKSHOP_ORDER)}
    grid.sort(key=lambda r: (
        0 if r['has_any_plan'] else (1 if (r['is_down'] or r['alerts']['faults'] or r['alerts']['to']) else 2),
        wk_idx.get(r['workshop_key'], 9),
        r['label'].lower(),
    ))
    totals['planned_hours'] = round(totals['planned_hours'], 1)
    totals['avail_hours'] = round(totals['avail_hours'], 1)
    return grid, totals


def build_planner_dashboard(default_cap=DAY_CAPACITY_HOURS, include_weekends=False):
    """Build rich, honest dashboard context for the planner's home screen '/'."""
    from sqlalchemy.orm import joinedload as _jl

    today = now_local().date()
    tomorrow = today + timedelta(days=1)
    next7 = today + timedelta(days=7)

    today_plans = (PlanProduction.query
                   .options(_jl(PlanProduction.machine), _jl(PlanProduction.order_line).joinedload(PlanOrderLine.order))
                   .filter(PlanProduction.prod_date == today, PlanProduction.status != 'cancelled')
                   .order_by(PlanProduction.priority.desc(), PlanProduction.id.asc())
                   .all())
    tomorrow_plans = (PlanProduction.query
                      .options(_jl(PlanProduction.machine), _jl(PlanProduction.order_line).joinedload(PlanOrderLine.order))
                      .filter(PlanProduction.prod_date == tomorrow, PlanProduction.status != 'cancelled')
                      .order_by(PlanProduction.priority.desc(), PlanProduction.id.asc())
                      .all())
    overdue_plans_cnt = (PlanProduction.query
                         .filter(PlanProduction.status.in_(['planned', 'in_progress']),
                                 PlanProduction.prod_date < today)
                         .count())
    done_today_cnt = sum(1 for p in today_plans if p.status == 'done')
    inprog_today_cnt = sum(1 for p in today_plans if p.status == 'in_progress')

    # Upcoming order lines (next 7 days + overdue)
    upcoming_lines = (PlanOrderLine.query
                      .options(_jl(PlanOrderLine.order))
                      .filter(PlanOrderLine.ship_date.isnot(None),
                              PlanOrderLine.ship_date <= next7)
                      .order_by(PlanOrderLine.ship_date.asc())
                      .limit(12).all())
    open_orders_cnt = PlanOrder.query.filter(PlanOrder.status.notin_(['done', 'cancelled'])).count()

    # Machine load for today (1-day grid, only production machines)
    grid_today, _ = compute_load_grid(
        [today], default_cap=default_cap, include_weekends=True,
        only_planning=True, only_busy=False, show_empty_machines=True
    )
    machine_cards = []
    free_cnt = busy_cnt = down_cnt = 0
    by_workshop = {}
    for row in grid_today:
        if not row['machine_id']:
            continue
        cell = row['cells'][0]
        st = row['status']
        if st == 'broken' or cell['is_down']:
            state = 'down'
            down_cnt += 1
        elif cell['total'] > 0:
            state = 'busy'
            busy_cnt += 1
        else:
            state = 'free'
            free_cnt += 1
        entry = {
            'id': row['machine_id'],
            'name': row['label'],
            'workshop_key': row['workshop_key'],
            'workshop_label': row['workshop_label'],
            'workshop_icon': row['workshop_icon'],
            'status': st,
            'state': state,
            'hours': cell['total'],
            'done_hours': cell['done_today_h'],
            'avail': cell['avail'],
            'pct': cell['pct'],
            'free_h': cell['free_h'],
            'tags': cell['tags'],
            'reasons': cell['status_reasons'],
            'plans': cell['plans'],
        }
        machine_cards.append(entry)
        wkey = row['workshop_key']
        wb = by_workshop.setdefault(wkey, {
            'key': wkey,
            'label': row['workshop_label'],
            'icon': row['workshop_icon'],
            'machines': 0, 'busy': 0, 'free': 0, 'down': 0,
            'planned_h': 0.0, 'avail_h': 0.0,
        })
        wb['machines'] += 1
        if state == 'down':
            wb['down'] += 1
        elif state == 'busy':
            wb['busy'] += 1
        else:
            wb['free'] += 1
        wb['planned_h'] += cell['total']
        wb['avail_h'] += cell['avail']

    workshops_summary = [by_workshop[k] for k in WORKSHOP_ORDER if k in by_workshop]
    down_machines = [m for m in machine_cards if m['state'] == 'down']
    busy_machines = [m for m in machine_cards if m['state'] == 'busy']
    free_machines = [m for m in machine_cards if m['state'] == 'free']

    return {
        'today': today,
        'today_nl': nl_date_long(today),
        'tomorrow': tomorrow,
        'today_plans': today_plans,
        'tomorrow_plans': tomorrow_plans,
        'overdue_plans_cnt': overdue_plans_cnt,
        'done_today_cnt': done_today_cnt,
        'inprog_today_cnt': inprog_today_cnt,
        'upcoming_lines': upcoming_lines,
        'open_orders_cnt': open_orders_cnt,
        'workshops_summary': workshops_summary,
        'down_machines': down_machines,
        'busy_machines': busy_machines,
        'free_machines': free_machines[:12],
        'all_machine_cards': machine_cards,
        'presets': get_quick_line_presets(),
        'kpis': {
            'today_total': len(today_plans),
            'today_done': done_today_cnt,
            'today_inprog': inprog_today_cnt,
            'tomorrow_total': len(tomorrow_plans),
            'overdue_plans': overdue_plans_cnt,
            'busy_machines': busy_cnt,
            'free_machines': free_cnt,
            'down_machines': down_cnt,
            'open_orders': open_orders_cnt,
        },
    }
