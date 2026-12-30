import hmac
from io import BytesIO

from django.conf import settings
from django.contrib import messages as flash
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from academics.models import Picture
from comms.models import LANGUAGES, Message, MessageTemplate
from comms.services import draft as draft_message
from exams.pdf import table_pdf
from exams.views import file
from fees.access import PARENT, admin_only, allow
from fees.context import chosen_year
from fees.models import AcademicYear, Enrollment, SchoolClass, Student, today
from fees.services import log

from . import pdf
from . import services as s
from .access import desk
from .forms import BranchForm, DeskForm, InfoForm, TypeForm
from .models import Branch, Certificate, CertType, DeskSettings, IdCard

C = Certificate
FULL = ("type", "student", "enrollment__school_class", "enrollment__year", "branch", "created_by", "approved_by", "issued_by", "replaces")


def full_url(request, path):
    return settings.SITE_URL + path if settings.SITE_URL else request.build_absolute_uri(path)


def page_data(cert, request):
    """Everything drawn on the page. An issued certificate uses only what was frozen."""
    logo, sign = pdf.branch_pictures(cert.branch)
    b = cert.branch
    if cert.number:
        title, text, design, head = cert.title, cert.text, cert.design, cert.printed
    else:
        (title, text, _), design = s.compose(cert), cert.type.design
        head = {"school": b.name, "address": b.address, "phone": b.phone, "affiliation": b.affiliation}
    approved = cert.approved_by_id or not cert.type.needs_approval
    return head | {
        "design": design, "title": title, "text": text, "student": s.facts(cert)["student"], "number": cert.number or "to be given", "date": s.day(cert.issued_on) or "to be given",
        "code": cert.code if cert.number else "-", "link": full_url(request, reverse("verify_certificate", args=[cert.token])), "logo": logo, "sign": sign if cert.number and approved else None,
        "photo": Picture.load([f"student:{cert.student_id}"]).get(f"student:{cert.student_id}"),
        "stamp": {C.ISSUED: "", C.CANCELLED: "CANCELLED", C.REISSUED: "REPLACED"}.get(cert.status, "DRAFT - NOT VALID")}


# ---------- dashboard ----------

def filtered(request):
    rows, g = C.objects.select_related(*FULL), request.GET
    show = g.get("show", "")
    if show in dict(C.STATUSES):
        rows = rows.filter(status=show)
    for key, field in (("type", "type"), ("class", "enrollment__school_class"), ("year", "enrollment__year")):
        if g.get(key, "").isdigit():
            rows = rows.filter(**{field: int(g[key])})
    if g.get("q", "").strip():
        q = g["q"].strip()
        rows = rows.filter(Q(student__name__icontains=q) | Q(student__admission_no__icontains=q) | Q(number__icontains=q))
    return rows


@desk()
def dashboard(request):
    counts = dict(C.objects.order_by().values_list("status").annotate(n=Count("id")))
    issued = C.objects.filter(number__isnull=False)
    year = AcademicYear.objects.filter(is_current=True).first()
    people = Enrollment.objects.filter(year=year, student__active=True)
    have = IdCard.objects.filter(year=year, status=IdCard.ACTIVE, student__isnull=False).count() if year else 0
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "certificates/dashboard.html", {
        "page": Paginator(filtered(request), 40).get_page(request.GET.get("page")), "query": query.urlencode(), "level": request.level, "show": request.GET.get("show", ""),
        "tally": [(k, label, counts.get(k, 0)) for k, label in C.STATUSES if k in (C.REQUESTED, C.DRAFT, C.PENDING, C.APPROVED)], "issued": issued.count(),
        "tc": issued.filter(is_tc=True, status=C.ISSUED).count(), "tc_off": issued.filter(is_tc=True).exclude(status=C.ISSUED).count(), "no_card": people.count() - have,
        "types": CertType.objects.all(), "classes": SchoolClass.objects.all(), "all_years": AcademicYear.objects.all(), "statuses": C.STATUSES,
        "by_class": issued.values("enrollment__year__name", "enrollment__school_class__name").annotate(n=Count("id"), t=Count("id", filter=Q(is_tc=True))).order_by("-enrollment__year__name", "enrollment__school_class__order")})


def typed_values(post):
    """Values typed by staff or a parent. Dates become 12-05-2011."""
    out = {}
    for key in s.MANUAL:
        if key in post:
            text = " ".join(post[key].split())[:200]
            if key in s.DATES and text:
                date = s.read_day(text)
                if not date:
                    raise s.DeskError(f"Check the date in {s.MANUAL[key]}.")
                text = s.day(date)
            out[key] = text
    return out


@desk()
def create(request):
    types = CertType.objects.filter(active=True)
    people = Student.objects.order_by("-active", "name").prefetch_related("enrollments__school_class", "enrollments__year")
    if request.method == "POST":
        kind = get_object_or_404(types, pk=request.POST.get("type") or 0)
        chosen = list(Student.objects.filter(pk__in=[x for x in request.POST.getlist("student") if x.isdigit()]))
        classes = [x for x in request.POST.getlist("class") if x.isdigit()]
        if classes:
            chosen += list(Student.objects.filter(active=True, enrollments__year__is_current=True, enrollments__school_class__in=classes).exclude(pk__in=[x.pk for x in chosen]))
        language = request.POST.get("language") if request.POST.get("language") in dict(LANGUAGES) else "en"
        made, wrong = [], []
        try:
            if not chosen:
                raise s.DeskError("Choose at least one student.")
            if kind.is_tc and len(chosen) > 1:
                raise s.DeskError("Transfer certificates are prepared one student at a time.")
            values = typed_values(request.POST)
            for student in chosen:
                try:
                    made.append(s.start(kind, student, language, values, request.user))
                except s.DeskError as error:
                    wrong.append(str(error))
        except s.DeskError as error:
            wrong.append(str(error))
        for text in wrong[:5]:
            flash.error(request, text)
        if len(made) == 1:
            return redirect("certificate", pk=made[0].pk)
        if made:
            flash.success(request, f"{len(made)} drafts prepared. Tick them to send, approve or issue together.")
            return redirect(f"{reverse('certificates')}?show=DRAFT&type={kind.pk}")
    rows = []
    for student in people:
        e = max(student.enrollments.all(), key=lambda x: x.year.start_date, default=None)
        if e:
            rows.append((student, e))
    ticked = {int(x) for x in request.POST.getlist("student") + [request.GET.get("student", "")] if x.isdigit()}
    return render(request, "certificates/create.html", {
        "types": types, "people": rows, "ticked": ticked, "languages": LANGUAGES, "classes": SchoolClass.objects.all(), "old": request.POST,
        "manual": [(k, label, k in s.DATES) for k, label in s.MANUAL.items()], "data": {t.pk: {k: s.fields_of(getattr(t, k)) for k, _ in LANGUAGES if getattr(t, k)} for t in types}})


def tell_parent(cert, request):
    """Prepare a WhatsApp message that the certificate is ready. It waits for staff to press Send, like all the others."""
    template = MessageTemplate.objects.filter(kind="cert_ready", approved_at__isnull=False).first()
    if template:
        draft_message(f"cert:{cert.pk}", request, {"cert_ready": template})
    return Message.objects.filter(source=f"cert:{cert.pk}").exclude(status=Message.CANCELLED).first()


@desk()
def certificate(request, pk):
    cert = get_object_or_404(C.objects.select_related(*FULL), pk=pk)
    if request.method == "POST":
        if cert.status not in (C.REQUESTED, C.DRAFT):
            flash.error(request, "Only a draft can be edited.")
            return redirect("certificate", pk=pk)
        try:
            with transaction.atomic():
                cert = s.lock(cert, C.REQUESTED, C.DRAFT)
                language = request.POST.get("language")
                cert.language = language if language in dict(cert.type.languages) else cert.language
                cert.values = cert.values | typed_values(request.POST)
                if cert.is_tc:
                    cert.checks = [x for x in DeskSettings.load().checks if x in request.POST.getlist("check")]
                cert.save()
                s.note(cert, request.user, "Details changed")
            flash.success(request, "Saved.")
        except s.DeskError as error:
            flash.error(request, str(error))
        return redirect("certificate", pk=pk)
    _, _, missing = s.compose(cert) if not cert.number else ("", "", [])
    needed = s.fields_of(getattr(cert.type, cert.language))
    link = full_url(request, reverse("verify_certificate", args=[cert.token]))
    return render(request, "certificates/certificate.html", {
        "c": cert, "level": request.level, "events": cert.events.select_related("user"), "missing": [s.LABELS.get(m, m.replace("_", " ")) for m in missing], "languages": cert.type.languages,
        "manual": [(k, s.MANUAL[k], cert.values.get(k, ""), k in s.DATES) for k in needed if k in s.MANUAL], "clear": s.clearance(cert.student) if cert.is_tc else [],
        "checks": DeskSettings.load().checks if cert.is_tc else [], "stops": s.blocked(cert) if cert.is_tc and not cert.number else [], "link": link,
        "next": C.objects.filter(replaces=cert).first(), "message": Message.objects.filter(source=f"cert:{cert.pk}").exclude(status=Message.CANCELLED).first(),
        "others": cert.student.certificates.exclude(pk=pk).select_related("type")[:10]})


NEEDS = {"submit": 1, "reject": 3, "back": 3, "approve": 3, "issue": 2, "cancel": 3, "reissue": 2, "tell": 2, "remove": 1}


@desk()
@require_POST
def step(request, pk):
    cert, do, why = get_object_or_404(C, pk=pk), request.POST.get("do"), request.POST.get("why", "").strip()
    try:
        if do not in NEEDS or request.level < NEEDS[do]:
            raise s.DeskError("Your login is not allowed to do this.")
        if do in ("reject", "back", "cancel", "reissue") and not why:
            raise s.DeskError("Write a reason first.")
        if do == "submit":
            cert = s.submit(cert, request.user)
            flash.success(request, "Sent for approval." if cert.status == C.PENDING else "Ready to issue.")
        elif do == "approve":
            s.approve(cert, request.user, why)
            flash.success(request, "Approved. It can be issued now.")
        elif do == "issue":
            cert = s.issue(cert, request.user)
            asked = cert.events.filter(what="Asked for online").exists()
            if asked:
                tell_parent(cert, request)
            flash.success(request, f"Issued as {cert.number}." + (" A message to the parent is waiting for you to send." if asked else ""))
        elif do == "tell":
            message = tell_parent(cert, request)
            if message:
                return redirect("message", pk=message.pk)
            raise s.DeskError("No contact is saved for this student.")
        elif do == "reject":
            s.reject(cert, request.user, why)
        elif do == "back":
            s.send_back(cert, request.user, why)
        elif do == "cancel":
            s.cancel(cert, request.user, why, "studying" in request.POST)
            flash.success(request, "Cancelled. Anyone who scans it will see that.")
        elif do == "reissue":
            return redirect("certificate", pk=s.reissue(cert, request.user, why).pk)
        elif do == "remove":
            if cert.status not in (C.DRAFT, C.REJECTED) or cert.events.filter(what="Asked for online").exists() or cert.replaces_id:
                raise s.DeskError("This one must stay in the history.")
            cert.delete()
            flash.success(request, "Draft deleted.")
            return redirect("certificates")
    except s.DeskError as error:
        flash.error(request, str(error))
    return redirect("certificate", pk=pk)


@desk()
@require_POST
def selected(request):
    """The same step for many certificates, or one PDF of them all."""
    rows, do = list(C.objects.select_related(*FULL).filter(pk__in=[x for x in request.POST.getlist("c") if x.isdigit()]).order_by("enrollment__school_class__order", "student__name")), request.POST.get("do")
    if not rows:
        flash.error(request, "Tick at least one certificate.")
        return redirect("certificates")
    if do == "print":
        rows = [c for c in rows if c.status == C.ISSUED]
        if rows:
            return file(pdf.certificates([page_data(c, request) for c in rows]), "certificates", "pdf")
        flash.error(request, "Only issued certificates can be printed together.")
    elif do in ("submit", "approve", "issue") and request.level >= NEEDS[do]:
        done, wrong = 0, []
        for c in rows:
            try:
                getattr(s, do)(c, request.user)
                done += 1
            except s.DeskError as error:
                wrong.append(f"{c.student.name}: {error}")
        flash.success(request, f"{done} done.") if done else None
        for text in wrong[:6]:
            flash.error(request, text)
    else:
        flash.error(request, "Your login is not allowed to do this.")
    return redirect(f"{reverse('certificates')}?show={dict(submit=C.PENDING, approve=C.APPROVED, issue=C.ISSUED).get(do, '')}")


@xframe_options_sameorigin
@desk()
def certificate_pdf(request, pk):
    cert = get_object_or_404(C.objects.select_related(*FULL), pk=pk)
    return file(pdf.certificates([page_data(cert, request)]), cert.number or "draft", "pdf")


@desk()
def register(request, kind):
    """The issue register, including cancelled and replaced certificates."""
    rows = filtered(request).filter(number__isnull=False).order_by("issued_on", "id")
    who = lambda u: (u.first_name or u.username) if u else ""
    lines = [[c.number, s.day(c.issued_on), c.type.name, c.printed.get("student"), c.printed.get("admission_no"), c.printed.get("class"), c.printed.get("year"),
              c.get_status_display(), c.note, who(c.created_by), who(c.approved_by), who(c.issued_by)] for c in rows]
    head = ["Number", "Date", "Certificate", "Student", "Admission no", "Class", "Year", "Status", "Note", "Prepared by", "Approved by", "Issued by"]
    name = f"certificate register {today()}"
    if kind == "pdf":
        short = [[a, b, t, f"{n} ({no})", k, st, ap or "-", by] for a, b, t, n, no, k, _, st, _, _, ap, by in lines]
        return file(table_pdf("Certificate register", f"{len(lines)} certificates, {today():%d %b %Y}", [("", ["Number", "Date", "Certificate", "Student", "Class", "Status", "Approved by", "Issued by"], short,
                                                                                                         [.19, .09, .15, .2, .08, .11, .09, .09])], landscape=True), name, "pdf")
    if kind != "xlsx":
        raise Http404
    return file(sheet_of(head, lines), name, "xlsx")


def sheet_of(head, lines):
    book = Workbook()
    page = book.active
    page.append(head)
    for line in lines:
        page.append(line)
    for row in page.iter_rows():
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"
    for cell in page[1]:
        cell.font = Font(bold=True)
        page.column_dimensions[cell.column_letter].width = 22
    page.freeze_panes = "A2"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


# ---------- designs and settings ----------

@admin_only
def designs(request):
    return render(request, "certificates/designs.html", {"rows": CertType.objects.annotate(n=Count("certificate"))})


@admin_only
def design(request, pk=None):
    kind = get_object_or_404(CertType, pk=pk) if pk else None
    if request.method == "POST" and "delete" in request.POST and kind:
        if kind.certificate_set.exists() or kind.is_tc:
            flash.error(request, "This certificate is in use. You can turn it off instead.")
            return redirect("certificate_design", pk=pk)
        kind.delete()
        return redirect("certificate_designs")
    form = TypeForm(request.POST or None, instance=kind)
    if request.method == "POST" and form.is_valid():
        new = form.save()
        log(request.user, f"Saved the design of {new}")
        flash.success(request, "Saved. Certificates already issued keep their old look.")
        return redirect("certificate_design", pk=new.pk)
    names = list(form.fields)
    return render(request, "certificates/design.html", {
        "form": form, "kind": kind, "words": [form[n] for n in names[:TypeForm.WORDS]], "look": [form[n] for n in names[TypeForm.WORDS:TypeForm.LOOK]], "rules": [form[n] for n in names[TypeForm.LOOK:]],
        "auto": s.AUTO, "manual": list(s.MANUAL), "extras": list(enumerate(DeskSettings.load().extras, 1))})


SAMPLE = {"student": "Asha Kumari", "parent": "Ravi Kumar", "father": "Ravi Kumar", "mother": "Sita Devi", "admission_no": "2026-101", "class": "8 A", "year": "2026-27", "dob": "12-05-2013",
          "dob_words": "Twelve May Two Thousand Thirteen", "gender": "Female", "address": "Hyderabad", "admitted_on": "10-06-2020", "admitted_class": "1", "last_attended": "23-04-2026", "dues": "Nil",
          "date": "30-04-2026", "purpose": "a bank account", "reason": "Family is moving", "conduct": "Good", "left_on": "30-04-2026", "from_date": "10-06-2020", "to_date": "23-04-2026",
          "course": "Spoken English", "event": "Kho-kho, District Games", "position": "First place", "event_date": "14-11-2026", "remarks": "-"}


@xframe_options_sameorigin
@admin_only
@require_POST
def design_preview(request):
    """The design as it is on the page now, with a made-up student, before saving."""
    post, b = request.POST, Branch.first()
    language = post.get("show") if post.get("show") in dict(LANGUAGES) else "en"
    number = lambda key, low, high, usual: min(max(int(post[key]), low), high) if post.get(key, "").isdigit() else usual
    look = {"landscape": "landscape" in post, "border": post.get("border"), "color": post.get("color", ""), "align": post.get("align"), "title_size": number("title_size", 14, 48, 24),
            "text_size": number("text_size", 8, 22, 12), "show_logo": "show_logo" in post, "show_photo": "show_photo" in post, "show_seal": "show_seal" in post,
            "sign_left": post.get("sign_left", "")[:40], "sign_right": post.get("sign_right", "")[:40]}
    if not s.re.fullmatch(r"#[0-9a-fA-F]{6}", look["color"]):
        look["color"] = "#2f3490"
    logo, sign = pdf.branch_pictures(b)
    sample = SAMPLE | {"school": b.name} | {f"x{n}": label for n, label in enumerate(DeskSettings.load().extras, 1)}
    text = s.FIELD.sub(lambda m: sample.get(m[1], m[0]), post.get(language, "")[:4000].replace("\r\n", "\n")).strip()
    return file(pdf.certificates([{
        "design": look, "title": post.get(f"title_{language}", "")[:80] or post.get("name", "")[:60] or "Certificate", "text": text, "student": sample["student"], "school": b.name, "address": b.address,
        "phone": b.phone, "affiliation": b.affiliation, "number": f"{b.code}/{post.get('code', 'NEW')[:6] or 'NEW'}/2026-27/0001", "date": "30-04-2026", "code": "SAMPLE00", "link": "https://example.com/sample",
        "logo": logo, "sign": sign, "photo": None, "stamp": "SAMPLE"}]), "preview", "pdf")


@admin_only
def desk_settings(request):
    Branch.first()
    form, new = DeskForm(request.POST if "id_back" in request.POST else None, instance=DeskSettings.load()), BranchForm(request.POST if "code" in request.POST else None, prefix="")
    if request.method == "POST":
        chosen = new if "code" in request.POST else form
        if chosen.is_valid():
            chosen.save()
            flash.success(request, "Saved.")
            return redirect("desk_settings")
    return render(request, "certificates/settings.html", {"form": form, "new": new, "branches": Branch.objects.annotate(n=Count("studentinfo"))})


@admin_only
def branch(request, pk):
    b = get_object_or_404(Branch, pk=pk)
    form = BranchForm(request.POST or None, instance=b)
    if request.method == "POST" and form.is_valid():
        form.save()
        for key in ("logo", "principal"):
            if request.FILES.get(key):
                try:
                    Picture.save_upload(f"{key}:{pk}", request.FILES[key])
                except ValueError as error:
                    flash.error(request, str(error))
        flash.success(request, "Saved. Certificates already issued keep the old name and address.")
        return redirect("desk_settings")
    have = set(Picture.objects.filter(key__in=[f"logo:{pk}", f"principal:{pk}"]).values_list("key", flat=True))
    return render(request, "certificates/branch.html", {"form": form, "b": b, "logo": f"logo:{pk}" if f"logo:{pk}" in have else "", "sign": f"principal:{pk}" if f"principal:{pk}" in have else ""})


# ---------- student details ----------

@desk()
def student_info(request, pk):
    student = get_object_or_404(Student, pk=pk)
    form = InfoForm(request.POST or None, instance=s.info(student), extras=DeskSettings.load().extras)
    if request.method == "POST" and form.is_valid():
        form.save()
        if request.FILES.get("photo"):
            try:
                Picture.save_upload(f"student:{pk}", request.FILES["photo"])
            except ValueError as error:
                flash.error(request, str(error))
        log(request.user, f"Saved the certificate details of {student}")
        flash.success(request, "Details saved.")
        return redirect("student_info", pk=pk)
    return render(request, "certificates/info.html", {
        "student": student, "form": form, "certs": student.certificates.select_related("type"), "cards": student.id_cards.select_related("year"), "key": f"student:{pk}",
        "photo": Picture.objects.filter(key=f"student:{pk}").exists(), "e": s.last_enrollment(student)})


SHEET = [("Admission no", None), ("Student", None), ("Date of birth", "dob"), ("Gender", "gender"), ("Father", "father"), ("Mother", "mother"), ("Date of admission", "admitted_on"),
         ("Class at admission", "admitted_class"), ("Blood group", "blood"), ("Emergency number", "emergency"), ("Address", "address"), ("Name in Telugu", "name_te"), ("Name in Hindi", "name_hi")]


@desk()
def details(request):
    """Fill the details of many students at once from Excel. Nothing is saved if any row is wrong."""
    year = chosen_year(request)
    people = Enrollment.objects.filter(year=year, student__active=True).select_related("student__info", "school_class").order_by("school_class__order", "section", "student__name")
    if request.method == "POST" and request.FILES.get("book"):
        try:
            count = read_details(request.FILES["book"])
            log(request.user, f"Uploaded details of {count} students")
            flash.success(request, f"Details of {count} students saved.")
        except s.DeskError as error:
            flash.error(request, str(error))
        return redirect("student_details")
    photos = set(Picture.objects.filter(key__startswith="student:").values_list("key", flat=True))
    rows = []
    for e in people:
        x = getattr(e.student, "info", None)
        gaps = [label for label, key in (("date of birth", "dob"), ("father", "father"), ("mother", "mother"), ("date of admission", "admitted_on")) if not x or not getattr(x, key)]
        rows.append((e, gaps + ([] if f"student:{e.student_id}" in photos else ["photo"])))
    return render(request, "certificates/details.html", {"rows": rows, "ready": sum(not g for _, g in rows)})


@desk()
def details_sheet(request):
    lines = []
    for e in Enrollment.objects.filter(year=chosen_year(request), student__active=True).select_related("student__info").order_by("school_class__order", "section", "student__name"):
        x = getattr(e.student, "info", None)
        lines.append([e.student.admission_no, e.student.name] + [s.day(getattr(x, k)) if x and k in ("dob", "admitted_on") else getattr(x, k, "") if x else "" for _, k in SHEET[2:]])
    return file(sheet_of([h for h, _ in SHEET], lines), "student details", "xlsx")


def read_details(book):
    try:
        rows = list(load_workbook(book, read_only=True, data_only=True).active.iter_rows(max_row=5000, max_col=20, values_only=True))
    except Exception as error:
        raise s.DeskError("That is not an Excel (.xlsx) file.") from error
    head = [str(c or "").strip().lower() for c in rows[0]] if rows else []
    where = {key: head.index(label.lower()) for label, key in SHEET[2:] if label.lower() in head}
    if "admission no" not in head or not where:
        raise s.DeskError("Use the sheet from this page. It must have the column Admission no.")
    students, wrong, forms, seen = {x.admission_no.upper(): x for x in Student.objects.all()}, [], [], set()
    for n, row in enumerate(rows[1:], 2):
        no = str(row[head.index("admission no")] or "").strip().upper()
        if not no:
            continue
        student = students.get(no)
        if not student or no in seen:
            wrong.append(f"Row {n}: {no} {'is there twice' if student else 'is not a student here'}.")
            continue
        seen.add(no)
        x = s.info(student)
        data = {f: getattr(x, f) for f in InfoForm.Meta.fields if f != "branch"} | {"branch": x.branch_id}
        for key, i in where.items():
            value = row[i]
            if value in (None, ""):
                continue  # an empty cell keeps what is saved
            if key in ("dob", "admitted_on"):
                value = value.date() if hasattr(value, "date") else s.read_day(value)
                if not value:
                    wrong.append(f"Row {n}: check the date \"{row[i]}\". Write it as 12-05-2013.")
                    continue
            elif key == "emergency" and isinstance(value, float):
                value = int(value)
            data[key] = str(value).strip() if not hasattr(value, "year") else value
        data["gender"] = str(data["gender"] or "").title()
        data["blood"] = str(data["blood"] or "").upper().replace(" ", "")
        form = InfoForm(data, instance=x)
        if form.is_valid():
            forms.append(form)
        else:
            field, errors = next(iter(form.errors.items()))
            wrong.append(f"Row {n}, {form.fields[field].label}: {errors[0]}")
    if wrong:
        raise s.DeskError("Nothing was saved. " + " ".join(wrong[:6]) + (f" And {len(wrong) - 6} more." if len(wrong) > 6 else ""))
    with transaction.atomic():
        for form in forms:
            form.save()
    return len(forms)


# ---------- public verification ----------

def verify(request):
    """Anyone can check a certificate with its number and the code printed beside the QR code."""
    number, code = request.GET.get("number", "").strip().upper(), request.GET.get("code", "").strip().upper()
    if number and code:
        cert = C.objects.filter(number__iexact=number).first()
        if cert and hmac.compare_digest(cert.code.encode(), code.encode()):
            return redirect("verify_certificate", token=cert.token)
    return render(request, "certificates/verify.html", {"asked": bool(number or code), "number": number})


def verify_certificate(request, token):
    cert = C.objects.select_related("type", "branch").filter(token=token, number__isnull=False).first()
    new = C.objects.filter(replaces=cert, number__isnull=False).first() if cert else None
    state = "none" if not cert else "altered" if not cert.intact else {C.ISSUED: "valid", C.CANCELLED: "cancelled", C.REISSUED: "replaced"}[cert.status]
    return render(request, "certificates/verified.html", {"c": cert, "state": state, "new": new}, status=200 if cert else 404)


# ---------- parents ----------

@allow(PARENT)
def child(request, pk):
    # a child who has left stays visible here, so the parent can still get old certificates
    e = get_object_or_404(Enrollment.objects.select_related("student", "school_class", "year"), pk=pk, student__parent=request.user)
    types = [t for t in CertType.objects.filter(active=True, parents_ask=True) if e.student.active or not t.current_only]
    if request.method == "POST":
        try:
            kind = next((t for t in types if str(t.pk) == request.POST.get("type")), None)
            language = request.POST.get("language")
            if not kind or not request.POST.get("purpose", "").strip():
                raise s.DeskError("Choose a certificate and write what it is for.")
            if e.student.certificates.filter(type=kind, status__in=C.OPEN).exists():
                raise s.DeskError("You already asked for this certificate. It is still being prepared.")
            if language not in dict(kind.languages):
                language = kind.languages[0][0]
            why = " ".join(request.POST["purpose"].split())[:200]
            cert = s.start(kind, e.student, language, {"purpose": why, "reason": why}, request.user, C.REQUESTED)
            s.note(cert, request.user, f"The parent wrote: {why}")
            flash.success(request, "Sent to the school office. You can follow it here.")
        except s.DeskError as error:
            flash.error(request, str(error))
        return redirect("child_certificates", pk=pk)
    return render(request, "certificates/child.html", {"e": e, "tab": "certificates", "types": types, "languages": LANGUAGES, "left": not e.student.active,
                                                       "rows": e.student.certificates.select_related("type").exclude(status=C.DRAFT, created_by__profile__role__in=["ADMIN", "STAFF", "ACCOUNTANT"])})


@allow(PARENT)
def child_pdf(request, pk, cert):
    cert = get_object_or_404(C.objects.select_related(*FULL), pk=cert, status=C.ISSUED, type__parents_download=True, student__parent=request.user, student__enrollments=pk)
    return file(pdf.certificates([page_data(cert, request)]), cert.number, "pdf")
