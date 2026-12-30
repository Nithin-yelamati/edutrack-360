"""Hall tickets, report cards, seating plans and rank lists."""
import zipfile
from io import BytesIO

import segno
from django.utils.text import slugify
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, KeepInFrame, PageBreak, SimpleDocTemplate, Spacer, Table, TableStyle

from academics.models import Picture
from fees.models import SchoolSettings
from fees.receipts import INK, SOFT, P, fits  # noqa: F401

from .models import CardDesign

LINE = HexColor("#c9ccdc")
PAGE_W, PAGE_H = A4
M = 40  # margin
W = PAGE_W - 2 * M


def picture(data, width, height):
    if not data:
        return ""
    w, h = ImageReader(BytesIO(data)).getSize()
    k = min(width / w, height / h)
    return Image(BytesIO(data), w * k, h * k)


def build(pages, title, color, footer="", password="", numbered=True):
    """One page for each item. Each is shrunk a little if it is too long, so it never spills over."""
    out, total = BytesIO(), len(pages)

    def frame(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(HexColor(color))
        canvas.rect(0, PAGE_H - 9, PAGE_W, 9, stroke=0, fill=1)
        canvas.setFont("Figtree", 8)
        canvas.setFillColor(SOFT)
        canvas.drawString(M, 22, footer)
        if numbered:
            canvas.drawRightString(PAGE_W - M, 22, f"Page {doc.page} of {total}")
        canvas.restoreState()

    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=M - 6, rightMargin=M - 6, topMargin=26, bottomMargin=34, title=title)
    story = []
    for n, page in enumerate(pages):
        story += ([PageBreak()] if n else []) + [KeepInFrame(W, doc.height - 14, page, mode="shrink")]
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    if not password:
        return out.getvalue()
    writer, locked = PdfWriter(clone_from=PdfReader(out)), BytesIO()
    writer.encrypt(password, algorithm="AES-256")
    writer.write(locked)
    return locked.getvalue()


BARE = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]


def heading(school, logo, title, under, color):
    words = [P(school.name, size=18, bold=True, color=HexColor(color), lead=1.2)] + [P(x, size=8.5, color=SOFT) for x in (school.address, school.phone) if x]
    top = Table([[picture(logo, 62, 62), words]], colWidths=[74, W - 74], style=BARE + [("VALIGN", (0, 0), (-1, -1), "MIDDLE")]) if logo else \
        Table([[words]], colWidths=[W], style=BARE)
    return [top, Spacer(1, 12), P(title, size=15, bold=True), P(under, size=10, color=SOFT), Spacer(1, 10)]


def facts(pairs, photo="", width=W):
    """Student details in two columns, with the photo on the right."""
    side = 84 if photo else 0
    rows = [[P(a, size=8.5, color=SOFT), P(b, size=10), P(c, size=8.5, color=SOFT), P(d, size=10)] for (a, b), (c, d) in zip(pairs[::2], pairs[1::2])]
    w = width - side
    table = Table(rows, colWidths=[w * .17, w * .37, w * .17, w * .29], style=BARE + [("VALIGN", (0, 0), (-1, -1), "TOP")])
    return Table([[table, picture(photo, 74, 90)]], colWidths=[w, side], style=BARE + [("VALIGN", (0, 0), (-1, -1), "TOP")]) if photo else table


def grid(head, rows, shares, color, right=(), size=9.5):
    cells = [[P(h, size=8.5, bold=True, align=2 if n in right else 0) for n, h in enumerate(head)]]
    cells += [[c if not isinstance(c, (str, int)) else P(c, size=size, align=2 if n in right else 0) for n, c in enumerate(r)] for r in rows]
    base = HexColor(color)
    tint = Color(*(1 - (1 - c) * .1 for c in (base.red, base.green, base.blue)))  # a light wash of the school colour
    return Table(cells, colWidths=[W * s for s in shares], repeatRows=1, style=TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), tint), ("LINEBELOW", (0, 0), (-1, -1), .5, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))


def signs(items):
    """[(label, picture or None)]"""
    gap, n = 26, len(items)
    w = (W - gap * (n - 1)) / n
    spaced = lambda cells: [x for c in cells for x in (c, "")][:-1]
    return Table([spaced([picture(data, w * .7, 38) for _, data in items]), spaced([P(label, size=8.5, color=SOFT) for label, _ in items])],
                 colWidths=[w if i % 2 == 0 else gap for i in range(2 * n - 1)], rowHeights=[44, 18],
                 style=BARE + [("VALIGN", (0, 0), (-1, 0), "BOTTOM")] + [("LINEABOVE", (i, 1), (i, 1), .7, LINE) for i in range(0, 2 * n, 2)])


# ---------- report cards ----------

def card(result, exam, school, design, pics, teacher, remark):
    e, st = result.enrollment, result.enrollment.student
    parts = [p for p in ("internal", "practical", "external") if any(p == x[0] for r in result.rows for x in r["parts"])]
    show = parts if len(parts) > 1 else []
    head = ["Subject"] + [p.title() for p in show] + ["Maximum", "Marks", "Grade", "Result"]
    rows = []
    for r in result.rows:
        have = {x[0]: x[1] for x in r["parts"]}
        got = {"AB": "Absent", "EX": "Exempted"}.get(r["state"], r["got"])
        rows.append([r["subject"]] + [have.get(p, "") or "-" for p in show] + [r["max"], got, r["grade"] or "-", "-" if r["state"] == "EX" else "Pass" if r["ok"] else "Fail"])
    left = .3 if show else .36
    shares = [left] + [(1 - left) / (len(head) - 1)] * (len(head) - 1)
    story = heading(school, pics.get("logo"), design.title, f"{exam.name}, {exam.year}", design.color)
    pairs = [("Student", st.name), ("Class", e.class_label), ("Admission no.", st.admission_no), ("Parent", st.parent_name)]
    story += [facts(pairs, pics.get(f"student:{st.pk}") if design.show_photo else ""), Spacer(1, 12), grid(head, rows, shares, design.color, right=range(1, len(head))), Spacer(1, 14)]
    from .models import plain
    boxes = [("Total", f"{plain(result.total)} / {result.maximum}"), ("Percentage", f"{result.percent}%"), ("Grade", result.grade or "-"), ("Result", "Pass" if result.status == "PASS" else "Fail")]
    if design.show_rank and not exam.parent_id:
        boxes.append(("Class rank", str(result.class_rank or "-")))
    if design.show_attendance:
        boxes.append(("Attendance", f"{result.attendance:g}%" if result.attendance is not None else "-"))
    n = len(boxes)
    story.append(Table([[P(a, size=8.5, color=SOFT) for a, _ in boxes], [P(b, size=13, bold=True) for _, b in boxes]], colWidths=[W / n] * n,
                       style=TableStyle([("BOX", (0, 0), (-1, -1), .8, LINE), ("LINEAFTER", (0, 0), (-2, -1), .5, LINE), ("TOPPADDING", (0, 0), (-1, 0), 7), ("BOTTOMPADDING", (0, 1), (-1, 1), 9)])))
    story.append(Spacer(1, 14))
    notes = [("Class teacher's remarks", remark.teacher if remark else ""), ("Principal's remarks", remark.principal if remark else "")]
    if design.show_activities:
        notes.insert(0, ("Co-curricular activities", remark.activities if remark else ""))
    story.append(Table([[P(a, size=9, color=SOFT), P(b or " ", size=10)] for a, b in notes], colWidths=[W * .27, W * .73], rowHeights=None, style=TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), .5, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 10), ("LEFTPADDING", (0, 0), (0, -1), 0)])))
    story += [Spacer(1, 30), signs([("Class teacher", pics.get(f"teacher:{teacher.pk}") if teacher else None), ("Principal", pics.get("principal")), ("Parent's signature", None)])]
    return story


def report_cards(exam, results, password="", separate=False):
    """One PDF with a page per student, or a ZIP with one PDF each."""
    from academics.models import Section

    from .models import Remark
    school, design = SchoolSettings.load(), CardDesign.load()
    results = list(results)
    people = {r.enrollment_id for r in results}
    remarks = {r.enrollment_id: r for r in Remark.objects.filter(exam=exam, enrollment__in=people)}
    rooms = {(x.school_class_id, x.name): x for x in Section.objects.filter(year=exam.year).select_related("class_teacher")}
    teacher = lambda e: getattr(rooms.get((e.school_class_id, e.section)), "class_teacher", None)
    keys = ["logo", "principal"] + [f"student:{r.enrollment.student_id}" for r in results] + [f"teacher:{t.pk}" for t in {teacher(r.enrollment) for r in results} if t]
    pics = Picture.load(keys)
    page = lambda r: card(r, exam, school, design, pics, teacher(r.enrollment), remarks.get(r.enrollment_id))
    if not separate:
        return build([page(r) for r in results], f"{exam.name} report cards", design.color, design.footer, password, len(results) > 1)
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as pack:
        for r in results:
            name = f"{slugify(r.enrollment.class_label)}-{slugify(r.enrollment.student.name)}-{slugify(r.enrollment.student.admission_no)}.pdf"
            pack.writestr(name, build([page(r)], f"{r.enrollment.student.name} report card", design.color, design.footer, password, False))
    return out.getvalue()


# ---------- hall tickets ----------

def hall_tickets(exam, people, verify_url):
    school, color = SchoolSettings.load(), CardDesign.load().color
    people = list(people)
    pics = Picture.load(["logo", "principal"] + [f"student:{e.student_id}" for e in people])
    seats = {x.enrollment_id: x for x in exam.seats.select_related("room")}
    papers, listed = {}, set()
    for p in exam.papers.select_related("subject"):
        papers.setdefault(p.school_class_id, []).append(p)
    if exam.parent_id:
        from .models import Retest
        listed = set(Retest.objects.filter(paper__exam=exam).values_list("paper_id", "enrollment_id"))
    pages = []
    for e in people:
        st, seat = e.student, seats.get(e.pk)
        pairs = [("Student", st.name), ("Class", e.class_label), ("Admission no.", st.admission_no), ("Parent", st.parent_name),
                 ("Exam centre", exam.centre or school.name), ("Room and seat", f"{seat.room}, seat {seat.number}" if seat else "On the notice board")]
        rows = [[f"{p.date:%a, %d %b %Y}" if p.date else "To be told", f"{p.start:%I:%M %p} to {p.end:%I:%M %p}" if p.start and p.end else "To be told", p.subject.name, " "]
                for p in papers.get(e.school_class_id, []) if not exam.parent_id or (p.pk, e.pk) in listed]
        code = BytesIO()
        segno.make(verify_url(e), error="m", micro=False).save(code, kind="png", scale=6, border=2)
        story = heading(school, pics.get("logo"), "Hall ticket", f"{exam.name}, {exam.year}", color)
        story += [facts(pairs, pics.get(f"student:{st.pk}") or ""), Spacer(1, 12),
                  grid(["Date", "Time", "Subject", "Invigilator's sign"], rows, [.25, .31, .24, .2], color), Spacer(1, 16)]
        rules = [P("Instructions", size=10, bold=True)] + [P(f"{n}. {x.strip()}", size=9) for n, x in enumerate([y for y in exam.instructions.splitlines() if y.strip()], 1)]
        story.append(Table([[rules, [picture(code.getvalue(), 96, 96), P("Scan to verify", size=8, color=SOFT)]]], colWidths=[W - 104, 104], style=BARE + [("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [Spacer(1, 26), signs([("Student's signature", None), ("Class teacher", None), ("Principal", pics.get("principal"))])]
        pages.append(story)
    return build(pages, f"{exam.name} hall tickets", color, numbered=len(pages) > 1)


# ---------- lists ----------

def table_pdf(title, under, blocks, landscape=False):
    """Plain printable tables. blocks is [(heading, header, rows, shares)]."""
    from reportlab.lib.pagesizes import landscape as turn
    out, size = BytesIO(), turn(A4) if landscape else A4
    doc = SimpleDocTemplate(out, pagesize=size, leftMargin=M - 6, rightMargin=M - 6, topMargin=36, bottomMargin=36, title=title)
    width, color = size[0] - 2 * M, CardDesign.load().color
    story = [P(SchoolSettings.load().name, size=16, bold=True, color=HexColor(color)), P(title, size=12, bold=True), P(under, size=9, color=SOFT)]
    for head, header, rows, shares, *fresh in blocks:
        if fresh and fresh[0]:
            story.append(PageBreak())
        cells = [[P(h, size=8.5, bold=True) for h in header]] + [[P(c, size=9) for c in r] for r in rows]
        story += [Spacer(1, 14)] + ([P(head, size=11, bold=True), Spacer(1, 5)] if head else [])
        story.append(Table(cells, colWidths=[width * x for x in shares], repeatRows=1, style=TableStyle([
            ("LINEBELOW", (0, 0), (-1, 0), 1, HexColor(color)), ("LINEBELOW", (0, 1), (-1, -1), .4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP")])))

    def number(canvas, doc):
        canvas.setFont("Figtree", 8)
        canvas.setFillColor(INK)
        canvas.drawRightString(size[0] - M, 20, f"Page {doc.page}")
    doc.build(story, onFirstPage=number, onLaterPages=number)
    return out.getvalue()
