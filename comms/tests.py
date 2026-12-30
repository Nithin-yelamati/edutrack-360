import hashlib
import hmac
import io
import json
import urllib.error
from datetime import timedelta
from unittest import mock
from urllib.parse import unquote

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from academics.models import section_of
from fees import services as fees
from fees.models import Payment, SchoolSettings, UserProfile, today
from fees.tests import Base

from . import services as s
from .contacts import sync_primary
from .models import Attendance, AttendanceSheet, BookLoan, Guardian, Message, MessageTemplate, Reply, waiting
from .standard_templates import rows

API = dict(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_ID="1", WHATSAPP_APP_SECRET="secret", WHATSAPP_VERIFY_TOKEN="v", SITE_URL="https://x.example")


def answer(code="wamid.1"):
    return mock.patch("comms.services.urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps({"messages": [{"id": code}]}).encode()))


class Msg(Base):
    def setUp(self):
        super().setUp()
        self.office = self.users["ACCOUNTANT"]
        UserProfile.objects.filter(user=self.office).update(message_categories=["ATTENDANCE", "FEES", "LIBRARY", "GENERAL", "EMERGENCY"], can_send=True)
        self.client.force_login(self.office)

    def child(self, language="en", consent=True, due=True):
        e = self.enroll("YEARLY")
        e.installments.update(due_date=today() if due else today() + timedelta(days=60))
        sync_primary(e.student, language, self.office if consent else None)
        return e

    def absent(self, e, status="ABSENT", time=""):
        data = {"room": section_of(e).pk, "date": today(), f"t_{e.pk}": time}
        data |= {f"s_{x.pk}": "PRESENT" for x in section_of(e).enrollments} | {f"s_{e.pk}": status}
        if AttendanceSheet.objects.exists():
            data |= {"correcting": 1, "why": "Marked by mistake"}
        return self.client.post(reverse("attendance"), data)

    def go(self, page, pk, /, **data):
        return self.client.post(reverse(page, args=[pk]), data)

    def write(self, **data):
        base = {"category": "GENERAL", "en": "Hello {parent}", "te": "", "hi": "", "class": self.c1.pk}
        return self.client.post(reverse("compose"), base | data, follow=True)


class PrepareTests(Msg):
    def test_standard_templates_have_all_languages_and_same_fields(self):
        for row in rows():
            fields = [sorted(set(s.FIELD.findall(row[k]))) for k in ("en", "te", "hi")]
            self.assertTrue(fields[0] == fields[1] == fields[2], row["name"])
            self.assertTrue(set(fields[0]) <= s.KNOWN)
        self.assertEqual(MessageTemplate.objects.filter(approved_at__isnull=False).count(), len(list(rows())))

    def test_absence_is_drafted_once_in_parents_language_and_never_sent(self):
        e = self.child("te", due=False)
        for _ in range(3):
            self.absent(e)
        m = Message.objects.get()
        self.assertEqual((m.status, m.language, m.category), ("DRAFT", "te", "ATTENDANCE"))
        self.assertIn(e.student.name, m.text)
        self.assertIn("నమస్తే", m.text)
        self.assertNotIn("{", m.text)

    def test_correcting_a_mark_cancels_and_replaces(self):
        e = self.child(due=False)
        self.absent(e)
        self.absent(e, "LATE", "09:40")
        self.assertEqual(list(Message.objects.order_by("id").values_list("status", flat=True)), ["CANCELLED", "DRAFT"])
        self.assertIn("9:40 AM", Message.objects.first().text)
        self.absent(e, "PRESENT")
        self.assertFalse(waiting().exists())

    def test_fee_and_library_and_receipt(self):
        e = self.child()
        BookLoan.objects.create(enrollment=e, book="Atlas", due_on=today() - timedelta(days=3))
        SchoolSettings.objects.update(library_fine=2)
        self.client.get(reverse("messages"))
        self.client.get(reverse("messages") + "?check=1")
        texts = {m.template.kind: m.text for m in waiting()}
        self.assertEqual(set(texts), {"fee_due", "book_over"})
        self.assertIn("₹23,000", texts["fee_due"])
        self.assertIn("/pay/", texts["fee_due"])
        self.assertIn("₹6", texts["book_over"])
        fees.confirm_payment(Payment(enrollment=e, amount=23000), self.office)
        self.client.get(reverse("messages") + "?check=1")
        self.assertEqual({m.template.kind for m in waiting()}, {"fee_paid", "book_over"})

    def test_paid_just_before_sending_is_not_chased(self):
        e = self.child()
        s.prepare(mock.Mock(build_absolute_uri=lambda p: "http://t" + p), force=True)
        m = Message.objects.get()
        fees.confirm_payment(Payment(enrollment=e, amount=3000), self.office)
        r = self.go("message_send", m.pk)
        self.assertIn("₹20,000", unquote(r["Location"]))
        Message.objects.filter(pk=m.pk).update(status="FAILED")
        fees.confirm_payment(Payment(enrollment=e, amount=20000), self.office)
        self.go("message_send", m.pk)
        m.refresh_from_db()
        self.assertEqual(m.status, "CANCELLED")

    def test_edited_fee_message_with_old_amount_is_stopped(self):
        e = self.child()
        self.client.get(reverse("messages"))
        m = Message.objects.get()
        self.go("message", m.pk, text="Please pay ₹23,000", guardian=m.guardian_id)
        fees.confirm_payment(Payment(enrollment=e, amount=3000), self.office)
        self.assertEqual(self.go("message_send", m.pk)["Location"], reverse("message", args=[m.pk]))
        m.refresh_from_db()
        self.assertEqual((m.status, m.text), ("DRAFT", "Please pay ₹23,000"))
        self.assertEqual(m.events.get(what="Edited").old_text.count("₹23,000"), 1)


class SendTests(Msg):
    def test_by_hand_then_confirm(self):
        self.absent(self.child(due=False))
        m = Message.objects.get()
        r = self.go("message_send", m.pk)
        self.assertTrue(r["Location"].startswith("https://wa.me/919876543200?text="))
        m.refresh_from_db()
        self.assertEqual((m.status, m.sent_by), ("OPENED", self.office))
        self.assertFalse(self.go("message_send", m.pk)["Location"].startswith("https://wa.me"))  # second press
        self.go("message_answer", m.pk, sent="yes")
        m.refresh_from_db()
        self.assertEqual(m.status, "SENT")
        self.go("message_cancel", m.pk)
        m.refresh_from_db()
        self.assertEqual(m.status, "SENT")

    def test_who_may_send(self):
        self.absent(self.child(due=False))
        m = Message.objects.get()
        UserProfile.objects.filter(user=self.office).update(can_send=False)
        self.go("message_send", m.pk)
        UserProfile.objects.filter(user=self.office).update(can_send=True, message_categories=["LIBRARY"])
        self.assertEqual(self.go("message_send", m.pk).status_code, 404)
        self.assertEqual(self.client.get(reverse("attendance")).status_code, 302)
        for who in ("PARENT", None):
            self.client.force_login(self.users[who]) if who else self.client.logout()
            for name in ("messages", "compose", "templates", "message_reports", "library", "staff_list"):
                self.assertEqual(self.client.get(reverse(name)).status_code, 302)
            self.assertEqual(self.go("message_send", m.pk).status_code, 302)
        m.refresh_from_db()
        self.assertEqual(m.status, "DRAFT")

    def test_consent_optout_and_muted(self):
        e = self.child(consent=False, due=False)
        self.absent(e)
        m = Message.objects.get()
        self.go("message_send", m.pk)
        m.refresh_from_db()
        self.assertEqual(m.status, "DRAFT")
        g = m.guardian
        self.go("guardian_do", g.pk, do="consent", how="Admission form")
        g.refresh_from_db()
        self.assertEqual(g.problem("ATTENDANCE"), "")
        g.muted = ["GENERAL", "EMERGENCY"]
        self.assertTrue(g.problem("GENERAL"))
        self.assertEqual(g.problem("EMERGENCY"), "")
        self.go("guardian_do", g.pk, do="optout")
        g.refresh_from_db()
        self.assertTrue(g.problem("EMERGENCY"))

    def test_bulk_needs_review_and_confirmation(self):
        for lang in ("en", "te", "hi"):
            self.child(lang, due=False)
        self.child(consent=False, due=False)
        r = self.write(en="Hi {parent}", te="నమస్తే {parent}", hi="नमस्ते {parent}")
        batch = r.context["batch"]
        self.assertEqual(len(r.context["rows"]), 3)
        self.assertEqual({m.language for m in r.context["rows"]}, {"en", "te", "hi"})
        self.assertEqual(len(batch.skipped), 1)
        url = reverse("queue", args=[batch.pk])
        self.assertRedirects(self.client.get(url), reverse("group", args=[batch.pk]))
        self.go("group", batch.pk, count=3)               # box not ticked
        self.go("group", batch.pk, count=2, sure="on")    # list changed
        self.assertRedirects(self.client.get(url), reverse("group", args=[batch.pk]))
        self.go("group", batch.pk, count=3, sure="on")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(Message.objects.filter(status="DRAFT").count(), 3)  # approval alone sends nothing

    def test_same_form_and_same_text_are_not_repeated(self):
        self.child(due=False)
        key = "22222222-2222-4222-8222-222222222222"
        self.write(form_key=key)
        self.write(form_key=key)
        first = Message.objects.get()
        self.go("message_send", first.pk)
        self.write()
        second = Message.objects.exclude(pk=first.pk).get()
        self.assertFalse(self.go("message_send", second.pk)["Location"].startswith("https://wa.me"))
        self.assertTrue(self.go("message_send", second.pk, again=1)["Location"].startswith("https://wa.me"))

    def test_schedule_waits_and_is_never_sent_alone(self):
        self.child(due=False)
        when = timezone.localtime() + timedelta(hours=2)
        self.write(send_after=when.strftime("%Y-%m-%dT%H:%M"))
        m = Message.objects.get()
        self.assertEqual((m.status, waiting().count()), ("SCHEDULED", 0))
        Message.objects.update(send_after=timezone.now() - timedelta(minutes=1))
        self.client.get(reverse("messages") + "?check=1")
        m.refresh_from_db()
        self.assertEqual((m.status, waiting().count()), ("SCHEDULED", 1))
        self.assertContains(self.write(send_after="2020-01-01T10:00"), "in the future")

    def test_unfilled_field_and_fee_fields_are_stopped(self):
        self.child(due=False)
        self.write(en="Bus at {time}")
        self.assertIn("{time}", s.problem(Message.objects.get()))
        self.assertContains(self.write(en="See {link}"), "only in fee messages")

    def test_attachment(self):
        self.child(due=False)
        self.write(file=SimpleUploadedFile("a.pdf", b"<script>"))
        self.assertFalse(Message.objects.exists())
        self.write(file=SimpleUploadedFile("Circular 1.pdf", b"%PDF-1.4 hi"))
        text = Message.objects.get().text
        r = self.client.get(text[text.index("/notice/"):])
        self.assertEqual((r.content, r["Content-Type"]), (b"%PDF-1.4 hi", "application/pdf"))


@override_settings(**API)
class BusinessTests(Msg):
    def hook(self, value, key=b"secret"):
        body = json.dumps({"entry": [{"changes": [{"value": value}]}]}).encode()
        sign = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
        return self.client.post(reverse("whatsapp_webhook"), body, content_type="application/json", headers={"X-Hub-Signature-256": sign}).status_code

    def ready(self):
        MessageTemplate.objects.filter(kind="absent").update(meta_name="student_absent")
        SchoolSettings.objects.update(message_cost="0.125")
        self.absent(self.child("hi", due=False))
        return Message.objects.get()

    def test_template_send_and_delivery_reports(self):
        m = self.ready()
        with answer() as call:
            self.go("message_send", m.pk)
            self.go("message_send", m.pk)
        self.assertEqual(call.call_count, 1)
        sent = json.loads(call.call_args[0][0].data)["template"]
        self.assertEqual((sent["name"], sent["language"]["code"]), ("student_absent", "hi"))
        self.assertEqual(sent["components"][0]["parameters"][1]["text"], m.student.name)
        m.refresh_from_db()
        self.assertEqual((m.status, str(m.cost)), ("PENDING", "0.125"))
        self.assertEqual(self.hook({"statuses": [{"id": "wamid.1", "status": "read"}]}, b"wrong"), 403)
        self.hook({"statuses": [{"id": "wamid.1", "status": "delivered"}]})
        self.hook({"statuses": [{"id": "wamid.1", "status": "sent"}]})  # late report
        m.refresh_from_db()
        self.assertEqual(m.status, "DELIVERED")

    def test_edited_text_needs_a_recent_reply(self):
        m = self.ready()
        self.go("message", m.pk, text="My own words", guardian=m.guardian_id)
        with answer() as call:
            self.go("message_send", m.pk)
            self.assertEqual(call.call_count, 0)
            self.hook({"messages": [{"id": "in.1", "from": "91" + m.guardian.phone, "type": "text", "text": {"body": "Hello"}}]})
            self.go("message_send", m.pk)
        self.assertEqual(json.loads(call.call_args[0][0].data)["text"]["body"], "My own words")
        self.assertEqual(Reply.objects.get().student, m.student)

    def test_failure_retry_and_stop(self):
        m = self.ready()
        bad = urllib.error.HTTPError("u", 400, "x", {}, io.BytesIO(b'{"error":{"message":"Bad number"}}'))
        with mock.patch("comms.services.urllib.request.urlopen", side_effect=bad):
            self.go("message_send", m.pk)
        m.refresh_from_db()
        self.assertEqual((m.status, "Bad number" in m.error), ("FAILED", True))
        with answer():
            self.go("message_send", m.pk)
        m.refresh_from_db()
        self.assertEqual((m.status, m.attempts), ("PENDING", 2))
        self.hook({"messages": [{"id": "in.2", "from": "91" + m.guardian.phone, "type": "text", "text": {"body": "stop"}}]})
        self.assertTrue(Guardian.objects.get().opted_out_at)

    def test_webhook_check(self):
        url = reverse("whatsapp_webhook") + "?hub.challenge=77&hub.verify_token="
        self.assertEqual(self.client.get(url + "v").content, b"77")
        self.assertEqual(self.client.get(url + "bad").status_code, 403)
        with override_settings(WHATSAPP_VERIFY_TOKEN="", WHATSAPP_APP_SECRET=""):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.hook({}, b""), 403)


class PeopleTests(Msg):
    def form(self, **kw):
        return {"name": "Sita", "relation": "Mother", "phone": "9123456780", "language": "te"} | kw

    def test_second_contact_becomes_main(self):
        e = self.child(due=False)
        self.go("guardian_new", e.student_id, **self.form())
        self.assertEqual(e.student.guardians.count(), 2)
        g = e.student.guardians.get(name="Sita")
        self.go("guardian_edit", g.pk, **self.form(is_primary="on"))
        e.student.refresh_from_db()
        self.assertEqual((e.student.phone, e.student.guardians.get(is_primary=True)), ("9123456780", g))

    def test_new_number_loses_consent(self):
        g = self.child(due=False).student.guardians.get()
        self.go("guardian_edit", g.pk, **self.form(is_primary="on"))
        g.refresh_from_db()
        self.assertIsNone(g.consent_at)

    def test_number_check(self):
        g = self.child(due=False).student.guardians.get()
        self.assertIn("wa.me", self.go("guardian_do", g.pk, do="code")["Location"])
        code = Guardian.objects.get().code
        self.go("guardian_do", g.pk, do="check", code="0" if code != "0" else "1")
        self.assertIsNone(Guardian.objects.get().verified_at)
        self.go("guardian_do", g.pk, do="check", code=code)
        self.assertTrue(Guardian.objects.get().verified_at)

    def test_custom_template_needs_approval_for_others(self):
        data = {"category": "GENERAL", "name": "Mine", "en": "Hi {parent}"}
        self.client.post(reverse("template_new"), data | {"en": "{nonsense}"})
        self.client.post(reverse("template_new"), data)
        t = MessageTemplate.objects.get(name="Mine")
        self.assertIsNone(t.approved_at)
        other = User.objects.create_user("o", password="x")
        UserProfile.objects.create(user=other, role="STAFF", message_categories=["GENERAL"])
        self.client.force_login(other)
        self.assertNotContains(self.client.get(reverse("templates")), "Mine")
        self.client.post(reverse("templates"), {"template": t.pk})  # not an admin
        self.client.force_login(self.users["ADMIN"])
        self.client.post(reverse("templates"), {"template": t.pk})
        self.client.force_login(other)
        self.assertContains(self.client.get(reverse("templates")), "Mine")

    def test_staff_logins(self):
        self.client.force_login(self.users["ADMIN"])
        r = self.client.post(reverse("staff_list"), {"first_name": "Anu", "username": "anu", "role": "STAFF", "categories": ["ATTENDANCE"], "is_active": "on"}, follow=True)
        self.assertContains(r, "shown only once")
        u = User.objects.get(username="anu")
        self.assertEqual((u.profile.message_categories, u.profile.can_send, u.is_staff), (["ATTENDANCE"], False, False))
        self.client.force_login(u)
        self.assertRedirects(self.client.get(reverse("home")), reverse("messages"))
        self.assertEqual({self.client.get(reverse(n)).status_code for n in ("students", "payments", "dashboard", "library", "staff_list")}, {302})


class ReportTests(Msg):
    def test_reports_and_exports(self):
        e = self.child("te", due=False)
        self.write(en="=1+1 {parent}")
        m = Message.objects.get()
        self.go("message_send", m.pk)
        self.go("message_answer", m.pk, sent="no")
        self.assertContains(self.client.get(reverse("message_reports")), "Not sent from WhatsApp")
        for q in ("", f"?student={e.student_id}&category=GENERAL"):
            book = load_workbook(io.BytesIO(self.client.get(reverse("message_export", args=["xlsx"]) + q).content))
            self.assertEqual(book.sheetnames, ["By day", "By category", "By staff member", "Failed", "All messages"])
            cell = book["All messages"]["L2"]
            self.assertEqual((cell.data_type, cell.value[:4]), ("s", "=1+1"))
            self.assertTrue(self.client.get(reverse("message_export", args=["pdf"]) + q).content.startswith(b"%PDF"))
        for name in ("timeline",):
            self.assertContains(self.client.get(reverse(name, args=[e.student_id])), "Failed")
        for url in (reverse("message", args=[m.pk]), reverse("replies"), reverse("compose"), reverse("library"),
                    reverse("templates"), reverse("template_new"), reverse("guardian_new", args=[e.student_id])) :
            self.assertEqual(self.client.get(url).status_code, 200, url)
        for show in ("failed", "sent", "opened", "scheduled", "FEES"):
            self.assertEqual(self.client.get(reverse("messages") + "?show=" + show).status_code, 200)

    def test_fee_button(self):
        e = self.child()
        r = self.go("fee_draft", e.student_id)
        self.assertRedirects(r, reverse("message", args=[Message.objects.get().pk]))
        self.go("fee_draft", e.student_id)
        self.assertEqual(Message.objects.count(), 1)

    def test_attendance_dates(self):
        e = self.child(due=False)
        self.client.post(reverse("attendance"), {"room": section_of(e).pk, "date": today() - timedelta(days=1), f"s_{e.pk}": "ABSENT"})
        self.assertEqual((Attendance.objects.count(), Message.objects.count()), (1, 0))
