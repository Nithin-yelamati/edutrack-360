"""Filling, approving, numbering and issuing certificates and ID cards."""
import re
from datetime import datetime

from django.db import IntegrityError, transaction

from comms.models import Attendance, BookLoan
from fees.models import AcademicYear, SchoolSettings, today
from fees.receipts import fits
from fees.services import log, with_dues
from fees.templatetags.money import inr, words

from .models import Branch, CertEvent, Certificate, Counter, DeskSettings, IdCard, StaffInfo, StudentInfo

FIELD = re.compile(r"\{(\w+)\}")
AUTO = ["student", "parent", "father", "mother", "admission_no", "class", "year", "dob", "dob_words", "gender", "address", "admitted_on", "admitted_class",
        "dues", "school", "date"]
MANUAL = {"purpose": "Purpose", "reason": "Reason for leaving", "conduct": "Conduct", "last_attended": "Last date of attendance", "left_on": "Date of leaving", "from_date": "From", "to_date": "To",
          "course": "Course name", "event": "Event", "position": "Position or part", "event_date": "Event date", "remarks": "Remarks"}
DATES = {"last_attended", "left_on", "from_date", "to_date", "event_date"}
OPTIONAL = {"remarks", "mother", "father"}  # may stay empty in a table row


class DeskError(Exception):
    """A reason to show to the person using the site."""


def note(cert, user, what):
    CertEvent.objects.create(certificate=cert, user=user, what=what[:300])


def info(student):
    return StudentInfo.objects.get_or_create(student=student)[0]


def last_enrollment(student):
    return student.enrollments.select_related("year", "school_class", "student").order_by("-year__start_date").first()


def day(value):
    return value.strftime("%d-%m-%Y") if value else ""


def read_day(text):
    """A date typed as 12-05-2011, or picked as 2011-05-12."""
    for form in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(text or "").strip(), form).date()
        except ValueError:
            pass
    return None


def day_words(value):
    """12-05-2011 becomes Twelve May Two Thousand Eleven."""
    year = f"{words(value.year // 100)} {words(value.year % 100)}" if 1900 <= value.year < 2000 and value.year % 100 else words(value.year)
    return f"{words(value.day)} {value:%B} {year}"


def last_attended(student):
    mark = Attendance.objects.filter(enrollment__student=student, period=0).exclude(status__in=[Attendance.ABSENT, Attendance.LEAVE]).order_by("-date").first()
    return mark and mark.date


# ---------- clearance for a transfer certificate ----------

def clearance(student):
    """[(what, problem or empty)] for fees and library books, over all years."""
    owed = sum(e.balance for e in with_dues(student.enrollments.all()))
    books = list(BookLoan.objects.filter(enrollment__student=student, returned_on=None))
    rate = SchoolSettings.load().library_fine
    fines = sum(b.days_late * rate for b in BookLoan.objects.filter(enrollment__student=student, returned_on__isnull=False, fine_paid=False))
    return [("Fees", f"{inr(owed)} is unpaid" if owed else ""),
            ("Library books", f"Not returned: {', '.join(b.book for b in books)}" if books else ""),
            ("Library fines", f"{inr(fines)} is unpaid" if fines else "")]


def blocked(cert):
    """What still stops a transfer certificate."""
    if not cert.is_tc:
        return []
    return [f"{name}: {why}" for name, why in clearance(cert.student) if why] + [f"{x}: not ticked" for x in DeskSettings.load().checks if x not in cert.checks]


# ---------- text ----------

def facts(cert):
    e, st, x = cert.enrollment, cert.student, info(cert.student)
    name = {"te": x.name_te, "hi": x.name_hi}.get(cert.language) or st.name
    clear = not any(why for _, why in clearance(st)) if cert.is_tc else True
    out = {"student": name, "parent": st.parent_name, "father": x.father, "mother": x.mother, "admission_no": st.admission_no, "class": e.class_label, "year": e.year.name,
           "dob": day(x.dob), "dob_words": day_words(x.dob) if x.dob else "", "gender": x.gender, "address": x.address, "admitted_on": day(x.admitted_on),
           "admitted_class": x.admitted_class, "school": cert.branch.name, "date": day(today()),
           "dues": {"en": ("Nil", "Pending"), "te": ("లేవు", "ఉన్నాయి"), "hi": ("कोई नहीं", "बकाया है")}[cert.language][not clear]}
    out |= {f"x{n}": x.extra.get(label, "") for n, label in enumerate(DeskSettings.load().extras, 1)}
    return out | {k: v for k, v in cert.values.items() if k in MANUAL}


def fields_of(*texts):
    return list(dict.fromkeys(FIELD.findall(" ".join(texts))))


def known(name):
    return name in AUTO or name in MANUAL or re.fullmatch(r"x\d{1,2}", name)


def compose(cert):
    """(title, text, names of fields still empty). An empty optional table row shows a dash."""
    body, have = getattr(cert.type, cert.language), facts(cert)
    missing, lines = [], []
    for line in body.replace("\r\n", "\n").split("\n"):
        row = "::" in line
        for f in FIELD.findall(line):
            if not str(have.get(f) or "").strip() and not (row and (f in OPTIONAL or re.fullmatch(r"x\d+", f))):
                missing.append(f)
        blank = "-" if row else "........"
        lines.append(FIELD.sub(lambda m: str(have.get(m[1]) or "").strip() or blank, line))
    return getattr(cert.type, f"title_{cert.language}") or cert.type.name, "\n".join(lines).strip(), list(dict.fromkeys(missing))


LABELS = {"dob": "date of birth", "dob_words": "date of birth", "admitted_on": "date of admission", "admitted_class": "class at admission",
          **{k: v.lower() for k, v in MANUAL.items()}}


def ready(cert):
    """Raises if the certificate cannot go forward."""
    _, text, missing = compose(cert)
    if missing:
        raise DeskError("Fill in first: " + ", ".join(dict.fromkeys(LABELS.get(m, m.replace("_", " ")) for m in missing)) + ".")
    if not fits(text):
        raise DeskError("This text has letters or symbols that the PDF cannot print. Use English, Telugu or Hindi.")
    if cert.type.current_only and not cert.student.active:
        raise DeskError(f"{cert.student.name} has left the school, so a {cert.type.name.lower()} cannot be given.")


# ---------- steps ----------

def start(type_, student, language, values, user, status=Certificate.DRAFT, replaces=None):
    e = last_enrollment(student)
    if not e:
        raise DeskError(f"{student.name} has no class yet.")
    if type_.current_only and not student.active:
        raise DeskError(f"{student.name} has left the school, so a {type_.name.lower()} cannot be given.")
    if not getattr(type_, language):
        raise DeskError(f"The {type_.name.lower()} has no wording in this language.")
    values = {"conduct": "Good", "from_date": day(info(student).admitted_on), "to_date": day(info(student).left_on or last_attended(student) or today()),
              "last_attended": day(last_attended(student)), "left_on": day(today())} | {k: v for k, v in values.items() if v}
    needed = fields_of(getattr(type_, language))
    try:
        with transaction.atomic():
            cert = Certificate.objects.create(type=type_, is_tc=type_.is_tc, student=student, enrollment=e, branch=info(student).branch or Branch.first(), language=language,
                                              values={k: str(v)[:200] for k, v in values.items() if k in MANUAL and k in needed and v}, status=status, created_by=user, replaces=replaces)
            note(cert, user, "Asked for online" if status == Certificate.REQUESTED else "Prepared")
    except IntegrityError:
        raise DeskError(f"{student.name} already has a transfer certificate in progress or issued.") from None
    return cert


def lock(cert, *allowed):
    cert = Certificate.objects.select_for_update(of=("self",)).select_related("type", "student", "enrollment__year", "enrollment__school_class", "branch").get(pk=cert.pk)
    if cert.status not in allowed:
        raise DeskError(f"This certificate is now: {cert.get_status_display().lower()}.")
    return cert


@transaction.atomic
def submit(cert, user):
    cert = lock(cert, Certificate.REQUESTED, Certificate.DRAFT)
    ready(cert)
    cert.status = Certificate.PENDING if cert.type.needs_approval else Certificate.APPROVED
    cert.save()
    note(cert, user, "Sent for approval" if cert.type.needs_approval else "Ready to issue. This kind needs no approval")
    return cert


@transaction.atomic
def approve(cert, user, override=""):
    cert = lock(cert, Certificate.PENDING)
    ready(cert)
    stops = blocked(cert)
    if stops and not override:
        raise DeskError("Not clear yet. " + ". ".join(stops) + ".")
    cert.status, cert.approved_by, cert.override = Certificate.APPROVED, user, override[:200] if stops else ""
    cert.save()
    note(cert, user, "Approved" + (f" without clearance: {override}. Open: {'; '.join(stops)}" if stops else ""))
    return cert


@transaction.atomic
def reject(cert, user, why):
    cert = lock(cert, Certificate.REQUESTED, Certificate.DRAFT, Certificate.PENDING, Certificate.APPROVED)
    cert.status, cert.note = Certificate.REJECTED, why[:250]
    cert.save()
    note(cert, user, f"Not approved: {why}")


@transaction.atomic
def send_back(cert, user, why):
    cert = lock(cert, Certificate.PENDING, Certificate.APPROVED)
    cert.status, cert.approved_by, cert.override, cert.note = Certificate.DRAFT, None, "", why[:250]
    cert.save()
    note(cert, user, f"Sent back to the office: {why}")


def next_number(branch, kind):
    year = AcademicYear.objects.filter(start_date__lte=today(), end_date__gte=today()).first() or AcademicYear.objects.filter(is_current=True).first()
    name = year.name if year else str(today().year)
    Counter.objects.get_or_create(branch=branch, kind=kind, year=name)
    row = Counter.objects.select_for_update().get(branch=branch, kind=kind, year=name)
    row.last += 1
    row.save()
    return f"{branch.code}/{kind}/{name}/{row.last:04d}"


@transaction.atomic
def issue(cert, user):
    """Give the number and freeze everything that is printed."""
    cert = lock(cert, Certificate.APPROVED)
    ready(cert)
    if cert.is_tc and not cert.override and blocked(cert):
        raise DeskError("Not clear any more. " + ". ".join(blocked(cert)) + ".")
    old = cert.replaces and Certificate.objects.select_for_update().get(pk=cert.replaces_id)
    if old:
        if old.status not in (Certificate.ISSUED, Certificate.CANCELLED, Certificate.REISSUED):
            raise DeskError("The old certificate was changed meanwhile.")
        old.status = Certificate.REISSUED
        old.save()
    cert.title, cert.text, _ = compose(cert)
    cert.design, cert.issued_on = cert.type.design, today()
    b = cert.branch
    cert.printed = {"school": b.name, "address": b.address, "phone": b.phone, "affiliation": b.affiliation, "student": cert.student.name,
                    "admission_no": cert.student.admission_no, "class": cert.enrollment.class_label, "year": cert.enrollment.year.name}
    cert.number, cert.status, cert.issued_by = next_number(b, cert.type.code), Certificate.ISSUED, user
    cert.fingerprint = cert.sum()
    cert.save()
    note(cert, user, f"Issued as {cert.number}" + (f", in place of {old.number}" if old else ""))
    if old:
        note(old, user, f"Replaced by {cert.number}")
    if cert.is_tc:
        type(cert.student).objects.filter(pk=cert.student_id).update(active=False)
        StudentInfo.objects.filter(student=cert.student).update(left_on=read_day(cert.values.get("left_on")) or today())
        IdCard.objects.filter(student=cert.student, status=IdCard.ACTIVE).update(status=IdCard.CANCELLED, reason="Left the school")
    log(user, f"Issued {cert.type.name.lower()} {cert.number} to {cert.student.name}")
    return cert


@transaction.atomic
def cancel(cert, user, why, back=False):
    cert = lock(cert, Certificate.ISSUED)
    cert.status, cert.note = Certificate.CANCELLED, why[:250]
    cert.save()
    note(cert, user, f"Cancelled: {why}" + (". The student is studying here again" if back and cert.is_tc else ""))
    if cert.is_tc and back:
        type(cert.student).objects.filter(pk=cert.student_id).update(active=True)
        StudentInfo.objects.filter(student=cert.student).update(left_on=None)
    log(user, f"Cancelled certificate {cert.number}: {why}")


@transaction.atomic
def reissue(cert, user, why):
    """Start a new certificate in place of an issued one. The old one is marked as replaced when the new one is issued."""
    cert = lock(cert, Certificate.ISSUED, Certificate.CANCELLED)
    if Certificate.objects.filter(replaces=cert).exists():
        raise DeskError("A replacement was already started for this certificate.")
    if cert.is_tc and cert.status == Certificate.ISSUED:
        cert.status, cert.note = Certificate.CANCELLED, f"Being replaced: {why}"[:250]  # a student can have only one live TC
        cert.save()
    note(cert, user, f"Replacement started: {why}")
    new = start(cert.type, cert.student, cert.language, cert.values, user, replaces=cert)
    new.checks = cert.checks
    new.save()
    return new


# ---------- ID cards ----------

def staff_info(user):
    return StaffInfo.objects.get_or_create(user=user)[0]


@transaction.atomic
def make_cards(students, staff, year, user):
    """Make cards for everyone listed who has no valid one this year. Returns every valid card, new and old."""
    have = {c.student_id or -c.staff_id for c in IdCard.objects.filter(year=year, status=IdCard.ACTIVE)}
    first, made = Branch.first(), 0
    for e in students:
        if e.student_id not in have:
            branch = info(e.student).branch or first
            IdCard.objects.create(student=e.student, enrollment=e, branch=branch, year=year, number=next_number(branch, "ID"), made_by=user)
            made += 1
    for person in staff:
        if -person.pk not in have:
            branch = staff_info(person).branch or first
            IdCard.objects.create(staff=person, branch=branch, year=year, number=next_number(branch, "STF"), made_by=user)
            made += 1
    if made:
        log(user, f"Made {made} ID cards")
    return made


@transaction.atomic
def replace_card(card, user, why):
    card = IdCard.objects.select_for_update().get(pk=card.pk)
    if card.status != IdCard.ACTIVE:
        raise DeskError("This card is not valid any more.")
    card.status, card.reason = IdCard.REPLACED, why[:200]
    card.save()
    new = IdCard.objects.create(student=card.student, staff=card.staff, enrollment=card.enrollment, branch=card.branch, year=card.year, replaces=card,
                                number=next_number(card.branch, "ID" if card.student_id else "STF"), made_by=user)
    log(user, f"Replaced ID card {card.number} with {new.number}: {why}")
    return new
