"""Timetable rules: clashes, special days, substitutes and the automatic generator."""
import random
import time as clock
from collections import Counter, defaultdict
from datetime import timedelta

from django.db import transaction

from academics.models import Room, Section, StaffNotice, Teacher, Teaching
from fees.models import today

from .models import DAYS, Bell, BellDay, Change, History, Rules, Slot, SpecialDay, TeacherLeave, Unavailable

DAY = dict(DAYS)
SLOT = ("section__school_class", "period", "subject", "teacher__user", "room")


class TimetableError(Exception):
    """A problem to show to the person using the site."""


def note(section, text, user):
    History.objects.create(section=section, text=text[:250], user=user)


def hours(period):
    show = lambda t: t.strftime("%I:%M").lstrip("0")
    return f"{show(period.start)}-{show(period.end)}"


def overlap(a, b):
    return a.start < b.end and b.start < a.end


# ---------- which periods a section has ----------

def bells(year):
    """{(class id or None, weekday): Bell or None}. A new year starts with last year's timings."""
    if not BellDay.objects.filter(year=year).exists():
        last = BellDay.objects.exclude(year=year).order_by("-year__start_date").first()
        if last:
            rows = [BellDay(year=year, weekday=b.weekday, school_class=b.school_class, bell=b.bell) for b in BellDay.objects.filter(year=last.year).select_related("bell")]
        else:
            normal, saturday = Bell.objects.first(), Bell.objects.filter(name="Saturday").first() or Bell.objects.first()
            rows = [BellDay(year=year, weekday=d, bell=saturday if d == 5 else normal) for d in range(6)]
        BellDay.objects.bulk_create(rows, ignore_conflicts=True)
    return {(b.school_class_id, b.weekday): b.bell for b in BellDay.objects.filter(year=year).select_related("bell").prefetch_related("bell__periods")}


def bell_for(table, section, weekday):
    return table[(section.school_class_id, weekday)] if (section.school_class_id, weekday) in table else table.get((None, weekday))


def week(section, table=None):
    """[(weekday, [periods])] for the days this section has school."""
    table = table if table is not None else bells(section.year)
    days = [(d, bell_for(table, section, d)) for d, _ in DAYS]
    return [(d, list(b.periods.all())) for d, b in days if b]


# ---------- clash detection ----------

def check(section, weekday, period, subject, teacher, room, ignore=()):
    """Returns (reasons it must not be saved, warnings)."""
    blocks, warnings, rules = [], [], Rules.load()
    if period.is_break:
        blocks.append(f"{period} is a break.")
    if not any(d == weekday and period in periods for d, periods in week(section)):
        blocks.append(f"{section} does not have {period} on {DAY[weekday]}.")
    others = Slot.objects.filter(section__year=section.year, weekday=weekday).exclude(pk__in=ignore).select_related(*SLOT)
    mine = [x for x in others if overlap(x.period, period)]
    for x in mine:
        if x.section_id == section.pk:
            blocks.append(f"{section} already has {x.subject} then.")
        elif x.teacher_id == teacher.pk:
            blocks.append(f"{teacher} is already teaching {x.subject} to {x.section} on {DAY[weekday]}, {hours(x.period)}.")
        if room and x.room_id == room.pk and x.section_id != section.pk:
            blocks.append(f"{room} is already used by {x.section} on {DAY[weekday]}, {hours(x.period)}.")
    put = lambda rule, text: (blocks if rule == Rules.BLOCK else warnings).append(text)
    if any(overlap(u, period) for u in teacher.unavailable.all() if u.weekday == weekday):
        put(rules.unavailable, f"{teacher} is not available on {DAY[weekday]} at this time.")
    if not teacher.teachings.filter(section=section, subject=subject).exists():
        put(rules.unassigned, f"{teacher} is not assigned {subject} for {section}.")
    total = Slot.objects.filter(section__year=section.year, teacher=teacher).exclude(pk__in=ignore).count() + 1
    day = sum(x.teacher_id == teacher.pk for x in others) + 1
    if total > teacher.max_week:
        put(rules.workload, f"{teacher} would have {total} periods a week. The limit is {teacher.max_week}.")
    if day > teacher.max_day:
        put(rules.workload, f"{teacher} would have {day} periods on {DAY[weekday]}. The limit is {teacher.max_day}.")
    if not teacher.active:
        blocks.append(f"{teacher} is not teaching here now.")
    return blocks, warnings


@transaction.atomic
def place(section, weekday, period, subject, teacher, room, user, moving=None, sure=False):
    """Put a class in a period, or move one there. Returns warnings that still need a yes, or an empty list."""
    Rules.objects.select_for_update().get(pk=Rules.load().pk)  # one timetable change at a time, so two people cannot cause a clash
    blocks, warnings = check(section, weekday, period, subject, teacher, room, [moving.pk] if moving else [])
    if blocks:
        raise TimetableError(" ".join(dict.fromkeys(blocks)))
    if warnings and not sure:
        return warnings
    where = f"{DAY[weekday]} {period}"
    if moving:
        if moving.changes.filter(date__gte=today()).exists():
            raise TimetableError("This class has a substitute or is cancelled on a coming day. Undo that first.")
        old = f"{DAY[moving.weekday]} {moving.period}"
        moving.weekday, moving.period, moving.teacher, moving.room = weekday, period, teacher, room
        moving.save()
        note(section, f"{subject}, {teacher}: {old} to {where}" if old != where else f"{subject} on {where}: now {teacher}, {room or 'no room'}", user)
    else:
        Slot.objects.create(section=section, weekday=weekday, period=period, subject=subject, teacher=teacher, room=room)
        note(section, f"Added {subject}, {teacher}: {where}", user)
    return []


@transaction.atomic
def remove(slot, user):
    note(slot.section, f"Removed {slot.subject}, {slot.teacher}: {DAY[slot.weekday]} {slot.period}", user)
    slot.delete()


# ---------- a real date ----------

def followed(section, date, special=None):
    """(weekday whose timetable is used on this date or None for no classes, title of the special day)."""
    if special is None:
        special = SpecialDay.objects.filter(year=section.year, start__lte=date, end__gte=date).prefetch_related("classes")
    for day in special:
        classes = [c.pk for c in day.classes.all()]
        if not classes or section.school_class_id in classes:
            return day.follow, day.title
    return date.weekday(), ""


def on_date(date, year, **filters):
    """Every class really held on a date, with substitutes and cancellations applied."""
    special = list(SpecialDay.objects.filter(year=year, start__lte=date, end__gte=date).prefetch_related("classes"))
    rooms = {x.pk: followed(x, date, special) for x in Section.objects.filter(year=year)}
    changes = {c.slot_id: c for c in Change.objects.filter(date=date, slot__section__year=year).select_related("teacher__user")}
    out = []
    for slot in Slot.objects.filter(section__year=year, **filters).select_related(*SLOT).order_by("period__start", "section__school_class__order", "section__name"):
        if rooms[slot.section_id][0] != slot.weekday:
            continue
        slot.change = changes.get(slot.pk)
        slot.cancelled = bool(slot.change and slot.change.kind == Change.CANCELLED)
        slot.now = slot.change.teacher if slot.change and slot.change.kind == Change.SUBSTITUTE else slot.teacher
        out.append(slot)
    return out


def away(date):
    return set(TeacherLeave.objects.filter(status=TeacherLeave.APPROVED, start__lte=date, end__gte=date).values_list("teacher", flat=True))


def needs_cover(leave):
    """[(date, [classes])] this teacher will miss, from today on."""
    out, date = [], max(leave.start, today())
    from fees.models import AcademicYear
    while date <= leave.end:
        year = AcademicYear.objects.filter(start_date__lte=date, end_date__gte=date).first()
        rows = [x for x in on_date(date, year) if leave.teacher_id in (x.teacher_id, x.now.pk)] if year else []
        if rows:
            out.append((date, rows))
        date += timedelta(days=1)
    return out


def substitutes(slot, date, held=None, absent=None):
    """Teachers free for this class on this date, the best match first."""
    held = held if held is not None else on_date(date, slot.section.year)
    absent = absent if absent is not None else away(date)
    busy, load, covering = defaultdict(list), Counter(), Counter()
    for x in held:
        if not x.cancelled and x.pk != slot.pk:
            busy[x.now.pk].append(x)
            load[x.now.pk] += 1
            covering[x.now.pk] += x.now.pk != x.teacher_id
    weekly = Counter(Slot.objects.filter(section__year=slot.section.year).values_list("teacher", flat=True))
    monday = date - timedelta(days=date.weekday())
    extra = Counter(Change.objects.filter(date__range=(monday, monday + timedelta(days=6)), kind=Change.SUBSTITUTE).exclude(slot=slot, date=date).values_list("teacher", flat=True))
    skills = defaultdict(set)
    for t, subject, cls in Teaching.objects.filter(section__year=slot.section.year).values_list("teacher", "subject", "section__school_class"):
        skills[t].add(("subject", subject))
        skills[t].add(("class", cls))
    out = []
    for t in Teacher.objects.filter(active=True).exclude(pk=slot.teacher_id).select_related("user").prefetch_related("unavailable"):
        if t.pk in absent or any(overlap(x.period, slot.period) for x in busy[t.pk]) or any(
                u.weekday == date.weekday() and overlap(u, slot.period) for u in t.unavailable.all()):
            continue
        t.knows, t.class_ok = ("subject", slot.subject_id) in skills[t.pk], ("class", slot.section.school_class_id) in skills[t.pk]
        t.today, t.covering, t.weekly = load[t.pk], covering[t.pk], weekly[t.pk] + extra[t.pk]
        t.over = t.today + 1 > t.max_day or t.weekly + 1 > t.max_week
        out.append(t)
    return sorted(out, key=lambda t: (t.over, not t.knows, not t.class_ok, t.covering, t.today, t.name))


def tell(teacher, text):
    StaffNotice.objects.create(teacher=teacher, text=text[:300])


@transaction.atomic
def cover(slot, date, teacher, user):
    """Give a class to a substitute, after checking again that they are free. teacher None cancels the class."""
    Rules.objects.select_for_update().get(pk=Rules.load().pk)
    if date < today():
        raise TimetableError("That day is over.")
    slot = Slot.objects.select_related(*SLOT, "section__year").get(pk=slot.pk)
    if not any(x.pk == slot.pk for x in on_date(date, slot.section.year)):
        raise TimetableError("This class is not held on that day.")
    if teacher and teacher.pk not in {t.pk for t in substitutes(slot, date)}:
        raise TimetableError(f"{teacher} is no longer free at that time. Choose someone else.")
    old = Change.objects.filter(slot=slot, date=date).select_related("teacher__user").first()
    if old and old.kind == (Change.SUBSTITUTE if teacher else Change.CANCELLED) and old.teacher == teacher:
        return
    what = f"{slot.subject} for {slot.section}, {date:%a %d %b}, {hours(slot.period)}"
    if old and old.teacher:
        tell(old.teacher, f"You no longer need to take {what}.")
    Change.objects.update_or_create(slot=slot, date=date, defaults={"kind": Change.SUBSTITUTE if teacher else Change.CANCELLED, "teacher": teacher, "by": user})
    if teacher:
        tell(teacher, f"Please take {what}, in place of {slot.teacher}." + (f" Room: {slot.room}." if slot.room else ""))
    note(slot.section, f"{date:%d %b}: {slot.subject}, {slot.period}: " + (f"{teacher} in place of {slot.teacher}" if teacher else "cancelled"), user)


@transaction.atomic
def undo(change, user):
    what = f"{change.slot.subject} for {change.slot.section}, {change.date:%a %d %b}, {hours(change.slot.period)}"
    if change.teacher:
        tell(change.teacher, f"You no longer need to take {what}.")
    note(change.slot.section, f"{change.date:%d %b}: {change.slot.subject}, {change.slot.period}: back to normal", user)
    change.delete()


@transaction.atomic
def decide(leave, approve, user):
    status = TeacherLeave.APPROVED if approve else TeacherLeave.REJECTED
    if not TeacherLeave.objects.filter(pk=leave.pk, status=TeacherLeave.PENDING).update(status=status, decided_by=user):
        return False
    tell(leave.teacher, f"Your leave from {leave.start:%d %b} to {leave.end:%d %b} is {'approved' if approve else 'not approved'}.")
    return True


# ---------- automatic generator ----------

def generate(section_list, user, keep=True, seconds=6):
    """Fill timetables from who teaches what. Never makes a clash; lists what would not fit.
    Tries many random orders for a few seconds and keeps the best."""
    from fees.models import AcademicYear
    if not section_list:
        raise TimetableError("Choose at least one section.")
    year = AcademicYear.objects.get(pk=section_list[0].year_id)
    chosen, table = {x.pk: x for x in section_list}, bells(year)
    fixed = list(Slot.objects.filter(section__year=year).select_related("period"))
    if not keep:
        if Change.objects.filter(slot__section__in=chosen, date__gte=today()).exists():
            raise TimetableError("Some of these classes have substitutes on coming days. Undo those first, or keep what is already there.")
        fixed = [x for x in fixed if x.section_id not in chosen]
    grid = {pk: [(d, p) for d, periods in week(x, table) for p in periods if not p.is_break] for pk, x in chosen.items()}
    labs = list(Room.objects.filter(is_lab=True))
    off = defaultdict(list)
    for u in Unavailable.objects.all():
        off[(u.teacher_id, u.weekday)].append(u)
    have, jobs = Counter((x.section_id, x.subject_id) for x in fixed), []
    for t in Teaching.objects.filter(section__in=chosen, teacher__active=True).select_related("teacher__user", "subject"):
        jobs += [t] * max(t.periods - have[(t.section_id, t.subject_id)], 0)
    if not jobs:
        raise TimetableError("There is nothing to place. Set who teaches what, or these timetables are already full.")
    demand, rng = Counter(t.teacher_id for t in jobs), random.Random(1)
    best, best_left, stop = None, None, clock.monotonic() + seconds
    while clock.monotonic() < stop and best_left != []:
        teacher_busy, room_busy, section_busy = defaultdict(list), defaultdict(list), set()
        per_day, per_week, same_day = Counter(), Counter(), Counter()
        for x in fixed:
            teacher_busy[(x.teacher_id, x.weekday)].append(x.period)
            section_busy.add((x.section_id, x.weekday, x.period_id))
            per_day[(x.teacher_id, x.weekday)] += 1
            per_week[x.teacher_id] += 1
            same_day[(x.section_id, x.subject_id, x.weekday)] += 1
            if x.room_id:
                room_busy[(x.room_id, x.weekday)].append(x.period)
        placed, left = [], []
        order = sorted(jobs, key=lambda t: (-t.lab, -demand[t.teacher_id] + rng.random() * 6))
        for t in order:
            options = []
            for d, p in grid[t.section_id]:
                if ((t.section_id, d, p.pk) in section_busy or per_day[(t.teacher_id, d)] >= t.teacher.max_day or per_week[t.teacher_id] >= t.teacher.max_week
                        or any(overlap(p, q) for q in teacher_busy[(t.teacher_id, d)]) or any(overlap(p, u) for u in off[(t.teacher_id, d)])):
                    continue
                room = chosen[t.section_id].room
                if t.lab:
                    room = next((r for r in labs if not any(overlap(p, q) for q in room_busy[(r.pk, d)])), None)
                    if not room:
                        continue
                elif room and any(overlap(p, q) for q in room_busy[(room.pk, d)]):
                    continue
                options.append((same_day[(t.section_id, t.subject_id, d)], per_day[(t.teacher_id, d)] + rng.random() * 2, d, p, room))
            if not options:
                left.append(t)
                continue
            _, _, d, p, room = min(options, key=lambda o: o[:2])
            placed.append((t, d, p, room))
            section_busy.add((t.section_id, d, p.pk))
            teacher_busy[(t.teacher_id, d)].append(p)
            per_day[(t.teacher_id, d)] += 1
            per_week[t.teacher_id] += 1
            same_day[(t.section_id, t.subject_id, d)] += 1
            if room:
                room_busy[(room.pk, d)].append(p)
        if best is None or len(left) < len(best_left):
            best, best_left = placed, left
    with transaction.atomic():
        Rules.objects.select_for_update().get(pk=Rules.load().pk)
        if set(Slot.objects.filter(section__year=year).values_list("pk", flat=True)) - set(x.pk for x in fixed) - set(
                Slot.objects.filter(section__in=chosen).values_list("pk", flat=True) if not keep else []):
            raise TimetableError("Someone changed the timetable meanwhile. Please run it again.")
        if not keep:
            Slot.objects.filter(section__in=chosen).delete()
        Slot.objects.bulk_create(Slot(section_id=t.section_id, weekday=d, period=p, subject=t.subject, teacher=t.teacher, room=room) for t, d, p, room in best)
        for pk, x in chosen.items():
            note(x, f"Automatic timetable: {sum(t.section_id == pk for t, *_ in best)} periods placed", user)
    missing = Counter((chosen[t.section_id], t.subject, t.teacher) for t in best_left)
    return len(best), [f"{sec}: {n} period{'s' if n > 1 else ''} of {sub} ({teacher})" for (sec, sub, teacher), n in missing.items()]


def clash_report(year):
    """Every clash in the whole timetable. Empty when all is well; used by tests and the overview page."""
    out, rows = [], list(Slot.objects.filter(section__year=year).select_related(*SLOT))
    by_day = defaultdict(list)
    for x in rows:
        for y in by_day[x.weekday]:
            if overlap(x.period, y.period):
                if x.teacher_id == y.teacher_id:
                    out.append(f"{x.teacher}: {x.section} and {y.section}, {DAY[x.weekday]} {hours(x.period)}")
                if x.room_id and x.room_id == y.room_id:
                    out.append(f"{x.room}: {x.section} and {y.section}, {DAY[x.weekday]} {hours(x.period)}")
        by_day[x.weekday].append(x)
    return out
