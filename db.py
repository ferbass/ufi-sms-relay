"""Database schema shared by the collector and the web UI."""
import sqlite3

DB_NAME = "sms.db"

SCHEMA = [
    '''CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        sender TEXT,
        body TEXT,
        date TEXT,
        source TEXT,
        device_id TEXT,
        received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''',
    '''CREATE TABLE IF NOT EXISTS deleted_ids (
        id TEXT PRIMARY KEY
    )''',
    # One row per stick: its SIM phone number, operator and where to forward its SMS
    '''CREATE TABLE IF NOT EXISTS devices (
        device_id TEXT PRIMARY KEY,
        serial TEXT,
        phone_number TEXT,
        operator TEXT,
        last_seen TIMESTAMP,
        forward_email TEXT
    )''',
    # Messages queued by the web UI for sending
    '''CREATE TABLE IF NOT EXISTS outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id TEXT,
        recipient TEXT,
        body TEXT,
        status TEXT DEFAULT 'pending',
        error TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        sent_at TIMESTAMP
    )''',
    # Web logins: role 'admin' sees every stick, role 'device' only device_id
    '''CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL,
        device_id TEXT
    )''',
    # Key/value settings edited on the admin page (SMTP account)
    '''CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )''',
    # Messages already forwarded by email
    '''CREATE TABLE IF NOT EXISTS forwarded_ids (
        id TEXT PRIMARY KEY
    )''',
]


def init_db(conn):
    for statement in SCHEMA:
        conn.execute(statement)
    # Databases created before email forwarding existed lack this column
    columns = [row[1] for row in conn.execute("PRAGMA table_info(devices)")]
    if "forward_email" not in columns:
        conn.execute("ALTER TABLE devices ADD COLUMN forward_email TEXT")
    # Radio state and last known balance of the sticks: added later, so older databases lack these too
    for name, kind in (("network", "TEXT"), ("registered", "INTEGER"), ("signal_bars", "INTEGER"),
                       ("signal_dbm", "INTEGER"), ("radio_at", "TIMESTAMP"),
                       ("balance", "TEXT"), ("balance_at", "TIMESTAMP")):
        if name not in columns:
            conn.execute(f"ALTER TABLE devices ADD COLUMN {name} {kind}")
    conn.commit()


def get_settings(conn):
    return {key: value for key, value in conn.execute("SELECT key, value FROM settings")}
