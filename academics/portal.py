"""What a parent sees for each child: attendance, results and timetable."""
from django.contrib import messages as flash
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from comms.attendance import history_data
from comms.models import Attendance, LeaveRequest
from exams import pdf
from exams.models import Exam, Paper, Result, Review
from exams.views import file
from fees.access import PARENT, allow
from fees.models import Enrollment, today
from timetable import services as tt
from timetable.views import weekly

from .models import section_of


def child(request, pk):
    return get_object_or_404(Enrollment.objects.select_related("student", "school_class", "year"), pk=pk, student__parent=request.user, student__active=True)


@allow(PARENT)
def attendance(request, pk):
    e = child(request, pk)
    if request.method == "POST":
        if "seen" in request.POST:
            Attendance.objects.filter(pk=request.POST["seen"] or 0, enrollment=e, status=Attendance.ABSENT).update(
                seen_at=timezone.now(), seen_note=request.POST.get("note", "").strip()[:200])
            flash.success(request, "Thank you. The school can see your answer.")
        else:
            start, end, reason = parse_date(request.POST.get("start") or ""), parse_date(request.POST.get("end") or ""), request.POST.get("reason", "").strip()[:300]
            if not start or not end or end < start or (end - start).days > 60 or start < e.year.start_date or end > e.year.end_date or not reason:
                flash.error(request, "Choose correct dates in this school year, and write a reason.")
            elif e.leaves.filter(start__lte=end, end__gte=start).exclude(status=LeaveRequest.REJECTED).exists():
                flash.error(request, "You already asked for leave on some of these days.")
            else:
                LeaveRequest.objects.create(enrollment=e, start=start, end=end, reason=reason, asked_by=request.user)
                flash.success(request, "Leave request sent to the school.")
        return redirect("child_attendance", pk=pk)
    return render(request, "portal/attendance.html", history_data(e, request.GET.get("month", "")) | {
        "tab": "attendance", "today": today(), "leaves": e.leaves.all()[:10], "absent": e.attendance.filter(period=0, status=Attendance.ABSENT).order_by("-date")[:10]})


@allow(PARENT)
def results(request, pk):
    e = child(request, pk)
    rows = list(Result.objects.filter(enrollment=e, exam__stage=Exam.PUBLISHED).select_related("exam").order_by("-exam__start_date"))
    if request.method == "POST":
        paper = Paper.objects.filter(pk=request.POST.get("paper") or 0, exam__in=[r.exam_id for r in rows]).first()
        reason = request.POST.get("reason", "").strip()[:300]
        mine = paper and any(x["paper"] == paper.pk and x["state"] == "" for r in rows for x in r.rows)
        if not mine or not reason:
            flash.error(request, "Choose a subject and write a reason.")
        else:
            with transaction.atomic():
                _, new = Review.objects.get_or_create(paper=paper, enrollment=e, defaults={"reason": reason})
            flash.success(request, "Request sent. The answer will appear here.") if new else flash.error(request, "You already asked about this subject.")
        return redirect("child_results", pk=pk)
    asked = {r.paper_id: r for r in Review.objects.filter(enrollment=e)}
    for r in rows:
        for x in r.rows:
            x["review"] = asked.get(x["paper"])
    return render(request, "portal/results.html", {"e": e, "tab": "results", "rows": rows})


@allow(PARENT)
def card(request, pk, exam):
    result = Result.objects.filter(enrollment=child(request, pk), exam=exam, exam__stage=Exam.PUBLISHED).select_related(
        "exam__year", "enrollment__student", "enrollment__school_class").first()
    if not result:
        raise Http404
    return file(pdf.report_cards(result.exam, [result]), f"{result.exam} {result.enrollment.student.name}", "pdf")


@allow(PARENT)
def timetable(request, pk):
    e = child(request, pk)
    section, date = section_of(e), parse_date(request.GET.get("date") or "") or today()
    context = {"e": e, "tab": "timetable", "date": date, "shown": section.show_timetable}
    if section.show_timetable:
        _, days, rows = weekly("class", section.pk, e.year)
        context |= {"days": days, "rows": rows, "kind": "class", "held": tt.on_date(date, e.year, section=section), "special": tt.followed(section, date)[1]}
    return render(request, "portal/timetable.html", context)
