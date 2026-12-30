"""Marks, results, ranks, seating and retests."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from academics.models import sections
from comms.attendance import percentages
from fees.models import Enrollment, InstallmentLine, today
from fees.services import log, with_dues

from .models import Exam, Mark, MarkChange, Paper, Result, Retest, Seat, Sheet, plain


class ExamError(Exception):
    """A problem to show to the person using the site."""


# ---------- who writes what ----------

def writers(exam):
    """Everyone in the exam: the whole class, or only those listed for a retest."""
    rows = Enrollment.objects.filter(year=exam.year, school_class__in=exam.classes.all(), student__active=True)
    if exam.parent_id:
        rows = rows.filter(retest__paper__exam=exam).distinct()
    return rows.select_related("student", "school_class", "year").order_by("school_class__order", "section", "student__name")


def paper_writers(paper, section):
    rows = section.enrollments
    return rows.filter(retest__paper=paper) if paper.exam.parent_id else rows


def exam_sections(exam):
    return [x for x in sections(exam.year).filter(school_class__in=exam.classes.all())]


def sheet_list(exam):
    """Every (paper, section) that needs marks, with progress."""
    done = {(x.paper_id, x.section_id): x for x in Sheet.objects.filter(paper__exam=exam).select_related("verified_by")}
    entered = Counter(Mark.objects.filter(paper__exam=exam).values_list("paper_id", "enrollment__section"))
    people = Counter((e.school_class_id, e.section) for e in writers(exam))
    if exam.parent_id:
        people = Counter(Retest.objects.filter(paper__exam=exam, enrollment__student__active=True).values_list("paper_id", "enrollment__section"))
    papers, out = defaultdict(list), []
    for p in exam.papers.select_related("subject", "school_class"):
        papers[p.school_class_id].append(p)
    for section in exam_sections(exam):
        for p in papers[section.school_class_id]:
            count = people[(p.pk if exam.parent_id else p.school_class_id, section.name)]
            if count:
                out.append({"paper": p, "section": section, "count": count, "entered": entered[(p.pk, section.name)], "sheet": done.get((p.pk, section.pk))})
    return out


# ---------- marks ----------

def may_edit(user_is_admin, teacher, paper, section):
    """Returns "" if this person may enter these marks now, or the reason they may not."""
    exam = paper.exam
    if user_is_admin:
        return ""
    if not teacher or not teacher.teachings.filter(section=section, subject=paper.subject).exists():
        return f"Only the {paper.subject} teacher of {section} can enter these marks."
    if exam.stage != Exam.ENTRY:
        return "The principal has approved these results. Ask an admin to correct them."
    if exam.marks_deadline and today() > exam.marks_deadline:
        return f"Marks entry closed on {exam.marks_deadline:%d %b %Y}. Ask an admin to extend it."
    return ""


def read_marks(paper, raw):
    """Turns typed values into numbers. raw has internal, practical, external and state. Raises ExamError."""
    state = {"": Mark.OK, "OK": Mark.OK, "WROTE": Mark.OK, "AB": Mark.ABSENT, "ABSENT": Mark.ABSENT, "EX": Mark.EXEMPT, "EXEMPTED": Mark.EXEMPT}.get(
        str(raw.get("state") or "").strip().upper())
    if state is None:
        raise ExamError(f"\"{raw['state']}\" is not a status. Use AB for absent or EX for exempted.")
    out = {"state": state, "internal": None, "practical": None, "external": None}
    if state != Mark.OK:
        return out
    for part, most in paper.parts:
        text = str(raw.get(part) if raw.get(part) is not None else "").strip()
        if text.upper() in ("AB", "ABSENT"):
            return {"state": Mark.ABSENT, "internal": None, "practical": None, "external": None}
        if not text:
            continue
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ExamError(f"\"{text}\" is not a number.") from None
        if not value.is_finite() or value < 0 or value > most:
            raise ExamError(f"{part.title()} marks must be between 0 and {most}, not {text}.")
        if value != value.quantize(Decimal("0.01")):
            raise ExamError("Use at most two decimal places.")
        out[part] = value
    return out


def complete(paper, mark):
    return bool(mark) and (mark.state != Mark.OK or all(getattr(mark, part) is not None for part, _ in paper.parts))


@transaction.atomic
def save_marks(paper, section, values, user, reason=""):
    """values is {enrollment id: result of read_marks}. A change to checked marks needs a reason."""
    exam = Exam.objects.select_for_update().get(pk=paper.exam_id)
    people = {e.pk: e for e in paper_writers(paper, section)}
    old = {m.enrollment_id: m for m in Mark.objects.filter(paper=paper, enrollment__in=people)}
    checked = exam.stage != Exam.ENTRY or Sheet.objects.filter(paper=paper, section=section).exists()
    changed = 0
    for pk, new in values.items():
        if pk not in people:
            continue
        mark = old.get(pk)
        blank = new["state"] == Mark.OK and not any(new[p] is not None for p in Paper.PARTS)
        if not mark:
            if not blank:
                Mark.objects.create(paper=paper, enrollment=people[pk], **new)
                changed += 1
            continue
        if all(getattr(mark, k) == v for k, v in new.items()):
            continue
        if checked and not reason:
            raise ExamError("These marks were already checked. Give a reason for the change.")
        if checked and not complete(paper, Mark(paper=paper, **new)):
            raise ExamError(f"Marks for {people[pk].student.name} cannot be left empty now.")
        before = mark.words()
        for k, v in new.items():
            setattr(mark, k, v)
        mark.save()
        MarkChange.objects.create(mark=mark, old=before, new=mark.words(), reason=reason or "Changed during entry", user=user)
        changed += 1
    if changed and exam.stage != Exam.ENTRY:
        store_results(exam)
    if changed:
        log(user, f"{changed} marks saved: {exam}, {paper.subject}, {section}" + (f". Reason: {reason}" if reason else ""))
    return changed


@transaction.atomic
def verify(paper, section, user):
    marks = {m.enrollment_id: m for m in Mark.objects.filter(paper=paper)}
    missing = [e.student.name for e in paper_writers(paper, section) if not complete(paper, marks.get(e.pk))]
    if missing:
        raise ExamError(f"Marks are missing for {', '.join(missing[:4])}{' and others' if len(missing) > 4 else ''}.")
    Sheet.objects.get_or_create(paper=paper, section=section, defaults={"verified_by": user})
    log(user, f"Confirmed the marks: {paper.exam}, {paper.subject}, {section}")


# ---------- results ----------

def two(value):
    """Cut, not rounded, to two places, so 90.999% never shows as 91% beside a lower grade."""
    return (Decimal(value.numerator * 100 // value.denominator) / 100).quantize(Decimal("0.01"))


def rank(rows, rule):
    """[(row, score)] with the best score first gives {row: rank}."""
    out, last, place, seen = {}, None, 0, 0
    for row, score in sorted(rows, key=lambda x: x[1], reverse=True):
        seen += 1
        if score != last:
            place, last = (place + 1 if rule == Exam.DENSE else seen), score
        out[row] = place
    return out


def compute(exam):
    """Totals, percentages, grades, pass or fail and every rank, worked out from the marks."""
    papers = defaultdict(list)
    for p in exam.papers.select_related("subject").order_by("subject__order", "subject__name"):
        papers[p.school_class_id].append(p)
    marks = {(m.paper_id, m.enrollment_id): m for m in Mark.objects.filter(paper__exam=exam)}
    listed = set(Retest.objects.filter(paper__exam=exam).values_list("paper_id", "enrollment_id")) if exam.parent_id else None
    scale = exam.scale
    results = []
    for e in writers(exam):
        rows, total, most, missing, failed = [], Fraction(0), 0, 0, False
        for p in papers[e.school_class_id]:
            if listed is not None and (p.pk, e.pk) not in listed:
                continue
            m = marks.get((p.pk, e.pk))
            row = {"paper": p.pk, "subject": p.subject.name, "subject_id": p.subject_id, "max": p.maximum, "pass": p.pass_marks,
                   "parts": [[part, plain(getattr(m, part)) if m else "", top] for part, top in p.parts]}
            if not complete(p, m):
                missing += 1
                rows.append(row | {"state": "", "got": "", "grade": "", "ok": None})
                continue
            if m.state == Mark.EXEMPT:
                rows.append(row | {"state": "EX", "got": "", "grade": "", "ok": True})
                continue
            got = Fraction(0) if m.state == Mark.ABSENT else sum((Fraction(getattr(m, part)) for part, _ in p.parts), Fraction(0))
            ok = m.state == Mark.OK and got >= p.pass_marks and (m.external or 0) >= p.pass_external
            failed |= not ok
            total, most = total + got, most + p.maximum
            share = 100 * got / p.maximum if p.maximum else Fraction(0)
            rows.append(row | {"state": m.state if m.state != Mark.OK else "", "got": plain(Decimal(got.numerator) / got.denominator),
                               "grade": "" if m.state == Mark.ABSENT else scale.grade(share), "ok": ok})
        if not rows:
            continue
        percent = 100 * total / most if most else Fraction(0)
        results.append({"e": e, "rows": rows, "total": Decimal(total.numerator) / total.denominator, "maximum": most, "exact": percent,
                        "percent": two(percent), "grade": scale.grade(percent) if not missing and most else "", "missing": missing,
                        "status": "" if missing else Result.FAIL if failed else Result.PASS})
    ranked = [] if exam.parent_id else [r for r in results if r["status"] and r["maximum"] and (r["status"] == Result.PASS or exam.rank_failed)]

    def score(r):
        first = r["exact"]
        if exam.tie_rule != Exam.SUBJECT:
            return (first,)
        deciding = next((x for x in r["rows"] if x["subject_id"] == exam.tie_subject_id and x["got"]), None)
        return first, Fraction(deciding["got"]) / deciding["max"] if deciding else Fraction(0)

    for name, group in (("school_rank", lambda r: 0), ("class_rank", lambda r: r["e"].school_class_id),
                        ("section_rank", lambda r: (r["e"].school_class_id, r["e"].section))):
        groups = defaultdict(list)
        for r in ranked:
            groups[group(r)].append((r["e"].pk, score(r)))
        places = {pk: n for rows in groups.values() for pk, n in rank(rows, exam.tie_rule).items()}
        for r in results:
            r[name] = places.get(r["e"].pk)
    return results


def store_results(exam):
    rows = compute(exam)
    if any(r["missing"] for r in rows):
        raise ExamError("Some marks are missing, so results cannot be worked out.")
    attendance = percentages([r["e"].pk for r in rows])
    exam.results.all().delete()
    Result.objects.bulk_create(Result(
        exam=exam, enrollment=r["e"], total=r["total"], maximum=r["maximum"], percent=r["percent"], grade=r["grade"], status=r["status"],
        class_rank=r["class_rank"], section_rank=r["section_rank"], school_rank=r["school_rank"], attendance=attendance.get(r["e"].pk),
        rows=r["rows"]) for r in rows)
    return len(rows)


@transaction.atomic
def approve(exam, user):
    exam = Exam.objects.select_for_update().get(pk=exam.pk)
    waiting = [x for x in sheet_list(exam) if not x["sheet"]]
    if waiting:
        x = waiting[0]
        raise ExamError(f"{len(waiting)} mark sheets are not confirmed yet, for example {x['paper'].subject} for {x['section']}.")
    if exam.stage != Exam.ENTRY:
        raise ExamError("These results are already approved.")
    count = store_results(exam)
    if not count:
        raise ExamError("There are no students or papers in this exam.")
    exam.stage, exam.approved_by = Exam.APPROVED, user
    exam.save()
    log(user, f"Approved the results of {exam}")


@transaction.atomic
def move(exam, stage, user):
    """Publish, take back from parents, or reopen for marks entry."""
    allowed = {(Exam.APPROVED, Exam.PUBLISHED): "Published", (Exam.PUBLISHED, Exam.APPROVED): "Took back", (Exam.APPROVED, Exam.ENTRY): "Reopened"}
    exam = Exam.objects.select_for_update().get(pk=exam.pk)
    word = allowed.get((exam.stage, stage))
    if not word:
        raise ExamError("That step is not possible now.")
    exam.stage, exam.published_at = stage, timezone.now() if stage == Exam.PUBLISHED else None
    exam.save()
    if stage == Exam.ENTRY:
        exam.results.all().delete()
    log(user, f"{word} the results of {exam}")


def previous(exam):
    """The last approved exam before this one in the same year."""
    return Exam.objects.filter(year=exam.year, parent=None, start_date__lt=exam.start_date).exclude(stage=Exam.ENTRY).first()


def analysis(rows):
    """Class performance and subject strengths, from compute() rows that are complete."""
    rows = [r for r in rows if not r["missing"] and r["maximum"]]
    subjects = defaultdict(list)
    for r in rows:
        for x in r["rows"]:
            if x["got"] != "" and x["state"] != "AB" and x["max"]:
                subjects[x["subject"]].append((100 * float(x["got"]) / x["max"], x, r["e"]))
    table = []
    for name, items in subjects.items():
        best = max(p for p, _, _ in items)
        table.append({"name": name, "average": sum(p for p, _, _ in items) / len(items), "passed": 100 * sum(bool(x["ok"]) for _, x, _ in items) / len(items),
                      "best": max(float(x["got"]) for _, x, _ in items), "worst": min(float(x["got"]) for _, x, _ in items),
                      "toppers": [(e, x) for p, x, e in items if p == best]})
    table.sort(key=lambda x: x["average"])
    percents = [float(r["exact"]) for r in rows]
    return {"subjects": table, "count": len(rows), "passed": sum(r["status"] == Result.PASS for r in rows), "weak": [x for x in table if x["average"] < 50 or x["passed"] < 60],
            "average": sum(percents) / len(percents) if percents else 0, "best": max(percents, default=0), "worst": min(percents, default=0)}


# ---------- hall tickets, seating, retests ----------

def held(exam, people):
    """Students whose hall ticket is held for unpaid fees."""
    ids = [e.pk for e in people]
    if exam.hold == "ANY":
        return set(with_dues(Enrollment.objects.filter(pk__in=ids)).filter(due_now__gt=0).values_list("pk", flat=True))
    if exam.hold == "FEE" and exam.hold_fee_id:
        rows = InstallmentLine.objects.filter(installment__enrollment__in=ids, category=exam.hold_fee_id, installment__due_date__lte=today())
        return {pk for pk, due, paid in rows.order_by().values_list("installment__enrollment").annotate(a=Sum("amount"), b=Sum("paid")) if due > paid}
    return set()


@transaction.atomic
def make_seating(exam, rooms, user):
    """Mix the classes so that neighbours usually write different papers."""
    groups = defaultdict(list)
    for e in writers(exam):
        groups[e.school_class_id].append(e)
    total, space = sum(map(len, groups.values())), sum(r.seats for r in rooms)
    if total > space:
        raise ExamError(f"{total} students need seats, but these rooms have {space}.")
    order, last = [], None
    while any(groups.values()):  # always take from the largest class that is not the neighbour's class
        ready = sorted((k for k, g in groups.items() if g), key=lambda k: (k == last, -len(groups[k])))
        last = ready[0]
        order.append(groups[last].pop(0))
    exam.seats.all().delete()
    places = [(r, n) for r in rooms for n in range(1, r.seats + 1)]
    Seat.objects.bulk_create(Seat(exam=exam, enrollment=e, room=r, number=n) for e, (r, n) in zip(order, places))
    log(user, f"Made the seating plan for {exam}")
    return total


@transaction.atomic
def make_retest(exam, name, start, user):
    """A supplementary exam with only the papers and students that failed."""
    if exam.stage == Exam.ENTRY or exam.parent_id:
        raise ExamError("Approve the results of the main exam first.")
    failed = defaultdict(list)
    for r in exam.results.filter(status=Result.FAIL):
        for x in r.rows:
            if x["ok"] is False:
                failed[x["paper"]].append(r.enrollment_id)
    if not failed:
        raise ExamError("Nobody failed, so there is nothing to retest.")
    new = Exam.objects.create(year=exam.year, name=name, start_date=start, scale=exam.scale, pass_percent=exam.pass_percent, centre=exam.centre,
                              instructions=exam.instructions, parent=exam)
    papers = Paper.objects.filter(pk__in=failed)
    new.classes.set({p.school_class_id for p in papers})
    for p in papers:
        old, p.pk, p.exam, p._state.adding = p.pk, None, new, True
        p.date = p.start = p.end = None
        p.save()
        Retest.objects.bulk_create(Retest(paper=p, enrollment_id=pk) for pk in failed[old])
    log(user, f"Made the retest {new}")
    return new


def spread_dates(exam, school_class, start, end, gap=0):
    """Give each paper of a class its own day, skipping Sundays."""
    day = exam.start_date
    for p in exam.papers.filter(school_class=school_class).order_by("subject__order", "subject__name"):
        if day.weekday() == 6:
            day += timedelta(days=1)
        p.date, p.start, p.end = day, start, end
        p.save()
        day += timedelta(days=1 + gap)


def clashes(exam):
    """Two papers of one class at the same time."""
    out, by_day = [], defaultdict(list)
    for p in exam.papers.exclude(date=None).exclude(start=None).exclude(end=None).select_related("subject", "school_class"):
        for q in by_day[(p.school_class_id, p.date)]:
            if p.start < q.end and q.start < p.end:
                out.append(f"Class {p.school_class}: {p.subject} and {q.subject} overlap on {p.date:%d %b}.")
        by_day[(p.school_class_id, p.date)].append(p)
    return out
