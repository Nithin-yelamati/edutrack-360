import re
from io import BytesIO

from django.conf import settings
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from .models import Payment, SchoolSettings
from .templatetags.money import inr, words

FONTS = {"Figtree": "Figtree", "Telugu": "NotoTelugu", "Hindi": "NotoDevanagari"}
for name, file in FONTS.items():
    pdfmetrics.registerFont(TTFont(name, settings.BASE_DIR / "static" / "fonts" / f"{file}-Regular.ttf"))
    pdfmetrics.registerFont(TTFont(f"{name}-Bold", settings.BASE_DIR / "static" / "fonts" / f"{file}-SemiBold.ttf"))
# A whole word goes in one font, so the full stop or comma touching it is shaped with it.
SCRIPTS = re.compile("(?P<Telugu>[^\\s\u0c00-\u0c7f]*[\u0c00-\u0c7f]\\S*)|(?P<Hindi>[^\\s\u0900-\u097f]*[\u0900-\u097f]\\S*)")
INDIC = re.compile("[\u0c00-\u0c7f\u0900-\u097f\u200c\u200d]")


def fits(text):
    """True if the PDF can print this text: English, Telugu and Hindi letters."""
    known = pdfmetrics.getFont("Figtree").face.charToGlyph
    return all(ord(c) in known for c in INDIC.sub("", text) if not c.isspace())


INK, SOFT, INDIGO, WASH = HexColor("#1d1e2c"), HexColor("#5d6072"), HexColor("#2b2f77"), HexColor("#eceffd")


def style(size=9, bold=False, color=INK, align=0, lead=1.4):
    return ParagraphStyle("s", fontName="Figtree-Bold" if bold else "Figtree", fontSize=size,
                          leading=size * lead, textColor=color, alignment=align, shaping=1)


def rich(text, bold=False):
    """Escaped text, with Telugu and Hindi words in fonts that have those letters."""
    end = "-Bold" if bold else ""

    def word(match):
        found = SCRIPTS.fullmatch(match[0])
        return f'<font name="{found.lastgroup}{end}">{escape(match[0])}</font>' if found else escape(match[0])
    return re.sub(r"\S+", word, str(text))


def P(text, **kw):
    return Paragraph(rich(text, kw.get("bold")), style(**kw))


def receipt_pdf(payment):
    school, enrollment, student = SchoolSettings.load(), payment.enrollment, payment.enrollment.student
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A5, leftMargin=34, rightMargin=34, topMargin=48, bottomMargin=40,
                            title=f"Receipt {payment.receipt_no}", author=school.name)
    W = doc.width - 12  # paragraphs sit 6pt inside the frame
    contact = "  |  ".join(x for x in (school.phone, school.email) if x)
    story = [P(school.name, size=16, bold=True, color=INDIGO, lead=1.2)]
    story += [P(t, size=8, color=SOFT) for t in (school.address, contact) if t]
    story.append(Spacer(1, 14))
    story.append(Table([[P("Fee receipt", size=12, bold=True), P(payment.receipt_no, size=10, bold=True, align=2)]],
                       colWidths=[W * .4, W * .6], style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    facts = [
        ("Student", student.name, "Date", payment.paid_on.strftime("%d %b %Y")),
        ("Admission no.", student.admission_no, "Academic year", enrollment.year),
        ("Class", enrollment.class_label, "Paid by", payment.get_mode_display()),
        ("Parent", student.parent_name, "Reference", payment.reference or "-"),
    ]
    story.append(Table(
        [[P(a, size=8, color=SOFT), P(b), P(c, size=8, color=SOFT), P(d)] for a, b, c, d in facts],
        colWidths=[W * .19, W * .33, W * .2, W * .28],
        style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                          ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)])))
    story.append(Spacer(1, 12))
    rows = [[P("Installment", bold=True), P("Fee", bold=True), P("Amount", bold=True, align=2)]]
    rows += [[P(l["installment"]), P(l["category"]), P(inr(l["amount"]), align=2)] for l in payment.breakdown]
    rows.append([P("Total received", size=10, bold=True), "", P(inr(payment.amount), size=10, bold=True, align=2)])
    story.append(Table(rows, colWidths=[W * .36, W * .39, W * .25], repeatRows=1, style=TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), WASH), ("LINEBELOW", (0, 1), (-1, -2), .4, HexColor("#dcdeea")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, INDIGO), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ])))
    story += [Spacer(1, 8), P(f"Rupees {words(payment.amount)} only", size=9),
              P(f"Balance for the year after this payment: {inr(payment.balance_after)}", size=8, color=SOFT),
              Spacer(1, 26), P("This receipt was made by computer and needs no signature.", size=7.5, color=SOFT)]

    def page(canvas, _):
        canvas.setFillColor(INDIGO)
        canvas.rect(0, A5[1] - 10, A5[0], 10, stroke=0, fill=1)
        if payment.status == Payment.CANCELLED:
            canvas.saveState()
            canvas.translate(A5[0] / 2, A5[1] / 2)
            canvas.rotate(40)
            canvas.setFillColor(HexColor("#c0392b"), alpha=.25)
            canvas.setFont("Figtree-Bold", 58)
            canvas.drawCentredString(0, 0, "CANCELLED")
            canvas.restoreState()

    doc.build(story, onFirstPage=page, onLaterPages=page)
    return out.getvalue()
