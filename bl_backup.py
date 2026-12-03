"""Consistent database snapshots, taken automatically on the first use of each day."""
import gzip
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

import bl_db as db
import bl_mail as mail

NAME_RE = re.compile(r"^backup-\d{8}-\d{6}-[0-9a-f]{4}\.sqlite3\.gz$")
_lock = threading.Lock()
_checked = {}


def folder(app):
    path = os.path.join(app.config["DATA_DIR"], "backups")
    os.makedirs(path, exist_ok=True)
    return path


def listing(app):
    out = []
    for name in sorted(os.listdir(folder(app)), reverse=True):
        if NAME_RE.match(name):
            out.append({"name": name, "size": os.path.getsize(os.path.join(folder(app), name))})
    return out


def create(app):
    name = f"backup-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}.sqlite3.gz"
    final = os.path.join(folder(app), name)
    raw = final + ".tmp"
    src, dst = sqlite3.connect(app.config["DB_PATH"]), sqlite3.connect(raw)
    try:
        src.backup(dst)
        # Never carry live sign-ins or reset links into a backup file.
        dst.executescript("DELETE FROM sessions; DELETE FROM resets; DELETE FROM throttle; VACUUM;")
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Backup failed its integrity check")
    finally:
        src.close()
        dst.close()
    with open(raw, "rb") as f, gzip.open(final + ".part", "wb") as z:
        z.write(f.read())
    os.replace(final + ".part", final)
    os.remove(raw)
    for old in listing(app)[app.config["BACKUP_KEEP"]:]:
        os.remove(os.path.join(folder(app), old["name"]))
    return name


def email_copy(app, name):
    with open(os.path.join(folder(app), name), "rb") as f:
        mail.send(app, app.config["BACKUP_EMAIL"], f"Billing backup {name}",
                  "Attached is the billing database backup. Keep it private: it contains business records.", (name, f.read()))
    con = db.connect(app.config["DB_PATH"])
    try:
        db.set_setting(con, "last_offsite_backup", db.now_iso())
    finally:
        con.close()


def maybe_daily(app):
    day = f"{datetime.now(timezone.utc):%Y%m%d}"
    key = app.config["DATA_DIR"]
    if _checked.get(key) == day or not _lock.acquire(blocking=False):
        return
    try:
        if not any(b["name"][7:15] == day for b in listing(app)):
            name = create(app)
            if app.config["BACKUP_EMAIL"] and mail.configured(app):
                def deliver():
                    try:
                        email_copy(app, name)
                    except Exception:
                        app.logger.exception("Could not email the backup")
                threading.Thread(target=deliver, daemon=True).start()
        _checked[key] = day
    except Exception:
        app.logger.exception("Automatic backup failed")
    finally:
        _lock.release()
