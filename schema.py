"""Schema reconciliation and data migrations (extracted from utils.py).

ensure_schema() is the schema source of truth — always runs, idempotent.
run_data_migrations() is version-stamped (expensive ORM work).
"""
import os
import time as _time


def safe_commit(retries=3, delay=0.5):
    """Commit. Returns True on success, False after rollback.

    НЕ делаем «ретрай с rollback»: откат отменяет изменения ORM, повторный
    commit фиксирует пустую транзакцию и возвращал True — данные молча
    терялись. Единственная честная стратегия: rollback + False, вызывающий
    код показывает «Save failed».
    """
    from models import db
    try:
        db.session.commit()
        return True
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        try:
            import logging as _lg; _lg.getLogger(__name__).warning('SAFE_COMMIT FAILED: %s', e)
        except Exception:
            pass
        return False

SCHEMA_VERSION = 20261020


def _schema_log(msg):
    print(f"SCHEMA: {msg}")


def _schema_err(msg):
    print(f"SCHEMA ERROR: {msg}")


def _migrations_already_applied():
    """Fast-path for DATA migrations only. Schema always reconciles via ensure_schema()."""
    try:
        import sqlite3
        db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'werkplaats.db')
        if not os.path.exists(db_path):
            return False
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS schema_version (id INTEGER PRIMARY KEY, version INTEGER NOT NULL, applied_at DATETIME)")
        row = cur.execute("SELECT version FROM schema_version ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        return bool(row and int(row[0]) >= SCHEMA_VERSION)
    except Exception as e:
        _schema_err(f"version check failed: {e}")
        return False


def _stamp_migrations_applied():
    try:
        import sqlite3
        db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'werkplaats.db')
        if not os.path.exists(db_path):
            return
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS schema_version (id INTEGER PRIMARY KEY, version INTEGER NOT NULL, applied_at DATETIME)")
        cur.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, datetime('now'))", (SCHEMA_VERSION,))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f'schema_version stamp failed: {e}')


def _sqlite_col_type(col):
    """Map a SQLAlchemy column to a SQLite type usable in ALTER ADD COLUMN."""
    t = str(col.type).upper()
    if 'INT' in t:
        return 'INTEGER'
    if 'BOOL' in t:
        return 'BOOLEAN'
    if 'DATETIME' in t:
        return 'DATETIME'
    if 'DATE' in t:
        return 'DATE'
    if any(x in t for x in ('FLOAT', 'REAL', 'NUMERIC', 'DECIMAL')):
        return 'FLOAT'
    if 'TEXT' in t or 'CLOB' in t or 'VARCHAR' in t or 'CHAR' in t:
        return str(col.type)
    return str(col.type)


def _ensure_model_columns(cur):
    """Add any column present in SQLAlchemy models but missing in SQLite.

    Models are the source of truth. This catches legacy tables (old chat_message)
    that CREATE TABLE IF NOT EXISTS cannot upgrade. Returns (changed, errors).
    """
    changed, errors = [], []
    try:
        from models import db
    except Exception as e:
        errors.append(f"import models: {e}")
        return changed, errors

    for table in db.metadata.tables.values():
        tname = table.name
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (tname,)
        )
        if not cur.fetchone():
            continue  # created by db.create_all() / SCHEMA_TABLES
        cur.execute(f"PRAGMA table_info([{tname}])")
        existing = {r[1] for r in cur.fetchall()}
        for col in table.columns:
            if col.name in existing:
                continue
            if col.primary_key:
                errors.append(f"{tname}.{col.name}: cannot ALTER-add PRIMARY KEY")
                continue
            ddl = _sqlite_col_type(col)
            sql = f"ALTER TABLE [{tname}] ADD COLUMN [{col.name}] {ddl}"
            try:
                cur.execute(sql)
                changed.append(f"{tname}.{col.name}")
                if tname == 'machine' and col.name == 'in_planning':
                    # Eenmalig: niet-productiemachines (test, lift, draaitafel, metaaldetector, snelport, vriestoen, buiten gebruik) standaard uit planning
                    cur.execute("""
                        UPDATE machine SET in_planning = 0
                        WHERE lower(name) LIKE '%test machine%'
                           OR lower(name) LIKE '%lift %'
                           OR lower(name) LIKE '%draaitafel%'
                           OR lower(name) LIKE '%metaaldetector%'
                           OR lower(name) LIKE '%loma %'
                           OR lower(name) LIKE '%snelport%'
                           OR lower(name) LIKE '%vriestoen%'
                           OR lower(name) = 'steen'
                           OR lower(coalesce(status, '')) IN ('offline', 'retired', 'disposed')
                    """)
            except Exception as e:
                errors.append(f"{tname}.{col.name}: {e}")
    return changed, errors


def ensure_perf():
    """Производительность и совместимость: оптимальный журнал SQLite + все нужные индексы.

    ВАЖНО: На PythonAnywhere (NFS) WAL вызывает disk I/O error -> используем TRUNCATE.
    На локальном Windows (NTFS) используем WAL: параллельное чтение+запись без блокировок!
    """
    import time as _time
    try:
        from models import db
        import os as _os
        is_pa = bool(_os.environ.get('PYTHONANYWHERE_SITE'))
        _jm = 'TRUNCATE' if (is_pa or _os.name != 'nt') else 'WAL'
        for _attempt in range(5):
            try:
                conn = db.engine.raw_connection()
                try:
                    cur = conn.cursor()
                    mode = cur.execute(f"PRAGMA journal_mode={_jm}").fetchone()
                    cur.execute("PRAGMA synchronous=NORMAL")
                    cur.execute("PRAGMA temp_store=MEMORY")
                    cur.execute("PRAGMA cache_size=-64000")
                    cur.execute("PRAGMA busy_timeout=30000")

                    tbl_cols = {}
                    for (tname,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
                        tbl_cols[tname] = {r[1] for r in cur.execute(f'PRAGMA table_info("{tname}")').fetchall()}

                    index_specs = [
                        ("notification", ("user_id", "is_read", "created_at"), "CREATE INDEX IF NOT EXISTS ix_notification_user_read ON notification (user_id, is_read, created_at)"),
                        ("notification", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_notification_created ON notification (created_at)"),
                        ("push_subscription", ("user_id",), "CREATE INDEX IF NOT EXISTS ix_push_sub_user ON push_subscription (user_id)"),
                        ("fault_report", ("status", "created_at"), "CREATE INDEX IF NOT EXISTS ix_fault_report_status ON fault_report (status, created_at)"),
                        ("fault_report", ("reporter_id", "status"), "CREATE INDEX IF NOT EXISTS ix_fault_report_reporter ON fault_report (reporter_id, status)"),
                        ("fault_report", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_fault_report_created ON fault_report (created_at)"),
                        ("fault_report", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_fault_report_machine ON fault_report (machine_id)"),
                        ("fault_report", ("priority",), "CREATE INDEX IF NOT EXISTS ix_fault_report_priority ON fault_report (priority)"),
                        ("fault_report", ("technician_id",), "CREATE INDEX IF NOT EXISTS ix_fault_report_tech ON fault_report (technician_id)"),
                        ("fault_report", ("reason_id",), "CREATE INDEX IF NOT EXISTS ix_fault_report_reason ON fault_report (reason_id)"),
                        ("fault_report", ("is_repeat",), "CREATE INDEX IF NOT EXISTS ix_fault_report_repeat ON fault_report (is_repeat)"),
                        ("fault_report", ("is_deleted",), "CREATE INDEX IF NOT EXISTS ix_fault_report_del ON fault_report (is_deleted)"),
                        ("technical_work_order", ("is_deleted",), "CREATE INDEX IF NOT EXISTS ix_two_del ON technical_work_order (is_deleted)"),
                        ("warehouse_item", ("is_deleted",), "CREATE INDEX IF NOT EXISTS ix_whitem_del ON warehouse_item (is_deleted)"),
                        ("fault_reason", ("code",), "CREATE UNIQUE INDEX IF NOT EXISTS ix_fault_reason_code ON fault_reason (code)"),
                        ("fault_reason", ("category",), "CREATE INDEX IF NOT EXISTS ix_fault_reason_cat ON fault_reason (category)"),
                        ("fault_status_history", ("fault_id",), "CREATE INDEX IF NOT EXISTS ix_fsh_fault ON fault_status_history (fault_id)"),
                        ("fault_photo", ("fault_id",), "CREATE INDEX IF NOT EXISTS ix_fphoto_fault ON fault_photo (fault_id)"),
                        ("fault_video", ("fault_id",), "CREATE INDEX IF NOT EXISTS ix_fvideo_fault ON fault_video (fault_id)"),
                        ("work_report", ("fault_id",), "CREATE INDEX IF NOT EXISTS ix_wreport_fault ON work_report (fault_id)"),
                        ("work_report_photo", ("report_id",), "CREATE INDEX IF NOT EXISTS ix_wrphoto_rep ON work_report_photo (report_id)"),
                        ("audit_log", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_audit_log_created ON audit_log (created_at)"),
                        ("opdracht", ("aangemaakt",), "CREATE INDEX IF NOT EXISTS ix_opdracht_created ON opdracht (aangemaakt)"),
                        ("opdracht", ("status",), "CREATE INDEX IF NOT EXISTS ix_opdracht_status ON opdracht (status)"),
                        ("opdracht", ("klant_id",), "CREATE INDEX IF NOT EXISTS ix_opdracht_klant ON opdracht (klant_id)"),
                        ("opdracht", ("monteur_id",), "CREATE INDEX IF NOT EXISTS ix_opdracht_monteur ON opdracht (monteur_id)"),
                        ("supplier_price", ("item_id",), "CREATE INDEX IF NOT EXISTS ix_supplier_price_item ON supplier_price (item_id)"),
                        ("work_report_entry", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_work_report_entry_created ON work_report_entry (created_at)"),
                        ("equipment_maintenance", ("date",), "CREATE INDEX IF NOT EXISTS ix_equipment_maint_date ON equipment_maintenance (date)"),
                        ("equipment_maintenance", ("record_type",), "CREATE INDEX IF NOT EXISTS ix_eqmaint_type ON equipment_maintenance (record_type)"),
                        ("equipment_maintenance", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_eqmaint_machine ON equipment_maintenance (machine_id)"),
                        ("equipment_maintenance", ("device_id",), "CREATE INDEX IF NOT EXISTS ix_eqmaint_device ON equipment_maintenance (device_id)"),
                        ("equipment", ("next_service_date",), "CREATE INDEX IF NOT EXISTS ix_equip_next_svc ON equipment (next_service_date)"),
                        ("equipment", ("section_id",), "CREATE INDEX IF NOT EXISTS ix_equip_section ON equipment (section_id)"),
                        ("user_activity_log", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_user_activity_created ON user_activity_log (created_at)"),
                        ("user_activity_log", ("user_id", "created_at"), "CREATE INDEX IF NOT EXISTS ix_user_activity_user ON user_activity_log (user_id, created_at)"),
                        ("user", ("role", "is_active_user"), "CREATE INDEX IF NOT EXISTS ix_user_role_active ON user (role, is_active_user)"),
                        ("user", ("person_id",), "CREATE INDEX IF NOT EXISTS ix_user_person ON user (person_id)"),
                        ("user_section_access", ("user_id",), "CREATE INDEX IF NOT EXISTS ix_usa_user ON user_section_access (user_id)"),
                        ("client", ("group_id",), "CREATE INDEX IF NOT EXISTS ix_client_group ON client (group_id)"),
                        ("client", ("monteur_id",), "CREATE INDEX IF NOT EXISTS ix_client_monteur ON client (monteur_id)"),
                        ("worker", ("user_id",), "CREATE INDEX IF NOT EXISTS ix_worker_user ON worker (user_id)"),
                        ("work_schedule", ("user_id", "is_active"), "CREATE INDEX IF NOT EXISTS ix_wsched_user_act ON work_schedule (user_id, is_active)"),
                        ("weekend_shift", ("user_id", "date"), "CREATE INDEX IF NOT EXISTS ix_wshift_user_date ON weekend_shift (user_id, date)"),
                        ("vacation", ("user_id", "status", "date_from", "date_to"), "CREATE INDEX IF NOT EXISTS ix_vac_user_st_dates ON vacation (user_id, status, date_from, date_to)"),
                        ("vacation", ("date_from", "date_to"), "CREATE INDEX IF NOT EXISTS ix_vac_dates ON vacation (date_from, date_to)"),
                        ("technical_work_order", ("created_by",), "CREATE INDEX IF NOT EXISTS ix_two_creator ON technical_work_order (created_by)"),
                        ("technical_work_order", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_two_machine ON technical_work_order (machine_id)"),
                        ("technical_work_order", ("planned_date",), "CREATE INDEX IF NOT EXISTS ix_two_planned ON technical_work_order (planned_date)"),
                        ("two_assignment", ("two_id",), "CREATE INDEX IF NOT EXISTS ix_two_assign_two ON two_assignment (two_id)"),
                        ("two_checklist_item", ("two_id",), "CREATE INDEX IF NOT EXISTS ix_two_chk_two ON two_checklist_item (two_id)"),
                        ("machine", ("section_id",), "CREATE INDEX IF NOT EXISTS ix_machine_section ON machine (section_id)"),
                        ("machine", ("name",), "CREATE INDEX IF NOT EXISTS ix_machine_name ON machine (name)"),
                        ("machine_part", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_mpart_machine ON machine_part (machine_id)"),
                        ("machine_part", ("next_replacement",), "CREATE INDEX IF NOT EXISTS ix_mpart_next_rep ON machine_part (next_replacement)"),
                        ("machine_part", ("next_maintenance",), "CREATE INDEX IF NOT EXISTS ix_mpart_next_mnt ON machine_part (next_maintenance)"),
                        ("machine_document", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_mdoc_machine ON machine_document (machine_id)"),
                        ("machine_password", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_mpass_machine ON machine_password (machine_id)"),
                        ("maintenance_plan", ("planned_start", "status"), "CREATE INDEX IF NOT EXISTS ix_mplan_start_st ON maintenance_plan (planned_start, status)"),
                        ("maintenance_plan", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_mplan_machine ON maintenance_plan (machine_id)"),
                        ("maintenance_record", ("date_performed",), "CREATE INDEX IF NOT EXISTS ix_mrec_date ON maintenance_record (date_performed)"),
                        ("maintenance_record", ("machine_id",), "CREATE INDEX IF NOT EXISTS ix_mrec_machine ON maintenance_record (machine_id)"),
                        ("warehouse_item", ("group_id",), "CREATE INDEX IF NOT EXISTS ix_whitem_group ON warehouse_item (group_id)"),
                        ("warehouse_item", ("categorie",), "CREATE INDEX IF NOT EXISTS ix_whitem_cat ON warehouse_item (categorie)"),
                        ("warehouse_item", ("naam",), "CREATE INDEX IF NOT EXISTS ix_whitem_naam ON warehouse_item (naam)"),
                        ("warehouse_item", ("supplier_part_number",), "CREATE INDEX IF NOT EXISTS ix_whitem_spn ON warehouse_item (supplier_part_number)"),
                        ("warehouse_reservation", ("item_id",), "CREATE INDEX IF NOT EXISTS ix_whres_item ON warehouse_reservation (item_id)"),
                        ("warehouse_movement", ("item_id",), "CREATE INDEX IF NOT EXISTS ix_whmov_item ON warehouse_movement (item_id)"),
                        ("warehouse_movement", ("aangemaakt",), "CREATE INDEX IF NOT EXISTS ix_whmov_date ON warehouse_movement (aangemaakt)"),
                        ("message", ("receiver_id", "is_read"), "CREATE INDEX IF NOT EXISTS ix_msg_recv_read ON message (receiver_id, is_read)"),
                        ("gas_cylinder", ("gas_type", "status"), "CREATE INDEX IF NOT EXISTS ix_gcyl_type_st ON gas_cylinder (gas_type, status)"),
                        ("gas_cylinder", ("cylinder_number",), "CREATE INDEX IF NOT EXISTS ix_gcyl_num ON gas_cylinder (cylinder_number)"),
                        ("gas_cylinder", ("barcode",), "CREATE INDEX IF NOT EXISTS ix_gcyl_barcode ON gas_cylinder (barcode)"),
                        ("cylinder_log", ("action", "date"), "CREATE INDEX IF NOT EXISTS ix_clog_act_date ON cylinder_log (action, date)"),
                        ("cylinder_log", ("cylinder_id",), "CREATE INDEX IF NOT EXISTS ix_clog_cyl ON cylinder_log (cylinder_id)"),
                        ("cylinder_order", ("ordered_at", "gas_type", "status"), "CREATE INDEX IF NOT EXISTS ix_cord_dt_ts ON cylinder_order (ordered_at, gas_type, status)"),
                        ("cylinder_failure", ("status", "gas_type", "date_broken"), "CREATE INDEX IF NOT EXISTS ix_cfail_st_gt ON cylinder_failure (status, gas_type, date_broken)"),
                        ("gas_quality_check", ("check_date", "check_time"), "CREATE INDEX IF NOT EXISTS ix_gqc_date_time ON gas_quality_check (check_date, check_time)"),
                        ("gas_quality_check", ("check_time",), "CREATE INDEX IF NOT EXISTS ix_gqc_time ON gas_quality_check (check_time)"),
                        ("circuit_breaker", ("cabinet_id",), "CREATE INDEX IF NOT EXISTS ix_cbrk_cab ON circuit_breaker (cabinet_id)"),
                        ("electrical_switch_log", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_eswlog_dt ON electrical_switch_log (created_at)"),
                        ("plan_order", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_pord_created ON plan_order (created_at)"),
                        ("plan_order", ("status",), "CREATE INDEX IF NOT EXISTS ix_pord_status ON plan_order (status)"),
                        ("plan_order_line", ("order_id",), "CREATE INDEX IF NOT EXISTS ix_poline_order ON plan_order_line (order_id)"),
                        ("plan_order_line", ("ship_date",), "CREATE INDEX IF NOT EXISTS ix_poline_ship ON plan_order_line (ship_date)"),
                        ("plan_purchase", ("planned_date", "status"), "CREATE INDEX IF NOT EXISTS ix_ppur_dt_st ON plan_purchase (planned_date, status)"),
                        ("plan_purchase", ("order_line_id",), "CREATE INDEX IF NOT EXISTS ix_poline_pur ON plan_purchase (order_line_id)"),
                        ("plan_production", ("prod_date", "status"), "CREATE INDEX IF NOT EXISTS ix_pprod_dt_st ON plan_production (prod_date, status)"),
                        ("plan_production", ("machine_id", "prod_date"), "CREATE INDEX IF NOT EXISTS ix_pprod_m_dt ON plan_production (machine_id, prod_date)"),
                        ("plan_production", ("order_line_id",), "CREATE INDEX IF NOT EXISTS ix_poline_prod ON plan_production (order_line_id)"),
                        ("plan_shipment", ("ship_date", "status"), "CREATE INDEX IF NOT EXISTS ix_pship_dt_st ON plan_shipment (ship_date, status)"),
                        ("plan_shipment", ("order_line_id",), "CREATE INDEX IF NOT EXISTS ix_poline_ship ON plan_shipment (order_line_id)"),
                        ("purchase_request", ("created_at",), "CREATE INDEX IF NOT EXISTS ix_preq_created ON purchase_request (created_at)"),
                        ("purchase_request", ("requester_id",), "CREATE INDEX IF NOT EXISTS ix_preq_req ON purchase_request (requester_id)"),
                        ("purchase_request", ("warehouse_item_id",), "CREATE INDEX IF NOT EXISTS ix_preq_whitem ON purchase_request (warehouse_item_id)"),
                        ("purchase_request", ("source",), "CREATE INDEX IF NOT EXISTS ix_preq_src ON purchase_request (source)"),
                        ("record_lock", ("record_type", "record_id"), "CREATE INDEX IF NOT EXISTS ix_rlock_rec ON record_lock (record_type, record_id)"),
                    ]
                    for tname, req_cols, sql in index_specs:
                        have = tbl_cols.get(tname)
                        if have and all(c in have for c in req_cols):
                            cur.execute(sql)
                    conn.commit()
                    print('ensure_perf: journal_mode ->', mode[0] if mode else '?')
                    break
                finally:
                    conn.close()
            except Exception as e:
                print(f'ensure_perf retry {_attempt + 1}: {e}')
                _time.sleep(2)
    except Exception as e:
        print('ensure_perf error:', e)


def ensure_schema():
    """Idempotent schema reconciliation. ALWAYS safe and cheap to call.

    - creates missing tables (declared SCHEMA migrations)
    - adds missing columns (SQLAlchemy models = source of truth + declared extras)
    - runs known rebuilds and data backfills
    - logs every change and every failure (no silent except:pass)

    Returns dict with counts: tables_created, columns_added, rebuilds, backfills, errors.
    """
    import sqlite3
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'werkplaats.db')
    if not os.path.exists(db_path):
        _schema_log("no db file — skip (db.create_all will build fresh)")
        return {'tables_created': 0, 'columns_added': 0, 'rebuilds': 0, 'backfills': 0, 'errors': []}

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    report = {'tables_created': 0, 'columns_added': 0, 'rebuilds': 0, 'backfills': 0, 'errors': []}

    migrations = [
        ("section_responsible", "CREATE TABLE IF NOT EXISTS section_responsible (section_id INTEGER REFERENCES factory_section(id), person_id INTEGER REFERENCES client(id), PRIMARY KEY (section_id, person_id))"),
        ("gas_cylinder.received_at", "ALTER TABLE gas_cylinder ADD COLUMN received_at DATETIME"),
        ("machine_part.responsible_user_id", "ALTER TABLE machine_part ADD COLUMN responsible_user_id INTEGER REFERENCES user(id)"),
        ("user.access_level", "ALTER TABLE user ADD COLUMN access_level VARCHAR(20) DEFAULT 'full'"),
        ("user.person_id", "ALTER TABLE user ADD COLUMN person_id INTEGER REFERENCES client(id)"),
        ("user_section_access", "CREATE TABLE IF NOT EXISTS user_section_access (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES user(id) NOT NULL, section_key VARCHAR(50) NOT NULL)"),
        ("warehouse_group", "CREATE TABLE IF NOT EXISTS warehouse_group (id INTEGER PRIMARY KEY, name VARCHAR(200) NOT NULL, manufacturer VARCHAR(200), description TEXT, created_at DATETIME)"),
        ("warehouse_item.group_id", "ALTER TABLE warehouse_item ADD COLUMN group_id INTEGER REFERENCES warehouse_group(id)"),
        ("responsible_group", "CREATE TABLE IF NOT EXISTS responsible_group (id INTEGER PRIMARY KEY, name VARCHAR(200) NOT NULL, description TEXT, created_at DATETIME)"),
        ("client.group_id", "ALTER TABLE client ADD COLUMN group_id INTEGER REFERENCES responsible_group(id)"),
        ("equipment_maintenance.record_type", "ALTER TABLE equipment_maintenance ADD COLUMN record_type VARCHAR(20)"),
        ("equipment_maintenance.completed_dates", "ALTER TABLE equipment_maintenance ADD COLUMN completed_dates TEXT"),
        ("equipment_maintenance.model_name", "ALTER TABLE equipment_maintenance ADD COLUMN model_name VARCHAR(200)"),
        ("maintenance_plan.mule_id", "ALTER TABLE maintenance_plan ADD COLUMN mule_id INTEGER"),
        ("client.work_hours_exempt", "ALTER TABLE client ADD COLUMN work_hours_exempt INTEGER"),
        ("floor_map_line.section_id", "ALTER TABLE floor_map_line ADD COLUMN section_id INTEGER"),
        ("client.monteur_id", "ALTER TABLE client ADD COLUMN monteur_id INTEGER REFERENCES worker(id)"),
        ("worker.user_id", "ALTER TABLE worker ADD COLUMN user_id INTEGER REFERENCES user(id)"),
        ("worker.group_id", "ALTER TABLE worker ADD COLUMN group_id INTEGER REFERENCES responsible_group(id)"),
        ("machine.marker_size", "ALTER TABLE machine ADD COLUMN marker_size INTEGER DEFAULT 45"),
        ("machine.marker_shape", "ALTER TABLE machine ADD COLUMN marker_shape VARCHAR(20) DEFAULT 'circle'"),
        ("machine.contractor_id", "ALTER TABLE machine ADD COLUMN contractor_id INTEGER REFERENCES contractor(id)"),
        ("contractor", """CREATE TABLE IF NOT EXISTS contractor (
            id INTEGER PRIMARY KEY, company_name VARCHAR(200) NOT NULL, contact_person VARCHAR(200),
            contact_position VARCHAR(100), phone VARCHAR(50), phone2 VARCHAR(50), email VARCHAR(100),
            website VARCHAR(200), address VARCHAR(300), postcode VARCHAR(20), city VARCHAR(100),
            country VARCHAR(100) DEFAULT 'Nederland', kvk_number VARCHAR(50), btw_number VARCHAR(50),
            iban VARCHAR(50), service_type VARCHAR(200), contract_number VARCHAR(100),
            contract_start DATE, contract_end DATE, notes TEXT, is_active BOOLEAN DEFAULT 1, created_at DATETIME
        )"""),
        ("contractor_employee", "CREATE TABLE IF NOT EXISTS contractor_employee (id INTEGER PRIMARY KEY, contractor_id INTEGER REFERENCES contractor(id) NOT NULL, name VARCHAR(200) NOT NULL, position VARCHAR(100), phone VARCHAR(50), email VARCHAR(100), notes TEXT)"),
        ("audit_log", "CREATE TABLE IF NOT EXISTS audit_log (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES user(id), action VARCHAR(50) NOT NULL, entity_type VARCHAR(50), entity_id INTEGER, details TEXT, ip_address VARCHAR(50), created_at DATETIME)"),
        ("responsible_group.access_level", "ALTER TABLE responsible_group ADD COLUMN access_level VARCHAR(20) DEFAULT 'user'"),
        ("group_permission", """CREATE TABLE IF NOT EXISTS group_permission (
            id INTEGER PRIMARY KEY, 
            group_id INTEGER NOT NULL REFERENCES responsible_group(id), 
            section_key VARCHAR(50) NOT NULL,
            can_view BOOLEAN DEFAULT 0,
            can_create BOOLEAN DEFAULT 0,
            can_edit BOOLEAN DEFAULT 0,
            can_delete BOOLEAN DEFAULT 0,
            UNIQUE(group_id, section_key)
        )"""),
        ("maintenance_schedule", """CREATE TABLE IF NOT EXISTS maintenance_schedule (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER REFERENCES machine(id),
            equipment_id INTEGER,
            target_type VARCHAR(20) DEFAULT 'machine',
            target_name VARCHAR(200),
            title VARCHAR(200) NOT NULL,
            description TEXT,
            maintenance_type VARCHAR(50) DEFAULT 'preventive',
            recurrence VARCHAR(20) NOT NULL,
            preferred_dow INTEGER,
            preferred_day INTEGER,
            months_ahead INTEGER DEFAULT 3,
            is_active BOOLEAN DEFAULT 1,
            created_at DATETIME
        )"""),
        ("maintenance_schedule.equipment_id", "ALTER TABLE maintenance_schedule ADD COLUMN equipment_id INTEGER"),
        ("maintenance_schedule.target_type", "ALTER TABLE maintenance_schedule ADD COLUMN target_type VARCHAR(20) DEFAULT 'machine'"),
        ("maintenance_schedule.target_name", "ALTER TABLE maintenance_schedule ADD COLUMN target_name VARCHAR(200)"),
        ("warehouse_item.description", "ALTER TABLE warehouse_item ADD COLUMN description TEXT"),
        ("client.password_hash", "ALTER TABLE client ADD COLUMN password_hash VARCHAR(200)"),
        ("client.access_level", "ALTER TABLE client ADD COLUMN access_level VARCHAR(20) DEFAULT 'floor'"),
        ("client.is_active", "ALTER TABLE client ADD COLUMN is_active BOOLEAN DEFAULT 1"),
        ("client.last_login", "ALTER TABLE client ADD COLUMN last_login DATETIME"),
        ("client.username", "ALTER TABLE client ADD COLUMN username VARCHAR(80)"),
        ("gas_system_component.installed_at", "ALTER TABLE gas_system_component ADD COLUMN installed_at DATETIME"),
        ("equipment_repair", """CREATE TABLE IF NOT EXISTS equipment_repair (
            id INTEGER PRIMARY KEY,
            component_id INTEGER NOT NULL REFERENCES gas_system_component(id),
            fault_description TEXT NOT NULL,
            date_broken DATETIME NOT NULL,
            repair_company VARCHAR(200),
            repair_description TEXT,
            repair_cost FLOAT DEFAULT 0,
            date_sent DATETIME,
            date_repaired DATETIME,
            date_installed DATETIME,
            status VARCHAR(20) DEFAULT 'broken',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("cylinder_failure", """CREATE TABLE IF NOT EXISTS cylinder_failure (
            id INTEGER PRIMARY KEY,
            cylinder_id INTEGER REFERENCES gas_cylinder(id),
            cylinder_number VARCHAR(50) NOT NULL,
            gas_type VARCHAR(20),
            fault_description TEXT NOT NULL,
            date_broken DATETIME NOT NULL,
            remediation TEXT,
            status VARCHAR(20) DEFAULT 'open',
            date_resolved DATETIME,
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("cylinder_failure_photo", """CREATE TABLE IF NOT EXISTS cylinder_failure_photo (
            id INTEGER PRIMARY KEY,
            failure_id INTEGER NOT NULL REFERENCES cylinder_failure(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("cylinder_failure_video", """CREATE TABLE IF NOT EXISTS cylinder_failure_video (
            id INTEGER PRIMARY KEY,
            failure_id INTEGER NOT NULL REFERENCES cylinder_failure(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("warehouse_item.supplier_part_number", "ALTER TABLE warehouse_item ADD COLUMN supplier_part_number VARCHAR(100)"),
        ("warehouse_item.contractor_id", "ALTER TABLE warehouse_item ADD COLUMN contractor_id INTEGER REFERENCES contractor(id)"),
        ("warehouse_item.consumable_type", "ALTER TABLE warehouse_item ADD COLUMN consumable_type VARCHAR(50)"),
        ("warehouse_item.consumable_subtype", "ALTER TABLE warehouse_item ADD COLUMN consumable_subtype VARCHAR(100)"),
        ("warehouse_item.volume", "ALTER TABLE warehouse_item ADD COLUMN volume VARCHAR(50)"),
        ("warehouse_item.compatible_machines", "ALTER TABLE warehouse_item ADD COLUMN compatible_machines TEXT"),
        ("warehouse_item.replacement_interval", "ALTER TABLE warehouse_item ADD COLUMN replacement_interval VARCHAR(50)"),
        ("warehouse_item.last_replacement", "ALTER TABLE warehouse_item ADD COLUMN last_replacement DATE"),
        ("warehouse_item.next_replacement", "ALTER TABLE warehouse_item ADD COLUMN next_replacement DATE"),
        ("fault_report.contractor_id", "ALTER TABLE fault_report ADD COLUMN contractor_id INTEGER REFERENCES contractor(id)"),
        ("weekend_shift", "CREATE TABLE IF NOT EXISTS weekend_shift (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES user(id) NOT NULL, date DATE NOT NULL, shift_type VARCHAR(20) DEFAULT 'full', notes TEXT, created_by INTEGER REFERENCES user(id), created_at DATETIME)"),
        ("shift_definition", """CREATE TABLE IF NOT EXISTS shift_definition (
            id INTEGER PRIMARY KEY,
            code VARCHAR(20) NOT NULL UNIQUE,
            name VARCHAR(100) NOT NULL,
            start VARCHAR(5) NOT NULL,
            end VARCHAR(5) NOT NULL,
            break_minutes INTEGER DEFAULT 60,
            color VARCHAR(20) DEFAULT '#27ae60',
            sort_order INTEGER DEFAULT 100,
            is_builtin BOOLEAN DEFAULT 0,
            is_active BOOLEAN DEFAULT 1,
            created_at DATETIME
        )"""),
        ("work_schedule.rotation_w1", "ALTER TABLE work_schedule ADD COLUMN rotation_w1 VARCHAR(20) DEFAULT ''"),
        ("work_schedule.rotation_w2", "ALTER TABLE work_schedule ADD COLUMN rotation_w2 VARCHAR(20) DEFAULT ''"),
        ("fault_status_history", "CREATE TABLE IF NOT EXISTS fault_status_history (id INTEGER PRIMARY KEY, fault_id INTEGER REFERENCES fault_report(id) NOT NULL, old_status VARCHAR(20), new_status VARCHAR(20) NOT NULL, reason TEXT, changed_by INTEGER REFERENCES user(id), changed_at DATETIME)"),
        ("fault_report.pause_reason", "ALTER TABLE fault_report ADD COLUMN pause_reason VARCHAR(40)"),
        ("fault_report.pause_comment", "ALTER TABLE fault_report ADD COLUMN pause_comment TEXT"),
        ("fault_report.pause_started_at", "ALTER TABLE fault_report ADD COLUMN pause_started_at DATETIME"),
        ("fault_report.pause_until", "ALTER TABLE fault_report ADD COLUMN pause_until DATE"),
        ("user.work_hours_exempt", "ALTER TABLE user ADD COLUMN work_hours_exempt BOOLEAN DEFAULT 0"),
        ("user.preferred_language", "ALTER TABLE user ADD COLUMN preferred_language VARCHAR(5)"),
        ("gas_cylinder.side", "ALTER TABLE gas_cylinder ADD COLUMN side VARCHAR(10)"),
        ("gas_cylinder.refill_date", "ALTER TABLE gas_cylinder ADD COLUMN refill_date DATE"),
        ("fault_report.lead_technician_id", "ALTER TABLE fault_report ADD COLUMN lead_technician_id INTEGER REFERENCES user(id)"),
        ("fault_report.first_response_at", "ALTER TABLE fault_report ADD COLUMN first_response_at DATETIME"),
        ("user_reminder", """CREATE TABLE IF NOT EXISTS user_reminder (
            id INTEGER PRIMARY KEY,
            created_by INTEGER NOT NULL REFERENCES user(id),
            title VARCHAR(200) NOT NULL,
            body TEXT,
            due_at DATETIME,
            is_done BOOLEAN DEFAULT 0,
            created_at DATETIME
        )"""),
        ("user_reminder_target", """CREATE TABLE IF NOT EXISTS user_reminder_target (
            reminder_id INTEGER NOT NULL REFERENCES user_reminder(id),
            user_id INTEGER NOT NULL REFERENCES user(id),
            PRIMARY KEY (reminder_id, user_id)
        )"""),
        ("machine_password", """CREATE TABLE IF NOT EXISTS machine_password (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER REFERENCES machine(id),
            title VARCHAR(200) NOT NULL,
            login VARCHAR(100),
            password VARCHAR(200) NOT NULL,
            kind VARCHAR(50) DEFAULT 'other',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("floor_map_line", """CREATE TABLE IF NOT EXISTS floor_map_line (
            id INTEGER PRIMARY KEY,
            name VARCHAR(120),
            description TEXT,
            color VARCHAR(20),
            width INTEGER DEFAULT 3,
            points_json TEXT,
            label_x REAL,
            label_y REAL,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("floor_map_line.width", "ALTER TABLE floor_map_line ADD COLUMN width INTEGER DEFAULT 3"),
        ("floor_map_line.description", "ALTER TABLE floor_map_line ADD COLUMN description TEXT DEFAULT ''"),
        ("floor_map_line.label_x", "ALTER TABLE floor_map_line ADD COLUMN label_x REAL"),
        ("floor_map_line.label_y", "ALTER TABLE floor_map_line ADD COLUMN label_y REAL"),
        ("maintenance_plan.window_days", "ALTER TABLE maintenance_plan ADD COLUMN window_days INTEGER DEFAULT 4"),
        ("maintenance_plan.equipment_id", "ALTER TABLE maintenance_plan ADD COLUMN equipment_id INTEGER"),
        ("work_event", """CREATE TABLE IF NOT EXISTS work_event (
            id INTEGER PRIMARY KEY,
            title VARCHAR(200) NOT NULL,
            description TEXT,
            event_kind VARCHAR(30) DEFAULT 'work',
            date_start DATE NOT NULL,
            date_end DATE,
            recurrence VARCHAR(20) DEFAULT 'none',
            all_day BOOLEAN DEFAULT 1,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("work_event.recurrence", "ALTER TABLE work_event ADD COLUMN recurrence VARCHAR(20) DEFAULT 'none'"),
        ("work_event.priority", "ALTER TABLE work_event ADD COLUMN priority VARCHAR(20) DEFAULT 'normal'"),
        ("work_event.color", "ALTER TABLE work_event ADD COLUMN color VARCHAR(20) DEFAULT ''"),
        ("gas_quality_check", """CREATE TABLE IF NOT EXISTS gas_quality_check (
            id INTEGER PRIMARY KEY,
            check_date DATE NOT NULL,
            check_time DATETIME NOT NULL,
            sampled_by_id INTEGER REFERENCES user(id),
            o2_percent NUMERIC(5,2),
            co2_percent NUMERIC(5,2),
            photo VARCHAR(300),
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("technical_work_order.approved_by", "ALTER TABLE technical_work_order ADD COLUMN approved_by INTEGER REFERENCES user(id)"),
        ("technical_work_order.approved_at", "ALTER TABLE technical_work_order ADD COLUMN approved_at DATETIME"),
        ("technical_work_order.approval_comment", "ALTER TABLE technical_work_order ADD COLUMN approval_comment TEXT"),
        ("push_subscription", """CREATE TABLE IF NOT EXISTS push_subscription (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES user(id),
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            user_agent VARCHAR(300),
            created_at DATETIME,
            last_used_at DATETIME
        )"""),
        ("fault_work_session", """CREATE TABLE IF NOT EXISTS fault_work_session (
            id INTEGER PRIMARY KEY,
            fault_id INTEGER NOT NULL REFERENCES fault_report(id),
            user_id INTEGER NOT NULL REFERENCES user(id),
            started_at DATETIME NOT NULL,
            ended_at DATETIME,
            duration_minutes REAL DEFAULT 0,
            notes TEXT
        )"""),
        ("tool_wear.cycle_days", "ALTER TABLE tool_wear ADD COLUMN cycle_days INTEGER DEFAULT 14"),
        ("monthly_archive", """CREATE TABLE IF NOT EXISTS monthly_archive (
            id INTEGER PRIMARY KEY,
            archive_month VARCHAR(7) NOT NULL,
            section VARCHAR(50) NOT NULL,
            data_json TEXT NOT NULL,
            created_at DATETIME,
            created_by INTEGER REFERENCES user(id)
        )"""),
        ("plan_workers", """CREATE TABLE IF NOT EXISTS plan_workers (
            plan_id INTEGER NOT NULL REFERENCES maintenance_plan(id),
            worker_id INTEGER NOT NULL REFERENCES worker(id),
            PRIMARY KEY (plan_id, worker_id)
        )"""),
        ("user_section_allow", """CREATE TABLE IF NOT EXISTS user_section_allow (
            user_id INTEGER NOT NULL REFERENCES user(id),
            section_id INTEGER NOT NULL REFERENCES factory_section(id),
            PRIMARY KEY (user_id, section_id)
        )"""),
        ("user_machine_deny", """CREATE TABLE IF NOT EXISTS user_machine_deny (
            user_id INTEGER NOT NULL REFERENCES user(id),
            machine_id INTEGER NOT NULL REFERENCES machine(id),
            PRIMARY KEY (user_id, machine_id)
        )"""),
        ("machine_to_checklist", """CREATE TABLE IF NOT EXISTS machine_to_checklist (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machine(id),
            period VARCHAR(20) NOT NULL,
            text VARCHAR(500) NOT NULL,
            sort_order INTEGER DEFAULT 0,
            is_active BOOLEAN DEFAULT 1
        )"""),
        ("saved_document", """CREATE TABLE IF NOT EXISTS saved_document (
            id INTEGER PRIMARY KEY,
            number VARCHAR(40) NOT NULL,
            doc_type VARCHAR(50) NOT NULL,
            module VARCHAR(50) NOT NULL,
            title VARCHAR(300),
            machine_id INTEGER REFERENCES machine(id),
            equipment_id INTEGER,
            content_html TEXT,
            pdf_file VARCHAR(300),
            file_path VARCHAR(300),
            archive_month VARCHAR(7),
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("two_checklist_item", """CREATE TABLE IF NOT EXISTS two_checklist_item (
            id INTEGER PRIMARY KEY,
            two_id INTEGER NOT NULL REFERENCES technical_work_order(id),
            text VARCHAR(500) NOT NULL,
            is_done BOOLEAN DEFAULT 0,
            done_at DATETIME,
            done_by INTEGER REFERENCES user(id),
            sort_order INTEGER DEFAULT 0
        )"""),
        ("two_signature", """CREATE TABLE IF NOT EXISTS two_signature (
            id INTEGER PRIMARY KEY,
            two_id INTEGER NOT NULL REFERENCES technical_work_order(id),
            signer_name VARCHAR(200) NOT NULL,
            signature_data TEXT NOT NULL,
            signed_at DATETIME
        )"""),
        ("client.internal_phone", "ALTER TABLE client ADD COLUMN internal_phone VARCHAR(50)"),
        ("client.work_phone", "ALTER TABLE client ADD COLUMN work_phone VARCHAR(50)"),
        ("user.phone", "ALTER TABLE user ADD COLUMN phone VARCHAR(50)"),
        ("two_assignment", """CREATE TABLE IF NOT EXISTS two_assignment (
            id INTEGER PRIMARY KEY,
            two_id INTEGER NOT NULL REFERENCES technical_work_order(id),
            section_id INTEGER REFERENCES factory_section(id),
            machine_id INTEGER REFERENCES machine(id),
            description TEXT,
            sort_order INTEGER DEFAULT 0
        )"""),
        ("two_checklist_item.assignment_id", "ALTER TABLE two_checklist_item ADD COLUMN assignment_id INTEGER REFERENCES two_assignment(id)"),
        ("user_activity_log", """CREATE TABLE IF NOT EXISTS user_activity_log (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES user(id),
            username VARCHAR(80),
            action VARCHAR(50) NOT NULL,
            page VARCHAR(200),
            method VARCHAR(10),
            entity_type VARCHAR(50),
            entity_id INTEGER,
            details TEXT,
            ip_address VARCHAR(50),
            user_agent VARCHAR(300),
            session_id VARCHAR(100),
            duration_ms INTEGER,
            status_code INTEGER,
            created_at DATETIME
        )"""),
        ("system_log", """CREATE TABLE IF NOT EXISTS system_log (
            id INTEGER PRIMARY KEY,
            level VARCHAR(10) NOT NULL,
            category VARCHAR(50),
            message TEXT NOT NULL,
            details TEXT,
            source VARCHAR(100),
            user_id INTEGER REFERENCES user(id),
            ip_address VARCHAR(50),
            created_at DATETIME
        )"""),
        ("mule_maintenance", """CREATE TABLE IF NOT EXISTS mule_maintenance (
            id INTEGER PRIMARY KEY,
            number VARCHAR(30) UNIQUE NOT NULL,
            mule_number VARCHAR(100) NOT NULL,
            mule_serial VARCHAR(100),
            machine_id INTEGER REFERENCES machine(id),
            date DATE NOT NULL,
            reason TEXT NOT NULL,
            next_date DATE,
            periodicity VARCHAR(50),
            status VARCHAR(20) DEFAULT 'completed',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("mule_maintenance_part", """CREATE TABLE IF NOT EXISTS mule_maintenance_part (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL REFERENCES mule_maintenance(id),
            part_name VARCHAR(200) NOT NULL,
            part_number VARCHAR(100),
            quantity FLOAT DEFAULT 1,
            unit VARCHAR(20) DEFAULT 'st',
            notes TEXT
        )"""),
        ("mule_part_order", """CREATE TABLE IF NOT EXISTS mule_part_order (
            id INTEGER PRIMARY KEY,
            order_number VARCHAR(30) UNIQUE NOT NULL,
            mule_number VARCHAR(100),
            part_name VARCHAR(200) NOT NULL,
            part_number VARCHAR(100),
            quantity FLOAT DEFAULT 1,
            unit VARCHAR(20) DEFAULT 'st',
            supplier VARCHAR(200),
            urgency VARCHAR(20) DEFAULT 'normal',
            status VARCHAR(20) DEFAULT 'pending',
            notes TEXT,
            ordered_by INTEGER REFERENCES user(id),
            ordered_at DATETIME,
            delivered_at DATETIME
        )"""),
        ("mule_component", """CREATE TABLE IF NOT EXISTS mule_component (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL REFERENCES mule_maintenance(id),
            component_type VARCHAR(50) NOT NULL,
            model VARCHAR(200),
            quantity FLOAT DEFAULT 1,
            knife_number VARCHAR(100),
            knife_size VARCHAR(50),
            cable_type VARCHAR(100),
            cable_length VARCHAR(50),
            gasket_length VARCHAR(50),
            spring_size VARCHAR(100),
            bolt_type VARCHAR(100),
            filter_type VARCHAR(100),
            oil_type VARCHAR(100),
            volume VARCHAR(50),
            replacement_date DATE,
            notes TEXT
        )"""),
        ("equipment_maintenance", """CREATE TABLE IF NOT EXISTS equipment_maintenance (
            id INTEGER PRIMARY KEY,
            number VARCHAR(30) UNIQUE NOT NULL,
            name VARCHAR(200) NOT NULL,
            serial VARCHAR(100),
            machine_id INTEGER REFERENCES machine(id),
            date DATE NOT NULL,
            reason TEXT NOT NULL,
            next_date DATE,
            periodicity VARCHAR(50),
            status VARCHAR(20) DEFAULT 'completed',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("equipment_mro_photo", """CREATE TABLE IF NOT EXISTS equipment_mro_photo (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_maintenance(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("equipment_maintenance.work_done", "ALTER TABLE equipment_maintenance ADD COLUMN work_done TEXT"),
        ("equipment_mro_document", """CREATE TABLE IF NOT EXISTS equipment_mro_document (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_maintenance(id),
            filename VARCHAR(300) NOT NULL,
            original_name VARCHAR(300),
            doc_type VARCHAR(20) DEFAULT 'document',
            description VARCHAR(300),
            uploaded_by INTEGER REFERENCES "user"(id),
            uploaded_at DATETIME
        )"""),
        ("equipment_part", """CREATE TABLE IF NOT EXISTS equipment_part (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_maintenance(id),
            name VARCHAR(200) NOT NULL,
            number VARCHAR(100),
            quantity FLOAT DEFAULT 1,
            notes TEXT
        )"""),
        ("equipment_component", """CREATE TABLE IF NOT EXISTS equipment_component (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_maintenance(id),
            component_type VARCHAR(50) NOT NULL,
            model VARCHAR(200),
            size VARCHAR(100),
            length VARCHAR(50),
            quantity FLOAT DEFAULT 1,
            notes TEXT
        )"""),
        ("equipment_part_order", """CREATE TABLE IF NOT EXISTS equipment_part_order (
            id INTEGER PRIMARY KEY,
            order_number VARCHAR(30) UNIQUE NOT NULL,
            equipment_name VARCHAR(200),
            part_name VARCHAR(200) NOT NULL,
            part_number VARCHAR(100),
            quantity FLOAT DEFAULT 1,
            supplier VARCHAR(200),
            urgency VARCHAR(20) DEFAULT 'normal',
            status VARCHAR(20) DEFAULT 'pending',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME,
            delivered_at DATETIME
        )"""),
        ("warehouse_item.serial_number", "ALTER TABLE warehouse_item ADD COLUMN serial_number VARCHAR(100)"),
        ("warehouse_item.expiry_date", "ALTER TABLE warehouse_item ADD COLUMN expiry_date DATE"),
        ("warehouse_item.barcode", "ALTER TABLE warehouse_item ADD COLUMN barcode VARCHAR(100)"),
        ("warehouse_movement.user_id", "ALTER TABLE warehouse_movement ADD COLUMN user_id INTEGER REFERENCES user(id)"),
        ("warehouse_reservation", """CREATE TABLE IF NOT EXISTS warehouse_reservation (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES warehouse_item(id),
            quantity FLOAT NOT NULL,
            reserved_for VARCHAR(200),
            reserved_by INTEGER REFERENCES user(id),
            reserved_at DATETIME,
            expires_at DATETIME,
            notes TEXT
        )"""),
        ("supplier_price", """CREATE TABLE IF NOT EXISTS supplier_price (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES warehouse_item(id),
            supplier_name VARCHAR(200) NOT NULL,
            price DECIMAL(10,2) NOT NULL,
            delivery_days INTEGER,
            min_order FLOAT,
            notes TEXT,
            updated_at DATETIME
        )"""),
        ("equipment_part.warehouse_item_id", "ALTER TABLE equipment_part ADD COLUMN warehouse_item_id INTEGER REFERENCES warehouse_item(id)"),
        ("mule_device", """CREATE TABLE IF NOT EXISTS mule_device (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            model_name VARCHAR(200),
            serial_number VARCHAR(100) UNIQUE,
            machine_id INTEGER REFERENCES machine(id),
            created_at DATETIME
        )"""),
        ("equipment_maintenance.device_id", "ALTER TABLE equipment_maintenance ADD COLUMN device_id INTEGER REFERENCES mule_device(id)"),
        ("plan_purchase", """CREATE TABLE IF NOT EXISTS plan_purchase (
            id INTEGER PRIMARY KEY,
            article_code VARCHAR(50),
            article_name VARCHAR(300) NOT NULL,
            qty FLOAT DEFAULT 0,
            unit VARCHAR(20) DEFAULT 'kg',
            contractor_id INTEGER REFERENCES contractor(id),
            planned_date DATE NOT NULL,
            status VARCHAR(20) DEFAULT 'planned',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("plan_production", """CREATE TABLE IF NOT EXISTS plan_production (
            id INTEGER PRIMARY KEY,
            article_code VARCHAR(50),
            article_name VARCHAR(300) NOT NULL,
            qty FLOAT DEFAULT 0,
            unit VARCHAR(20) DEFAULT 'kg',
            machine_id INTEGER REFERENCES machine(id),
            machine_name VARCHAR(200),
            work_order VARCHAR(50),
            lot VARCHAR(50),
            priority INTEGER DEFAULT 0,
            hours FLOAT,
            shift VARCHAR(10),
            prod_date DATE NOT NULL,
            status VARCHAR(20) DEFAULT 'planned',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("plan_production.hours", "ALTER TABLE plan_production ADD COLUMN hours FLOAT"),
        ("plan_production.shift", "ALTER TABLE plan_production ADD COLUMN shift VARCHAR(10)"),
        ("plan_shipment", """CREATE TABLE IF NOT EXISTS plan_shipment (
            id INTEGER PRIMARY KEY,
            article_code VARCHAR(50),
            article_name VARCHAR(300) NOT NULL,
            qty FLOAT DEFAULT 0,
            unit VARCHAR(20) DEFAULT 'st',
            client_name VARCHAR(200),
            transport VARCHAR(200),
            ship_date DATE NOT NULL,
            status VARCHAR(20) DEFAULT 'planned',
            notes TEXT,
            created_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("mule_device_part", """CREATE TABLE IF NOT EXISTS mule_device_part (
            id INTEGER PRIMARY KEY,
            device_id INTEGER NOT NULL REFERENCES mule_device(id),
            warehouse_item_id INTEGER REFERENCES warehouse_item(id),
            name VARCHAR(200) NOT NULL,
            number VARCHAR(100),
            unit VARCHAR(20) DEFAULT 'st',
            default_qty FLOAT DEFAULT 1,
            notes VARCHAR(300),
            created_at DATETIME
        )"""),
        ("maintenance_plan.responsible_user_id", "ALTER TABLE maintenance_plan ADD COLUMN responsible_user_id INTEGER REFERENCES user(id)"),
        ("maintenance_plan.recurrence", "ALTER TABLE maintenance_plan ADD COLUMN recurrence VARCHAR(20)"),
        ("machine_consumable", """CREATE TABLE IF NOT EXISTS machine_consumable (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machine(id),
            warehouse_item_id INTEGER NOT NULL REFERENCES warehouse_item(id),
            quantity_per_use FLOAT DEFAULT 1,
            notes TEXT,
            added_at DATETIME,
            UNIQUE(machine_id, warehouse_item_id)
        )"""),
        ("electrical_switch_log", """CREATE TABLE IF NOT EXISTS electrical_switch_log (
            id INTEGER PRIMARY KEY,
            cabinet_id INTEGER NOT NULL REFERENCES electrical_cabinet(id),
            from_breaker_id INTEGER REFERENCES circuit_breaker(id),
            to_breaker_id INTEGER REFERENCES circuit_breaker(id),
            reason TEXT NOT NULL,
            notes TEXT,
            performed_by INTEGER REFERENCES user(id),
            created_at DATETIME
        )"""),
        ("electrical_document", """CREATE TABLE IF NOT EXISTS electrical_document (
            id INTEGER PRIMARY KEY,
            cabinet_id INTEGER NOT NULL REFERENCES electrical_cabinet(id),
            doc_type VARCHAR(50) NOT NULL DEFAULT 'schematic',
            title VARCHAR(200) NOT NULL,
            filename VARCHAR(300) NOT NULL,
            uploaded_by INTEGER REFERENCES user(id),
            uploaded_at DATETIME
        )"""),
        ("power_outlet", """CREATE TABLE IF NOT EXISTS power_outlet (
            id INTEGER PRIMARY KEY,
            section_id INTEGER REFERENCES factory_section(id),
            voltage VARCHAR(10) NOT NULL DEFAULT '220',
            location VARCHAR(300),
            breaker_id INTEGER REFERENCES circuit_breaker(id),
            quantity INTEGER DEFAULT 1,
            status VARCHAR(20) DEFAULT 'ok',
            notes TEXT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("power_outlet_photo", """CREATE TABLE IF NOT EXISTS power_outlet_photo (
            id INTEGER PRIMARY KEY,
            outlet_id INTEGER NOT NULL REFERENCES power_outlet(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("air_connection_point", """CREATE TABLE IF NOT EXISTS air_connection_point (
            id INTEGER PRIMARY KEY,
            number INTEGER NOT NULL,
            name VARCHAR(200) NOT NULL,
            point_type VARCHAR(30) DEFAULT 'connection',
            location VARCHAR(300),
            section_id INTEGER REFERENCES factory_section(id),
            status VARCHAR(20) DEFAULT 'ok',
            notes TEXT,
            map_x FLOAT,
            map_y FLOAT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("air_connection_photo", """CREATE TABLE IF NOT EXISTS air_connection_photo (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES air_connection_point(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("air_line", """CREATE TABLE IF NOT EXISTS air_line (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            section_id INTEGER REFERENCES factory_section(id),
            from_point_id INTEGER REFERENCES air_connection_point(id),
            to_point_id INTEGER REFERENCES air_connection_point(id),
            length_m FLOAT,
            diameter_mm FLOAT,
            material VARCHAR(50) DEFAULT 'steel',
            status VARCHAR(20) DEFAULT 'ok',
            color VARCHAR(20),
            notes TEXT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("air_line_vertex", """CREATE TABLE IF NOT EXISTS air_line_vertex (
            id INTEGER PRIMARY KEY,
            line_id INTEGER NOT NULL REFERENCES air_line(id),
            seq INTEGER NOT NULL DEFAULT 0,
            map_x FLOAT NOT NULL,
            map_y FLOAT NOT NULL
        )"""),
        ("water_connection_point", """CREATE TABLE IF NOT EXISTS water_connection_point (
            id INTEGER PRIMARY KEY,
            number INTEGER NOT NULL,
            name VARCHAR(200) NOT NULL,
            point_type VARCHAR(30) DEFAULT 'connection',
            location VARCHAR(300),
            section_id INTEGER REFERENCES factory_section(id),
            status VARCHAR(20) DEFAULT 'ok',
            notes TEXT,
            map_x FLOAT,
            map_y FLOAT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("water_connection_photo", """CREATE TABLE IF NOT EXISTS water_connection_photo (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES water_connection_point(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("water_line", """CREATE TABLE IF NOT EXISTS water_line (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            section_id INTEGER REFERENCES factory_section(id),
            from_point_id INTEGER REFERENCES water_connection_point(id),
            to_point_id INTEGER REFERENCES water_connection_point(id),
            length_m FLOAT,
            diameter_mm FLOAT,
            material VARCHAR(50) DEFAULT 'steel',
            status VARCHAR(20) DEFAULT 'ok',
            color VARCHAR(20),
            notes TEXT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("water_line_vertex", """CREATE TABLE IF NOT EXISTS water_line_vertex (
            id INTEGER PRIMARY KEY,
            line_id INTEGER NOT NULL REFERENCES water_line(id),
            seq INTEGER NOT NULL DEFAULT 0,
            map_x FLOAT NOT NULL,
            map_y FLOAT NOT NULL
        )"""),
        ("moeskroen_zone", """CREATE TABLE IF NOT EXISTS moeskroen_zone (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            description TEXT,
            zone_type VARCHAR(50) DEFAULT 'production',
            color VARCHAR(20) DEFAULT '#3498db',
            floor_x FLOAT DEFAULT 10,
            floor_y FLOAT DEFAULT 10,
            width FLOAT DEFAULT 20,
            height FLOAT DEFAULT 15,
            notes TEXT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("moeskroen_marker", """CREATE TABLE IF NOT EXISTS moeskroen_marker (
            id INTEGER PRIMARY KEY,
            number INTEGER NOT NULL,
            name VARCHAR(200) NOT NULL,
            kind VARCHAR(50) DEFAULT 'other',
            location VARCHAR(300),
            status VARCHAR(20) DEFAULT 'ok',
            color VARCHAR(20) DEFAULT '#e67e22',
            notes TEXT,
            map_x FLOAT,
            map_y FLOAT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("moeskroen_marker_photo", """CREATE TABLE IF NOT EXISTS moeskroen_marker_photo (
            id INTEGER PRIMARY KEY,
            marker_id INTEGER NOT NULL REFERENCES moeskroen_marker(id),
            filename VARCHAR(300) NOT NULL,
            description VARCHAR(300),
            uploaded_at DATETIME
        )"""),
        ("moeskroen_line", """CREATE TABLE IF NOT EXISTS moeskroen_line (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            kind VARCHAR(50) DEFAULT 'route',
            color VARCHAR(20) DEFAULT '#8e44ad',
            width_px FLOAT DEFAULT 2.5,
            notes TEXT,
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("moeskroen_line_vertex", """CREATE TABLE IF NOT EXISTS moeskroen_line_vertex (
            id INTEGER PRIMARY KEY,
            line_id INTEGER NOT NULL REFERENCES moeskroen_line(id),
            seq INTEGER NOT NULL DEFAULT 0,
            map_x FLOAT NOT NULL,
            map_y FLOAT NOT NULL
        )"""),
        ("machine.dim_length_mm", "ALTER TABLE machine ADD COLUMN dim_length_mm FLOAT"),
        ("machine.dim_width_mm", "ALTER TABLE machine ADD COLUMN dim_width_mm FLOAT"),
        ("machine.dim_height_mm", "ALTER TABLE machine ADD COLUMN dim_height_mm FLOAT"),
        ("machine.power_voltage", "ALTER TABLE machine ADD COLUMN power_voltage VARCHAR(20)"),
        ("machine.power_kw", "ALTER TABLE machine ADD COLUMN power_kw FLOAT"),
        ("machine.air_usage_m3h", "ALTER TABLE machine ADD COLUMN air_usage_m3h FLOAT"),
        ("machine.water_usage_lmin", "ALTER TABLE machine ADD COLUMN water_usage_lmin FLOAT"),
        ("machine.gas_usage_m3h", "ALTER TABLE machine ADD COLUMN gas_usage_m3h FLOAT"),
        ("machine.gas_natural", "ALTER TABLE machine ADD COLUMN gas_natural BOOLEAN DEFAULT 0"),
        ("machine.gas_nitrogen", "ALTER TABLE machine ADD COLUMN gas_nitrogen BOOLEAN DEFAULT 0"),
        ("machine.gas_co2", "ALTER TABLE machine ADD COLUMN gas_co2 BOOLEAN DEFAULT 0"),
        ("machine.nitrogen_usage_m3h", "ALTER TABLE machine ADD COLUMN nitrogen_usage_m3h FLOAT"),
        ("machine.co2_usage_m3h", "ALTER TABLE machine ADD COLUMN co2_usage_m3h FLOAT"),
        ("offline_mutation", """CREATE TABLE IF NOT EXISTS offline_mutation (
            id INTEGER PRIMARY KEY,
            client_id VARCHAR(64) NOT NULL UNIQUE,
            user_id INTEGER REFERENCES user(id),
            path VARCHAR(300) NOT NULL,
            method VARCHAR(10) DEFAULT 'POST',
            temp_number VARCHAR(50),
            title VARCHAR(200),
            status VARCHAR(20) DEFAULT 'done',
            result_json TEXT,
            created_at DATETIME,
            completed_at DATETIME
        )"""),
        ("machine_consumable.last_issued_at", "ALTER TABLE machine_consumable ADD COLUMN last_issued_at DATETIME"),
        ("fault_report.equipment_id", "ALTER TABLE fault_report ADD COLUMN equipment_id INTEGER REFERENCES equipment(id)"),
        ("user.password_plain", "ALTER TABLE user ADD COLUMN password_plain VARCHAR(200)"),
    ("time_entry.user_date_unique", "CREATE UNIQUE INDEX IF NOT EXISTS time_entry_user_date_unique ON time_entry (user_id, date)"),
    ("time_break", """CREATE TABLE IF NOT EXISTS time_break (
        id INTEGER PRIMARY KEY,
        time_entry_id INTEGER NOT NULL REFERENCES time_entry(id),
        seq INTEGER DEFAULT 1,
        start_at DATETIME NOT NULL,
        end_at DATETIME,
        notes VARCHAR(200),
        created_at DATETIME
    )"""),
        ("user.login_count", "ALTER TABLE user ADD COLUMN login_count INTEGER DEFAULT 0"),
        ("user.force_change_password", "ALTER TABLE user ADD COLUMN force_change_password BOOLEAN DEFAULT 0"),
        ("circuit_breaker.schematic_label", "ALTER TABLE circuit_breaker ADD COLUMN schematic_label VARCHAR(20)"),
        ("circuit_breaker.schematic_x", "ALTER TABLE circuit_breaker ADD COLUMN schematic_x FLOAT"),
        ("circuit_breaker.schematic_y", "ALTER TABLE circuit_breaker ADD COLUMN schematic_y FLOAT"),
        ("client.login_count", "ALTER TABLE client ADD COLUMN login_count INTEGER DEFAULT 0"),
        ("client.force_change_password", "ALTER TABLE client ADD COLUMN force_change_password BOOLEAN DEFAULT 0"),
        ("worker.hire_date", "ALTER TABLE worker ADD COLUMN hire_date DATE"),
        ("worker.fire_date", "ALTER TABLE worker ADD COLUMN fire_date DATE"),
        ("worker.sick_paid", "ALTER TABLE worker ADD COLUMN sick_paid BOOLEAN DEFAULT 1"),
        ("worker.vacation_paid", "ALTER TABLE worker ADD COLUMN vacation_paid BOOLEAN DEFAULT 1"),
        ("gas_cylinder.barcode", "ALTER TABLE gas_cylinder ADD COLUMN barcode VARCHAR(100)"),
        ("machine_part.next_replacement", "ALTER TABLE machine_part ADD COLUMN next_replacement DATE"),
        ("machine_part.next_maintenance", "ALTER TABLE machine_part ADD COLUMN next_maintenance DATE"),
        ("machine_part.last_replaced", "ALTER TABLE machine_part ADD COLUMN last_replaced DATE"),
        ("machine_part.replacement_interval_days", "ALTER TABLE machine_part ADD COLUMN replacement_interval_days INTEGER"),
        ("machine_part.maintenance_interval_days", "ALTER TABLE machine_part ADD COLUMN maintenance_interval_days INTEGER"),
        ("warehouse_item.expiry_date", "ALTER TABLE warehouse_item ADD COLUMN expiry_date DATE"),
        ("warehouse_item.barcode", "ALTER TABLE warehouse_item ADD COLUMN barcode VARCHAR(100)"),
        ("warehouse_item.serial_number", "ALTER TABLE warehouse_item ADD COLUMN serial_number VARCHAR(100)"),
        ("air_connection_point.point_type", "ALTER TABLE air_connection_point ADD COLUMN point_type VARCHAR(30) DEFAULT 'connection'"),
        ("water_connection_point.point_type", "ALTER TABLE water_connection_point ADD COLUMN point_type VARCHAR(30) DEFAULT 'connection'"),
        ("warehouse_reservation", """CREATE TABLE IF NOT EXISTS warehouse_reservation (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES warehouse_item(id),
            quantity FLOAT NOT NULL,
            reserved_by INTEGER REFERENCES user(id),
            reason TEXT,
            created_at DATETIME,
            expires_at DATETIME
        )"""),
        ("supplier_price", """CREATE TABLE IF NOT EXISTS supplier_price (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES warehouse_item(id),
            contractor_id INTEGER REFERENCES contractor(id),
            price NUMERIC(10,2),
            delivery_days INTEGER,
            min_order FLOAT,
            last_checked DATETIME,
            notes TEXT
        )"""),
        ("chat_room", """CREATE TABLE IF NOT EXISTS chat_room (
            id INTEGER PRIMARY KEY,
            name VARCHAR(200),
            is_group BOOLEAN DEFAULT 0,
            created_by INTEGER NOT NULL REFERENCES user(id),
            created_at DATETIME,
            updated_at DATETIME
        )"""),
        ("chat_participant", """CREATE TABLE IF NOT EXISTS chat_participant (
            id INTEGER PRIMARY KEY,
            room_id INTEGER NOT NULL REFERENCES chat_room(id),
            user_id INTEGER NOT NULL REFERENCES user(id),
            joined_at DATETIME,
            last_read_at DATETIME,
            UNIQUE(room_id, user_id)
        )"""),
        ("chat_message", """CREATE TABLE IF NOT EXISTS chat_message (
            id INTEGER PRIMARY KEY,
            room_id INTEGER NOT NULL REFERENCES chat_room(id),
            sender_id INTEGER NOT NULL REFERENCES user(id),
            body TEXT NOT NULL,
            created_at DATETIME,
            status_json TEXT DEFAULT '{}'
        )"""),
        # Old chat_message schema (chat_id/message) → new (room_id/body)
        ("chat_message.room_id", "ALTER TABLE chat_message ADD COLUMN room_id INTEGER"),
        ("chat_message.body", "ALTER TABLE chat_message ADD COLUMN body TEXT"),
        ("chat_message.status_json", "ALTER TABLE chat_message ADD COLUMN status_json TEXT DEFAULT '{}'"),
        ("record_lock", """CREATE TABLE IF NOT EXISTS record_lock (
            id INTEGER PRIMARY KEY,
            record_type VARCHAR(50) NOT NULL,
            record_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL REFERENCES user(id),
            user_name VARCHAR(100),
            locked_at DATETIME,
            expires_at DATETIME NOT NULL
        )"""),
        ("equipment.floor_x", "ALTER TABLE equipment ADD COLUMN floor_x FLOAT"),
        ("equipment.floor_y", "ALTER TABLE equipment ADD COLUMN floor_y FLOAT"),
    ]

    def _col_notnull(table, column):
        """True when table exists and column is NOT NULL."""
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,)
        )
        if not cur.fetchone():
            return False
        cur.execute(f"PRAGMA table_info({table})")
        for r in cur.fetchall():
            if r[1] == column:
                return bool(r[3])  # notnull flag
        return False

    # Fix cylinder_log.cylinder_id to be nullable (SQLite needs table rebuild)
    if _col_notnull('cylinder_log', 'cylinder_id'):
        try:
            cur.execute("ALTER TABLE cylinder_log RENAME TO cylinder_log_old")
            cur.execute("""CREATE TABLE cylinder_log (
                id INTEGER PRIMARY KEY,
                cylinder_id INTEGER REFERENCES gas_cylinder(id),
                action VARCHAR(30) NOT NULL,
                old_cylinder_number VARCHAR(50),
                new_cylinder_number VARCHAR(50),
                performed_by INTEGER REFERENCES user(id),
                date DATETIME,
                notes TEXT
            )""")
            cur.execute("INSERT INTO cylinder_log SELECT * FROM cylinder_log_old")
            cur.execute("DROP TABLE cylinder_log_old")
            conn.commit()
            report['rebuilds'] += 1
            _schema_log("rebuilt cylinder_log (cylinder_id nullable)")
        except Exception as e:
            report['errors'].append(f"cylinder_log rebuild: {e}")
            _schema_err(f"cylinder_log rebuild: {e}")

    # Fix fault_report.machine_id to be nullable (for equipment-only faults)
    if _col_notnull('fault_report', 'machine_id'):
        try:
            cur.execute("ALTER TABLE fault_report RENAME TO fault_report_old")
            cur.execute("""CREATE TABLE fault_report (
                id INTEGER PRIMARY KEY,
                title VARCHAR(200) NOT NULL,
                description TEXT NOT NULL,
                priority VARCHAR(20),
                status VARCHAR(20),
                machine_id INTEGER REFERENCES machine(id),
                reporter_id INTEGER NOT NULL REFERENCES user(id),
                technician_id INTEGER REFERENCES user(id),
                created_at DATETIME,
                accepted_at DATETIME,
                resolved_at DATETIME,
                contractor_id INTEGER REFERENCES contractor(id),
                equipment_id INTEGER REFERENCES equipment(id)
            )""")
            cur.execute("INSERT INTO fault_report SELECT * FROM fault_report_old")
            cur.execute("DROP TABLE fault_report_old")
            conn.commit()
            report['rebuilds'] += 1
            _schema_log("rebuilt fault_report (machine_id nullable)")
        except Exception as e:
            report['errors'].append(f"fault_report rebuild: {e}")
            _schema_err(f"fault_report rebuild: {e}")

    # Fix maintenance_schedule: make machine_id nullable
    if _col_notnull('maintenance_schedule', 'machine_id'):
        try:
            cur.execute("ALTER TABLE maintenance_schedule RENAME TO maintenance_schedule_old")
            cur.execute("""CREATE TABLE maintenance_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                machine_id INTEGER,
                equipment_id INTEGER,
                target_type VARCHAR(20) DEFAULT 'machine',
                target_name VARCHAR(200),
                title VARCHAR(200) NOT NULL,
                description TEXT,
                maintenance_type VARCHAR(50) DEFAULT 'preventive',
                recurrence VARCHAR(20) NOT NULL,
                preferred_dow INTEGER,
                preferred_day INTEGER,
                months_ahead INTEGER DEFAULT 3,
                is_active BOOLEAN DEFAULT 1,
                created_at DATETIME
            )""")
            cur.execute("INSERT INTO maintenance_schedule SELECT * FROM maintenance_schedule_old")
            cur.execute("DROP TABLE maintenance_schedule_old")
            conn.commit()
            report['rebuilds'] += 1
            _schema_log("rebuilt maintenance_schedule (machine_id nullable)")
        except Exception as e:
            report['errors'].append(f"maintenance_schedule rebuild: {e}")
            _schema_err(f"maintenance_schedule rebuild: {e}")

    # Fix purchase_request.machine_id to be nullable (for equipment-only / general faults & auto-reorder)
    if _col_notnull('purchase_request', 'machine_id'):
        try:
            _rebuild_purchase_request_with_cursor(cur)
            conn.commit()
            report['rebuilds'] += 1
            _schema_log("rebuilt purchase_request (machine_id nullable)")
        except Exception as e:
            report['errors'].append(f"purchase_request rebuild: {e}")
            _schema_err(f"purchase_request rebuild: {e}")

    # Declared CREATE TABLE / ALTER COLUMN (idempotent)
    for col_name, sql in migrations:
        try:
            if 'CREATE TABLE' in sql:
                table_name = sql.split('IF NOT EXISTS ')[1].split(' ')[0]
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,)
                )
                if not cur.fetchone():
                    cur.execute(sql)
                    report['tables_created'] += 1
                    _schema_log(f"created table {table_name}")
            elif 'CREATE UNIQUE INDEX' in sql or 'CREATE INDEX' in sql:
                cur.execute(sql)
                _schema_log(f"ensured index {col_name}")
            elif 'ALTER TABLE' in sql:
                table = sql.split('ALTER TABLE ')[1].split(' ADD COLUMN')[0]
                col = sql.split('ADD COLUMN ')[1].split(' ')[0]
                cur.execute(f"PRAGMA table_info({table})")
                cols = [c[1] for c in cur.fetchall()]
                if col not in cols:
                    cur.execute(sql)
                    report['columns_added'] += 1
                    _schema_log(f"added column {table}.{col}")
        except Exception as e:
            report['errors'].append(f"{col_name}: {e}")
            _schema_err(f"{col_name}: {e}")

    # Model-driven columns (source of truth — catches legacy tables like old chat_message)
    changed, errs = _ensure_model_columns(cur)
    report['columns_added'] += len(changed)
    report['errors'].extend(errs)
    for name in changed:
        _schema_log(f"added model column {name}")
    for err in errs:
        _schema_err(err)

    # Backfill new chat_message columns from legacy ones (chat_id/message)
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_message'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(chat_message)")
            chat_cols = [c[1] for c in cur.fetchall()]
            if 'room_id' in chat_cols and 'chat_id' in chat_cols:
                cur.execute("UPDATE chat_message SET room_id = chat_id WHERE room_id IS NULL AND chat_id IS NOT NULL")
                if cur.rowcount:
                    report['backfills'] += 1
                    _schema_log(f"backfilled chat_message.room_id x{cur.rowcount}")
            if 'body' in chat_cols and 'message' in chat_cols:
                cur.execute("UPDATE chat_message SET body = message WHERE body IS NULL AND message IS NOT NULL")
                if cur.rowcount:
                    report['backfills'] += 1
                    _schema_log(f"backfilled chat_message.body x{cur.rowcount}")
            if 'status_json' in chat_cols:
                cur.execute("UPDATE chat_message SET status_json = '{}' WHERE status_json IS NULL")
    except Exception as e:
        report['errors'].append(f"chat_message backfill: {e}")
        _schema_err(f"chat_message backfill: {e}")

    # Склады фабрики (правило владельца 2026-11-29): «Склад для Лукаса —
    # Magazijn CM и Inkomende frigo. Туда поступает продукция и лежат
    # приправы и всё остальное. Мой склад с запчастями ему не нужен совсем.»
    # Заводим их отдельно от склада техслужбы и помечаем kind='factory'.
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='warehouse_group'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(warehouse_group)")
            cols = [r[1] for r in cur.fetchall()]
            if 'kind' not in cols:
                cur.execute("ALTER TABLE warehouse_group ADD COLUMN kind VARCHAR(20) DEFAULT 'technical'")
                report['columns_added'] += 1
                _schema_log("warehouse_group.kind added")
            for gname, gdesc in (
                    ('Magazijn CM', 'Centraal magazijn van de fabriek — afgewerkte producten, kruiden en overige'),
                    ('Inkomende frigo', 'Inkomende koeling — aangekomen grondstoffen en verpakkingsmaterialen')):
                cur.execute("SELECT id, kind FROM warehouse_group WHERE name = ?", (gname,))
                row = cur.fetchone()
                if row is None:
                    cur.execute("INSERT INTO warehouse_group (name, description, kind) VALUES (?,?,?)",
                                (gname, gdesc, 'factory'))
                    report['backfills'] += 1
                    _schema_log("warehouse_group seeded: %s (factory)" % gname)
                elif (row[1] or '') != 'factory':
                    cur.execute("UPDATE warehouse_group SET kind='factory' WHERE id=?", (row[0],))
                    report['backfills'] += 1
                    _schema_log("warehouse_group %s -> kind=factory" % gname)
            # всё, что не помечено как factory — склад техслужбы
            cur.execute("UPDATE warehouse_group SET kind='technical' "
                        "WHERE kind IS NULL OR kind = ''")
    except Exception as e:
        report['errors'].append(f"factory warehouse seed: {e}")
        _schema_err(f"factory warehouse seed: {e}")

    # Стартовые типы упаковки (правило владельца 2026-11-28: ручная фасовка
    # идёт в несколько типов — пластик, алюминий и др.). Справочник расширяемый.
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='packaging_type'")
        if cur.fetchone():
            cur.execute("SELECT COUNT(*) FROM packaging_type")
            if (cur.fetchone()[0] or 0) == 0:
                for code, name in (('plastic', 'Plastic'), ('aluminium', 'Aluminium')):
                    cur.execute(
                        "INSERT INTO packaging_type (code, name, is_active) VALUES (?,?,1)",
                        (code, name))
                report['backfills'] += 1
                _schema_log("seeded packaging_type: plastic, aluminium")
    except Exception as e:
        report['errors'].append(f"packaging_type seed: {e}")
        _schema_err(f"packaging_type seed: {e}")

    # Fix empty datetime strings that cause ValueError on read
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        datetime_fixes = {
            'maintenance_schedule': ['created_at'],
            'maintenance_plan': ['created_at'],
            'maintenance_record': ['created_at', 'date_performed', 'next_maintenance'],
        }
        for table, cols in datetime_fixes.items():
            if table in tables:
                for col in cols:
                    try:
                        cur.execute(f"UPDATE [{table}] SET [{col}] = NULL WHERE [{col}] = '' OR [{col}] = 'None'")
                        if cur.rowcount > 0:
                            report['backfills'] += 1
                            _schema_log(f"fixed {cur.rowcount} empty {col} in {table}")
                    except Exception as e:
                        report['errors'].append(f"datetime fix {table}.{col}: {e}")
                        _schema_err(f"datetime fix {table}.{col}: {e}")
    except Exception as e:
        report['errors'].append(f"datetime fixes: {e}")
        _schema_err(f"datetime fixes: {e}")

    try:
        conn.commit()
    except Exception as e:
        report['errors'].append(f"commit: {e}")
        _schema_err(f"commit: {e}")
    conn.close()

    if report['errors']:
        _schema_err(f"finished with {len(report['errors'])} error(s): {report}")
    else:
        _schema_log(f"ok tables+{report['tables_created']} cols+{report['columns_added']} "
                    f"rebuilds={report['rebuilds']} backfills={report['backfills']}")
    return report


def run_migrations():
    """Schema reconciliation — always runs (idempotent). See ensure_schema()."""
    return ensure_schema()


def run_data_migrations():
    """Data migrations via SQLAlchemy ORM — works on both SQLite and PostgreSQL."""
    if _migrations_already_applied():
        return
    try:
        from models import (db, ResponsibleGroup, GroupPermission, User, UserSectionAccess,
                            Verantwoordelijke, Machine, Equipment, WarehouseGroup,
                            fault_technicians, user_machine, FaultReport,
                            Notification, Message, AuditLog, SystemLog,
                            UserActivityLog, WorkReport, PurchaseRequest,
                            TimeEntry, Vacation, WorkSchedule, WeekendShift,
                            CylinderLog, CylinderOrder)
        from sqlalchemy import text, func

        # ── 0b. Empty cylinders stay visible (user wants full info) ──
        try:
            from models import GasCylinder
            n_ret = GasCylinder.query.filter_by(status='returned').update(
                {'status': 'empty'},
                synchronize_session=False
            )
            if n_ret:
                safe_commit()
                print(f"Data migration: {n_ret} returned cylinders restored to empty (display)")
        except Exception as e:
            print(f"Data migration returned→empty skipped: {e}")

        # ── 0. Fix admin role (auto-repair from role-switcher corruption) ──
        admin_user = User.query.filter_by(username='admin').first()
        if admin_user and admin_user.role != 'admin':
            print(f"Data migration: FIXING admin role from '{admin_user.role}' to 'admin'")
            admin_user.role = 'admin'
            safe_commit()

        # ── 1. Ensure 4 standard groups exist ───────────────────────────
        groups_spec = [
            ('Administrator', 'admin'),
            ('Director',      'director'),
            ('Technician',    'technician'),
            ('User',          'user'),
        ]
        for name, level in groups_spec:
            g = ResponsibleGroup.query.filter_by(name=name).first()
            if not g:
                g = ResponsibleGroup(name=name, access_level=level)
                db.session.add(g)
                db.session.flush()
                print(f"Data migration: created group '{name}'")
        safe_commit()

        # ── 1b. Logistiek - Oktopus group ────────────────────────────
        logistiek = ResponsibleGroup.query.filter_by(name='Logistiek - Oktopus').first()
        if not logistiek:
            logistiek = ResponsibleGroup(name='Logistiek - Oktopus', access_level='technician',
                                         description='Logistics team for Oktopus spare parts')
            db.session.add(logistiek)
            db.session.flush()
            print("Data migration: created group 'Logistiek - Oktopus'")
        safe_commit()

        # Move Pablo and Paulina to Logistiek group + set login credentials
        # Passwords come from env (LOGISTIEK_PABLO_PW / LOGISTIEK_PAULINA_PW).
        # Never hardcode credentials in source.
        import os as _os
        logistiek_creds = {
            'Pablo':   ('pablo',   _os.environ.get('LOGISTIEK_PABLO_PW', '')),
            'Paulina': ('paulina', _os.environ.get('LOGISTIEK_PAULINA_PW', '')),
        }
        for pname, (uname, pw) in logistiek_creds.items():
            p = Verantwoordelijke.query.filter_by(naam=pname).first()
            if p:
                changed = False
                if p.group_id != logistiek.id:
                    p.group_id = logistiek.id
                    changed = True
                if p.access_level != 'floor':
                    p.access_level = 'floor'
                    changed = True
                if p.username != uname:
                    p.username = uname
                    changed = True
                if changed:
                    if pw:
                        p.set_password(pw)
                    # Не ставим force_change_password — смена пароля только по желанию
                    safe_commit()
                    print(f"Data migration: configured {pname} login as '{uname}' in Logistiek group"
                          + (" (password set from env)" if pw else " (password must be set by admin)"))

        # Create WarehouseGroup for Oktopus
        oktopus_wh = WarehouseGroup.query.filter_by(name='Logistiek - Oktopus').first()
        if not oktopus_wh:
            oktopus_wh = WarehouseGroup(name='Logistiek - Oktopus', description='Oktopus spare parts inventory')
            db.session.add(oktopus_wh)
            safe_commit()
            print("Data migration: created warehouse group 'Logistiek - Oktopus'")

        # Logistiek group permissions — full warehouse CRUD + notifications + purchase_requests
        logistiek_perms = {
            'warehouse': (True, True, True, False),
            'consumables': (True, True, True, False),
            'purchase_requests': (True, True, True, False),
            'notifications': (True, True, True, False),
            'messages': (True, True, True, False),
            'dashboard': (True, False, False, False),
            'machines': (True, False, False, False),
            'equipment': (True, False, False, False),
            'faults': (True, True, False, False),
            'reports': (True, False, False, False),
        }
        for section, (v, c, e, d) in logistiek_perms.items():
            p = GroupPermission.query.filter_by(group_id=logistiek.id, section_key=section).first()
            if p:
                changed = False
                if p.can_view != v: p.can_view = v; changed = True
                if p.can_create != c: p.can_create = c; changed = True
                if p.can_edit != e: p.can_edit = e; changed = True
                if p.can_delete != d: p.can_delete = d; changed = True
                if changed:
                    print(f"Data migration: updated Logistiek perm '{section}'")
            else:
                db.session.add(GroupPermission(
                    group_id=logistiek.id, section_key=section,
                    can_view=v, can_create=c, can_edit=e, can_delete=d
                ))
        safe_commit()

        # ── 1c. Create User accounts for Monteurs without one ──────────
        from models import Monteur
        monteurs = Monteur.query.filter_by(actief=True).all()
        for m in monteurs:
            if not m.user_id:
                # Create a User account for this monteur
                uname = m.naam.lower().replace(' ', '.').replace('..', '.')
                # Ensure unique username
                base_uname = uname
                counter = 1
                while User.query.filter_by(username=uname).first():
                    uname = f"{base_uname}{counter}"
                    counter += 1
                mu = User(username=uname, display_name=m.naam, role='technician',
                          is_active_user=True)
                _dpw = os.environ.get('DEFAULT_USER_PW') or __import__('secrets').token_urlsafe(12)
                mu.set_password(_dpw)
                # Без force_change_password — принудительная смена не требуется
                db.session.add(mu)
                db.session.flush()
                m.user_id = mu.id
                safe_commit()
                print(f"Data migration: created User '{uname}' for Monteur '{m.naam}'")
            elif m.user_id:
                # Ensure existing user has technician role
                linked = User.query.get(m.user_id)
                if linked and linked.role != 'technician' and linked.role != 'admin':
                    linked.role = 'technician'
                    safe_commit()
                    print(f"Data migration: fixed role for Monteur user '{linked.username}' -> technician")

        # ── 2. Base group permissions (view on all modules) ─────────────
        all_sections = [
            'dashboard', 'floor', 'machines', 'equipment', 'tool_wear',
            'assets', 'electricity', 'gas', 'air', 'water', 'maintenance', 'maintenance_plans',
            'repairs', 'faults', 'two', 'messages', 'notifications',
            'schedule', 'vacations', 'time_tracking', 'orders', 'clients',
            'workers', 'invoices', 'contractors', 'warehouse', 'consumables',
            'purchase_requests', 'reports', 'work_report', 'archive',
            'statistics', 'sections',
        ]

        groups = ResponsibleGroup.query.all()
        for g in groups:
            existing = {p.section_key for p in GroupPermission.query.filter_by(group_id=g.id).all()}
            added = 0
            for section in all_sections:
                if section not in existing:
                    db.session.add(GroupPermission(
                        group_id=g.id, section_key=section,
                        can_view=True, can_create=False, can_edit=False, can_delete=False
                    ))
                    added += 1
            if added:
                print(f"Data migration: added {added} base permissions to '{g.name}'")

        # ── 3. Extra CRUD for Director group ────────────────────────────
        director = ResponsibleGroup.query.filter_by(name='Director').first()
        if director:
            director_crud = {
                'faults': (True, True, True, False),
                'maintenance': (True, True, True, False),
                'two': (True, True, True, False),
                'orders': (True, True, True, False),
                'messages': (True, True, True, False),
                'notifications': (True, True, True, False),
                'contractors': (True, True, True, False),
                'warehouse': (True, True, True, False),
                'reports': (True, True, True, False),
                'purchase_requests': (True, True, True, False),
                'invoices': (True, True, False, False),
                'machines': (True, True, True, False),
                'maintenance_plans': (True, True, True, False),
                'equipment': (True, False, False, False),
                'tool_wear': (True, False, False, False),
                'floor': (True, True, True, False),
                'air': (True, True, True, False),
                'water': (True, True, True, False),
                'moeskroen': (True, True, True, True),
                'staff': (True, True, True, True),
                'workers': (True, True, True, True),
                'clients': (True, True, True, True),
                'statistics': (True, True, True, True),
                'schedule': (True, True, True, True),
                'vacations': (True, True, True, True),
                'time_tracking': (True, True, True, True),
                'repairs': (True, False, False, False),
                'dashboard': (True, False, False, False),
            }
            for section, (v, c, e, d) in director_crud.items():
                p = GroupPermission.query.filter_by(group_id=director.id, section_key=section).first()
                if p:
                    changed = False
                    if p.can_view != v: p.can_view = v; changed = True
                    if p.can_create != c: p.can_create = c; changed = True
                    if p.can_edit != e: p.can_edit = e; changed = True
                    if p.can_delete != d: p.can_delete = d; changed = True
                    if changed:
                        print(f"Data migration: updated Director perm '{section}'")
                else:
                    db.session.add(GroupPermission(
                        group_id=director.id, section_key=section,
                        can_view=v, can_create=c, can_edit=e, can_delete=d
                    ))

        # ── 4. Extra CRUD for Technician group ──────────────────────────
        tech = ResponsibleGroup.query.filter_by(name='Technician').first()
        if tech:
            tech_crud = {
                'faults': (True, True, True, False),
                'machines': (True, False, True, False),
                'floor': (True, True, True, False),
                'air': (True, True, True, False),
                'water': (True, True, True, False),
                'schedule': (True, True, True, False),
                'two': (True, True, True, False),
                'messages': (True, True, True, False),
                'notifications': (True, True, True, False),
                'orders': (True, True, True, False),
                'reports': (True, True, True, False),
                'warehouse': (True, True, True, False),
            }
            for section, (v, c, e, d) in tech_crud.items():
                p = GroupPermission.query.filter_by(group_id=tech.id, section_key=section).first()
                if p:
                    changed = False
                    if p.can_view != v: p.can_view = v; changed = True
                    if p.can_create != c: p.can_create = c; changed = True
                    if p.can_edit != e: p.can_edit = e; changed = True
                    if p.can_delete != d: p.can_delete = d; changed = True
                    if changed:
                        print(f"Data migration: updated Technician perm '{section}'")

        # ── 5. Extra CRUD for User group ────────────────────────────────
        user_group = ResponsibleGroup.query.filter_by(name='User').first()
        if user_group:
            user_crud = {
                'faults': (True, True, True, False),
                'messages': (True, True, True, False),
                'notifications': (True, True, True, False),
                'orders': (True, True, True, False),
                'maintenance_plans': (True, False, False, False),
                'maintenance': (True, False, False, False),
                'machines': (True, False, False, False),
                'equipment': (True, False, False, False),
                'tool_wear': (True, False, False, False),
                'floor': (True, False, False, False),
                'air': (True, False, False, False),
                'water': (True, False, False, False),
            }
            for section, (v, c, e, d) in user_crud.items():
                p = GroupPermission.query.filter_by(group_id=user_group.id, section_key=section).first()
                if p:
                    changed = False
                    if p.can_view != v: p.can_view = v; changed = True
                    if p.can_create != c: p.can_create = c; changed = True
                    if p.can_edit != e: p.can_edit = e; changed = True
                    if p.can_delete != d: p.can_delete = d; changed = True
                    if changed:
                        print(f"Data migration: updated User perm '{section}'")

        # ── 6. Clean up legacy section keys and access levels ──────────
        legacy = GroupPermission.query.filter(
            GroupPermission.section_key.in_(['cylinders', 'quality'])
        ).delete(synchronize_session=False)
        if legacy:
            print(f"Data migration: removed {legacy} legacy permissions (cylinders/quality)")

        UserSectionAccess.query.filter(
            UserSectionAccess.section_key.in_(['cylinders', 'quality'])
        ).delete(synchronize_session=False)

        # Remove quality access level from groups
        quality_groups = ResponsibleGroup.query.filter_by(access_level='quality').all()
        for g in quality_groups:
            db.session.delete(g)
            print(f"Data migration: deleted group '{g.name}' with access_level=quality")

        # Remove quality access level from persons
        try:
            db.session.execute(text("UPDATE client SET access_level='floor' WHERE access_level='quality'"))
        except Exception:
            pass

        safe_commit()

        # ── 6b. Clean stale data in client table ────────────────────────
        try:
            db.session.execute(text("UPDATE client SET password_plain=NULL, position=NULL, notities=NULL"))
            safe_commit()
            print("Data migration: cleared password_plain and stale fields from client table")
        except Exception:
            db.session.rollback()

        # ── 6c. SECURITY: wipe plaintext passwords from user table ──────
        try:
            db.session.execute(text("UPDATE user SET password_plain=NULL"))
            safe_commit()
            print("Data migration: SECURITY — wiped password_plain from user table")
        except Exception:
            db.session.rollback()

        # ── 7. One-time user cleanup (runs once via marker) ─────────────
        marker_key = 'user_cleanup_v13'
        marker = UserSectionAccess.query.filter_by(user_id=0, section_key=marker_key).first()
        if marker:
            print("Data migration: user cleanup already done, skipping.")
            return

        print("Data migration: running one-time user cleanup...")

        admin_user = User.query.filter_by(role='admin').first()
        if not admin_user:
            print("Data migration: no admin user found, skipping cleanup")
            return
        admin_id = admin_user.id

        # Desired persons: name -> (group_name, access_level)
        desired_persons = {
            'Directeur':  ('Director', 'full'),
            'Tim':      ('Director', 'full'),
            'Thijs':    ('Director', 'full'),
            'Peter':    ('Director', 'full'),
            'Javier':   ('Director', 'full'),
            'Technicus':  ('Technician', 'floor'),
            'Maico':   ('Technician', 'floor'),
            'Aris':    ('Technician', 'floor'),
            'Filip':   ('Technician', 'floor'),
            'Bartek':  ('User', 'floor'),
            'Pablo':   ('Logistiek - Oktopus', 'floor'),
            'Hashem':  ('User', 'floor'),
            'Hqshem':  ('User', 'floor'),
            'Safa':    ('User', 'floor'),
            'Paulina': ('Logistiek - Oktopus', 'floor'),
        }

        # Names to remove (if they exist and are NOT in desired list)
        # Dina убрана из удаления: цеховой пользователь (Koude Bereiding), 2026-12-21
        names_to_remove = ['Hashim', 'Lukas', 'Lukash', 'Rusln', 'Директор', 'Техник']

        # 7a. Delete old system users FIRST (before removing persons, to clear User.person_id FK)
        for old_username in ['tim', 'thijs', 'user', 'tech', 'Tim', 'Thijs']:
            u = User.query.filter(func.lower(User.username) == old_username.lower()).first()
            if u and u.role != 'admin':
                # Rewrite FKs from this user to admin before deletion
                for model, fk_field in [
                    (FaultReport, 'reporter_id'), (FaultReport, 'technician_id'),
                    (Notification, 'user_id'), (Message, 'sender_id'), (Message, 'receiver_id'),
                    (AuditLog, 'user_id'), (SystemLog, 'user_id'), (UserActivityLog, 'user_id'),
                    (WorkReport, 'technician_id'), (PurchaseRequest, 'requester_id'),
                    (PurchaseRequest, 'reviewer_id'), (TimeEntry, 'user_id'),
                    (Vacation, 'user_id'), (WorkSchedule, 'user_id'),
                    (WeekendShift, 'user_id'), (WeekendShift, 'created_by'),
                ]:
                    try:
                        model.query.filter(getattr(model, fk_field) == u.id).update(
                            {fk_field: admin_id}, synchronize_session=False
                        )
                    except Exception:
                        pass
                try:
                    db.session.execute(text("DELETE FROM fault_technicians WHERE technician_id=:uid"), {'uid': u.id})
                    db.session.execute(text("DELETE FROM user_machine WHERE user_id=:uid"), {'uid': u.id})
                except Exception:
                    pass
                db.session.delete(u)
                print(f"Data migration: deleted system user '{u.username}' (ID={u.id}), FKs -> admin")
        db.session.flush()

        # 7b. Remove old persons by name (User.person_id already cleared in 7a)
        for name in names_to_remove:
            persons = Verantwoordelijke.query.filter_by(naam=name).all()
            for p in persons:
                # Clear remaining FK references
                Machine.query.filter_by(responsible_person_id=p.id).update({'responsible_person_id': None})
                Equipment.query.filter_by(responsible_person_id=p.id).update({'responsible_person_id': None})
                User.query.filter_by(person_id=p.id).update({'person_id': None})
                try:
                    db.session.execute(text("DELETE FROM section_responsible WHERE person_id=:pid"), {'pid': p.id})
                except Exception:
                    pass
                db.session.delete(p)
                print(f"Data migration: removed person '{name}' (ID={p.id})")

        db.session.flush()

        # 7c. Rewrite FK from remaining non-admin system users to admin
        old_system_users = User.query.filter(User.id != admin_id, User.role != 'admin').all()
        for u in old_system_users:
            # Skip if this user is linked to a desired person
            if u.person_id:
                person = Verantwoordelijke.query.get(u.person_id)
                if person and person.naam in desired_persons:
                    continue
            # Rewrite FK
            for model, fk_field in [
                (FaultReport, 'reporter_id'), (FaultReport, 'technician_id'),
                (Notification, 'user_id'), (Message, 'sender_id'), (Message, 'receiver_id'),
                (AuditLog, 'user_id'), (SystemLog, 'user_id'), (UserActivityLog, 'user_id'),
                (WorkReport, 'technician_id'), (PurchaseRequest, 'requester_id'),
                (PurchaseRequest, 'reviewer_id'), (TimeEntry, 'user_id'),
                (Vacation, 'user_id'), (WorkSchedule, 'user_id'),
                (WeekendShift, 'user_id'), (WeekendShift, 'created_by'),
            ]:
                try:
                    model.query.filter(getattr(model, fk_field) == u.id).update(
                        {fk_field: admin_id}, synchronize_session=False
                    )
                except Exception:
                    pass
            try:
                db.session.execute(text("DELETE FROM fault_technicians WHERE technician_id=:uid"), {'uid': u.id})
                db.session.execute(text("DELETE FROM user_machine WHERE user_id=:uid"), {'uid': u.id})
            except Exception:
                pass
            username = u.username
            db.session.delete(u)
            print(f"Data migration: removed system user '{username}' (ID={u.id}), FKs -> admin")

        safe_commit()

        # 7c. Ensure desired persons exist with correct groups
        for name, (group_name, access_level) in desired_persons.items():
            group = ResponsibleGroup.query.filter_by(name=group_name).first()
            person = Verantwoordelijke.query.filter_by(naam=name).first()
            if not person:
                person = Verantwoordelijke(
                    naam=name, group_id=group.id if group else None,
                    access_level=access_level, is_active=True
                )
                db.session.add(person)
                db.session.flush()
                print(f"Data migration: created person '{name}' -> {group_name}")
            else:
                if group and person.group_id != group.id:
                    person.group_id = group.id
                    print(f"Data migration: moved '{name}' -> {group_name}")
                if person.access_level != access_level:
                    person.access_level = access_level

        safe_commit()

        # 7d. Delete technician system users (maico, aris, filip) — they should be persons only
        for tech_username in ['maico', 'aris', 'filip']:
            u = User.query.filter(func.lower(User.username) == tech_username).first()
            if u and u.role != 'admin':
                for model, fk_field in [
                    (FaultReport, 'reporter_id'), (FaultReport, 'technician_id'),
                    (Notification, 'user_id'), (Message, 'sender_id'), (Message, 'receiver_id'),
                    (AuditLog, 'user_id'), (SystemLog, 'user_id'), (UserActivityLog, 'user_id'),
                    (WorkReport, 'technician_id'), (PurchaseRequest, 'requester_id'),
                    (PurchaseRequest, 'reviewer_id'), (TimeEntry, 'user_id'),
                    (Vacation, 'user_id'), (WorkSchedule, 'user_id'),
                    (WeekendShift, 'user_id'), (WeekendShift, 'created_by'),
                ]:
                    try:
                        model.query.filter(getattr(model, fk_field) == u.id).update(
                            {fk_field: admin_id}, synchronize_session=False
                        )
                    except Exception:
                        pass
                try:
                    db.session.execute(text("DELETE FROM fault_technicians WHERE technician_id=:uid"), {'uid': u.id})
                    db.session.execute(text("DELETE FROM user_machine WHERE user_id=:uid"), {'uid': u.id})
                except Exception:
                    pass
                # Unlink from worker
                try:
                    from models import Monteur
                    Monteur.query.filter_by(user_id=u.id).update({'user_id': None})
                except Exception:
                    pass
                db.session.delete(u)
                print(f"Data migration: deleted tech system user '{u.username}' (ID={u.id}), FKs -> admin")
        db.session.flush()

        # 7e. Ensure Director + generic Technician system user accounts exist
        for username, display, role, access_level, person_name in [
            ('director', 'Directeur', 'director', 'full', 'Directeur'),
            ('technician', 'Technicus', 'technician', 'full', 'Technicus'),
        ]:
            person = Verantwoordelijke.query.filter_by(naam=person_name).first()
            if not person:
                continue
            user = User.query.filter_by(person_id=person.id).first()
            if not user:
                user = User(
                    username=username, display_name=display,
                    role=role, access_level=access_level,
                    person_id=person.id, is_active_user=True
                )
                user.password_hash = ''
                db.session.add(user)
                db.session.flush()
                print(f"Data migration: created system user '{username}' -> {display}")

        db.session.flush()

        # 7e. Add allowed_sections for Director user (extra on top of group)
        director_user = User.query.filter_by(username='director').first()
        if director_user:
            extra_sections = [
                'dashboard', 'floor', 'machines', 'equipment', 'tool_wear',
                'assets', 'electricity', 'gas', 'air', 'water', 'maintenance_plans', 'repairs',
                'schedule', 'vacations', 'time_tracking', 'clients', 'workers',
                'invoices', 'consumables', 'work_report', 'archive', 'statistics', 'sections',
            ]
            existing_usa = {s.section_key for s in UserSectionAccess.query.filter_by(user_id=director_user.id).all()}
            for section in extra_sections:
                if section not in existing_usa:
                    db.session.add(UserSectionAccess(user_id=director_user.id, section_key=section))

        # 7f. Ensure floor persons have User accounts (switch-user + login)
        floor_names = ['Bartek', 'Hashem', 'Hqshem', 'Safa', 'Pablo', 'Paulina']
        for pname in floor_names:
            person = Verantwoordelijke.query.filter_by(naam=pname).first()
            if not person:
                # try case-insensitive
                person = Verantwoordelijke.query.filter(
                    func.lower(Verantwoordelijke.naam) == pname.lower()
                ).first()
            if not person:
                print(f"Data migration: person '{pname}' not found, skip user create")
                continue
            user = User.query.filter_by(person_id=person.id).first()
            if not user:
                # try by username
                uname0 = pname.lower()
                user = User.query.filter(func.lower(User.username) == uname0).first()
            if not user:
                uname = pname.lower()
                base = uname
                n = 1
                while User.query.filter_by(username=uname).first():
                    uname = f"{base}{n}"
                    n += 1
                user = User(
                    username=uname,
                    display_name=pname,
                    role='user',
                    access_level=person.access_level or 'floor',
                    person_id=person.id,
                    is_active_user=True,
                )
                # временный пароль = логин; пользователь сменит
                user.set_password(uname)
                user.force_change_password = False
                db.session.add(user)
                db.session.flush()
                print(f"Data migration: created floor user '{uname}' for person '{pname}'")
            else:
                changed = False
                if user.person_id != person.id:
                    user.person_id = person.id
                    changed = True
                if not user.is_active_user:
                    user.is_active_user = True
                    changed = True
                if not user.display_name:
                    user.display_name = pname
                    changed = True
                if user.role in (None, '', 'responsible'):
                    user.role = 'user'
                    changed = True
                if changed:
                    print(f"Data migration: activated/linked floor user '{user.username}' -> '{pname}'")
        safe_commit()

        # Mark migration as done
        db.session.add(UserSectionAccess(user_id=0, section_key=marker_key))
        safe_commit()
        print("Data migration: user cleanup complete.")

    except Exception as e:
        db.session.rollback()
        print(f"Data migration error: {e}")


def ensure_floor_users():
    """Гарантированно создаёт/активирует учётки цеховых (Bartek, Hashem…).

    Вызывается КАЖДЫЙ старт — идемпотентно, не зависит от маркера миграций.
    """
    try:
        from models import db, User, Verantwoordelijke
        from sqlalchemy import func
    except Exception as e:
        print(f"ensure_floor_users import: {e}")
        return
    try:
        from sqlalchemy import or_
        bad = Verantwoordelijke.query.filter(
            or_(Verantwoordelijke.username == 'None', Verantwoordelijke.username == 'none',
                Verantwoordelijke.username == 'NULL', Verantwoordelijke.username == '')
        ).all()
        for p in bad:
            p.username = None
            print(f"ensure_floor_users: cleared bad username for '{p.naam}'")
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"ensure_floor_users bad-username: {e}")
    # Механики (Aristidis, Filip, Maico…) и уволенные НЕ входят — иначе
    # при каждом старте создаются дубли учёток и реактивируются уволенные.
    floor_names = ['Bartek', 'Hashem', 'Safa', 'Pablo', 'Peter', 'Thijs', 'Tim', 'Javier', 'Dina']
    try:
        for pname in floor_names:
            person = Verantwoordelijke.query.filter(
                func.lower(Verantwoordelijke.naam).like(pname.lower() + '%')
            ).first()
            user = User.query.filter_by(person_id=person.id).first() if person else None
            if not user and person:
                user = User.query.filter(func.lower(User.username) == pname.lower()).first()
            if not user:
                if not person:
                    print(f"ensure_floor_users: person '{pname}' not found")
                    continue
                uname = pname.lower()
                base, n = uname, 1
                while User.query.filter_by(username=uname).first():
                    uname = f"{base}{n}"
                    n += 1
                user = User(
                    username=uname, display_name=pname, role='user',
                    access_level=person.access_level or 'floor',
                    person_id=person.id, is_active_user=True,
                )
                user.set_password(uname)
                db.session.add(user)
                db.session.flush()
                print(f"ensure_floor_users: created '{uname}' for '{pname}'")
            else:
                changed = False
                if person and user.person_id != person.id:
                    user.person_id = person.id
                    changed = True
                if not user.is_active_user:
                    user.is_active_user = True
                    changed = True
                if not user.display_name:
                    user.display_name = pname
                    changed = True
                if user.role in (None, '', 'responsible'):
                    user.role = 'user'
                    changed = True
                if changed:
                    print(f"ensure_floor_users: fixed '{user.username}' -> '{pname}'")
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"ensure_floor_users error: {e}")


def ensure_head_of_ts():
    """Ruslan Abasoff = начальник техслужбы (display_name)."""
    try:
        from models import db, User, Verantwoordelijke
        from sqlalchemy import func
    except Exception as e:
        print(f"ensure_head_of_ts import: {e}")
        return
    try:
        for uname in ('director', 'ruslan', 'abasoff', 'ruslan.abasoff'):
            u = User.query.filter(func.lower(User.username) == uname).first()
            if u and u.display_name not in ('Ruslan Abasoff', 'Руслан Абасов'):
                u.display_name = 'Ruslan Abasoff'
                print(f"ensure_head_of_ts: display_name -> Ruslan Abasoff ({u.username})")
        person = Verantwoordelijke.query.filter(
            func.lower(Verantwoordelijke.naam).in_(['ruslan abasoff', 'abasoff', 'directeur', 'ruслан'])
        ).first()
        if person and person.naam != 'Ruslan Abasoff':
            # не переименовываем person — только если это director-персона
            pass
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"ensure_head_of_ts error: {e}")


def ensure_plan_windows():
    """Окно выполнения ТО: planned_end = planned_start + 3 дня (если не задано)."""
    try:
        from models import db, MaintenancePlan
        from datetime import timedelta
    except Exception as e:
        print(f"ensure_plan_windows import: {e}")
        return
    try:
        # machine_id может быть NULL (планы по «другому оборудованию»)
        conn = db.engine.raw_connection()
        try:
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(maintenance_plan)")
            nm = [r for r in cur.fetchall() if r[1] == 'machine_id']
            if nm and nm[0][3]:
                cur.execute("PRAGMA foreign_keys=off")
                cur.execute('''CREATE TABLE IF NOT EXISTS maintenance_plan_nn (
                    id INTEGER PRIMARY KEY, machine_id INTEGER, title VARCHAR(200) NOT NULL,
                    description TEXT, maintenance_type VARCHAR(50), status VARCHAR(20),
                    planned_start DATE NOT NULL, planned_end DATE, actual_start DATE, actual_end DATE,
                    is_external BOOLEAN, company_name VARCHAR(200), company_contact VARCHAR(200),
                    company_person VARCHAR(200), offer_file VARCHAR(300), worker_id INTEGER,
                    parts_used TEXT, cost FLOAT, report TEXT, work_act_file VARCHAR(300),
                    next_maintenance DATE, notes TEXT, created_by INTEGER, created_at DATETIME,
                    recurrence_type VARCHAR(20), recurrence_end DATE,
                    responsible_user_id INTEGER, responsible_person_id INTEGER,
                    recurrence VARCHAR(20), window_days INTEGER DEFAULT 4, equipment_id INTEGER, mule_id INTEGER, responsible_user_id INTEGER)''')
                cur.execute("PRAGMA table_info(maintenance_plan)")
                cols = [r[1] for r in cur.fetchall()]
                collist = ','.join(cols)
                cur.execute(f'INSERT OR IGNORE INTO maintenance_plan_nn ({collist}) SELECT {collist} FROM maintenance_plan')
                cur.execute('DROP TABLE IF EXISTS maintenance_plan')
                cur.execute('ALTER TABLE maintenance_plan_nn RENAME TO maintenance_plan')
                cur.execute('PRAGMA foreign_keys=on')
                conn.commit()
                print('ensure_plan_windows: machine_id now nullable')
        finally:
            conn.close()
        n = 0
        for p in MaintenancePlan.query.filter(MaintenancePlan.planned_end.is_(None)).all():
            if p.planned_start:
                p.planned_end = p.planned_start + timedelta(days=3)
                p.window_days = 4
                n += 1
        if n:
            db.session.commit()
            print(f"ensure_plan_windows: set window on {n} plans")
    except Exception as e:
        db.session.rollback()
        print(f"ensure_plan_windows error: {e}")




def ensure_mule_numbering():
    """MRO-нумерация (правило владельца 2026-11-22), идемпотентно:
    1) отметки-журнал планов OH-{plan_id}-{YYYYMMDD} -> OJ-... (префикс OH-
       теперь принадлежит настоящим записям ТО);
    2) исторические номера EQ-... -> OH-... («EQ заменить на OH»).
    Возвращает число переименованных записей.
    """
    import re as _re
    try:
        from models import db, EquipmentMaintenance
        pat_journal = _re.compile(r'^OH-\d+-\d{8}$')
        changed = 0
        for eq in EquipmentMaintenance.query.all():
            num = eq.number or ''
            new = None
            if pat_journal.match(num):
                new = 'OJ-' + num[3:]
            elif num.startswith('EQ-'):
                cand = 'OH-' + num[3:]
                if not EquipmentMaintenance.query.filter_by(number=cand).first():
                    new = cand
            if new:
                eq.number = new
                changed += 1
        if changed:
            db.session.commit()
            print(f"MULE NUMBERING: renumbered {changed} records")
        return changed
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"MULE NUMBERING: skip {e}")
        return 0


def ensure_mule_registry():
    """Backfill реестра муле из существующих записей ТО (идемпотентно).

    Данные муле вводятся ОДИН раз: исторические записи ТО (не ремонты и не
    отметки планов OJ-) группируются по нормализованному серийнику (без
    серийника — по имени) и привязываются к MuleDevice, чтобы форма ТО
    показывала их в выпадающем списке. Возвращает число созданных устройств.
    """
    import re as _re
    try:
        from models import db, EquipmentMaintenance, MuleDevice

        def _norm_sn(s):
            return _re.sub(r'[^A-Za-z0-9]', '', (s or '')).upper()

        def _norm_name(s):
            return _re.sub(r'\s+', ' ', (s or '').strip().lower())

        recs = (EquipmentMaintenance.query
                .filter(db.or_(EquipmentMaintenance.record_type.is_(None), EquipmentMaintenance.record_type != 'repair'),
                        db.not_(EquipmentMaintenance.number.like('OJ-%')))
                .order_by(EquipmentMaintenance.date.asc(), EquipmentMaintenance.id.asc())
                .all())
        by_sn, by_name = {}, {}
        for d in MuleDevice.query.all():
            ns = d.normalized_serial()
            if ns:
                by_sn.setdefault(ns, d)
            by_name.setdefault(_norm_name(d.name), d)
        created = 0
        for r in recs:
            ns = _norm_sn(r.serial)
            if r.device_id:
                dev = db.session.get(MuleDevice, r.device_id)
                if dev is not None and ns:
                    by_sn.setdefault(ns, dev)
            else:
                dev = by_sn.get(ns) if ns else None
                if dev is None:
                    dev = by_name.get(_norm_name(r.name))
                if dev is None:
                    if not ns and not (r.name or '').strip():
                        continue
                    dev = MuleDevice(
                        name=(r.name or r.serial or '').strip(),
                        model_name=(r.model_name or '').strip() or None,
                        serial_number=(r.serial or '').strip() or None,
                        machine_id=r.machine_id)
                    db.session.add(dev)
                    db.session.flush()
                    created += 1
                r.device_id = dev.id
            # хронологически последние записи уточняют карточку
            if r.name and r.name.strip():
                dev.name = r.name.strip()
            if r.model_name and r.model_name.strip():
                dev.model_name = r.model_name.strip()
            if r.machine_id:
                dev.machine_id = r.machine_id
            if ns:
                by_sn.setdefault(ns, dev)
            by_name.setdefault(_norm_name(dev.name), dev)
        if created:
            db.session.commit()
            print(f"MULE REGISTRY: created {created} devices from history")
        return created
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"MULE REGISTRY: skip {e}")
        return 0


def ensure_mechanic_schedules():
    """Idempotent startup guard for mechanic Monteur <-> User links and WorkSchedule rows.

    Prevents active mechanics from disappearing out of Maandplanning when:
    - an active worker (actief=True) has a stale past fire_date;
    - a worker is linked to generic 'Technicus' while a real named user exists;
    - a worker has no linked user account (matches by name or creates technician);
    - an active mechanic has no active WorkSchedule row (reactivates or creates standard Day Shift 09:00-18:00).
    Never overwrites valid existing custom schedules or deletes WeekendShift marks.
    """
    from datetime import date as _date
    try:
        from models import db, Monteur, User, WorkSchedule
        from sqlalchemy import func
    except Exception as e:
        print(f"ensure_mechanic_schedules import: {e}")
        return {'fixed': 0, 'errors': [str(e)]}

    fixed = 0
    details = []
    try:
        today = _date.today()
        generic_names = {'', 'technicus', 'directeur', 'director', 'administrator', 'admin'}
        # All active technician users (excluding generic Technicus if real users exist)
        tech_users = User.query.filter(
            func.lower(User.role) == 'technician',
            User.is_active_user == True,
        ).all()
        active_monteurs = Monteur.query.filter_by(actief=True).order_by(Monteur.naam).all()

        def _norm(s):
            return (s or '').strip().lower()

        for m in active_monteurs:
            mnaam = (m.naam or '').strip()
            if not mnaam:
                continue

            # 1) Active worker must not carry a stale past fire_date (keeps them visible in Maandplanning)
            if m.fire_date and m.fire_date < today:
                details.append(f"{m.naam}: cleared stale fire_date {m.fire_date}")
                m.fire_date = None
                fixed += 1

            # 2) Fix missing or generic 'Technicus' link on Monteur
            linked_user = User.query.get(m.user_id) if m.user_id else None
            is_generic_link = bool(
                linked_user and _norm(linked_user.display_name) in generic_names
                and _norm(linked_user.username) in generic_names
            )
            if linked_user is None or is_generic_link:
                # Try exact match among active technicians by username or display_name
                cand = None
                for u in tech_users:
                    if _norm(u.display_name) == _norm(mnaam) or _norm(u.username) == _norm(mnaam):
                        cand = u
                        break
                # Special known alias: Aris == Aristidis
                if cand is None and _norm(mnaam) == 'aristidis':
                    for u in tech_users:
                        if _norm(u.username) == 'aris' or _norm(u.display_name) == 'aris':
                            cand = u
                            break
                if cand is not None and cand.id != m.user_id:
                    details.append(f"{m.naam}: relinked user_id {m.user_id} -> {cand.id} ({cand.username})")
                    m.user_id = cand.id
                    linked_user = cand
                    fixed += 1
                elif linked_user is None:
                    # Create technician user if genuinely missing
                    uname = _norm(mnaam).replace(' ', '.') or f"monteur{m.id}"
                    base, n = uname, 1
                    while User.query.filter(func.lower(User.username) == uname).first():
                        uname = f"{base}{n}"
                        n += 1
                    nu = User(
                        username=uname,
                        display_name=mnaam,
                        role='technician',
                        access_level='full',
                        is_active_user=True,
                    )
                    nu.set_password(uname)
                    db.session.add(nu)
                    db.session.flush()
                    m.user_id = nu.id
                    linked_user = nu
                    tech_users.append(nu)
                    details.append(f"{m.naam}: created linked technician '{uname}' (id={nu.id})")
                    fixed += 1

            # 3) Clear stale User.fire_date if linked user is active
            if linked_user and linked_user.is_active_user and linked_user.fire_date and linked_user.fire_date < today:
                details.append(f"{m.naam}: cleared stale User.fire_date {linked_user.fire_date}")
                linked_user.fire_date = None
                fixed += 1

            # 4) Guarantee active WorkSchedule for every active mechanic with an active user
            if linked_user and linked_user.is_active_user:
                active_scheds = (WorkSchedule.query
                                 .filter_by(user_id=linked_user.id, is_active=True)
                                 .order_by(WorkSchedule.id.desc()).all())
                if len(active_scheds) > 1:
                    for extra in active_scheds[1:]:
                        extra.is_active = False
                    details.append(f"{m.naam}: deactivated {len(active_scheds) - 1} duplicate active WorkSchedule(s)")
                    fixed += 1
                elif not active_scheds:
                    prev = (WorkSchedule.query
                            .filter_by(user_id=linked_user.id)
                            .order_by(WorkSchedule.id.desc()).first())
                    if prev:
                        prev.is_active = True
                        details.append(f"{m.naam}: reactivated WorkSchedule '{prev.name}' ({prev.shift_start}-{prev.shift_end})")
                    else:
                        db.session.add(WorkSchedule(
                            user_id=linked_user.id,
                            name='Day Shift',
                            shift_start='09:00',
                            shift_end='18:00',
                            break_minutes=60,
                            work_days='1,2,3,4,5',
                            is_active=True,
                        ))
                        details.append(f"{m.naam}: created default Day Shift 09:00-18:00")
                    fixed += 1

        # 5) Deactivate stray active WorkSchedule on legacy generic 'Technicus' user if not linked to any active Monteur
        generic_u = User.query.filter(func.lower(User.username) == 'technicus').first()
        if generic_u:
            linked_any = Monteur.query.filter_by(actief=True, user_id=generic_u.id).first()
            if not linked_any:
                n_off = WorkSchedule.query.filter_by(user_id=generic_u.id, is_active=True).update({'is_active': False})
                if n_off:
                    details.append(f"deactivated {n_off} stray WorkSchedule on generic Technicus")
                    fixed += 1

        if fixed:
            if safe_commit():
                print(f"ensure_mechanic_schedules: fixed {fixed} item(s): {'; '.join(details)}")
            else:
                return {'fixed': 0, 'details': details, 'errors': ['commit failed']}
        try:
            from utils import invalidate_shift_cache
            invalidate_shift_cache()
        except Exception:
            pass
        return {'fixed': fixed, 'details': details, 'errors': []}
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"ensure_mechanic_schedules error: {e}")
        return {'fixed': 0, 'details': details, 'errors': [str(e)]}


DEFAULT_FAULT_REASONS = (
    ('blades', 'Messen / snijmessen', 'Ножи / режущие кромки', 'wear', 10),
    ('bearings', 'Lagers / lagering', 'Подшипники / опоры', 'mechanical', 20),
    ('belt_chain', 'Riem / ketting / aandrijving', 'Ремень / цепь / привод', 'mechanical', 30),
    ('sensor_elec', 'Sensor / elektrische storing', 'Датчик / электрика', 'electrical', 40),
    ('motor_drive', 'Motor / frequentieregelaar', 'Двигатель / привод / частотник', 'electrical', 50),
    ('pneumatics', 'Pneumatiek / luchtdruk / klep', 'Пневматика / воздух / клапаны', 'pneumatic', 60),
    ('hygiene_water', 'Water / reiniging (hygiëne)', 'Вода / попадание влаги при мойке', 'hygiene', 70),
    ('seals_leak', 'Afdichting / lekkage', 'Уплотнения / утечка', 'mechanical', 80),
    ('temp_heat', 'Temperatuur / koeling / oven', 'Температура / нагрев / холод', 'mechanical', 90),
    ('calibration', 'Afstelling / kalibratie', 'Настройка / калибровка', 'operator', 100),
    ('operator', 'Bediening / verstopping product', 'Ошибка оператора / заклинивание продукта', 'operator', 110),
    ('software', 'Besturing / PLC / software', 'Управление / PLC / ПО', 'electrical', 120),
    ('wear_part', 'Slijtage onderdeel', 'Износ детали', 'wear', 130),
    ('unknown', 'Onbekend / nog te onderzoeken', 'Не выяснено / требует диагностики', 'other', 140),
)


def ensure_fault_reasons():
    """Идемпотентный посев базового справочника причин поломок."""
    try:
        from models import db, FaultReason
    except Exception:
        return 0
    created = 0
    try:
        existing = {r[0] for r in db.session.query(FaultReason.code).all()}
        for code, nl, ru, cat, order in DEFAULT_FAULT_REASONS:
            if code not in existing:
                db.session.add(FaultReason(code=code, name_nl=nl, name_ru=ru, category=cat, sort_order=order, is_active=True))
                created += 1
        if created:
            db.session.commit()
            try:
                from utils import invalidate_fault_reason_cache
                invalidate_fault_reason_cache()
            except Exception:
                pass
            print(f"FAULT REASONS: seeded {created} default reasons")
    except Exception as e:
        db.session.rollback()
        print(f"ensure_fault_reasons skip: {e}")
    return created


def ensure_planning_machine_columns():
    """Идемпотентное добавление in_planning и planning_hours_per_day в таблицу machine."""
    try:
        from models import db
        conn = db.engine.raw_connection()
        cur = conn.cursor()
        cur.execute("PRAGMA table_info([machine])")
        cols = {r[1] for r in cur.fetchall()}
        if not cols:
            conn.close()
            return
        added_ip = False
        if 'in_planning' not in cols:
            cur.execute("ALTER TABLE [machine] ADD COLUMN [in_planning] BOOLEAN NOT NULL DEFAULT 1")
            added_ip = True
        if 'planning_hours_per_day' not in cols:
            cur.execute("ALTER TABLE [machine] ADD COLUMN [planning_hours_per_day] FLOAT")
        if added_ip:
            cur.execute("""
                UPDATE machine SET in_planning = 0
                WHERE lower(name) LIKE '%test machine%'
                   OR lower(name) LIKE '%lift %'
                   OR lower(name) LIKE '%draaitafel%'
                   OR lower(name) LIKE '%metaaldetector%'
                   OR lower(name) LIKE '%loma %'
                   OR lower(name) LIKE '%snelport%'
                   OR lower(name) LIKE '%vriestoen%'
                   OR lower(name) = 'steen'
                   OR lower(coalesce(status, '')) IN ('offline', 'retired', 'disposed')
            """)
            print("PLANNING COLS: added machine.in_planning & planning_hours_per_day")
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"ensure_planning_machine_columns ERROR: {e}")


def _rebuild_purchase_request_with_cursor(cur):
    """Пересобрать purchase_request с nullable machine_id через открытый sqlite3 cursor."""
    info = cur.execute("PRAGMA table_info([purchase_request])").fetchall()
    old_cols = [r[1] for r in info]
    for extra_col, extra_ddl in (
        ('warehouse_item_id', 'ALTER TABLE [purchase_request] ADD COLUMN [warehouse_item_id] INTEGER'),
        ('source', "ALTER TABLE [purchase_request] ADD COLUMN [source] VARCHAR(30)"),
    ):
        if extra_col not in old_cols:
            cur.execute(extra_ddl)
            old_cols.append(extra_col)

    cur.execute("ALTER TABLE [purchase_request] RENAME TO [purchase_request_old]")
    cur.execute("""CREATE TABLE [purchase_request] (
        id INTEGER NOT NULL,
        fault_id INTEGER,
        machine_id INTEGER,
        requester_id INTEGER NOT NULL,
        machine_serial VARCHAR(100),
        fault_number VARCHAR(50),
        fault_description TEXT,
        part_name VARCHAR(300) NOT NULL,
        part_catalog VARCHAR(100),
        quantity FLOAT DEFAULT 1,
        unit VARCHAR(20) DEFAULT 'st',
        urgency VARCHAR(20) DEFAULT 'normal',
        reason TEXT,
        status VARCHAR(20) DEFAULT 'pending',
        created_at DATETIME,
        reviewed_at DATETIME,
        reviewer_id INTEGER,
        warehouse_item_id INTEGER,
        source VARCHAR(30) DEFAULT 'manual',
        PRIMARY KEY (id),
        FOREIGN KEY(fault_id) REFERENCES fault_report (id),
        FOREIGN KEY(machine_id) REFERENCES machine (id),
        FOREIGN KEY(requester_id) REFERENCES user (id),
        FOREIGN KEY(reviewer_id) REFERENCES user (id)
    )""")
    new_cols = {
        'id', 'fault_id', 'machine_id', 'requester_id', 'machine_serial',
        'fault_number', 'fault_description', 'part_name', 'part_catalog',
        'quantity', 'unit', 'urgency', 'reason', 'status', 'created_at',
        'reviewed_at', 'reviewer_id', 'warehouse_item_id', 'source',
    }
    copy_cols = [c for c in old_cols if c in new_cols]
    col_list = ', '.join(f'[{c}]' for c in copy_cols)
    cur.execute(f"INSERT INTO [purchase_request] ({col_list}) SELECT {col_list} FROM [purchase_request_old]")
    old_cnt = cur.execute("SELECT COUNT(*) FROM [purchase_request_old]").fetchone()[0]
    new_cnt = cur.execute("SELECT COUNT(*) FROM [purchase_request]").fetchone()[0]
    if old_cnt != new_cnt:
        raise RuntimeError(f"purchase_request rebuild row mismatch: old={old_cnt} new={new_cnt}")
    cur.execute("DROP TABLE [purchase_request_old]")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_preq_created ON purchase_request (created_at)")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_preq_req ON purchase_request (requester_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_preq_whitem ON purchase_request (warehouse_item_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_preq_src ON purchase_request (source)")
    return new_cnt


def ensure_purchase_request_machine_nullable(db_path=None):
    """Идемпотентная пересборка purchase_request.machine_id -> nullable для существующих SQLite БД.

    Если таблицы нет или machine_id уже nullable — сразу выходит без записи и без смены journal_mode.
    """
    import sqlite3
    if db_path is None:
        try:
            from models import db
            url = db.engine.url
            if not (url.drivername or '').startswith('sqlite'):
                return False
            if not url.database or url.database == ':memory:':
                return False
            db_path = url.database
        except Exception as e:
            print(f"ensure_purchase_request_machine_nullable url ERROR: {e}")
            return False
    if not os.path.exists(db_path):
        return False

    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
        cur = conn.cursor()
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='purchase_request'")
        if not cur.fetchone():
            return False
        info = cur.execute("PRAGMA table_info([purchase_request])").fetchall()
        cols_info = {r[1]: bool(r[3]) for r in info}
        if 'machine_id' not in cols_info or not cols_info['machine_id']:
            return False

        cur.execute("PRAGMA foreign_keys=OFF")
        cur.execute("BEGIN IMMEDIATE")
        try:
            new_cnt = _rebuild_purchase_request_with_cursor(cur)
            cur.execute("COMMIT")
            print(f"SCHEMA: rebuilt purchase_request (machine_id nullable, rows={new_cnt})")
            return True
        except Exception:
            try:
                cur.execute("ROLLBACK")
            except Exception:
                pass
            raise
    except Exception as e:
        print(f"ensure_purchase_request_machine_nullable ERROR: {e}")
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
