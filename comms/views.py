import hashlib
import hmac
import json
import secrets
import uuid
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.forms import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from fees import services as fees
from fees.access import ADMIN, admin_only, role_of
from fees.models import Enrollment, SchoolClass, SchoolSettings, Student, UserProfile, today
from fees.templatetags.money import inr

from . import services as s
from .access import team
from .contacts import make_primary, mirror, number_changed
from .forms import GuardianForm, LoanForm, StaffForm, TemplateForm, read_attachment
from .models import (
    CATEGORIES, LANGUAGES, Attachment, Batch, BookLoan, Guardian, Message, MessageTemplate, Reply, waiting,
)

FULL = ("student", "guardian", "enrollment__school_class", "template", "sent_by", "batch")


def back(request, fallback, **kwargs):
    url = request.POST.get("next", "")
    return redirect(url) if url_has_allowed_host_and_scheme(url, {request.get_host()}, request.is_secure()) else redirect(fallback, **kwargs)


def paged(request, rows, size=30):
    query = request.GET.copy()
    query.pop("page", None)
    return {"page": Paginator(rows, size).get_page(request.GET.get("page")), "query": query.urlencode()}


def mine(request):
    return Message.objects.filter(category__in=request.allowed).select_related(*FULL)


def usable_templates(request):
    """Approved templates, plus this person's own. Admins see all."""
    rows = MessageTemplate.objects.filter(category__in=request.allowed)
    return rows if role_of(request.user) == ADMIN else rows.filter(Q(approved_at__isnull=False) | Q(created_by=request.user))


def current_enrollments():
    return Enrollment.objects.filter(year__is_current=True, student__active=True).select_related("student", "school_class")


def with_problems(rows):
    rows = list(rows)
    for m in rows:
        m.problem = s.problem(m) if m.can_edit else ""
    return rows


# ---------- the pending dashboard ----------

@team()
def dashboard(request):
    made = s.prepare(request, force="check" in request.GET)
    if "check" in request.GET:
        flash.success(request, f"{made} new message{'s' if made != 1 else ''} prepared." if made else "Checked. Nothing new to prepare.")
        return redirect("messages")
    ready = waiting().filter(category__in=request.allowed)
    counts = dict(ready.values_list("category").annotate(n=Count("id")).order_by())
    here = Message.objects.filter(category__in=request.allowed)
    by_status = dict(here.values_list("status").annotate(n=Count("id")).order_by())
    sent_today = here.filter(sent_at__date=today())
    show = request.GET.get("show", "")
    rows = mine(request)
    if show == "scheduled":
        rows = rows.filter(status=Message.SCHEDULED, send_after__gt=timezone.now()).order_by("send_after")
    elif show in ("failed", "opened"):
        rows = rows.filter(status=show.upper())
    elif show == "sent":
        rows = rows.filter(status__in=Message.GONE).order_by("-sent_at")
    else:
        rows = rows.filter(pk__in=ready)
        show = show if show in request.allowed else ""
        if show:
            rows = rows.filter(category=show)
        rows = rows.order_by("category", "enrollment__school_class__order", "student__name")
    context = paged(request, rows, 50)
    context["page"].object_list = with_problems(context["page"].object_list)
    return render(request, "comms/dashboard.html", context | {
        "show": show, "total": sum(counts.values()), "api": s.api_ready(), "can_send": request.can_send,
        "cats": [(k, label, counts.get(k, 0)) for k, label in CATEGORIES if k in request.allowed],
        "failed": by_status.get(Message.FAILED, 0), "opened": by_status.get(Message.OPENED, 0),
        "scheduled": here.filter(status=Message.SCHEDULED, send_after__gt=timezone.now()).count(),
        "sent_today": sent_today.filter(status__in=Message.GONE).count(),
        "delivered_today": sent_today.filter(status__in=[Message.DELIVERED, Message.READ]).count(),
        "unread": Reply.objects.filter(seen=False).count(),
        "tickable": show not in ("scheduled", "failed", "opened", "sent"),
    })


@team()
@require_POST
def selected(request):
    """Ticked messages: review them together, or cancel them."""
    ids = [int(x) for x in request.POST.getlist("m") if x.isdigit()]
    rows = mine(request).filter(pk__in=ids, status__in=[Message.DRAFT, Message.SCHEDULED])
    if not rows:
        flash.error(request, "Tick at least one message first.")
        return back(request, "messages")
    if request.POST.get("do") == "cancel":
        for m in rows:
            cancel(m, request.user)
        flash.success(request, f"{len(rows)} cancelled.")
        return back(request, "messages")
    batch = Batch.objects.create(title=f"{len(rows)} selected messages", created_by=request.user)
    Message.objects.filter(pk__in=[m.pk for m in rows]).update(batch=batch)
    return redirect("group", pk=batch.pk)


# ---------- writing ----------

@team()
def compose(request):
    people = current_enrollments().order_by("school_class__order", "section", "student__name")
    templates = usable_templates(request)
    error = ""
    if request.method == "POST":
        try:
            return build_group(request, people)
        except ValidationError as problem:
            error = problem.messages[0]
    counts = dict(people.values_list("school_class").annotate(n=Count("id")).order_by())
    start = templates.filter(pk=request.GET.get("template") or 0).first() if (request.GET.get("template") or "0").isdigit() else None
    return render(request, "comms/compose.html", {
        "error": error, "people": people, "classes": [(c, counts.get(c.pk, 0)) for c in SchoolClass.objects.all()],
        "cats": [c for c in CATEGORIES if c[0] in request.allowed], "manual": s.MANUAL.items(), "languages": LANGUAGES,
        "data": [{"id": t.pk, "category": t.category, "name": t.name, "en": t.en, "te": t.te, "hi": t.hi} for t in templates],
        "form_key": request.POST.get("form_key") or uuid.uuid4(), "today": s.day(today()), "old": request.POST, "start": start,
        "ticked": {int(x) for x in request.POST.getlist("student") + [request.GET.get("student", "")] if x.isdigit()},
        "ticked_classes": {int(x) for x in request.POST.getlist("class") if x.isdigit()},
    })


def build_group(request, people):
    post = request.POST
    category = post.get("category")
    if category not in request.allowed:
        raise ValidationError("Choose what the message is about.")
    ids = lambda key: [int(x) for x in post.getlist(key) if x.isdigit()]
    chosen = list(people.filter(Q(student__in=ids("student")) | Q(school_class__in=ids("class"))).prefetch_related("student__guardians", "installments"))
    if not chosen:
        raise ValidationError("Choose at least one student or class.")
    bodies = {k: post.get(k, "").replace("\r\n", "\n").strip()[:1000] for k, _ in LANGUAGES}
    language = post.get("language") if post.get("language") in bodies else ""
    if not any(bodies.values()) or (language and not bodies[language]):
        raise ValidationError("Write the message first.")
    when = None
    if post.get("send_after"):
        when = parse_datetime(post["send_after"])
        when = when and timezone.make_aware(when) if when and timezone.is_naive(when) else when
        if not when or when <= timezone.now():
            raise ValidationError("Choose a time in the future, or leave the time empty.")
    try:
        key = uuid.UUID(post.get("form_key", ""))
    except ValueError:
        key = uuid.uuid4()
    if category != "FEES" and any(f in " ".join(bodies.values()) for f in ("{amount}", "{due_date}", "{link}")):
        raise ValidationError("{amount}, {due_date} and {link} can be used only in fee messages.")
    template = usable_templates(request).filter(pk=post.get("template") if post.get("template", "").isdigit() else 0).first()
    facts = {k: post.get(f"f_{k}", "").strip()[:500] for k in s.MANUAL}
    text_all = " ".join(bodies.values())
    owing = {e.pk: e for e in fees.with_dues(Enrollment.objects.filter(pk__in=[e.pk for e in chosen]))}
    skipped, rows = [], []
    if post.get("save_as", "").strip():
        MessageTemplate.objects.create(category=category, name=post["save_as"].strip()[:80], created_by=request.user, **bodies)
    try:
        with transaction.atomic():
            file = read_attachment(request.FILES.get("file"), request.user)
            batch = Batch.objects.create(title=f"{template.name if template else dict(CATEGORIES)[category]} message", form_key=key, created_by=request.user)
            for e in chosen:
                next_due = next((i for i in e.installments.all() if i.balance), None)
                money = owing[e.pk].due_now
                own = facts | {"date": post.get("f_date", "").strip()[:40] or s.day(today()), "amount": money and inr(money),
                               "due_date": next_due and s.day(next_due.due_date)}
                if "{due_date}" in text_all and next_due and not money:
                    own["amount"] = inr(next_due.balance)
                if "{amount}" in text_all and not own["amount"]:
                    skipped.append([e.student.name, "Nothing to pay"])
                    continue
                contacts = list(e.student.guardians.all())
                if post.get("who") != "all":
                    best = s.choose_guardian(e.student, category)
                    contacts = [best] if best else []
                good = [g for g in contacts if not g.problem(category)]
                if not good:
                    skipped.append([e.student.name, contacts[0].problem(category) if contacts else "No contact saved"])
                for g in good:
                    lang = language or (g.language if bodies[g.language] else next(k for k in bodies if bodies[k]))
                    text, params = s.render(bodies[lang], s.base_facts(e, g, fees.pay_url(e, request)) | own)
                    if file:
                        text += "\n\n" + s.file_line(file, lang, request)
                    m = Message(
                        student=e.student, enrollment=e, guardian=g, to_name=g.name, to_phone=g.phone, category=category,
                        template=template, language=lang, text=text, params=params, attachment=file, batch=batch,
                        edited=bool(file) or not template or bodies[lang] != getattr(template, lang).replace("\r\n", "\n").strip(),
                        status=Message.SCHEDULED if when else Message.DRAFT, send_after=when, created_by=request.user)
                    if template and template.kind == "fee_due" and money:
                        m.source = f"fee:{e.pk}"  # checked again before sending, in case they pay first
                    rows.append(m)
            if not rows:
                raise ValidationError(f"Nobody here can get this message. {skipped[0][0]}: {skipped[0][1]}")
            for m in rows:
                m.save()
                s.note(m, request.user, f"Written, for {timezone.localtime(when):%d %b, %I:%M %p}" if when else "Written")
            batch.skipped = skipped
            batch.save()
    except IntegrityError:
        flash.info(request, "These messages were already prepared, so they were not added twice.")
        return redirect("group", pk=Batch.objects.get(form_key=key).pk)
    return redirect("group", pk=batch.pk)


@team()
def group(request, pk):
    """Who gets it, what each parent will read, and the approval before sending."""
    batch = get_object_or_404(Batch, pk=pk)
    rows = mine(request).filter(batch=batch).order_by("enrollment__school_class__order", "student__name")
    if not rows:
        raise Http404
    unsent = with_problems(rows.filter(status__in=[Message.DRAFT, Message.SCHEDULED]))
    if request.method == "POST":
        if not request.can_send:
            flash.error(request, "Your login can prepare messages but not send them. They are saved for someone who can.")
        elif not unsent:
            flash.error(request, "There is nothing left to send here.")
        elif request.POST.get("count") != str(len(unsent)):
            flash.error(request, "The list changed while you were looking. Check it again, then send.")
        elif len(unsent) > 1 and "sure" not in request.POST:
            flash.error(request, "Tick the box to confirm you have checked the parents.")
        else:
            batch.approved_by, batch.approved_at = request.user, timezone.now()
            batch.save()
            batch.messages.filter(pk__in=[m.pk for m in unsent]).update(error="")
            fees.log(request.user, f"Approved {len(unsent)} parent messages: {batch.title}")
            return redirect("queue", pk=pk)
        return redirect("group", pk=pk)
    return render(request, "comms/group.html", {
        "batch": batch, "rows": unsent, "done": len(rows) - len(unsent), "can_send": request.can_send, "api": s.api_ready(),
        "bad": sum(bool(m.problem) for m in unsent)})


@team()
def queue(request, pk):
    """After approval: each message is sent from here, one press or one step at a time."""
    batch = get_object_or_404(Batch, pk=pk)
    if not batch.approved_at or not request.can_send:
        return redirect("group", pk=pk)
    rows = list(mine(request).filter(batch=batch).exclude(status=Message.CANCELLED).order_by("enrollment__school_class__order", "student__name"))
    todo = [m for m in rows if m.status in (Message.DRAFT, Message.SCHEDULED) and not m.error]
    return render(request, "comms/queue.html", {
        "batch": batch, "rows": rows, "api": s.api_ready(), "opened": next((m for m in rows if m.status == Message.OPENED), None),
        "next": todo[0] if todo else None, "left": len(todo), "done": len(rows) - len(todo), "ids": [m.pk for m in todo]})


# ---------- one message ----------

@team()
def message(request, pk):
    m = get_object_or_404(mine(request), pk=pk)
    if request.method == "POST":
        if not m.can_edit:
            flash.error(request, "This message has already gone, so it cannot be edited.")
            return redirect("message", pk=pk)
        text = request.POST.get("text", "").replace("\r\n", "\n").strip()[:1000]
        guardian = m.student.guardians.filter(pk=request.POST.get("guardian") or 0).first() or m.guardian
        language = request.POST.get("language")
        if language in dict(LANGUAGES) and language != m.language and s.rewrite(m, request, request.user, guardian, language):
            flash.success(request, f"Written again in {m.get_language_display()}. Check it before you send.")
            return redirect("message", pk=pk)
        when = parse_datetime(request.POST.get("send_after", "") or "")
        when = timezone.make_aware(when) if when else None
        if not text:
            flash.error(request, "The message is empty.")
        elif when and when <= timezone.now() and when != m.send_after:
            flash.error(request, "Choose a time in the future, or leave it empty.")
        else:
            if text != m.text:
                s.note(m, request.user, "Edited", m.text)
                m.edited = True
            if guardian != m.guardian:
                s.note(m, request.user, f"Changed the parent to {guardian}")
                if m.guardian:
                    text = text.replace(m.guardian.name, guardian.name)
                m.params, m.edited = [], True
            m.text, m.guardian, m.send_after, m.error = text, guardian, when, ""
            m.to_name, m.to_phone = guardian.name, guardian.phone
            m.status = Message.SCHEDULED if when else Message.DRAFT
            m.save()
            flash.success(request, "Saved. Check it once more, then press Send.")
        return redirect("message", pk=pk)
    m.problem = s.problem(m) if m.can_edit else ""
    return render(request, "comms/message.html", {
        "m": m, "twin": m.guardian and m.can_edit and s.already_sent(m), "can_send": request.can_send, "api": s.api_ready(),
        "events": m.events.select_related("user"), "languages": LANGUAGES if m.source and m.template else [], "guardians": m.student.guardians.all()})


@team()
@require_POST
def message_send(request, pk):
    """The only way a message leaves: a permitted person presses Send."""
    m = get_object_or_404(mine(request), pk=pk)
    quiet = request.headers.get("X-Queue") == "1"
    if not request.can_send:
        if quiet:
            return JsonResponse({"ok": False, "why": "Your login cannot send messages."}, status=403)
        flash.error(request, "Your login can prepare messages but not send them.")
        return redirect("message", pk=pk)
    try:
        link = s.send(m, request.user, request, again="again" in request.POST, by_hand="hand" in request.POST)
    except s.SendError as error:
        Message.objects.filter(pk=pk, status__in=[Message.DRAFT, Message.SCHEDULED]).update(error=str(error)[:300])
        if quiet:
            return JsonResponse({"ok": False, "why": str(error)})
        flash.error(request, str(error))
        return redirect("message", pk=pk)
    if quiet:
        return JsonResponse({"ok": True})
    if link:
        return redirect(link)
    flash.success(request, "Sent to WhatsApp. The delivery status will appear here.")
    return back(request, "message", pk=pk)


@team()
@require_POST
def message_answer(request, pk):
    """WhatsApp opened by hand cannot report back, so staff say whether it went."""
    m = get_object_or_404(mine(request), pk=pk)
    sent = request.POST.get("sent") == "yes"
    if not request.can_send:
        flash.error(request, "Your login cannot send messages.")
    elif Message.objects.filter(pk=pk, status=Message.OPENED).update(
            status=Message.SENT if sent else Message.FAILED, error="" if sent else "Not sent from WhatsApp"):
        s.note(m, request.user, "Confirmed it was sent" if sent else "Marked as not sent")
    return back(request, "message", pk=pk)


def cancel(m, user):
    if Message.objects.filter(pk=m.pk, status__in=Message.UNSENT).update(status=Message.CANCELLED):
        s.note(m, user, "Cancelled")
        return True


@team()
@require_POST
def message_cancel(request, pk):
    m = get_object_or_404(mine(request), pk=pk)
    if cancel(m, request.user):
        flash.success(request, "Cancelled. It will not be sent.")
    else:
        flash.error(request, "This message has already gone, so it cannot be cancelled.")
    return back(request, "messages")


@team("FEES")
@require_POST
def fee_draft(request, pk):
    """The Remind button on a student's page: prepare a fee message and open it for checking."""
    e = get_object_or_404(fees.with_dues(current_enrollments()), student=pk)
    old = waiting().filter(source=f"fee:{e.pk}").first()
    if old:
        return redirect("message", pk=old.pk)
    kind = "fee_due" if e.due_now else "fee_soon"
    template = MessageTemplate.objects.filter(kind=kind).first()
    g = s.choose_guardian(e.student, "FEES")
    due = next((i for i in e.installments.all() if i.balance), None)
    if not (template and g and due):
        flash.error(request, "There is nothing to pay, or no contact is saved.")
        return redirect("timeline", pk=pk)
    facts = {"amount": inr(e.due_now or due.balance), "due_date": s.day(due.due_date)}
    text, params = s.render(getattr(template, g.language) or template.en, s.base_facts(e, g, fees.pay_url(e, request)) | facts)
    m = Message.objects.create(student=e.student, enrollment=e, guardian=g, to_name=g.name, to_phone=g.phone, category="FEES",
                               template=template, language=g.language, text=text, params=params, created_by=request.user,
                               source=f"fee:{e.pk}" if e.due_now else "")
    s.note(m, request.user, "Written")
    return redirect("message", pk=m.pk)


# ---------- templates ----------

@team()
def templates(request):
    if request.method == "POST" and role_of(request.user) == ADMIN:
        t = get_object_or_404(MessageTemplate, pk=request.POST.get("template") or 0)
        t.approved_at, t.approved_by = timezone.now(), request.user
        t.save()
        fees.log(request.user, f"Approved the message template {t}")
        flash.success(request, f"{t} is approved. All staff can use it now.")
        return redirect("templates")
    rows = usable_templates(request).select_related("created_by")
    return render(request, "comms/templates.html", {
        "waiting": [t for t in rows if not t.approved_at],
        "groups": [(label, [t for t in rows if t.category == k and t.approved_at]) for k, label in CATEGORIES if k in request.allowed]})


@team()
def template_edit(request, pk=None):
    t = get_object_or_404(usable_templates(request), pk=pk) if pk else None
    admin = role_of(request.user) == ADMIN
    editable = not t or admin or (t.created_by == request.user and not t.approved_at)
    if request.method == "POST" and not editable:
        flash.error(request, "Only an admin can change an approved template.")
        return redirect("templates")
    if request.method == "POST" and "delete" in request.POST and t and not t.kind:
        t.delete()
        flash.success(request, "Template deleted.")
        return redirect("templates")
    form = TemplateForm(request.POST or None, instance=t, allowed=request.allowed, admin=admin,
                        initial={} if t else {"category": request.GET.get("category")})
    if t and t.kind:
        form.fields["category"].disabled = True
    if request.method == "POST" and form.is_valid():
        new = form.save(commit=False)
        new.created_by = new.created_by or (None if t else request.user)
        if admin and not t:
            new.approved_at, new.approved_by = timezone.now(), request.user
        new.save()
        fees.log(request.user, f"Saved the message template {new}")
        flash.success(request, "Template saved." if new.approved_at else "Template saved. You can use it now; others can after an admin approves it.")
        return redirect("templates")
    return render(request, "comms/template.html", {"form": form, "t": t, "editable": editable, "known": sorted(s.KNOWN)})


# ---------- parents ----------

@team()
def timeline(request, pk):
    """Everything sent to and heard from one student's parents."""
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST":
        guardian = student.guardians.filter(pk=request.POST.get("guardian") or 0).first()
        text = request.POST.get("text", "").strip()[:4000]
        if guardian and text:
            Reply.objects.create(student=student, guardian=guardian, phone=guardian.phone, text=text, noted_by=request.user, seen=True)
            flash.success(request, "Reply saved.")
        return redirect("timeline", pk=pk)
    replies_ = student.replies.select_related("guardian", "noted_by")
    items = [{"at": m.sent_at or m.created_at, "m": m} for m in mine(request).filter(student=student)]
    items += [{"at": r.at, "r": r} for r in replies_]
    replies_.filter(seen=False).update(seen=True)
    return render(request, "comms/timeline.html", {
        "student": student, "e": student.enrollments.order_by("-year__start_date").first(), "guardians": student.guardians.all(),
        "items": sorted(items, key=lambda i: i["at"], reverse=True), "labels": dict(CATEGORIES)})


@team()
def replies(request):
    rows = Reply.objects.select_related("student", "guardian")
    unseen = set(rows.filter(seen=False).values_list("pk", flat=True))
    q = request.GET.get("q", "").strip()
    people = Student.objects.filter(active=True).filter(Q(name__icontains=q) | Q(admission_no__icontains=q) | Q(guardians__phone__contains=q)).distinct()[:20] if q else []
    return render(request, "comms/replies.html", paged(request, rows) | {"unseen": unseen, "people": people})


@team()
def guardian_edit(request, pk):
    new = request.resolver_match.url_name == "guardian_new"
    g = Guardian(student=get_object_or_404(Student, pk=pk), language=SchoolSettings.load().reminder_language) if new else get_object_or_404(Guardian, pk=pk)
    old_phone, was_main = g.phone, g.is_primary
    form = GuardianForm(request.POST or None, instance=g)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            g = form.save(commit=False)
            g.muted = form.cleaned_data["muted"]
            main = g.is_primary or was_main  # there is always one main contact
            g.is_primary = was_main
            if not new and g.phone != old_phone:
                number_changed(g)
            g.save()
            make_primary(g) if main else None
            mirror(g)
            fees.log(request.user, f"Saved the contact {g} of {g.student}")
        flash.success(request, "Contact saved." + (" Main contact stays the same until you choose another." if was_main and not form.cleaned_data["is_primary"] else ""))
        return redirect("timeline", pk=g.student_id)
    return render(request, "comms/guardian.html", {"form": form, "g": g, "new": new})


@team()
@require_POST
def guardian_do(request, pk):
    """Consent, opt-out and number checks. These belong to the phone number, so brothers and sisters share them."""
    g = get_object_or_404(Guardian, pk=pk)
    same, do, now = Guardian.objects.filter(phone=g.phone), request.POST.get("do"), timezone.now()
    if do == "consent":
        same.update(consent_at=now, consent_by=request.user, consent_how=request.POST.get("how", "")[:60] or "Told the office", opted_out_at=None)
        fees.log(request.user, f"Recorded WhatsApp consent from {g}, {g.phone}")
        flash.success(request, "Consent recorded.")
    elif do == "optout":
        same.update(opted_out_at=now)
        fees.log(request.user, f"Opted out {g}, {g.phone}")
        flash.success(request, f"{g} will get no more WhatsApp messages.")
    elif do == "code":
        code = f"{secrets.randbelow(10**6):06d}"
        same.update(code=code, code_at=now)
        text = {"en": "Your number check code for {school} is {code}. Please tell this code to the school office.",
                "te": "{school} కోసం మీ నంబర్ నిర్ధారణ కోడ్ {code}. దయచేసి ఈ కోడ్‌ను స్కూల్ ఆఫీసుకు చెప్పండి.",
                "hi": "{school} के लिए आपका नंबर जाँच कोड {code} है। कृपया यह कोड स्कूल कार्यालय को बताएँ।"}[g.language]
        return redirect(f"https://wa.me/91{g.phone}?text=" + quote(text.format(school=SchoolSettings.load().name, code=code)))
    elif do == "check":
        fresh = g.code_at and g.code_at > now - timedelta(hours=24)
        if g.code and fresh and secrets.compare_digest(g.code, "".join(request.POST.get("code", "").split()).encode("ascii", "ignore").decode()):
            same.update(verified_at=now, code="")
            flash.success(request, "Number verified.")
        else:
            flash.error(request, "That code does not match, or it is more than a day old. Send a new one.")
    elif do == "remove":
        if g.is_primary:
            flash.error(request, "Choose another main contact first.")
        else:
            g.delete()
            flash.success(request, "Contact removed.")
    return redirect("timeline", pk=g.student_id)


def notice(request, token):
    f = get_object_or_404(Attachment, token=token)
    response = HttpResponse(bytes(f.data), content_type=f.mime)
    ending = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[f.mime]
    response["Content-Disposition"] = f'inline; filename="{slugify(f.name.rsplit(".", 1)[0]) or "notice"}.{ending}"'
    response["X-Robots-Tag"] = "noindex"
    return response


@csrf_exempt
def webhook(request):
    """WhatsApp Business calls this with delivery reports and replies."""
    if request.method == "GET":
        token = settings.WHATSAPP_VERIFY_TOKEN
        if token and hmac.compare_digest(token.encode(), request.GET.get("hub.verify_token", "").encode()):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponse(status=403)
    secret = settings.WHATSAPP_APP_SECRET
    good = "sha256=" + hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(good.encode(), request.headers.get("X-Hub-Signature-256", "").encode()):
        return HttpResponse(status=403)
    try:
        s.receive(json.loads(request.body))
    except (ValueError, AttributeError, TypeError):
        return HttpResponse(status=400)
    return HttpResponse("ok")


# ---------- library ----------

@team("LIBRARY")
def library(request):
    form = LoanForm(request.POST or None, initial={"due_on": today() + timedelta(days=14)})
    people = current_enrollments().order_by("student__name")
    if request.method == "POST":
        e = people.filter(student__admission_no__iexact=request.POST.get("student", "").split(" ")[0]).first()
        if not e:
            form.add_error(None, "Choose a student from the list.")
        elif form.is_valid():
            form.instance.enrollment = e
            form.save()
            flash.success(request, f"{form.instance.book} given to {e.student.name}.")
            return redirect("library")
    rows = BookLoan.objects.select_related("enrollment__student", "enrollment__school_class")
    q = request.GET.get("q", "").strip()
    if q:
        rows = rows.filter(Q(book__icontains=q) | Q(enrollment__student__name__icontains=q))
    rows = rows.exclude(returned_on=None).order_by("-returned_on") if request.GET.get("show") == "returned" else rows.filter(returned_on=None)
    context = paged(request, rows)
    fine = SchoolSettings.load().library_fine
    for loan in context["page"]:
        loan.fine = loan.days_late * fine
    return render(request, "comms/library.html", context | {"form": form, "people": people, "typed": request.POST.get("student", "")})


@team("LIBRARY")
@require_POST
def book_return(request, pk):
    loan = get_object_or_404(BookLoan, pk=pk)
    if BookLoan.objects.filter(pk=pk, returned_on=None).update(returned_on=today()):
        s.prepare(request, force=True)  # drops any unsent reminder for this book
        fine = loan.days_late * SchoolSettings.load().library_fine
        flash.success(request, f"{loan.book} returned." + (f" Collect a fine of {inr(fine)}." if fine else ""))
    return redirect("library")


@team("LIBRARY")
@require_POST
def book_fine(request, pk):
    if BookLoan.objects.filter(pk=pk, returned_on__isnull=False, fine_paid=False).update(fine_paid=True):
        fees.log(request.user, f"Collected the library fine for {BookLoan.objects.get(pk=pk).book}")
        flash.success(request, "Fine marked as paid.")
    return redirect(f"{request.path.rsplit('/', 3)[0]}/?show=returned")


# ---------- staff ----------

@admin_only
def staff_list(request):
    rows = User.objects.exclude(profile__role=UserProfile.PARENT).select_related("profile").order_by("first_name", "username")
    for u in rows:
        u.role = dict(UserProfile.ROLES).get(role_of(u), "No role")
        profile = getattr(u, "profile", None)
        u.all = role_of(u) == ADMIN
        u.cats = [label for k, label in CATEGORIES if profile and k in profile.message_categories]
        u.sends = u.all or bool(profile and profile.can_send)
    return staff_form(request, None, rows)


@admin_only
def staff_edit(request, pk):
    return staff_form(request, get_object_or_404(User.objects.exclude(profile__role=UserProfile.PARENT), pk=pk), None)


def staff_form(request, user, rows):
    profile = getattr(user, "profile", None)
    form = StaffForm(request.POST or None, initial=user and {
        "first_name": user.first_name, "username": user.username, "role": role_of(user), "is_active": user.is_active,
        "categories": profile.message_categories if profile else [], "can_send": bool(profile and profile.can_send), "certificates": profile.certificates if profile else 0})
    if request.method == "POST" and user and "password" in request.POST:
        password = secrets.token_urlsafe(9)
        user.set_password(password)
        user.save()
        request.session["staff_login"] = [user.username, password]
        fees.log(request.user, f"Reset the password of {user.username}")
        return redirect("staff_list")
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if User.objects.filter(username__iexact=d["username"]).exclude(pk=user and user.pk).exists():
            form.add_error("username", "This username is taken.")
        elif user == request.user and (d["role"] != ADMIN or not d["is_active"]):
            form.add_error("role", "You cannot remove your own admin access.")
        else:
            with transaction.atomic():
                person, password = user or User(), None
                person.first_name, person.username, person.is_active = d["first_name"], d["username"], d["is_active"]
                person.is_staff = person.is_superuser = d["role"] == ADMIN
                if not user:
                    password = secrets.token_urlsafe(9)
                    person.set_password(password)
                person.save()
                UserProfile.objects.update_or_create(user=person, defaults={
                    "role": d["role"], "message_categories": d["categories"], "can_send": d["can_send"], "certificates": d["certificates"]})
                fees.log(request.user, f"Saved the staff login {person.username}")
            if password:
                request.session["staff_login"] = [person.username, password]
            flash.success(request, "Staff login saved.")
            return redirect("staff_list")
    return render(request, "comms/staff.html", {"form": form, "rows": rows, "person": user, "login": rows is not None and request.session.pop("staff_login", None)})
