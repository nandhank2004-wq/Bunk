"""Users, settings/customisation, fuel prices, logo and backups."""
import base64
import io
import os
import re
import sqlite3

from flask import Blueprint, current_app, g, jsonify, send_file
from PIL import Image

from bl_errors import ApiError
import bl_auth as auth
import bl_backup as backup
import bl_config as config
import bl_db as db
import bl_mail as mail
from bl_util import body, decimal, integer, money, settings, text, today

bp = Blueprint("admin", __name__, url_prefix="/api")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")


def fuel_rows(include_inactive):
    q = "SELECT * FROM fuels" + ("" if include_inactive else " WHERE active=1") + " ORDER BY position, id"
    return [{"id": r["id"], "name": r["name"], "price": money(r["price_paise"]), "active": bool(r["active"])}
            for r in g.db.execute(q)]


@bp.get("/bootstrap")
def bootstrap():
    cfg = settings()
    perms = {k: auth.can(k, cfg) for k in cfg["permissions"]}
    out = {"user": g.user, "config": cfg, "permissions": perms, "fuels": fuel_rows(g.user["role"] == "admin"),
           "today": today(cfg).isoformat(), "revision": db.get_setting(g.db, "revision"),
           "config_version": db.get_setting(g.db, "config_version"),
           "has_logo": db.get_setting(g.db, "logo") is not None}
    return jsonify(out)


@bp.get("/sync")
def sync():
    pending = 0
    if g.user["role"] == "admin":
        pending = g.db.execute("SELECT COUNT(*) FROM reset_requests WHERE done=0").fetchone()[0]
    return jsonify(revision=db.get_setting(g.db, "revision"), config_version=db.get_setting(g.db, "config_version"),
                   reset_requests=pending)


# ---------------- users ----------------
def user_fields(data):
    full_name, email = text(data, "full_name", 100), text(data, "email", 200)
    if email and not re.match(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$", email):
        raise ApiError("Enter a valid email address.")
    role = data.get("role")
    if role not in ("admin", "staff"):
        raise ApiError("Choose a role.")
    return full_name, email, role


@bp.get("/users")
def users():
    auth.require_admin()
    rows = g.db.execute(
        "SELECT id,username,full_name,email,role,active,must_change,last_login,"
        "(SELECT COUNT(*) FROM reset_requests r WHERE r.user_id=users.id AND done=0) AS reset_requested "
        "FROM users ORDER BY active DESC, username")
    return jsonify(users=[dict(r) for r in rows])


@bp.post("/users")
def add_user():
    auth.require_admin()
    data = body()
    username = text(data, "username", 40, True)
    if not USERNAME_RE.match(username):
        raise ApiError("Username: 3-40 letters, numbers, dot, dash or underscore.")
    full_name, email, role = user_fields(data)
    pw = str(data.get("password", ""))
    auth.check_password_rules(pw, username)
    try:
        with db.tx(g.db):
            uid = auth.create_user(g.db, username, pw, role, full_name, email, True)
            db.audit(g.db, g.user["id"], "user_created", f"{username} ({role})")
            db.bump(g.db)
    except sqlite3.IntegrityError:
        raise ApiError("That username already exists.", 409)
    return jsonify(id=uid), 201


@bp.put("/users/<int:uid>")
def edit_user(uid):
    auth.require_admin()
    data = body()
    full_name, email, role = user_fields(data)
    active = bool(data.get("active"))
    with db.tx(g.db):
        row = g.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise ApiError("User not found.", 404)
        if uid == g.user["id"] and (not active or role != "admin"):
            raise ApiError("You cannot disable or demote your own account.")
        if row["role"] == "admin" and row["active"] and (not active or role != "admin"):
            if g.db.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0] <= 1:
                raise ApiError("At least one active admin is required.")
        g.db.execute("UPDATE users SET full_name=?,email=?,role=?,active=?,failed=0,locked_until=0 WHERE id=?",
                     (full_name, email, role, int(active), uid))
        if not active or role != row["role"]:
            g.db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        if not active or email != row["email"]:
            g.db.execute("UPDATE resets SET used=1 WHERE user_id=?", (uid,))
        db.audit(g.db, g.user["id"], "user_updated", f"{row['username']} role={role} active={active}")
        db.bump(g.db)
    return jsonify(ok=True)


@bp.post("/users/<int:uid>/password")
def admin_set_password(uid):
    auth.require_admin()
    if uid == g.user["id"]:
        raise ApiError("Use Change password for your own account.")
    row = g.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ApiError("User not found.", 404)
    pw = str(body().get("password", ""))
    auth.check_password_rules(pw, row["username"])
    with db.tx(g.db):
        auth.set_password(g.db, uid, pw, True)
        g.db.execute("UPDATE reset_requests SET done=1 WHERE user_id=?", (uid,))
        db.audit(g.db, g.user["id"], "password_set_by_admin", row["username"])
        db.bump(g.db)
    return jsonify(ok=True)


@bp.post("/users/<int:uid>/reset-link")
def reset_link(uid):
    auth.require_admin()
    with db.tx(g.db):
        row = g.db.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if not row:
            raise ApiError("Active user not found.", 404)
        token = auth.new_reset_token(g.db, uid, 60)
        g.db.execute("UPDATE reset_requests SET done=1 WHERE user_id=?", (uid,))
        db.audit(g.db, g.user["id"], "reset_link_created", row["username"])
        db.bump(g.db)
    return jsonify(path=f"/#/reset/{token}")


# ---------------- configuration ----------------
@bp.put("/config")
def save_config():
    """Save one or more sections atomically. A null section restores its defaults."""
    auth.require_admin()
    data = body()
    changes = data.get("changes")
    if not isinstance(changes, dict) or not changes:
        raise ApiError("Nothing to save.")
    cleaned = {k: (None if v is None else config.validate_section(k, v)) for k, v in changes.items()}
    if any(k not in config.DEFAULTS for k in cleaned):
        raise ApiError("Unknown settings section.")
    with db.tx(g.db):
        version = db.get_setting(g.db, "config_version")
        if integer(data.get("version"), "version") != version:
            raise ApiError("Settings were changed on another device. They have been reloaded; apply your change again.", 409, "stale")
        stored = db.get_setting(g.db, "config", {})
        for k, v in cleaned.items():
            if v is None:
                stored.pop(k, None)
            elif isinstance(config.DEFAULTS[k], dict) and k != "texts":
                stored[k] = {**stored.get(k, {}), **v}
            else:
                stored[k] = v
        db.set_setting(g.db, "config", stored)
        db.set_setting(g.db, "config_version", version + 1)
        db.audit(g.db, g.user["id"], "settings_saved", ",".join(cleaned))
        db.bump(g.db)
    return jsonify(ok=True)


@bp.get("/numbering")
def numbering():
    auth.require_admin()
    from bl_sales import peek_number
    cfg = settings()
    series, n, number = peek_number(g.db, cfg, today(cfg).isoformat())
    return jsonify(next=n, preview=number)


@bp.put("/numbering")
def set_next_number():
    auth.require_admin()
    from bl_sales import series_for
    n = integer(body().get("next"), "next number")
    if not 1 <= n <= 10**9:
        raise ApiError("Next number must be 1 or more.")
    cfg = settings()
    with db.tx(g.db):
        series, _ = series_for(cfg, today(cfg).isoformat())
        g.db.execute("INSERT INTO counters VALUES(?,?) ON CONFLICT(series) DO UPDATE SET next=excluded.next", (series, n))
        db.audit(g.db, g.user["id"], "next_number_set", f"{series} -> {n}")
        db.bump(g.db)
        db.set_setting(g.db, "config_version", db.get_setting(g.db, "config_version"))
    return jsonify(ok=True)


@bp.put("/fuels")
def save_fuels():
    """Add, rename, reprice, reorder and enable/disable fuel categories."""
    auth.require_admin()
    rows = body().get("fuels")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        raise ApiError("Provide between 1 and 30 fuel categories.")
    try:
        with db.tx(g.db):
            old = {r["id"]: r for r in g.db.execute("SELECT * FROM fuels")}
            if {r.get("id") for r in rows if r.get("id")} != set(old):
                raise ApiError("The fuel list changed on another device. Reload and try again.", 409)
            for i in old:  # two-step rename so that names can be swapped
                g.db.execute("UPDATE fuels SET name=? WHERE id=?", (f"~renaming~{i}~", i))
            for pos, r in enumerate(rows):
                name = text(r, "name", 40, True, "Fuel name")
                price = decimal(r.get("price") or "0", 2, "Price", True, maximum=100000)
                active = int(bool(r.get("active")))
                if r.get("id"):
                    fid = r["id"]
                    g.db.execute("UPDATE fuels SET name=?,price_paise=?,active=?,position=? WHERE id=?", (name, price, active, pos, fid))
                    changed = old[fid]["price_paise"] != price
                else:
                    fid = g.db.execute("INSERT INTO fuels(name,price_paise,active,position) VALUES(?,?,?,?)",
                                       (name, price, active, pos)).lastrowid
                    changed = True
                if changed:
                    g.db.execute("INSERT INTO price_history(fuel_id,price_paise,user_id,at) VALUES(?,?,?,?)",
                                 (fid, price, g.user["id"], db.now_iso()))
            db.audit(g.db, g.user["id"], "fuels_saved")
            db.set_setting(g.db, "config_version", db.get_setting(g.db, "config_version") + 1)
            db.bump(g.db)
    except sqlite3.IntegrityError:
        raise ApiError("Two fuel categories cannot have the same name.", 409)
    return jsonify(ok=True)


@bp.get("/price-history")
def price_history():
    auth.require_admin()
    rows = g.db.execute("SELECT h.at, f.name, h.price_paise, u.username FROM price_history h JOIN fuels f ON f.id=h.fuel_id "
                        "LEFT JOIN users u ON u.id=h.user_id ORDER BY h.id DESC LIMIT 100")
    return jsonify(rows=[{"at": r["at"], "fuel": r["name"], "price": money(r["price_paise"]), "by": r["username"]} for r in rows])


@bp.get("/logo")
def logo():
    data = db.get_setting(g.db, "logo")
    if data is None:
        raise ApiError("No logo uploaded.", 404)
    return send_file(io.BytesIO(base64.b64decode(data)), mimetype="image/png")


@bp.put("/logo")
def set_logo():
    auth.require_admin()
    raw = body().get("image")
    encoded = None
    if raw:
        try:
            blob = base64.b64decode(str(raw).split(",", 1)[-1], validate=True)
            img = Image.open(io.BytesIO(blob))
            if img.format not in ("PNG", "JPEG") or img.width * img.height > 16_000_000:
                raise ValueError
            img = img.convert("RGBA")
            img.thumbnail((600, 600))
            out = io.BytesIO()
            img.save(out, "PNG")
            encoded = base64.b64encode(out.getvalue()).decode()
        except Exception:
            raise ApiError("Upload a PNG or JPEG image under 1.4 MB.")
    with db.tx(g.db):
        if encoded:
            db.set_setting(g.db, "logo", encoded)
        else:
            g.db.execute("DELETE FROM settings WHERE key='logo'")
        db.set_setting(g.db, "config_version", db.get_setting(g.db, "config_version") + 1)
        db.audit(g.db, g.user["id"], "logo_changed")
        db.bump(g.db)
    return jsonify(ok=True)


# ---------------- backups and audit ----------------
@bp.get("/backups")
def backups():
    auth.require_admin()
    app = current_app
    return jsonify(backups=backup.listing(app), offsite_configured=bool(app.config["BACKUP_EMAIL"] and mail.configured(app)),
                   last_offsite=db.get_setting(g.db, "last_offsite_backup"))


@bp.post("/backups")
def make_backup():
    auth.require_admin()
    app = current_app._get_current_object()
    name = backup.create(app)
    warning = None
    if body().get("email"):
        if not (app.config["BACKUP_EMAIL"] and mail.configured(app)):
            warning = "Email backup is not set up on the server."
        else:
            try:
                backup.email_copy(app, name)
            except Exception:
                app.logger.exception("Could not email the backup")
                warning = "The backup was saved, but emailing it failed. Check the email settings on the server."
    return jsonify(name=name, warning=warning)


@bp.get("/backups/<name>")
def download_backup(name):
    auth.require_admin()
    if not backup.NAME_RE.match(name) or not os.path.isfile(os.path.join(backup.folder(current_app), name)):
        raise ApiError("Backup not found.", 404)
    db.audit(g.db, g.user["id"], "backup_downloaded", name)
    return send_file(os.path.abspath(os.path.join(backup.folder(current_app), name)), as_attachment=True, download_name=name)


@bp.get("/audit")
def audit_log():
    auth.require_admin()
    rows = g.db.execute("SELECT a.at, u.username, a.action, a.detail FROM audit a LEFT JOIN users u ON u.id=a.user_id "
                        "ORDER BY a.id DESC LIMIT 200")
    return jsonify(rows=[dict(r) for r in rows])
