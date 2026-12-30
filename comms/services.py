"""Preparing, checking and sending parent messages.

Nothing here sends by itself. send() runs only when a member of staff presses Send.
"""
import json
import re
import urllib.error
import urllib.request
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from fees import services as fees
from fees.models import Enrollment, Payment, SchoolSettings, today
from fees.templatetags.money import inr

from .models import (
    Attendance, BookLoan, Message, MessageEvent, MessageTemplate, PrepareRun, Reply, free_to_write,
)

GAP_DAYS = 7      # wait this long before preparing the same fee or library reminder again
SOON_DAYS = 3     # remind this many days before a fee due date
FIELD = re.compile(r"\{(\w+)\}")
MANUAL = {"details": "Details", "time": "Time", "book": "Book name", "return_date": "Return date", "fine": "Fine"}
KNOWN = {"parent", "student", "class", "date", "amount", "due_date", "link", "school", "percent", "certificate", *MANUAL}


class SendError(Exception):
    """A reason the message was not sent, to show to staff."""


def note(message, user, what, old_text=""):
    MessageEvent.objects.create(message=message, user=user, what=what[:200], old_text=old_text)


# ---------- writing messages ----------

def day(value):
    return value.strftime("%d-%m-%Y")


def clock(value):
    return value.strftime("%I:%M %p").lstrip("0") if value else ""


def render(body, facts):
    """Returns the text and the values used, in order. A field with no value stays as {field}."""
    order = list(dict.fromkeys(FIELD.findall(body)))
    text = FIELD.sub(lambda m: str(facts.get(m[1]) or m[0]), body)
    return text.strip(), [" ".join(str(facts.get(k) or "").split()) for k in order]


def base_facts(enrollment, guardian, url):
    return {"parent": guardian.name, "student": enrollment.student.name, "class": enrollment.class_label,
            "date": day(today()), "link": url, "school": SchoolSettings.load().name}


def choose_guardian(student, category):
    """The main contact, or the next guardian who can be messaged."""
    people = list(student.guardians.all())
    return next((g for g in people if not g.problem(category)), people[0] if people else None)


# ---------- noticing what needs a message ----------

def current(source):
    """The facts for something the system noticed, or None if it is no longer true.

    Used when drafting and again just before sending, so nobody is chased for a fee they have paid.
    Returns (template kind, enrollment, facts, days before repeating).
    """
    kind, _, key = source.partition(":")
    if kind == "low":
        from .attendance import percentages
        school, enrollment = SchoolSettings.load(), Enrollment.objects.select_related("student", "school_class").filter(pk=key).first()
        value = enrollment and percentages([enrollment]).get(enrollment.pk)
        if value is None or value >= school.min_attendance:
            return None
        return "low_attendance", enrollment, {"percent": f"{value:g}%"}, 30
    if kind == "cert":
        from certificates.models import Certificate
        cert = Certificate.objects.select_related("enrollment__student", "enrollment__school_class", "type").filter(pk=key, status=Certificate.ISSUED).first()
        return cert and ("cert_ready", cert.enrollment, {"certificate": cert.type.name}, None)
    if kind == "att":
        mark = Attendance.objects.select_related("enrollment__student", "enrollment__school_class").filter(pk=key).first()
        name = {Attendance.ABSENT: "absent", Attendance.LATE: "late", Attendance.LEFT: "early"}.get(mark and mark.status)
        return name and (name, mark.enrollment, {"date": day(mark.date), "time": clock(mark.time)}, None)
    if kind == "book":
        loan = BookLoan.objects.select_related("enrollment__student", "enrollment__school_class").filter(pk=key, returned_on=None).first()
        if not loan or loan.due_on > today() + timedelta(days=1):
            return None
        facts = {"book": loan.book, "return_date": day(loan.due_on),
                 "fine": inr(loan.days_late * SchoolSettings.load().library_fine)}
        return ("book_over" if loan.days_late else "book_soon", loan.enrollment, facts, GAP_DAYS)
    if kind == "paid":
        pay = Payment.objects.select_related("enrollment__student", "enrollment__school_class").filter(pk=key, status=Payment.CONFIRMED).first()
        return pay and ("fee_paid", pay.enrollment, {"amount": inr(pay.amount), "date": day(pay.paid_on)}, None)
    enrollment = fees.with_dues(Enrollment.objects.select_related("student", "school_class")).filter(pk=key).first()
    if not enrollment:
        return None
    if enrollment.due_now:
        return "fee_due", enrollment, {"amount": inr(enrollment.due_now)}, GAP_DAYS
    due = next((i for i in enrollment.installments.all() if i.balance), None)
    if due and due.due_date <= today() + timedelta(days=SOON_DAYS):
        return "fee_soon", enrollment, {"amount": inr(due.balance), "due_date": day(due.due_date)}, GAP_DAYS
    return None


def draft(source, request, templates):
    """Make one draft for something noticed. Returns 1 if a new draft was made."""
    found = current(source)
    if not found:
        return 0
    kind, enrollment, facts, gap = found
    template = templates.get(kind)
    old = Message.objects.filter(source=source, template=template)
    if gap:
        old = old.filter(created_at__gt=timezone.now() - timedelta(days=gap)) | old.filter(
            status__in=[Message.DRAFT, Message.SCHEDULED, Message.OPENED, Message.SENDING])
    guardian = choose_guardian(enrollment.student, template.category) if template else None
    if not guardian or old.exists():
        return 0
    body = getattr(template, guardian.language) or template.en
    text, params = render(body, base_facts(enrollment, guardian, fees.pay_url(enrollment, request)) | facts)
    try:
        with transaction.atomic():
            message = Message.objects.create(
                student=enrollment.student, enrollment=enrollment, guardian=guardian, to_name=guardian.name,
                to_phone=guardian.phone, category=template.category, template=template, language=guardian.language,
                text=text, params=params, source=source, dedupe=f"{source}|{kind}|{today() if gap else ''}")
            note(message, None, "Prepared by the system")
    except IntegrityError:  # another page made the same draft at this moment
        return 0
    return 1


def refresh(message, request):
    """Bring an unsent system draft up to date. Cancels it if the reason has gone."""
    if not message.source or message.status not in Message.UNSENT:
        return message
    found = current(message.source)
    if not found or not message.template or found[0] != message.template.kind:
        message.status = Message.CANCELLED
        message.save(update_fields=["status"])
        note(message, None, "Cancelled by the system: no longer needed")
        return message
    if message.guardian:
        kind, enrollment, facts, _ = found
        body = getattr(message.template, message.language) or message.template.en
        text, params = render(body, base_facts(enrollment, message.guardian, fees.pay_url(enrollment, request)) | facts)
        if message.source.startswith("book:") and message.edited:
            return message
        if message.edited:
            # Never change staff's own words, but do not let an old amount go out.
            amount = facts.get("amount")
            message.stale = bool(amount and amount not in message.text)
            message.new_amount = amount
        elif text != message.text:
            message.text, message.params = text, params
            message.save(update_fields=["text", "params"])
    return message


def rewrite(message, request, user, guardian=None, language=None):
    """Write a system draft again for another guardian or in another language."""
    found = current(message.source) if message.source and message.template and message.status in Message.UNSENT else None
    if not found:
        return False
    guardian = guardian or message.guardian
    language = language or guardian.language
    if (guardian, language) == (message.guardian, message.language):
        return False
    body = getattr(message.template, language) or message.template.en
    message.text, message.params = render(body, base_facts(found[1], guardian, fees.pay_url(found[1], request)) | found[2])
    message.guardian, message.language, message.edited = guardian, language, False
    message.to_name, message.to_phone = guardian.name, guardian.phone
    message.save()
    note(message, user, f"Changed to {guardian}, {message.get_language_display()}")
    return True


def prepare(request, force=False):
    """Look for absences, fees and library books that need a message, and draft them. Sends nothing."""
    last = PrepareRun.objects.first()
    if last and not force and last.at > timezone.now() - timedelta(minutes=5):
        return 0
    PrepareRun.objects.update_or_create(pk=last.pk if last else 1, defaults={"at": timezone.now()})
    Message.objects.filter(status=Message.SENDING, sent_at__lt=timezone.now() - timedelta(minutes=10)).update(
        status=Message.FAILED, error="Sending was interrupted. Check WhatsApp before you retry.")
    for message in Message.objects.filter(status__in=[Message.DRAFT, Message.SCHEDULED]).exclude(source="").select_related("template", "guardian"):
        refresh(message, request)
    here = {"enrollment__student__active": True, "enrollment__year__is_current": True}
    soon = today() + timedelta(days=SOON_DAYS)
    owing = fees.with_dues(Enrollment.objects.filter(year__is_current=True, student__active=True), soon).filter(due_now__gt=0)
    sources = [f"att:{pk}" for pk in Attendance.objects.filter(date=today(), period=0, status__in=Attendance.ALERTS, **here).values_list("pk", flat=True)]
    sources += [f"book:{pk}" for pk in BookLoan.objects.filter(returned_on=None, due_on__lte=today() + timedelta(days=1), **here).values_list("pk", flat=True)]
    sources += [f"paid:{pk}" for pk in Payment.objects.filter(status=Payment.CONFIRMED, created_at__date=today(), paid_on=today(), **here).values_list("pk", flat=True)]
    sources += [f"fee:{pk}" for pk in owing.values_list("pk", flat=True)]
    templates = {t.kind: t for t in MessageTemplate.objects.filter(approved_at__isnull=False).exclude(kind=None)}
    return sum(draft(source, request, templates) for source in sources)


# ---------- checks before sending ----------

def problem(message):
    """Why this message cannot go, or an empty string."""
    if not message.guardian:
        return "This contact was removed."
    if not message.student.active and not message.source.startswith("cert:"):
        return "This student has left the school."
    reason = message.guardian.problem(message.category)
    if reason:
        return reason
    empty = [f for f in FIELD.findall(message.text) if f in KNOWN]
    if empty:
        return f"Fill in {', '.join('{%s}' % f for f in dict.fromkeys(empty))} first."
    return "" if message.text.strip() else "The message is empty."


def already_sent(message):
    return Message.objects.filter(
        to_phone=message.guardian.phone, student=message.student, text=message.text,
        status__in=Message.GONE + [Message.OPENED, Message.SENDING], sent_at__gt=timezone.now() - timedelta(hours=24),
    ).exclude(pk=message.pk).first()


# ---------- sending ----------

def api_ready():
    return bool(settings.WHATSAPP_TOKEN and settings.WHATSAPP_PHONE_ID)


def send(message, user, request, again=False, by_hand=False):
    """Send one message. Returns a WhatsApp link to open, or None if WhatsApp Business took it."""
    message = refresh(Message.objects.select_related("template", "guardian", "student").get(pk=message.pk), request)
    if message.status == Message.CANCELLED:
        raise SendError("This message was cancelled.")
    if getattr(message, "stale", False):
        raise SendError(f"The amount is now {message.new_amount}. Edit the message before sending.")
    reason = problem(message)
    if reason:
        raise SendError(reason)
    twin = None if again else already_sent(message)
    if twin:
        raise SendError(f"The same message already went to this number at {clock(timezone.localtime(twin.sent_at))}.")
    api = api_ready() and not by_hand
    # Only one press can win this update, so a double click cannot send twice.
    won = Message.objects.filter(pk=message.pk, status__in=Message.UNSENT).update(
        status=Message.SENDING if api else Message.OPENED, sent_by=user, sent_at=timezone.now(), by_api=api, error="",
        to_name=message.guardian.name, to_phone=message.guardian.phone, attempts=message.attempts + 1)
    if not won:
        raise SendError("This message has already been sent.")
    message.refresh_from_db()
    if not api:
        note(message, user, "Pressed Send and opened WhatsApp")
        return f"https://wa.me/91{message.to_phone}?text={quote(message.text)}"
    try:
        message.provider_id = call_whatsapp(message)
        message.status, message.cost = Message.PENDING, SchoolSettings.load().message_cost
        note(message, user, "Pressed Send. WhatsApp accepted it")
    except SendError as error:
        message.status, message.error = Message.FAILED, str(error)[:300]
        note(message, user, f"Pressed Send. Failed: {error}")
    message.save(update_fields=["provider_id", "status", "cost", "error"])
    if message.status == Message.FAILED:
        raise SendError(message.error)


def call_whatsapp(message):
    body = {"messaging_product": "whatsapp", "to": f"91{message.to_phone}"}
    if free_to_write(message.to_phone):
        body |= {"type": "text", "text": {"body": message.text}}
    elif message.template and message.template.meta_name and not message.edited:
        body |= {"type": "template", "template": {
            "name": message.template.meta_name, "language": {"code": message.language},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": v or "-"} for v in message.params]}]}}
    else:
        raise SendError("WhatsApp Business accepts only wording approved by Meta, unless the parent wrote to you in the "
                        "last 24 hours. Use Send by hand for this one.")
    call = urllib.request.Request(
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/{settings.WHATSAPP_PHONE_ID}/messages",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {settings.WHATSAPP_TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(call, timeout=15) as answer:
            return json.load(answer)["messages"][0]["id"]
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = f"error {error.code}"
        raise SendError(f"WhatsApp refused it: {detail}") from error
    except (OSError, ValueError, KeyError, IndexError) as error:
        raise SendError("No clear answer from WhatsApp. It may have gone, so check before you retry.") from error


def receive(payload):
    """Delivery reports and replies from the WhatsApp Business webhook."""
    from .models import Guardian
    rank = {s: n for n, s in enumerate([Message.SENDING, Message.PENDING, Message.SENT, Message.DELIVERED, Message.READ])}
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for item in value.get("statuses", []):
                message = Message.objects.filter(provider_id=item.get("id") or "-").first()
                new = {"sent": Message.SENT, "delivered": Message.DELIVERED, "read": Message.READ, "failed": Message.FAILED}.get(item.get("status"))
                if not message or not new or message.status not in rank or (new != Message.FAILED and rank[new] <= rank[message.status]):
                    continue  # reports can arrive late or twice
                message.status = new
                if new == Message.FAILED:
                    message.error = str((item.get("errors") or [{}])[0].get("title", "Not delivered"))[:300]
                    message.cost = 0
                message.save(update_fields=["status", "error", "cost"])
                note(message, None, f"WhatsApp reported: {message.get_status_display()}")
            for item in value.get("messages", []):
                phone, text = str(item.get("from", ""))[-10:], (item.get("text") or {}).get("body") or f"[{item.get('type', 'message')}]"
                last = Message.objects.filter(to_phone=phone, status__in=Message.GONE).order_by("-sent_at").first()
                guardian = (last and last.guardian) or Guardian.objects.filter(phone=phone).first()
                Reply.objects.get_or_create(provider_id=item.get("id"), defaults={
                    "phone": phone, "text": text[:4000], "guardian": guardian, "student": guardian and guardian.student})
                if text.strip().upper() in ("STOP", "UNSUBSCRIBE", "ఆపు", "बंद"):
                    Guardian.objects.filter(phone=phone).update(opted_out_at=timezone.now())


def file_line(attachment, language, request):
    path = reverse("notice", args=[attachment.token])
    url = settings.SITE_URL + path if settings.SITE_URL else request.build_absolute_uri(path)
    return {"en": "Notice: ", "te": "నోటీసు: ", "hi": "सूचना: "}[language] + url
