from datetime import timedelta
from io import BytesIO

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle

from fees.models import SchoolSettings, Student, today
from fees.receipts import WASH, P

from .access import team
from .models import CATEGORIES, Message

LABELS = dict(CATEGORIES)


def collect(request):
    """The filtered messages and every summary, shared by the page and both downloads."""
    start = parse_date(request.GET.get("from", "") or "") or today() - timedelta(days=29)
    end = parse_date(request.GET.get("to", "") or "") or today()
    rows = Message.objects.filter(category__in=request.allowed, sent_at__date__gte=start, sent_at__date__lte=end)
    student = Student.objects.filter(pk=request.GET["student"]).first() if request.GET.get("student", "").isdigit() else None
    if student:
        rows = rows.filter(student=student)
    if request.GET.get("category") in LABELS:
        rows = rows.filter(category=request.GET["category"])
    gone, good = Q(status__in=Message.GONE), Q(status__in=[Message.DELIVERED, Message.READ])
    tally = dict(sent=Count("id", filter=gone), delivered=Count("id", filter=good),
                 failed=Count("id", filter=Q(status=Message.FAILED)), cost=Sum("cost"))
    plain = rows.order_by()
    line = lambda name, r: [name, r["sent"], r["delivered"], r["failed"], r["cost"] or 0]
    return {
        "start": start, "end": end, "student": student, "rows": rows.select_related("student", "enrollment__school_class", "sent_by").order_by("-sent_at"),
        "total": plain.aggregate(**tally),
        "tables": [
            ("By day", "Day", [line(r["d"].strftime("%d %b %Y"), r) for r in plain.annotate(d=TruncDate("sent_at")).values("d").annotate(**tally).order_by("-d")]),
            ("By category", "Category", [line(LABELS[r["category"]], r) for r in plain.values("category").annotate(**tally).order_by("-sent")]),
            ("By staff member", "Staff", [line(r["sent_by__first_name"] or r["sent_by__username"] or "Removed login", r)
                                          for r in plain.values("sent_by__first_name", "sent_by__username").annotate(**tally).order_by("-sent")]),
        ],
    }


@team()
def report(request):
    data = collect(request)
    query = request.GET.copy()
    return render(request, "comms/reports.html", data | {
        "failed_rows": data["rows"].filter(status=Message.FAILED)[:100], "latest": data["rows"][:50], "query": query.urlencode(),
        "cats": [c for c in CATEGORIES if c[0] in request.allowed], "students": Student.objects.order_by("name")})


HEAD = ["Name", "Sent", "Delivered", "Failed", "Cost (₹)"]


@team()
def export(request, kind):
    data = collect(request)
    name = f"messages-{data['start']}-to-{data['end']}"
    if kind == "xlsx":
        content, mime = excel(data), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif kind == "pdf":
        content, mime = pdf(data), "application/pdf"
    else:
        raise Http404
    response = HttpResponse(content, content_type=mime)
    response["Content-Disposition"] = f'attachment; filename="{name}.{kind}"'
    return response


def details(rows):
    for m in rows:
        yield [timezone.localtime(m.sent_at).replace(tzinfo=None), m.student.name, m.enrollment.class_label, m.to_name, m.to_phone,
               LABELS[m.category], m.get_language_display(), m.get_status_display(), m.error,
               (m.sent_by.first_name or m.sent_by.username) if m.sent_by else "", m.cost, m.text]


def excel(data):
    book = Workbook()
    book.remove(book.active)
    columns = ["Sent at", "Student", "Class", "Parent", "Phone", "Category", "Language", "Status", "Problem", "Staff", "Cost (₹)", "Message"]
    sheets = [(title, [first] + HEAD[1:], rows) for title, first, rows in data["tables"]]
    failed = data["rows"].filter(status=Message.FAILED)
    for title, header, rows in sheets + [("Failed", columns, details(failed)), ("All messages", columns, details(data["rows"]))]:
        sheet = book.create_sheet(title)
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        for cells in sheet.iter_rows(min_row=2):
            for cell in cells:
                if cell.data_type == "f":  # typed text such as =1+1 stays text
                    cell.data_type = "s"
                if hasattr(cell.value, "hour"):
                    cell.number_format = "dd-mmm-yyyy hh:mm"
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            sheet.column_dimensions[get_column_letter(cell.column)].width = 60 if cell.value == "Message" else 20
        sheet.freeze_panes = "A2"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def pdf(data):
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=40, bottomMargin=36, title="Parent message report")
    width, total = doc.width - 12, data["total"]
    look = TableStyle([("BACKGROUND", (0, 0), (-1, 0), WASH), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                       ("LINEBELOW", (0, 1), (-1, -1), .3, "#dcdeea")])

    def table(header, rows, shares):
        cells = [[P(h, size=8, bold=True) for h in header]] + [[P(c, size=8) for c in row] for row in rows]
        return Table(cells, colWidths=[width * x for x in shares], repeatRows=1, style=look)

    story = [P(SchoolSettings.load().name, size=15, bold=True), P("Parent message report" + (f": {data['student']}" if data["student"] else ""), size=11),
             P(f"{data['start']:%d %b %Y} to {data['end']:%d %b %Y}. Sent {total['sent']}, delivered {total['delivered']}, failed {total['failed']}.", size=9)]
    for title, first, rows in data["tables"]:
        if rows:
            story += [Spacer(1, 14), P(title, size=11, bold=True), Spacer(1, 4), table([first] + HEAD[1:], rows, [.4, .15, .15, .15, .15])]
    for title, rows in (("Failed messages", data["rows"].filter(status=Message.FAILED)), ("All messages, newest first", data["rows"][:1000])):
        lines = [[f"{r[0]:%d %b, %H:%M}", f"{r[1]}, {r[2]}", f"{r[3]}, {r[4]}", r[5], r[6], r[7] + (f": {r[8]}" if r[8] else ""), r[9]] for r in details(rows)]
        if lines:
            story += [Spacer(1, 14), P(title, size=11, bold=True), Spacer(1, 4),
                      table(["Sent at", "Student", "Parent", "Category", "Language", "Status", "Staff"], lines, [.13, .19, .2, .12, .1, .14, .12])]
    doc.build(story)
    return out.getvalue()
