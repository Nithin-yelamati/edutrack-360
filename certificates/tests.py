import io
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

from academics.tests import School
from comms.models import BookLoan, Message
from fees.models import Payment, SchoolSettings, Student, UserProfile, today
from fees.receipts import fits
from fees.services import confirm_payment, dues_of

from . import services as s
from .models import Branch, Certificate, CertType, DeskSettings, IdCard, StudentInfo
from .pdf import CW, place

C = Certificate


class Desk(School):
    def setUp(self):
        super().setUp()
        for n, e in enumerate(self.a):
            StudentInfo.objects.create(student=e.student, dob=date(2012, 5, n + 1), father="Ravi", mother="Sita", admitted_on=date(2020, 6, 10), admitted_class="1", name_te="ఆశ", name_hi="आशा")
        self.e, self.st = self.a[0], self.a[0].student
        self.bon, self.tc = CertType.objects.get(code="BON"), CertType.objects.get(code="TC")
        self.clerk = self.users["ACCOUNTANT"]
        self.level(self.clerk, 2)

    def level(self, user, n):
        UserProfile.objects.filter(user=user).update(certificates=n)

    def make(self, kind=None, student=None, language="en", **values):
        return s.start(kind or self.bon, student or self.st, language, {"purpose": "a bank account", "reason": "Moving", "last_attended": "23-04-2026"} | values, self.clerk)

    def issued(self, kind=None, student=None, **values):
        cert = s.submit(self.make(kind, student, **values), self.clerk)
        if cert.status == C.PENDING:
            cert = s.approve(cert, self.admin, "test" if cert.is_tc else "")
        return s.issue(cert, self.clerk)

    def clear(self, student):
        for e in student.enrollments.all():
            if dues_of(e).balance:
                confirm_payment(Payment(enrollment=e, amount=dues_of(e).balance), self.admin)

    def do(self, cert, step, user=None, **data):
        self.client.force_login(user or self.clerk)
        r = self.client.post(reverse("certificate_step", args=[cert.pk]), {"do": step} | data, follow=True)
        cert.refresh_from_db()
        return r

    def text(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        return " ".join(PdfReader(io.BytesIO(r.content)).pages[0].extract_text().split())


class CertificateTests(Desk):
    def test_every_standard_design_prints_in_every_language(self):
        self.client.force_login(self.admin)
        for kind in CertType.objects.all():
            for lang in ("en", "te", "hi"):
                cert = s.start(kind, self.a[1].student, lang, {k: "10-10-2026" if k in s.DATES else "abc" for k in s.MANUAL}, self.admin)
                self.assertEqual(s.compose(cert)[2], [], (kind, lang))
                self.assertTrue(fits(s.compose(cert)[1]))
                self.assertEqual(len(PdfReader(io.BytesIO(self.client.get(reverse("certificate_pdf", args=[cert.pk])).content)).pages), 1)
                cert.delete()

    def test_fills_and_numbers(self):
        a, b = self.issued(), self.issued(student=self.a[1].student)
        year = self.year.name
        self.assertEqual((a.number, b.number), (f"MAIN/BON/{year}/0001", f"MAIN/BON/{year}/0002"))
        self.assertIn(self.st.name, a.text)
        self.assertIn("01-05-2012 (One May Two Thousand Twelve)", a.text)
        self.client.force_login(self.clerk)
        text = self.text(reverse("certificate_pdf", args=[a.pk]))
        self.assertIn(a.number, text)
        self.assertIn(a.code, text)
        self.assertNotIn("DRAFT", text)
        self.assertIn("ఆశ", s.compose(self.make(language="te"))[1])

    def test_missing_details_stop_it(self):
        StudentInfo.objects.filter(student=self.st).update(dob=None)
        cert = self.make()
        with self.assertRaisesMessage(s.DeskError, "date of birth"):
            s.submit(cert, self.clerk)
        self.client.force_login(self.clerk)
        self.assertIn("DRAFT", self.text(reverse("certificate_pdf", args=[cert.pk])))

    def test_issued_record_cannot_be_changed(self):
        cert = self.issued()
        old = cert.text
        cert.text = "Something else"
        with self.assertRaises(ValidationError):
            cert.save()
        with self.assertRaises(ValidationError):
            C.objects.get(pk=cert.pk).delete()
        self.client.post(reverse("certificate", args=[cert.pk]), {"purpose": "x"})
        Student.objects.filter(pk=self.st.pk).update(name="New Name")
        CertType.objects.update(en="changed")
        cert.refresh_from_db()
        self.assertEqual((cert.text, cert.intact), (old, True))
        url = reverse("verify_certificate", args=[cert.token])
        self.assertContains(self.client.get(url), "Valid")
        C.objects.filter(pk=cert.pk).update(text="edited in the database")
        self.assertContains(self.client.get(url), "does not match")

    def test_steps_and_permissions(self):
        cert = self.make(CertType.objects.get(code="CON"))
        self.do(cert, "issue")
        self.assertEqual(cert.status, C.DRAFT)
        self.do(cert, "submit")
        self.do(cert, "approve")  # the office may not approve
        self.assertEqual(cert.status, C.PENDING)
        self.do(cert, "back", self.admin, why="Check the name")
        self.assertEqual(cert.status, C.DRAFT)
        self.do(cert, "submit")
        self.do(cert, "approve", self.admin)
        self.level(self.clerk, 1)
        self.do(cert, "issue")
        self.assertEqual(cert.status, C.APPROVED)
        self.level(self.clerk, 2)
        self.do(cert, "issue")
        self.do(cert, "issue")
        self.assertEqual((cert.status, cert.approved_by, cert.issued_by), (C.ISSUED, self.admin, self.clerk))
        self.do(cert, "cancel", why="x")
        self.assertEqual(cert.status, C.ISSUED)
        self.level(self.clerk, 0)
        for name in ("certificates", "certificate_new", "id_cards", "student_details", "certificate_designs", "desk_settings"):
            self.client.force_login(self.clerk)
            self.assertEqual(self.client.get(reverse(name)).status_code, 302, name)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("certificate_pdf", args=[cert.pk])).status_code, 302)

    def test_verify_by_number_needs_the_code(self):
        cert, url = self.issued(), reverse("verify")
        self.client.logout()
        self.assertContains(self.client.get(url, {"number": cert.number, "code": "AAAAAAAA"}), "No certificate has")
        self.assertRedirects(self.client.get(url, {"number": cert.number.lower(), "code": cert.code.lower()}), reverse("verify_certificate", args=[cert.token]))
        self.assertEqual(self.client.get(reverse("verify_certificate", args=["nope"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("verify_certificate", args=[self.make().token])).status_code, 404)  # a draft

    def test_many_at_once(self):
        ach = CertType.objects.get(code="ACH")
        self.client.force_login(self.clerk)
        self.client.post(reverse("certificate_new"), {"type": ach.pk, "language": "en", "class": self.c1.pk, "event": "Games", "position": "First", "event_date": "2026-11-14"})
        ids = list(C.objects.values_list("pk", flat=True))
        self.assertEqual(len(ids), 4)
        for step in ("submit", "issue"):
            self.client.post(reverse("certificates_selected"), {"c": ids, "do": step})
        self.assertEqual(C.objects.filter(status=C.ISSUED).values("number").distinct().count(), 4)
        self.assertIn("14-11-2026", C.objects.first().text)
        pdf = self.client.post(reverse("certificates_selected"), {"c": ids, "do": "print"})
        self.assertEqual(len(PdfReader(io.BytesIO(pdf.content)).pages), 4)
        self.assertTrue(self.client.get(reverse("certificate_register", args=["pdf"])).content.startswith(b"%PDF"))
        sheet = load_workbook(io.BytesIO(self.client.get(reverse("certificate_register", args=["xlsx"])).content)).active
        self.assertEqual(sheet.max_row, 5)

    def test_branch_has_its_own_numbers_and_name(self):
        Branch.first()
        b = Branch.objects.create(name="Second Campus", code="B2", address="Miyapur")
        StudentInfo.objects.filter(student=self.st).update(branch=b)
        cert = self.issued()
        self.assertTrue(cert.number.startswith("B2/BON/") and cert.number.endswith("/0001"))
        self.assertTrue(self.issued(student=self.a[1].student).number.endswith("/0001"))
        self.client.force_login(self.clerk)
        self.assertIn("Second Campus", self.text(reverse("certificate_pdf", args=[cert.pk])))

    def test_design_form_and_preview(self):
        self.client.force_login(self.admin)
        data = {"name": "Library card", "code": "LIB", "title_en": "Library", "en": "{student} {wrong}", "border": "MUGGU", "color": "#112233", "align": "CENTER", "title_size": 20, "text_size": 12}
        self.assertContains(self.client.post(reverse("certificate_design_new"), data), "{wrong}")
        self.client.post(reverse("certificate_design_new"), data | {"en": "Father :: {father}\nHello {student}"})
        self.assertTrue(CertType.objects.filter(code="LIB").exists())
        for extra in ({}, {"color": "red;", "border": "zzz", "title_size": "9999", "show": "xx"}):
            self.assertTrue(self.client.post(reverse("design_preview"), data | extra).content.startswith(b"%PDF"))


class TransferTests(Desk):
    def test_clearance(self):
        SchoolSettings.load()
        SchoolSettings.objects.update(library_fine=2)
        BookLoan.objects.create(enrollment=self.e, book="Atlas", due_on=today())
        late = BookLoan.objects.create(enrollment=self.e, book="Old", due_on=today() - timedelta(days=5), returned_on=today())
        cert = s.submit(self.make(self.tc), self.clerk)
        self.assertEqual(len(s.blocked(cert)), 5)
        r = self.do(cert, "approve", self.admin)
        self.assertIn("Atlas", self.said(r))
        self.assertEqual(cert.status, C.PENDING)
        self.clear(self.st)
        BookLoan.objects.filter(book="Atlas").update(returned_on=today())
        BookLoan.objects.filter(pk=late.pk).update(fine_paid=True)
        C.objects.filter(pk=cert.pk).update(checks=DeskSettings.load().checks)
        cert.refresh_from_db()
        self.assertEqual(s.blocked(cert), [])
        self.do(cert, "approve", self.admin)
        self.assertEqual((cert.status, cert.override), (C.APPROVED, ""))
        self.do(cert, "issue")
        self.assertIn("Fees and library dues :: Nil", cert.text)
        self.st.refresh_from_db()
        self.assertFalse(self.st.active)

    def test_override_is_recorded_and_left_student_rules(self):
        s.make_cards([self.e], [], self.year, self.admin)
        cert = self.issued(self.tc)
        self.assertTrue(cert.events.filter(what__contains="without clearance: test").exists())
        self.assertEqual(IdCard.objects.get().status, IdCard.CANCELLED)
        with self.assertRaises(s.DeskError):
            self.make(self.tc)
        self.st.refresh_from_db()
        with self.assertRaisesMessage(s.DeskError, "left the school"):
            self.make(self.bon)
        self.assertTrue(self.issued(CertType.objects.get(code="STU")).number)  # old students can still get this

    def test_reissue_and_cancel(self):
        first = self.issued(self.tc)
        new = s.reissue(first, self.clerk, "Name spelt wrongly")
        with self.assertRaises(s.DeskError):
            s.reissue(first, self.clerk, "again")
        new = s.issue(s.approve(s.submit(new, self.clerk), self.admin, "same"), self.clerk)
        first.refresh_from_db()
        self.assertEqual((first.status, new.replaces, first.intact), (C.REISSUED, first, True))
        self.assertNotEqual(first.number, new.number)
        self.assertContains(self.client.get(reverse("verify_certificate", args=[first.token])), "Do not accept this copy")
        self.do(new, "cancel", self.admin, why="Did not leave", studying="on")
        self.st.refresh_from_db()
        self.assertEqual((new.status, self.st.active), (C.CANCELLED, True))
        self.assertContains(self.client.get(reverse("verify_certificate", args=[new.token])), "cancelled")
        self.client.force_login(self.clerk)
        self.assertIn("CANCELLED", self.text(reverse("certificate_pdf", args=[new.pk])))


class ParentTests(Desk):
    def setUp(self):
        super().setUp()
        self.parent = self.users["PARENT"]
        Student.objects.filter(pk=self.st.pk).update(parent=self.parent)
        self.url = reverse("child_certificates", args=[self.e.pk])

    def test_ask_follow_and_download(self):
        self.client.force_login(self.parent)
        for _ in range(2):
            self.client.post(self.url, {"type": self.bon.pk, "language": "te", "purpose": "Passport"})
        cert = C.objects.get()
        self.assertEqual((cert.status, cert.values["purpose"], cert.language), (C.REQUESTED, "Passport", "te"))
        self.assertContains(self.client.get(self.url), "Pending")
        pdf = reverse("child_certificate_pdf", args=[self.e.pk, cert.pk])
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.client.post(self.url, {"type": CertType.objects.get(code="ACH").pk, "purpose": "x"})  # parents cannot ask for this kind
        self.assertEqual(C.objects.count(), 1)
        self.do(cert, "submit")
        self.do(cert, "issue")
        m = Message.objects.get()
        self.assertEqual((m.status, m.source), ("DRAFT", f"cert:{cert.pk}"))
        self.assertIn("Bonafide certificate", m.text)
        self.client.force_login(self.parent)
        self.assertContains(self.client.get(self.url), "Ready")
        self.assertTrue(self.client.get(pdf).content.startswith(b"%PDF"))
        self.assertEqual(self.client.get(reverse("child_certificates", args=[self.a[1].pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("certificate_pdf", args=[cert.pk])).status_code, 302)

    def test_tc_is_collected_and_former_child_stays_visible(self):
        cert = self.issued(self.tc)
        self.client.force_login(self.parent)
        self.assertContains(self.client.get(self.url), "Collect it from the office")
        self.assertEqual(self.client.get(reverse("child_certificate_pdf", args=[self.e.pk, cert.pk])).status_code, 404)
        self.assertContains(self.client.get(reverse("my_fees")), "Children who have left")


class CardTests(Desk):
    def test_make_print_and_replace(self):
        self.client.force_login(self.admin)
        url = reverse("id_cards")
        r = self.client.post(url, {"what": "all", "sides": "both", "new": "on"})
        self.assertEqual((len(PdfReader(io.BytesIO(r.content)).pages), IdCard.objects.count()), (2, 4))
        self.assertEqual(self.client.post(url, {"what": "all", "new": "on"}).status_code, 302)
        self.client.post(url, {"what": "all"})
        self.assertEqual(IdCard.objects.count(), 4)
        self.client.post(url, {"what": "staff"})
        self.assertEqual(IdCard.objects.filter(staff__isnull=False).count(), 5)  # admin, accountant, three teachers
        old = IdCard.objects.filter(student=self.st).get()
        self.client.post(reverse("id_card_replace", args=[old.pk]), {"why": "Lost"})
        old.refresh_from_db()
        new = old.replaced_by
        self.assertEqual((old.status, new.status, old.number == new.number), ("REPLACED", "ACTIVE", False))
        self.client.logout()
        self.assertContains(self.client.get(reverse("verify_card", args=[new.token])), "Valid ID card")
        self.assertContains(self.client.get(reverse("verify_card", args=[old.token])), "no longer valid")
        type(self.year).objects.update(end_date=today() - timedelta(days=1))
        self.assertContains(self.client.get(reverse("verify_card", args=[new.token])), "no longer valid")

    def test_pages(self):
        cert = self.issued()
        self.client.force_login(self.admin)
        self.ok(*[reverse(n) for n in ("certificates", "certificate_new", "certificate_designs", "certificate_design_new", "desk_settings", "student_details", "id_cards", "verify")],
                reverse("certificate", args=[cert.pk]), reverse("certificate_design", args=[self.tc.pk]), reverse("student_info", args=[self.st.pk]),
                reverse("branch", args=[Branch.first().pk]), reverse("staff_info", args=[self.clerk.pk]), reverse("id_cards") + "?q=Child")
        self.assertEqual(self.client.get(reverse("staff_info", args=[self.users["PARENT"].pk])).status_code, 404)

    def test_details_sheet(self):
        self.client.force_login(self.clerk)
        url, no = reverse("student_details"), self.st.admission_no

        def send(*rows):
            book, out = Workbook(), io.BytesIO()
            for row in (("Admission no", "Date of birth", "Blood group", "Mother"), *rows):
                book.active.append(row)
            book.save(out)
            return self.said(self.client.post(url, {"book": SimpleUploadedFile("d.xlsx", out.getvalue())}, follow=True))
        self.assertIn("Row 3", send((no, "02-03-2013", "o+", ""), ("ZZ", "", "", "")))
        self.assertEqual(StudentInfo.objects.get(student=self.st).dob, date(2012, 5, 1))
        self.assertIn("Row 2", send((no, "31-02-2013", "", "")))
        send((no, "02-03-2013", "o+", ""))
        x = StudentInfo.objects.get(student=self.st)
        self.assertEqual((x.dob, x.blood, x.mother, x.father), (date(2013, 3, 2), "O+", "Sita", "Ravi"))
        self.assertEqual(self.client.get(reverse("details_sheet")).status_code, 200)

    def test_extra_details(self):
        DeskSettings.objects.update_or_create(pk=1, defaults={"extra_fields": "Mother tongue"})
        self.client.force_login(self.admin)
        self.client.post(reverse("student_info", args=[self.st.pk]), {"dob": "2012-05-01", "x1": "Telugu"})
        kind = CertType.objects.create(name="Extra", code="EXT", en="{student} speaks {x1}")
        self.assertIn("speaks Telugu", s.compose(self.make(kind))[1])


class LayoutTests(SimpleTestCase):
    def test_backs_line_up_when_the_sheet_is_turned(self):
        for n in range(8):
            (x, y), (bx, by) = place(n), place(n, True)
            self.assertEqual(y, by)
            self.assertAlmostEqual(x + bx + CW, 595.2756, places=2)

    def test_letters_the_pdf_can_print(self):
        self.assertTrue(fits("Asha ఆశ आशा ₹1,200"))
        self.assertFalse(fits("Asha 中"))
