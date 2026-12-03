"""Invoices: calculation, numbering, history, editing and cancellation."""
import io
import json
import sqlite3

from flask import Blueprint, g, jsonify, request, send_file

from bl_errors import ApiError
import bl_auth as auth
import bl_db as db
import bl_pdf as pdf
from bl_util import (body, check_required, custom_values, decimal, integer, iso_date, like, litres, money,
                   round_div, settings, text, today)

bp = Blueprint("sales", __name__, url_prefix="/api")


# ---------------- numbering ----------------
def series_for(cfg, day):
    """Return (counter key, rendered prefix) for a bill date. {FY} is the April-March year."""
    y, m = int(day[:4]), int(day[5:7])
    start = y if m >= 4 else y - 1
    tokens = {"{FY}": f"{start % 100:02d}-{(start + 1) % 100:02d}", "{YYYY}": f"{y}", "{YY}": f"{y % 100:02d}", "{MM}": f"{m:02d}"}
    prefix = cfg["numbering"]["template"]
    for k, v in tokens.items():
        prefix = prefix.replace(k, v)
    reset = cfg["numbering"]["reset"]
    key = {"never": "all", "yearly": f"fy{start}", "monthly": f"m{day[:7]}"}[reset]
    return key, prefix


def peek_number(con, cfg, day):
    key, prefix = series_for(cfg, day)
    row = con.execute("SELECT next FROM counters WHERE series=?", (key,)).fetchone()
    n = row[0] if row else 1
    width = int(cfg["numbering"]["padding"])
    # Skip numbers already used (e.g. after the admin lowered the counter or changed the format).
    while con.execute("SELECT 1 FROM invoices WHERE number=?", (f"{prefix}{n:0{width}d}",)).fetchone():
        n += 1
    return key, n, f"{prefix}{n:0{width}d}"


# ---------------- calculation ----------------
def price_items(cfg, data, previous=None):
    rows = data.get("items")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise ApiError("Add at least one fuel line (maximum 20).")
    previous = previous or []
    old_fuels = {p["fuel_id"] for p in previous}
    out = []
    for raw in rows:
        if not isinstance(raw, dict):
            raise ApiError("Invalid fuel line.")
        fuel = g.db.execute("SELECT * FROM fuels WHERE id=?", (integer(raw.get("fuel_id"), "fuel"),)).fetchone()
        if not fuel or (not fuel["active"] and fuel["id"] not in old_fuels):
            raise ApiError("Choose an available fuel category.")
        rate = decimal(raw.get("rate"), 2, "Rate", maximum=100000)
        allowed = {fuel["price_paise"]} | {p["rate_paise"] for p in previous if p["fuel_id"] == fuel["id"]}
        if rate not in allowed and not auth.can("change_rate", cfg):
            raise ApiError(f"The {fuel['name']} price has changed or you may not edit rates. Check the rate and save again.", 409, "rate")
        mode = raw.get("by")
        if mode == "amount":  # customer asked for a rupee value; the amount is exact, litres are derived
            amount = decimal(raw.get("amount"), 2, "Amount")
            qty = round_div(amount * 1000, rate)
            if qty <= 0:
                raise ApiError("Amount is too small.")
        elif mode == "litres":
            qty = decimal(raw.get("litres"), 3, "Litres", maximum=1000000)
            amount = round_div(qty * rate, 1000)
            if amount <= 0:
                raise ApiError("Amount is too small.")
        else:
            raise ApiError("Enter litres or amount.")
        out.append({"fuel_id": fuel["id"], "fuel_name": fuel["name"], "qty_ml": qty, "rate_paise": rate, "amount_paise": amount})
    subtotal = sum(i["amount_paise"] for i in out)
    total = round_div(subtotal, 100) * 100 if cfg["numbering"]["round_off"] == "nearest" else subtotal
    if total <= 0:
        raise ApiError("The bill total must be at least one rupee.")
    return out, subtotal, total - subtotal, total


def link_records(name, vehicle):
    """Keep the customer and vehicle registers up to date from billing."""
    cid = None
    if name:
        row = g.db.execute("SELECT id FROM customers WHERE name=?", (name,)).fetchone()
        cid = row[0] if row else g.db.execute("INSERT INTO customers(name,created_at) VALUES(?,?)", (name, db.now_iso())).lastrowid
    if vehicle:
        row = g.db.execute("SELECT id, customer_id FROM vehicles WHERE number=?", (vehicle,)).fetchone()
        if not row:
            g.db.execute("INSERT INTO vehicles(number,customer_id,created_at) VALUES(?,?,?)", (vehicle, cid, db.now_iso()))
        elif row["customer_id"] is None and cid:
            g.db.execute("UPDATE vehicles SET customer_id=? WHERE id=?", (cid, row["id"]))
    return cid


def normalise_vehicle(v):
    return "".join(v.upper().split()).replace("-", "")


def parse_invoice(cfg, data, existing=None, previous_items=None):
    now = today(cfg).isoformat()
    day = iso_date(data.get("date") or (existing["date"] if existing else now))
    if day != (existing["date"] if existing else now) and not auth.can("change_date", cfg):
        raise ApiError("Your account cannot change the bill date. Refresh if the day has just changed.", 403)
    if day > now:
        raise ApiError("A bill cannot be dated in the future.")
    visible = {f["key"] for f in cfg["fields_invoice"] if f["visible"]}

    def value(key, limit):
        if key not in visible:
            return existing[key] if existing else ""
        return text(data, key, limit)

    name = " ".join(value("customer_name", 100).split())
    vehicle = normalise_vehicle(value("vehicle_number", 20))
    ref = value("payment_ref", 60)
    mode_key = str(data.get("payment_mode", ""))
    mode = next((m for m in cfg["payment_modes"] if m["key"] == mode_key and m["visible"]), None)
    if existing and existing["payment_mode"] == mode_key:
        mode = {"key": mode_key, "label": existing["payment_label"], "type": existing["payment_type"]}
    if not mode:
        raise ApiError("Choose a payment mode.")
    check_required(cfg, "fields_invoice", {"date": day, "customer_name": name, "vehicle_number": vehicle,
                                          "payment_ref": ref or ("-" if mode["type"] != "upi" else "")})
    if mode["type"] == "credit" and not name:
        raise ApiError("Customer name is required for a credit bill.")
    extra = custom_values(cfg, "fields_invoice", data, json.loads(existing["extra"]) if existing else None)
    items, subtotal, round_off, total = price_items(cfg, data, previous_items)
    return {"date": day, "customer_name": name, "vehicle_number": vehicle, "payment_mode": mode["key"],
            "payment_label": mode["label"], "payment_type": mode["type"], "payment_ref": ref,
            "subtotal_paise": subtotal, "round_paise": round_off, "total_paise": total,
            "extra": json.dumps(extra)}, items


def write_items(invoice_id, items):
    g.db.execute("DELETE FROM invoice_items WHERE invoice_id=?", (invoice_id,))
    for pos, i in enumerate(items):
        g.db.execute("INSERT INTO invoice_items(invoice_id,position,fuel_id,fuel_name,qty_ml,rate_paise,amount_paise) "
                     "VALUES(?,?,?,?,?,?,?)", (invoice_id, pos, i["fuel_id"], i["fuel_name"], i["qty_ml"], i["rate_paise"], i["amount_paise"]))


# ---------------- reading ----------------
def visible_clause(cfg=None):
    if auth.can("view_all_invoices", cfg):
        return "1=1", []
    return "i.created_by=?", [g.user["id"]]


def serialise(row, items):
    return {
        "id": row["id"], "number": row["number"], "date": row["date"], "customer_name": row["customer_name"],
        "vehicle_number": row["vehicle_number"], "payment_mode": row["payment_mode"], "payment_label": row["payment_label"],
        "payment_type": row["payment_type"], "payment_ref": row["payment_ref"], "subtotal": money(row["subtotal_paise"]),
        "round_off": money(row["round_paise"]), "total": money(row["total_paise"]), "status": row["status"],
        "cancel_reason": row["cancel_reason"], "extra": json.loads(row["extra"]), "version": row["version"],
        "created_by_name": row["created_by_name"], "created_at": row["created_at"],
        "fuels": ", ".join(dict.fromkeys(i["fuel_name"] for i in items)),
        "litres": litres(sum(i["qty_ml"] for i in items)),
        "items": [{"fuel_id": i["fuel_id"], "fuel_name": i["fuel_name"], "litres": litres(i["qty_ml"]),
                   "rate": money(i["rate_paise"]), "amount": money(i["amount_paise"])} for i in items],
    }


SELECT = ("SELECT i.*, COALESCE(NULLIF(u.full_name,''), u.username) AS created_by_name "
          "FROM invoices i JOIN users u ON u.id=i.created_by ")


def items_for(ids):
    out = {i: [] for i in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        q = f"SELECT * FROM invoice_items WHERE invoice_id IN ({','.join('?' * len(chunk))}) ORDER BY position"
        for r in g.db.execute(q, chunk):
            out[r["invoice_id"]].append(r)
    return out


def search(args, limit, offset=0):
    where, params = visible_clause()
    where = [where]
    q = (args.get("q") or "").strip()[:100]
    if q:
        where.append("(i.number LIKE ? ESCAPE '\\' OR i.customer_name LIKE ? ESCAPE '\\' OR i.vehicle_number LIKE ? ESCAPE '\\' "
                     "OR i.payment_ref LIKE ? ESCAPE '\\' OR i.extra LIKE ? ESCAPE '\\')")
        params += [like(q), like(q), like(normalise_vehicle(q)), like(q), like(q)]
    for arg, clause in (("from", "i.date>=?"), ("to", "i.date<=?")):
        if args.get(arg):
            where.append(clause)
            params.append(iso_date(args[arg]))
    if args.get("mode"):
        where.append("i.payment_mode=?")
        params.append(args["mode"])
    if args.get("status") in ("active", "cancelled"):
        where.append("i.status=?")
        params.append(args["status"])
    cond = " AND ".join(where)
    summary = g.db.execute(
        f"SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='active' THEN total_paise END),0) FROM invoices i WHERE {cond}", params).fetchone()
    rows = g.db.execute(f"{SELECT} WHERE {cond} ORDER BY i.date DESC, i.id DESC LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
    its = items_for([r["id"] for r in rows])
    return [serialise(r, its[r["id"]]) for r in rows], summary[0], summary[1]


def fetch(invoice_id):
    where, params = visible_clause()
    row = g.db.execute(f"{SELECT} WHERE i.id=? AND {where}", [invoice_id] + params).fetchone()
    if not row:
        raise ApiError("Bill not found.", 404)
    return row


@bp.get("/invoices")
def list_invoices():
    page = max(0, integer(request.args.get("page", 0), "page"))
    rows, count, total = search(request.args, 50, page * 50)
    return jsonify(invoices=rows, count=count, total=money(total), page=page, page_size=50)


@bp.get("/invoices/<int:invoice_id>")
def get_invoice(invoice_id):
    row = fetch(invoice_id)
    return jsonify(serialise(row, items_for([invoice_id])[invoice_id]))


@bp.get("/next-number")
def next_number():
    cfg = settings()
    day = iso_date(request.args.get("date") or today(cfg).isoformat())
    return jsonify(number=peek_number(g.db, cfg, day)[2])


@bp.post("/invoices")
def create_invoice():
    auth.require("create_invoice")
    data = body()
    request_id = text(data, "request_id", 64, True)
    try:
        with db.tx(g.db):
            # A repeated tap or a retry after a dropped connection must not create a second bill.
            dup = g.db.execute("SELECT id, number, created_by FROM invoices WHERE request_id=?", (request_id,)).fetchone()
            if dup:
                if dup["created_by"] != g.user["id"]:
                    raise ApiError("Duplicate request.", 409)
                return jsonify(id=dup["id"], number=dup["number"], duplicate=True)
            cfg = settings()
            record, items = parse_invoice(cfg, data)
            key, n, number = peek_number(g.db, cfg, record["date"])
            g.db.execute("INSERT INTO counters VALUES(?,?) ON CONFLICT(series) DO UPDATE SET next=excluded.next", (key, n + 1))
            now = db.now_iso()
            record.update(number=number, customer_id=link_records(record["customer_name"], record["vehicle_number"]),
                          business=json.dumps(cfg["business"]), created_by=g.user["id"], created_at=now,
                          updated_at=now, request_id=request_id)
            invoice_id = g.db.execute(
                f"INSERT INTO invoices({','.join(record)}) VALUES({','.join('?' * len(record))})", list(record.values())).lastrowid
            write_items(invoice_id, items)
            db.audit(g.db, g.user["id"], "invoice_created", f"{number} {money(record['total_paise'])}")
            db.bump(g.db)
    except sqlite3.IntegrityError:
        raise ApiError("Could not save the bill. Please try again.", 409)
    return jsonify(id=invoice_id, number=number), 201


def lock_for_change(invoice_id, data):
    row = fetch(invoice_id)
    if row["status"] != "active":
        raise ApiError("A cancelled bill cannot be changed.", 409)
    if integer(data.get("version"), "version") != row["version"]:
        raise ApiError("This bill was changed on another device. Reload it and try again.", 409, "stale")
    return row


@bp.put("/invoices/<int:invoice_id>")
def update_invoice(invoice_id):
    auth.require("edit_invoice")
    data = body()
    with db.tx(g.db):
        row = lock_for_change(invoice_id, data)
        cfg = settings()
        previous = items_for([invoice_id])[invoice_id]
        record, items = parse_invoice(cfg, data, row, previous)
        # The number never changes, so a new date must stay within the same numbering period.
        if series_for(cfg, record["date"])[0] != series_for(cfg, row["date"])[0]:
            raise ApiError("That date is in a different numbering period. Cancel this bill and make a new one.")
        record["customer_id"] = link_records(record["customer_name"], record["vehicle_number"])
        before = json.dumps(serialise(row, previous), default=str)
        sets = ",".join(f"{k}=?" for k in record)
        g.db.execute(f"UPDATE invoices SET {sets}, updated_at=?, version=version+1 WHERE id=?",
                     list(record.values()) + [db.now_iso(), invoice_id])
        write_items(invoice_id, items)
        db.audit(g.db, g.user["id"], "invoice_edited", f"{row['number']} previous: {before}")
        db.bump(g.db)
    return jsonify(id=invoice_id, number=row["number"])


@bp.post("/invoices/<int:invoice_id>/cancel")
def cancel_invoice(invoice_id):
    auth.require("cancel_invoice")
    data = body()
    reason = text(data, "reason", 200, True)
    with db.tx(g.db):
        row = lock_for_change(invoice_id, data)
        g.db.execute("UPDATE invoices SET status='cancelled', cancel_reason=?, updated_at=?, version=version+1 WHERE id=?",
                     (reason, db.now_iso(), invoice_id))
        db.audit(g.db, g.user["id"], "invoice_cancelled", f"{row['number']}: {reason}")
        db.bump(g.db)
    return jsonify(ok=True)


def logo_bytes():
    import base64
    data = db.get_setting(g.db, "logo")
    return base64.b64decode(data) if data else None


@bp.get("/invoices/<int:invoice_id>/pdf")
def invoice_pdf(invoice_id):
    row = fetch(invoice_id)
    inv = serialise(row, items_for([invoice_id])[invoice_id])
    cfg = settings()
    fuels = [r["name"] for r in g.db.execute("SELECT name FROM fuels WHERE active=1 ORDER BY position, id")]
    blob = pdf.bill(cfg, json.loads(row["business"]), inv, logo_bytes(), fuels)
    safe = "".join(c if c.isalnum() else "-" for c in inv["number"])
    return send_file(io.BytesIO(blob), mimetype="application/pdf", download_name=f"bill-{safe}.pdf",
                     as_attachment=request.args.get("download") == "1")


@bp.post("/preview-pdf")
def preview_pdf():
    """Render a sample bill using unsaved layout settings, for the admin's preview."""
    auth.require_admin()
    from bl_config import validate_section
    cfg = settings()
    for key, value in (body().get("changes") or {}).items():
        clean = validate_section(key, value)
        cfg[key] = {**cfg[key], **clean} if isinstance(clean, dict) else clean
    rows = g.db.execute("SELECT * FROM fuels WHERE active=1 ORDER BY position, id").fetchall()
    sample = [{"fuel_name": r["name"], "litres": "10.000", "rate": money(r["price_paise"] or 10000),
               "amount": money((r["price_paise"] or 10000) * 10)} for r in rows[:2]]
    sub = sum((r["price_paise"] or 10000) * 10 for r in rows[:2])
    tot = round_div(sub, 100) * 100
    extra = {f["key"]: "Sample" for f in cfg["fields_invoice"] if not f.get("builtin") and f["visible"]}
    inv = {"number": "SAMPLE-0001", "date": today(cfg).isoformat(), "customer_name": "Sample Customer",
           "vehicle_number": "TN00AA0000", "payment_label": "Cash", "payment_type": "cash", "payment_ref": "",
           "subtotal": money(sub), "round_off": money(tot - sub), "total": money(tot), "status": "active",
           "extra": extra, "items": sample}
    return send_file(io.BytesIO(pdf.bill(cfg, cfg["business"], inv, logo_bytes(), [r["name"] for r in rows])),
                     mimetype="application/pdf")
