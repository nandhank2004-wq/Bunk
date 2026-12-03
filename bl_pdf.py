"""Bill and report PDFs. The bill follows the traditional pre-printed fuel-bill layout and
is driven entirely by the admin's invoice settings (blocks, columns, wording, fonts, colours)."""
import io
import os
from datetime import date

from reportlab.lib.colors import HexColor, black
from reportlab.lib.pagesizes import A4, A5
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONT_DIR = os.path.dirname(os.path.abspath(__file__))
pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(FONT_DIR, "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf")))
FONTS = {"DejaVu Sans": ("DejaVu", "DejaVu-Bold"), "Helvetica": ("Helvetica", "Helvetica-Bold"),
         "Times": ("Times-Roman", "Times-Bold"), "Courier": ("Courier", "Courier-Bold")}

ONES = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split()
TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_100(n):
    return ONES[n] if n < 20 else TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")


def _below_1000(n):
    s = ""
    if n >= 100:
        s = ONES[n // 100] + " Hundred" + (" and " if n % 100 else "")
    return s + (_below_100(n % 100) if n % 100 else "")


def words(paise):
    """Indian-system amount in words, e.g. 'Rupees One Thousand Two Hundred Only'."""
    rupees, ps = divmod(abs(int(paise)), 100)
    parts = []
    for div, name in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand")):
        q, rupees = divmod(rupees, div)
        if q:
            parts.append(f"{_below_100(q) if q < 100 else _below_1000(q)} {name}")
    if rupees or not parts:
        parts.append(_below_1000(rupees) if rupees else "Zero")
    out = " ".join(parts) + " Rupees"
    if ps:
        out += f" and {_below_100(ps)} Paise"
    return out + " Only"


def fmt_date(iso):
    try:
        return date.fromisoformat(iso).strftime("%d-%m-%Y")
    except ValueError:
        return iso


def split_rs(amount):
    r, _, p = amount.partition(".")
    return r, p or "00"


def _fit(c, text, font, size, width):
    while size > 5 and c.stringWidth(text, font, size) > width:
        size -= 0.25
    if c.stringWidth(text, font, size) > width:
        while text and c.stringWidth(text + "…", font, size) > width:
            text = text[:-1]
        text += "…"
    return text, size


def bill(cfg, business, inv, logo, fuels):
    inv_cfg = cfg["invoice"]
    reg, bold = FONTS[inv_cfg["font"]]
    ink, accent = HexColor(inv_cfg["ink"]), HexColor(inv_cfg["accent"])
    base = float(inv_cfg["font_size"])
    paper = inv_cfg["paper"]
    narrow = paper == "thermal80"
    cols = [c for c in cfg["invoice_columns"] if c["visible"] and not (narrow and c["key"] == "sno")]
    blocks = [b for b in cfg["invoice_blocks"] if b["visible"]]
    items = inv["items"]
    cancelled = inv["status"] == "cancelled"

    lines = [dict(i) for i in items]
    if inv_cfg["list_all_fuels"]:
        seen = {i["fuel_name"] for i in items}
        lines += [{"fuel_name": f, "litres": "", "rate": "", "amount": ""} for f in fuels if f not in seen]
    row_h = 6.2 * mm
    if paper == "thermal80":
        W, H = 80 * mm, (150 + len(lines) * 7 + 20 * len(inv["extra"])) * mm
        margin = 4 * mm
    else:
        W, H = A5 if paper == "A5" else A4
        margin = 9 * mm
        used = 95 * mm + len(lines) * row_h
        if used > H - 2 * margin:
            row_h = max(4.2 * mm, (H - 2 * margin - 95 * mm) / len(lines))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle(f"Bill {inv['number']}")
    c.setAuthor(business["name"])
    x0, x1, inner = margin, W - margin, W - 2 * margin
    y = H - margin
    if inv_cfg["border"]:
        c.setStrokeColor(ink)
        c.setLineWidth(1.2)
        c.rect(x0 - 2 * mm, margin - 2 * mm, inner + 4 * mm, H - 2 * margin + 4 * mm)
        c.setLineWidth(0.4)
        c.rect(x0 - 1 * mm, margin - 1 * mm, inner + 2 * mm, H - 2 * margin + 2 * mm)
    c.setStrokeColor(ink)

    def centered(text, font, size, color=ink, dy=0, align="center"):
        nonlocal y
        text, size = _fit(c, text, font, size, inner)
        c.setFont(font, size)
        c.setFillColor(color)
        {"center": c.drawCentredString, "left": c.drawString, "right": c.drawRightString}[align](
            {"center": W / 2, "left": x0, "right": x1}[align], y - size * 0.9, text)
        y -= size * 1.35 + dy

    for b in blocks:
        key, align = b["key"], b.get("align", "center")
        weight = bold if b.get("bold") else reg
        if key == "header":
            top = y
            lw = float(inv_cfg["logo_width_mm"]) * mm
            img = None
            if logo and inv_cfg["show_logo"]:
                img = ImageReader(io.BytesIO(logo))
                iw, ih = img.getSize()
                lh = lw * ih / iw
                stacked = inv_cfg["logo_position"] == "center" or narrow
                lx = W / 2 - lw / 2 if stacked else {"left": x0, "right": x1 - lw}[inv_cfg["logo_position"]]
                c.drawImage(img, lx, y - lh, lw, lh, mask="auto")
                if stacked:
                    y -= lh + 1.5 * mm
            centered(business["name"], bold, base + 6, ink)
            for key2, size, font in (("dealer_line", base - 0.5, reg), ("address", base - 1, reg), ("extra_line", base - 1, reg)):
                if business.get(key2):
                    centered(business[key2], font, size, black)
            tail = " ".join(p for p in (f"Ph: {business['phone']}" if business.get("phone") else "",
                                        f"GSTIN: {business['gstin']}" if business.get("gstin") else "") if p)
            if tail:
                centered(tail, reg, base - 1, black)
            if img and not (inv_cfg["logo_position"] == "center" or narrow):
                y = min(y, top - lh)
            y -= 1.5 * mm
            c.setLineWidth(1)
            c.line(x0, y, x1, y)
            y -= 2.5 * mm
        elif key == "title":
            title = {"cash": inv_cfg["title_cash"], "credit": inv_cfg["title_credit"]}.get(inv["payment_type"], inv_cfg["title_other"])
            size = base + 3
            tw = c.stringWidth(title, bold, size) + 10 * mm
            c.setFillColor(accent)
            c.roundRect(W / 2 - tw / 2, y - size - 2 * mm, tw, size + 2.4 * mm, 1.5 * mm, fill=1, stroke=0)
            c.setFillColor(HexColor("#ffffff"))
            c.setFont(bold, size)
            c.drawCentredString(W / 2, y - size - 0.3 * mm, title)
            y -= size + 5 * mm
        elif key == "meta":
            size = base
            c.setFillColor(black)
            c.setFont(bold, size)
            label = f"{inv_cfg['number_label']} "
            c.drawString(x0, y - size, label)
            c.setFont(reg, size)
            c.drawString(x0 + c.stringWidth(label, bold, size), y - size, inv["number"])
            dl = f"{inv_cfg['date_label']}: "
            c.setFont(bold, size)
            dw = c.stringWidth(dl, bold, size) + c.stringWidth(fmt_date(inv["date"]), reg, size)
            c.drawString(x1 - dw, y - size, dl)
            c.setFont(reg, size)
            c.drawRightString(x1, y - size, fmt_date(inv["date"]))
            y -= size * 1.5
            rows = [("Customer", inv["customer_name"]), ("Vehicle No.", inv["vehicle_number"])]
            rows += [(f["label"], inv["extra"].get(f["key"], "")) for f in cfg["fields_invoice"]
                     if not f.get("builtin") and f["visible"] and inv["extra"].get(f["key"])]
            for label, val in rows:
                c.setFont(bold, size)
                c.drawString(x0, y - size, f"{label}: ")
                lx = x0 + c.stringWidth(f"{label}: ", bold, size)
                text, s2 = _fit(c, val or "", reg, size, x1 - lx)
                c.setFont(reg, s2)
                c.drawString(lx, y - size, text)
                c.setLineWidth(0.3)
                c.setDash(1, 1.5)
                c.line(lx, y - size - 0.8 * mm, x1, y - size - 0.8 * mm)
                c.setDash()
                y -= size * 1.6
            y -= 1 * mm
        elif key == "items":
            total_w = sum(float(col["width"]) for col in cols)
            widths = {col["key"]: inner * float(col["width"]) / total_w for col in cols}
            split = inv_cfg["split_paise"] and "amount" in widths
            if split:
                ps_w = min(9 * mm, widths["amount"] * 0.3)
                rs_w = widths["amount"] - ps_w
            size = base
            head_h = row_h * 1.1
            c.setFillColor(ink)
            c.rect(x0, y - head_h, inner, head_h, fill=1, stroke=0)
            c.setFillColor(HexColor("#ffffff"))
            c.setFont(bold, size - 0.5)
            x = x0
            positions = {}
            for col in cols:
                w = widths[col["key"]]
                positions[col["key"]] = (x, w)
                if col["key"] == "amount" and split:
                    lab, ls = _fit(c, f"{col['label']} ({inv_cfg['rs_label']})", bold, size - 0.5, rs_w - 1 * mm)
                    if ls < size - 1.5:
                        lab, ls = _fit(c, col["label"], bold, size - 0.5, rs_w - 1 * mm)
                    c.setFont(bold, ls)
                    c.drawCentredString(x + rs_w / 2, y - head_h + 1.8 * mm, lab)
                    c.setFont(bold, size - 0.5)
                    c.drawCentredString(x + rs_w + ps_w / 2, y - head_h + 1.8 * mm, _fit(c, inv_cfg["ps_label"], bold, size - 0.5, ps_w - 0.5 * mm)[0])
                else:
                    c.drawCentredString(x + w / 2, y - head_h + 1.8 * mm, _fit(c, col["label"], bold, size - 0.5, w - 1 * mm)[0])
                x += w
            y -= head_h
            top = y
            for n, line in enumerate(lines, 1):
                for col in cols:
                    k = col["key"]
                    x, w = positions[k]
                    c.setFillColor(black)
                    c.setFont(reg, size)
                    ty = y - row_h + 1.8 * mm
                    if k == "sno":
                        c.drawCentredString(x + w / 2, ty, str(n))
                    elif k == "fuel":
                        t, s2 = _fit(c, line["fuel_name"], bold if line["litres"] else reg, size, w - 2 * mm)
                        c.setFont(bold if line["litres"] else reg, s2)
                        c.drawString(x + 1 * mm, ty, t)
                    elif k == "litres":
                        c.drawRightString(x + w - 1.5 * mm, ty, line["litres"])
                    elif k == "rate":
                        c.drawRightString(x + w - 1.5 * mm, ty, line["rate"])
                    elif k == "amount":
                        if split:
                            r, p = split_rs(line["amount"]) if line["amount"] else ("", "")
                            c.drawRightString(x + rs_w - 1.5 * mm, ty, r)
                            c.drawCentredString(x + rs_w + ps_w / 2, ty, p)
                        else:
                            c.drawRightString(x + w - 1.5 * mm, ty, line["amount"])
                c.setStrokeColor(ink)
                c.setLineWidth(0.3)
                c.line(x0, y - row_h, x1, y - row_h)
                y -= row_h
            # Totals rows sit inside the table, under the amount column.
            ax, aw = positions.get("amount", (x1 - 30 * mm, 30 * mm))
            label_right = ax - 2 * mm if "amount" in positions else x1 - aw - 2 * mm
            for label, value, strong in ((None, None, False), (inv_cfg["round_label"], inv["round_off"], False),
                                         (inv_cfg["total_label"], inv["total"], True)):
                if label is None:
                    continue
                if label == inv_cfg["round_label"] and float(inv["round_off"]) == 0:
                    continue
                c.setFillColor(black)
                font = bold if strong else reg
                c.setFont(font, size + (1.5 if strong else 0))
                ty = y - row_h + 1.8 * mm
                c.drawRightString(label_right, ty, label)
                if split and strong:
                    r, p = split_rs(value)
                    c.drawRightString(ax + rs_w - 1.5 * mm, ty, r)
                    c.drawCentredString(ax + rs_w + ps_w / 2, ty, p)
                else:
                    shown = value if strong or not value.lstrip("-").replace(".", "").isdigit() else ("+" + value if not value.startswith("-") else value)
                    c.drawRightString(ax + aw - 1.5 * mm, ty, shown)
                c.line(ax, y - row_h, x1, y - row_h)
                y -= row_h
                if strong:
                    c.setLineWidth(1)
                    c.line(ax, y, x1, y)
                    c.line(ax, y + row_h, x1, y + row_h)
            bottom = y
            c.setLineWidth(0.8)
            c.rect(x0, bottom, inner, top - bottom + head_h, fill=0, stroke=1)
            c.setLineWidth(0.3)
            x = x0
            for col in cols[:-1]:
                x += widths[col["key"]]
                c.line(x, y + row_h * 0 if False else top, x, top - len(lines) * row_h)
            if split:
                c.line(positions["amount"][0] + rs_w, top, positions["amount"][0] + rs_w, top - len(lines) * row_h)
                c.line(positions["amount"][0] + rs_w, bottom + row_h, positions["amount"][0] + rs_w, bottom)
            y -= 3 * mm
        elif key == "words":
            c.setFillColor(black)
            c.setFont(bold, base - 0.5)
            lab = f"{inv_cfg['words_label']}: "
            c.drawString(x0, y - base, lab)
            text = words(round(float(inv["total"]) * 100))
            lx = x0 + c.stringWidth(lab, bold, base - 0.5)
            c.setFont(reg, base - 0.5)
            wrapped, cur = [], ""
            for word in text.split():
                trial = (cur + " " + word).strip()
                if c.stringWidth(trial, reg, base - 0.5) <= x1 - (lx if not wrapped else x0):
                    cur = trial
                else:
                    wrapped.append(cur)
                    cur = word
            wrapped.append(cur)
            for n, part in enumerate(wrapped):
                c.drawString(lx if n == 0 else x0, y - base - n * base * 1.25, part)
            y -= base * (0.8 + 1.25 * len(wrapped) + 0.5)
        elif key == "payment":
            c.setFillColor(black)
            c.setFont(bold, base)
            ref = f"   Ref: {inv['payment_ref']}" if inv["payment_ref"] else ""
            c.drawString(x0, y - base, f"Payment: {inv['payment_label']}{ref}")
            y -= base * 1.8
        elif key == "signatures":
            y -= 9 * mm
            c.setLineWidth(0.4)
            half = inner / 2
            c.line(x0, y, x0 + half - 4 * mm, y)
            c.line(x0 + half + 4 * mm, y, x1, y)
            c.setFillColor(black)
            c.setFont(reg, base - 1.5)
            c.drawString(x0, y - base, inv_cfg["customer_sign"])
            t, s2 = _fit(c, inv_cfg["dealer_sign"], reg, base - 1.5, half - 4 * mm)
            c.setFont(reg, s2)
            c.drawRightString(x1, y - base, t)
            y -= base * 2
        elif key == "footer":
            text = b.get("text") or inv_cfg["footer_text"]
            if text:
                centered(text, reg, base - 1.5, black)
        if b.get("text") and key not in ("footer",):
            centered(b["text"], weight, base - 1, black)
    if cancelled:
        c.saveState()
        c.setFillColor(HexColor("#c0392b"))
        c.setFillAlpha(0.25)
        c.setFont(bold, 46 if paper != "thermal80" else 26)
        c.translate(W / 2, H / 2)
        c.rotate(30)
        c.drawCentredString(0, 0, inv_cfg["cancelled_text"])
        c.restoreState()
    c.showPage()
    c.save()
    return buf.getvalue()
