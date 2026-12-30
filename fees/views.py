import csv
import secrets
import uuid
from datetime import timedelta

import segno
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core import signing
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, ProtectedError, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from academics.access import teacher_of
from academics.models import Picture
from comms.contacts import sync_primary

from . import services as s
from .access import ACCOUNTANT, ADMIN, PARENT, STAFF, admin_only, allow, role_of, staff
from .context import chosen_year
from .forms import (
    CategoryForm, ClaimForm, ClassForm, EnrollmentForm, PaymentForm, PlanForm, SettingsForm, SlotFormSet,
    StudentForm, YearForm,
)
from .models import (
    AcademicYear, ActivityLog, Enrollment, FeeCategory, FeeItem, FeeStructure, Installment,
    InstallmentLine, InstallmentPlan, Payment, SchoolClass, SchoolSettings, Student,
    StudentFee, UserProfile, today,
)
from .receipts import receipt_pdf
from .templatetags.money import inr


def whole(value, default=None):
    """A non-negative whole number typed by someone, or the default."""
    value = str(value or "").replace(",", "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) < 9 else default


def show_errors(request, form):
    for field, errors in form.errors.items():
        label = form.fields[field].label if field in form.fields else ""
        for error in errors:
            messages.error(request, f"{label}: {error}" if label else error)


def page_of(request, rows, size=25):
    return Paginator(rows, size).get_page(request.GET.get("page"))


# ---------- public ----------

def landing(request):
    """The first page: parents pick a class and plan and see the year's fees."""
    year = AcademicYear.objects.filter(is_current=True).first()
    classes, plans = [], []
    if year:
        all_plans = list(year.plans.prefetch_related("slots"))
        plans = [{"id": p.id, "name": p.name} for p in all_plans]
        for st in year.structures.filter(name=FeeStructure.STANDARD).select_related("school_class").prefetch_related("items__category"):
            items = [i for i in st.items.all() if not i.category.new_only]
            fees = [(i.category, i.amount) for i in items if i.compulsory]
            if not fees:
                continue
            classes.append({
                "id": st.id, "name": st.school_class.name, "total": sum(a for _, a in fees),
                "fees": [[c.name, a] for c, a in fees],
                "optional": [[i.category.name, i.amount] for i in items if not i.compulsory],
                "admission": sum(i.amount for i in st.items.all() if i.category.new_only),
                "plans": {p.id: [[label, due.strftime("%d %b %Y"), sum(a for _, a in lines)] for label, due, lines in
                                 s.build_schedule(fees, [(x.label, x.due_date, x.share) for x in p.slots.all()])]
                          for p in all_plans},
            })
    return render(request, "landing.html", {"fee_year": year, "data": {"classes": classes, "plans": plans}})


@login_required
def home(request):
    role = role_of(request.user)
    if role in (ADMIN, ACCOUNTANT):
        return redirect("dashboard")
    if role == STAFF:
        return redirect("my_day" if teacher_of(request.user) else "messages")
    if role == PARENT:
        return redirect("my_fees")
    messages.error(request, "This login has no role yet. Ask the school office to set one.")
    return redirect("landing")


# ---------- parents ----------

@allow(PARENT)
def my_fees(request):
    rows = s.with_dues(
        Enrollment.objects.filter(student__parent=request.user, student__active=True)
    ).select_related("student", "school_class", "year").order_by("student__name", "-year__start_date")
    rows = [e for e in rows if e.year.is_current or e.balance]
    left = Enrollment.objects.filter(student__parent=request.user, student__active=False).select_related("student").order_by("student", "-year__start_date")
    former = {e.student_id: e for e in reversed(left)}.values()
    return render(request, "my_fees.html", {"former": former, "rows": rows, "due": sum(e.due_now for e in rows)})


def from_token(token):
    try:
        pk = signing.loads(token, salt="pay-link")
    except signing.BadSignature:
        raise Http404("This pay link is not valid.")
    return get_object_or_404(s.with_dues(Enrollment.objects.select_related("student", "school_class", "year")), pk=pk)


def pay(request, token):
    """The page a WhatsApp reminder opens. It works without a login; the link itself is the key."""
    enrollment = from_token(token)
    waiting = enrollment.payments.filter(status=Payment.PENDING)
    form = ClaimForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if waiting.count() >= 3:
            messages.error(request, "Three payments are already waiting for approval. Please call the school office.")
        elif form.cleaned_data["amount"] > enrollment.balance:
            form.add_error("amount", f"The balance is {inr(enrollment.balance)}.")
        else:
            try:
                with transaction.atomic():
                    Payment.objects.create(enrollment=enrollment, mode="UPI", **form.cleaned_data)
                messages.success(request, "Sent to the school office. Your receipt will appear here once they find the payment.")
                return redirect("pay", token=token)
            except IntegrityError:
                form.add_error("reference", "This UPI reference number has already been used.")
    amount = enrollment.due_now or enrollment.balance
    amount = min(whole(request.POST.get("amount") or request.GET.get("amount"), amount) or amount, enrollment.balance)
    if not form.is_bound:
        form = ClaimForm(initial={"amount": amount})
    return render(request, "pay.html", {
        "e": enrollment, "token": token, "amount": amount, "form": form, "waiting": waiting,
        "installments": enrollment.installments.prefetch_related("lines__category"),
        "receipts": enrollment.payments.filter(status=Payment.CONFIRMED),
        "next": next((i for i in enrollment.installments.all() if i.balance), None),
        "upi": s.upi_link(enrollment, amount) if amount else "",
    })


def pay_qr(request, token):
    """The UPI QR code for any amount up to the balance."""
    enrollment = from_token(token)
    amount = whole(request.GET.get("amount"))
    link = s.upi_link(enrollment, amount) if amount and amount <= enrollment.balance else ""
    if not link:
        raise Http404
    response = HttpResponse(content_type="image/svg+xml")
    segno.make(link, error="m", micro=False).save(response, kind="svg", scale=6, border=2, dark="#1d1e2c", light="#fff")
    response["Cache-Control"] = "private, no-store"
    return response


def pdf_response(payment):
    if not payment.receipt_no:
        raise Http404
    response = HttpResponse(receipt_pdf(payment), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{slugify(payment.receipt_no)}.pdf"'
    return response


def pay_receipt(request, token, pk):
    return pdf_response(get_object_or_404(Payment, pk=pk, enrollment=from_token(token)))


@login_required
def receipt(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("enrollment__student"), pk=pk)
    if role_of(request.user) not in (ADMIN, ACCOUNTANT) and payment.enrollment.student.parent_id != request.user.id:
        raise Http404
    return pdf_response(payment)


# ---------- office: dashboard ----------

@staff
@require_POST
def choose_year(request):
    year = get_object_or_404(AcademicYear, pk=request.POST.get("year"))
    request.session["year"] = year.pk
    return redirect("dashboard")


def year_enrollments(year):
    return Enrollment.objects.filter(year=year, student__active=True).select_related("student", "school_class", "plan")


@staff
def dashboard(request):
    year = chosen_year(request)
    if not year:
        return redirect("years")
    now = today()
    received = Payment.objects.filter(status=Payment.CONFIRMED, enrollment__year=year)
    total = lambda q: q.aggregate(t=Sum("amount"))["t"] or 0
    rows = list(s.with_dues(year_enrollments(year)))
    classes = {}
    for e in rows:
        c = classes.setdefault(e.school_class, {"name": e.school_class.name, "total": 0, "paid": 0, "due": 0})
        c["total"] += e.total
        c["paid"] += e.paid_total
        c["due"] += e.due_now
    since = now - timedelta(days=13)
    by_day = dict(received.filter(paid_on__gte=since).values_list("paid_on").annotate(t=Sum("amount")).order_by())
    top = max(by_day.values(), default=0)
    days = [{"day": d, "amount": by_day.get(d, 0), "h": round(100 * by_day.get(d, 0) / top) if top else 0}
            for d in (since + timedelta(days=n) for n in range(14))]
    unpaid = Installment.objects.filter(enrollment__year=year, enrollment__student__active=True)
    owed = lambda q: sum(i.balance for i in q)
    heads = InstallmentLine.objects.filter(installment__enrollment__in=[e.pk for e in rows]).values(
        "category__name").annotate(total=Sum("amount"), paid=Sum("paid")).order_by("category__order")
    late = sorted((e for e in rows if e.due_now), key=lambda e: -e.due_now)
    return render(request, "dashboard.html", {
        "now": now, "due": sum(e.due_now for e in rows), "late_count": len(late), "late": late[:6],
        "today_total": total(received.filter(paid_on=now)),
        "month_total": total(received.filter(paid_on__year=now.year, paid_on__month=now.month)),
        "year_total": sum(e.total for e in rows), "year_paid": sum(e.paid_total for e in rows),
        "due_today": owed(unpaid.filter(due_date=now)),
        "week": owed(unpaid.filter(due_date__gt=now, due_date__lte=now + timedelta(days=7))),
        "classes": classes.values(), "days": days, "days_total": sum(by_day.values()), "heads": heads,
        "pending": Payment.objects.filter(status=Payment.PENDING).select_related("enrollment__student")[:5],
    })


# ---------- office: students ----------

def filtered(request, year):
    rows = s.with_dues(year_enrollments(year))
    q, cls, show = request.GET.get("q", "").strip(), whole(request.GET.get("class")), request.GET.get("show")
    if q:
        rows = rows.filter(Q(student__name__icontains=q) | Q(student__admission_no__icontains=q)
                           | Q(student__parent_name__icontains=q) | Q(student__phone__contains=q))
    if cls:
        rows = rows.filter(school_class_id=cls)
    if show == "due":
        rows = rows.filter(due_now__gt=0)
    elif show == "clear":
        rows = rows.filter(due_now=0)
    return rows.order_by("school_class__order", "section", "student__name")


@staff
def students(request):
    year = chosen_year(request)
    if not year:
        return redirect("years")
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "students.html", {
        "page": page_of(request, filtered(request, year)), "classes": SchoolClass.objects.all(), "query": query.urlencode(),
        "left": Student.objects.filter(active=False).order_by("name"),
    })


def enrollment_for(student, year):
    return student.enrollments.filter(year=year).first() or student.enrollments.order_by("-year__start_date").first()


@staff
def student_new(request):
    year = chosen_year(request)
    if not year or not year.plans.exists():
        messages.error(request, "Set up the academic year and at least one payment plan first.")
        return redirect("plans" if year else "years")
    form = StudentForm(request.POST or None, prefix="s")
    del form.fields["active"]
    form.initial["language"] = SchoolSettings.load().reminder_language
    place = EnrollmentForm(request.POST or None, year=year, initial={"is_new": True, "section": "A"}, prefix="e")
    if request.method == "POST" and form.is_valid() & place.is_valid():
        with transaction.atomic():
            enrollment = place.save(commit=False)
            enrollment.student, enrollment.year = form.save(), year
            enrollment.save()
            sync_primary(enrollment.student, language=form.cleaned_data["language"],
                         consent_by=request.user if form.cleaned_data["consent"] else None)
            s.generate_schedule(enrollment)
            s.log(request.user, f"Added {enrollment.student}")
        messages.success(request, f"{enrollment.student.name} added and the fee schedule is ready. Now choose any optional fees.")
        return redirect("student", pk=enrollment.student_id)
    return render(request, "student_form.html", {"form": form, "place": place, "title": "Add a student"})


@staff
def student_edit(request, pk):
    person = get_object_or_404(Student, pk=pk)
    enrollment = enrollment_for(person, chosen_year(request))
    form = StudentForm(request.POST or None, instance=person, prefix="s")
    del form.fields["language"], form.fields["consent"]
    place = EnrollmentForm(request.POST or None, instance=enrollment, year=enrollment.year, prefix="e")
    if request.method == "POST" and form.is_valid() & place.is_valid():
        with transaction.atomic():
            sync_primary(form.save())
            s.generate_schedule(place.save())
            s.log(request.user, f"Edited {person}")
        messages.success(request, "Saved. The fee schedule has been updated.")
        return redirect("student", pk=pk)
    return render(request, "student_form.html", {"form": form, "place": place, "title": f"Edit {person.name}", "student": person})


@staff
def student(request, pk, form=None):
    person = get_object_or_404(Student, pk=pk)
    enrollment = enrollment_for(person, chosen_year(request))
    if not enrollment:
        raise Http404
    enrollment = s.with_dues(Enrollment.objects.filter(pk=enrollment.pk)).select_related(
        "student", "year", "school_class", "structure", "plan").get()
    others = [e for e in s.with_dues(person.enrollments.exclude(pk=enrollment.pk)).select_related("year") if e.balance]
    custom = {c.category_id: c for c in enrollment.custom_fees.all()}
    items = {i.category_id: i for i in enrollment.structure.items.all()}
    fee_rows = []
    for cat in FeeCategory.objects.all():
        item, own = items.get(cat.id), custom.get(cat.id)
        fixed = bool(item and item.compulsory and (enrollment.is_new or not cat.new_only))
        fee_rows.append({
            "cat": cat, "item": item, "fixed": fixed, "own": own.amount if own and own.amount is not None else "",
            "on": fixed or bool(own and own.included and item and not item.compulsory) or bool(own and own.included and not item),
            "na": bool(item and item.compulsory and not fixed),
        })
    amount = enrollment.due_now or enrollment.balance
    link = s.pay_url(enrollment, request)
    school = SchoolSettings.load()
    return render(request, "student.html", {
        "e": enrollment, "student": person, "others": others, "fee_rows": fee_rows, "amount": amount,
        "form": form or PaymentForm(initial={"amount": amount, "paid_on": today()}), "form_key": uuid.uuid4(),
        "installments": enrollment.installments.prefetch_related("lines__category"),
        "payments": enrollment.payments.select_related("received_by"), "token": enrollment.token, "link": link,
        "guardians": person.guardians.all(), "recent": person.messages.exclude(status="CANCELLED")[:4], "has_upi": bool(school.upi_id), "pk_text": str(pk), "has_photo": Picture.objects.filter(key=f"student:{pk}").exists(),
        "new_login": request.session.pop("new_login", None),
    })


@staff
@require_POST
def student_fees_save(request, pk):
    """Optional fees, extra fees and own amounts for one student."""
    person = get_object_or_404(Student, pk=pk)
    enrollment = enrollment_for(person, chosen_year(request))
    items = {i.category_id: i for i in enrollment.structure.items.all()}
    with transaction.atomic():
        for cat in FeeCategory.objects.all():
            item = items.get(cat.id)
            fixed = bool(item and item.compulsory)
            on = fixed or f"on_{cat.id}" in request.POST
            amount = whole(request.POST.get(f"amount_{cat.id}"))
            if item and amount == item.amount:
                amount = None
            if (fixed and amount is None) or not on:
                StudentFee.objects.filter(enrollment=enrollment, category=cat).delete()
            else:
                StudentFee.objects.update_or_create(
                    enrollment=enrollment, category=cat, defaults={"included": True, "amount": amount})
        s.generate_schedule(enrollment)
        s.log(request.user, f"Changed the fees of {person}")
    messages.success(request, "Fees saved and the schedule updated.")
    return redirect("student", pk=pk)


@staff
@require_POST
def collect(request, pk):
    person = get_object_or_404(Student, pk=pk)
    enrollment = enrollment_for(person, chosen_year(request))
    form = PaymentForm(request.POST)
    if not form.is_valid():
        return student(request, pk, form)
    payment = form.save(commit=False)
    payment.enrollment = enrollment
    try:
        payment.form_key = uuid.UUID(request.POST.get("form_key", ""))
    except ValueError:
        pass
    if Payment.objects.filter(form_key=payment.form_key).exists():
        messages.info(request, "That payment was already saved, so it was not added twice.")
        return redirect("student", pk=pk)
    try:
        payment = s.confirm_payment(payment, request.user)
    except s.FeeError as error:
        form.add_error("amount", str(error))
        return student(request, pk, form)
    except IntegrityError:
        messages.error(request, "This payment was already saved.")
        return redirect("student", pk=pk)
    messages.success(request, f"{inr(payment.amount)} received. Receipt {payment.receipt_no} is ready below.")
    return redirect("student", pk=pk)


@staff
@require_POST
def parent_login(request, pk):
    """Make or reset the parent's login. One phone number is one login, so brothers and sisters share it."""
    person = get_object_or_404(Student, pk=pk)
    user = User.objects.filter(username=person.phone).first()
    if user and role_of(user) != PARENT:
        messages.error(request, "That phone number is already used by a staff login.")
        return redirect("student", pk=pk)
    password = secrets.token_urlsafe(8)
    with transaction.atomic():
        user = user or User(username=person.phone)
        user.first_name = person.parent_name[:150]
        user.set_password(password)
        user.save()
        UserProfile.objects.get_or_create(user=user, defaults={"role": PARENT})
        Student.objects.filter(phone=person.phone).update(parent=user)
        s.log(request.user, f"Made a parent login for {person}")
    request.session["new_login"] = {"username": user.username, "password": password}
    return redirect("student", pk=pk)


# ---------- office: payments ----------

@staff
def payments(request):
    year = chosen_year(request)
    rows = Payment.objects.filter(enrollment__year=year).exclude(status=Payment.PENDING).select_related(
        "enrollment__student", "enrollment__school_class", "received_by")
    q, mode = request.GET.get("q", "").strip(), request.GET.get("mode")
    if q:
        rows = rows.filter(Q(receipt_no__icontains=q) | Q(reference__icontains=q)
                           | Q(enrollment__student__name__icontains=q) | Q(enrollment__student__admission_no__icontains=q))
    if mode in dict(Payment.MODES):
        rows = rows.filter(mode=mode)
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "payments.html", {
        "pending": Payment.objects.filter(status=Payment.PENDING).select_related("enrollment__student", "enrollment__school_class"),
        "page": page_of(request, rows), "modes": Payment.MODES, "query": query.urlencode(),
    })


@staff
@require_POST
def payment_approve(request, pk):
    try:
        payment = s.confirm_payment(get_object_or_404(Payment, pk=pk), request.user)
        messages.success(request, f"Approved. Receipt {payment.receipt_no} is ready.")
    except s.FeeError as error:
        messages.error(request, str(error))
    return redirect("payments")


@staff
@require_POST
def payment_reject(request, pk):
    if Payment.objects.filter(pk=pk, status=Payment.PENDING).update(status=Payment.REJECTED, received_by=request.user):
        payment = Payment.objects.get(pk=pk)
        s.log(request.user, f"Did not find UPI payment {payment.reference} of {inr(payment.amount)}")
        messages.success(request, "Marked as not found. The dues are unchanged.")
    return redirect("payments")


@admin_only
@require_POST
def payment_cancel(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Give a reason for cancelling the receipt.")
    else:
        try:
            s.cancel_payment(payment, request.user, reason)
            messages.success(request, f"Receipt {payment.receipt_no} cancelled. The amount is due again.")
        except s.FeeError as error:
            messages.error(request, str(error))
    return redirect("student", pk=payment.enrollment.student_id)


# ---------- office: exports ----------

def csv_response(name, header, rows):
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    writer = csv.writer(response)
    writer.writerow(header)
    for row in rows:  # a leading = + - @ would run as a formula in Excel
        writer.writerow([f"'{v}" if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in row])
    return response


@staff
def export_dues(request):
    rows = filtered(request, chosen_year(request))
    return csv_response(f"dues-{today()}.csv",
                        ["Admission no", "Student", "Class", "Parent", "Phone", "Plan", "Year fees", "Paid", "Due now", "Balance"],
                        ([e.student.admission_no, e.student.name, e.class_label, e.student.parent_name, e.student.phone,
                          e.plan.name, e.total, e.paid_total, e.due_now, e.balance] for e in rows))


@staff
def export_payments(request):
    rows = Payment.objects.filter(enrollment__year=chosen_year(request)).exclude(receipt_no=None).select_related(
        "enrollment__student", "enrollment__school_class")
    return csv_response(f"payments-{today()}.csv",
                        ["Receipt", "Date", "Admission no", "Student", "Class", "Amount", "Paid by", "Reference", "Status"],
                        ([p.receipt_no, p.paid_on, p.enrollment.student.admission_no, p.enrollment.student.name,
                          p.enrollment.class_label, p.amount, p.get_mode_display(), p.reference, p.get_status_display()]
                         for p in rows))


# ---------- fee setup ----------

@admin_only
def setup(request):
    year = chosen_year(request)
    if not year:
        return redirect("years")
    if request.method == "POST":
        form = ClassForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Class added.")
        else:
            show_errors(request, form)
        return redirect("setup")
    structures = list(year.structures.select_related("school_class").prefetch_related("items__category").annotate(n=Count("enrollment")).order_by("school_class__order", "id"))
    cats = list(FeeCategory.objects.filter(feeitem__structure__year=year).distinct())
    for st in structures:
        by = {i.category_id: i for i in st.items.all()}
        st.cells = [by.get(c.id) for c in cats]
        st.total = sum(i.amount for i in st.items.all() if i.compulsory and not i.category.new_only)
    return render(request, "setup.html", {
        "structures": structures, "cats": cats, "classes": SchoolClass.objects.all(),
        "form": ClassForm(initial={"order": (SchoolClass.objects.aggregate(m=Max("order"))["m"] or 0) + 1}),
    })


@admin_only
@require_POST
def structure_new(request):
    year, cls = chosen_year(request), get_object_or_404(SchoolClass, pk=request.POST.get("school_class"))
    name = request.POST.get("name", "").strip()[:60] or FeeStructure.STANDARD
    if FeeStructure.objects.filter(year=year, school_class=cls, name__iexact=name).exists():
        messages.error(request, f"{cls} already has a structure called {name}.")
        return redirect("setup")
    new = FeeStructure.objects.create(year=year, school_class=cls, name=name)
    source = FeeStructure.objects.filter(pk=whole(request.POST.get("copy_from"))).first()
    if source:
        FeeItem.objects.bulk_create(FeeItem(structure=new, category_id=i.category_id, amount=i.amount, compulsory=i.compulsory)
                                    for i in source.items.all())
    return redirect("structure", pk=new.pk)


@admin_only
def structure(request, pk):
    st = get_object_or_404(FeeStructure.objects.select_related("year", "school_class"), pk=pk)
    items = {i.category_id: i for i in st.items.all()}
    affected = Enrollment.objects.filter(structure=st)
    if request.method == "POST" and "delete" in request.POST:
        try:
            st.delete()
            messages.success(request, "Structure deleted.")
        except ProtectedError:
            messages.error(request, "Students are using this structure, so it cannot be deleted.")
        return redirect("setup")
    if request.method == "POST":
        with transaction.atomic():
            for cat in FeeCategory.objects.all():
                amount = whole(request.POST.get(f"amount_{cat.id}"))
                if amount:
                    FeeItem.objects.update_or_create(structure=st, category=cat, defaults={
                        "amount": amount, "compulsory": request.POST.get(f"type_{cat.id}") == "yes"})
                else:
                    st.items.filter(category=cat).delete()
            count = s.regenerate(affected)
            s.log(request.user, f"Changed the {st} fees for {st.year}")
        messages.success(request, f"Saved. {count} student schedule{'s' if count != 1 else ''} updated.")
        return redirect("setup")
    rows = [{"cat": c, "item": items.get(c.id), "yes": items[c.id].compulsory if c.id in items else c.compulsory}
            for c in FeeCategory.objects.all()]
    return render(request, "structure.html", {"st": st, "rows": rows, "count": affected.count()})


@admin_only
def categories(request):
    form = CategoryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Category added. Set its amount for each class in the class fees tab.")
        return redirect("categories")
    return render(request, "categories.html", {"form": form, "cats": FeeCategory.objects.all()})


@admin_only
def category_edit(request, pk):
    cat = get_object_or_404(FeeCategory, pk=pk)
    if request.method == "POST" and "delete" in request.POST:
        try:
            cat.delete()
            messages.success(request, "Category deleted.")
        except ProtectedError:
            messages.error(request, "This category is used in a fee structure, so it cannot be deleted.")
        return redirect("categories")
    form = CategoryForm(request.POST or None, instance=cat)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            s.regenerate(Enrollment.objects.filter(
                Q(structure__items__category=cat) | Q(custom_fees__category=cat), year__is_current=True).distinct())
        messages.success(request, "Saved, and this year's schedules updated.")
        return redirect("categories")
    return render(request, "categories.html", {"form": form, "cats": FeeCategory.objects.all(), "editing": cat})


@admin_only
def plans(request):
    year = chosen_year(request)
    if not year:
        return redirect("years")
    form = PlanForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if year.plans.filter(name__iexact=form.cleaned_data["name"]).exists():
            form.add_error("name", "A plan with this name already exists.")
        else:
            new = s.create_plan(year, **form.cleaned_data)
            messages.success(request, "Plan made. Check the dates and shares below.")
            return redirect("plan", pk=new.pk)
    return render(request, "plans.html", {
        "form": form, "plans": year.plans.prefetch_related("slots").annotate(n=Count("enrollment", distinct=True)).order_by("id")})


@admin_only
def plan(request, pk):
    p = get_object_or_404(InstallmentPlan, pk=pk)
    if request.method == "POST" and "delete" in request.POST:
        try:
            p.delete()
            messages.success(request, "Plan deleted.")
        except ProtectedError:
            messages.error(request, "Students are using this plan, so it cannot be deleted.")
        return redirect("plans")
    rows = SlotFormSet(request.POST or None, instance=p)
    if request.method == "POST" and rows.is_valid():
        keep = [f for f in rows.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
        if not keep:
            messages.error(request, "A plan needs at least one installment.")
        else:
            with transaction.atomic():
                rows.save()
                count = s.regenerate(Enrollment.objects.filter(plan=p))
                s.log(request.user, f"Changed the {p.name} plan for {p.year}")
            messages.success(request, f"Plan saved. {count} student schedule{'s' if count != 1 else ''} updated.")
            return redirect("plans")
    return render(request, "plan.html", {"p": p, "rows": rows})


@admin_only
def years(request):
    current = AcademicYear.objects.filter(is_current=True).first()
    form = YearForm(request.POST or None, initial={"copy_from": current})
    if request.method == "POST" and "make_current" in request.POST:
        year = get_object_or_404(AcademicYear, pk=request.POST["make_current"])
        year.is_current = True
        year.save()
        request.session.pop("year", None)
        messages.success(request, f"{year} is now the current year.")
        return redirect("years")
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if d["copy_from"]:
            year, moved = s.start_new_year(d["copy_from"], d["name"], d["start_date"], d["end_date"],
                                           float(d["increase"] or 0), d["promote"])
            messages.success(request, f"{year} is ready. {moved} students moved up with new fee schedules.")
        else:
            year = AcademicYear.objects.create(name=d["name"], start_date=d["start_date"], end_date=d["end_date"], is_current=True)
            messages.success(request, f"{year} is ready. Next, add payment plans and class fees.")
        s.log(request.user, f"Started academic year {year}")
        request.session.pop("year", None)
        return redirect("setup")
    return render(request, "years.html", {"form": form, "all_years": AcademicYear.objects.annotate(n=Count("enrollments")).order_by("-start_date")})


@admin_only
def school_settings(request):
    form = SettingsForm(request.POST or None, instance=SchoolSettings.load())
    if request.method == "POST" and form.is_valid():
        # save only these fields, so a receipt being made at the same moment keeps its number
        form.instance.save(update_fields=form.Meta.fields)
        s.log(request.user, "Changed the school settings")
        messages.success(request, "Settings saved.")
        return redirect("school_settings")
    return render(request, "settings.html", {"form": form})


@admin_only
def activity(request):
    return render(request, "activity.html", {"page": page_of(request, ActivityLog.objects.select_related("user"), 50)})
