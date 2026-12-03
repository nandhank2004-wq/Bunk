import os
import re
import secrets
from datetime import timedelta

from flask import Flask, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC_OK = re.compile(r"^[A-Za-z0-9_.-]+\.(js|css|png|webmanifest)$")

from bl_errors import ApiError
import bl_db as db
from bl_config import Invalid


def create_app(overrides=None):
    app = Flask(__name__, static_folder=None)
    data_dir = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
    app.config.update(
        DATA_DIR=data_dir,
        COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") != "0",
        PUBLIC_URL=os.environ.get("PUBLIC_URL", "").rstrip("/"),
        SMTP_HOST=os.environ.get("SMTP_HOST", ""), SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USER=os.environ.get("SMTP_USER", ""), SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD", ""),
        SMTP_FROM=os.environ.get("SMTP_FROM", ""), SMTP_TLS=os.environ.get("SMTP_TLS", "1") != "0",
        BACKUP_EMAIL=os.environ.get("BACKUP_EMAIL", ""), BACKUP_KEEP=int(os.environ.get("BACKUP_KEEP", "30")),
        TRUST_PROXY=os.environ.get("TRUST_PROXY", "0") == "1",
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )
    app.config.update(overrides or {})
    app.config["DB_PATH"] = os.path.join(app.config["DATA_DIR"], "billing.sqlite3")
    db.init(app.config["DB_PATH"])
    if app.config["TRUST_PROXY"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    import bl_admin as admin, bl_auth as auth, bl_backup as backup, bl_records as records, bl_sales as sales
    auth.bootstrap_admin(app)
    for module in (auth, admin, sales, records):
        app.register_blueprint(module.bp)

    @app.before_request
    def open_db():
        if request.path.startswith("/api/"):
            g.db = db.connect(app.config["DB_PATH"])
            auth.load_session()
            auth.guard()

    @app.teardown_request
    def close_db(_exc):
        con = g.pop("db", None)
        if con is not None:
            con.close()

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; frame-src 'self' blob:; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
        if app.config["COOKIE_SECURE"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
            if g.get("user") is not None and request.method == "GET":
                backup.maybe_daily(app)
        return resp

    @app.errorhandler(ApiError)
    def api_error(e):
        return jsonify(error=e.message, code=e.code), e.status

    @app.errorhandler(Invalid)
    def invalid(e):
        return jsonify(error=str(e)), 400

    @app.errorhandler(Exception)
    def unexpected(e):
        if isinstance(e, HTTPException):
            message = "That upload is too large." if e.code == 413 else e.description
            return jsonify(error=message), e.code
        ref = secrets.token_hex(4)
        app.logger.exception("Unhandled error %s", ref)
        return jsonify(error=f"Something went wrong on the server. Nothing was changed. Reference: {ref}"), 500

    @app.get("/static/<name>")
    def static_file(name):
        # Only whitelisted web files are served; source code in this folder is never reachable.
        if not STATIC_OK.match(name) or not os.path.isfile(os.path.join(ROOT, name)):
            return jsonify(error="Not found."), 404
        resp = send_from_directory(ROOT, name)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/")
    def index():
        resp = send_from_directory(ROOT, "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    return app
