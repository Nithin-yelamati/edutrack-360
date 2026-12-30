import json
from collections import Counter, defaultdict
from datetime import time, timedelta

from django import forms
from django.contrib import messages as flash
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, ProtectedError, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from django.views.decorators.http import require_POST

from academics.access import teaching_staff
from academics.models import Room, Section, Subject, Teacher, Teaching, sections
from exams.pdf import table_pdf
from exams.views import file
from fees.access import admin_only
from fees.context import chosen_year
from fees.forms import DateInput
from fees.models import AcademicYear, SchoolClass, today

from . import services as s
from .models import DAYS, Bell, BellDay, Change, History, Period, Rules, Slot, SpecialDay, TeacherLeave, Unavailable

DAY = dict(DAYS)


def year_or_404(request):
    year = chosen_year(request)
    if not year:
        raise Http404
    return year


def date_of(request, name="date"):
    return parse_date(request.POST.get(name) or request.GET.get(name) or "") or today()


@admin_only
def overview(request):
    year = year_or_404(request)
    rooms, table = list(sections(year)), s.bells(year)
    filled = Counter(Slot.objects.filter(section__year=year).values_list("section", flat=True))
    wanted = dict(Teaching.objects.filter(section__year=year).order_by().values_list("section").annotate(n=Sum("periods")))
    for x in rooms:
        x.filled, x.space = filled[x.pk], sum(not p.is_break for _, periods in s.week(x, table) for p in periods)
        x.wanted = wanted.get(x.pk, 0)
    leaves = TeacherLeave.objects.select_related("teacher__user")
    uncovered = sum(1 for leave in leaves.filter(status=TeacherLeave.APPROVED, end__gte=today()) for _, rows in s.needs_cover(leave) for x in rows if not x.change)
    return render(request, "timetable/overview.html", {
        "sections": rooms, "clashes": s.clash_report(year), "teachers": Teacher.objects.filter(active=True).select_related("user"), "rooms": Room.objects.all(),
        "subjects": Subject.objects.all(), "waiting": leaves.filter(status=TeacherLeave.PENDING).count(), "uncovered": uncovered, "ready": bool(table)})


# ---------- the drag-and-drop builder ----------

def grid_for(section):
    """Rows of the builder: one per period, with a cell for each day. Days may have different timings."""
    slots = {(x.weekday, x.period_id): x for x in section.slots.select_related("subject", "teacher__user", "room", "period")}
    days = s.week(section)
    rows = []
    for n in range(max((len(p) for _, p in days), default=0)):
        cells = [{"day": d, "period": p[n] if n < len(p) else None, "slot": slots.get((d, p[n].pk)) if n < len(p) else None} for d, p in days]
        rows.append(cells)
    return [DAY[d] for d, _ in days], rows


@admin_only
def build(request, pk):
    section = get_object_or_404(Section.objects.select_related("year", "school_class", "room", "class_teacher__user"), pk=pk)
    if request.method == "POST":
        section.show_timetable = request.POST.get("show") == "yes"
        section.save(update_fields=["show_timetable"])
        s.note(section, "Shown to teachers and parents" if section.show_timetable else "Hidden from teachers and parents", request.user)
        flash.success(request, "Teachers and parents can see this timetable now." if section.show_timetable else "Hidden from teachers and parents.")
        return redirect("build", pk=pk)
    names, rows = grid_for(section)
    used = Counter(section.slots.values_list("subject", flat=True))
    tiles = list(section.teachings.select_related("subject", "teacher__user"))
    for t in tiles:
        t.used = used[t.subject_id]
        t.left = t.periods - t.used
    return render(request, "timetable/build.html", {
        "section": section, "sections": sections(section.year), "days": names, "rows": rows, "tiles": tiles, "rooms": Room.objects.all(),
        "teachers": Teacher.objects.filter(active=True).select_related("user")})


@admin_only
@require_POST
def place(request, pk):
    """Called by the builder. Answers with what is wrong, what needs a yes, or ok."""
    section = get_object_or_404(Section.objects.select_related("year", "school_class"), pk=pk)
    try:
        data = json.loads(request.body)
        slot = Slot.objects.filter(section=section, pk=data.get("slot") or 0).select_related(*s.SLOT).first()
        if data.get("remove"):
            if slot:
                s.remove(slot, request.user)
            return JsonResponse({"ok": True})
        weekday, period = int(data["day"]), Period.objects.get(pk=data["period"])
        teaching = section.teachings.select_related("subject", "teacher__user").filter(pk=data.get("teaching") or 0).first()
        if not slot and not teaching:
            return JsonResponse({"ok": False, "why": "Choose a subject first."})
        subject = slot.subject if slot else teaching.subject
        teacher = Teacher.objects.get(pk=data["teacher"]) if data.get("teacher") else slot.teacher if slot else teaching.teacher
        if "room" in data:
            room = Room.objects.filter(pk=data["room"] or 0).first()
        elif slot:
            room = slot.room
        else:
            room = s.Room.objects.filter(is_lab=True).exclude(slots__weekday=weekday, slots__period__start__lt=period.end, slots__period__end__gt=period.start).first() if teaching.lab else section.room
        warnings = s.place(section, weekday, period, subject, teacher, room, request.user, slot, bool(data.get("sure")))
        return JsonResponse({"ok": not warnings, "ask": warnings})
    except s.TimetableError as error:
        return JsonResponse({"ok": False, "why": str(error)})
    except (ValueError, KeyError, TypeError, Period.DoesNotExist, Teacher.DoesNotExist):
        return JsonResponse({"ok": False, "why": "That did not work. Reload the page and try again."}, status=400)


# ---------- reading timetables ----------

def weekly(kind, pk, year):
    """(title, day names, rows of cells) for a section, teacher, room or subject."""
    if kind == "class":
        who = get_object_or_404(Section.objects.select_related("school_class", "year"), pk=pk)
        filters = {"section": who}
    else:
        model = {"teacher": Teacher, "room": Room, "subject": Subject}.get(kind)
        if not model:
            raise Http404
        who = get_object_or_404(model, pk=pk)
        filters = {kind: who}
    slots = list(Slot.objects.filter(section__year=year, **filters).select_related(*s.SLOT))
    if kind == "class":
        times = sorted({(p.start, p.end, p.name, p.is_break) for _, periods in s.week(who) for p in periods})
    else:
        times = sorted({(x.period.start, x.period.end, x.period.name, False) for x in slots})
    days = sorted({d for d, _ in s.week(who)} if kind == "class" else {x.weekday for x in slots})
    at = defaultdict(list)
    for x in slots:
        at[(x.weekday, x.period.start, x.period.end)].append(x)
    rows = [{"name": name, "start": a, "end": b, "break": rest, "cells": [at[(d, a, b)] for d in days]} for a, b, name, rest in times]
    return who, [DAY[d] for d in days], rows


@teaching_staff
def show(request, kind, pk):
    year = year_or_404(request)
    if not request.is_admin:  # teachers see their own week, and classes whose timetable is shown
        own = kind == "teacher" and pk == request.teacher.pk
        if not own and not (kind == "class" and Section.objects.filter(pk=pk, show_timetable=True).exists()):
            flash.error(request, "That timetable is not shown to teachers yet.")
            return redirect("my_day")
    who, days, rows = weekly(kind, pk, year)
    title = f"Class {who}" if kind == "class" else str(who)
    if "pdf" in request.GET:
        text = lambda x: {"class": f"{x.subject}\n{x.teacher}", "teacher": f"{x.subject}\n{x.section}", "room": f"{x.section}\n{x.subject}", "subject": f"{x.section}\n{x.teacher}"}[kind] + (
            f"\n{x.room}" if x.room and kind != "room" else "")
        lines = [[f"{r['name']} {s.hours(type('P', (), r))}"] + [r["name"] if r["break"] else ", ".join(text(x).replace("\n", ", ") for x in cell) for cell in r["cells"]] for r in rows]
        if not lines:
            flash.error(request, "This timetable is empty.")
            return redirect(request.path)
        return file(table_pdf(f"Timetable: {title}", str(year), [("", ["Period"] + days, lines, [.14] + [.86 / len(days)] * len(days))], landscape=True), f"timetable {title}", "pdf")
    return render(request, "timetable/show.html", {"kind": kind, "who": who, "title": title, "days": days, "rows": rows, "admin": request.is_admin})


@teaching_staff
def day(request):
    """The whole school on one date, with substitutes and cancelled classes."""
    date, year = date_of(request), year_or_404(request)
    rows = s.on_date(date, year)
    if not request.is_admin:
        rows = [x for x in rows if x.section.show_timetable]
    by_section = defaultdict(list)
    for x in rows:
        by_section[x.section].append(x)
    return render(request, "timetable/day.html", {"date": date, "groups": by_section.items(), "changed": sum(bool(x.change) for x in rows), "admin": request.is_admin})


@teaching_staff
def my_day(request):
    teacher = request.teacher
    if not teacher:
        return redirect("timetable")
    date, year = date_of(request), AcademicYear.objects.filter(is_current=True).first()
    if request.method == "POST" and "leave" in request.POST:
        start, end, reason = parse_date(request.POST.get("start") or ""), parse_date(request.POST.get("end") or ""), request.POST.get("reason", "").strip()[:200]
        if not start or not end or end < start or start < today() or (end - start).days > 120 or not reason:
            flash.error(request, "Choose dates from today on, and write a reason.")
        elif teacher.leaves.filter(start__lte=end, end__gte=start).exclude(status=TeacherLeave.REJECTED).exists():
            flash.error(request, "You already asked for leave on some of these days.")
        else:
            TeacherLeave.objects.create(teacher=teacher, start=start, end=end, reason=reason)
            flash.success(request, "Leave request sent.")
        return redirect("my_day")
    rows = [x for x in s.on_date(date, year) if teacher.pk in (x.teacher_id, x.now.pk)] if year else []
    for x in rows:
        x.given = x.teacher_id == teacher.pk and x.now.pk != teacher.pk
        x.extra = x.now.pk == teacher.pk and x.teacher_id != teacher.pk
    notices = list(teacher.notices.all()[:15])
    teacher.notices.filter(seen=False).update(seen=True)
    return render(request, "timetable/my_day.html", {
        "teacher": teacher, "date": date, "before": date - timedelta(days=1), "after": date + timedelta(days=1), "rows": rows, "notices": notices,
        "leaves": teacher.leaves.all()[:6], "today": today()})


# ---------- free teachers, leave and substitutes ----------

@admin_only
def free(request):
    date, year = date_of(request), year_or_404(request)
    held, absent = s.on_date(date, year), s.away(date)
    table = s.bells(year)
    bell = table.get((None, date.weekday()))
    periods = [p for p in bell.periods.all() if not p.is_break] if bell else []
    period = next((p for p in periods if str(p.pk) == request.GET.get("period")), None) or next((p for p in periods if p.end > timezone.localtime().time()), periods[0] if periods else None)
    subject = request.GET.get("subject", "")
    skills = defaultdict(set)
    for t, sub in Teaching.objects.filter(section__year=year).values_list("teacher", "subject__name"):
        skills[t].add(sub)
    people, used = [], {x.room_id for x in held if period and not x.cancelled and s.overlap(x.period, period)}
    for t in Teacher.objects.filter(active=True).select_related("user").prefetch_related("unavailable"):
        mine = [x for x in held if x.now.pk == t.pk and not x.cancelled]
        t.busy = next((x for x in mine if period and s.overlap(x.period, period)), None)
        t.leave, t.today, t.subjects = t.pk in absent, len(mine), sorted(skills[t.pk])
        t.off = any(u.weekday == date.weekday() and period and s.overlap(u, period) for u in t.unavailable.all())
        t.free_periods = [p for p in periods if not any(s.overlap(p, x.period) for x in mine)] if not t.leave else []
        if not subject or subject in t.subjects:
            people.append(t)
    return render(request, "timetable/free.html", {
        "date": date, "periods": periods, "period": period, "subject": subject, "subjects": Subject.objects.all(),
        "free": [t for t in people if period and not (t.busy or t.leave or t.off)], "busy": [t for t in people if t.busy or t.leave or t.off],
        "rooms": [r for r in Room.objects.all() if r.pk not in used] if period else [], "all": people})


@admin_only
def leaves(request):
    if request.method == "POST":
        if "leave" in request.POST:
            leave = get_object_or_404(TeacherLeave, pk=request.POST["leave"] or 0)
            approve = request.POST.get("do") == "approve"
            if s.decide(leave, approve, request.user) and approve:
                return redirect("cover", pk=leave.pk)
        else:  # someone is suddenly away: approve and find cover at once
            teacher = Teacher.objects.filter(pk=request.POST.get("teacher") or 0, active=True).first()
            start, end = date_of(request, "start"), date_of(request, "end")
            if not teacher or end < start or start < today() or (end - start).days > 120:
                flash.error(request, "Choose a teacher, and dates from today on.")
            elif teacher.leaves.filter(status=TeacherLeave.APPROVED, start__lte=end, end__gte=start).exists():
                flash.error(request, f"{teacher} is already on leave on some of these days.")
            else:
                leave = TeacherLeave.objects.create(teacher=teacher, start=start, end=end, reason=request.POST.get("reason", "").strip()[:200] or "Absent",
                                                    status=TeacherLeave.APPROVED, decided_by=request.user)
                return redirect("cover", pk=leave.pk)
        return redirect("teacher_leaves")
    rows = TeacherLeave.objects.select_related("teacher__user", "decided_by")
    active = list(rows.filter(status=TeacherLeave.APPROVED, end__gte=today()))
    for leave in active:
        classes = [x for _, day in s.needs_cover(leave) for x in day]
        leave.count, leave.left = len(classes), sum(not x.change for x in classes)
    return render(request, "timetable/leaves.html", {"waiting": rows.filter(status=TeacherLeave.PENDING), "active": active, "today": today(),
                                                     "past": rows.exclude(status=TeacherLeave.PENDING).filter(end__lt=today())[:20], "teachers": Teacher.objects.filter(active=True).select_related("user")})


@admin_only
def cover(request, pk):
    """Every class a teacher on leave will miss, with the free teachers for each."""
    leave = get_object_or_404(TeacherLeave.objects.select_related("teacher__user"), pk=pk, status=TeacherLeave.APPROVED)
    days = []
    for date, rows in s.needs_cover(leave):
        held, absent = s.on_date(date, rows[0].section.year), s.away(date)
        for x in rows:
            x.free = s.substitutes(x, date, held, absent)
            x.needs = not x.change or (x.change.teacher_id in absent)
        days.append((date, rows))
    return render(request, "timetable/cover.html", {"leave": leave, "days": days, "left": sum(x.needs for _, rows in days for x in rows)})


@admin_only
@require_POST
def cover_save(request):
    slot, date = get_object_or_404(Slot, pk=request.POST.get("slot") or 0), date_of(request)
    try:
        do = request.POST.get("do")
        if do == "undo":
            change = Change.objects.filter(slot=slot, date=date).first()
            if change:
                s.undo(change, request.user)
            flash.success(request, "Back to normal.")
        elif do == "cancel":
            s.cover(slot, date, None, request.user)
            flash.success(request, "Class cancelled for that day.")
        else:
            teacher = get_object_or_404(Teacher, pk=request.POST.get("teacher") or 0)
            s.cover(slot, date, teacher, request.user)
            flash.success(request, f"{teacher} will take this class and has a notice about it.")
    except s.TimetableError as error:
        flash.error(request, str(error))
    leave = request.POST.get("leave", "")
    return redirect("cover", pk=leave) if leave.isdigit() else redirect(f"/timetable/today/?date={date}")


# ---------- setup ----------

@admin_only
def auto(request):
    year = year_or_404(request)
    rooms = list(sections(year))
    if request.method == "POST":
        chosen = [x for x in rooms if str(x.pk) in request.POST.getlist("section")]
        try:
            placed, left = s.generate(chosen, request.user, keep="fresh" not in request.POST)
            flash.success(request, f"{placed} periods placed without a clash.")
            for text in left[:12]:
                flash.warning(request, f"No room for {text}")
            return redirect("build", pk=chosen[0].pk) if len(chosen) == 1 else redirect("timetable")
        except s.TimetableError as error:
            flash.error(request, str(error))
            return redirect("auto_timetable")
    table = s.bells(year)
    wanted = dict(Teaching.objects.filter(section__year=year).order_by().values_list("section").annotate(n=Sum("periods")))
    for x in rooms:
        x.wanted, x.space = wanted.get(x.pk, 0), sum(not p.is_break for _, periods in s.week(x, table) for p in periods)
    return render(request, "timetable/auto.html", {"sections": rooms})


PeriodSet = forms.inlineformset_factory(Bell, Period, fields=["name", "start", "end", "is_break"], extra=2, widgets={
    "start": forms.TimeInput(format="%H:%M", attrs={"type": "time"}), "end": forms.TimeInput(format="%H:%M", attrs={"type": "time"})})


@admin_only
def timings(request):
    year = year_or_404(request)
    if request.method == "POST" and "new" in request.POST:
        name = request.POST["new"].strip()[:40]
        if not name or Bell.objects.filter(name__iexact=name).exists():
            flash.error(request, "Give a new name.")
            return redirect("timings")
        new, old = Bell.objects.create(name=name), Bell.objects.filter(pk=request.POST.get("copy") or 0).first()
        for p in old.periods.all() if old else []:
            Period.objects.create(bell=new, name=p.name, start=p.start, end=p.end, is_break=p.is_break)
        return redirect("bell", pk=new.pk)
    if request.method == "POST":
        cls = SchoolClass.objects.filter(pk=request.POST.get("class") or 0).first()
        lost, by_id = 0, {str(b.pk): b for b in Bell.objects.all()}
        with transaction.atomic():
            for d, _ in DAYS:
                value = request.POST.get(f"d{d}")
                if cls and value == "same":
                    BellDay.objects.filter(year=year, weekday=d, school_class=cls).delete()
                else:
                    BellDay.objects.update_or_create(year=year, weekday=d, school_class=cls, defaults={"bell": by_id.get(value)})
            table = s.bells(year)
            for section in Section.objects.filter(year=year).select_related("year"):
                good = {(d, p.pk) for d, periods in s.week(section, table) for p in periods}
                lost += sum((d, p) not in good for d, p in section.slots.values_list("weekday", "period"))
            if lost:
                transaction.set_rollback(True)
        if lost:
            flash.error(request, f"Not saved. {lost} classes are already in periods that would disappear. Clear those timetables first.")
        else:
            flash.success(request, "Saved.")
        return redirect("timings")
    table = {(b.school_class_id, b.weekday): b for b in BellDay.objects.filter(year=year)}
    own = {c for c, _ in table if c}
    return render(request, "timetable/timings.html", {
        "bells": Bell.objects.prefetch_related("periods"), "week": [(d, name, getattr(table.get((None, d)), "bell_id", None)) for d, name in DAYS],
        "classes": SchoolClass.objects.all(), "special": [(c, [(d, name, table.get((c.pk, d))) for d, name in DAYS]) for c in SchoolClass.objects.filter(pk__in=own)]})


@admin_only
def bell(request, pk):
    b = get_object_or_404(Bell, pk=pk)
    if request.method == "POST" and "delete" in request.POST:
        if BellDay.objects.filter(bell=b).exists() or Slot.objects.filter(period__bell=b).exists():
            flash.error(request, "These timings are in use, so they cannot be deleted.")
            return redirect("bell", pk=pk)
        b.delete()
        return redirect("timings")
    rows = PeriodSet(request.POST or None, instance=b)
    if request.method == "POST" and rows.is_valid():
        kept = sorted((f.cleaned_data for f in rows.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")), key=lambda d: d["start"])
        wrong = next((d["name"] for d in kept if d["end"] <= d["start"]), None) or next((y["name"] for x, y in zip(kept, kept[1:]) if y["start"] < x["end"]), None)
        if wrong:
            flash.error(request, f"Check the times of {wrong}. Periods cannot overlap, and must end after they start.")
        else:
            try:
                with transaction.atomic():
                    rows.save()
                    clashes = [c for year in AcademicYear.objects.filter(sections__slots__period__bell=b).distinct() for c in s.clash_report(year)]
                    if clashes:
                        raise s.TimetableError(f"Not saved. These times would cause a clash. {clashes[0]}")
                    if Slot.objects.filter(period__bell=b, period__is_break=True).exists():
                        raise s.TimetableError("Not saved. A period with classes cannot become a break.")
                flash.success(request, "Timings saved.")
                return redirect("timings")
            except s.TimetableError as error:
                flash.error(request, str(error))
            except ProtectedError:
                flash.error(request, "A period with classes in it cannot be removed.")
            return redirect("bell", pk=pk)
    return render(request, "timetable/bell.html", {"bell": b, "rows": rows})


@admin_only
def rules(request):
    Form = forms.modelform_factory(Rules, fields="__all__")
    form = Form(request.POST if "unassigned" in request.POST else None, instance=Rules.load())
    if request.method == "POST":
        if "remove" in request.POST:
            Unavailable.objects.filter(pk=request.POST["remove"] or 0).delete()
        elif "teacher" in request.POST:
            start, end = parse_time(request.POST.get("start") or "") or time(0), parse_time(request.POST.get("end") or "") or time(23, 59)
            teacher = Teacher.objects.filter(pk=request.POST["teacher"] or 0).first()
            if teacher and end > start and request.POST.get("weekday") in [str(d) for d, _ in DAYS]:
                Unavailable.objects.create(teacher=teacher, weekday=request.POST["weekday"], start=start, end=end)
            else:
                flash.error(request, "Choose a teacher, a day and correct times.")
        elif form.is_valid():
            form.save()
            flash.success(request, "Rules saved.")
        return redirect("timetable_rules")
    return render(request, "timetable/rules.html", {"form": form, "off": Unavailable.objects.select_related("teacher__user"), "days": DAYS,
                                                     "teachers": Teacher.objects.filter(active=True).select_related("user")})


class SpecialForm(forms.ModelForm):
    class Meta:
        model = SpecialDay
        fields = ["title", "start", "end", "follow", "classes"]
        widgets = {"start": DateInput(), "end": DateInput(), "classes": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["follow"].choices = [("", "No classes")] + [c for c in self.fields["follow"].choices if c[0] != ""]

    def clean(self):
        d = super().clean()
        if d.get("start") and d.get("end") and d["end"] < d["start"]:
            self.add_error("end", "Must not be before the first day.")
        return d


@admin_only
def special(request):
    year = year_or_404(request)
    form = SpecialForm(request.POST if "title" in request.POST else None)
    if request.method == "POST":
        if "remove" in request.POST:
            SpecialDay.objects.filter(pk=request.POST["remove"] or 0, year=year).delete()
            flash.success(request, "Removed.")
            return redirect("special_days")
        if form.is_valid():
            form.instance.year = year
            form.save()
            s.note(None, f"Special day: {form.instance.title}, {form.instance.start:%d %b} to {form.instance.end:%d %b}", request.user)
            flash.success(request, "Saved. The daily timetable follows it.")
            return redirect("special_days")
    return render(request, "timetable/special.html", {"form": form, "rows": year.special_days.prefetch_related("classes")})


@admin_only
def workload(request):
    year = year_or_404(request)
    slots = Counter(Slot.objects.filter(section__year=year).values_list("teacher", "weekday"))
    assigned = dict(Teaching.objects.filter(section__year=year).order_by().values_list("teacher").annotate(n=Sum("periods")))
    covered = dict(Change.objects.filter(kind=Change.SUBSTITUTE, slot__section__year=year, date__gte=today() - timedelta(days=30)).order_by().values_list("teacher").annotate(n=Count("id")))
    days = [(d, name) for d, name in DAYS if any(k[1] == d for k in slots)] or DAYS[:6]
    rows = list(Teacher.objects.filter(active=True).select_related("user"))
    for t in rows:
        t.per_day = [slots[(t.pk, d)] for d, _ in days]
        t.total, t.assigned, t.covered = sum(t.per_day), assigned.get(t.pk, 0), covered.get(t.pk, 0)
        t.free = t.max_week - t.total
    rows.sort(key=lambda t: -t.total)
    if "pdf" in request.GET:
        lines = [[t.name] + t.per_day + [t.total, t.max_week, t.covered] for t in rows]
        return file(table_pdf("Teacher workload", str(year), [("", ["Teacher"] + [n[:3] for _, n in days] + ["Week", "Limit", "Substitute, 30 days"], lines, [.28] + [.42 / len(days)] * len(days) + [.1, .1, .1])]), "teacher workload", "pdf")
    return render(request, "timetable/workload.html", {"rows": rows, "days": days})


@admin_only
def history(request):
    rows = History.objects.select_related("section__school_class", "user")
    if request.GET.get("section", "").isdigit():
        rows = rows.filter(section=request.GET["section"])
    return render(request, "timetable/history.html", {"page": Paginator(rows, 50).get_page(request.GET.get("page")), "sections": sections(year_or_404(request)), "query": f"section={request.GET.get('section', '')}"})
