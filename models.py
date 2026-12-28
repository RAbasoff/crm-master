from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta, timezone
from sqlalchemy import Numeric
import os as _os

db = SQLAlchemy()


# Зафиксированный часовой пояс программы (с авто-переводом зима/лето через tzdata)
APP_TZ = 'Europe/Brussels'


def now_local():
    """Текущее местное время Europe/Brussels (DST: CET/CEST — автоматически)."""
    _os.environ.setdefault('APP_TIMEZONE', APP_TZ)
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(APP_TZ)).replace(tzinfo=None)
    except Exception:
        # запасной вариант: UTC + 1/+2 не нужен — лучше системное время
        return datetime.now()


_TIME_SYNC = {'at': None}  # datetime of last successful sync


def time_needs_sync():
    """Сверка с сервером: в 03:00 и каждые 6 часов."""
    now = now_local()
    last = _TIME_SYNC.get('at')
    if not last:
        return True
    # каждые 6 часов
    if (now - last).total_seconds() >= 6 * 3600:
        return True
    # в 03:00–03:59 — принудительная сверка, если ещё не было после 3 утра
    if now.hour == 3 and (last.date() < now.date() or last.hour < 3):
        return True
    return False


def sync_app_time(log_to_db=True):
    """Синхронизация/проверка времени: Europe/Brussels ↔ UTC-сервер."""
    _os.environ['APP_TIMEZONE'] = APP_TZ
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        from zoneinfo import ZoneInfo
        loc = datetime.now(ZoneInfo(APP_TZ)).replace(tzinfo=None)
    except Exception:
        loc = datetime.now()
    offset = round((loc - utc).total_seconds() / 3600.0, 2)
    msg = f'TIME SYNC: tz={APP_TZ} utc={utc:%Y-%m-%d %H:%M:%S} local={loc:%Y-%m-%d %H:%M:%S} offset_h={offset}'
    print(msg)
    if log_to_db:
        try:
            from utils import log_system
            log_system('INFO', 'time', msg, source='sync_app_time')
        except Exception:
            pass
    _TIME_SYNC['at'] = loc
    return {'tz': APP_TZ, 'utc': utc, 'local': loc, 'offset_hours': offset}

# ============================================================
# ASSOCIATION TABLES
# ============================================================

user_machine = db.Table('user_machine',
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True),
    db.Column('machine_id', db.Integer, db.ForeignKey('machine.id'), primary_key=True)
)

section_responsible = db.Table('section_responsible',
    db.Column('section_id', db.Integer, db.ForeignKey('factory_section.id'), primary_key=True),
    db.Column('person_id', db.Integer, db.ForeignKey('client.id'), primary_key=True)
)

# Пользователь → видимые участки (пусто = без ограничения по участкам)
user_section_allow = db.Table('user_section_allow',
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True),
    db.Column('section_id', db.Integer, db.ForeignKey('factory_section.id'), primary_key=True)
)

# Исключение: станок скрыт у пользователя (даже на своём участке)
user_machine_deny = db.Table('user_machine_deny',
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True),
    db.Column('machine_id', db.Integer, db.ForeignKey('machine.id'), primary_key=True)
)

# ============================================================
# USER MODELS
# ============================================================

class User(UserMixin, db.Model):
    __tablename__ = 'user'
    # Ставка механика €/час (для расчёта экономического ущерба)
    hourly_rate = db.Column(db.Numeric(10, 2))
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    # password_plain kept as nullable column for schema compat; NEVER store secrets here
    password_plain = db.Column(db.String(200), nullable=True)
    login_count = db.Column(db.Integer, default=0)
    force_change_password = db.Column(db.Boolean, default=False)
    first_name = db.Column(db.String(100))
    last_name = db.Column(db.String(100))
    display_name = db.Column(db.String(200))
    phone = db.Column(db.String(50))  # мобильный телефон
    role = db.Column(db.String(20), default='user', index=True)
    access_level = db.Column(db.String(20), default='full')
    person_id = db.Column(db.Integer, db.ForeignKey('client.id'))
    is_active_user = db.Column(db.Boolean, default=True, index=True)
    hire_date = db.Column(db.Date)
    fire_date = db.Column(db.Date)
    # Постоянный доступ без привязки к графику (вне work-hours / idle logout)
    work_hours_exempt = db.Column(db.Boolean, default=False)
    visible_sections = db.relationship('FactorySection', secondary=lambda: user_section_allow, backref='allowed_users')
    hidden_machines = db.relationship('Machine', secondary=lambda: user_machine_deny, backref='hidden_from_users')
    # Язык интерфейса и уведомлений (ru/nl/en/pl)
    preferred_language = db.Column(db.String(5))
    created_at = db.Column(db.DateTime, default=now_local)

    assigned_machines = db.relationship('Machine', secondary='user_machine', backref='assigned_users')
    allowed_sections = db.relationship('UserSectionAccess', backref='user', lazy=True, cascade='all, delete-orphan')
    person = db.relationship('Verantwoordelijke', foreign_keys=[person_id])
    sent_messages = db.relationship('Message', foreign_keys='Message.sender_id', backref='sender', lazy=True, cascade='all, delete-orphan')
    received_messages = db.relationship('Message', foreign_keys='Message.receiver_id', backref='receiver', lazy=True, cascade='all, delete-orphan')
    notifications = db.relationship('Notification', backref='user', lazy=True, cascade='all, delete-orphan')
    fault_reports = db.relationship('FaultReport', foreign_keys='FaultReport.reporter_id', back_populates='reporter', lazy=True)
    work_reports = db.relationship('WorkReport', backref='technician', lazy=True)

    @property
    def name(self):
        """Human-readable name: display_name or first+last or username."""
        if self.display_name and self.display_name.strip():
            return self.display_name.strip()
        full = ((self.first_name or '') + ' ' + (self.last_name or '')).strip()
        return full or self.username

    def ensure_display_name(self):
        if not self.display_name or not self.display_name.strip():
            full = ((self.first_name or '') + ' ' + (self.last_name or '')).strip()
            self.display_name = full or self.username

    def set_password(self, password, save_plain=False):
        """Set password hash only. Plaintext is never stored (save_plain is ignored)."""
        self.password_hash = generate_password_hash(password)
        self.password_plain = None

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self):
        return bool(self.is_active_user)

    def has_role(self, *roles):
        if self.role in roles:
            return True
        # Начальник ТС (Ruslan, аккаунт director) — полный доступ везде:
        # проверка ТОЛЬКО по username (display_name пользователь может менять в /profile)
        if 'admin' in roles and self.role == 'director':
            if (self.username or '').lower() in ('director', 'ruslan.abasoff'):
                return True
        return False

    def _perm_snapshot(self):
        """Снимок всех прав одним разом (кэш на инстанте на время запроса)."""
        snap = getattr(self, '_perm_snap', None)
        if snap is not None:
            return snap
        group_perms = {}
        has_group = False
        if self.person_id:
            try:
                person = db.session.get(Verantwoordelijke, self.person_id)
            except Exception:
                person = None
            if person and person.group_id:
                perms = GroupPermission.query.filter_by(group_id=person.group_id).all()
                if perms:
                    has_group = True
                    group_perms = {p.section_key: p for p in perms}
        if not has_group and self.role and self.role != 'admin':
            try:
                group = ResponsibleGroup.query.filter_by(access_level=self.role).first()
            except Exception:
                group = None
            if group:
                perms = GroupPermission.query.filter_by(group_id=group.id).all()
                if perms:
                    has_group = True
                    group_perms = {p.section_key: p for p in perms}
        individual = set()
        try:
            individual = {a.section_key for a in self.allowed_sections}
        except Exception:
            pass
        snap = {'group': group_perms, 'has_group': has_group,
                'individual': individual, 'access_level': self.access_level}
        self._perm_snap = snap
        return snap

    def invalidate_perm_cache(self):
        self._perm_snap = None

    def has_section_access(self, section_key, action='view'):
        """Check if user has access to a specific section."""
        if self.has_role('admin'):
            return True
        snap = self._perm_snapshot()
        perm = snap['group'].get(section_key)
        if perm is not None:
            if action == 'view': return bool(perm.can_view)
            if action == 'create': return bool(perm.can_create)
            if action == 'edit': return bool(perm.can_edit)
            if action == 'delete': return bool(perm.can_delete)
            return bool(perm.can_view)
        if section_key in snap['individual']:
            if action in ('view', 'create', 'edit'):
                return True
            return False
        if snap['has_group']:
            return False
        al = snap['access_level']
        if al == 'full':
            return True
        if al == 'limited':
            return False
        return section_key in snap['individual']

class UserSectionAccess(db.Model):
    __tablename__ = 'user_section_access'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    section_key = db.Column(db.String(50), nullable=False)

# ============================================================
# FACTORY MODELS
# ============================================================

class FactorySection(db.Model):
    __tablename__ = 'factory_section'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    section_type = db.Column(db.String(50), default='workshop')
    color = db.Column(db.String(20), default='#3498db')
    floor_x = db.Column(db.Float, default=10)
    floor_y = db.Column(db.Float, default=10)
    width = db.Column(db.Float, default=25)
    height = db.Column(db.Float, default=25)
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)

    responsible_user = db.relationship('User', foreign_keys=[responsible_user_id], backref='administered_sections')
    responsible_persons = db.relationship('Verantwoordelijke', secondary=section_responsible, backref='resp_sections')
    machines = db.relationship('Machine', backref='section', lazy=True, cascade='all, delete-orphan')

class Machine(db.Model):
    __tablename__ = 'machine'
    # Стоимость простоя €/час (для расчёта экономического ущерба)
    loss_per_hour = db.Column(db.Numeric(10, 2))
    # Плановая производительность (правило владельца 2026-11-28:
    # часы стадии = количество / производительность). Единица — plan_rate_unit:
    # 'kg' (кг/ч: VEMAG, Seydelman, Boldt, резка, замес) или
    # 'pcs' (шт/ч: CAVECO, упаковка, этикетирование) — правило владельца 2026-11-30.
    plan_rate_kg_per_hour = db.Column(db.Float)
    plan_rate_unit = db.Column(db.String(10), default='kg')
    in_planning = db.Column(db.Boolean, nullable=False, default=True)
    planning_hours_per_day = db.Column(db.Float)  # None = standaard dagcapaciteit (8/12/16u)
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    serial_number = db.Column(db.String(100))
    machine_type = db.Column(db.String(100))
    manufacturer = db.Column(db.String(200))
    year_of_manufacture = db.Column(db.Integer)
    installation_location = db.Column(db.String(300))
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    responsible_person_id = db.Column(db.Integer, db.ForeignKey('client.id'))
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'))
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    photo = db.Column(db.String(300))
    marker_size = db.Column(db.Integer, default=45)
    marker_shape = db.Column(db.String(20), default='circle')
    status = db.Column(db.String(20), default='active', index=True)
    floor_x = db.Column(db.Float, default=50)
    floor_y = db.Column(db.Float, default=50)
    # Характеристики станка
    dim_length_mm = db.Column(db.Float)   # габарит Д×Ш×В
    dim_width_mm = db.Column(db.Float)
    dim_height_mm = db.Column(db.Float)
    power_voltage = db.Column(db.String(20))  # 220 / 380 / 400 / other
    power_kw = db.Column(db.Float)            # мощность, кВт
    air_usage_m3h = db.Column(db.Float)       # сжатый воздух, м³/ч
    water_usage_lmin = db.Column(db.Float)    # вода, л/мин
    gas_usage_m3h = db.Column(db.Float)       # природный газ, м³/ч
    gas_natural = db.Column(db.Boolean, default=False)   # природный газ
    gas_nitrogen = db.Column(db.Boolean, default=False)  # азот
    gas_co2 = db.Column(db.Boolean, default=False)       # углекислый газ
    nitrogen_usage_m3h = db.Column(db.Float)  # азот, м³/ч
    co2_usage_m3h = db.Column(db.Float)       # CO₂, м³/ч
    created_at = db.Column(db.DateTime, default=now_local)

    responsible_user = db.relationship('User', foreign_keys=[responsible_user_id], backref='responsible_machines')
    responsible_person = db.relationship('Verantwoordelijke', foreign_keys=[responsible_person_id])
    contractor_rel = db.relationship('Contractor', foreign_keys=[contractor_id], back_populates='machines')
    fault_reports = db.relationship('FaultReport', back_populates='machine', lazy=True)
    spare_parts = db.relationship('MachineSparePart', backref='machine', lazy=True, cascade='all, delete-orphan')
    documents = db.relationship('MachineDocument', backref='machine', lazy=True, cascade='all, delete-orphan')
    maintenance_records = db.relationship('MaintenanceRecord', backref='machine', lazy=True, cascade='all, delete-orphan')
    parts = db.relationship('MachinePart', backref='machine', lazy=True, cascade='all, delete-orphan')

class MachinePart(db.Model):
    __tablename__ = 'machine_part'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    part_number = db.Column(db.String(100))
    description = db.Column(db.Text)
    category = db.Column(db.String(50), default='mechanical')
    installed_date = db.Column(db.Date)
    lifespan_days = db.Column(db.Integer)
    last_replacement = db.Column(db.Date)
    next_replacement = db.Column(db.Date)
    replacement_interval_days = db.Column(db.Integer)
    last_maintenance = db.Column(db.Date)
    next_maintenance = db.Column(db.Date)
    maintenance_interval_days = db.Column(db.Integer)
    status = db.Column(db.String(20), default='ok')
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)

    responsible_user = db.relationship('User', foreign_keys=[responsible_user_id])
    logs = db.relationship('PartMaintenanceLog', backref='part', lazy=True, order_by='PartMaintenanceLog.date.desc()', cascade='all, delete-orphan')

class PartMaintenanceLog(db.Model):
    __tablename__ = 'part_maintenance_log'
    id = db.Column(db.Integer, primary_key=True)
    part_id = db.Column(db.Integer, db.ForeignKey('machine_part.id'), nullable=False, index=True)
    action = db.Column(db.String(30), nullable=False)
    description = db.Column(db.Text)
    performed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    date = db.Column(db.DateTime, nullable=False, default=now_local)
    cost = db.Column(Numeric(10, 2), default=0)
    notes = db.Column(db.Text)
    performer = db.relationship('User', foreign_keys=[performed_by])

class MachineDocument(db.Model):
    __tablename__ = 'machine_document'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False)
    doc_type = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    uploaded_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    uploaded_at = db.Column(db.DateTime, default=now_local)
    uploader = db.relationship('User', foreign_keys=[uploaded_by])

class MaintenanceRecord(db.Model):
    __tablename__ = 'maintenance_record'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False, index=True)
    maintenance_type = db.Column(db.String(50), nullable=False)
    description = db.Column(db.Text, nullable=False)
    performed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    date_performed = db.Column(db.DateTime, nullable=False)
    next_maintenance = db.Column(db.DateTime)
    cost = db.Column(Numeric(10, 2), default=0)
    parts_used = db.Column(db.Text)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    performer = db.relationship('User', foreign_keys=[performed_by])
    photos = db.relationship('MaintenancePhoto', backref='maintenance', lazy=True, cascade='all, delete-orphan')

class MaintenancePhoto(db.Model):
    __tablename__ = 'maintenance_photo'
    id = db.Column(db.Integer, primary_key=True)
    maintenance_id = db.Column(db.Integer, db.ForeignKey('maintenance_record.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

plan_workers = db.Table('plan_workers',
    db.Column('plan_id', db.Integer, db.ForeignKey('maintenance_plan.id'), primary_key=True),
    db.Column('worker_id', db.Integer, db.ForeignKey('worker.id'), primary_key=True)
)


class MachineTOChecklist(db.Model):
    """Чек-лист ТО по станку: пункты на каждую периодичность."""
    __tablename__ = 'machine_to_checklist'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False, index=True)
    period = db.Column(db.String(20), nullable=False, index=True)
    # daily, weekly, biweekly, monthly, quarterly, semiannual, yearly
    text = db.Column(db.String(500), nullable=False)
    sort_order = db.Column(db.Integer, default=0)
    is_active = db.Column(db.Boolean, default=True)
    machine = db.relationship('Machine', backref='to_checklists')


class MaintenancePlan(db.Model):
    __tablename__ = 'maintenance_plan'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=True)
    equipment_id = db.Column(db.Integer, nullable=True)  # другое оборудование
    # Mule-устройство (запись Mule-onderhoud = equipment_maintenance.id):
    # ТО муле и ТО станка, где он стоит, — разные работы, но видны в одном списке
    mule_id = db.Column(db.Integer, nullable=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    maintenance_type = db.Column(db.String(50), default='preventive')
    status = db.Column(db.String(20), default='planned')
    planned_start = db.Column(db.Date, nullable=False)
    planned_end = db.Column(db.Date)
    # Коридор (окно) выполнения ТО: начало = planned_start, конец = planned_end
    # Если planned_end пуст — окно 4 дня от planned_start (переносится drag/resize)
    window_days = db.Column(db.Integer, default=4)
    actual_start = db.Column(db.Date)
    actual_end = db.Column(db.Date)
    is_external = db.Column(db.Boolean, default=False)
    company_name = db.Column(db.String(200))
    company_contact = db.Column(db.String(200))
    company_person = db.Column(db.String(200))
    offer_file = db.Column(db.String(300))
    worker_id = db.Column(db.Integer, db.ForeignKey('worker.id'))
    parts_used = db.Column(db.Text)
    cost = db.Column(Numeric(10, 2), default=0)
    report = db.Column(db.Text)
    work_act_file = db.Column(db.String(300))
    next_maintenance = db.Column(db.Date)
    recurrence = db.Column(db.String(20))  # none/weekly/biweekly/monthly/quarterly/yearly
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine', backref='maintenance_plans')
    worker = db.relationship('Monteur', foreign_keys=[worker_id], backref='maintenance_plans')
    workers = db.relationship('Monteur', secondary=plan_workers, backref='plans')
    creator = db.relationship('User', foreign_keys=[created_by])
    equipment = db.relationship('Equipment', foreign_keys=[equipment_id],
                                primaryjoin='MaintenancePlan.equipment_id == Equipment.id')
    mule = db.relationship('EquipmentMaintenance', foreign_keys=[mule_id],
                           primaryjoin='MaintenancePlan.mule_id == EquipmentMaintenance.id')

    def window_end_date(self):
        """Конец окна ТО: planned_end или planned_start + window_days - 1."""
        if self.planned_end:
            return self.planned_end
        days = (self.window_days or 4) - 1
        return self.planned_start + timedelta(days=max(days, 0))


class WorkEvent(db.Model):
    """События «Календаря текущих работ»: работы, совещания, перемещения, важные даты."""
    __tablename__ = 'work_event'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    event_kind = db.Column(db.String(30), default='work')  # work/meeting/move/important
    # Важность: low / normal / high / critical
    priority = db.Column(db.String(20), default='normal')
    color = db.Column(db.String(20), default='')  # пусто = цвет по типу
    date_start = db.Column(db.Date, nullable=False)
    date_end = db.Column(db.Date)  # если многодневное
    # Периодичность: none/daily/weekly/biweekly/monthly
    recurrence = db.Column(db.String(20), default='none')
    all_day = db.Column(db.Boolean, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    creator = db.relationship('User', foreign_keys=[created_by])

    def end_date(self):
        return self.date_end or self.date_start

    def expand_occurrences(self, month_start, month_end, limit=400):
        """Виртуальные повторения в интервале [month_start, month_end). Выходные пропускаем."""
        rec = (self.recurrence or 'none').lower()
        def _workday(d):
            return d.weekday() < 5  # пн–пт
        if rec in ('none', '', 'no'):
            if month_start <= self.date_start < month_end and _workday(self.date_start):
                yield self.date_start, self.end_date()
            return
        d = self.date_start
        span = (self.end_date() - self.date_start).days
        n = 0
        while n < limit and d < month_end:
            if d >= month_start and _workday(d):
                yield d, d + timedelta(days=span)
            if rec == 'daily':
                d += timedelta(days=1)
            elif rec == 'weekly':
                d += timedelta(weeks=1)
            elif rec == 'biweekly':
                d += timedelta(weeks=2)
            elif rec == 'monthly':
                try:
                    d = d.replace(year=d.year + (1 if d.month == 12 else 0), month=(d.month % 12) + 1)
                except ValueError:
                    d = d.replace(year=d.year + (1 if d.month == 12 else 0), month=(d.month % 12) + 1, day=28)
            else:
                break
            n += 1

class MaintenanceSchedule(db.Model):
    """Per-machine/equipment maintenance schedule template. Generator creates MaintenancePlan entries from these."""
    __tablename__ = 'maintenance_schedule'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=True, index=True)
    equipment_id = db.Column(db.Integer, nullable=True, index=True)  # Equipment or custom target
    target_type = db.Column(db.String(20), default='machine')  # machine / equipment / custom
    target_name = db.Column(db.String(200))  # display name for custom targets
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    maintenance_type = db.Column(db.String(50), default='preventive')
    recurrence = db.Column(db.String(20), nullable=False)  # weekly/biweekly/monthly/quarterly/semiannual/yearly
    preferred_dow = db.Column(db.Integer)  # 0=Mon..6=Sun, NULL=any
    preferred_day = db.Column(db.Integer)  # 1-28 for monthly, NULL=auto
    months_ahead = db.Column(db.Integer, default=3)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine', backref='maintenance_schedules')

class MachineSparePart(db.Model):
    __tablename__ = 'machine_spare_part'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=False)
    quantity_needed = db.Column(db.Float, default=0)

    warehouse_item = db.relationship('VoorraadItem')

class MachineConsumable(db.Model):
    __tablename__ = 'machine_consumable'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=False, index=True)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=False, index=True)
    quantity_per_use = db.Column(db.Float, default=1)
    notes = db.Column(db.Text)
    last_issued_at = db.Column(db.DateTime)
    added_at = db.Column(db.DateTime, default=now_local)

    # cascade='all' (без delete-orphan): удаление Machine/VoorraadItem чистит связи,
    # но переассигнация/отвязка не удаляет строку автоматически.
    machine = db.relationship('Machine', backref=db.backref('consumables', lazy=True, cascade='all'))
    warehouse_item = db.relationship('VoorraadItem', backref=db.backref('linked_machines', lazy=True, cascade='all'))

    __table_args__ = (db.UniqueConstraint('machine_id', 'warehouse_item_id', name='uq_machine_consumable'),)

class ToolWear(db.Model):
    __tablename__ = 'tool_wear'
    id = db.Column(db.Integer, primary_key=True)
    machine_name = db.Column(db.String(200), nullable=False)
    tool_name = db.Column(db.String(200), nullable=False)
    cycle_days = db.Column(db.Integer, default=14)
    wear_percent = db.Column(db.Float, default=0)
    critical_percent = db.Column(db.Float, default=80)
    last_replaced = db.Column(db.Date)
    notes = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)
    updated_by = db.Column(db.Integer, db.ForeignKey('user.id'))


class AppSetting(db.Model):
    """Ключ-значение: тарифы и прочие настройки (ставка механика и т.п.)."""
    __tablename__ = 'app_setting'
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(200))


class ToolWearActDocument(db.Model):
    """Акт заточки ножей от подрядчика — один документ на все ножи (A4)."""
    __tablename__ = 'tool_wear_act_document'
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(500))
    received_date = db.Column(db.Date)   # дата получения заточенных ножей
    uploaded_at = db.Column(db.DateTime, default=now_local)
    uploaded_by = db.Column(db.Integer, db.ForeignKey('user.id'))

# ============================================================
# CONTRACTOR MODELS
# ============================================================

class ResponsibleGroup(db.Model):
    __tablename__ = 'responsible_group'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    access_level = db.Column(db.String(20), default='user')  # admin, director, technician, user, quality
    created_at = db.Column(db.DateTime, default=now_local)
    members = db.relationship('Verantwoordelijke', backref='resp_group', lazy=True)
    permissions = db.relationship('GroupPermission', backref='group', lazy=True, cascade='all, delete-orphan')

class GroupPermission(db.Model):
    __tablename__ = 'group_permission'
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey('responsible_group.id'), nullable=False)
    section_key = db.Column(db.String(50), nullable=False)
    can_view = db.Column(db.Boolean, default=False)
    can_create = db.Column(db.Boolean, default=False)
    can_edit = db.Column(db.Boolean, default=False)
    can_delete = db.Column(db.Boolean, default=False)
    
    __table_args__ = (db.UniqueConstraint('group_id', 'section_key'),)

class Verantwoordelijke(db.Model):
    __tablename__ = 'client'
    id = db.Column(db.Integer, primary_key=True)
    naam = db.Column(db.String(200), nullable=False)
    company = db.Column(db.String(200))
    position = db.Column(db.String(100))
    telefoon = db.Column(db.String(50))
    telefoon2 = db.Column(db.String(50))
    internal_phone = db.Column(db.String(50))
    work_phone = db.Column(db.String(50))  # рабочий телефон
    email = db.Column(db.String(100))
    website = db.Column(db.String(200))
    adres = db.Column(db.String(300))
    postcode = db.Column(db.String(20))
    stad = db.Column(db.String(100))
    land = db.Column(db.String(100), default='Nederland')
    kvk_nummer = db.Column(db.String(50))
    btw_nummer = db.Column(db.String(50))
    iban = db.Column(db.String(50))
    contract_nummer = db.Column(db.String(100))
    contract_start = db.Column(db.Date)
    contract_einde = db.Column(db.Date)
    service_type = db.Column(db.String(200))
    group_id = db.Column(db.Integer, db.ForeignKey('responsible_group.id'))
    monteur_id = db.Column(db.Integer, db.ForeignKey('worker.id'))
    notities = db.Column(db.Text)
    aangemaakt = db.Column(db.DateTime, default=now_local)
    # Auth fields for responsible person login
    username = db.Column(db.String(80), unique=True, nullable=True)
    password_hash = db.Column(db.String(200))
    access_level = db.Column(db.String(20), default='floor')  # floor, full, limited
    is_active = db.Column(db.Boolean, default=True)
    last_login = db.Column(db.DateTime)
    login_count = db.Column(db.Integer, default=0)
    force_change_password = db.Column(db.Boolean, default=False)
    # Доступ 24/7: не ограничивать рабочими часами (механики-ответственные)
    work_hours_exempt = db.Column(db.Boolean, default=False)

    opdrachten = db.relationship('Opdracht', backref='verantwoordelijke', lazy=True)
    monteur = db.relationship('Monteur', foreign_keys=[monteur_id], backref='linked_persons')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)


class ResponsibleAuth(UserMixin):
    """Wrapper to make Verantwoordelijke compatible with Flask-Login"""
    def __init__(self, person):
        self._person = person
        self.id = f"r_{person.id}"  # prefixed ID to distinguish from User
        self.username = person.naam  # login = name
        self.display_name = person.naam
        self.is_active_user = person.is_active
        self.access_level = person.access_level or 'floor'
        self.allowed_sections = []
        self.assigned_machines = []  # responsible persons don't own machines
        self.fault_reports = []
        self.force_change_password = person.force_change_password or False
        # Доступ 24/7 — без него механика шлюз рабочих часов выкидывает
        # на /work-hours-block (было у Aris: группа Technician, вход невозможен)
        self.work_hours_exempt = bool(getattr(person, 'work_hours_exempt', False))

        # Derive role from group's access_level (director, technician, user)
        # so @role_required checks work correctly
        if person.resp_group and person.resp_group.access_level:
            self.role = person.resp_group.access_level
        else:
            self.role = 'responsible'

    @property
    def person(self):
        return self._person

    @property
    def person_id(self):
        return self._person.id

    @property
    def is_active(self):
        return bool(self.is_active_user)

    def has_role(self, *roles):
        # Check 'responsible' (legacy) AND the group-derived role
        if 'responsible' in roles:
            return True
        return self.role in roles

    def has_section_access(self, section_key, action='view'):
        """Check group permissions and individual overrides for this responsible person."""
        snap = getattr(self, '_perm_snap', None)
        if snap is None:
            try:
                ind = UserSectionAccess.query.filter_by(user_id=0).all()
                individual = {a.section_key for a in ind if a.section_key.startswith(f'resp_{self._person.id}:')}
            except Exception:
                individual = set()
            group_perms = {}
            if self._person.group_id:
                try:
                    perms = GroupPermission.query.filter_by(group_id=self._person.group_id).all()
                    group_perms = {p.section_key: p for p in perms}
                except Exception:
                    pass
            snap = {'individual': individual, 'group': group_perms}
            self._perm_snap = snap
        # 1. Check individual UserSectionAccess (resp_{id}:{section_key})
        if f'resp_{self._person.id}:{section_key}' in snap['individual']:
            if action in ('view', 'create', 'edit'):
                return True
            return False
        # 2. Check group permissions
        perm = snap['group'].get(section_key)
        if perm is not None:
            if action == 'view': return perm.can_view
            if action == 'create': return perm.can_create
            if action == 'edit': return perm.can_edit
            if action == 'delete': return perm.can_delete
            return perm.can_view
        return False

    def check_password(self, password):
        return self._person.check_password(password)

    def set_password(self, password, save_plain=False):
        self._person.set_password(password)
        self._person.force_change_password = False
        self.force_change_password = False


class Monteur(db.Model):
    __tablename__ = 'worker'
    id = db.Column(db.Integer, primary_key=True)
    naam = db.Column(db.String(200), nullable=False)
    telefoon = db.Column(db.String(50))
    specialisatie = db.Column(db.String(200))
    tarief_per_uur = db.Column(Numeric(10, 2), default=0)
    hire_date = db.Column(db.Date)
    fire_date = db.Column(db.Date)
    actief = db.Column(db.Boolean, default=True)
    sick_paid = db.Column(db.Boolean, default=True, nullable=False)
    vacation_paid = db.Column(db.Boolean, default=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    group_id = db.Column(db.Integer, db.ForeignKey('responsible_group.id'))
    opdrachten = db.relationship('Opdracht', backref='monteur', lazy=True)
    user = db.relationship('User', foreign_keys=[user_id], backref='worker_profile')
    resp_group = db.relationship('ResponsibleGroup', foreign_keys=[group_id], backref='workers')

class Contractor(db.Model):
    __tablename__ = 'contractor'
    id = db.Column(db.Integer, primary_key=True)
    company_name = db.Column(db.String(200), nullable=False)
    contact_person = db.Column(db.String(200))
    contact_position = db.Column(db.String(100))
    phone = db.Column(db.String(50))
    phone2 = db.Column(db.String(50))
    email = db.Column(db.String(100))
    website = db.Column(db.String(200))
    address = db.Column(db.String(300))
    postcode = db.Column(db.String(20))
    city = db.Column(db.String(100))
    country = db.Column(db.String(100), default='Nederland')
    kvk_number = db.Column(db.String(50))
    btw_number = db.Column(db.String(50))
    iban = db.Column(db.String(50))
    service_type = db.Column(db.String(200))
    contract_number = db.Column(db.String(100))
    contract_start = db.Column(db.Date)
    contract_end = db.Column(db.Date)
    notes = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now_local)
    employees = db.relationship('ContractorEmployee', backref='contractor', lazy=True, cascade='all, delete-orphan')
    machines = db.relationship('Machine', back_populates='contractor_rel', lazy=True)

class ContractorEmployee(db.Model):
    __tablename__ = 'contractor_employee'
    id = db.Column(db.Integer, primary_key=True)
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    position = db.Column(db.String(100))
    phone = db.Column(db.String(50))
    email = db.Column(db.String(100))
    notes = db.Column(db.Text)

# ============================================================
# WAREHOUSE MODELS
# ============================================================

class WarehouseGroup(db.Model):
    __tablename__ = 'warehouse_group'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    manufacturer = db.Column(db.String(200))
    description = db.Column(db.Text)
    # Какой это склад (правило владельца 2026-11-29):
    #   'technical' — склад ТЕХСЛУЖБЫ: запчасти и расходники к станкам.
    #                 Видят только техники/админ/директор.
    #   'factory'   — склады ФАБРИКИ: Magazijn CM (готовая продукция, приправы)
    #                 и Inkomende frigo (входящее сырьё). Их видит планировщик,
    #                 чтобы закрывать позиции заказа со склада.
    kind = db.Column(db.String(20), default='technical')  # technical|factory
    created_at = db.Column(db.DateTime, default=now_local)
    items = db.relationship('VoorraadItem', backref='group', lazy=True)

class VoorraadItem(db.Model):
    __tablename__ = 'warehouse_item'
    id = db.Column(db.Integer, primary_key=True)
    naam = db.Column(db.String(300), nullable=False)
    description = db.Column(db.Text)
    categorie = db.Column(db.String(100))
    group_id = db.Column(db.Integer, db.ForeignKey('warehouse_group.id'))
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'))
    supplier_part_number = db.Column(db.String(100))
    eenheid = db.Column(db.String(20), default='st')
    hoeveelheid = db.Column(db.Float, default=0)
    minimum = db.Column(db.Float, default=0)
    prijs = db.Column(Numeric(10, 2), default=0)
    locatie = db.Column(db.String(100))
    # New fields
    serial_number = db.Column(db.String(100))  # серийный номер
    expiry_date = db.Column(db.Date)  # срок годности
    barcode = db.Column(db.String(100))  # штрих-код
    # Consumable fields
    consumable_type = db.Column(db.String(50))
    consumable_subtype = db.Column(db.String(100))
    volume = db.Column(db.String(50))
    compatible_machines = db.Column(db.Text)
    replacement_interval = db.Column(db.String(50))
    last_replacement = db.Column(db.Date)
    next_replacement = db.Column(db.Date)
    aangemaakt = db.Column(db.DateTime, default=now_local)
    # Мягкое удаление (корзина для админа)
    is_deleted = db.Column(db.Boolean, default=False, index=True)
    deleted_at = db.Column(db.DateTime)
    deleted_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    contractor = db.relationship('Contractor', backref='warehouse_items')
    deleter = db.relationship('User', foreign_keys=[deleted_by])
    mutaties = db.relationship('VoorraadMutatie', backref='item', lazy=True, cascade='all, delete-orphan')
    reservations = db.relationship('WarehouseReservation', backref='item', lazy=True, cascade='all, delete-orphan')

class VoorraadMutatie(db.Model):
    __tablename__ = 'warehouse_movement'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=False, index=True)
    type = db.Column(db.String(10), nullable=False)
    hoeveelheid = db.Column(db.Float, nullable=False)
    opdracht_id = db.Column(db.Integer, db.ForeignKey('opdracht.id', ondelete='SET NULL'))
    opmerking = db.Column(db.Text)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))  # кто совершил
    aangemaakt = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id])

class WarehouseReservation(db.Model):
    """Резервирование товара под заказ/станок"""
    __tablename__ = 'warehouse_reservation'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    reserved_for = db.Column(db.String(200))  # для чего (заказ, станок, проект)
    reserved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    reserved_at = db.Column(db.DateTime, default=now_local)
    expires_at = db.Column(db.DateTime)  # когда истекает резерв
    notes = db.Column(db.Text)
    user = db.relationship('User', foreign_keys=[reserved_by])

class SupplierPrice(db.Model):
    """Цены от разных поставщиков на один товар.

    Поставщик — из справочника контрагентов (единый справочник, решение
    владельца 2026-11-21): contractor_id + копия имени для отображения.
    """
    __tablename__ = 'supplier_price'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=False)
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'))
    supplier_name = db.Column(db.String(200), nullable=False)
    price = db.Column(Numeric(10, 2), nullable=False)
    delivery_days = db.Column(db.Integer)  # срок доставки
    min_order = db.Column(db.Float)  # минимальный заказ
    notes = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=now_local)
    item = db.relationship('VoorraadItem', backref='supplier_prices')
    contractor = db.relationship('Contractor', backref='supplier_prices')

class Invoice(db.Model):
    __tablename__ = 'invoice'
    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(50), nullable=False)
    supplier = db.Column(db.String(200), nullable=False)
    invoice_date = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date)
    total = db.Column(Numeric(10, 2), default=0)
    status = db.Column(db.String(20), default='draft', index=True)
    rejection_reason = db.Column(db.Text)
    signed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    signed_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    signer = db.relationship('User', foreign_keys=[signed_by])
    creator = db.relationship('User', foreign_keys=[created_by])
    items = db.relationship('InvoiceItem', backref='invoice', lazy=True, cascade='all, delete-orphan')

class InvoiceItem(db.Model):
    __tablename__ = 'invoice_item'
    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'), nullable=False)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'))
    description = db.Column(db.String(300), nullable=False)
    quantity = db.Column(db.Float, default=1)
    unit_price = db.Column(Numeric(10, 2), default=0)
    total_price = db.Column(Numeric(10, 2), default=0)
    warehouse_item = db.relationship('VoorraadItem')

# ============================================================
# OPERATIONAL MODELS
# ============================================================

class FloorMapLine(db.Model):
    """Линии/разметка на карте цеха (рисование).

    section_id — линия является границей секции (визуал секции — только
    линия, без прямоугольников; карточка секции — отдельно).
    """
    __tablename__ = 'floor_map_line'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), default='Line')
    description = db.Column(db.Text, default='')
    color = db.Column(db.String(20), default='#2980b9')
    width = db.Column(db.Integer, default=3)  # толщина линии в пикселях
    points_json = db.Column(db.Text, default='[]')  # [{"x":..%,"y":..%}, ...]
    label_x = db.Column(db.Float)  # позиция подписи, % (None = у первой точки)
    label_y = db.Column(db.Float)
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), nullable=True, index=True)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    creator = db.relationship('User', foreign_keys=[created_by])
    section = db.relationship('FactorySection', backref='map_lines')


class MachinePassword(db.Model):
    """Пароли к станкам/оборудованию (только admin + механики)."""
    __tablename__ = 'machine_password'
    id = db.Column(db.Integer, primary_key=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    title = db.Column(db.String(200), nullable=False)
    login = db.Column(db.String(100))
    password = db.Column(db.String(200), nullable=False)
    kind = db.Column(db.String(50), default='other')  # wifi, plc, hmi, service, other
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)
    machine = db.relationship('Machine', backref='passwords')
    creator = db.relationship('User', foreign_keys=[created_by])


class GasCylinder(db.Model):
    __tablename__ = 'gas_cylinder'
    id = db.Column(db.Integer, primary_key=True)
    gas_type = db.Column(db.String(20), nullable=False)
    cylinder_number = db.Column(db.String(50), nullable=False)
    barcode = db.Column(db.String(100))
    status = db.Column(db.String(20), default='full')  # full, in_use, empty, maintenance, defect
    side = db.Column(db.String(10))  # left / right (для работающего баллона)
    refill_date = db.Column(db.Date)  # дата заправки (штрихкод с Z)
    received_at = db.Column(db.DateTime)
    installed_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    logs = db.relationship('CylinderLog', backref='cylinder', lazy=True, order_by='CylinderLog.date.desc()', cascade='all, delete-orphan')

class GasSystemComponent(db.Model):
    __tablename__ = 'gas_system_component'
    id = db.Column(db.Integer, primary_key=True)
    gas_type = db.Column(db.String(20), nullable=False)  # nitrogen, co2
    component_type = db.Column(db.String(30), nullable=False)  # valve, regulator, heater, manometer, shut_off
    name = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(20), default='ok')  # ok, warning, faulty, replaced
    last_check = db.Column(db.Date)
    next_check = db.Column(db.Date)
    installed_at = db.Column(db.DateTime)  # when current unit was installed
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    repairs = db.relationship('EquipmentRepair', backref='component', lazy=True, order_by='EquipmentRepair.date_broken.desc()')


class EquipmentRepair(db.Model):
    """Track equipment repairs/replacements for gas system components"""
    __tablename__ = 'equipment_repair'
    id = db.Column(db.Integer, primary_key=True)
    component_id = db.Column(db.Integer, db.ForeignKey('gas_system_component.id'), nullable=False)
    # What broke
    fault_description = db.Column(db.Text, nullable=False)  # what exactly failed
    date_broken = db.Column(db.DateTime, nullable=False)  # when it broke
    # Repair info
    repair_company = db.Column(db.String(200))  # who fixed it
    repair_description = db.Column(db.Text)  # what was done
    repair_cost = db.Column(Numeric(10, 2), default=0)
    # Timeline
    date_sent = db.Column(db.DateTime)  # when sent for repair
    date_repaired = db.Column(db.DateTime)  # when repair was completed
    date_installed = db.Column(db.DateTime)  # when put back into service
    # Status
    status = db.Column(db.String(20), default='broken')  # broken, in_repair, repaired, installed
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    creator = db.relationship('User', foreign_keys=[created_by])

class CylinderFailure(db.Model):
    """Неисправности баллонов — что вышло из строя, когда и как устраняли."""
    __tablename__ = 'cylinder_failure'
    id = db.Column(db.Integer, primary_key=True)
    cylinder_id = db.Column(db.Integer, db.ForeignKey('gas_cylinder.id'), nullable=True)
    cylinder_number = db.Column(db.String(50), nullable=False)
    gas_type = db.Column(db.String(20))
    fault_description = db.Column(db.Text, nullable=False)
    date_broken = db.Column(db.DateTime, nullable=False)
    remediation = db.Column(db.Text)  # принятые решения по устранению
    status = db.Column(db.String(20), default='open')  # open, in_progress, resolved, written_off
    date_resolved = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    cylinder = db.relationship('GasCylinder', backref=db.backref('failures', lazy=True))
    creator = db.relationship('User', foreign_keys=[created_by])
    photos = db.relationship('CylinderFailurePhoto', backref='failure', lazy=True,
                             cascade='all, delete-orphan')
    videos = db.relationship('CylinderFailureVideo', backref='failure', lazy=True,
                             cascade='all, delete-orphan')


class CylinderFailurePhoto(db.Model):
    __tablename__ = 'cylinder_failure_photo'
    id = db.Column(db.Integer, primary_key=True)
    failure_id = db.Column(db.Integer, db.ForeignKey('cylinder_failure.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


class CylinderFailureVideo(db.Model):
    __tablename__ = 'cylinder_failure_video'
    id = db.Column(db.Integer, primary_key=True)
    failure_id = db.Column(db.Integer, db.ForeignKey('cylinder_failure.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class CylinderLog(db.Model):
    __tablename__ = 'cylinder_log'
    id = db.Column(db.Integer, primary_key=True)
    cylinder_id = db.Column(db.Integer, db.ForeignKey('gas_cylinder.id'), nullable=True)
    action = db.Column(db.String(30), nullable=False)
    old_cylinder_number = db.Column(db.String(50))
    new_cylinder_number = db.Column(db.String(50))
    performed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    date = db.Column(db.DateTime, default=now_local)
    notes = db.Column(db.Text)
    performer = db.relationship('User', foreign_keys=[performed_by])


class GasQualityCheck(db.Model):
    """Контроль качества газа: замер O₂ / CO₂ + фото прибора."""
    __tablename__ = 'gas_quality_check'
    id = db.Column(db.Integer, primary_key=True)
    check_date = db.Column(db.Date, nullable=False, default=lambda: now_local().date())
    check_time = db.Column(db.DateTime, nullable=False, default=now_local)
    sampled_by_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    o2_percent = db.Column(db.Numeric(5, 2))
    co2_percent = db.Column(db.Numeric(5, 2))
    photo = db.Column(db.String(300))
    mixed_gas_used = db.Column(db.Boolean, default=False)  # использовался ли смешанный газ
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    sampler = db.relationship('User', foreign_keys=[sampled_by_id])
    creator = db.relationship('User', foreign_keys=[created_by])

    def o2_ok(self):
        try:
            o2 = float(self.o2_percent) if self.o2_percent is not None else None
        except (TypeError, ValueError):
            return False
        return o2 is not None and 0.0 <= o2 <= 1.9

    def co2_ok(self):
        try:
            co2 = float(self.co2_percent) if self.co2_percent is not None else None
        except (TypeError, ValueError):
            return False
        return co2 is not None and co2 >= 26.1

    def is_ok(self):
        """Норма: O₂ 0.00–1.90%, CO₂ ≥ 26.1% (модифицированная атмосфера)."""
        return self.o2_ok() and self.co2_ok()

class CylinderOrder(db.Model):
    __tablename__ = 'cylinder_order'
    id = db.Column(db.Integer, primary_key=True)
    gas_type = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Integer, default=1)
    status = db.Column(db.String(20), default='pending')
    supplier = db.Column(db.String(200))
    reason = db.Column(db.Text)
    ordered_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    ordered_at = db.Column(db.DateTime, default=now_local)
    delivered_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    orderer = db.relationship('User', foreign_keys=[ordered_by])

fault_technicians = db.Table('fault_technicians',
    db.Column('fault_id', db.Integer, db.ForeignKey('fault_report.id'), primary_key=True),
    db.Column('technician_id', db.Integer, db.ForeignKey('user.id'), primary_key=True)
)

class FaultReason(db.Model):
    """Справочник причин и узлов поломок."""
    __tablename__ = 'fault_reason'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    name_nl = db.Column(db.String(120), nullable=False)
    name_ru = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), default='mechanical', index=True)
    is_active = db.Column(db.Boolean, default=True)
    sort_order = db.Column(db.Integer, default=100)
    created_at = db.Column(db.DateTime, default=now_local)


class FaultReport(db.Model):
    __tablename__ = 'fault_report'
    id = db.Column(db.Integer, primary_key=True)
    # Порядковый номер заявки в рамках года (обнуляется 1 января)
    serial_no = db.Column(db.Integer, index=True)
    serial_year = db.Column(db.Integer, index=True)
    # Стоимость запчастей/материалов по случаю (€) — для расчёта ущерба
    parts_cost = db.Column(db.Numeric(10, 2), default=0)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    priority = db.Column(db.String(20), default='normal', index=True)
    status = db.Column(db.String(20), default='open', index=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=True, index=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id'), nullable=True, index=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    reporter_name = db.Column(db.String(200))  # actual person when not the logged-in filer
    technician_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)  # primary technician (legacy)
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'), index=True)
    # Классификация причины поломки и повторность (<14 дней)
    reason_id = db.Column(db.Integer, db.ForeignKey('fault_reason.id'), nullable=True, index=True)
    reason_note = db.Column(db.String(200))
    is_repeat = db.Column(db.Boolean, default=False, index=True)
    parent_fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=now_local, index=True)
    accepted_at = db.Column(db.DateTime)
    resolved_at = db.Column(db.DateTime)
    # Подтверждённое время ремонта (часы); None = авто-расчёт от принятия до решения
    work_hours = db.Column(db.Float)
    # Метки времени для SLA
    first_response_at = db.Column(db.DateTime)  # первая реакция (accepted)
    # Старший в группе механиков (ведёт записи, фото, отчёты)
    lead_technician_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    # Статус ≠ причина (для аналитики)
    pause_reason = db.Column(db.String(40))
    pause_comment = db.Column(db.Text)
    pause_started_at = db.Column(db.DateTime)
    pause_until = db.Column(db.Date)
    # Мягкое удаление (корзина для админа)
    is_deleted = db.Column(db.Boolean, default=False, index=True)
    deleted_at = db.Column(db.DateTime)
    deleted_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    reporter = db.relationship('User', foreign_keys=[reporter_id], back_populates='fault_reports')
    technician = db.relationship('User', foreign_keys=[technician_id])
    lead_technician = db.relationship('User', foreign_keys=[lead_technician_id])
    deleter = db.relationship('User', foreign_keys=[deleted_by])
    machine = db.relationship('Machine', foreign_keys=[machine_id], back_populates='fault_reports')
    reason = db.relationship('FaultReason', foreign_keys=[reason_id])
    parent_fault = db.relationship('FaultReport', remote_side='FaultReport.id', foreign_keys=[parent_fault_id])
    photos = db.relationship('FaultPhoto', backref='fault_report', lazy=True, cascade='all, delete-orphan')
    videos = db.relationship('FaultVideo', backref='fault_report', lazy=True, cascade='all, delete-orphan')
    work_report = db.relationship('WorkReport', backref='fault_report', lazy=True, cascade='all, delete-orphan')
    assigned_technicians = db.relationship('User', secondary=fault_technicians, backref='assigned_faults')
    contractor = db.relationship('Contractor', backref='fault_reports')
    equipment = db.relationship('Equipment', backref='fault_reports')
    status_history = db.relationship('FaultStatusHistory', backref='fault', lazy=True, order_by='FaultStatusHistory.changed_at', cascade='all, delete-orphan')

    @property
    def target_name(self):
        if self.machine:
            return self.machine.name
        if self.equipment:
            return self.equipment.name
        return '?'

    @property
    def reporter_label(self):
        """Who actually reported the fault (may differ from the logged-in filer)."""
        if self.reporter_name and self.reporter_name.strip():
            return self.reporter_name.strip()
        if self.reporter:
            return self.reporter.name
        return '—'


# ── Порядковые номера заявок: сквозные в рамках года, обнуление 1 января ──
try:
    from sqlalchemy import event as _sa_event, func as _sa_func

    def _next_fault_serial(conn, year):
        mx = conn.execute(
            db.select(_sa_func.max(FaultReport.serial_no)).where(FaultReport.serial_year == year)
        ).scalar()
        return int(mx or 0) + 1

    @_sa_event.listens_for(FaultReport, 'before_insert')
    def _fault_serial_assign(mapper, connection, target):
        if target.serial_no:
            return
        y = (target.created_at or now_local()).year
        target.serial_year = y
        target.serial_no = _next_fault_serial(connection, y)

    def ensure_fault_serials():
        """Разовый backfill: присвоить номера старым заявкам по порядку в году."""
        rows = FaultReport.query.filter(FaultReport.serial_no.is_(None)).order_by(FaultReport.id).all()
        if not rows:
            return 0
        counters = {}
        for f in rows:
            y = (f.created_at or now_local()).year
            counters[y] = counters.get(y, 0) + 1
            f.serial_year = y
            f.serial_no = counters[y]
        db.session.commit()
        return len(rows)
except Exception:
    def ensure_fault_serials():
        return 0

class FaultStatusHistory(db.Model):
    __tablename__ = 'fault_status_history'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=False)
    old_status = db.Column(db.String(20))
    new_status = db.Column(db.String(20), nullable=False)
    reason = db.Column(db.Text)
    changed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    changed_at = db.Column(db.DateTime, default=now_local)
    changer = db.relationship('User', foreign_keys=[changed_by])

class FaultWorkSession(db.Model):
    """Сессия работ по заявке: начало / окончание механиком."""
    __tablename__ = 'fault_work_session'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    started_at = db.Column(db.DateTime, default=now_local, nullable=False)
    ended_at = db.Column(db.DateTime)
    duration_minutes = db.Column(db.Float, default=0)
    notes = db.Column(db.Text)
    fault = db.relationship('FaultReport', backref='work_sessions')
    user = db.relationship('User', backref='fault_work_sessions')

    @property
    def is_open(self):
        return self.ended_at is None

    @property
    def elapsed_seconds(self):
        end = self.ended_at or now_local()
        return max(0, int((end - self.started_at).total_seconds()))

class FaultPhoto(db.Model):
    __tablename__ = 'fault_photo'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class FaultVideo(db.Model):
    __tablename__ = 'fault_video'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class WorkReport(db.Model):
    __tablename__ = 'work_report'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), nullable=False)
    technician_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    work_description = db.Column(db.Text, nullable=False)
    parts_used = db.Column(db.Text)
    parts_deducted = db.Column(db.Boolean, default=False)
    time_spent_hours = db.Column(db.Float, default=0)
    created_at = db.Column(db.DateTime, default=now_local)
    photos = db.relationship('WorkReportPhoto', backref='work_report', lazy=True, cascade='all, delete-orphan')

class WorkReportPhoto(db.Model):
    __tablename__ = 'work_report_photo'
    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('work_report.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

# ============================================================
# TWO — Technical Work Order
# ============================================================

two_workers = db.Table('two_workers',
    db.Column('two_id', db.Integer, db.ForeignKey('technical_work_order.id'), primary_key=True),
    db.Column('worker_id', db.Integer, db.ForeignKey('worker.id'), primary_key=True)
)

class TechnicalWorkOrder(db.Model):
    __tablename__ = 'technical_work_order'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(30), unique=True, nullable=False)  # TWO-20260812-0001
    status = db.Column(db.String(20), default='draft', index=True)  # draft, pending_approval, assigned, in_progress, completed, cancelled
    # Согласование TWO (начальник ТС / админ)
    approved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    approved_at = db.Column(db.DateTime)
    approval_comment = db.Column(db.Text)

    # Source fault
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'), index=True)
    # Work details
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'))
    description = db.Column(db.Text, nullable=False)  # what needs to be done
    additional_work = db.Column(db.Text)  # extra work beyond fault

    # Dates
    planned_date = db.Column(db.Date)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)

    # Results
    result = db.Column(db.Text)  # what was done / result
    parts_used = db.Column(db.Text)  # JSON
    parts_deducted = db.Column(db.Boolean, default=False)
    time_spent_hours = db.Column(db.Float, default=0)

    # Meta
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    notes = db.Column(db.Text)
    # Мягкое удаление (корзина для админа)
    is_deleted = db.Column(db.Boolean, default=False, index=True)
    deleted_at = db.Column(db.DateTime)
    deleted_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)

    # Relationships
    fault = db.relationship('FaultReport', backref='work_orders')
    machine = db.relationship('Machine', backref='work_orders')
    section = db.relationship('FactorySection', backref='work_orders')
    creator = db.relationship('User', foreign_keys=[created_by])
    approver = db.relationship('User', foreign_keys=[approved_by])
    deleter = db.relationship('User', foreign_keys=[deleted_by])
    workers = db.relationship('Monteur', secondary=two_workers, backref='work_orders')
    photos = db.relationship('TWOPhoto', backref='two', lazy=True, cascade='all, delete-orphan')
    checklist_items = db.relationship('TWOChecklistItem', backref='two', lazy=True, order_by='TWOChecklistItem.sort_order', cascade='all, delete-orphan')
    signatures = db.relationship('TWOSignature', backref='two', lazy=True, cascade='all, delete-orphan')
    assignments = db.relationship('TWOAssignment', backref='two', lazy=True, order_by='TWOAssignment.sort_order', cascade='all, delete-orphan')

class TWOPhoto(db.Model):
    __tablename__ = 'two_photo'
    id = db.Column(db.Integer, primary_key=True)
    two_id = db.Column(db.Integer, db.ForeignKey('technical_work_order.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class TWOChecklistItem(db.Model):
    __tablename__ = 'two_checklist_item'
    id = db.Column(db.Integer, primary_key=True)
    two_id = db.Column(db.Integer, db.ForeignKey('technical_work_order.id'), nullable=False)
    assignment_id = db.Column(db.Integer, db.ForeignKey('two_assignment.id'))
    text = db.Column(db.String(500), nullable=False)
    is_done = db.Column(db.Boolean, default=False)
    done_at = db.Column(db.DateTime)
    done_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    sort_order = db.Column(db.Integer, default=0)
    done_user = db.relationship('User', foreign_keys=[done_by])

class TWOAssignment(db.Model):
    __tablename__ = 'two_assignment'
    id = db.Column(db.Integer, primary_key=True)
    two_id = db.Column(db.Integer, db.ForeignKey('technical_work_order.id'), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'))
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id'))
    description = db.Column(db.Text)
    sort_order = db.Column(db.Integer, default=0)
    section = db.relationship('FactorySection', backref='two_assignments')
    machine = db.relationship('Machine', backref='two_assignments')
    equipment = db.relationship('Equipment', backref='two_assignments')
    checklist_items = db.relationship('TWOChecklistItem', backref='assignment',
        lazy=True, order_by='TWOChecklistItem.sort_order',
        primaryjoin='TWOChecklistItem.assignment_id == TWOAssignment.id',
        cascade='all, delete-orphan')

class TWOSignature(db.Model):
    __tablename__ = 'two_signature'
    id = db.Column(db.Integer, primary_key=True)
    two_id = db.Column(db.Integer, db.ForeignKey('technical_work_order.id'), nullable=False)
    signer_name = db.Column(db.String(200), nullable=False)
    signature_data = db.Column(db.Text, nullable=False)  # base64 PNG
    signed_at = db.Column(db.DateTime, default=now_local)

class PurchaseRequest(db.Model):
    __tablename__ = 'purchase_request'
    id = db.Column(db.Integer, primary_key=True)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'))
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), nullable=True, index=True)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'), nullable=True, index=True)
    requester_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    machine_serial = db.Column(db.String(100))
    fault_number = db.Column(db.String(50))
    fault_description = db.Column(db.Text)
    part_name = db.Column(db.String(300), nullable=False)
    part_catalog = db.Column(db.String(100))
    quantity = db.Column(db.Float, default=1)
    unit = db.Column(db.String(20), default='st')
    urgency = db.Column(db.String(20), default='normal')
    reason = db.Column(db.Text)
    source = db.Column(db.String(30), default='manual', index=True)  # manual | auto_low_stock | from_fault | from_two
    status = db.Column(db.String(20), default='pending', index=True)
    created_at = db.Column(db.DateTime, default=now_local)
    reviewed_at = db.Column(db.DateTime)
    reviewer_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    machine = db.relationship('Machine', backref='purchase_requests')
    fault = db.relationship('FaultReport', foreign_keys=[fault_id])
    warehouse_item = db.relationship('VoorraadItem', backref='purchase_requests')
    requester = db.relationship('User', foreign_keys=[requester_id], backref='purchase_requests')
    reviewer = db.relationship('User', foreign_keys=[reviewer_id])

class ShiftDefinition(db.Model):
    """Шаблон смены Werkplanning: название, интервал, перерыв.

    Три встроенные (early/day/late) заводятся при миграции; остальные
    добавляет админ. Код хранится в WeekendShift.shift_type.
    """
    __tablename__ = 'shift_definition'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    start = db.Column(db.String(5), nullable=False)   # 'HH:MM'
    end = db.Column(db.String(5), nullable=False)     # 'HH:MM'
    break_minutes = db.Column(db.Integer, default=60)
    color = db.Column(db.String(20), default='#27ae60')
    sort_order = db.Column(db.Integer, default=100)
    is_builtin = db.Column(db.Boolean, default=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now_local)


class WorkSchedule(db.Model):
    __tablename__ = 'work_schedule'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    shift_start = db.Column(db.String(5), nullable=False)
    shift_end = db.Column(db.String(5), nullable=False)
    break_minutes = db.Column(db.Integer, default=60)
    work_days = db.Column(db.String(20), default='1,2,3,4,5')
    # Двухнедельная ротация: код смены на нечётную (1) и чётную (2) неделю ISO.
    # Пусто — без ротации, действует обычный график.
    rotation_w1 = db.Column(db.String(20), default='')
    rotation_w2 = db.Column(db.String(20), default='')
    is_active = db.Column(db.Boolean, default=True)
    user = db.relationship('User', backref='schedules')

class TimeEntry(db.Model):
    __tablename__ = 'time_entry'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    clock_in = db.Column(db.DateTime)
    clock_out = db.Column(db.DateTime)
    break_minutes = db.Column(db.Integer, default=0)
    hours_worked = db.Column(db.Float, default=0)
    overtime_hours = db.Column(db.Float, default=0)
    status = db.Column(db.String(20), default='present')
    notes = db.Column(db.Text)
    approved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id], backref='time_entries')
    approver = db.relationship('User', foreign_keys=[approved_by])
    breaks = db.relationship('TimeBreak', backref='entry', cascade='all, delete-orphan',
                             order_by='TimeBreak.start_at', lazy=True)

class TimeBreak(db.Model):
    """Пауза внутри смены (Urenregistratie). Несколько на одну смену."""
    __tablename__ = 'time_break'
    id = db.Column(db.Integer, primary_key=True)
    time_entry_id = db.Column(db.Integer, db.ForeignKey('time_entry.id'), nullable=False, index=True)
    seq = db.Column(db.Integer, default=1)
    start_at = db.Column(db.DateTime, nullable=False)
    end_at = db.Column(db.DateTime)
    notes = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=now_local)

class WeekendShift(db.Model):
    __tablename__ = 'weekend_shift'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    date = db.Column(db.Date, nullable=False)
    shift_type = db.Column(db.String(20), default='full')  # early/day/late (SHIFT_PRESETS); off, sick, dayoff, vacation; legacy: full, morning, afternoon
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id], backref='weekend_shifts')
    creator = db.relationship('User', foreign_keys=[created_by])

class Vacation(db.Model):
    __tablename__ = 'vacation'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    vacation_type = db.Column(db.String(30), nullable=False)
    date_from = db.Column(db.Date, nullable=False)
    date_to = db.Column(db.Date, nullable=False)
    days_count = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.Text)
    status = db.Column(db.String(20), default='pending', index=True)
    approved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id], backref='vacations')
    approver = db.relationship('User', foreign_keys=[approved_by])

class PushSubscription(db.Model):
    """Web Push подписка (PWA Android / iOS 16.4+)."""
    __tablename__ = 'push_subscription'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    endpoint = db.Column(db.Text, nullable=False, unique=True)
    p256dh = db.Column(db.Text, nullable=False)
    auth = db.Column(db.Text, nullable=False)
    user_agent = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=now_local)
    last_used_at = db.Column(db.DateTime)
    user = db.relationship('User', backref='push_subscriptions')


class UserReminder(db.Model):
    """Напоминание: своё (видит только автор) или для выбранных пользователей."""
    __tablename__ = 'user_reminder'
    id = db.Column(db.Integer, primary_key=True)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text)
    due_at = db.Column(db.DateTime)
    is_done = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=now_local)
    creator = db.relationship('User', foreign_keys=[created_by])
    targets = db.relationship('User', secondary='user_reminder_target', backref='reminders')


user_reminder_target = db.Table('user_reminder_target',
    db.Column('reminder_id', db.Integer, db.ForeignKey('user_reminder.id'), primary_key=True),
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True)
)

class Message(db.Model):
    __tablename__ = 'message'
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    subject = db.Column(db.String(200))
    body = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=now_local)
    fault_id = db.Column(db.Integer, db.ForeignKey('fault_report.id'))

class Notification(db.Model):
    __tablename__ = 'notification'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text)
    type = db.Column(db.String(20), default='info')
    is_read = db.Column(db.Boolean, default=False, index=True)
    link = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=now_local)


# ============================================================
# CHAT MODELS
# ============================================================

class ChatRoom(db.Model):
    __tablename__ = 'chat_room'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200))
    is_group = db.Column(db.Boolean, default=False)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)
    creator = db.relationship('User', foreign_keys=[created_by])
    participants = db.relationship('ChatParticipant', backref='room', lazy=True, cascade='all, delete-orphan')
    messages = db.relationship('ChatMessage', backref='room', lazy=True, cascade='all, delete-orphan')


class ChatParticipant(db.Model):
    __tablename__ = 'chat_participant'
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('chat_room.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    joined_at = db.Column(db.DateTime, default=now_local)
    last_read_at = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id])
    __table_args__ = (db.UniqueConstraint('room_id', 'user_id'),)


class ChatMessage(db.Model):
    __tablename__ = 'chat_message'
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('chat_room.id'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, index=True)
    # delivery/read tracking per recipient (JSON: {"user_id": "delivered"|"read"})
    status_json = db.Column(db.Text, default='{}')
    sender = db.relationship('User', foreign_keys=[sender_id])


class Opdracht(db.Model):
    __tablename__ = 'opdracht'
    id = db.Column(db.Integer, primary_key=True)
    nummer = db.Column(db.String(20), unique=True)
    responsible_id = db.Column('klant_id', db.Integer, db.ForeignKey('client.id'), nullable=False, index=True)
    monteur_id = db.Column(db.Integer, db.ForeignKey('worker.id'))
    apparaat = db.Column(db.String(200), nullable=False)
    model = db.Column(db.String(200))
    serienummer = db.Column(db.String(100))
    probleem = db.Column(db.Text, nullable=False)
    diagnose = db.Column(db.Text)
    uitgevoerd = db.Column(db.Text)
    status = db.Column(db.String(30), default='aangenomen', index=True)
    arbeidskosten = db.Column(Numeric(10, 2), default=0)
    onderdelenkosten = db.Column(Numeric(10, 2), default=0)
    totaal = db.Column(Numeric(10, 2), default=0)
    aangemaakt = db.Column(db.DateTime, default=now_local)
    gestart = db.Column(db.DateTime)
    gereed = db.Column(db.DateTime)
    afgeleverd = db.Column(db.DateTime)
    # Без delete-orphan: при удалении наряда история движений склада сохраняется
    # (opdracht_id обнуляется, т.к. колонка nullable).
    # Кто создал наряд (для уведомлений о процессе/завершении/закрытии)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    creator = db.relationship('User', foreign_keys=[created_by])
    photos = db.relationship('OpdrachtPhoto', backref='opdracht', lazy=True, cascade='all, delete-orphan')
    videos = db.relationship('OpdrachtVideo', backref='opdracht', lazy=True, cascade='all, delete-orphan')
    mutaties = db.relationship('VoorraadMutatie', backref='opdracht', lazy=True)

class OpdrachtPhoto(db.Model):
    """Фото к наряду (Werkorder)."""
    __tablename__ = 'opdracht_photo'
    id = db.Column(db.Integer, primary_key=True)
    opdracht_id = db.Column(db.Integer, db.ForeignKey('opdracht.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class OpdrachtVideo(db.Model):
    """Видео к наряду (Werkorder)."""
    __tablename__ = 'opdracht_video'
    id = db.Column(db.Integer, primary_key=True)
    opdracht_id = db.Column(db.Integer, db.ForeignKey('opdracht.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)

class AuditLog(db.Model):
    __tablename__ = 'audit_log'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    action = db.Column(db.String(50), nullable=False)
    entity_type = db.Column(db.String(50), index=True)
    entity_id = db.Column(db.Integer, index=True)
    details = db.Column(db.Text)
    ip_address = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now_local, index=True)
    user = db.relationship('User', foreign_keys=[user_id])

class UserActivityLog(db.Model):
    __tablename__ = 'user_activity_log'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)
    username = db.Column(db.String(80))
    action = db.Column(db.String(50), nullable=False, index=True)  # login, logout, page_view, create, update, delete, export
    page = db.Column(db.String(200))  # URL or page name
    method = db.Column(db.String(10))  # GET, POST, PUT, DELETE
    entity_type = db.Column(db.String(50))
    entity_id = db.Column(db.Integer)
    details = db.Column(db.Text)
    ip_address = db.Column(db.String(50))
    user_agent = db.Column(db.String(300))
    session_id = db.Column(db.String(100))
    duration_ms = db.Column(db.Integer)  # request duration in ms
    status_code = db.Column(db.Integer)  # HTTP status code
    created_at = db.Column(db.DateTime, default=now_local, index=True)
    user = db.relationship('User', foreign_keys=[user_id])

class SystemLog(db.Model):
    __tablename__ = 'system_log'
    id = db.Column(db.Integer, primary_key=True)
    level = db.Column(db.String(10), nullable=False, index=True)  # INFO, WARNING, ERROR, CRITICAL
    category = db.Column(db.String(50), index=True)  # auth, database, email, payment, system, performance
    message = db.Column(db.Text, nullable=False)
    details = db.Column(db.Text)  # JSON with extra data
    source = db.Column(db.String(100))  # function name or module
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    ip_address = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now_local, index=True)
    user = db.relationship('User', foreign_keys=[user_id])

class WorkReportEntry(db.Model):
    __tablename__ = 'work_report_entry'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    entry = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local)
    user = db.relationship('User', foreign_keys=[user_id])

# ============================================================
# ELECTRICAL SYSTEM MODELS
# ============================================================

class ElectricalCabinet(db.Model):
    __tablename__ = 'electrical_cabinet'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    location = db.Column(db.String(300))
    cabinet_type = db.Column(db.String(50), default='distribution')
    description = db.Column(db.Text)
    photo = db.Column(db.String(300))
    manufacturer = db.Column(db.String(200))
    serial_number = db.Column(db.String(100))
    main_fuse_amps = db.Column(db.Integer)
    voltage = db.Column(db.String(20), default='400V/230V')
    schematic_x = db.Column(db.Integer, default=0)
    schematic_y = db.Column(db.Integer, default=0)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now_local)

    breakers = db.relationship('CircuitBreaker', backref='cabinet', lazy=True, cascade='all, delete-orphan',
                               order_by='CircuitBreaker.row, CircuitBreaker.position')


class CircuitBreaker(db.Model):
    __tablename__ = 'circuit_breaker'
    id = db.Column(db.Integer, primary_key=True)
    cabinet_id = db.Column(db.Integer, db.ForeignKey('electrical_cabinet.id'), nullable=False)
    label = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(300))
    breaker_type = db.Column(db.String(50), default='MCB')
    amperage = db.Column(db.Integer)
    poles = db.Column(db.Integer, default=1)
    curve_type = db.Column(db.String(10), default='C')
    phase = db.Column(db.String(10))
    status = db.Column(db.String(20), default='on')
    connected_to = db.Column(db.String(300))
    notes = db.Column(db.Text)
    row = db.Column(db.Integer, default=1)
    position = db.Column(db.Integer, default=1)
    # Interactive schematic fields
    schematic_label = db.Column(db.String(20))  # номер на схеме (e.g. "Q1", "F5")
    schematic_x = db.Column(db.Float)  # X position on schematic image (%)
    schematic_y = db.Column(db.Float)  # Y position on schematic image (%)
    created_at = db.Column(db.DateTime, default=now_local)

class ElectricalSwitchLog(db.Model):
    """Журнал переключений в электрощитах"""
    __tablename__ = 'electrical_switch_log'
    id = db.Column(db.Integer, primary_key=True)
    cabinet_id = db.Column(db.Integer, db.ForeignKey('electrical_cabinet.id'), nullable=False, index=True)
    from_breaker_id = db.Column(db.Integer, db.ForeignKey('circuit_breaker.id'))
    to_breaker_id = db.Column(db.Integer, db.ForeignKey('circuit_breaker.id'))
    reason = db.Column(db.Text, nullable=False)
    notes = db.Column(db.Text)
    performed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)

    cabinet = db.relationship('ElectricalCabinet', backref=db.backref('switch_logs', lazy=True, cascade='all, delete-orphan'))
    from_breaker = db.relationship('CircuitBreaker', foreign_keys=[from_breaker_id])
    to_breaker = db.relationship('CircuitBreaker', foreign_keys=[to_breaker_id])
    performer = db.relationship('User', foreign_keys=[performed_by])

class ElectricalDocument(db.Model):
    """Документы электрощитов (схемы, чертежи, акты)"""
    __tablename__ = 'electrical_document'
    id = db.Column(db.Integer, primary_key=True)
    cabinet_id = db.Column(db.Integer, db.ForeignKey('electrical_cabinet.id'), nullable=False, index=True)
    doc_type = db.Column(db.String(50), nullable=False, default='schematic')
    title = db.Column(db.String(200), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    uploaded_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    uploaded_at = db.Column(db.DateTime, default=now_local)

    cabinet = db.relationship('ElectricalCabinet', backref=db.backref('documents', lazy=True, cascade='all, delete-orphan'))
    uploader = db.relationship('User', foreign_keys=[uploaded_by])

class PowerOutlet(db.Model):
    """Розетки 220В / 380В по цехам"""
    __tablename__ = 'power_outlet'
    id = db.Column(db.Integer, primary_key=True)
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    voltage = db.Column(db.String(10), nullable=False, default='220')  # '220' | '380'
    location = db.Column(db.String(300))
    breaker_id = db.Column(db.Integer, db.ForeignKey('circuit_breaker.id'))  # номер автомата (связь)
    quantity = db.Column(db.Integer, default=1)
    status = db.Column(db.String(20), default='ok')  # ok | broken
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    section = db.relationship('FactorySection', backref='power_outlets')
    breaker = db.relationship('CircuitBreaker', foreign_keys=[breaker_id], backref='power_outlets')
    photos = db.relationship('PowerOutletPhoto', backref='outlet', lazy=True, cascade='all, delete-orphan')

    @property
    def breaker_label(self):
        """Номер/метка автомата для отображения."""
        if not self.breaker:
            return None
        return self.breaker.schematic_label or self.breaker.label

class PowerOutletPhoto(db.Model):
    __tablename__ = 'power_outlet_photo'
    id = db.Column(db.Integer, primary_key=True)
    outlet_id = db.Column(db.Integer, db.ForeignKey('power_outlet.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


# ============================================================
# COMPRESSED AIR (СЖАТЫЙ ВОЗДУХ)
# ============================================================

# Типы точек air/water (общие для обоих модулей)
POINT_TYPES = {
    'connection': 'Connection',
    'regulator': 'Pressure regulator',
    'valve': 'Valve',
    'filter': 'Filter',
    'meter': 'Meter',
}

class AirConnectionPoint(db.Model):
    """Точка подключения сжатого воздуха"""
    __tablename__ = 'air_connection_point'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, nullable=False)  # порядковый номер
    name = db.Column(db.String(200), nullable=False)
    point_type = db.Column(db.String(30), default='connection')  # connection | regulator | valve | filter | meter
    location = db.Column(db.String(300))
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    status = db.Column(db.String(20), default='ok')  # ok | leak | broken
    notes = db.Column(db.Text)
    map_x = db.Column(db.Float)  # положение на карте (%)
    map_y = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    section = db.relationship('FactorySection', backref='air_points')
    photos = db.relationship('AirConnectionPhoto', backref='point', lazy=True, cascade='all, delete-orphan')
    lines_from = db.relationship('AirLine', foreign_keys='AirLine.from_point_id', backref='from_point', lazy=True)
    lines_to = db.relationship('AirLine', foreign_keys='AirLine.to_point_id', backref='to_point', lazy=True)

    @property
    def status_label(self):
        return {'ok': '✅', 'leak': '💨', 'broken': '⛔'}.get(self.status, '❓')

    @property
    def point_type_label(self):
        return POINT_TYPES.get(self.point_type, self.point_type or 'Connection')


class AirConnectionPhoto(db.Model):
    __tablename__ = 'air_connection_photo'
    id = db.Column(db.Integer, primary_key=True)
    point_id = db.Column(db.Integer, db.ForeignKey('air_connection_point.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


class AirLine(db.Model):
    """Линия сжатого воздуха (характеристики + геометрия на карте)"""
    __tablename__ = 'air_line'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    from_point_id = db.Column(db.Integer, db.ForeignKey('air_connection_point.id'))
    to_point_id = db.Column(db.Integer, db.ForeignKey('air_connection_point.id'))
    length_m = db.Column(db.Float)       # длина, м
    diameter_mm = db.Column(db.Float)    # диаметр, мм
    material = db.Column(db.String(50), default='steel')  # steel | copper | plastic | aluminum | other
    status = db.Column(db.String(20), default='ok')  # ok | repair | broken
    color = db.Column(db.String(20))     # цвет линии на карте (иначе цвет цеха)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    section = db.relationship('FactorySection', backref='air_lines')
    vertices = db.relationship('AirLineVertex', backref='line', lazy=True,
                               cascade='all, delete-orphan',
                               order_by='AirLineVertex.seq')

    MATERIALS = {
        'steel': 'Staal',
        'copper': 'Koper',
        'plastic': 'Kunststof',
        'aluminum': 'Aluminium',
        'other': 'Overig',
    }


class AirLineVertex(db.Model):
    """Вершина ломаной линии на карте (canvas %)"""
    __tablename__ = 'air_line_vertex'
    id = db.Column(db.Integer, primary_key=True)
    line_id = db.Column(db.Integer, db.ForeignKey('air_line.id'), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False, default=0)
    map_x = db.Column(db.Float, nullable=False)
    map_y = db.Column(db.Float, nullable=False)


# ============================================================
# WATER SUPPLY (ВОДОСНАБЖЕНИЕ)
# ============================================================

class WaterConnectionPoint(db.Model):
    """Точка подключения водоснабжения"""
    __tablename__ = 'water_connection_point'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(200), nullable=False)
    point_type = db.Column(db.String(30), default='connection')  # connection | regulator | valve | filter | meter
    location = db.Column(db.String(300))
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    status = db.Column(db.String(20), default='ok')  # ok | leak | broken
    notes = db.Column(db.Text)
    map_x = db.Column(db.Float)
    map_y = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    section = db.relationship('FactorySection', backref='water_points')
    photos = db.relationship('WaterConnectionPhoto', backref='point', lazy=True, cascade='all, delete-orphan')
    lines_from = db.relationship('WaterLine', foreign_keys='WaterLine.from_point_id', backref='from_point', lazy=True)
    lines_to = db.relationship('WaterLine', foreign_keys='WaterLine.to_point_id', backref='to_point', lazy=True)

    @property
    def status_label(self):
        return {'ok': '✅', 'leak': '💧', 'broken': '⛔'}.get(self.status, '❓')

    @property
    def point_type_label(self):
        return POINT_TYPES.get(self.point_type, self.point_type or 'Connection')


class WaterConnectionPhoto(db.Model):
    __tablename__ = 'water_connection_photo'
    id = db.Column(db.Integer, primary_key=True)
    point_id = db.Column(db.Integer, db.ForeignKey('water_connection_point.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


class WaterLine(db.Model):
    """Линия водоснабжения (характеристики + геометрия на карте)"""
    __tablename__ = 'water_line'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'), index=True)
    from_point_id = db.Column(db.Integer, db.ForeignKey('water_connection_point.id'))
    to_point_id = db.Column(db.Integer, db.ForeignKey('water_connection_point.id'))
    length_m = db.Column(db.Float)
    diameter_mm = db.Column(db.Float)
    material = db.Column(db.String(50), default='steel')  # steel | copper | plastic | cast_iron | pex | other
    status = db.Column(db.String(20), default='ok')  # ok | repair | broken
    color = db.Column(db.String(20))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    section = db.relationship('FactorySection', backref='water_lines')
    vertices = db.relationship('WaterLineVertex', backref='line', lazy=True,
                               cascade='all, delete-orphan',
                               order_by='WaterLineVertex.seq')

    MATERIALS = {
        'steel': 'Staal',
        'copper': 'Koper',
        'plastic': 'Kunststof',
        'cast_iron': 'Gietijzer',
        'pex': 'PEX',
        'other': 'Overig',
    }


class WaterLineVertex(db.Model):
    __tablename__ = 'water_line_vertex'
    id = db.Column(db.Integer, primary_key=True)
    line_id = db.Column(db.Integer, db.ForeignKey('water_line.id'), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False, default=0)
    map_x = db.Column(db.Float, nullable=False)
    map_y = db.Column(db.Float, nullable=False)

class MonthlyArchive(db.Model):
    __tablename__ = 'monthly_archive'
    id = db.Column(db.Integer, primary_key=True)
    archive_month = db.Column(db.String(7), nullable=False)  # YYYY-MM
    section = db.Column(db.String(50), nullable=False)  # faults, orders, reports, etc.
    data_json = db.Column(db.Text, nullable=False)  # JSON snapshot
    created_at = db.Column(db.DateTime, default=now_local)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))


class SavedDocument(db.Model):
    """Акты/документы в заполненном виде. Номер: PREFIX-YYYY-NNNN + дата."""
    __tablename__ = 'saved_document'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(40), unique=True, nullable=False, index=True)
    doc_type = db.Column(db.String(50), nullable=False, index=True)  # transfer_act, ...
    module = db.Column(db.String(50), nullable=False, index=True)  # machines, equipment, gas...
    title = db.Column(db.String(300))
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'), index=True)
    equipment_id = db.Column(db.Integer, index=True)
    content_html = db.Column(db.Text)  # заполненная форма как есть
    pdf_file = db.Column(db.String(300))
    file_path = db.Column(db.String(300))
    archive_month = db.Column(db.String(7), index=True)  # YYYY-MM — когда ушёл в архив
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine', backref='saved_documents')
    creator = db.relationship('User', foreign_keys=[created_by])

# ============================================================
# ============================================================
# EQUIPMENT MAINTENANCE MODELS
# ============================================================

class MuleDevice(db.Model):
    """Реестр муле (ТО-оборудование): заводится ОДИН раз (решение 2026-11-22).

    Данные (название/модель/серийник) вводятся один раз — дальше форма ТО
    подставляет их выбором из реестра. serial_number — идентичность устройства.
    """
    __tablename__ = 'mule_device'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    model_name = db.Column(db.String(200))
    serial_number = db.Column(db.String(100), unique=True)
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine')

    def normalized_serial(self):
        import re as _re
        return _re.sub(r'[^A-Za-z0-9]', '', (self.serial_number or '')).upper()


class MuleDevicePart(db.Model):
    """Закреплённые за мулой запчасти/детали/расходники (2026-11-22).

    Типовой набор выбирается в форме ТО в один клик — чтобы не искать
    каждый раз в складском списке. Привязка к складу опциональна.
    """
    __tablename__ = 'mule_device_part'
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.Integer, db.ForeignKey('mule_device.id'), nullable=False)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'))
    name = db.Column(db.String(200), nullable=False)
    number = db.Column(db.String(100))
    unit = db.Column(db.String(20), default='st')
    default_qty = db.Column(db.Float, default=1)
    notes = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=now_local)
    device = db.relationship('MuleDevice', backref=db.backref('parts_catalog', cascade='all, delete-orphan'))
    warehouse_item = db.relationship('VoorraadItem')


# ============================================================
# PLANNING (модуль планирования: закупки → переработка → отгрузки)
# Ответы владельца 2026-11-23: «распределение» = СТАНОК; готовая
# продукция ждёт погрузки в холодильниках LaadKaai.
# ============================================================

class PackagingType(db.Model):
    """Справочник типов упаковки (пластик, алюминий, …).

    Правило владельца 2026-11-28: ручная фасовка идёт в НЕСКОЛЬКО типов
    упаковки — одна партия разветвляется по типам, и каждый тип дальше идёт
    своей линией упаковки/этикетирования. Справочник расширяемый админом.
    """
    __tablename__ = 'packaging_type'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    notes = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now_local)


class PlanOrder(db.Model):
    """Заказ клиента: шапка (один клиент — много заказов)."""
    __tablename__ = 'plan_order'
    id = db.Column(db.Integer, primary_key=True)
    order_no = db.Column(db.String(50), unique=True, nullable=False)  # KO-YYYYMMDD-NNNN
    # Номер заказа в LISA (внешний ERP, CCE / Progress OpenEdge). Хранится,
    # чтобы импорт из Excel был идемпотентным: повторный импорт того же файла
    # не плодит дубли, а находит заказ по этому номеру.
    lisa_ref = db.Column(db.String(100), unique=True)
    client_name = db.Column(db.String(200), nullable=False)
    contact = db.Column(db.String(200))
    status = db.Column(db.String(20), default='planned')  # planned|confirmed|in_progress|done|cancelled
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)
    lines = db.relationship('PlanOrderLine', backref='order', lazy=True,
                            cascade='all, delete-orphan',
                            order_by='PlanOrderLine.id')


class PlanImportBatch(db.Model):
    """Загрузка данных из Excel/CSV (экспорт из LISA) — двухшаговый импорт.

    Используется двумя импортами:
      kind='order' — заказы клиентов (см. blueprints/planning_import.py);
      kind='stock' — остатки склада фабрики (см. blueprints/stock_import.py).
    Шаги: preview (файл распарсен, показан предпросмотр и подтверждён маппинг
    колонок) → apply (данные записаны). Сырые строки лежат в payload (JSON),
    чтобы между шагами не терять файл.
    """
    __tablename__ = 'plan_import_batch'
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(20), default='order')   # order|stock
    filename = db.Column(db.String(300))
    status = db.Column(db.String(20), default='pending')  # pending|applied|cancelled
    payload = db.Column(db.Text)      # JSON: {headers:[...], rows:[[...]]}
    mapping = db.Column(db.Text)      # JSON: {field: column_index}
    result = db.Column(db.Text)       # JSON: счётчики после apply
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    applied_at = db.Column(db.DateTime)


class PlanOrderLine(db.Model):
    """Позиция заказа: продукт/вид/тип/объём/дата отгрузки.

    Объём ЛЮБОЙ (Float) — хоть 12 кг, хоть 500 кг. Позиция закрывается
    либо со склада (fulfilment='stock', стадии не создаются), либо
    производством (fulfilment='produce').
    """
    __tablename__ = 'plan_order_line'
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('plan_order.id'), nullable=False)
    lisa_line_ref = db.Column(db.String(100))  # номер строки заказа в LISA (идемпотентность импорта)
    article_code = db.Column(db.String(50))
    article_name = db.Column(db.String(300), nullable=False)
    product_kind = db.Column(db.String(100))   # вид (докторская, охотничья…)
    product_type = db.Column(db.String(100))   # тип (колбаса, фарш…)
    qty = db.Column(db.Float, default=0)
    unit = db.Column(db.String(20), default='kg')
    ship_date = db.Column(db.Date)
    fulfilment = db.Column(db.String(20), default='produce')  # stock|produce
    work_order = db.Column(db.String(50))      # номер werkorder из LISA (на всю позицию)
    lot = db.Column(db.String(50))             # партия (на всю позицию)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    packagings = db.relationship('PlanOrderLinePackaging', backref='order_line', lazy=True,
                                 cascade='all, delete-orphan')


class PlanOrderLinePackaging(db.Model):
    """Разветвление позиции по типам упаковки: 500 кг → 300 пластик + 200 алюминий."""
    __tablename__ = 'plan_order_line_packaging'
    id = db.Column(db.Integer, primary_key=True)
    order_line_id = db.Column(db.Integer, db.ForeignKey('plan_order_line.id'), nullable=False)
    packaging_type_id = db.Column(db.Integer, db.ForeignKey('packaging_type.id'), nullable=False)
    qty = db.Column(db.Float, default=0)
    unit = db.Column(db.String(20), default='kg')
    packaging_type = db.relationship('PackagingType')


class PlanPurchase(db.Model):
    """Закупка сырья: позиция/объём/поставщик/дата прихода."""
    __tablename__ = 'plan_purchase'
    id = db.Column(db.Integer, primary_key=True)
    article_code = db.Column(db.String(50))
    article_name = db.Column(db.String(300), nullable=False)
    qty = db.Column(db.Float, default=0)
    unit = db.Column(db.String(20), default='kg')
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'))
    planned_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(20), default='planned')  # planned|done|cancelled
    notes = db.Column(db.Text)
    order_line_id = db.Column(db.Integer, db.ForeignKey('plan_order_line.id'))
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    contractor = db.relationship('Contractor')
    order_line = db.relationship('PlanOrderLine')


class PlanProduction(db.Model):
    """Стадия производства: партия → СТАНОК → день/смена.

    stage = process | pack_manual | pack | label (правило владельца 2026-11-28).
    - `process`     — переработка на станке; `hours` = часы станка → в карту загрузки.
    - `pack_manual` — ручная фасовка на конвейере, ПАРАЛЛЕЛЬНО с process:
                      machine_id = NULL, count_in_load = False (иначе двойной счёт),
                      packaging_type_id обязателен, people_count + people_hours.
    - `pack`        — упаковка (CAVECO / ProSeal), последовательно, hours → в нагрузку.
    - `label`       — этикетирование (Oktopus MAX 1–4), последовательно, hours → в нагрузку.
    """
    __tablename__ = 'plan_production'
    id = db.Column(db.Integer, primary_key=True)
    article_code = db.Column(db.String(50))
    article_name = db.Column(db.String(300), nullable=False)
    qty = db.Column(db.Float, default=0)
    unit = db.Column(db.String(20), default='kg')
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    machine_name = db.Column(db.String(200))  # запасное поле, если станка нет в справочнике
    work_order = db.Column(db.String(50))     # номер werkorder из LISA
    lot = db.Column(db.String(50))
    priority = db.Column(db.Integer, default=0)
    hours = db.Column(db.Float)               # плановые машин-часы (карта загрузки)
    shift = db.Column(db.String(10))          # смена: 1/2 (двойной план на смену)
    prod_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(20), default='planned')  # planned|done|cancelled
    notes = db.Column(db.Text)
    # --- Вариант А: стадии + привязка к позиции заказа ---
    stage = db.Column(db.String(20), default='process')   # process|pack_manual|pack|label
    order_line_id = db.Column(db.Integer, db.ForeignKey('plan_order_line.id'))
    packaging_type_id = db.Column(db.Integer, db.ForeignKey('packaging_type.id'))
    count_in_load = db.Column(db.Boolean, default=True)   # False только у pack_manual
    people_count = db.Column(db.Integer)                  # людей на ручной фасовке
    people_hours = db.Column(db.Float)                    # человеко-часы (НЕ в нагрузку станка)
    # --- Брак и потери (слайд 11 презентации) ---
    input_qty = db.Column(db.Float)                       # сколько вошло (сырьё/полуфабрикат)
    output_qty = db.Column(db.Float)                      # сколько вышло
    defect_qty = db.Column(db.Float, default=0)           # брак
    defect_reason = db.Column(db.String(200))
    writeoff_qty = db.Column(db.Float, default=0)         # списание
    return_qty = db.Column(db.Float, default=0)           # возврат
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine')
    order_line = db.relationship('PlanOrderLine')
    packaging_type = db.relationship('PackagingType')


class PlanShipment(db.Model):
    """Отгрузка готовой продукции (со склада LaadKaai) клиенту."""
    __tablename__ = 'plan_shipment'
    id = db.Column(db.Integer, primary_key=True)
    article_code = db.Column(db.String(50))
    article_name = db.Column(db.String(300), nullable=False)
    qty = db.Column(db.Float, default=0)
    unit = db.Column(db.String(20), default='st')
    client_name = db.Column(db.String(200))
    transport = db.Column(db.String(200))
    ship_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(20), default='planned')  # planned|done|cancelled
    notes = db.Column(db.Text)
    order_line_id = db.Column(db.Integer, db.ForeignKey('plan_order_line.id'))
    packaging_type_id = db.Column(db.Integer, db.ForeignKey('packaging_type.id'))
    product_kind = db.Column(db.String(100))
    product_type = db.Column(db.String(100))
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    order_line = db.relationship('PlanOrderLine')
    packaging_type = db.relationship('PackagingType')


class EquipmentMaintenance(db.Model):
    __tablename__ = 'equipment_maintenance'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(30), unique=True, nullable=False)
    # 'maintenance' (MULE onderhoud, OH-) | 'repair' (ремонты, REP-)
    record_type = db.Column(db.String(20), default='maintenance')
    name = db.Column(db.String(200), nullable=False)
    serial = db.Column(db.String(100))
    # Модель устройства (напр. C2941 M5821) — для «Списка Mule»
    model_name = db.Column(db.String(200))
    machine_id = db.Column(db.Integer, db.ForeignKey('machine.id'))
    # Привязка к реестру муле (данные вводятся один раз)
    device_id = db.Column(db.Integer, db.ForeignKey('mule_device.id'))
    device = db.relationship('MuleDevice', backref='records')
    date = db.Column(db.Date, nullable=False)
    reason = db.Column(db.Text, nullable=False)
    # Отчёт о проведённом обслуживании: что сделано, результат, замечания
    work_done = db.Column(db.Text)
    next_date = db.Column(db.Date)
    periodicity = db.Column(db.String(50))
    status = db.Column(db.String(20), default='completed')
    notes = db.Column(db.Text)
    # JSON-список выполненных дат графика ('YYYY-MM-DD') — отметка «✅» в
    # календаре ТО. Не путать с status: status — состояние самой записи
    # обслуживания (по умолчанию 'completed' — работа уже сделана),
    # а график (next_date) — это ПЛАН следующего обслуживания.
    completed_dates = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    machine = db.relationship('Machine', backref='equipment_maintenance')
    creator = db.relationship('User', foreign_keys=[created_by])
    parts = db.relationship('EquipmentPart', backref='equipment', lazy=True, cascade='all, delete-orphan')
    components = db.relationship('EquipmentComponent', backref='equipment', lazy=True, cascade='all, delete-orphan')
    photos = db.relationship('EquipmentMROPhoto', backref='equipment', lazy=True, cascade='all, delete-orphan')
    documents = db.relationship('EquipmentMRODocument', backref='equipment', lazy=True,
                                order_by='EquipmentMRODocument.uploaded_at.desc()',
                                cascade='all, delete-orphan')

    def completed_date_set(self):
        """Множество выполненных дат графика (ISO-строки)."""
        import json as _json
        try:
            return {x for x in _json.loads(self.completed_dates or '[]') if x}
        except Exception:
            return set()

    def mark_date_completed(self, d):
        """Отметить дату графика выполненной (не трогая status записи)."""
        import json as _json
        iso = d.isoformat() if hasattr(d, 'isoformat') else str(d)
        s = self.completed_date_set()
        s.add(iso)
        self.completed_dates = _json.dumps(sorted(s))

class EquipmentMROPhoto(db.Model):
    __tablename__ = 'equipment_mro_photo'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment_maintenance.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


class EquipmentMRODocument(db.Model):
    """Файлы к записи обслуживания «Другое оборудование».

    doc_type: report  — отчёт о проведённом обслуживании
              offer   — оффер / КП от поставщика
              document— документы по замене/покупке запчастей (накладная, счёт)
              other   — прочее
    """
    __tablename__ = 'equipment_mro_document'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment_maintenance.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    original_name = db.Column(db.String(300))
    doc_type = db.Column(db.String(20), default='document')
    description = db.Column(db.String(300))
    uploaded_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    uploaded_at = db.Column(db.DateTime, default=now_local)
    uploader = db.relationship('User', foreign_keys=[uploaded_by])

class EquipmentPart(db.Model):
    __tablename__ = 'equipment_part'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment_maintenance.id'), nullable=False)
    warehouse_item_id = db.Column(db.Integer, db.ForeignKey('warehouse_item.id'))
    name = db.Column(db.String(200), nullable=False)
    number = db.Column(db.String(100))
    quantity = db.Column(db.Float, default=1)
    notes = db.Column(db.Text)
    warehouse_item = db.relationship('VoorraadItem', foreign_keys=[warehouse_item_id])

class EquipmentComponent(db.Model):
    """Обязательные составляющие: ножи, прокладки, пружины, датчики, кабели, штекеры, элементы нагрева"""
    __tablename__ = 'equipment_component'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment_maintenance.id'), nullable=False)
    component_type = db.Column(db.String(50), nullable=False)  # knife, gasket, spring, sensor, cable, plug, heater
    model = db.Column(db.String(200))
    size = db.Column(db.String(100))  # размер (для ножей, прокладок)
    length = db.Column(db.String(50))  # длина (для прокладок, кабелей)
    quantity = db.Column(db.Float, default=1)
    notes = db.Column(db.Text)

class EquipmentPartOrder(db.Model):
    __tablename__ = 'equipment_part_order'
    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(30), unique=True, nullable=False)
    equipment_name = db.Column(db.String(200))
    part_name = db.Column(db.String(200), nullable=False)
    part_number = db.Column(db.String(100))
    quantity = db.Column(db.Float, default=1)
    supplier = db.Column(db.String(200))
    urgency = db.Column(db.String(20), default='normal')
    status = db.Column(db.String(20), default='pending')
    notes = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=now_local)
    delivered_at = db.Column(db.DateTime)
    creator = db.relationship('User', foreign_keys=[created_by])

# ============================================================
# EQUIPMENT MODEL (Оборудование)
# ============================================================

class Equipment(db.Model):
    __tablename__ = 'equipment'
    id = db.Column(db.Integer, primary_key=True)
    # Основная информация
    name = db.Column(db.String(200), nullable=False)
    equipment_type = db.Column(db.String(100))  # тип: насос, компрессор, вентилятор...
    category = db.Column(db.String(50))  # категория: электрическое, механическое, pneumatic...
    manufacturer = db.Column(db.String(200))
    model_name = db.Column(db.String(200))
    serial_number = db.Column(db.String(100))
    inventory_number = db.Column(db.String(100))  # инвентарный номер
    year_of_manufacture = db.Column(db.Integer)
    country_of_origin = db.Column(db.String(100))

    # Технические характеристики
    voltage = db.Column(db.String(50))  # напряжение: 220V, 380V, 24V DC
    power = db.Column(db.String(50))  # мощность: 1.5 kW, 3 HP
    current_rating = db.Column(db.String(50))  # номинальный ток
    frequency = db.Column(db.String(50))  # частота: 50Hz, 60Hz
    weight = db.Column(db.String(50))  # вес
    dimensions = db.Column(db.String(200))  # габариты: LxWxH
    capacity = db.Column(db.String(100))  # производительность
    pressure = db.Column(db.String(50))  # давление
    temperature_range = db.Column(db.String(100))  # рабочий диапазон температур
    ip_rating = db.Column(db.String(20))  # степень защиты: IP65, IP54
    material = db.Column(db.String(100))  # материал корпуса
    color = db.Column(db.String(50))  # цвет

    # Покупка и гарантия
    purchase_date = db.Column(db.Date)
    purchase_price = db.Column(Numeric(12, 2))
    currency = db.Column(db.String(10), default='EUR')
    supplier = db.Column(db.String(200))
    invoice_number = db.Column(db.String(100))
    warranty_start = db.Column(db.Date)
    warranty_end = db.Column(db.Date)
    warranty_notes = db.Column(db.Text)

    # Расположение
    section_id = db.Column(db.Integer, db.ForeignKey('factory_section.id'))
    installation_location = db.Column(db.String(300))
    building = db.Column(db.String(100))
    floor_level = db.Column(db.String(50))
    room = db.Column(db.String(100))
    floor_x = db.Column(db.Float)
    floor_y = db.Column(db.Float)

    # Статус и ответственные
    status = db.Column(db.String(20), default='active', index=True)  # active, maintenance, broken, retired, disposed
    condition = db.Column(db.String(20), default='good')  # excellent, good, fair, poor
    responsible_person_id = db.Column(db.Integer, db.ForeignKey('client.id'))
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    contractor_id = db.Column(db.Integer, db.ForeignKey('contractor.id'))

    # Обслуживание
    last_service_date = db.Column(db.Date)
    next_service_date = db.Column(db.Date)
    service_interval_days = db.Column(db.Integer)
    maintenance_notes = db.Column(db.Text)

    # Файлы
    photo = db.Column(db.String(300))
    manual_file = db.Column(db.String(300))  # файл инструкции
    certificate_file = db.Column(db.String(300))  # сертификат

    # Описание
    description = db.Column(db.Text)
    notes = db.Column(db.Text)
    tags = db.Column(db.String(500))  # теги через запятую

    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    # Связи
    section = db.relationship('FactorySection', backref='equipment_items')
    responsible_person = db.relationship('Verantwoordelijke', foreign_keys=[responsible_person_id])
    responsible_user = db.relationship('User', foreign_keys=[responsible_user_id])
    contractor_rel = db.relationship('Contractor', foreign_keys=[contractor_id])
    documents = db.relationship('EquipmentDocument', backref='equipment', lazy=True, cascade='all, delete-orphan')
    service_logs = db.relationship('EquipmentServiceLog', backref='equipment', lazy=True, order_by='EquipmentServiceLog.date.desc()', cascade='all, delete-orphan')

class EquipmentDocument(db.Model):
    __tablename__ = 'equipment_document'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    original_name = db.Column(db.String(300))
    doc_type = db.Column(db.String(50))  # manual, certificate, warranty, photo, other
    uploaded_at = db.Column(db.DateTime, default=now_local)

class EquipmentServiceLog(db.Model):
    __tablename__ = 'equipment_service_log'
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id'), nullable=False)
    service_type = db.Column(db.String(50))  # maintenance, repair, inspection, calibration
    description = db.Column(db.Text)
    performed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    cost = db.Column(Numeric(10, 2), default=0)
    date = db.Column(db.DateTime, nullable=False, default=now_local)
    next_date = db.Column(db.Date)
    notes = db.Column(db.Text)
    performer = db.relationship('User', foreign_keys=[performed_by])

class RecordLock(db.Model):
    """Edit lock — prevents concurrent editing of the same record.
    Admin can break any lock. Locks expire after 5 minutes."""
    __tablename__ = 'record_lock'
    id = db.Column(db.Integer, primary_key=True)
    record_type = db.Column(db.String(50), nullable=False, index=True)   # 'machine', 'warehouse', 'fault', 'two', etc.
    record_id = db.Column(db.Integer, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    user_name = db.Column(db.String(100))  # denormalized for display
    locked_at = db.Column(db.DateTime, default=now_local)
    expires_at = db.Column(db.DateTime, nullable=False)
    user = db.relationship('User', foreign_keys=[user_id])

class OfflineMutation(db.Model):
    """Idempotent record of an offline-queued mutation replayed to the server.
    client_id is generated on the device when the form is saved offline;
    the server assigns the real document number during replay."""
    __tablename__ = 'offline_mutation'
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.String(64), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    path = db.Column(db.String(300), nullable=False)
    method = db.Column(db.String(10), default='POST')
    temp_number = db.Column(db.String(50))
    title = db.Column(db.String(200))
    status = db.Column(db.String(20), default='done')  # done, failed
    result_json = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    completed_at = db.Column(db.DateTime)
    user = db.relationship('User', foreign_keys=[user_id])


# ============================================================
# MOESKROEN — NEW FACTORY (НОВАЯ ФАБРИКА)
# ============================================================

class MoeskroenZone(db.Model):
    """Зона на плане фабрики Moeskroen (rectangle overlay %)."""
    __tablename__ = 'moeskroen_zone'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    zone_type = db.Column(db.String(50), default='production')  # production|warehouse|office|utility|other
    color = db.Column(db.String(20), default='#3498db')
    floor_x = db.Column(db.Float, default=10)
    floor_y = db.Column(db.Float, default=10)
    width = db.Column(db.Float, default=20)
    height = db.Column(db.Float, default=15)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    ZONE_TYPES = {
        'production': 'Production',
        'warehouse': 'Warehouse',
        'office': 'Office',
        'utility': 'Utility',
        'other': 'Other',
    }


class MoeskroenMarker(db.Model):
    """Маркер (точка интереса) на карте фабрики Moeskroen."""
    __tablename__ = 'moeskroen_marker'
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(200), nullable=False)
    kind = db.Column(db.String(50), default='other')  # entrance|utility|machine|storage|safety|other
    location = db.Column(db.String(300))
    status = db.Column(db.String(20), default='ok')  # ok | issue | planned
    color = db.Column(db.String(20), default='#e67e22')
    notes = db.Column(db.Text)
    map_x = db.Column(db.Float)
    map_y = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    photos = db.relationship('MoeskroenMarkerPhoto', backref='marker', lazy=True,
                             cascade='all, delete-orphan')

    KINDS = {
        'entrance': 'Entrance',
        'utility': 'Utility',
        'machine': 'Machine',
        'storage': 'Storage',
        'safety': 'Safety',
        'other': 'Other',
    }

    @property
    def status_label(self):
        return {'ok': '✅', 'issue': '⚠️', 'planned': '📋'}.get(self.status, '❓')


class MoeskroenMarkerPhoto(db.Model):
    __tablename__ = 'moeskroen_marker_photo'
    id = db.Column(db.Integer, primary_key=True)
    marker_id = db.Column(db.Integer, db.ForeignKey('moeskroen_marker.id'), nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)
    description = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=now_local)


class MoeskroenLine(db.Model):
    """Линия на карте Moeskroen (маршрут, труба, кабель)."""
    __tablename__ = 'moeskroen_line'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    kind = db.Column(db.String(50), default='route')  # route|pipe|cable|road|other
    color = db.Column(db.String(20), default='#8e44ad')
    width_px = db.Column(db.Float, default=2.5)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now_local)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local)

    vertices = db.relationship('MoeskroenLineVertex', backref='line', lazy=True,
                               cascade='all, delete-orphan',
                               order_by='MoeskroenLineVertex.seq')

    KINDS = {
        'route': 'Route',
        'pipe': 'Pipe',
        'cable': 'Cable',
        'road': 'Road',
        'other': 'Other',
    }


class MoeskroenLineVertex(db.Model):
    __tablename__ = 'moeskroen_line_vertex'
    id = db.Column(db.Integer, primary_key=True)
    line_id = db.Column(db.Integer, db.ForeignKey('moeskroen_line.id'), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False, default=0)
    map_x = db.Column(db.Float, nullable=False)
    map_y = db.Column(db.Float, nullable=False)
