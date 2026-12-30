"""The fee engine: schedules, payments, dues."""
import calendar
from datetime import date
from urllib.parse import quote, urlencode

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q, Sum
from django.db.models.functions import Coalesce

from .models import (
    AcademicYear, ActivityLog, Enrollment, FeeCategory, FeeItem, FeeStructure, Installment,
    InstallmentLine, InstallmentPlan, Payment, PlanSlot, SchoolClass, SchoolSettings, StudentFee, today,
)
from .templatetags.money import inr


class FeeError(Exception):
    """A problem to show to the person using the site."""


def log(user, action):
    ActivityLog.objects.create(user=user if user and user.is_authenticated else None, action=action[:250])


# ---------- installment plans ----------

def add_months(day, months):
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def default_slots(year, frequency, due_day=10):
    """Suggested installments as (label, due date, share)."""
    first = year.start_date.replace(day=due_day)
    if first < year.start_date:
        first = year.start_date
    months = (year.end_date.year - first.year) * 12 + year.end_date.month - first.month + 1
    on_day = lambda n: first if n == 0 else add_months(first.replace(day=due_day), n)
    if frequency == InstallmentPlan.MONTHLY:
        return [(on_day(n).strftime("%B %Y"), on_day(n), 1) for n in range(months)]
    if frequency == InstallmentPlan.TERM:
        return [(f"Term {n + 1}", on_day(n * months // 3), 1) for n in range(3)]
    if frequency == InstallmentPlan.HALF:
        return [("First half", on_day(0), 1), ("Second half", on_day(months // 2), 1)]
    return [("Full year", first, 1)]


def create_plan(year, name, frequency, due_day=10):
    plan = InstallmentPlan.objects.create(year=year, name=name, frequency=frequency)
    PlanSlot.objects.bulk_create(
        PlanSlot(plan=plan, label=l, due_date=d, share=s) for l, d, s in default_slots(year, frequency, due_day)
    )
    return plan


def split(amount, shares):
    """Split rupees by share, in round tens. The first part takes the small remainder,
    so later installments are equal and the parts always add up to the amount."""
    total = sum(shares)
    parts = [amount * share // total // 10 * 10 for share in shares]
    parts[0] += amount - sum(parts)
    return parts


# ---------- schedules ----------

def student_fees(enrollment):
    """[(category, amount)] this student is charged for the year."""
    custom = {c.category_id: c for c in enrollment.custom_fees.select_related("category")}
    result, seen = [], set()
    for item in enrollment.structure.items.select_related("category"):
        seen.add(item.category_id)
        own = custom.get(item.category_id)
        if item.category.new_only and not enrollment.is_new:
            continue
        if not item.compulsory and not (own and own.included):
            continue
        amount = own.amount if own and own.amount is not None else item.amount
        result.append((item.category, amount))
    for own in custom.values():  # a fee only this student has
        if own.category_id not in seen and own.included and own.amount:
            result.append((own.category, own.amount))
    return [(c, a) for c, a in result if a]


def build_schedule(fees, slots, joined_on=None, monthly=False):
    """[(label, due date, [(category, amount)])]

    Someone joining mid-year on a monthly plan is charged only from the month they join.
    On other plans they pay the full amount, and dates already past move to the joining date.
    """
    slots = list(slots)
    if not slots:
        return []
    active = list(range(len(slots)))
    if joined_on and monthly:
        month = (joined_on.year, joined_on.month)
        active = [i for i in active if (slots[i][1].year, slots[i][1].month) >= month] or active[-1:]
    rows = {i: [] for i in active}
    for category, amount in fees:
        if category.billing == FeeCategory.ONCE:
            rows[active[0]].append((category, amount))
        else:
            for i, part in enumerate(split(amount, [s[2] for s in slots])):
                if i in rows and part:
                    rows[i].append((category, part))
    return [
        (slots[i][0], max(slots[i][1], joined_on) if joined_on else slots[i][1], lines)
        for i, lines in rows.items() if lines
    ]


@transaction.atomic
def generate_schedule(enrollment):
    """Rebuild a student's installments. Money already paid is kept and applied again."""
    enrollment = Enrollment.objects.select_for_update(of=("self",)).select_related("structure", "plan").get(pk=enrollment.pk)
    slots = [(s.label, s.due_date, s.share) for s in enrollment.plan.slots.all()]
    rows = build_schedule(
        student_fees(enrollment), slots, enrollment.joined_on,
        enrollment.plan.frequency == InstallmentPlan.MONTHLY,
    )
    enrollment.installments.all().delete()
    for label, due, lines in rows:
        inst = Installment.objects.create(
            enrollment=enrollment, label=label, due_date=due, amount=sum(a for _, a in lines)
        )
        InstallmentLine.objects.bulk_create(
            InstallmentLine(installment=inst, category=c, amount=a) for c, a in lines
        )
    reallocate(enrollment)


def regenerate(enrollments):
    count = 0
    for enrollment in enrollments:
        generate_schedule(enrollment)
        count += 1
    return count


def reallocate(enrollment):
    """Spread all confirmed money over the installments, oldest first."""
    left = enrollment.payments.filter(status=Payment.CONFIRMED).aggregate(t=Sum("amount"))["t"] or 0
    for inst in enrollment.installments.prefetch_related("lines"):
        used = 0
        for line in inst.lines.all():
            paid = min(left, line.amount)
            left -= paid
            used += paid
            if line.paid != paid:
                line.paid = paid
                line.save(update_fields=["paid"])
        if inst.paid != used:
            inst.paid = used
            inst.save(update_fields=["paid"])
    return left  # money beyond what is billed


# ---------- dues ----------

def with_dues(queryset, on=None):
    """Adds total, paid, balance and due_now. Worked out from today's date, so dues move on daily."""
    on = on or today()
    unpaid = F("installments__amount") - F("installments__paid")
    return queryset.annotate(
        total=Coalesce(Sum("installments__amount"), 0),
        paid_total=Coalesce(Sum("installments__paid"), 0),
        balance=Coalesce(Sum(unpaid), 0),
        due_now=Coalesce(Sum(unpaid, filter=Q(installments__due_date__lte=on)), 0),
    )


def dues_of(enrollment):
    return with_dues(Enrollment.objects.filter(pk=enrollment.pk)).get()


# ---------- payments ----------

@transaction.atomic
def confirm_payment(payment, user=None):
    """Accept a payment, give it a receipt number and freeze what it paid for."""
    enrollment = Enrollment.objects.select_for_update(of=("self",)).get(pk=payment.enrollment_id)
    if payment.pk:
        payment = Payment.objects.select_for_update(of=("self",)).get(pk=payment.pk)
        if payment.status != Payment.PENDING:
            raise FeeError("This payment has already been handled.")
    balance = dues_of(enrollment).balance
    if payment.amount > balance:
        raise FeeError(f"{inr(payment.amount)} is more than the balance of {inr(balance)}.")
    lines = InstallmentLine.objects.filter(installment__enrollment=enrollment)
    before = dict(lines.values_list("id", "paid"))
    school = SchoolSettings.objects.select_for_update().get(pk=SchoolSettings.load().pk)
    school.last_receipt += 1
    school.save(update_fields=["last_receipt"])
    payment.receipt_no = f"{school.receipt_prefix}-{enrollment.year}-{school.last_receipt:05d}"
    payment.status = Payment.CONFIRMED
    payment.received_by = user
    payment.save()
    reallocate(enrollment)
    payment.breakdown = [
        {"installment": l.installment.label, "category": l.category.name, "amount": l.paid - before[l.id]}
        for l in lines.select_related("installment", "category").order_by(
            "installment__due_date", "installment_id", "category__order", "id")
        if l.paid > before[l.id]
    ]
    payment.balance_after = balance - payment.amount
    payment.save(update_fields=["breakdown", "balance_after"])
    log(user, f"Received {inr(payment.amount)} from {enrollment.student.name}, receipt {payment.receipt_no}")
    return payment


@transaction.atomic
def cancel_payment(payment, user, reason):
    enrollment = Enrollment.objects.select_for_update(of=("self",)).get(pk=payment.enrollment_id)
    payment = Payment.objects.select_for_update(of=("self",)).get(pk=payment.pk)
    if payment.status != Payment.CONFIRMED:
        raise FeeError("Only a received payment can be cancelled.")
    payment.status, payment.note = Payment.CANCELLED, reason[:200]
    payment.save(update_fields=["status", "note"])
    reallocate(enrollment)
    log(user, f"Cancelled receipt {payment.receipt_no}: {reason}")


def upi_link(enrollment, amount):
    school = SchoolSettings.load()
    if not school.upi_id:
        return ""
    return "upi://pay?" + urlencode({
        "pa": school.upi_id, "pn": school.upi_name or school.name, "am": f"{int(amount)}.00", "cu": "INR",
        "tn": f"Fees {enrollment.student.admission_no}",
    }, quote_via=quote, safe="@")


# ---------- pay links ----------

def pay_url(enrollment, request=None):
    path = enrollment.pay_path
    if settings.SITE_URL:
        return settings.SITE_URL + path
    return request.build_absolute_uri(path) if request else path


# ---------- new academic year ----------

@transaction.atomic
def start_new_year(old, name, start, end, increase=0, promote=True):
    """Copy last year's structures and plans, raise fees by a percentage and move students up a class."""
    year = AcademicYear.objects.create(name=name, start_date=start, end_date=end, is_current=True)
    structures, plans = {}, {}
    gap = (start.year - old.start_date.year) * 12 + start.month - old.start_date.month
    for s in old.structures.prefetch_related("items"):
        new = FeeStructure.objects.create(year=year, school_class=s.school_class, name=s.name)
        structures[(s.school_class_id, s.name)] = new
        FeeItem.objects.bulk_create(
            FeeItem(structure=new, category_id=i.category_id, compulsory=i.compulsory,
                    amount=round(i.amount * (100 + increase) / 100)) for i in s.items.all()
        )
    for p in old.plans.prefetch_related("slots"):
        plans[p.id] = InstallmentPlan.objects.create(year=year, name=p.name, frequency=p.frequency)
        monthly = p.frequency == InstallmentPlan.MONTHLY
        for slot in p.slots.all():
            due = add_months(slot.due_date, gap)
            PlanSlot.objects.create(plan=plans[p.id], due_date=due, share=slot.share,
                                    label=due.strftime("%B %Y") if monthly else slot.label)
    moved = 0
    if promote:
        classes = list(SchoolClass.objects.all())
        after = {a.id: b for a, b in zip(classes, classes[1:])}
        for e in old.enrollments.filter(student__active=True).select_related("structure").prefetch_related("custom_fees"):
            cls = after.get(e.school_class_id)
            if not cls:
                continue  # finished the last class
            structure = structures.get((cls.id, e.structure.name)) or structures.get((cls.id, FeeStructure.STANDARD))
            if not structure:
                continue
            new = Enrollment.objects.create(student=e.student, year=year, school_class=cls, section=e.section,
                                            structure=structure, plan=plans[e.plan_id])
            for c in e.custom_fees.filter(included=True, amount__isnull=True):  # keep optional choices, not concessions
                StudentFee.objects.create(enrollment=new, category_id=c.category_id)
            generate_schedule(new)
            moved += 1
    return year, moved
