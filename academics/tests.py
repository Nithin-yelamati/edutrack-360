"""Attendance, exams and the timetable."""
import io
import json
import zipfile
from datetime import date, time, timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from PIL import Image
from pypdf import PdfReader

from comms.attendance import percentages, score
from comms.contacts import sync_primary
from comms.models import Attendance, AttendanceChange, AttendanceSheet, LeaveRequest, Message
from exams import services as ex
from exams.models import Exam, GradeScale, Mark, MarkChange, Paper, Result, Review
from fees.models import SchoolSettings, Student, UserProfile, today
from fees.tests import Base
from timetable import services as tt
from timetable.models import Bell, BellDay, Change, Period, Rules, Slot, SpecialDay, TeacherLeave, Unavailable

from .models import Picture, Room, StaffNotice, Subject, Teacher, Teaching, section_of


class School(Base):
    def setUp(self):
        super().setUp()
        self.admin = self.users["ADMIN"]
        self.a = [self.enroll() for _ in range(4)]
        for e in self.a:
            sync_primary(e.student, "te", self.admin)
            e.installments.update(due_date=today() + timedelta(days=60))  # no fee reminders in these tests
        self.room = section_of(self.a[0])
        self.maths, self.english = Subject.objects.get(name="Mathematics"), Subject.objects.get(name="English")
        self.t1, self.t2, self.t3 = (self.teacher(n) for n in ("Anu", "Bala", "Chitra"))
        Teaching.objects.create(section=self.room, subject=self.maths, teacher=self.t1, periods=6)
        Teaching.objects.create(section=self.room, subject=self.english, teacher=self.t2, periods=5)
        self.client.force_login(self.admin)

    def teacher(self, name):
        user = User.objects.create_user(name.lower(), password="x", first_name=name)
        UserProfile.objects.create(user=user, role="STAFF", message_categories=["ATTENDANCE"], can_send=True)
        return Teacher.objects.create(user=user)

    def ok(self, *urls):
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def said(self, response):
        return " ".join(str(m) for m in response.context["messages"])


class AttendanceTests(School):
    def mark(self, statuses, who=None, **extra):
        data = {"room": self.room.pk, "date": extra.pop("date", today()), "period": extra.pop("period", 0)}
        data |= {f"s_{e.pk}": s for e, s in zip(self.a, statuses)} | extra
        return self.client.post(reverse("attendance"), data, follow=True)

    def test_submit_once_then_correct_with_reason(self):
        r = self.mark(["PRESENT", "ABSENT", "LATE", "HALF"])
        self.assertRedirects(r, reverse("notify"))
        self.assertEqual(Attendance.objects.count(), 4)
        r = self.mark(["ABSENT"] * 4)  # someone submits the same register again
        self.assertIn("already submitted", self.said(r))
        self.assertEqual(Attendance.objects.filter(status="ABSENT").count(), 1)
        self.assertIn("reason", self.said(self.mark(["PRESENT"] * 4, correcting=1)))
        self.mark(["PRESENT"] * 4, correcting=1, why="Came at 10")
        self.assertEqual(Attendance.objects.filter(status="PRESENT").count(), 4)
        self.assertEqual(AttendanceChange.objects.filter(reason="Came at 10", user=self.admin).count(), 3)
        self.assertFalse(Message.objects.filter(status="DRAFT").exists())
        self.mark(["ABSENT"] * 4, period=3)  # another period is its own register, without a second alert
        self.assertEqual(AttendanceSheet.objects.count(), 2)
        self.assertFalse(Message.objects.filter(status="DRAFT").exists())

    def test_notify_list_language_and_guardian(self):
        self.mark(["ABSENT", "ABSENT", "LATE", "PRESENT"])
        r = self.client.get(reverse("notify"))
        self.assertEqual(r.context["untold"], 3)
        first, second = Attendance.objects.filter(status="ABSENT")
        other = first.enrollment.student.guardians.create(name="Aunt", phone="9111111111", language="en", consent_at="2026-01-01T00:00Z")
        r = self.client.post(reverse("notify"), {"mark": [first.pk, second.pk], "language": "hi", f"g_{first.pk}": other.pk}, follow=True)
        rows = r.context["rows"]
        self.assertEqual({(m.language, m.status) for m in rows}, {("hi", "DRAFT")})
        self.assertIn("नमस्ते Aunt", next(m for m in rows if m.guardian == other).text)
        self.assertEqual(Message.objects.count(), 3)
        m = rows[0]
        self.client.post(reverse("message_send", args=[m.pk]))
        self.assertEqual(self.client.get(reverse("notify")).context["untold"], 2)
        self.client.post(reverse("notify"), {"mark": [first.pk, second.pk]})
        self.assertEqual(Message.objects.count(), 3)

    def test_percentage(self):
        self.assertEqual(score({"PRESENT": 8, "ABSENT": 1, "HALF": 1}, True), 85.0)
        self.assertEqual(score({"PRESENT": 8, "LEAVE": 2}, True), 80.0)
        self.assertEqual(score({"PRESENT": 8, "LEAVE": 2}, False), 100.0)
        self.assertIsNone(score({}, True))

    def test_leave_request_from_parent(self):
        parent = self.users["PARENT"]
        Student.objects.filter(pk=self.a[0].student_id).update(parent=parent)
        SchoolSettings.load()
        type(self.year).objects.filter(pk=self.year.pk).update(start_date=today() - timedelta(days=100), end_date=today() + timedelta(days=100))
        self.mark(["ABSENT", "PRESENT", "PRESENT", "PRESENT"])
        self.client.force_login(parent)
        url = reverse("child_attendance", args=[self.a[0].pk])
        self.client.post(url, {"start": today(), "end": today() + timedelta(days=1), "reason": "Fever"})
        self.client.post(url, {"start": today(), "end": today(), "reason": "Again"})
        self.client.post(url, {"seen": Attendance.objects.get(status="ABSENT").pk, "note": "Fever"})
        self.assertEqual(Attendance.objects.get(status="ABSENT").seen_note, "Fever")
        self.assertEqual(self.client.get(reverse("child_attendance", args=[self.a[1].pk])).status_code, 404)
        self.ok(url, reverse("child_results", args=[self.a[0].pk]), reverse("child_timetable", args=[self.a[0].pk]), reverse("my_fees"))
        self.client.force_login(self.admin)
        leave = LeaveRequest.objects.get()
        self.client.post(reverse("student_leaves"), {"leave": leave.pk, "do": "approve"})
        self.assertEqual(Attendance.objects.get(enrollment=self.a[0]).status, "LEAVE")
        self.assertEqual(Message.objects.get().status, "CANCELLED")

    def test_low_attendance_message(self):
        for n in range(1, 5):
            Attendance.objects.create(enrollment=self.a[0], date=today() - timedelta(days=n), status="ABSENT" if n < 3 else "PRESENT")
        self.assertEqual(percentages([self.a[0].pk]), {self.a[0].pk: 50.0})
        for _ in range(2):
            self.client.post(reverse("attendance_reports"), {"e": self.a[0].pk})
        self.assertIn("50%", Message.objects.get().text)
        self.ok(reverse("attendance_reports"), reverse("attendance_history", args=[self.a[0].pk]), reverse("student_leaves"), reverse("attendance"))


class ExamBase(School):
    def setUp(self):
        super().setUp()
        self.exam = Exam.objects.create(year=self.year, name="Final", start_date=today(), scale=GradeScale.objects.get(name="A1 to E"))
        self.exam.classes.add(self.c1)
        self.p1 = Paper.objects.create(exam=self.exam, school_class=self.c1, subject=self.maths, max_internal=20, max_external=80, pass_marks=35, pass_external=20)
        self.p2 = Paper.objects.create(exam=self.exam, school_class=self.c1, subject=self.english, max_external=50, pass_marks=18)

    def give(self, maths, english):
        """Marks for each student: maths external (internal is 10) and English. 'AB' or 'EX' are allowed."""
        for paper, values, more in ((self.p1, maths, {"internal": "10"}), (self.p2, english, {})):
            ex.save_marks(paper, self.room, {e.pk: ex.read_marks(paper, {"external": v, **more} if v not in ("AB", "EX") else {"state": v}) for e, v in zip(self.a, values)}, self.admin)

    def finish(self):
        for p in (self.p1, self.p2):
            ex.verify(p, self.room, self.admin)
        ex.approve(self.exam, self.admin)
        self.exam.refresh_from_db()

    def rows(self):
        self.exam.refresh_from_db()
        return {r["e"].pk: r for r in ex.compute(self.exam)}


class ExamTests(ExamBase):
    def test_totals_grades_pass_and_ranks(self):
        self.give(["80", "70", "70", "19"], ["50", "40", "40", "45"])
        r = [self.rows()[e.pk] for e in self.a]
        self.assertEqual([(str(x["total"]), x["maximum"], str(x["percent"]), x["grade"]) for x in r[:2]], [("140", 150, "93.33", "A1"), ("120", 150, "80.00", "B1")])
        self.assertEqual([x["status"] for x in r], ["PASS", "PASS", "PASS", "FAIL"])  # 19 is under the external pass mark of 20
        self.assertEqual([x["class_rank"] for x in r], [1, 2, 2, None])
        self.exam.rank_failed = True
        self.exam.save()
        self.assertEqual([self.rows()[e.pk]["class_rank"] for e in self.a], [1, 2, 2, 4])
        self.exam.tie_rule = Exam.DENSE
        self.exam.save()
        self.assertEqual([self.rows()[e.pk]["class_rank"] for e in self.a], [1, 2, 2, 3])

    def test_tie_broken_by_subject(self):
        self.give(["60", "70", "50", "40"], ["40", "30", "20", "20"])  # first two both have 110
        self.exam.tie_rule, self.exam.tie_subject = Exam.SUBJECT, self.maths
        self.exam.save()
        self.assertEqual([self.rows()[e.pk]["class_rank"] for e in self.a[:2]], [2, 1])

    def test_absent_exempt_and_missing(self):
        self.give(["AB", "EX", "60", "60"], ["50", "50", "50", "50"])
        r = [self.rows()[e.pk] for e in self.a]
        self.assertEqual((r[0]["status"], str(r[0]["percent"])), ("FAIL", "33.33"))
        self.assertEqual((r[1]["status"], r[1]["maximum"], str(r[1]["percent"])), ("PASS", 50, "100.00"))
        Mark.objects.filter(paper=self.p2, enrollment=self.a[2]).delete()
        r = self.rows()[self.a[2].pk]
        self.assertEqual((r["missing"], r["status"], r["class_rank"]), (1, "", None))
        with self.assertRaises(ex.ExamError):
            ex.verify(self.p2, self.room, self.admin)

    def test_grade_edges(self):
        scale = GradeScale.objects.get(name="A1 to E")
        self.assertEqual([scale.grade(x) for x in (100, 91, 90.99, 35, 34.9, 0)], ["A1", "A1", "A2", "D", "E", "E"])

    def test_bad_marks(self):
        for value in ("81", "-1", "abc", "nan", "1.234", "inf"):
            with self.assertRaises(ex.ExamError, msg=value):
                ex.read_marks(self.p1, {"external": value})

    def test_who_can_enter_and_deadline(self):
        url, other = (reverse("marks", args=[p.pk, self.room.pk]) for p in (self.p1, self.p2))
        self.client.force_login(self.t1.user)
        field = f"external_{self.p1.pk}_{self.a[0].pk}"
        self.client.post(url, {field: "55"})
        self.assertEqual(Mark.objects.get().external, 55)
        self.client.post(other, {f"external_{self.p2.pk}_{self.a[0].pk}": "5"})  # not her subject
        self.assertEqual(Mark.objects.count(), 1)
        Exam.objects.update(marks_deadline=today() - timedelta(days=1))
        self.client.post(url, {field: "60"})
        self.assertEqual(Mark.objects.get().external, 55)
        self.client.force_login(self.t3.user)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.users["ACCOUNTANT"])
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_change_after_confirming_needs_reason_and_updates_results(self):
        self.give(["60"] * 4, ["30"] * 4)
        self.finish()
        self.assertEqual(Result.objects.count(), 4)
        url, field = reverse("marks", args=[self.p1.pk, self.room.pk]), f"external_{self.p1.pk}_{self.a[0].pk}"
        data = {field: "80", f"internal_{self.p1.pk}_{self.a[0].pk}": "10"}
        self.client.force_login(self.t1.user)
        self.client.post(url, data | {"reason": "x"})  # approved, so only an admin may
        self.client.force_login(self.admin)
        self.client.post(url, data)
        self.assertEqual(MarkChange.objects.count(), 0)
        self.client.post(url, data | {"reason": "Added wrongly"})
        change = MarkChange.objects.get()
        self.assertEqual((change.old, change.new, change.reason), ("internal 10, external 60", "internal 10, external 80", "Added wrongly"))
        self.assertEqual(Result.objects.get(enrollment=self.a[0]).class_rank, 1)

    def test_steps_in_order(self):
        with self.assertRaises(ex.ExamError):
            ex.approve(self.exam, self.admin)
        with self.assertRaises(ex.ExamError):
            ex.move(self.exam, Exam.PUBLISHED, self.admin)
        self.client.force_login(self.t1.user)
        self.assertEqual(self.client.post(reverse("exam_step", args=[self.exam.pk]), {"step": "approve"}).status_code, 302)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.stage, Exam.ENTRY)

    def sheet(self, rows, head=("Admission no", "Student", "Internal (out of 20)", "External (out of 80)", "Status (AB or EX)")):
        book, out = Workbook(), io.BytesIO()
        for row in (head, *rows):
            book.active.append(row)
        book.save(out)
        return SimpleUploadedFile("m.xlsx", out.getvalue())

    def test_excel_upload_is_all_or_nothing(self):
        url, no = reverse("marks", args=[self.p1.pk, self.room.pk]), [e.student.admission_no for e in self.a]
        r = self.client.post(url, {"book": self.sheet([(no[0], "", 10, 70), (no[1], "", 10, 99), ("ZZ", "", 1, 1)])}, follow=True)
        self.assertIn("Row 3", self.said(r))
        self.assertIn("Row 4", self.said(r))
        self.assertEqual(Mark.objects.count(), 0)
        self.client.post(url, {"book": self.sheet([(no[0], "", 10, 70.5), (no[1], "", None, None, "ab"), (no[2], "", 12, 40)])})
        self.assertEqual([(str(m.external), m.state) for m in Mark.objects.order_by("enrollment")], [("70.50", "OK"), ("None", "AB"), ("40.00", "OK")])
        self.assertIn("not an Excel", self.said(self.client.post(url, {"book": SimpleUploadedFile("m.xlsx", b"no")}, follow=True)))
        back = load_workbook(io.BytesIO(self.client.get(reverse("marks_sheet", args=[self.p1.pk, self.room.pk])).content)).active
        self.assertEqual(back["D2"].value, 70.5)
        self.assertEqual(ex.save_marks(self.p1, self.room, {}, self.admin), 0)

    def test_report_cards(self):
        self.give(["60", "50", "AB", "20"], ["30"] * 4)
        self.assertEqual(self.client.get(reverse("cards", args=[self.exam.pk])).status_code, 302)
        self.finish()
        Picture.save_upload("logo", self.png())
        url = reverse("cards", args=[self.exam.pk])
        pdf = PdfReader(io.BytesIO(self.client.post(url, {"what": f"section:{self.room.pk}"}).content))
        self.assertEqual(len(pdf.pages), 4)
        text = pdf.pages[1].extract_text()
        self.assertIn(self.a[1].student.name, text)
        self.assertIn("Page 2 of 4", text)
        r = self.client.post(url, {"what": "some", "e": [self.a[0].pk, self.a[2].pk], "separate": "on"})
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        self.assertEqual(len(names), 2)
        locked = PdfReader(io.BytesIO(self.client.post(url, {"what": "all", "password": "secret77"}).content))
        self.assertTrue(locked.is_encrypted)
        self.assertFalse(locked.decrypt("wrong"))
        self.assertTrue(locked.decrypt("secret77"))
        self.client.force_login(self.t1.user)  # teaches the class but is not its class teacher
        self.assertEqual(self.client.post(url, {"what": "all"}).status_code, 302)

    def test_many_long_cards_stay_one_page_each(self):
        for n in range(16):
            s = Subject.objects.create(name=f"Extra subject {n}")
            p = Paper.objects.create(exam=self.exam, school_class=self.c1, subject=s, max_internal=10, max_practical=10, max_external=80)
            ex.save_marks(p, self.room, {e.pk: ex.read_marks(p, {"internal": 5, "practical": 5, "external": 40}) for e in self.a}, self.admin)
            ex.verify(p, self.room, self.admin)
        self.give(["60"] * 4, ["30"] * 4)
        self.finish()
        from exams.pdf import report_cards
        self.assertEqual(len(PdfReader(io.BytesIO(report_cards(self.exam, self.exam.results.all()))).pages), 4)

    def png(self):
        out = io.BytesIO()
        Image.new("RGBA", (900, 300), (10, 20, 200, 255)).save(out, "PNG")
        out.seek(0)
        return SimpleUploadedFile("a.png", out.getvalue())

    def test_pictures(self):
        with self.assertRaises(ValueError):
            Picture.save_upload("logo", SimpleUploadedFile("a.png", b"<svg onload=alert(1)>"))
        Picture.save_upload("logo", self.png())
        self.assertEqual(Image.open(io.BytesIO(bytes(Picture.objects.get().data))).size, (480, 160))

    def test_hall_tickets_seating_and_qr(self):
        a, b = Room.objects.create(name="R1", seats=2), Room.objects.create(name="R2", seats=2)
        with self.assertRaises(ex.ExamError):
            ex.make_seating(self.exam, [a], self.admin)
        self.assertEqual(ex.make_seating(self.exam, [a, b], self.admin), 4)
        pdf = PdfReader(io.BytesIO(self.client.post(reverse("tickets", args=[self.exam.pk]), {"what": "all"}).content))
        self.assertEqual(len(pdf.pages), 4)
        self.assertIn("seat", pdf.pages[0].extract_text())
        from exams.models import ticket_token
        good = reverse("verify_ticket", args=[ticket_token(self.exam, self.a[0])])
        self.client.logout()
        self.assertContains(self.client.get(good), "Genuine")
        self.assertEqual(self.client.get(good[:-3] + "xx/").status_code, 404)
        self.client.force_login(self.admin)
        self.assertTrue(self.client.get(reverse("seating", args=[self.exam.pk]) + "?pdf=1").content.startswith(b"%PDF"))

    def test_hall_tickets_held_for_fees(self):
        self.exam.hold = "ANY"
        self.exam.save()
        self.a[0].installments.update(due_date=today())
        for e in self.a[1:]:
            e.installments.update(due_date=today() + timedelta(days=9))
        url = reverse("tickets", args=[self.exam.pk])
        pages = lambda **d: len(PdfReader(io.BytesIO(self.client.post(url, {"what": "all"} | d).content)).pages)
        self.assertEqual((pages(), pages(anyway="on")), (3, 4))

    def test_parents_see_only_published(self):
        Student.objects.filter(pk=self.a[0].student_id).update(parent=self.users["PARENT"])
        self.give(["60", "60", "60", "5"], ["30"] * 4)
        self.finish()
        page, card = reverse("child_results", args=[self.a[0].pk]), reverse("child_card", args=[self.a[0].pk, self.exam.pk])
        self.client.force_login(self.users["PARENT"])
        self.assertContains(self.client.get(page), "No results are published")
        self.assertEqual(self.client.get(card).status_code, 404)
        ex.move(self.exam, Exam.PUBLISHED, self.admin)
        self.assertContains(self.client.get(page), "Report card PDF")
        self.assertTrue(self.client.get(card).content.startswith(b"%PDF"))
        for _ in range(2):
            self.client.post(page, {"paper": self.p1.pk, "reason": "Please check question 4"})
        review = Review.objects.get()
        self.client.force_login(self.admin)
        self.ok(reverse("exam_reviews"))
        self.client.post(reverse("exam_reviews"), {"review": review.pk, "change": 1, "answer": "Two marks added", f"external_{self.p1.pk}_{self.a[0].pk}": "62", f"internal_{self.p1.pk}_{self.a[0].pk}": "10"})
        review.refresh_from_db()
        self.assertEqual((review.status, Result.objects.get(enrollment=self.a[0]).class_rank), ("CHANGED", 1))

    def test_retest_has_only_those_who_failed(self):
        self.give(["60", "5", "60", "60"], ["30", "30", "30", "5"])
        self.finish()
        new = ex.make_retest(self.exam, "Retest", today(), self.admin)
        self.assertEqual({x["paper"].subject.name: x["count"] for x in ex.sheet_list(new)}, {"Mathematics": 1, "English": 1})
        for x in ex.sheet_list(new):
            ex.save_marks(x["paper"], self.room, {e.pk: ex.read_marks(x["paper"], {"internal": "9", "external": "40"}) for e in self.a}, self.admin)
            ex.verify(x["paper"], self.room, self.admin)
        self.assertEqual(Mark.objects.filter(paper__exam=new).count(), 2)
        ex.approve(new, self.admin)
        self.assertEqual(set(new.results.values_list("status", "class_rank")), {("PASS", None)})

    def test_pages_and_exports(self):
        self.give(["60", "50", "40", "30"], ["30"] * 4)
        e = self.a[0]
        pages = [reverse("exams"), reverse("exam_new"), reverse("grades"), reverse("card_design"), reverse("student_exams", args=[e.pk])]
        pages += [reverse(n, args=[self.exam.pk]) for n in ("exam", "exam_edit", "exam_results", "seating", "tickets")]
        pages += [reverse("papers", args=[self.exam.pk, self.c1.pk]), reverse("student_marks", args=[self.exam.pk, e.pk]), reverse("remarks", args=[self.exam.pk, self.room.pk]),
                  reverse("exam_results", args=[self.exam.pk]) + f"?section={self.room.pk}", reverse("marks", args=[self.p1.pk, self.room.pk])]
        self.ok(*pages)
        self.assertTrue(self.client.get(reverse("rank_export", args=[self.exam.pk, "pdf"])).content.startswith(b"%PDF"))
        sheet = load_workbook(io.BytesIO(self.client.get(reverse("rank_export", args=[self.exam.pk, "xlsx"])).content)).active
        self.assertEqual([c.value for c in sheet["A"]][1:], [1, 2, 3, 4])
        self.finish()
        self.ok(reverse("cards", args=[self.exam.pk]))
        r = self.client.post(reverse("remarks", args=[self.exam.pk, self.room.pk]), {f"teacher_{e.pk}": "中"}, follow=True)
        self.assertIn("cannot print", self.said(r))

    def test_make_exam_and_paper_dates(self):
        self.client.post(reverse("exam_new"), {"name": "Unit 1", "classes": [self.c1.pk], "start_date": "2026-10-03", "scale": self.exam.scale_id, "pass_percent": 35, "tie_rule": "SKIP", "hold": "", "instructions": "x"})
        exam = Exam.objects.get(name="Unit 1")
        self.assertEqual(exam.papers.count(), 2)
        url = reverse("papers", args=[exam.pk, self.c1.pk])
        self.client.post(url, {"spread": 1, "start": "10:00", "end": "12:00"})
        self.assertEqual([p.date for p in exam.papers.order_by("date")], [date(2026, 10, 3), date(2026, 10, 5)])  # Sunday skipped
        data = {"papers-TOTAL_FORMS": 2, "papers-INITIAL_FORMS": 2}
        for i, p in enumerate(exam.papers.filter(school_class=self.c1)):
            data |= {f"papers-{i}-id": p.pk, f"papers-{i}-date": "2026-10-05", f"papers-{i}-start": "10:00", f"papers-{i}-end": "12:00", f"papers-{i}-max_internal": 0,
                     f"papers-{i}-max_practical": 0, f"papers-{i}-max_external": 100, f"papers-{i}-pass_marks": 35, f"papers-{i}-pass_external": 0}
        self.assertIn("overlap", self.said(self.client.post(url, data)))
        self.assertEqual(exam.papers.filter(date=date(2026, 10, 3)).count(), 1)


class TimetableTests(School):
    def setUp(self):
        super().setUp()
        self.b = self.enroll()
        type(self.b).objects.filter(pk=self.b.pk).update(section="B")
        self.b.refresh_from_db()
        self.other = section_of(self.b)
        Teaching.objects.create(section=self.other, subject=self.maths, teacher=self.t1, periods=6)
        type(self.year).objects.filter(pk=self.year.pk).update(start_date=today() - timedelta(days=100), end_date=today() + timedelta(days=200))
        self.year.refresh_from_db()
        tt.bells(self.year)
        self.p = list(Bell.objects.get(name="Normal day").periods.filter(is_break=False))
        self.lab = Room.objects.create(name="Lab", is_lab=True)
        self.monday = today() + timedelta(days=7 - today().weekday())

    def put(self, section=None, day=0, period=0, subject=None, teacher=None, room=None, **kw):
        return tt.place(section or self.room, day, self.p[period], subject or self.maths, teacher or self.t1, room, self.admin, **kw)

    def test_same_teacher_room_and_section_are_blocked(self):
        self.assertEqual(self.put(room=self.lab), [])
        for args in ({"section": self.other}, {"section": self.other, "teacher": self.t2, "room": self.lab, "sure": True}, {"teacher": self.t2, "subject": self.english}):
            with self.assertRaises(tt.TimetableError):
                self.put(**args)
        self.assertEqual(self.put(section=self.other, period=1), [])
        self.assertEqual(tt.clash_report(self.year), [])

    def test_overlapping_times_in_different_bells(self):
        early = Bell.objects.create(name="Nursery")
        p = Period.objects.create(bell=early, name="Long", start=time(9, 30), end=time(10, 0))
        BellDay.objects.create(year=self.year, weekday=0, school_class=self.c2, bell=early)
        from .models import Section
        nursery = Section.objects.create(year=self.year, school_class=self.c2, name="A")
        self.put(period=0)  # 9:00 to 9:45
        with self.assertRaises(tt.TimetableError):
            tt.place(nursery, 0, p, self.maths, self.t1, None, self.admin, sure=True)
        with self.assertRaises(tt.TimetableError):  # that class has no such period on this day
            tt.place(nursery, 0, self.p[3], self.maths, self.t2, None, self.admin, sure=True)

    def test_warnings_and_rules(self):
        self.assertIn("not assigned", self.put(teacher=self.t3)[0])
        self.assertEqual(Slot.objects.count(), 0)
        self.put(teacher=self.t3, sure=True)
        Rules.objects.update(unassigned="BLOCK")
        with self.assertRaises(tt.TimetableError):
            self.put(period=1, teacher=self.t3, sure=True)
        Unavailable.objects.create(teacher=self.t1, weekday=1, start=time(9), end=time(10))
        with self.assertRaises(tt.TimetableError):
            self.put(day=1)
        Teacher.objects.filter(pk=self.t1.pk).update(max_day=1)
        self.t1.refresh_from_db()
        self.put(day=2)
        self.assertIn("The limit is 1", self.put(day=2, period=1)[0])

    def test_builder_requests(self):
        url, teach = reverse("slot_place", args=[self.room.pk]), self.room.teachings.get(subject=self.maths)
        go = lambda **d: self.client.post(url, json.dumps(d), content_type="application/json").json()
        self.assertTrue(go(teaching=teach.pk, day=0, period=self.p[0].pk)["ok"])
        slot = Slot.objects.get()
        self.assertTrue(go(slot=slot.pk, day=3, period=self.p[2].pk)["ok"])
        slot.refresh_from_db()
        self.assertEqual((slot.weekday, slot.period), (3, self.p[2]))
        self.assertIn("break", go(slot=slot.pk, day=3, period=Period.objects.filter(is_break=True).first().pk)["why"])
        self.assertFalse(go(teaching="x", day="?", period=1)["ok"])
        self.assertTrue(go(slot=slot.pk, remove=True)["ok"])
        self.client.force_login(self.t1.user)
        self.assertEqual(self.client.post(url, "{}", content_type="application/json").status_code, 302)

    def test_leave_and_substitute(self):
        self.put(room=self.lab)                                   # Anu, Monday period 1
        self.put(section=self.other, period=0, teacher=self.t2, subject=self.english, sure=True)  # Bala is busy then
        self.put(period=1)                                        # Anu, period 2, when Bala and Chitra are free
        self.client.force_login(self.t1.user)
        self.client.post(reverse("my_day"), {"leave": 1, "start": self.monday, "end": self.monday, "reason": "Doctor"})
        leave = TeacherLeave.objects.get()
        self.client.force_login(self.admin)
        r = self.client.post(reverse("teacher_leaves"), {"leave": leave.pk, "do": "approve"}, follow=True)
        rows = r.context["days"][0][1]
        self.assertEqual([[t.name for t in x.free] for x in rows], [["Chitra"], ["Bala", "Chitra"]])  # Bala teaches this class
        first, second = (x.pk for x in rows)
        save = lambda **d: self.client.post(reverse("cover_save"), {"date": self.monday, "leave": leave.pk} | d, follow=True)
        self.assertIn("no longer free", self.said(save(slot=first, teacher=self.t2.pk)))
        save(slot=first, teacher=self.t3.pk)
        self.assertIn("in place of Anu", StaffNotice.objects.filter(teacher=self.t3).first().text)
        save(slot=second, do="cancel")
        held = tt.on_date(self.monday, self.year, section=self.room)
        self.assertEqual([(x.now.name, x.cancelled) for x in held], [("Chitra", False), ("Anu", True)])
        self.assertEqual([x.change for x in tt.on_date(self.monday + timedelta(days=7), self.year)], [None] * 3)
        save(slot=first, do="undo")
        self.assertEqual(Change.objects.count(), 1)

    def test_two_substitutions_at_once_do_not_clash(self):
        self.put()
        self.put(section=self.other, teacher=self.t2, subject=self.english, sure=True)
        for t in (self.t1, self.t2):
            TeacherLeave.objects.create(teacher=t, start=self.monday, end=self.monday, reason="x", status="APPROVED")
        a, b = Slot.objects.order_by("id")
        tt.cover(a, self.monday, self.t3, self.admin)
        with self.assertRaises(tt.TimetableError):
            tt.cover(b, self.monday, self.t3, self.admin)

    def test_special_days(self):
        self.put()
        SpecialDay.objects.create(year=self.year, title="Holiday", start=self.monday, end=self.monday)
        self.assertEqual(tt.on_date(self.monday, self.year), [])
        SpecialDay.objects.create(year=self.year, title="Work day", start=self.monday + timedelta(days=5), end=self.monday + timedelta(days=5), follow=0)
        self.assertEqual(len(tt.on_date(self.monday + timedelta(days=5), self.year)), 1)

    def test_generator_makes_no_clash(self):
        science = Subject.objects.get(name="Science")
        for section in (self.room, self.other):
            Teaching.objects.create(section=section, subject=science, teacher=self.t3, periods=8, lab=True)
        Unavailable.objects.create(teacher=self.t3, weekday=0, start=time(0), end=time(23))
        self.put()
        placed, left = tt.generate([self.room, self.other], self.admin, seconds=5)
        self.assertEqual((placed, left), (6 + 5 + 6 + 16 - 1, []))
        self.assertEqual(tt.clash_report(self.year), [])
        self.assertFalse(Slot.objects.filter(teacher=self.t3, weekday=0).exists())
        self.assertEqual(set(Slot.objects.filter(subject=science).values_list("room", flat=True)), {self.lab.pk})
        Teaching.objects.filter(subject=science, section=self.room).update(periods=60)
        _, left = tt.generate([self.room], self.admin, keep=False, seconds=1)
        self.assertIn("Science", left[0])

    def test_changing_timings_cannot_hide_a_clash(self):
        self.put()
        self.put(section=self.other, period=1)
        bell = self.p[0].bell
        data = {"periods-TOTAL_FORMS": bell.periods.count(), "periods-INITIAL_FORMS": bell.periods.count()}
        for i, p in enumerate(bell.periods.all()):
            data |= {f"periods-{i}-id": p.pk, f"periods-{i}-name": p.name, f"periods-{i}-start": p.start, f"periods-{i}-end": p.end} | ({f"periods-{i}-is_break": "on"} if p.is_break else {})
        self.assertIn("overlap", self.said(self.client.post(reverse("bell", args=[bell.pk]), data | {"periods-0-end": "10:00"}, follow=True)))
        self.client.post(reverse("bell", args=[bell.pk]), data | {"periods-0-end": "09:40"})
        self.p[0].refresh_from_db()
        self.assertEqual(self.p[0].end, time(9, 40))

    def test_pages(self):
        self.put(room=self.lab)
        self.ok(*[reverse(n) for n in ("timetable", "auto_timetable", "timings", "timetable_rules", "special_days", "free_teachers", "timetable_day", "teacher_leaves", "workload",
                                       "timetable_history", "teachers", "allocation", "academic_lists", "pictures")], reverse("build", args=[self.room.pk]), reverse("teacher_edit", args=[self.t1.pk]))
        for kind, x in (("class", self.room), ("teacher", self.t1), ("room", self.lab), ("subject", self.maths)):
            url = reverse("timetable_show", args=[kind, x.pk])
            self.ok(url)
            self.assertTrue(self.client.get(url + "?pdf=1").content.startswith(b"%PDF"))
        self.assertTrue(self.client.get(reverse("workload") + "?pdf=1").content.startswith(b"%PDF"))
        self.client.force_login(self.t1.user)
        self.ok(reverse("my_day"), reverse("timetable_day"), reverse("exams"), reverse("timetable_show", args=["teacher", self.t1.pk]))
        for url in (reverse("timetable_show", args=["teacher", self.t2.pk]), reverse("timetable_show", args=["class", self.room.pk]), reverse("timetable"), reverse("teachers"), reverse("workload")):
            self.assertEqual(self.client.get(url).status_code, 302, url)

    def test_add_teacher(self):
        self.client.post(reverse("teachers"), {"name": "Deva", "username": "deva", "max_week": 30, "max_day": 6}, follow=True)
        t = Teacher.objects.get(user__username="deva")
        self.assertEqual((t.name, t.user.profile.role, t.user.is_staff), ("Deva", "STAFF", False))
        self.client.post(reverse("allocation"), {"section": self.room.pk, f"t_{self.english.pk}": t.pk, f"n_{self.english.pk}": 4, "class_teacher": t.pk})
        self.assertEqual([(x.subject, x.teacher, x.periods) for x in self.room.teachings.all()], [(self.english, t, 4)])
