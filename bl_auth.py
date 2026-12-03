import hashlib
import os
import secrets
import threading
import time

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from bl_errors import ApiError
import bl_db as db
import bl_mail as mail
from bl_util import body, settings, text

bp = Blueprint("auth", __name__, url_prefix="/api")
COOKIE = "an_session"
# Reachable without being signed in. Everything else under /api/ requires a session.
PUBLIC = {"/api/session", "/api/login", "/api/forgot", "/api/reset"}
DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def check_password_rules(pw, username=""):
    if len(pw) < 10 or len(pw) > 128:
        raise ApiError("Password must be 10 to 128 characters.")
    if not (any(c.isalpha() for c in pw) and any(not c.isalpha() for c in pw)):
        raise ApiError("Password needs letters and at least one number or symbol.")
    if username and username.lower() in pw.lower():
        raise ApiError("Password must not contain the username.")


def create_user(con, username, password, role, full_name="", email="", must_change=True):
    cur = con.execute(
        "INSERT INTO users(username,full_name,email,role,password_hash,must_change,created_at) VALUES(?,?,?,?,?,?,?)",
        (username, full_name, email, role, generate_password_hash(password), int(must_change), db.now_iso()))
    return cur.lastrowid


def set_password(con, user_id, password, must_change, keep_session=None):
    con.execute("UPDATE users SET password_hash=?, must_change=?, failed=0, locked_until=0 WHERE id=?",
                (generate_password_hash(password), int(must_change), user_id))
    con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", (user_id, keep_session or ""))
    con.execute("UPDATE resets SET used=1 WHERE user_id=?", (user_id,))


def bootstrap_admin(app):
    """Create the first admin from environment variables, only when there are no users."""
    name, pw = os.environ.get("ADMIN_USERNAME"), os.environ.get("ADMIN_PASSWORD")
    if not (name and pw):
        return
    con = db.connect(app.config["DB_PATH"])
    try:
        with db.tx(con):
            if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                check_password_rules(pw, name)
                create_user(con, name.strip(), pw, "admin", "Administrator", os.environ.get("ADMIN_EMAIL", ""), must_change=False)
    finally:
        con.close()


def load_session():
    g.user = g.session = None
    token = request.cookies.get(COOKIE)
    if not token:
        return
    row = g.db.execute(
        "SELECT s.*, u.username, u.full_name, u.email, u.role, u.must_change, u.active FROM sessions s "
        "JOIN users u ON u.id=s.user_id WHERE token_hash=?", (digest(token),)).fetchone()
    if not row:
        return
    sec = settings()["security"]
    now = time.time()
    if (not row["active"] or now - row["last_seen"] > int(sec["idle_minutes"]) * 60
            or now - row["created"] > int(sec["session_hours"]) * 3600):
        g.db.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
        return
    # Background sync polls must not keep an unattended screen signed in.
    if request.path != "/api/sync" and now - row["last_seen"] > 15:
        g.db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, row["token_hash"]))
    g.session = row
    g.user = {"id": row["user_id"], "username": row["username"], "full_name": row["full_name"],
              "email": row["email"], "role": row["role"], "must_change": bool(row["must_change"])}


def guard():
    if request.method not in ("GET", "HEAD"):
        # A custom header cannot be sent cross-site without CORS permission, which we never grant.
        if request.headers.get("X-Requested-With") != "billing":
            raise ApiError("Request blocked.", 403)
    if request.path in PUBLIC:
        return
    if g.user is None:
        raise ApiError("Please sign in.", 401, "signed_out")
    if request.method not in ("GET", "HEAD") and not secrets.compare_digest(
            request.headers.get("X-CSRF-Token", "").encode(), g.session["csrf"].encode()):
        raise ApiError("Your session changed. Refresh the page and try again.", 403)
    if g.user["must_change"] and request.path not in ("/api/password", "/api/logout"):
        raise ApiError("Set a new password first.", 403, "must_change")


def require_admin():
    if g.user["role"] != "admin":
        raise ApiError("Only an admin can do this.", 403)


def can(permission, cfg=None):
    return g.user["role"] == "admin" or bool((cfg or settings())["permissions"].get(permission))


def require(permission):
    if not can(permission):
        raise ApiError("Your account does not have permission to do this.", 403)


def throttle(key, limit, window):
    now = time.time()
    with db.tx(g.db):
        g.db.execute("DELETE FROM throttle WHERE at<?", (now - 86400,))
        n = g.db.execute("SELECT COUNT(*) FROM throttle WHERE key=? AND at>?", (key, now - window)).fetchone()[0]
        if n < limit:
            g.db.execute("INSERT INTO throttle VALUES(?,?)", (key, now))
    if n >= limit:
        raise ApiError("Too many attempts. Wait a while and try again.", 429)


@bp.get("/session")
def session_info():
    business = settings()["business"]["name"]
    theme = settings()["theme"]
    return jsonify(user=g.user, csrf=g.session["csrf"] if g.session else None,
                   public={"business": business, "theme": theme, "texts": settings()["texts"]})


@bp.post("/login")
def login():
    data = body()
    username, password = text(data, "username", 80), str(data.get("password", ""))[:128]
    throttle(f"login:{request.remote_addr}", 30, 900)
    row = g.db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    now = time.time()
    ok = check_password_hash(row["password_hash"] if row else DUMMY_HASH, password)
    if row and row["locked_until"] > now:
        raise ApiError("Too many wrong passwords. This account is locked for up to 15 minutes.", 429)
    if not row or not ok or not row["active"]:
        if row and not ok:
            failed = row["failed"] + 1
            g.db.execute("UPDATE users SET failed=?, locked_until=? WHERE id=?",
                         (0 if failed >= 5 else failed, now + 900 if failed >= 5 else 0, row["id"]))
        raise ApiError("Wrong username or password.", 401)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with db.tx(g.db):
        if g.session:
            g.db.execute("DELETE FROM sessions WHERE token_hash=?", (g.session["token_hash"],))
        g.db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)", (digest(token), row["id"], csrf, now, now))
        g.db.execute("UPDATE users SET failed=0, locked_until=0, last_login=? WHERE id=?", (db.now_iso(), row["id"]))
        db.audit(g.db, row["id"], "login")
    resp = jsonify(ok=True)
    resp.set_cookie(COOKIE, token, httponly=True, secure=current_app.config["COOKIE_SECURE"], samesite="Lax", path="/")
    return resp


@bp.post("/logout")
def logout():
    g.db.execute("DELETE FROM sessions WHERE token_hash=?", (g.session["token_hash"],))
    resp = jsonify(ok=True)
    resp.delete_cookie(COOKIE, path="/")
    return resp


@bp.post("/password")
def change_password():
    data = body()
    throttle(f"pw:{g.user['id']}", 8, 900)
    row = g.db.execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
    if not check_password_hash(row[0], str(data.get("current", ""))[:128]):
        raise ApiError("Current password is wrong.")
    new = str(data.get("new", ""))
    check_password_rules(new, g.user["username"])
    if new == data.get("current"):
        raise ApiError("Choose a different password.")
    with db.tx(g.db):
        set_password(g.db, g.user["id"], new, False, g.session["token_hash"])
        db.audit(g.db, g.user["id"], "password_changed")
    return jsonify(ok=True)


def new_reset_token(con, user_id, minutes=30):
    token = secrets.token_urlsafe(32)
    con.execute("UPDATE resets SET used=1 WHERE user_id=?", (user_id,))
    con.execute("INSERT INTO resets VALUES(?,?,?,0)", (digest(token), user_id, time.time() + minutes * 60))
    return token


@bp.post("/forgot")
def forgot():
    username = text(body(), "username", 80, True)
    throttle(f"forgot:{request.remote_addr}", 6, 3600)
    app = current_app._get_current_object()
    email_works = mail.configured(app) and bool(app.config["PUBLIC_URL"])
    row = g.db.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if row:
        recent = g.db.execute("SELECT COUNT(*) FROM throttle WHERE key=? AND at>?",
                              (f"forgotuser:{row['id']}", time.time() - 3600)).fetchone()[0]
        if recent < 3:
            g.db.execute("INSERT INTO throttle VALUES(?,?)", (f"forgotuser:{row['id']}", time.time()))
            if email_works and row["email"]:
                # The link uses the configured address, never the request's Host header.
                with db.tx(g.db):
                    token = new_reset_token(g.db, row["id"])
                link = f"{app.config['PUBLIC_URL']}/#/reset/{token}"
                to = row["email"]

                def deliver():
                    try:
                        mail.send(app, to, "Password reset", f"Use this link within 30 minutes to set a new password:\n\n{link}\n\n"
                                  "If you did not ask for this, ignore this message.")
                    except Exception:
                        app.logger.exception("Could not send reset email")
                threading.Thread(target=deliver, daemon=True).start()
            if not g.db.execute("SELECT 1 FROM reset_requests WHERE user_id=? AND done=0", (row["id"],)).fetchone():
                g.db.execute("INSERT INTO reset_requests(user_id,at) VALUES(?,?)", (row["id"], db.now_iso()))
                db.bump(g.db)
    msg = ("If that account exists, your admin has been notified."
           + (" If it has an email address, a reset link has also been sent." if email_works else
              " Ask the admin for a one-time reset link."))
    return jsonify(ok=True, message=msg)


@bp.post("/reset")
def reset():
    data = body()
    throttle(f"reset:{request.remote_addr}", 15, 3600)
    token = text(data, "token", 100, True)
    new = str(data.get("new", ""))
    with db.tx(g.db):
        row = g.db.execute(
            "SELECT r.user_id, u.username FROM resets r JOIN users u ON u.id=r.user_id "
            "WHERE r.token_hash=? AND r.used=0 AND r.expires>? AND u.active=1", (digest(token), time.time())).fetchone()
        if not row:
            raise ApiError("This reset link has expired or was already used.")
        check_password_rules(new, row["username"])
        set_password(g.db, row["user_id"], new, False)
        g.db.execute("UPDATE reset_requests SET done=1 WHERE user_id=?", (row["user_id"],))
        db.audit(g.db, row["user_id"], "password_reset")
    return jsonify(ok=True)
