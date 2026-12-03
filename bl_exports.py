"""Excel and PDF table exports, driven by the admin's visible-column settings."""
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import bl_pdf as _pdf  # registers the DejaVu fonts

DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def _safe(v):
    """Stop spreadsheet programs from running text that merely looks like a formula."""
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(DANGEROUS) and not _is_number(s) else s


def _is_number(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def xlsx(business, title, subtitle, headers, rows, numeric):
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31].replace("/", "-")
    ws.append([business])
    ws.append([title + (f" - {subtitle}" if subtitle else "")])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    ws.append(headers)
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0B2E6F")
        cell.alignment = Alignment(horizontal="center")
    for r in rows:
        out = []
        for v, is_num in zip(r, numeric):
            if is_num and v not in ("", None) and _is_number(str(v)):
                out.append(float(v) if "." in str(v) else int(v))
            else:
                out.append(_safe(v))
        ws.append(out)
    for i, h in enumerate(headers, 1):
        longest = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:300]])
        ws.column_dimensions[get_column_letter(i)].width = min(45, longest + 3)
        if numeric[i - 1]:
            for cell in ws[get_column_letter(i)][4:]:
                cell.alignment = Alignment(horizontal="right")
                if isinstance(cell.value, float):
                    cell.number_format = "0.00" if "litre" not in h.lower() else "0.000"
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def pdf(business, title, subtitle, headers, rows, numeric):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4) if len(headers) > 6 else A4, leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=title, author=business)
    cell = ParagraphStyle("c", fontName="DejaVu", fontSize=7.5, leading=9)
    cellr = ParagraphStyle("r", parent=cell, alignment=2)
    head = ParagraphStyle("h", parent=cell, fontName="DejaVu-Bold", textColor=colors.white)

    def esc(v):
        return str(v if v is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    data = [[Paragraph(esc(h), head) for h in headers]]
    for r in rows:
        data.append([Paragraph(esc(v), cellr if n else cell) for v, n in zip(r, numeric)])
    t = Table(data, repeatRows=1, colWidths=None)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2e6f")),
                           ("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f4f9")])]))
    title_style = ParagraphStyle("t", fontName="DejaVu-Bold", fontSize=13, leading=16)
    sub = ParagraphStyle("s", fontName="DejaVu", fontSize=8.5, leading=11)
    doc.build([Paragraph(esc(business), title_style), Paragraph(esc(title), sub),
               Paragraph(esc(subtitle), sub), Spacer(1, 4 * mm), t])
    return buf.getvalue()
