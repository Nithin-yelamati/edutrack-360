"""Certificates and ID card sheets."""
from io import BytesIO

import segno
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Frame, KeepInFrame, Spacer, Table, TableStyle

from academics.models import Picture
from exams.pdf import BARE, LINE, picture
from fees.receipts import INK, SOFT, P

from .models import DeskSettings


def qr(text, scale=6):
    out = BytesIO()
    segno.make(text, error="m", micro=False).save(out, kind="png", scale=scale, border=1)
    return out.getvalue()


def branch_pictures(branch):
    found = Picture.load(["logo", "principal", f"logo:{branch.pk}", f"principal:{branch.pk}"])
    return found.get(f"logo:{branch.pk}") or found.get("logo"), found.get(f"principal:{branch.pk}") or found.get("principal")


def muggu(c, x, y, length, color, upright=False):
    """A chain of loops woven round dots, along one side of the page."""
    c.saveState()
    c.translate(x, y)
    if upright:
        c.rotate(90)
    n = max(round(length / 26), 1)
    step = length / n
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(1.1)
    for sign in (1, -1):
        path = c.beginPath()
        path.moveTo(0, 0)
        for i in range(n):
            h = 8.5 * sign * (1 if i % 2 == 0 else -1)
            path.curveTo(i * step + step * .3, h, (i + 1) * step - step * .3, h, (i + 1) * step, 0)
        c.drawPath(path)
    for i in range(n):
        c.circle((i + .5) * step, 0, 1.5, stroke=0, fill=1)
    c.restoreState()


def border(c, style, color, w, h):
    c.setStrokeColor(color)
    if style in ("LINE", "DOUBLE"):
        c.setLineWidth(1.6)
        c.rect(24, 24, w - 48, h - 48)
    if style == "DOUBLE":
        c.setLineWidth(.6)
        c.rect(30, 30, w - 60, h - 60)
    if style == "MUGGU":
        for args in ((34, 30, w - 68), (34, h - 30, w - 68), (30, 34, h - 68, True), (w - 30, 34, h - 68, True)):
            muggu(c, args[0], args[1], args[2], color, len(args) == 4)
        c.setLineWidth(.6)
        c.rect(44, 44, w - 88, h - 88)


def draw_certificate(c, d):
    """d has design, title, text, school, address, phone, affiliation, number, date, code, link, logo, sign, photo, stamp."""
    look = d["design"]
    w, h = landscape(A4) if look["landscape"] else A4
    c.setPageSize((w, h))
    color, m = HexColor(look["color"]), 62
    width = w - 2 * m
    border(c, look["border"], color, w, h)
    if d["stamp"]:
        c.saveState()
        c.translate(w / 2, h / 2)
        c.rotate(35)
        c.setFillColor(HexColor("#b02a1c"), alpha=.16)
        c.setFont("Figtree-Bold", 64 if len(d["stamp"]) < 12 else 46)
        c.drawCentredString(0, 0, d["stamp"])
        c.restoreState()
    centre = 1
    head = [P(d["school"], size=21, bold=True, color=color, align=centre, lead=1.2)] + [P(x, size=9.5, color=SOFT, align=centre) for x in (d["affiliation"], d["address"], d["phone"]) if x]
    logo = picture(d["logo"], 66, 66) if look["show_logo"] and d["logo"] else ""
    story = [Table([[logo, head, ""]], colWidths=[72, width - 144, 72], style=BARE + [("VALIGN", (0, 0), (-1, -1), "MIDDLE")]), Spacer(1, 10)]
    story.append(Table([[P(f"No. {d['number']}", size=10), P(f"Date: {d['date']}", size=10, align=2)]], colWidths=[width * .6, width * .4],
                       style=BARE + [("LINEABOVE", (0, 0), (-1, 0), .8, color), ("TOPPADDING", (0, 0), (-1, -1), 7)]))
    photo = picture(d["photo"], 72, 88) if look["show_photo"] and d["photo"] else ""
    size, align = look["text_size"], 1 if look["align"] == "CENTER" else 0
    title = P(d["title"], size=look["title_size"], bold=True, color=color, align=1, lead=1.25)
    story += [Spacer(1, 12 if photo else 22), Table([["", title, photo]], colWidths=[78, width - 156, 78], style=BARE + [("VALIGN", (0, 0), (-1, -1), "MIDDLE")]) if photo else title, Spacer(1, 18)]
    rows, name = [], d["student"]

    def flush():
        if rows:
            story.append(Table([[P(f"{n}.", size=size), P(a, size=size), P(b, size=size, bold=True)] for n, (a, b) in enumerate(rows, 1)], colWidths=[width * .06, width * .42, width * .52],
                               style=TableStyle([("LINEBELOW", (0, 0), (-1, -1), .4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])))
            story.append(Spacer(1, 10))
            rows.clear()
    for line in d["text"].split("\n"):
        if "::" in line:
            a, b = line.split("::", 1)
            rows.append((a.strip(), b.strip()))
            continue
        flush()
        if line.strip():
            alone = line.strip() == name and align  # a name on its own line is the centre of an award
            story.append(P(line.strip(), size=size * 1.9 if alone else size, bold=alone, align=align, lead=1.35 if alone else 1.75, color=color if alone else INK))
        else:
            story.append(Spacer(1, size * .7))
    flush()
    foot = 118
    Frame(m, m + foot - 14, width, h - 2 * m - foot + 26, 0, 0, 0, 0).addFromList([KeepInFrame(width, h - 2 * m - foot + 24, story, mode="shrink")], c)
    # bottom: QR code, seal, signatures
    y, q = m - 8, 62
    c.drawImage(ImageReader(BytesIO(qr(d["link"]))), m, y + 14, q, q)
    c.setFont("Figtree", 7.5)
    c.setFillColor(SOFT)
    c.drawString(m, y + 4, f"Scan to verify. Code {d['code']}")
    slots = [x for x in (look["sign_left"], look["sign_right"]) if x]
    each = 120 if w < h else 126
    for i, label in enumerate(reversed(slots)):
        x = w - m - each - i * (each + 18)
        if i == 0 and d["sign"] and look["sign_right"]:
            iw, ih = ImageReader(BytesIO(d["sign"])).getSize()
            k = min((each - 20) / iw, 36 / ih)
            c.drawImage(ImageReader(BytesIO(d["sign"])), x + (each - iw * k) / 2, y + 25, iw * k, ih * k)
        c.setStrokeColor(LINE)
        c.setLineWidth(.8)
        c.line(x, y + 20, x + each, y + 20)
        p = P(label, size=9.5, align=1)
        p.wrapOn(c, each, 20)
        p.drawOn(c, x, y + 4)
    if look["show_seal"]:
        x = m + q + 64
        c.setDash(2, 3)
        c.circle(x + 30, y + 42, 28)
        c.setDash()
        c.setFont("Figtree", 7.5)
        c.setFillColor(SOFT)
        c.drawCentredString(x + 30, y + 40, "School seal")
    c.showPage()


def certificates(items):
    """One PDF with a page for each certificate."""
    out = BytesIO()
    c = Canvas(out, pagesize=A4)
    c.setTitle(items[0]["title"] if len(items) == 1 else "Certificates")
    for d in items:
        draw_certificate(c, d)
    c.save()
    return out.getvalue()


# ---------- ID cards ----------

CW, CH = 85.6 * mm, 54 * mm  # the size of a bank card
COLS, ROWS, GX, GY = 2, 4, 6 * mm, 6 * mm


def place(n, back=False):
    """Where the nth card on a sheet goes. Backs are mirrored, so they line up when the paper is turned over."""
    w, h = A4
    col, row = n % COLS, n // COLS
    if back:
        col = COLS - 1 - col
    left, top = (w - COLS * CW - (COLS - 1) * GX) / 2, (h - ROWS * CH - (ROWS - 1) * GY) / 2
    return left + col * (CW + GX), h - top - (row + 1) * CH - row * GY


def fill(c, x, y, w, h, story):
    Frame(x, y, w, h, 0, 0, 0, 0).addFromList([KeepInFrame(w, h, story, mode="shrink")], c)


def marks(c, x, y):
    c.setStrokeColor(LINE)
    c.setLineWidth(.4)
    for a, dx in ((x, -1), (x + CW, 1)):
        for b, dy in ((y, -1), (y + CH, 1)):
            c.line(a + dx * 2, b, a + dx * 7, b)
            c.line(a, b + dy * 2, a, b + dy * 7)


def front(c, x, y, d, color):
    c.setFillColor(white)
    c.rect(x, y, CW, CH, stroke=0, fill=1)
    c.setFillColor(color)
    c.rect(x, y + CH - 34, CW, 34, stroke=0, fill=1)
    left = x + 8
    if d["logo"]:
        c.setFillColor(white)
        c.roundRect(x + 6, y + CH - 30, 26, 26, 4, stroke=0, fill=1)
        c.drawImage(ImageReader(BytesIO(d["logo"])), x + 8, y + CH - 28, 22, 22, preserveAspectRatio=True, anchor="c")
        left = x + 38
    fill(c, left, y + CH - 31, x + CW - 8 - left, 28, [P(d["school"], size=10.5, bold=True, color=white, lead=1.15), P(d["kind"], size=6.5, color=white, lead=1.2)])
    px, py, pw, ph = x + 8, y + 34, 56, 70
    if d["photo"]:
        c.drawImage(ImageReader(BytesIO(d["photo"])), px, py, pw, ph, preserveAspectRatio=True, anchor="c")
    else:
        c.setFillColor(HexColor("#eef0fb"))
        c.rect(px, py, pw, ph, stroke=0, fill=1)
        c.setFillColor(SOFT)
        c.setFont("Figtree", 6.5)
        c.drawCentredString(px + pw / 2, py + ph / 2, "Photo")
    lines = [P(d["name"], size=11, bold=True, lead=1.15), Spacer(1, 3)]
    known = [(a, b) for a, b in d["rows"] if b] or [("Post", "Staff")]
    lines.append(Table([[P(a, size=6.6, color=SOFT, lead=1.25), P(b, size=7.8, lead=1.25)] for a, b in known], colWidths=[46, CW - 8 - 56 - 10 - 8 - 46],
                       style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), .6), ("BOTTOMPADDING", (0, 0), (-1, -1), .6), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    fill(c, px + pw + 10, y + 16, CW - pw - 26, CH - 34 - 22, lines)
    c.setFont("Figtree", 6.5)
    c.setFillColor(SOFT)
    c.drawString(x + 8, y + 7, d["number"])
    c.drawRightString(x + CW - 8, y + 7, f"Valid to {d['until']}")
    marks(c, x, y)


def back(c, x, y, d, color, text):
    c.setFillColor(white)
    c.rect(x, y, CW, CH, stroke=0, fill=1)
    c.setFillColor(color)
    c.rect(x, y, CW, 7, stroke=0, fill=1)
    c.drawImage(ImageReader(BytesIO(qr(d["link"], 5))), x + CW - 72, y + CH - 74, 62, 62)
    c.setFont("Figtree", 6.5)
    c.setFillColor(SOFT)
    c.drawCentredString(x + CW - 41, y + CH - 82, "Scan to verify")
    if d["sign"]:
        c.drawImage(ImageReader(BytesIO(d["sign"])), x + CW - 74, y + 25, 66, 22, preserveAspectRatio=True, anchor="s")
    c.drawCentredString(x + CW - 41, y + 15, "Principal")
    story = [P(t, size=7.6, lead=1.3) for t in text.splitlines() if t.strip()] + [Spacer(1, 5)]
    story += [P(d["school"], size=8, bold=True, lead=1.25)] + [P(t, size=7.2, color=SOFT, lead=1.25) for t in (d["address"], d["phone"]) if t] + [Spacer(1, 4)]
    story += [P(t, size=7.6, lead=1.3) for t in d["back"] if t]
    fill(c, x + 9, y + 13, CW - 92, CH - 22, story)
    marks(c, x, y)


def id_sheets(people, sides="both"):
    """A4 sheets with 8 cards each. For both sides, every sheet of fronts is followed by its backs."""
    look, out = DeskSettings.load(), BytesIO()
    color, c = HexColor(look.id_color), Canvas(out, pagesize=A4)
    c.setTitle("ID cards")
    per = COLS * ROWS
    for at in range(0, len(people), per):
        sheet = people[at:at + per]
        if sides != "back":
            for n, d in enumerate(sheet):
                front(c, *place(n), d, color)
            c.showPage()
        if sides != "front":
            for n, d in enumerate(sheet):
                back(c, *place(n, True), d, color, look.id_back)
            c.showPage()
    c.save()
    return out.getvalue()
