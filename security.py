import re
"""Roles, group permissions, and access decorators."""
from functools import wraps
from flask import flash, redirect, url_for, request
from flask_login import current_user
from flask_babel import gettext as _
from models import GroupPermission, ResponsibleGroup, Verantwoordelijke

# Role hierarchy: admin > director > technician > user
# admin: full access, can modify program settings
# director/technician/user: access controlled by allowed_sections and group permissions

# Role hierarchy: admin > director > technician > user
# admin: full access, can modify program settings
# director/technician/user: access controlled by allowed_sections and group permissions

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login'))
            if not current_user.has_role(*roles):
                flash(_('Access denied. Insufficient rights.'), 'error')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


# ── Права внутри роли Director (Тим, Питер, Тис, Хавьер, Руслан) ──
# У каждого директора — один из аккаунтов. Полный доступ у Начальника ТС
# (is_head_of_ts: Руслан / аккаунт director / admin). У остальных директоров
# — только просмотр, кроме явно разрешённых действий (по именам).

def _name_words(user):
    return ((getattr(user, 'display_name', '') or '') + ' ' +
            (getattr(user, 'username', '') or '')).lower()


def name_matches(user, *words):
    """Совпадение по имени с границами слова («tim» не найдёт «martin»)."""
    nm = _name_words(user)
    for w in words:
        if re.search(r'(^|[^a-z])' + re.escape(w.lower()) + r'([^a-z]|$)', nm):
            return True
    return False


def director_can(*names, user=None):
    """Может ли пользователь ВЫПОЛНЯТЬ действие (не только смотреть)
    в модуле, где простым директорам доступен только просмотр.

    admin и Начальник ТС — всегда; простой director — только если его имя
    в списке names (напр. director_can('tim', 'peter')); механики и прочие
    роли проходят (их фильтрует role_required на маршруте).
    """
    u = user or current_user
    if not (u and getattr(u, 'is_authenticated', False)):
        return False
    if u.has_role('admin') or is_head_of_ts(u):
        return True
    if u.has_role('director'):
        return bool(names) and name_matches(u, *names)
    return True


def director_only(*names):
    """Декоратор: фильтр прав внутри роли Director (см. director_can)."""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login'))
            if not director_can(*names):
                flash(_('Access denied. Insufficient rights.'), 'error')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator

_group_perm_cache = {}   # user_id -> (expires_at, {section_key: (v,c,e,d)})


def invalidate_group_perm_cache(user_id=None):
    """Сброс кэша прав (после смены доступов в настройках)."""
    if user_id is None:
        _group_perm_cache.clear()
    else:
        _group_perm_cache.pop(user_id, None)


def _load_user_group_permissions(user):
    """Права группы пользователя: {section_key: (can_view, can_create, can_edit, can_delete)}.

    Только простые значения — ORM-объекты нельзя хранить между запросами.
    """
    def _pack(perms):
        return {p.section_key: (bool(p.can_view), bool(p.can_create), bool(p.can_edit), bool(p.can_delete))
                for p in perms}
    if user.person_id:
        person = Verantwoordelijke.query.get(user.person_id)
        if person and person.group_id:
            return _pack(GroupPermission.query.filter_by(group_id=person.group_id).all())
    # Fallback: look up group by role name (e.g. role='technician' -> group 'Technician')
    if user.role and user.role != 'admin':
        group = ResponsibleGroup.query.filter_by(access_level=user.role).first()
        if group:
            return _pack(GroupPermission.query.filter_by(group_id=group.id).all())
    return {}


def get_user_group_permissions(user):
    """Get permissions from user's group (via person_id link or role fallback).

    Кэш 30 сек: раньше каждый вызов (30+ на страницу в sidebar) шёл в SQL.
    """
    import time as _time
    uid = getattr(user, 'id', None)
    now = _time.time()
    if uid is not None:
        hit = _group_perm_cache.get(uid)
        if hit and hit[0] > now:
            return hit[1]
    perms = _load_user_group_permissions(user)
    if uid is not None:
        if len(_group_perm_cache) > 300:
            _group_perm_cache.clear()
        _group_perm_cache[uid] = (now + 30, perms)
    return perms

def user_has_section_access(section_key, action='view'):
    # Admin always has full access
    if current_user.role == 'admin':
        return True
    # Check group permissions first (for ResponsibleAuth delegate directly to its own method)
    if hasattr(current_user, '_person'):
        return current_user.has_section_access(section_key, action)
    group_perms = get_user_group_permissions(current_user)
    if section_key in group_perms:
        v, c, e, d = group_perms[section_key]
        if action == 'view': return v
        if action == 'create': return c
        if action == 'edit': return e
        if action == 'delete': return d
        return v
    # Section not in group permissions — check cached individual allowed_sections set
    allowed_set = getattr(current_user, '_allowed_sec_set', None)
    if allowed_set is None:
        try:
            allowed_set = {s.section_key for s in (getattr(current_user, 'allowed_sections', None) or [])}
        except Exception:
            allowed_set = set()
        try:
            current_user._allowed_sec_set = allowed_set
        except Exception:
            pass
    if section_key in allowed_set:
        if action in ('view', 'create', 'edit'):
            return True
        return False
    # No group perms and no individual override
    if group_perms:
        return False  # has a group but section not in group or allowed_sections
    # Fallback to access_level (only when no group permissions exist)
    if current_user.access_level == 'full':
        return True
    if current_user.access_level == 'limited':
        return False
    return section_key in allowed_set

def section_access_required(section_key, action='view'):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login'))
            if not user_has_section_access(section_key, action):
                flash(_('Access denied. Insufficient rights.'), 'error')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


# ── Права механика (role=technician) ─────────────────────────────
# Механик НЕ видит модули «Аналитика» и «Система».

MECHANIC_DENIED_PREFIXES = (
    'reports.', 'stats.', 'archive.',          # Аналитика
    'settings.', 'users.', 'audit_log.',       # Система
    'export.', 'invoices.',                    # финансы
    'purchase.',                               # закупки — только начальство
)

MECHANIC_DENIED_PATHS = (
    '/reports', '/stats', '/archive',
    '/settings', '/users', '/audit-log',
    '/invoices', '/export',
    '/purchase-requests',
)


def is_mechanic(user=None):
    u = user or current_user
    return bool(u and getattr(u, 'is_authenticated', False) and getattr(u, 'role', '') == 'technician')


def is_floor_user(user=None):
    """Ответственный «цеховой» пользователь (Bartek, Hqshem, Pablo, Safa…).

    Видит только: SToringen, TWO, Communicatie + карта своих участков.
    """
    u = user or current_user
    if not (u and getattr(u, 'is_authenticated', False)):
        return False
    if getattr(u, 'role', '') in ('admin', 'director', 'technician'):
        return False
    # ResponsibleAuth (person login) — узкое меню ТОЛЬКО если access_level=floor/limited/partial
    # (директора и механики в группе Director/Technician не должны блокироваться)
    if hasattr(u, '_person'):
        return getattr(u, 'role', '') == 'responsible' and getattr(u, 'access_level', '') in ('floor', 'limited', 'partial')
    # User с ролью user / responsible и доступом floor
    if getattr(u, 'role', '') in ('user', 'responsible') and getattr(u, 'access_level', '') in ('floor', 'limited', 'partial'):
        return True
    return False


def is_privileged(user=None):
    """Админ / начальник ТС / главный механик (в будущем)."""
    u = user or current_user
    return bool(u and getattr(u, 'is_authenticated', False) and u.has_role('admin', 'director'))


def is_owner_user(user=None):
    """Владелец системы (Ruslan Abasoff) — единственный, кому доступен русский.

    Его аккаунты: admin, director (начальник ТС), ruslan.abasoff (механик).

    ВАЖНО: сравниваем ТОЛЬКО username. Раньше здесь было и display_name —
    а его пользователь мог сам поменять в /profile и получить привилегии.
    """
    u = user or current_user
    if not u:
        return False
    uname = (getattr(u, 'username', '') or '').lower()
    return uname in ('admin', 'director', 'ruslan.abasoff')


def is_head_of_ts(user=None):
    """Начальник технической службы — Ruslan Abasoff. Только он и админ
    закрывают/переоткрывают заявки.

    Проверка идёт по username и роли, НЕ по display_name: имя пользователь
    меняет сам в /profile, и раньше достаточно было назваться «Ruslan»,
    чтобы получить права закрывать чужие заявки, править TWO и удалять фото.
    """
    u = user or current_user
    if not (u and getattr(u, 'is_authenticated', False)):
        return False
    if u.has_role('admin'):
        return True
    uname = (getattr(u, 'username', '') or '').lower()
    return uname in ('director', 'ruslan.abasoff')


def can_close_or_reopen(user=None):
    """Закрыть / переоткрыть заявку или TWO — только админ или начальник ТС."""
    return is_head_of_ts(user)


def get_user_section_ids(user):
    """Участки, которые видит пользователь. None = без ограничений."""
    u = user or current_user
    if not (u and getattr(u, 'is_authenticated', False)):
        return None
    if getattr(u, 'role', '') in ('admin', 'director', 'technician'):
        return None
    # архитектор — видит ВСЕ станки (только просмотр)
    if getattr(u, 'role', '') == 'architect' or (getattr(u, 'username', '') or '').lower() == 'architekt':
        return None
    # ответственный: свои участки
    if hasattr(u, '_person'):
        try:
            secs = list(u._person.resp_sections or [])
            return {s.id for s in secs} if secs else None
        except Exception:
            return None
    # обычный user: таблица user_section_allow
    try:
        secs = list(getattr(u, 'visible_sections', None) or [])
        if secs:
            return {s.id for s in secs}
    except Exception:
        pass
    # fallback: User.person_id → Verantwoordelijke.resp_sections
    try:
        pid = getattr(u, 'person_id', None)
        if pid:
            from models import Verantwoordelijke
            person = Verantwoordelijke.query.get(pid)
            if person and person.resp_sections:
                return {s.id for s in person.resp_sections}
    except Exception:
        pass
    return None


def get_hidden_machine_ids(user):
    u = user or current_user
    try:
        return {m.id for m in (getattr(u, 'hidden_machines', None) or [])}
    except Exception:
        return set()


def filter_machines_for_user(query, user=None):
    """SQLAlchemy query: только видимые станки пользователя."""
    from models import Machine
    u = user or current_user
    sec_ids = get_user_section_ids(u)
    hidden = get_hidden_machine_ids(u)
    q = query
    if sec_ids is not None:
        q = q.filter(Machine.section_id.in_(list(sec_ids)))
    if hidden:
        q = q.filter(~Machine.id.in_(list(hidden)))
    return q


def machine_visible_for_user(machine, user=None):
    u = user or current_user
    if not machine:
        return False
    sec_ids = get_user_section_ids(u)
    if sec_ids is not None and (machine.section_id or 0) not in sec_ids:
        return False
    if machine.id in get_hidden_machine_ids(u):
        return False
    return True


def mechanic_denied_endpoint(endpoint):
    """True, если механику нельзя на этот endpoint."""
    if not endpoint:
        return False
    return any(endpoint.startswith(p) for p in MECHANIC_DENIED_PREFIXES)


def enforce_mechanic_access():
    """Вызвать в before_request: 403/redirect для механика на аналитике и системе."""
    if not current_user.is_authenticated:
        return None
    if not is_mechanic(current_user):
        return None
    endpoint = getattr(request, 'endpoint', None) or ''
    path = getattr(request, 'path', '') or ''
    if mechanic_denied_endpoint(endpoint):
        flash(_('Access denied. Insufficient rights.'), 'error')
        return redirect(url_for('index'))
    for p in MECHANIC_DENIED_PATHS:
        if path == p or path.startswith(p + '/'):
            flash(_('Access denied. Insufficient rights.'), 'error')
            return redirect(url_for('index'))
    return None


# ── Цеховые ответственные (Bartek, Hqshem, Pablo, Safa…) ─────────
# Видят только: SToringen, TWO, Communicatie + карта своих участков.

FLOOR_ALLOWED_PREFIXES = (
    'faults.', 'two.', 'messages.', 'chat.', 'floor_plan',
    'index', 'change_password', 'logout', 'set_language',
    'static', 'profile', 'notifications.', 'mobile.',
    'switch_back', 'switch_user', 'gas.gas_quality_list', 'gas.gas_quality_new',
)

FLOOR_ALLOWED_PATHS = (
    '/faults', '/two', '/messages', '/chat', '/floor',
    '/profile', '/change-password', '/logout', '/notifications',
    '/set-language', '/set_language', '/mobile', '/switch-back', '/switch-user',
    '/gas/quality',
)


def enforce_floor_access():
    """Запрет модулей, которых нет в узком меню цехового пользователя."""
    if not current_user.is_authenticated:
        return None
    # Админ «под пользователем» — всегда может вернуться
    from flask import session
    if session.get('impersonate_admin_id'):
        return None
    if not is_floor_user(current_user):
        return None
    endpoint = getattr(request, 'endpoint', None) or ''
    path = getattr(request, 'path', '') or ''
    if endpoint and any(endpoint.startswith(p) or endpoint == p.rstrip('.') for p in FLOOR_ALLOWED_PREFIXES):
        return None
    if path == '/' or path.startswith('/static'):
        return None
    for p in FLOOR_ALLOWED_PATHS:
        if path == p or path.startswith(p + '/'):
            return None
    flash(_('Access denied. Insufficient rights.'), 'error')
    return redirect(url_for('floor_plan'))

# ── Планер (Lukas) ─────────────────────────────────────────────
# Правило владельца «он должен видеть только то, что для него открыто».
# Белый список (уточнён 2026-12-05 после входа Lukas в систему):
#   Станки (просмотр, БЕЗ раздела Пароли), Другие устройства (просмотр),
#   Planning / Klantorders / Werkvloer / Zo werkt het (полный доступ),
#   Storingsmeldingen — ПОЛНАЯ картина заявок + создание,
#   Onderhoudskalender — все события (месяцы переключаются) + квартальный план.
# Всё остальное — и в меню, и по прямому URL — закрыто.

PLANNER_ALLOWED_ENDPOINTS = {
    # каркас приложения
    'index', 'profile', 'change_password', 'logout', 'set_language',
    'work_hours_block', 'license_page', 'favicon',
    # Станки — только просмотр
    'machines.machines_list', 'machines.machine_detail', 'machines.machine_timeline',
    'machines.machine_scan_page', 'machines.machine_qr', 'machines.machines_map_3d',
    'machines.machine_parts',
    # Другие устройства — только просмотр
    'assets.assets_list', 'assets.assets_detail',
    # Storingen — просмотр + создание
    'faults.faults_list', 'faults.fault_new', 'faults.fault_detail',
    # Onderhoudskalender — текущий месяц + квартальный план (+ печать в PDF)
    'maintenance.maintenance_calendar', 'maintenance.maintenance_calendar_export',
    'maintenance.maintenance_yearly_plan',
    # собственные уведомления (счётчик в шапке), без модуля Communicatie
    'notifications.notifications_unread', 'notifications.notification_read', 'notifications.notifications_recent',
    # служебные API, которые зовут страницы выше
    'api.api_version', 'api.api_translate', 'api.api_machines_search',
    'api.api_machines_catalog', 'api.api_machine_faults', 'api.api_machines_faults_batch',
    'api.machine_qr', 'api.machine_barcode',
}

PLANNER_ALLOWED_PREFIXES = (
    'planning.', 'planning_orders.',   # модуль Planning — полный доступ
    'push_api.',                        # кнопка подписки на уведомления
    'offline.',                         # офлайн-CSRF/статус
)

PLANNER_ALLOWED_PATHS = (
    '/profile', '/change-password', '/logout', '/set-language', '/set_language',
    '/work-hours-block', '/license', '/favicon.ico',
)

# ── Архитектор (просмотр 3D-карты Moeskroen + все станки) ─────────
ARCHITECT_ALLOWED_ENDPOINTS = {
    'index', 'profile', 'change_password', 'logout', 'set_language',
    'work_hours_block', 'license_page', 'favicon',
    # Станки — полный просмотр (список + карточка со всеми характеристиками)
    'machines.machines_list', 'machines.machine_detail', 'machines.machine_timeline',
    'machines.machines_map_3d', 'machines.machine_qr', 'machines.machine_scan_page',
    'machines.machine_parts', 'machines.machine_saved_acts',
    'machines.saved_act_view', 'machines.saved_act_pdf', 'machines.machine_transfer_act',
    # Moeskroen — просмотр модуля (карта 2D/3D, план); запись запрещена
    'moeskroen.dashboard', 'moeskroen.plan', 'moeskroen.factory_map',
    'moeskroen.factory_map_2d', 'moeskroen.map3d',
    'moeskroen.api_map_all', 'moeskroen.api_3d_design', 'moeskroen.api_map_data',
    # уведомления / служебные API страниц выше
    'notifications.notifications_unread', 'notifications.notification_read', 'notifications.notifications_recent',
    'api.api_version', 'api.api_machines_search', 'api.api_machines_catalog',
    'api.api_machine_faults', 'api.api_machines_faults_batch',
    'api.machine_qr', 'api.machine_barcode',
}

ARCHITECT_ALLOWED_PREFIXES = (
    'push_api.', 'offline.',
)

ARCHITECT_ALLOWED_PATHS = (
    '/profile', '/change-password', '/logout', '/set-language', '/set_language',
    '/work-hours-block', '/license', '/favicon.ico',
)


def enforce_planner_access():
    """Запрет всего, что не в белом списке планера (Lukas).

    Вызывается из before_request ПОСЛЕ enforce_floor_access. Планер не
    является ни механиком, ни цеховым, поэтому до этого не был ничем
    ограничен — по прямому URL открывались склад, заказы, TWO, отчёты
    (урок сессии 2026-11-29: menu и route access могут расходиться в обе
    стороны).
    """
    if not current_user.is_authenticated:
        return None
    if not getattr(current_user, 'has_role', None):
        return None
    if not current_user.has_role('planner'):
        return None
    # Админ «под пользователем» — всегда может вернуться
    from flask import session
    if session.get('impersonate_admin_id'):
        return None
    endpoint = getattr(request, 'endpoint', None) or ''
    path = getattr(request, 'path', '') or ''
    if endpoint in PLANNER_ALLOWED_ENDPOINTS:
        return None
    if endpoint and any(endpoint.startswith(p) for p in PLANNER_ALLOWED_PREFIXES):
        return None
    if path == '/' or path.startswith('/static'):
        return None
    for p in PLANNER_ALLOWED_PATHS:
        if path == p or path.startswith(p + '/'):
            return None
    flash(_('Access denied. Insufficient rights.'), 'error')
    return redirect(url_for('index'))


def is_architect_user(user=None):
    """Просмотр Moeskroen + станков: роль architect или учётка Architekt."""
    u = user or current_user
    if not (u and getattr(u, 'is_authenticated', False)):
        return False
    if getattr(u, 'role', '') == 'architect':
        return True
    return (getattr(u, 'username', '') or '').lower() == 'architekt'


def enforce_architect_access():
    """Белый список архитектора: Moeskroen + станки (просмотр).

    Как у планёра — иначе по прямому URL открываются склад, заявки, отчёты.
    Запись в 3D-дизайн (POST /moeskroen/api/3d-design) запрещена.
    """
    if not current_user.is_authenticated:
        return None
    if not getattr(current_user, 'has_role', None):
        return None
    if not is_architect_user(current_user):
        return None
    from flask import session
    if session.get('impersonate_admin_id'):
        return None
    # view-only: сохранение дизайна 3D-карты запрещено
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        endpoint = getattr(request, 'endpoint', None) or ''
        if endpoint == 'moeskroen.api_3d_design':
            flash(_('Access denied. Insufficient rights.'), 'error')
            return redirect(url_for('moeskroen.factory_map'))
    endpoint = getattr(request, 'endpoint', None) or ''
    path = getattr(request, 'path', '') or ''
    if endpoint in ARCHITECT_ALLOWED_ENDPOINTS:
        return None
    if endpoint and any(endpoint.startswith(p) for p in ARCHITECT_ALLOWED_PREFIXES):
        return None
    if path == '/' or path.startswith('/static'):
        return None
    for p in ARCHITECT_ALLOWED_PATHS:
        if path == p or path.startswith(p + '/'):
            return None
    flash(_('Access denied. Insufficient rights.'), 'error')
    return redirect(url_for('index'))
