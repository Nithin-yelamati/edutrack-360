"""The register, the list of parents to tell, student leave and attendance reports."""
import calendar
from collections import Counter, defaultdict
from datetime import date as Date
from datetime import timedelta

from django.contrib import messages as flash
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time

from academics.models import sections
from fees import services as fees
from fees.context import chosen_year
from fees.models import AcademicYear, Enrollment, SchoolSettings, today

from . import services as s
from .access import team
from .models import (
    LANGUAGES, Attendance, AttendanceChange, AttendanceSheet, Batch, LeaveRequest, Message, MessageTemplate,
)

A = Attendance
PERIODS = [(0, "Whole day")] + [(n, f"Period {n}") for n in range(1, 11)]
WORTH = {A.PRESENT: 1, A.LATE: 1, A.LEFT: 1, A.HALF: 0.5, A.ABSENT: 0, A.LEAVE: 0}


def score(counts, leave_counts):
    """Attendance percentage from {status: days}, or None if nothing is marked."""
    days = sum(n for status, n in counts.items() if leave_counts or status != A.LEAVE)
    return round(100 * sum(WORTH[status] * n for status, n in counts.items()) / days, 1) if days else None


def tallies(enrollments, start=None, end=None):
    rows = A.objects.filter(enrollment__in=enrollments, period=0)
    if start:
        rows = rows.filter(date__gte=start)
    if end:
        rows = rows.filter(date__lte=end)
    out = defaultdict(Counter)
    for pk, status, n in rows.order_by().values_list("enrollment", "status").annotate(n=Count("id")):
        out[pk][status] = n
    return out


def percentages(enrollments, start=None, end=None):
    counts_leave = SchoolSettings.load().leave_counts
    return {pk: score(c, counts_leave) for pk, c in tallies(enrollments, start, end).items()}


def correct(mark, status, reason, user, time=None):
    AttendanceChange.objects.create(mark=mark, old=mark.status, new=status, reason=reason[:200], user=user)
    mark.status, mark.time = status, time if status in (A.LATE, A.LEFT) else None
    mark.save(update_fields=["status", "time", "reason"])


@team("ATTENDANCE")
def register(request):
    year = AcademicYear.objects.filter(is_current=True).first()
    rooms = list(sections(year)) if year else []
    data = request.POST or request.GET
    day = min(parse_date(data.get("date", "") or "") or today(), today())
    period = int(data["period"]) if data.get("period") in [str(p) for p, _ in PERIODS] else 0
    teacher = getattr(request.user, "teacher", None)
    room = next((r for r in rooms if str(r.pk) == data.get("room")), None) or next(
        (r for r in rooms if teacher and r.class_teacher_id == teacher.pk), rooms[0] if rooms else None)
    if not room:
        return render(request, "comms/attendance.html", {"rooms": []})
    pupils = list(room.enrollments)
    place = dict(year=year, school_class=room.school_class, section=room.name, date=day, period=period)
    sheet = AttendanceSheet.objects.filter(**place).select_related("submitted_by").first()
    marks = {m.enrollment_id: m for m in A.objects.filter(date=day, period=period, enrollment__in=pupils)}
    away = set(LeaveRequest.objects.filter(enrollment__in=pupils, status=LeaveRequest.APPROVED, start__lte=day, end__gte=day).values_list("enrollment", flat=True))
    here = f"{request.path}?room={room.pk}&date={day}&period={period}"
    if request.method == "POST":
        if bool(sheet) != ("correcting" in request.POST):
            flash.error(request, "Someone already submitted this register. Nothing was added twice. To change it, correct it below." if sheet else "Submit this register first.")
            return redirect(here)
        why = request.POST.get("why", "").strip()
        rows, changed = [], []
        for e in pupils:
            status = request.POST.get(f"s_{e.pk}")
            if status not in dict(A.STATUSES):
                if not sheet:
                    flash.error(request, f"{e.student.name} was added while you were marking. Check and submit again.")
                    return redirect(here)
                continue
            time = parse_time(request.POST.get(f"t_{e.pk}", "") or "") if status in (A.LATE, A.LEFT) else None
            if status in (A.LATE, A.LEFT) and not time:
                time = timezone.localtime().time().replace(second=0, microsecond=0)
            reason, old = request.POST.get(f"r_{e.pk}", "").strip()[:120], marks.get(e.pk)
            if not old:
                rows.append(A(enrollment=e, date=day, period=period, status=status, time=time, reason=reason, marked_by=request.user))
            elif old.status != status or (time and old.time != time) or old.reason != reason:
                changed.append((old, status, time, reason))
        if changed and not why:
            flash.error(request, "Give a reason for the correction.")
            return redirect(here)
        try:
            with transaction.atomic():
                if not sheet:
                    AttendanceSheet.objects.create(**place, submitted_by=request.user)
                A.objects.bulk_create(rows)
                for old, status, time, reason in changed:
                    old.reason = reason
                    correct(old, status, why, request.user, time)
        except IntegrityError:  # two people submitted at the same moment
            flash.error(request, "Someone submitted this register just before you. Yours was not added twice.")
            return redirect(here)
        fees.log(request.user, f"{'Corrected' if sheet else 'Submitted'} attendance for {room}, {day:%d %b %Y}, {dict(PERIODS)[period].lower()}")
        flash.success(request, "Correction saved." if sheet else "Attendance submitted.")
        if day == today() and period == 0:
            s.prepare(request, force=True)
            if Message.objects.filter(source__in=[f"att:{pk}" for pk in A.objects.filter(enrollment__in=pupils, date=day, period=0).values_list("pk", flat=True)], status=Message.DRAFT).exists():
                return redirect("notify")
        return redirect(here)
    for e in pupils:
        e.mark = marks.get(e.pk)
        e.now = e.mark.status if e.mark else (A.LEAVE if e.pk in away else A.PRESENT)
    return render(request, "comms/attendance.html", {
        "rooms": rooms, "room": room, "date": day, "today": today(), "pupils": pupils, "statuses": A.STATUSES, "sheet": sheet,
        "period": period, "periods": PERIODS, "pending_leave": LeaveRequest.objects.filter(status=LeaveRequest.PENDING).count(),
        "changes": AttendanceChange.objects.filter(mark__in=marks.values()).select_related("mark__enrollment__student", "user") if sheet else [],
        "labels": dict(A.STATUSES)})


@team("ATTENDANCE")
def notify(request):
    """Today's absent, late and early-leaving students, and whether their parents have been told."""
    marks = list(A.objects.filter(date=today(), period=0, enrollment__student__active=True, enrollment__year__is_current=True)
                 .select_related("enrollment__student", "enrollment__school_class").prefetch_related("enrollment__student__guardians")
                 .order_by("enrollment__school_class__order", "enrollment__section", "enrollment__student__name"))
    rows = [m for m in marks if m.status in A.ALERTS]
    if request.method == "POST":
        language = request.POST.get("language")
        chosen = {int(x) for x in request.POST.getlist("mark") if x.isdigit()}
        picked = []
        templates = {t.kind: t for t in MessageTemplate.objects.filter(approved_at__isnull=False).exclude(kind=None)}
        for mark in rows:
            if mark.pk not in chosen:
                continue
            s.draft(f"att:{mark.pk}", request, templates)  # makes one only if there is none yet
            m = Message.objects.filter(source=f"att:{mark.pk}", status__in=Message.UNSENT).select_related("template", "guardian").first()
            if m:
                wanted = request.POST.get(f"g_{mark.pk}")
                guardian = next((g for g in mark.enrollment.student.guardians.all() if str(g.pk) == wanted), None)
                s.rewrite(m, request, request.user, guardian, language if language in dict(LANGUAGES) else None)
                picked.append(m.pk)
        if not picked:
            flash.error(request, "Tick at least one parent who has not been told yet.")
            return redirect("notify")
        batch = Batch.objects.create(title="Today's attendance", created_by=request.user)
        Message.objects.filter(pk__in=picked).update(batch=batch, status=Message.DRAFT, error="", send_after=None)
        return redirect("group", pk=batch.pk)
    last = {}
    for m in Message.objects.filter(source__in=[f"att:{m.pk}" for m in rows]).exclude(status=Message.CANCELLED).select_related("guardian").order_by("id"):
        last[m.source] = m
    for mark in rows:
        mark.people, mark.message = list(mark.enrollment.student.guardians.all()), last.get(f"att:{mark.pk}")
        chosen = (mark.message and mark.message.guardian) or s.choose_guardian(mark.enrollment.student, "ATTENDANCE")
        mark.guardian, mark.problem = chosen, chosen.problem("ATTENDANCE") if chosen else "No contact saved"
        mark.told = bool(mark.message and mark.message.status in Message.GONE + [Message.OPENED, Message.SENDING])
    show = request.GET.get("show")
    counts = Counter(m.status for m in marks)
    done = {(x.school_class_id, x.section) for x in AttendanceSheet.objects.filter(date=today(), period=0, year__is_current=True)}
    year = AcademicYear.objects.filter(is_current=True).first()
    return render(request, "comms/notify.html", {
        "rows": [m for m in rows if not m.told] if show != "all" else rows, "show": show, "untold": sum(not m.told for m in rows), "told": sum(m.told for m in rows),
        "tally": [(label, counts[k]) for k, label in A.STATUSES], "languages": LANGUAGES, "today": today(),
        "missing": [x for x in sections(year) if (x.school_class_id, x.name) not in done] if year else []})


def decide(leave, approve, user):
    """Approve or refuse student leave. Days already marked absent are corrected, with a note."""
    with transaction.atomic():
        status = LeaveRequest.APPROVED if approve else LeaveRequest.REJECTED
        if not LeaveRequest.objects.filter(pk=leave.pk, status=LeaveRequest.PENDING).update(status=status, decided_by=user):
            return False
        if approve:
            for mark in A.objects.filter(enrollment=leave.enrollment, date__range=(leave.start, leave.end), status=A.ABSENT):
                correct(mark, A.LEAVE, "Leave approved", user)
        fees.log(user, f"{'Approved' if approve else 'Refused'} leave for {leave.enrollment.student.name}")
    return True


@team("ATTENDANCE")
def leaves(request):
    if request.method == "POST":
        leave = get_object_or_404(LeaveRequest.objects.select_related("enrollment__student"), pk=request.POST.get("leave") or 0)
        if decide(leave, request.POST.get("do") == "approve", request.user):
            flash.success(request, "Saved. The parent can see your answer.")
            s.prepare(request, force=True)
        return redirect("student_leaves")
    rows = LeaveRequest.objects.select_related("enrollment__student", "enrollment__school_class", "decided_by")
    return render(request, "comms/leaves.html", {"waiting": rows.filter(status=LeaveRequest.PENDING), "done": rows.exclude(status=LeaveRequest.PENDING)[:50]})


@team("ATTENDANCE")
def reports(request):
    """Compare classes, and find students below the minimum."""
    year = chosen_year(request)
    if not year:
        raise Http404
    school = SchoolSettings.load()
    start = parse_date(request.GET.get("from", "") or "") or year.start_date
    end = parse_date(request.GET.get("to", "") or "") or min(today(), year.end_date)
    people = list(Enrollment.objects.filter(year=year, student__active=True).select_related("student", "school_class").order_by("school_class__order", "section", "student__name"))
    if request.method == "POST":  # prepare low-attendance messages; they wait like all the others
        template = MessageTemplate.objects.filter(kind="low_attendance", approved_at__isnull=False).first()
        made = sum(s.draft(f"low:{x}", request, {"low_attendance": template}) for x in request.POST.getlist("e") if x.isdigit())
        flash.success(request, f"{made} message{'s' if made != 1 else ''} prepared. They are waiting for you to check and send." if made else "These parents were already messaged in the last 30 days.")
        return redirect("messages" if made else "attendance_reports")
    counts = tallies(people, start, end)
    classes = defaultdict(Counter)
    for e in people:
        e.counts, e.score = counts.get(e.pk, Counter()), None
        e.score = score(e.counts, school.leave_counts)
        e.absent, e.days = e.counts[A.ABSENT], sum(e.counts.values())
        classes[e.class_label].update(e.counts)
    return render(request, "comms/attendance_reports.html", {
        "start": start, "end": end, "school": school,
        "classes": [{"name": k, "score": score(c, school.leave_counts), "absent": c[A.ABSENT], "late": c[A.LATE], "leave": c[A.LEAVE]} for k, c in classes.items()],
        "low": sorted((e for e in people if e.score is not None and e.score < school.min_attendance), key=lambda e: e.score), "people": people})


def month_view(enrollment, month):
    """Weeks of the month, each day with its mark, for the calendar."""
    marks = {m.date: m for m in enrollment.attendance.filter(period=0, date__year=month.year, date__month=month.month)}
    return [[(d, marks.get(d)) if d.month == month.month else (None, None) for d in week]
            for week in calendar.Calendar(0).monthdatescalendar(month.year, month.month)]


def history_data(enrollment, wanted):
    try:
        month = Date.fromisoformat(f"{wanted}-01")
    except ValueError:
        month = today().replace(day=1)
    year, leave = enrollment.year, SchoolSettings.load().leave_counts
    months, first = [], year.start_date.replace(day=1)
    while first <= min(year.end_date, today()):
        c = tallies([enrollment.pk], first, fees.add_months(first, 1) - timedelta(days=1)).get(enrollment.pk, Counter())
        months.append({"month": first, "score": score(c, leave), "absent": c[A.ABSENT], "late": c[A.LATE], "leave": c[A.LEAVE], "days": sum(c.values())})
        first = fees.add_months(first, 1)
    return {"e": enrollment, "month": month, "weeks": month_view(enrollment, month), "months": months, "labels": dict(A.STATUSES),
            "year_score": percentages([enrollment.pk]).get(enrollment.pk)}


@team("ATTENDANCE")
def history(request, pk):
    enrollment = get_object_or_404(Enrollment.objects.select_related("student", "school_class", "year"), pk=pk)
    return render(request, "comms/attendance_history.html", history_data(enrollment, request.GET.get("month", "")) | {
        "changes": AttendanceChange.objects.filter(mark__enrollment=enrollment).select_related("mark", "user"),
        "years": enrollment.student.enrollments.select_related("year")})
