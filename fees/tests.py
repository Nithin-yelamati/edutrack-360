from datetime import date, timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from . import services as s
from .models import (
    AcademicYear, Enrollment, FeeCategory, FeeItem, FeeStructure, InstallmentPlan, Payment,
    SchoolClass, SchoolSettings, Student, StudentFee, UserProfile, today,
)
from .templatetags.money import inr, words


class Base(TestCase):
    def setUp(self):
        start = date(2026, 6, 10)
        self.year = AcademicYear.objects.create(name="2026-27", start_date=start, end_date=date(2027, 4, 23), is_current=True)
        self.c1, self.c2 = (SchoolClass.objects.create(name=n, order=i) for i, n in enumerate("12"))
        make = lambda n, **k: FeeCategory.objects.create(name=n, **k)
        self.tuition, self.books = make("Tuition", order=1), make("Books", billing="ONCE", order=2)
        self.bus = make("Transport", compulsory=False, order=3)
        self.admission = make("Admission", billing="ONCE", new_only=True, order=0)
        self.fs = {}
        for c in (self.c1, self.c2):
            st = self.fs[c] = FeeStructure.objects.create(year=self.year, school_class=c)
            for cat, amount, must in ((self.tuition, 20000, True), (self.books, 3000, True), (self.bus, 11000, False), (self.admission, 5000, True)):
                FeeItem.objects.create(structure=st, category=cat, amount=amount, compulsory=must)
        self.plans = {k: s.create_plan(self.year, n, k) for k, n in InstallmentPlan.FREQUENCIES[:4]}
        school = SchoolSettings.load()
        school.upi_id = "school@bank.example"
        school.save()
        self.users = {}
        for role in ("ADMIN", "ACCOUNTANT", "PARENT"):
            u = self.users[role] = User.objects.create_user(role.lower(), password="x")
            UserProfile.objects.create(user=u, role=role)

    def enroll(self, plan="TERM", **kw):
        n = Student.objects.count()
        st = Student.objects.create(admission_no=f"A{n}", name=f"Child {n}", parent_name="P", phone=f"98765432{n:02d}")
        e = Enrollment.objects.create(student=st, year=self.year, school_class=self.c1, structure=self.fs[self.c1], plan=self.plans[plan], **kw)
        s.generate_schedule(e)
        return e

    def pay(self, e, amount, **kw):
        return s.confirm_payment(Payment(enrollment=e, amount=amount, **kw))

    def amounts(self, e):
        return [i.amount for i in e.installments.all()]


class ScheduleTests(Base):
    def test_every_plan_adds_up(self):
        for key, count in (("YEARLY", 1), ("HALF", 2), ("TERM", 3), ("MONTHLY", 11)):
            e = self.enroll(key)
            self.assertEqual(len(self.amounts(e)), count)
            self.assertEqual(sum(self.amounts(e)), 23000)
            self.assertTrue(all(self.year.start_date <= i.due_date <= self.year.end_date for i in e.installments.all()))

    def test_split_never_loses_a_rupee(self):
        for amount in (1, 7, 100, 99999):
            for shares in ([1], [40, 30, 30], [1] * 11):
                self.assertEqual(sum(s.split(amount, shares)), amount)

    def test_new_admission_and_optional_and_custom(self):
        self.assertEqual(sum(self.amounts(self.enroll(is_new=True))), 28000)
        e = self.enroll()
        StudentFee.objects.create(enrollment=e, category=self.bus)
        StudentFee.objects.create(enrollment=e, category=self.tuition, amount=15000)
        s.generate_schedule(e)
        self.assertEqual(sum(self.amounts(e)), 15000 + 3000 + 11000)

    def test_mid_year_joining(self):
        monthly = self.enroll("MONTHLY", joined_on=date(2026, 11, 20))
        self.assertEqual(monthly.installments.count(), 6)  # November to April
        self.assertGreaterEqual(monthly.installments.first().due_date, date(2026, 11, 20))
        self.assertEqual(sum(self.amounts(self.enroll("TERM", joined_on=date(2026, 11, 20)))), 23000)


class PaymentTests(Base):
    def test_dues_move_with_the_date(self):
        e = self.enroll()
        first, second = list(e.installments.all())[:2]
        due = lambda d: s.with_dues(Enrollment.objects.filter(pk=e.pk), d).get().due_now
        self.assertEqual(due(first.due_date - timedelta(1)), 0)
        self.assertEqual(due(first.due_date), first.amount)
        self.assertEqual(due(second.due_date), first.amount + second.amount)

    def test_oldest_first_and_frozen_receipt(self):
        e = self.enroll()
        p = self.pay(e, 10000)
        self.assertEqual(sum(l["amount"] for l in p.breakdown), 10000)
        self.assertEqual(p.balance_after, 13000)
        a, b, c = e.installments.all()
        self.assertEqual((a.balance, b.paid, c.paid), (0, 10000 - a.amount, 0))
        before = p.breakdown
        e.plan = self.plans["MONTHLY"]
        e.save()
        s.generate_schedule(e)
        p.refresh_from_db()
        self.assertEqual(p.breakdown, before)
        self.assertEqual(s.dues_of(e).paid_total, 10000)

    def test_overpay_blocked_and_cancel_restores(self):
        e = self.enroll()
        with self.assertRaises(s.FeeError):
            self.pay(e, 23001)
        p = self.pay(e, 23000)
        self.assertEqual(s.dues_of(e).balance, 0)
        s.cancel_payment(p, self.users["ADMIN"], "Cheque bounced")
        self.assertEqual(s.dues_of(e).balance, 23000)
        with self.assertRaises(s.FeeError):
            s.cancel_payment(p, self.users["ADMIN"], "again")

    def test_receipt_numbers_run_on(self):
        e = self.enroll()
        self.assertEqual([self.pay(e, 100).receipt_no[-5:] for _ in range(3)], ["00001", "00002", "00003"])

    def test_same_form_twice_saves_once(self):
        e = self.enroll()
        self.client.force_login(self.users["ACCOUNTANT"])
        data = {"amount": 500, "mode": "CASH", "paid_on": today(), "form_key": "11111111-1111-4111-8111-111111111111"}
        for _ in range(2):
            self.client.post(reverse("collect", args=[e.student_id]), data)
        self.assertEqual(Payment.objects.count(), 1)

    def test_settings_save_keeps_receipt_counter(self):
        e = self.enroll()
        self.pay(e, 100)
        self.client.force_login(self.users["ADMIN"])
        self.client.post(reverse("school_settings"), {"name": "X", "receipt_prefix": "X", "reminder_language": "te", "library_fine": 2, "message_cost": 0})
        self.assertEqual(SchoolSettings.load().last_receipt, 1)


class PayLinkTests(Base):
    def setUp(self):
        super().setUp()
        self.e = self.enroll()
        self.url = reverse("pay", args=[self.e.token])

    def test_upi_link_has_the_amount(self):
        q = parse_qs(urlsplit(s.upi_link(self.e, 9666)).query)
        self.assertEqual((q["pa"], q["am"], q["cu"]), (["school@bank.example"], ["9666.00"], ["INR"]))

    def test_qr(self):
        qr = reverse("pay_qr", args=[self.e.token])
        self.assertContains(self.client.get(qr + "?amount=500"), "<svg")
        for bad in ("", "0", "-5", "23001", "abc"):
            self.assertEqual(self.client.get(qr + "?amount=" + bad).status_code, 404)
        self.assertEqual(self.client.get(reverse("pay", args=["bad"])).status_code, 404)

    def test_claim_waits_for_approval(self):
        data = {"amount": 1000, "reference": "123456789012"}
        self.client.post(self.url, data)
        p = Payment.objects.get()
        self.assertEqual((p.status, s.dues_of(self.e).paid_total), ("PENDING", 0))
        self.assertContains(self.client.post(self.url, data), "already been used")
        self.client.force_login(self.users["ACCOUNTANT"])
        for _ in range(2):
            self.client.post(reverse("payment_approve", args=[p.pk]))
        self.assertEqual(s.dues_of(self.e).paid_total, 1000)
        pdf = self.client.get(reverse("pay_receipt", args=[self.e.token, p.pk]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_other_childs_receipt_is_hidden(self):
        p = self.pay(self.enroll(), 100)
        self.assertEqual(self.client.get(reverse("pay_receipt", args=[self.e.token, p.pk])).status_code, 404)
        self.client.force_login(self.users["PARENT"])
        self.assertEqual(self.client.get(reverse("receipt", args=[p.pk])).status_code, 404)


class AccessTests(Base):
    PAGES = ["dashboard", "students", "student_new", "payments", "export_dues", "export_payments"]
    ADMIN_PAGES = ["setup", "categories", "plans", "years", "school_settings", "activity"]

    def codes(self, names):
        return {self.client.get(reverse(n)).status_code for n in names}

    def test_roles(self):
        e = self.enroll()
        self.pay(e, 100)
        self.assertEqual(self.codes(self.PAGES + self.ADMIN_PAGES + ["my_fees"]), {302})
        self.client.force_login(self.users["PARENT"])
        self.assertEqual(self.codes(self.PAGES + self.ADMIN_PAGES), {302})
        self.assertEqual(self.codes(["my_fees", "landing"]), {200})
        self.client.force_login(self.users["ACCOUNTANT"])
        self.assertEqual(self.codes(self.PAGES), {200})
        self.assertEqual(self.codes(self.ADMIN_PAGES), {302})
        self.client.post(reverse("payment_cancel", args=[Payment.objects.get().pk]), {"reason": "x"})
        self.assertEqual(Payment.objects.get().status, "CONFIRMED")
        self.client.force_login(self.users["ADMIN"])
        self.assertEqual(self.codes(self.PAGES + self.ADMIN_PAGES), {200})
        for name, pk in (("student", e.student_id), ("student_edit", e.student_id), ("structure", self.fs[self.c1].pk),
                         ("plan", self.plans["TERM"].pk), ("category_edit", self.bus.pk)):
            self.assertEqual(self.client.get(reverse(name, args=[pk])).status_code, 200, name)


class OfficeTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.users["ADMIN"])

    def test_add_student_makes_schedule(self):
        r = self.client.post(reverse("student_new"), {
            "s-name": "Asha", "s-admission_no": "N1", "s-parent_name": "Ravi", "s-phone": "9876500000", "s-language": "te", "s-consent": "on",
            "e-school_class": self.c1.pk, "e-section": "A", "e-plan": self.plans["HALF"].pk, "e-is_new": "on"})
        e = Enrollment.objects.get(student__name="Asha")
        self.assertRedirects(r, reverse("student", args=[e.student_id]))
        self.assertEqual(sum(self.amounts(e)), 28000)
        g = e.student.guardians.get()
        self.assertEqual((g.phone, g.language, g.is_primary, bool(g.consent_at)), ("9876500000", "te", True, True))
        self.client.post(reverse("student_fees_save", args=[e.student_id]), {f"on_{self.bus.pk}": "on", f"amount_{self.books.pk}": "0"})
        self.assertEqual(sum(self.amounts(e)), 28000 + 11000 - 3000)

    def test_changing_class_fees_updates_students(self):
        e = self.enroll()
        self.client.post(reverse("structure", args=[self.fs[self.c1].pk]), {f"amount_{self.tuition.pk}": 30000, f"type_{self.tuition.pk}": "yes"})
        self.assertEqual(sum(self.amounts(e)), 30000)

    def test_changing_plan_shares_updates_students(self):
        e, plan = self.enroll(), self.plans["TERM"]
        data = {"slots-TOTAL_FORMS": 3, "slots-INITIAL_FORMS": 3}
        for i, (slot, share) in enumerate(zip(plan.slots.all(), (50, 25, 25))):
            data |= {f"slots-{i}-id": slot.pk, f"slots-{i}-label": slot.label, f"slots-{i}-due_date": slot.due_date, f"slots-{i}-share": share}
        self.client.post(reverse("plan", args=[plan.pk]), data)
        self.assertEqual(self.amounts(e), [13000, 5000, 5000])

    def test_new_year(self):
        e = self.enroll()
        StudentFee.objects.create(enrollment=e, category=self.bus)
        self.client.post(reverse("years"), {"name": "2027-28", "start_date": "2027-06-10", "end_date": "2028-04-23",
                                            "copy_from": self.year.pk, "increase": 10, "promote": "on"})
        new = Enrollment.objects.get(year__name="2027-28")
        self.assertEqual((new.school_class, new.is_new), (self.c2, False))
        self.assertEqual(sum(self.amounts(new)), 22000 + 3300 + 12100)
        self.assertEqual(new.installments.first().due_date, date(2027, 6, 10))
        self.assertContains(self.client.get(reverse("student", args=[e.student_id])), "still unpaid from 2026-27")

    def test_parent_login_is_shared_by_siblings_and_never_takes_staff(self):
        a, b = self.enroll().student, self.enroll().student
        Student.objects.filter(pk=b.pk).update(phone=a.phone)
        self.assertContains(self.client.post(reverse("parent_login", args=[a.pk]), follow=True), "shown only once")
        self.assertEqual(User.objects.get(username=a.phone).children.count(), 2)
        User.objects.create_superuser("9000000000", password="x")
        Student.objects.filter(pk=a.pk).update(phone="9000000000")
        self.assertContains(self.client.post(reverse("parent_login", args=[a.pk]), follow=True), "staff login")

    def test_csv_is_safe_for_excel(self):
        Student.objects.filter(pk=self.enroll().student_id).update(name="=1+1")
        self.assertIn("'=1+1", self.client.get(reverse("export_dues")).content.decode())


class MoneyTests(TestCase):
    def test_format(self):
        self.assertEqual([inr(n) for n in (0, 999, 1000, 1234567)], ["₹0", "₹999", "₹1,000", "₹12,34,567"])
        self.assertEqual(words(123456), "One Lakh Twenty Three Thousand Four Hundred Fifty Six")

    @override_settings(DEBUG=True)
    def test_demo_school_loads(self):
        call_command("seed_demo", stdout=mock.Mock())
        self.assertEqual(Student.objects.count(), 48)
        for e in s.with_dues(Enrollment.objects.all()):
            paid = sum(p.amount for p in e.payments.filter(status="CONFIRMED"))
            self.assertEqual(paid, e.paid_total)
            self.assertEqual(e.total, e.paid_total + e.balance)
