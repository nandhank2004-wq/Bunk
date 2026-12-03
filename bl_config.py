"""Default interface/invoice configuration, plus merge and validation of admin overrides.

Only sections the admin has changed are stored. Lists of keyed items keep the admin's
order; built-in items can be hidden (not deleted) so they can always be restored.
"""
import copy
import re


class Invalid(ValueError):
    pass


def item(key, label, **kw):
    d = {"key": key, "label": label, "visible": True, "builtin": True}
    d.update(kw)
    return d


def cols(*pairs):
    return [item(k, v) for k, v in pairs]


def widget(key, label, kind, **kw):
    d = item(key, label, type=kind, metric="sales", period="today", fuel="", text="", size="small")
    d.update(kw)
    return d


def field(key, label, ftype="text", required=False, **kw):
    return item(key, label, type=ftype, required=required, options="", **kw)


DEFAULTS = {
    "business": {
        "name": "M/s. ARUL NANDI AGENCIES", "dealer_line": "Dealers: INDIAN OIL CORPORATION LTD.",
        "address": "", "phone": "", "gstin": "", "extra_line": "", "upi_id": "", "timezone": "Asia/Kolkata",
    },
    "theme": {"primary": "#0b2e6f", "accent": "#e8641b", "background": "#f3f5f9", "surface": "#ffffff",
              "text": "#18202f", "font": "system", "radius": "10", "density": "comfortable", "app_title": "Arul Nandi Billing"},
    "invoice": {
        "paper": "A5", "font": "DejaVu Sans", "font_size": "9", "ink": "#0b2e6f", "accent": "#e8641b",
        "border": True, "split_paise": True, "list_all_fuels": True, "show_logo": True, "logo_position": "left",
        "logo_width_mm": "18", "title_cash": "CASH BILL", "title_credit": "CREDIT BILL", "title_other": "CASH BILL",
        "cancelled_text": "CANCELLED", "number_label": "Bill No.", "date_label": "Date",
        "total_label": "TOTAL", "round_label": "Round off", "words_label": "In words", "rs_label": "Rs.", "ps_label": "P.",
        "footer_text": "E. & O.E.   Thank you. Visit again.", "customer_sign": "Customer's Signature",
        "dealer_sign": "For M/s. ARUL NANDI AGENCIES",
    },
    "invoice_blocks": [item(k, v, text="", align="center", bold=False) for k, v in [
        ("header", "Business header"), ("title", "Bill title"), ("meta", "Bill details"), ("items", "Fuel table"),
        ("words", "Amount in words"), ("payment", "Payment mode"), ("signatures", "Signatures"), ("footer", "Footer")]],
    "invoice_columns": [item("sno", "S.No", width="9"), item("fuel", "Particulars", width="35"),
                        item("litres", "Litres", width="18"), item("rate", "Rate", width="16"),
                        item("amount", "Amount", width="22")],
    "numbering": {"template": "AN/{FY}/", "padding": "4", "reset": "yearly", "round_off": "nearest"},
    "payment_modes": [item("cash", "Cash", type="cash"), item("credit", "Credit", type="credit"), item("upi", "UPI", type="upi")],
    "menu": [item(k, v, type="page", url="", roles=r, locked=(k == "settings")) for k, v, r in [
        ("dashboard", "Dashboard", "all"), ("new_invoice", "New Invoice", "all"), ("history", "Invoices", "all"),
        ("customers", "Customers", "all"), ("vehicles", "Vehicles", "all"), ("credit", "Cash & Credit", "all"),
        ("reports", "Reports", "all"), ("users", "Users", "admin"), ("settings", "Settings", "admin")]],
    "form_sections": [item("details", "Bill details", locked=True), item("items", "Fuel", locked=True),
                      item("payment", "Payment", locked=True)],
    "fields_invoice": [field("date", "Date", "date", True, locked=True), field("customer_name", "Customer name"),
                       field("vehicle_number", "Vehicle number"), field("payment_ref", "UPI / reference no.")],
    "fields_customer": [field("name", "Name", required=True, locked=True), field("phone", "Phone"),
                        field("address", "Address"), field("gstin", "GSTIN")],
    "fields_vehicle": [field("number", "Vehicle number", required=True, locked=True),
                       field("customer_name", "Owner / customer"), field("vehicle_type", "Vehicle type")],
    "table_history": cols(("number", "Bill No."), ("date", "Date"), ("customer_name", "Customer"),
                          ("vehicle_number", "Vehicle"), ("fuels", "Fuel"), ("litres", "Litres"),
                          ("payment_label", "Payment"), ("total", "Amount"), ("created_by_name", "Billed by"), ("status", "Status")),
    "table_recent": cols(("number", "Bill No."), ("customer_name", "Customer"), ("payment_label", "Payment"), ("total", "Amount")),
    "table_customers": cols(("name", "Name"), ("phone", "Phone"), ("address", "Address"), ("gstin", "GSTIN"), ("outstanding", "Outstanding")),
    "table_vehicles": cols(("number", "Vehicle number"), ("customer_name", "Customer"), ("vehicle_type", "Type")),
    "table_credit": cols(("name", "Customer"), ("phone", "Phone"), ("credit", "Credit billed"), ("paid", "Received"), ("outstanding", "Outstanding")),
    "table_daily": cols(("period", "Date"), ("bills", "Bills"), ("litres", "Litres"), ("cash", "Cash"), ("credit", "Credit"),
                        ("upi", "UPI"), ("other", "Other"), ("total", "Total sales"), ("received", "Credit received")),
    "table_monthly": cols(("period", "Month"), ("bills", "Bills"), ("litres", "Litres"), ("cash", "Cash"), ("credit", "Credit"),
                          ("upi", "UPI"), ("other", "Other"), ("total", "Total sales"), ("received", "Credit received")),
    "table_fuel": cols(("name", "Fuel"), ("litres", "Litres"), ("total", "Amount before round off")),
    "table_staff": cols(("name", "Billed by"), ("bills", "Bills"), ("total", "Total sales")),
    "reports": [item("daily", "Daily sales"), item("monthly", "Monthly sales"), item("fuel", "Fuel-wise sales"), item("staff", "Staff-wise sales")],
    "dashboard": [
        widget("today_sales", "Today's sales", "stat"), widget("today_litres", "Today's litres", "stat", metric="litres"),
        widget("today_bills", "Today's bills", "stat", metric="bills"), widget("today_cash", "Cash today", "stat", metric="cash"),
        widget("today_upi", "UPI today", "stat", metric="upi"), widget("today_credit", "Credit today", "stat", metric="credit"),
        widget("month_sales", "This month", "stat", period="month"),
        widget("outstanding", "Credit outstanding", "stat", metric="outstanding", period="all"),
        widget("trend", "Sales, last 14 days", "trend", size="wide"),
        widget("fuel_month", "Fuel sales this month", "fuel", period="month", size="wide"),
        widget("recent", "Recent bills", "recent", size="full")],
    "buttons_form": [item("save_print", "Save & Print", style="primary", locked=True, url=""),
                     item("save", "Save", style="secondary", url=""), item("clear", "Clear", style="plain", url=""),
                     item("add_row", "+ Add fuel line", style="plain", url="")],
    "buttons_invoice": [item("print", "Print", style="primary", url=""), item("pdf", "Download PDF", style="secondary", url=""),
                        item("share", "Share", style="secondary", url=""), item("edit", "Edit", style="plain", url=""),
                        item("cancel", "Cancel bill", style="danger", url=""), item("new", "New bill", style="plain", url="")],
    "buttons_list": [item("new", "+ New", style="primary", url=""), item("xlsx", "Export Excel", style="secondary", url=""),
                     item("pdf", "Export PDF", style="secondary", url="")],
    "permissions": {"create_invoice": True, "view_all_invoices": True, "edit_invoice": False, "cancel_invoice": False,
                    "change_rate": False, "change_date": False, "manage_customers": True, "view_credit": True,
                    "record_payment": False, "view_reports": False, "export": False},
    "security": {"idle_minutes": "60", "session_hours": "12"},
    "texts": {},
}

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CHOICES = {
    "theme.font": {"system", "serif", "rounded", "mono"}, "theme.density": {"comfortable", "compact"},
    "invoice.paper": {"A5", "A4", "thermal80"}, "invoice.font": {"DejaVu Sans", "Helvetica", "Times", "Courier"},
    "invoice.logo_position": {"left", "right", "center"}, "numbering.reset": {"never", "yearly", "monthly"},
    "numbering.round_off": {"nearest", "none"},
}
RANGES = {"theme.radius": (0, 24), "invoice.font_size": (7, 13), "invoice.logo_width_mm": (8, 50),
          "numbering.padding": (1, 10), "security.idle_minutes": (5, 1440), "security.session_hours": (1, 168)}
ITEM_CHOICES = {
    "style": {"primary", "secondary", "plain", "danger"}, "roles": {"all", "admin", "staff"},
    "align": {"left", "center", "right"}, "size": {"small", "wide", "full"},
    "period": {"today", "yesterday", "month", "fy", "all"},
    "metric": {"sales", "litres", "bills", "cash", "credit", "upi", "other", "received", "outstanding"},
}
# Which sections accept admin-added items, and what type those may be.
ADDABLE = {
    "invoice_blocks": {None}, "menu": {"link"}, "payment_modes": {"cash", "credit", "upi", "other"},
    "fields_invoice": {"text", "number", "date", "select"}, "fields_customer": {"text", "number", "date", "select"},
    "fields_vehicle": {"text", "number", "date", "select"}, "form_sections": {None},
    "dashboard": {"stat", "trend", "fuel", "recent", "note", "link"},
    "buttons_form": {None}, "buttons_invoice": {None}, "buttons_list": {None},
}
CUSTOM_TABLES = {"table_history": "fields_invoice", "table_recent": "fields_invoice",
                 "table_customers": "fields_customer", "table_vehicles": "fields_vehicle"}


def merge_list(default, stored):
    by_key = {d["key"]: d for d in default}
    out, seen = [], set()
    for s in stored:
        base = by_key.get(s["key"])
        out.append({**base, **s} if base else dict(s))
        seen.add(s["key"])
    out.extend(copy.deepcopy(d) for d in default if d["key"] not in seen)
    return out


def effective(stored):
    cfg = copy.deepcopy(DEFAULTS)
    for section, value in (stored or {}).items():
        if section not in cfg:
            continue
        if isinstance(cfg[section], list):
            cfg[section] = merge_list(cfg[section], value)
        elif section == "texts":
            cfg[section] = dict(value)
        else:
            cfg[section].update(value)
    # Custom fields automatically become available as table columns.
    for table, source in CUSTOM_TABLES.items():
        have = {c["key"] for c in cfg[table]}
        for f in cfg[source]:
            if not f.get("builtin") and f["key"] not in have:
                cfg[table].append({"key": f["key"], "label": f["label"], "visible": False, "builtin": False})
        valid = {c["key"] for c in DEFAULTS[table]} | {f["key"] for f in cfg[source] if not f.get("builtin")}
        cfg[table] = [c for c in cfg[table] if c["key"] in valid]
    return cfg


def _text(v, limit=500):
    if not isinstance(v, str):
        raise Invalid("Expected text.")
    if len(v) > limit:
        raise Invalid(f"Text is too long (maximum {limit} characters).")
    return v


def safe_url(v):
    v = _text(v).strip()
    if v and not (re.match(r"^https?://[^\s]+$", v, re.I) or re.match(r"^#/[a-z_0-9/]*$", v)):
        raise Invalid("Links must start with https://, http:// or #/")
    return v


def _check_scalar(path, default, v):
    if isinstance(default, bool):
        if not isinstance(v, bool):
            raise Invalid(f"{path} must be on or off.")
        return v
    v = _text(v)
    if path in CHOICES and v not in CHOICES[path]:
        raise Invalid(f"Unsupported value for {path}.")
    if path in RANGES:
        lo, hi = RANGES[path]
        if not v.isdigit() or not lo <= int(v) <= hi:
            raise Invalid(f"{path.split('.')[1].replace('_', ' ')} must be between {lo} and {hi}.")
    if isinstance(default, str) and COLOR_RE.match(default) and not COLOR_RE.match(v):
        raise Invalid(f"{path} must be a colour such as #0b2e6f.")
    return v


def validate_section(section, value):
    """Return a cleaned copy of one section, or raise Invalid."""
    if section not in DEFAULTS:
        raise Invalid("Unknown settings section.")
    default = DEFAULTS[section]
    if section == "texts":
        if not isinstance(value, dict) or len(value) > 1000:
            raise Invalid("Invalid wording list.")
        return {_text(k, 300): _text(v, 300) for k, v in value.items() if v.strip() and v != k}
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise Invalid("Invalid settings.")
        out = {}
        for k, v in value.items():
            if k not in default:
                raise Invalid(f"Unknown setting: {k}")
            out[k] = _check_scalar(f"{section}.{k}", default[k], v)
        if section == "business":
            if not out.get("name", "x").strip():
                raise Invalid("Business name is required.")
            if "timezone" in out:
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(out["timezone"])
                except Exception:
                    raise Invalid("Unknown time zone.")
        if section == "numbering":
            n = {**default, **out}
            t = n["template"]
            if not re.match(r"^[A-Za-z0-9 /_\-.{}#]{0,30}$", t) or re.search(r"[{}]", re.sub(r"\{(FY|YYYY|YY|MM)\}", "", t)):
                raise Invalid("Number prefix may use letters, digits, / - _ . # and {FY} {YYYY} {YY} {MM}.")
            if n["reset"] == "yearly" and "{FY}" not in t:
                raise Invalid("Yearly reset needs {FY} in the prefix so bill numbers stay unique.")
            if n["reset"] == "monthly" and not ("{MM}" in t and ("{YY}" in t or "{YYYY}" in t or "{FY}" in t)):
                raise Invalid("Monthly reset needs {MM} and a year in the prefix so bill numbers stay unique.")
        return out

    if not isinstance(value, list) or len(value) > 80:
        raise Invalid("Invalid list.")
    by_key = {d["key"]: d for d in default}
    out, seen = [], set()
    for raw in value:
        if not isinstance(raw, dict):
            raise Invalid("Invalid list entry.")
        key = raw.get("key", "")
        if not isinstance(key, str) or not KEY_RE.match(key) or key in seen:
            raise Invalid("Each entry needs a unique internal key.")
        seen.add(key)
        base = by_key.get(key)
        clean = {"key": key, "label": _text(raw.get("label", ""), 120),
                 "visible": bool(raw.get("visible", True)), "builtin": base is not None}
        if not clean["label"].strip():
            raise Invalid("Names cannot be blank.")
        if base is None:
            if section.startswith("table_"):
                if not key.startswith("cf_"):
                    raise Invalid("Add table columns by adding a custom field.")
            elif section not in ADDABLE:
                raise Invalid("Items cannot be added to this list.")
            elif section.startswith("fields_") and not key.startswith("cf_"):
                raise Invalid("Custom field keys must start with cf_.")
        for k in ("type", "url", "text", "width", "required", "options", "fuel", "bold",
                  "style", "roles", "align", "size", "period", "metric", "locked"):
            if k not in raw and not (base and k in base):
                continue
            v = raw.get(k, base.get(k) if base else None)
            if k == "locked":
                continue
            if k in ("required", "bold"):
                v = bool(v)
            elif k == "url":
                v = safe_url(v or "")
            elif k in ITEM_CHOICES:
                if v not in ITEM_CHOICES[k]:
                    raise Invalid(f"Unsupported {k}.")
            elif k == "type":
                if base:
                    v = base["type"]  # built-in item types are fixed
                elif v not in ADDABLE.get(section, set()):
                    raise Invalid("Unsupported type.")
            elif k == "width":
                if not str(v).isdigit() or not 4 <= int(v) <= 70:
                    raise Invalid("Column width must be between 4 and 70.")
                v = str(v)
            else:
                v = _text(str(v if v is not None else ""), 1000)
            clean[k] = v
        if base is None and section in ADDABLE and None not in ADDABLE[section] and clean.get("type") not in ADDABLE[section]:
            raise Invalid("Choose a type for the new item.")
        if base and base.get("locked"):
            clean["locked"] = True
            clean["visible"] = True
            if "required" in base:
                clean["required"] = base["required"]
            if section == "menu":
                clean["roles"] = base["roles"]
        if section == "menu" and key == "users":
            clean["roles"] = "admin"
        out.append(clean)
    if section == "payment_modes" and not any(m["visible"] for m in out):
        raise Invalid("Keep at least one payment mode switched on.")
    if section == "invoice_columns" and not any(c["visible"] and c["key"] == "amount" for c in out):
        raise Invalid("The Amount column must stay visible.")
    return out
