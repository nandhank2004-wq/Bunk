"""Customers, vehicles, credit ledger, dashboard, reports and exports."""
import io
import json
import re
import sqlite3
from datetime import date, timedelta

from flask import Blueprint, g, jsonify, request, send_file

from bl_errors import ApiError
import bl_auth as auth
import bl_db as db
import bl_exports as exports
from bl_sales import normalise_vehicle, search, visible_clause
from bl_util import body, check_required, custom_values, decimal, iso_date, like, litres, money, settings, text, today

bp = Blueprint("records", __name__, url_prefix="/api")

OUTSTANDING = """
 (SELECT COALESCE(SUM(total_paise),0) FROM invoices WHERE customer_id=c.id AND status='active' AND payment_type='credit') AS credit,
 (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE customer_id=c.id AND voided=0) AS paid
"""


def customer_rows(q=""):
    cfg = settings()
    pat = like(q.strip()[:100])
    money_visible = auth.can("view_credit", cfg)
    rows = g.db.execute(f"SELECT c.*, {OUTSTANDING} FROM customers c WHERE c.active=1 AND (c.name LIKE ? ESCAPE '\\' OR c.phone LIKE ? ESCAPE '\\' "
                        "OR c.extra LIKE ? ESCAPE '\\') ORDER BY c.name LIMIT 5000", (pat, pat, pat))
    out = []
    for r in rows:
        d = {"id": r["id"], "name": r["name"], "phone": r["phone"], "address": r["address"], "gstin": r["gstin"],
             "extra": json.loads(r["extra"])}
        if money_visible:
            d.update(credit=money(r["credit"]), paid=money(r["paid"]), outstanding=money(r["credit"] - r["paid"]))
        out.append(d)
    return out


def vehicle_rows(q=""):
    pat, veh = like(q.strip()[:100]), like(normalise_vehicle(q.strip()[:100]))
    rows = g.db.execute(
        "SELECT v.*, COALESCE(c.name,'') AS customer_name FROM vehicles v LEFT JOIN customers c ON c.id=v.customer_id "
        "WHERE v.active=1 AND (v.number LIKE ? ESCAPE '\\' OR c.name LIKE ? ESCAPE '\\' OR v.extra LIKE ? ESCAPE '\\') ORDER BY v.number LIMIT 5000", (veh, pat, pat))
    return [{"id": r["id"], "number": r["number"], "customer_name": r["customer_name"], "vehicle_type": r["vehicle_type"],
             "extra": json.loads(r["extra"])} for r in rows]


@bp.get("/suggest")
def suggest():
    """Names and vehicle numbers for autocomplete while billing (no balances)."""
    auth.require("create_invoice")
    return jsonify(customers=[r[0] for r in g.db.execute("SELECT name FROM customers WHERE active=1 ORDER BY name LIMIT 5000")],
                   vehicles=[{"number": v["number"], "customer_name": v["customer_name"]} for v in vehicle_rows()])


@bp.get("/customers")
def customers():
    auth.require("manage_customers")
    return jsonify(customers=customer_rows(request.args.get("q", "")))


@bp.post("/customers")
@bp.put("/customers/<int:cid>")
def save_customer(cid=None):
    auth.require("manage_customers")
    data = body()
    cfg = settings()
    try:
        with db.tx(g.db):
            old = g.db.execute("SELECT * FROM customers WHERE id=? AND active=1", (cid,)).fetchone() if cid else None
            if cid and not old:
                raise ApiError("Customer not found.", 404)
            visible = {f["key"] for f in cfg["fields_customer"] if f["visible"]}
            vals = {k: (text(data, k, 300) if k in visible else (old[k] if old else "")) for k in ("name", "phone", "address", "gstin")}
            vals["name"] = " ".join(vals["name"].split())
            check_required(cfg, "fields_customer", vals)
            vals["extra"] = json.dumps(custom_values(cfg, "fields_customer", data, json.loads(old["extra"]) if old else None))
            if cid:
                g.db.execute("UPDATE customers SET name=?,phone=?,address=?,gstin=?,extra=? WHERE id=?", (*vals.values(), cid))
            else:
                hidden = g.db.execute("SELECT id FROM customers WHERE name=? AND active=0", (vals["name"],)).fetchone()
                if hidden:
                    cid = hidden[0]
                    g.db.execute("UPDATE customers SET name=?,phone=?,address=?,gstin=?,extra=?,active=1 WHERE id=?", (*vals.values(), cid))
                else:
                    cid = g.db.execute("INSERT INTO customers(name,phone,address,gstin,extra,created_at) VALUES(?,?,?,?,?,?)",
                                       (*vals.values(), db.now_iso())).lastrowid
            db.audit(g.db, g.user["id"], "customer_saved", vals["name"])
            db.bump(g.db)
    except sqlite3.IntegrityError:
        raise ApiError("A customer with that name already exists.", 409)
    return jsonify(id=cid)


@bp.delete("/customers/<int:cid>")
def delete_customer(cid):
    auth.require_admin()
    with db.tx(g.db):
        r = g.db.execute(f"SELECT c.*, {OUTSTANDING} FROM customers c WHERE id=? AND active=1", (cid,)).fetchone()
        if not r:
            raise ApiError("Customer not found.", 404)
        if r["credit"] != r["paid"]:
            raise ApiError("This customer has an unsettled credit balance and cannot be removed.", 409)
        g.db.execute("UPDATE customers SET active=0 WHERE id=?", (cid,))
        db.audit(g.db, g.user["id"], "customer_removed", r["name"])
        db.bump(g.db)
    return jsonify(ok=True)


@bp.get("/vehicles")
def vehicles():
    auth.require("manage_customers")
    return jsonify(vehicles=vehicle_rows(request.args.get("q", "")))


@bp.post("/vehicles")
@bp.put("/vehicles/<int:vid>")
def save_vehicle(vid=None):
    auth.require("manage_customers")
    data = body()
    cfg = settings()
    try:
        with db.tx(g.db):
            old = g.db.execute("SELECT * FROM vehicles WHERE id=? AND active=1", (vid,)).fetchone() if vid else None
            if vid and not old:
                raise ApiError("Vehicle not found.", 404)
            visible = {f["key"] for f in cfg["fields_vehicle"] if f["visible"]}
            number = normalise_vehicle(text(data, "number", 20, True, "Vehicle number"))
            if not re.search(r"[A-Z0-9]", number):
                raise ApiError("Enter a vehicle number.")
            vtype = text(data, "vehicle_type", 60) if "vehicle_type" in visible else (old["vehicle_type"] if old else "")
            customer_id = old["customer_id"] if old else None
            owner = ""
            if "customer_name" in visible:
                owner = " ".join(text(data, "customer_name", 100).split())
                customer_id = None
                if owner:
                    row = g.db.execute("SELECT id FROM customers WHERE name=?", (owner,)).fetchone()
                    customer_id = row[0] if row else g.db.execute(
                        "INSERT INTO customers(name,created_at) VALUES(?,?)", (owner, db.now_iso())).lastrowid
                    g.db.execute("UPDATE customers SET active=1 WHERE id=?", (customer_id,))
            check_required(cfg, "fields_vehicle", {"number": number, "customer_name": owner, "vehicle_type": vtype})
            extra = json.dumps(custom_values(cfg, "fields_vehicle", data, json.loads(old["extra"]) if old else None))
            if not vid:
                hidden = g.db.execute("SELECT id FROM vehicles WHERE number=? AND active=0", (number,)).fetchone()
                vid = hidden[0] if hidden else None
            if vid:
                g.db.execute("UPDATE vehicles SET number=?,customer_id=?,vehicle_type=?,extra=?,active=1 WHERE id=?",
                             (number, customer_id, vtype, extra, vid))
            else:
                vid = g.db.execute("INSERT INTO vehicles(number,customer_id,vehicle_type,extra,created_at) VALUES(?,?,?,?,?)",
                                   (number, customer_id, vtype, extra, db.now_iso())).lastrowid
            db.audit(g.db, g.user["id"], "vehicle_saved", number)
            db.bump(g.db)
    except sqlite3.IntegrityError:
        raise ApiError("That vehicle number already exists.", 409)
    return jsonify(id=vid)


@bp.delete("/vehicles/<int:vid>")
def delete_vehicle(vid):
    auth.require_admin()
    with db.tx(g.db):
        if not g.db.execute("UPDATE vehicles SET active=0 WHERE id=? AND active=1", (vid,)).rowcount:
            raise ApiError("Vehicle not found.", 404)
        db.audit(g.db, g.user["id"], "vehicle_removed", vid)
        db.bump(g.db)
    return jsonify(ok=True)


# ---------------- credit ledger ----------------
def credit_rows(q=""):
    return [c for c in customer_rows(q) if c["credit"] != "0.00" or c["paid"] != "0.00"]


@bp.get("/credit")
def credit():
    auth.require("view_credit")
    rows = credit_rows(request.args.get("q", ""))
    total = sum(round(float(r["outstanding"]) * 100) for r in rows)
    return jsonify(customers=rows, outstanding=money(total))


@bp.get("/credit/<int:cid>")
def statement(cid):
    auth.require("view_credit")
    c = g.db.execute(f"SELECT c.*, {OUTSTANDING} FROM customers c WHERE id=?", (cid,)).fetchone()
    if not c:
        raise ApiError("Customer not found.", 404)
    entries = [(r["date"], 0, r["id"], {"date": r["date"], "kind": "bill", "ref": r["number"], "debit": r["total_paise"], "paid": 0})
               for r in g.db.execute("SELECT * FROM invoices WHERE customer_id=? AND status='active' AND payment_type='credit'", (cid,))]
    entries += [(r["date"], 1, r["id"], {"date": r["date"], "kind": "payment", "ref": f"{r['method']} {r['note']}".strip(),
                                        "debit": 0, "paid": r["amount_paise"], "payment_id": r["id"]})
                for r in g.db.execute("SELECT * FROM payments WHERE customer_id=? AND voided=0", (cid,))]
    balance, out = 0, []
    for *_, e in sorted(entries, key=lambda x: x[:3]):
        balance += e["debit"] - e["paid"]
        out.append({**e, "debit": money(e["debit"]) if e["debit"] else "", "paid": money(e["paid"]) if e["paid"] else "",
                    "balance": money(balance)})
    return jsonify(name=c["name"], outstanding=money(c["credit"] - c["paid"]), entries=out)


@bp.post("/credit/<int:cid>/payments")
def add_payment(cid):
    auth.require("view_credit")
    auth.require("record_payment")
    data = body()
    amount = decimal(data.get("amount"), 2, "Amount")
    method = text(data, "method", 40, True)
    note = text(data, "note", 200)
    request_id = text(data, "request_id", 64, True)
    cfg = settings()
    day = iso_date(data.get("date") or today(cfg).isoformat())
    if day > today(cfg).isoformat():
        raise ApiError("A payment cannot be dated in the future.")
    with db.tx(g.db):
        if g.db.execute("SELECT 1 FROM payments WHERE request_id=?", (request_id,)).fetchone():
            return jsonify(ok=True, duplicate=True)
        c = g.db.execute(f"SELECT c.*, {OUTSTANDING} FROM customers c WHERE id=?", (cid,)).fetchone()
        if not c:
            raise ApiError("Customer not found.", 404)
        if amount > c["credit"] - c["paid"]:
            raise ApiError(f"Amount is more than the outstanding balance of {money(c['credit'] - c['paid'])}.")
        g.db.execute("INSERT INTO payments(customer_id,date,amount_paise,method,note,created_by,created_at,request_id) "
                     "VALUES(?,?,?,?,?,?,?,?)", (cid, day, amount, method, note, g.user["id"], db.now_iso(), request_id))
        db.audit(g.db, g.user["id"], "payment_received", f"{c['name']} {money(amount)} {method}")
        db.bump(g.db)
    return jsonify(ok=True), 201


@bp.post("/payments/<int:pid>/void")
def void_payment(pid):
    auth.require_admin()
    with db.tx(g.db):
        if not g.db.execute("UPDATE payments SET voided=1 WHERE id=? AND voided=0", (pid,)).rowcount:
            raise ApiError("Payment not found.", 404)
        db.audit(g.db, g.user["id"], "payment_voided", pid)
        db.bump(g.db)
    return jsonify(ok=True)


# ---------------- reports ----------------
def aggregate(start, end, group):
    """group: 'day' or 'month'. Cancelled bills are always excluded."""
    where, params = visible_clause()
    size = 10 if group == "day" else 7
    base = f"i.status='active' AND i.date BETWEEN ? AND ? AND {where}"
    p = [start, end] + params
    rows = {}

    def row(k):
        return rows.setdefault(k, {"period": k, "bills": 0, "litres": 0, "cash": 0, "credit": 0, "upi": 0, "other": 0,
                                   "total": 0, "received": 0})
    for r in g.db.execute(f"SELECT substr(i.date,1,{size}) k, payment_type t, COUNT(*) n, SUM(total_paise) s "
                          f"FROM invoices i WHERE {base} GROUP BY k,t", p):
        d = row(r["k"])
        d["bills"] += r["n"]
        d[r["t"]] += r["s"]
        d["total"] += r["s"]
    for r in g.db.execute(f"SELECT substr(i.date,1,{size}) k, SUM(x.qty_ml) q FROM invoices i JOIN invoice_items x "
                          f"ON x.invoice_id=i.id WHERE {base} GROUP BY k", p):
        row(r["k"])["litres"] += r["q"]
    if auth.can("view_credit"):
        for r in g.db.execute(f"SELECT substr(date,1,{size}) k, SUM(amount_paise) s FROM payments "
                              "WHERE voided=0 AND date BETWEEN ? AND ? GROUP BY k", (start, end)):
            row(r["k"])["received"] += r["s"]
    return [rows[k] for k in sorted(rows)]


def present(d):
    return {k: (litres(v) if k == "litres" else money(v) if k in ("cash", "credit", "upi", "other", "total", "received") else v)
            for k, v in d.items()}


def breakdown(start, end):
    where, params = visible_clause()
    p = [start, end] + params
    base = f"i.status='active' AND i.date BETWEEN ? AND ? AND {where}"
    fuel = [{"name": r["name"], "litres": litres(r["q"]), "total": money(r["s"])} for r in g.db.execute(
        "SELECT f.name, SUM(x.qty_ml) q, SUM(x.amount_paise) s FROM invoices i JOIN invoice_items x ON x.invoice_id=i.id "
        f"JOIN fuels f ON f.id=x.fuel_id WHERE {base} GROUP BY f.id ORDER BY f.position", p)]
    staff = [{"name": r["name"], "bills": r["n"], "total": money(r["s"])} for r in g.db.execute(
        "SELECT COALESCE(NULLIF(u.full_name,''),u.username) name, COUNT(*) n, SUM(total_paise) s FROM invoices i "
        f"JOIN users u ON u.id=i.created_by WHERE {base} GROUP BY u.id ORDER BY s DESC", p)]
    return fuel, staff


def report_data(kind, start, end):
    if kind in ("daily", "monthly"):
        return [present(r) for r in aggregate(start, end, "day" if kind == "daily" else "month")]
    if kind in ("fuel", "staff"):
        return breakdown(start, end)[0 if kind == "fuel" else 1]
    raise ApiError("Unknown report.", 404)


def date_range():
    cfg = settings()
    t = today(cfg)
    start = iso_date(request.args.get("from") or t.replace(day=1).isoformat(), "From date")
    end = iso_date(request.args.get("to") or t.isoformat(), "To date")
    if start > end:
        raise ApiError("From date is after To date.")
    return start, end


def require_report(kind):
    auth.require("view_reports")
    if not any(r["key"] == kind and r["visible"] for r in settings()["reports"]):
        raise ApiError("That report is switched off.", 404)


@bp.get("/reports/<kind>")
def report(kind):
    require_report(kind)
    start, end = date_range()
    rows = report_data(kind, start, end)
    totals = aggregate(start, end, "month")
    summed = {k: sum(r[k] for r in totals) for k in ("bills", "litres", "cash", "credit", "upi", "other", "total", "received")}
    return jsonify(rows=rows, totals=present(summed), **{"from": start, "to": end})


@bp.get("/dashboard")
def dashboard():
    cfg = settings()
    t = today(cfg)
    fy = date(t.year if t.month >= 4 else t.year - 1, 4, 1)
    ranges = {"today": (t, t), "yesterday": (t - timedelta(1), t - timedelta(1)), "month": (t.replace(day=1), t),
              "fy": (fy, t), "all": (date(2000, 1, 1), t)}
    cache, out = {}, {}

    def totals(period):
        if period not in cache:
            a, b = ranges[period]
            rows = aggregate(a.isoformat(), b.isoformat(), "month")
            cache[period] = {k: sum(r[k] for r in rows) for k in ("bills", "litres", "cash", "credit", "upi", "other", "total", "received")}
        return cache[period]

    for w in cfg["dashboard"]:
        if not w["visible"]:
            continue
        a, b = (x.isoformat() for x in ranges[w.get("period", "today")])
        if w["type"] == "stat":
            m = w["metric"]
            if m in ("outstanding", "received") and not auth.can("view_credit", cfg):
                continue
            if m == "outstanding":
                s = g.db.execute("SELECT (SELECT COALESCE(SUM(total_paise),0) FROM invoices WHERE status='active' AND "
                                 "payment_type='credit') - (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE voided=0)").fetchone()[0]
                out[w["key"]] = {"value": money(s), "unit": "money"}
                continue
            s = totals(w["period"])["total" if m == "sales" else m]
            unit = "litres" if m == "litres" else "count" if m == "bills" else "money"
            out[w["key"]] = {"value": litres(s) if unit == "litres" else s if unit == "count" else money(s), "unit": unit}
        elif w["type"] == "trend":
            first = t - timedelta(13)
            by = {r["period"]: r["total"] for r in aggregate(first.isoformat(), t.isoformat(), "day")}
            out[w["key"]] = [{"label": (first + timedelta(i)).isoformat(), "value": money(by.get((first + timedelta(i)).isoformat(), 0))}
                             for i in range(14)]
        elif w["type"] == "fuel":
            out[w["key"]] = breakdown(a, b)[0]
        elif w["type"] == "recent":
            out[w["key"]] = search({}, 8)[0]
    return jsonify(widgets=out)


# ---------------- exports ----------------
@bp.get("/export/<kind>.<fmt>")
def export(kind, fmt):
    auth.require("export")
    cfg = settings()
    if fmt not in ("xlsx", "pdf"):
        raise ApiError("Unknown export format.", 404)
    subtitle = ""
    if kind == "invoices":
        rows, count, total = search(request.args, 20001)
        if count > 20000:
            raise ApiError("Too many bills for one file. Narrow the date range.")
        if fmt == "pdf" and count > 5000:
            raise ApiError("PDF export is limited to 5,000 bills. Use Excel or narrow the date range.")
        table, title = "table_history", "Bills"
        subtitle = f"{count} bills. Total of active bills: {money(total)}"
        if request.args.get("from") or request.args.get("to"):
            subtitle += f". Period: {request.args.get('from') or 'start'} to {request.args.get('to') or 'today'}"
    elif kind in ("customers", "vehicles"):
        auth.require("manage_customers")
        rows = (customer_rows if kind == "customers" else vehicle_rows)(request.args.get("q", ""))
        table, title = f"table_{kind}", kind.capitalize()
    elif kind == "credit":
        auth.require("view_credit")
        rows, table, title = credit_rows(request.args.get("q", "")), "table_credit", "Credit outstanding"
    elif kind in ("daily", "monthly", "fuel", "staff"):
        require_report(kind)
        start, end = date_range()
        rows, table = report_data(kind, start, end), f"table_{kind}"
        title = next(r["label"] for r in cfg["reports"] if r["key"] == kind)
        subtitle = f"{start} to {end}"
    else:
        raise ApiError("Unknown export.", 404)
    columns = [c for c in cfg[table] if c["visible"] and not (c["key"] == "outstanding" and not auth.can("view_credit", cfg))]
    if not columns:
        raise ApiError("All columns are hidden for this table.")
    data = [[r.get(c["key"], r.get("extra", {}).get(c["key"], "")) for c in columns] for r in rows]
    numeric = {"total", "litres", "bills", "cash", "credit", "upi", "other", "received", "paid", "outstanding"}
    flags = [c["key"] in numeric for c in columns]
    make = exports.xlsx if fmt == "xlsx" else exports.pdf
    blob = make(cfg["business"]["name"], title, subtitle, [c["label"] for c in columns], data, flags)
    mime = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if fmt == "xlsx" else "application/pdf")
    db.audit(g.db, g.user["id"], "export", f"{kind}.{fmt}")
    return send_file(io.BytesIO(blob), mimetype=mime, as_attachment=True,
                     download_name=f"{kind}-{today(cfg).isoformat()}.{fmt}")
