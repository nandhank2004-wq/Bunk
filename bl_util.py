import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import g, request

from bl_errors import ApiError
import bl_config as config
import bl_db as db


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Invalid request.")
    return data


def text(data, key, limit=200, required=False, label=None):
    v = data.get(key, "")
    v = "" if v is None else str(v).strip()
    if required and not v:
        raise ApiError(f"{label or key.replace('_', ' ').capitalize()} is required.")
    if len(v) > limit:
        raise ApiError(f"{label or key} is too long.")
    return v


def integer(v, label="value"):
    try:
        if isinstance(v, bool):
            raise ValueError
        n = int(v)
    except (TypeError, ValueError):
        raise ApiError(f"Invalid {label}.")
    if not -10**15 < n < 10**15:
        raise ApiError(f"Invalid {label}.")
    return n


def decimal(v, places, label, allow_zero=False, maximum=Decimal("100000000")):
    """Parse a user-entered number into an integer count of 10**-places units."""
    try:
        raw = str(v).strip()
        if not re.fullmatch(r"[0-9]+\.?[0-9]*|\.[0-9]+", raw):  # plain digits only: no exponents, signs, NaN or non-ASCII digits
            raise InvalidOperation
        d = Decimal(raw)
        if not d.is_finite() or d < 0 or d > maximum or (d == 0 and not allow_zero):
            raise InvalidOperation
        scaled = d.scaleb(places)
        if scaled != scaled.to_integral_value():
            raise ApiError(f"{label} can have at most {places} decimal places.")
    except (InvalidOperation, ValueError):
        raise ApiError(f"Enter a valid {label.lower()}.")
    return int(scaled)


def round_div(n, d):
    return int((Decimal(n) / Decimal(d)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def money(paise):
    sign, paise = ("-" if paise < 0 else ""), abs(paise)
    return f"{sign}{paise // 100}.{paise % 100:02d}"


def litres(ml):
    return f"{ml // 1000}.{ml % 1000:03d}"


def settings(con=None):
    return config.effective(db.get_setting(con or g.db, "config", {}))


def today(cfg):
    return datetime.now(ZoneInfo(cfg["business"]["timezone"])).date()


def iso_date(v, label="Date"):
    try:
        d = date.fromisoformat(str(v))
        if not 2000 <= d.year <= 2100:
            raise ValueError
    except ValueError:
        raise ApiError(f"{label} is not a valid date.")
    return d.isoformat()


def custom_values(cfg, section, data, existing=None):
    """Validate admin-defined fields. Values of hidden fields are preserved."""
    out = dict(existing or {})
    incoming = data.get("extra") or {}
    if not isinstance(incoming, dict):
        raise ApiError("Invalid custom fields.")
    for f in cfg[section]:
        if f.get("builtin") or not f["visible"]:
            continue
        v = text(incoming, f["key"], 300, f.get("required"), f["label"])
        if v:
            if f["type"] == "number":
                try:
                    if not Decimal(v).is_finite():
                        raise InvalidOperation
                except InvalidOperation:
                    raise ApiError(f"{f['label']} must be a number.")
            elif f["type"] == "date":
                iso_date(v, f["label"])
            elif f["type"] == "select":
                if v not in [o.strip() for o in f.get("options", "").split(",") if o.strip()]:
                    raise ApiError(f"Choose a valid {f['label']}.")
        out[f["key"]] = v
    return out


def check_required(cfg, section, values):
    for f in cfg[section]:
        if f.get("builtin") and f["visible"] and f.get("required") and not values.get(f["key"]):
            raise ApiError(f"{f['label']} is required.")


def like(term):
    """Escape a search term for use with LIKE ... ESCAPE '\\' so % and _ match literally."""
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
