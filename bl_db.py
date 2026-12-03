"""SQLite storage. One connection per request; writes use BEGIN IMMEDIATE."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, full_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '', role TEXT NOT NULL CHECK(role IN ('admin','staff')),
  password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_login TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), csrf TEXT NOT NULL,
  created REAL NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS resets(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS reset_requests(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), at TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS throttle(key TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fuels(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, price_paise INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS price_history(
  id INTEGER PRIMARY KEY, fuel_id INTEGER NOT NULL REFERENCES fuels(id), price_paise INTEGER NOT NULL,
  user_id INTEGER, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, phone TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '', gstin TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '{}',
  active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vehicles(
  id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE COLLATE NOCASE, customer_id INTEGER REFERENCES customers(id),
  vehicle_type TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counters(series TEXT PRIMARY KEY, next INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE, date TEXT NOT NULL,
  customer_id INTEGER REFERENCES customers(id), customer_name TEXT NOT NULL DEFAULT '',
  vehicle_number TEXT NOT NULL DEFAULT '', payment_mode TEXT NOT NULL, payment_label TEXT NOT NULL,
  payment_type TEXT NOT NULL CHECK(payment_type IN ('cash','credit','upi','other')),
  payment_ref TEXT NOT NULL DEFAULT '', subtotal_paise INTEGER NOT NULL, round_paise INTEGER NOT NULL,
  total_paise INTEGER NOT NULL, extra TEXT NOT NULL DEFAULT '{}', business TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','cancelled')), cancel_reason TEXT NOT NULL DEFAULT '',
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1, request_id TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS ix_inv_date ON invoices(date);
CREATE INDEX IF NOT EXISTS ix_inv_cust ON invoices(customer_id);
CREATE TABLE IF NOT EXISTS invoice_items(
  id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL REFERENCES invoices(id), position INTEGER NOT NULL,
  fuel_id INTEGER NOT NULL REFERENCES fuels(id), fuel_name TEXT NOT NULL, qty_ml INTEGER NOT NULL,
  rate_paise INTEGER NOT NULL, amount_paise INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ix_items_inv ON invoice_items(invoice_id);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id), date TEXT NOT NULL,
  amount_paise INTEGER NOT NULL, method TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
  voided INTEGER NOT NULL DEFAULT 0, request_id TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, user_id INTEGER, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TRIGGER IF NOT EXISTS no_invoice_delete BEFORE DELETE ON invoices
  BEGIN SELECT RAISE(ABORT, 'invoices are never deleted'); END;
"""

DEFAULT_FUELS = ["Petrol", "XP", "Diesel", "XtraGreen"]


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    con = sqlite3.connect(path, timeout=20, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA synchronous=FULL")
    return con


def init(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        with tx(con):
            if not con.execute("SELECT 1 FROM fuels LIMIT 1").fetchone():
                # Prices deliberately start at zero: the admin must enter real pump prices.
                for i, name in enumerate(DEFAULT_FUELS):
                    con.execute("INSERT INTO fuels(name, position) VALUES(?,?)", (name, i))
            con.execute("INSERT OR IGNORE INTO settings VALUES('revision','0')")
            con.execute("INSERT OR IGNORE INTO settings VALUES('config','{}')")
            con.execute("INSERT OR IGNORE INTO settings VALUES('config_version','1')")
    finally:
        con.close()


@contextmanager
def tx(con):
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")


def get_setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_setting(con, key, value):
    con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)))


def bump(con):
    """Advance the data revision that other devices poll for."""
    con.execute("UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")


def audit(con, user_id, action, detail=""):
    con.execute("INSERT INTO audit(at,user_id,action,detail) VALUES(?,?,?,?)", (now_iso(), user_id, action, str(detail)[:4000]))
