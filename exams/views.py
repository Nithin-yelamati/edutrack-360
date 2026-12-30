from datetime import time
from io import BytesIO

from django.contrib import messages as flash
from django.core import signing
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date, parse_time
from django.utils.text import slugify
from django.views.decorators.http import require_POST
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from academics.access import teaching_staff
from academics.models import Room, Section, Subject, Teaching
from comms.models import MessageTemplate
from fees.access import admin_only
from fees.context import chosen_year
from fees.models import Enrollment, SchoolClass, SchoolSettings, today
from fees.services import log, pay_url

from . import pdf
from . import services as s
from .forms import BandSet, DesignForm, ExamForm, PaperSet
from .models import CardDesign, Exam, GradeScale, Mark, MarkChange, Paper, Remark, Result, Review, ticket_token


def file(content, name, kind):
    mime = {"pdf": "application/pdf", "zip": "application/zip", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}[kind]
    response = HttpResponse(content, content_type=mime)
    response["Content-Disposition"] = f'{"inline" if kind == "pdf" else "attachment"}; filename="{slugify(name)}.{kind}"'
    response["Cache-Control"] = "private, no-store"
    return response


def my_sections(request, exam):
    """Admins see every section. Teachers see those they teach or are class teacher of."""
    rows = s.exam_sections(exam)
    if request.is_admin:
        return rows
    mine = set(request.teacher.teachings.values_list("section", flat=True))
    return [x for x in rows if x.pk in mine or x.class_teacher_id == request.teacher.pk]


def own_sections(request, exam):
    """Sections whose report cards this person may write remarks on and print."""
    return [x for x in s.exam_sections(exam) if request.is_admin or x.class_teacher_id == request.teacher.pk]


# ---------- exams ----------

@teaching_staff
def exams(request):
    year = chosen_year(request)
    if not year:
        return redirect("home")
    rows = Exam.objects.filter(year=year).prefetch_related("classes").select_related("parent")
    todo = []
    if request.teacher:
        for exam in rows:
            if exam.stage == Exam.ENTRY:
                mine = set(request.teacher.teachings.values_list("section", "subject"))
                todo += [x | {"exam": exam} for x in s.sheet_list(exam) if not x["sheet"] and (x["section"].pk, x["paper"].subject_id) in mine]
    return render(request, "exams/list.html", {"rows": rows, "todo": todo, "admin": request.is_admin, "reviews": Review.objects.filter(status=Review.PENDING).count()})


@admin_only
def exam_edit(request, pk=None):
    exam = get_object_or_404(Exam, pk=pk) if pk else None
    year = exam.year if exam else chosen_year(request)
    if request.method == "POST" and "delete" in request.POST and exam:
        if exam.stage != Exam.ENTRY or Mark.objects.filter(paper__exam=exam).exists():
            flash.error(request, "This exam has marks, so it cannot be deleted.")
            return redirect("exam", pk=pk)
        exam.delete()
        flash.success(request, "Exam deleted.")
        return redirect("exams")
    form = ExamForm(request.POST or None, instance=exam, year=year, initial=None if exam else {"start_date": today(), "scale": GradeScale.objects.first()})
    if exam and (exam.parent_id or exam.stage != Exam.ENTRY):
        del form.fields["classes"]
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            new = form.save(commit=False)
            new.year = year
            new.save()
            form.save_m2m()
            if not new.parent_id:
                for cls in new.classes.all():
                    if new.papers.filter(school_class=cls).exists():
                        continue
                    taught = Subject.objects.filter(teaching__section__year=year, teaching__section__school_class=cls).distinct()
                    for subject in taught:
                        Paper.objects.create(exam=new, school_class=cls, subject=subject, pass_marks=new.pass_percent)
            if new.stage != Exam.ENTRY:
                s.store_results(new)
            log(request.user, f"Saved the exam {new}")
        flash.success(request, "Exam saved." if exam else "Exam made. Check the papers and set their dates for each class.")
        return redirect("exam", pk=new.pk)
    return render(request, "part/form_page.html", {"form": form, "title": f"Edit {exam}" if exam else "New exam", "button": "Save exam",
                                                   "back": "exams", "can_delete": bool(exam)})


@teaching_staff
def exam(request, pk):
    exam = get_object_or_404(Exam.objects.select_related("year", "parent", "approved_by"), pk=pk)
    visible = {x.pk for x in my_sections(request, exam)}
    sheets = [x for x in s.sheet_list(exam) if x["section"].pk in visible]
    mine = set(request.teacher.teachings.values_list("section", "subject")) if request.teacher else set()
    by_section = {}
    for x in sheets:
        x["mine"] = request.is_admin or (x["section"].pk, x["paper"].subject_id) in mine
        by_section.setdefault(x["section"], []).append(x)
    return render(request, "exams/exam.html", {
        "exam": exam, "groups": by_section.items(), "left": sum(not x["sheet"] for x in sheets), "count": len(sheets), "admin": request.is_admin,
        "classes": exam.classes.annotate(n=Count("paper", filter=Q(paper__exam=exam), distinct=True)), "clashes": s.clashes(exam), "own": own_sections(request, exam),
        "undated": exam.papers.filter(date=None).count(), "tell": MessageTemplate.objects.filter(kind="result").first()})


@admin_only
@require_POST
def exam_step(request, pk):
    exam = get_object_or_404(Exam, pk=pk)
    try:
        step = request.POST.get("step")
        if step == "approve":
            s.approve(exam, request.user)
            flash.success(request, "Results approved. Parents cannot see them until you publish.")
        else:
            s.move(exam, {"publish": Exam.PUBLISHED, "hide": Exam.APPROVED, "reopen": Exam.ENTRY}.get(step), request.user)
            flash.success(request, {"publish": "Published. Parents can now see the results when they log in.", "hide": "Hidden from parents.", "reopen": "Marks entry is open again."}[step])
    except s.ExamError as error:
        flash.error(request, str(error))
    return redirect("exam", pk=pk)


@admin_only
def papers(request, pk, cls):
    """The exam timetable and marks setup for one class."""
    exam = get_object_or_404(Exam, pk=pk)
    school_class = get_object_or_404(exam.classes, pk=cls)
    here = redirect("papers", pk=pk, cls=cls)
    if request.method == "POST" and exam.stage != Exam.ENTRY:
        flash.error(request, "Reopen marks entry before you change the papers.")
        return here
    if "spread" in request.POST:
        start, end = parse_time(request.POST.get("start") or "") or time(10), parse_time(request.POST.get("end") or "") or time(13)
        if end <= start:
            flash.error(request, "The end time must be after the start.")
        else:
            s.spread_dates(exam, school_class, start, end, 1 if "gap" in request.POST else 0)
            flash.success(request, "Dates filled in, without Sundays. Change any that you need.")
        return here
    if "add" in request.POST:
        subject = Subject.objects.filter(pk=request.POST["add"] if request.POST["add"].isdigit() else 0).first()
        if subject and not exam.parent_id:
            Paper.objects.get_or_create(exam=exam, school_class=school_class, subject=subject, defaults={"pass_marks": exam.pass_percent})
        return here
    if "copy" in request.POST:
        names = ["date", "start", "end", "max_internal", "max_practical", "max_external", "pass_marks", "pass_external"]
        with transaction.atomic():
            for p in exam.papers.filter(school_class=request.POST["copy"] if request.POST["copy"].isdigit() else 0):
                Paper.objects.update_or_create(exam=exam, school_class=school_class, subject=p.subject, defaults={n: getattr(p, n) for n in names})
        return here
    rows = PaperSet(request.POST or None, instance=exam, queryset=exam.papers.filter(school_class=school_class).select_related("subject"))
    for f in rows.forms:
        f.fields["subject"].disabled = True
    if request.method == "POST":
        if rows.is_valid():
            with transaction.atomic():
                rows.save()
                low = [m for m in Mark.objects.filter(paper__exam=exam, paper__school_class=school_class).select_related("paper", "enrollment__student")
                       if any((getattr(m, p) or 0) > getattr(m.paper, f"max_{p}") for p in Paper.PARTS)]
                overlap = [c for c in s.clashes(exam) if c.startswith(f"Class {school_class}:")]
                if low or overlap:
                    transaction.set_rollback(True)
            if low:
                flash.error(request, f"Not saved. {low[0].enrollment.student.name} already has more marks in {low[0].paper.subject} than the new maximum.")
            elif overlap:
                flash.error(request, f"Not saved. {overlap[0]}")
            else:
                flash.success(request, f"Papers saved for class {school_class}.")
                return here
        else:
            flash.error(request, "Check the values marked in red.")
    used = exam.papers.filter(school_class=school_class).values("subject")
    return render(request, "exams/papers.html", {
        "exam": exam, "cls": school_class, "rows": rows, "unused": Subject.objects.exclude(pk__in=used), "others": exam.classes.exclude(pk=cls), "classes": exam.classes.all()})


# ---------- marks ----------

def typed(request, paper, people):
    """Marks typed on a page, as {enrollment id: values}. Raises ExamError naming the student."""
    out = {}
    for e in people:
        raw = {part: request.POST.get(f"{part}_{paper.pk}_{e.pk}") for part, _ in paper.parts}
        if not any(v is not None for v in raw.values()):
            continue
        try:
            out[e.pk] = s.read_marks(paper, raw | {"state": request.POST.get(f"state_{paper.pk}_{e.pk}")})
        except s.ExamError as error:
            raise s.ExamError(f"{e.student.name}, {paper.subject}: {error}") from None
    return out


def upload(paper, people, book):
    """Marks from the Excel sheet. Every row is checked before anything is saved."""
    try:
        sheet = load_workbook(book, read_only=True, data_only=True).active
        rows = list(sheet.iter_rows(max_row=2000, max_col=12, values_only=True))
    except Exception as error:
        raise s.ExamError("That is not an Excel (.xlsx) file.") from error
    head = [str(c or "").split("(")[0].strip().lower() for c in rows[0]] if rows else []
    if "admission no" not in head:
        raise s.ExamError("The first row must have the column Admission no. Download the sheet from this page and fill that.")
    need = [p for p, _ in paper.parts if p not in head]
    if need:
        raise s.ExamError(f"The column {need[0].title()} is missing.")
    by_no, out, wrong = {e.student.admission_no.upper(): e for e in people}, {}, []
    for n, row in enumerate(rows[1:], 2):
        data = dict(zip(head, row))
        number = str(data["admission no"] or "").strip().upper()
        if not number:
            continue
        e = by_no.get(number)
        if not e:
            wrong.append(f"Row {n}: {number} is not in this section.")
        elif e.pk in out:
            wrong.append(f"Row {n}: {number} is there twice.")
        else:
            try:
                out[e.pk] = s.read_marks(paper, {p: data.get(p) for p, _ in paper.parts} | {"state": data.get("status")})
            except s.ExamError as error:
                wrong.append(f"Row {n}: {error}")
    if wrong:
        raise s.ExamError("Nothing was saved. " + " ".join(wrong[:6]) + (f" And {len(wrong) - 6} more." if len(wrong) > 6 else ""))
    return out


def paper_and_section(paper, section):
    paper = get_object_or_404(Paper.objects.select_related("exam__year", "exam__scale", "subject", "school_class"), pk=paper)
    return paper, get_object_or_404(Section.objects.select_related("school_class", "year"), pk=section, year=paper.exam.year, school_class=paper.school_class)


@teaching_staff
def marks(request, paper, section):
    paper, section = paper_and_section(paper, section)
    if section not in my_sections(request, paper.exam):
        raise Http404
    locked = s.may_edit(request.is_admin, request.teacher, paper, section)
    people = list(s.paper_writers(paper, section))
    checked = paper.sheets.filter(section=section).select_related("verified_by").first()
    if request.method == "POST":
        if locked:
            flash.error(request, locked)
            return redirect(request.path)
        try:
            values = upload(paper, people, request.FILES["book"]) if request.FILES.get("book") else typed(request, paper, people)
            count = s.save_marks(paper, section, values, request.user, request.POST.get("reason", "").strip()[:200])
            if "verify" in request.POST and not checked:
                s.verify(paper, section, request.user)
                flash.success(request, f"{paper.subject} marks for {section} are confirmed.")
                return redirect("exam", pk=paper.exam_id)
            flash.success(request, f"{count} mark{'s' if count != 1 else ''} saved." if count else "Saved. Nothing had changed.")
            return redirect(request.path)
        except s.ExamError as error:
            flash.error(request, str(error))
            if request.FILES.get("book"):
                return redirect(request.path)
    have = {m.enrollment_id: m for m in Mark.objects.filter(paper=paper)}
    rows = []
    for e in people:
        m, post = have.get(e.pk), request.method == "POST"
        rows.append({"e": e, "state": request.POST.get(f"state_{paper.pk}_{e.pk}", "") if post else m.state if m else "OK",
                     "parts": [(p, top, request.POST.get(f"{p}_{paper.pk}_{e.pk}", "") if post else s.plain(getattr(m, p)) if m else "") for p, top in paper.parts]})
    return render(request, "exams/marks.html", {
        "paper": paper, "exam": paper.exam, "section": section, "rows": rows, "locked": locked, "checked": checked, "states": Mark.STATES,
        "needs_reason": bool(checked) or paper.exam.stage != Exam.ENTRY,
        "changes": MarkChange.objects.filter(mark__paper=paper, mark__enrollment__in=people).select_related("mark__enrollment__student", "user")[:60]})


@teaching_staff
def marks_sheet(request, paper, section):
    """An Excel sheet with the students filled in, ready for marks."""
    paper, section = paper_and_section(paper, section)
    if section not in my_sections(request, paper.exam):
        raise Http404
    have, book = {m.enrollment_id: m for m in Mark.objects.filter(paper=paper)}, Workbook()
    sheet = book.active
    sheet.title = "Marks"
    sheet.append(["Admission no", "Student"] + [f"{p.title()} (out of {top})" for p, top in paper.parts] + ["Status (AB or EX)"])
    for e in s.paper_writers(paper, section):
        m = have.get(e.pk)
        sheet.append([e.student.admission_no, e.student.name] + [float(getattr(m, p)) if m and getattr(m, p) is not None else None for p, _ in paper.parts] + [m.state if m and m.state != "OK" else None])
    for row in sheet.iter_rows():
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = 24
    sheet.freeze_panes = "C2"
    out = BytesIO()
    book.save(out)
    return file(out.getvalue(), f"{paper.exam} {paper.subject} {section}", "xlsx")


@teaching_staff
def student_marks(request, pk, enr):
    """All of one student's papers on one page."""
    exam = get_object_or_404(Exam, pk=pk)
    e = get_object_or_404(s.writers(exam), pk=enr)
    section = next((x for x in my_sections(request, exam) if (x.school_class_id, x.name) == (e.school_class_id, e.section)), None)
    if not section:
        raise Http404
    rows = []
    for p in exam.papers.filter(school_class=e.school_class).select_related("subject", "exam"):
        if e in s.paper_writers(p, section):
            rows.append({"paper": p, "locked": s.may_edit(request.is_admin, request.teacher, p, section), "mark": Mark.objects.filter(paper=p, enrollment=e).first()})
    if request.method == "POST":
        try:
            with transaction.atomic():
                count = sum(s.save_marks(r["paper"], section, typed(request, r["paper"], [e]), request.user, request.POST.get("reason", "").strip()[:200]) for r in rows if not r["locked"])
            flash.success(request, f"{count} saved.")
            return redirect(request.path)
        except s.ExamError as error:
            flash.error(request, str(error))
    for r in rows:
        r["parts"] = [(p, top, s.plain(getattr(r["mark"], p)) if r["mark"] else "") for p, top in r["paper"].parts]
        r["state"] = r["mark"].state if r["mark"] else "OK"
    return render(request, "exams/student_marks.html", {"exam": exam, "e": e, "rows": rows, "states": Mark.STATES})


# ---------- results ----------

def result_rows(request, exam):
    """Computed rows this person may see, narrowed by the class and section chosen on the page."""
    allowed = my_sections(request, exam)
    keys = {(x.school_class_id, x.name) for x in allowed}
    rows = [r for r in s.compute(exam) if (r["e"].school_class_id, r["e"].section) in keys]
    cls, section = request.GET.get("class", ""), request.GET.get("section", "")
    if section.isdigit():
        chosen = next((x for x in allowed if x.pk == int(section)), None)
        rows = [r for r in rows if chosen and (r["e"].school_class_id, r["e"].section) == (chosen.school_class_id, chosen.name)]
        return rows, allowed, "section_rank", f"Class {chosen}" if chosen else ""
    if cls.isdigit():
        rows = [r for r in rows if r["e"].school_class_id == int(cls)]
        return rows, allowed, "class_rank", f"Class {SchoolClass.objects.filter(pk=cls).first()}"
    return rows, allowed, "school_rank", "Whole school"


@teaching_staff
def results(request, pk):
    exam = get_object_or_404(Exam.objects.select_related("year", "scale"), pk=pk)
    rows, allowed, by, title = result_rows(request, exam)
    before = s.previous(exam) if not exam.parent_id else None
    old = {r.enrollment_id: r for r in before.results.all()} if before else {}
    for r in rows:
        r["rank"], r["old"] = r[by], old.get(r["e"].pk)
        r["change"] = r["percent"] - r["old"].percent if r["old"] and not r["missing"] else None
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0, -r["exact"], r["e"].student.name))
    stats = s.analysis(rows)
    compared = [r for r in rows if r["change"] is not None]
    return render(request, "exams/results.html", {
        "exam": exam, "rows": rows, "sections": allowed, "classes": exam.classes.all(), "title": title, "stats": stats, "admin": request.is_admin,
        "merit": [r for r in rows if r["rank"] and r["rank"] <= 10], "missing": sum(bool(r["missing"]) for r in rows), "before": before,
        "shift": sum(r["change"] for r in compared) / len(compared) if compared else None, "query": request.GET.urlencode()})


@teaching_staff
def rank_export(request, pk, kind):
    exam = get_object_or_404(Exam.objects.select_related("year", "scale"), pk=pk)
    rows, _, by, title = result_rows(request, exam)
    rows = sorted((r for r in rows if not r["missing"]), key=lambda r: (r[by] is None, r[by] or 0, -r["exact"]))
    name = f"{exam} rank list {title}"
    if kind == "pdf":
        lines = [[r[by] or "-", r["e"].student.name, r["e"].class_label, f"{s.plain(r['total'])} / {r['maximum']}", f"{r['percent']}%", r["grade"], "Pass" if r["status"] == Result.PASS else "Fail"] for r in rows]
        note = "" if exam.stage != Exam.ENTRY else " Not approved yet."
        return file(pdf.table_pdf(f"{exam}: rank list", f"{title}, {exam.year}. {len(lines)} students.{note}", [("", ["Rank", "Student", "Class", "Total", "Percentage", "Grade", "Result"], lines, [.08, .32, .13, .16, .13, .08, .1])]), name, "pdf")
    if kind != "xlsx":
        raise Http404
    book, subjects = Workbook(), list(dict.fromkeys(x["subject"] for r in rows for x in r["rows"]))
    sheet = book.active
    sheet.title = "Ranks"
    sheet.append(["School rank", "Class rank", "Section rank", "Admission no", "Student", "Class"] + subjects + ["Total", "Maximum", "Percentage", "Grade", "Result"])
    for r in rows:
        got = {x["subject"]: x["state"] or float(x["got"]) for x in r["rows"]}
        sheet.append([r["school_rank"], r["class_rank"], r["section_rank"], r["e"].student.admission_no, r["e"].student.name, r["e"].class_label]
                     + [got.get(n) for n in subjects] + [float(r["total"]), r["maximum"], float(r["percent"]), r["grade"], r["status"].title()])
    for row in sheet.iter_rows():
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = 16
    sheet.freeze_panes = "F2"
    out = BytesIO()
    book.save(out)
    return file(out.getvalue(), name, "xlsx")


@teaching_staff
def remarks(request, pk, section):
    exam = get_object_or_404(Exam, pk=pk)
    room = next((x for x in own_sections(request, exam) if x.pk == section), None)
    if not room:
        flash.error(request, "Only the class teacher or an admin can write remarks for this section.")
        return redirect("exam", pk=pk)
    people = [e for e in s.writers(exam) if (e.school_class_id, e.section) == (room.school_class_id, room.name)]
    have = {r.enrollment_id: r for r in Remark.objects.filter(exam=exam, enrollment__in=people)}
    fields = ["teacher", "activities"] + (["principal"] if request.is_admin else [])
    if request.method == "POST":
        bad = [e.student.name for e in people if not all(pdf.fits(request.POST.get(f"{f}_{e.pk}", "")) for f in fields)]
        if bad:
            flash.error(request, f"The PDF cannot print some letters in the text for {bad[0]}. Use English, Telugu or Hindi.")
        with transaction.atomic():
            for e in people:
                if e.student.name not in bad:
                    Remark.objects.update_or_create(exam=exam, enrollment=e, defaults={f: request.POST.get(f"{f}_{e.pk}", "").strip()[:250] for f in fields})
        if not bad:
            flash.success(request, "Remarks saved.")
        return redirect(request.path)
    return render(request, "exams/remarks.html", {"exam": exam, "section": room, "rows": [(e, have.get(e.pk)) for e in people], "admin": request.is_admin})


def picked(request, people, sections):
    """The students ticked, or a section, or a class, or everyone, from the print form."""
    what = request.POST.get("what", "")
    kind, _, pk = what.partition(":")
    if kind == "some":
        chosen = set(request.POST.getlist("e"))
        return [e for e in people if str(e.pk) in chosen], "selected students"
    if kind == "section":
        room = next((x for x in sections if str(x.pk) == pk), None)
        return [e for e in people if room and (e.school_class_id, e.section) == (room.school_class_id, room.name)], f"class {room}"
    if kind == "class":
        found = [e for e in people if str(e.school_class_id) == pk]
        return found, f"class {found[0].school_class}" if found else ""
    return (people, "whole school") if kind == "all" else ([], "")


def print_page(request, exam, sections, people, make, template, **extra):
    """Shared by report cards and hall tickets: choose who, then download."""
    if request.method == "POST":
        chosen, name = picked(request, people, sections)
        if not chosen:
            flash.error(request, "Choose at least one student.")
        else:
            answer = make(chosen, name)
            if answer:
                return answer
    return render(request, template, {"exam": exam, "sections": sections, "people": people, "admin": request.is_admin,
                                      "classes": {x.school_class for x in sections} and sorted({x.school_class for x in sections}, key=lambda c: c.order)} | extra)


@teaching_staff
def cards(request, pk):
    exam = get_object_or_404(Exam.objects.select_related("year"), pk=pk)
    rooms = own_sections(request, exam)
    if exam.stage == Exam.ENTRY or not rooms:
        flash.error(request, "Report cards are ready after the principal approves the results." if rooms else "Only class teachers and admins can print report cards.")
        return redirect("exam", pk=pk)
    keys = {(x.school_class_id, x.name) for x in rooms}
    found = {r.enrollment_id: r for r in exam.results.select_related("enrollment__student", "enrollment__school_class", "enrollment__year")}
    people = [e for e in s.writers(exam) if e.pk in found and (e.school_class_id, e.section) in keys]

    def make(chosen, name):
        separate, password = "separate" in request.POST, request.POST.get("password", "")
        if password and len(password) < 6:
            flash.error(request, "Use a password of at least 6 letters or numbers.")
            return None
        log(request.user, f"Printed {len(chosen)} report cards: {exam}, {name}")
        return file(pdf.report_cards(exam, [found[e.pk] for e in chosen], password, separate), f"{exam} report cards {name}", "zip" if separate else "pdf")
    return print_page(request, exam, rooms, people, make, "exams/cards.html")


@teaching_staff
def tickets(request, pk):
    exam = get_object_or_404(Exam.objects.select_related("year"), pk=pk)
    rooms = own_sections(request, exam)
    keys = {(x.school_class_id, x.name) for x in rooms}
    people = [e for e in s.writers(exam) if (e.school_class_id, e.section) in keys]
    stopped = s.held(exam, people)

    def make(chosen, name):
        if not (request.is_admin and "anyway" in request.POST):
            chosen = [e for e in chosen if e.pk not in stopped]
        if not chosen:
            flash.error(request, "These hall tickets are held for unpaid fees.")
            return None
        base = pay_url(chosen[0], request).split("/pay/")[0]
        log(request.user, f"Printed {len(chosen)} hall tickets: {exam}, {name}")
        return file(pdf.hall_tickets(exam, chosen, lambda e: f"{base}/verify/ticket/{ticket_token(exam, e)}/"), f"{exam} hall tickets {name}", "pdf")
    return print_page(request, exam, rooms, people, make, "exams/tickets.html", held=[e for e in people if e.pk in stopped],
                      undated=exam.papers.filter(date=None).count(), seated=exam.seats.exists())


def verify_ticket(request, token):
    """What the hall ticket's QR code opens."""
    try:
        exam, enrollment = signing.loads(token, salt="hall-ticket")
        exam, e = Exam.objects.get(pk=exam), Enrollment.objects.select_related("student", "school_class").get(pk=enrollment, student__active=True)
        good = s.writers(exam).filter(pk=e.pk).exists()
    except (signing.BadSignature, ValueError, TypeError, Exam.DoesNotExist, Enrollment.DoesNotExist):
        good = exam = e = None
    seat = exam.seats.filter(enrollment=e).select_related("room").first() if good else None
    return render(request, "exams/verify.html", {"good": good, "exam": exam, "e": e, "seat": seat}, status=200 if good else 404)


@admin_only
def seating(request, pk):
    exam = get_object_or_404(Exam.objects.select_related("year"), pk=pk)
    if request.method == "POST":
        rooms = list(Room.objects.filter(pk__in=[x for x in request.POST.getlist("room") if x.isdigit()]))
        try:
            flash.success(request, f"{s.make_seating(exam, rooms, request.user)} students seated.")
        except s.ExamError as error:
            flash.error(request, str(error))
        return redirect(request.path)
    seats = exam.seats.select_related("room", "enrollment__student", "enrollment__school_class")
    plan = {}
    for x in seats:
        plan.setdefault(x.room, []).append(x)
    if "pdf" in request.GET and plan:
        blocks = [(f"{room}: {len(rows)} students", ["Seat", "Student", "Class", "Admission no.", "Signature"],
                   [[x.number, x.enrollment.student.name, x.enrollment.class_label, x.enrollment.student.admission_no, ""] for x in rows], [.08, .32, .12, .2, .28], n > 0)
                  for n, (room, rows) in enumerate(plan.items())]
        return file(pdf.table_pdf(f"{exam}: seating plan", str(exam.year), blocks), f"{exam} seating", "pdf")
    return render(request, "exams/seating.html", {"exam": exam, "rooms": Room.objects.all(), "plan": plan.items(), "count": s.writers(exam).count()})


@admin_only
def retest(request, pk):
    exam = get_object_or_404(Exam, pk=pk)
    if request.method == "POST":
        try:
            name, start = request.POST.get("name", "").strip()[:80], parse_date(request.POST.get("start", "") or "")
            if not name or not start:
                raise s.ExamError("Give a name and a first day.")
            if Exam.objects.filter(year=exam.year, name__iexact=name).exists():
                raise s.ExamError("This year already has an exam with this name.")
            new = s.make_retest(exam, name, start, request.user)
            flash.success(request, "Retest made, with only the students and subjects that failed. Now set the dates.")
            return redirect("exam", pk=new.pk)
        except s.ExamError as error:
            flash.error(request, str(error))
    return redirect("exam", pk=pk)


@teaching_staff
def student_exams(request, pk):
    """One student's results and ranks across exams."""
    e = get_object_or_404(Enrollment.objects.select_related("student", "school_class", "year"), pk=pk)
    if not request.is_admin and not Teaching.objects.filter(teacher=request.teacher, section__year=e.year, section__school_class=e.school_class, section__name=e.section).exists() \
            and not request.teacher.own_sections.filter(year=e.year, school_class=e.school_class, name=e.section).exists():
        raise Http404
    rows = Result.objects.filter(enrollment__student=e.student).select_related("exam__year", "enrollment__school_class").order_by("exam__start_date")
    return render(request, "exams/student_exams.html", {"e": e, "rows": rows})


# ---------- reviews, grades, design ----------

@admin_only
def reviews(request):
    if request.method == "POST":
        review = get_object_or_404(Review.objects.select_related("paper__exam", "paper__subject", "enrollment__student"), pk=request.POST.get("review") or 0)
        paper, e = review.paper, review.enrollment
        section = Section.objects.get(year=e.year, school_class=e.school_class, name=e.section)
        try:
            with transaction.atomic():
                values = typed(request, paper, [e]) if "change" in request.POST else {}
                changed = s.save_marks(paper, section, values, request.user, f"Marks checked again for the parent: {request.POST.get('answer', '').strip()}"[:200]) if values else 0
                review.status, review.answer, review.decided_by = Review.CHANGED if changed else Review.SAME, request.POST.get("answer", "").strip()[:300], request.user
                review.save()
            flash.success(request, "Marks changed and the results worked out again." if changed else "Answered: no change.")
        except s.ExamError as error:
            flash.error(request, str(error))
        return redirect("exam_reviews")
    rows = list(Review.objects.select_related("paper__exam", "paper__subject", "enrollment__student", "enrollment__school_class")[:100])
    for r in rows:
        r.mark = Mark.objects.filter(paper=r.paper, enrollment=r.enrollment).first()
        r.parts = [(p, top, s.plain(getattr(r.mark, p)) if r.mark else "") for p, top in r.paper.parts]
    return render(request, "exams/reviews.html", {"waiting": [r for r in rows if r.status == Review.PENDING], "done": [r for r in rows if r.status != Review.PENDING]})


@admin_only
def grades(request):
    scales = GradeScale.objects.prefetch_related("bands")
    wanted = request.POST.get("scale") or request.GET.get("scale") or ""
    scale = scales.filter(pk=wanted).first() if wanted.isdigit() else scales.first()
    if request.method == "POST" and "new" in request.POST:
        name = request.POST["new"].strip()[:60]
        if not name or GradeScale.objects.filter(name__iexact=name).exists():
            flash.error(request, "Give a new name.")
            return redirect("grades")
        new = GradeScale.objects.create(name=name)
        for b in scale.bands.all() if scale else []:
            new.bands.create(grade=b.grade, start=b.start)
        return redirect(f"{request.path}?scale={new.pk}")
    if request.method == "POST" and "delete" in request.POST and scale:
        try:
            scale.delete()
            flash.success(request, "Deleted.")
        except ProtectedError:
            flash.error(request, "An exam uses this grading system.")
        return redirect("grades")
    rows = BandSet(request.POST or None, instance=scale)
    if request.method == "POST" and rows.is_valid():
        kept = [f.cleaned_data for f in rows.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
        if len({b["start"] for b in kept}) != len(kept) or not any(b["start"] == 0 for b in kept):
            flash.error(request, "Every grade needs its own starting percentage, and the lowest must start at 0.")
        else:
            with transaction.atomic():
                rows.save()
                for exam in Exam.objects.filter(scale=scale, stage=Exam.APPROVED):  # published results stay as parents saw them
                    s.store_results(exam)
            flash.success(request, "Grades saved.")
            return redirect(f"{request.path}?scale={scale.pk}")
    return render(request, "exams/grades.html", {"scales": scales, "scale": scale, "rows": rows})


@admin_only
def design(request):
    form = DesignForm(request.POST or None, instance=CardDesign.load())
    if request.method == "POST" and form.is_valid():
        if pdf.fits(form.cleaned_data["title"] + form.cleaned_data["footer"]):
            form.save()
            flash.success(request, "Design saved. New report cards and hall tickets use it.")
            return redirect("card_design")
        flash.error(request, "The PDF cannot print some of these letters. Use English, Telugu or Hindi.")
    return render(request, "part/form_page.html", {"form": form, "title": "Report card design", "button": "Save design", "back": "exams",
                                                   "intro": f"The school name comes from Settings. {SchoolSettings.load().name}'s logo and the principal's signature are under Teachers and subjects, School pictures."})
