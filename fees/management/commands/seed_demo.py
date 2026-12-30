"""Sample school for trying the site. Every name, number and payment here is made up."""
import os
import random
from datetime import date, time, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from academics.models import Room, StaffNotice, Subject, Teacher, Teaching, sections
from certificates import services as desk
from certificates.models import Branch, Certificate, CertType, StudentInfo
from comms.contacts import sync_primary
from comms.models import Attendance, AttendanceSheet, BookLoan, LeaveRequest, Guardian, Message, MessageTemplate, Reply
from comms.services import base_facts, note, render
from exams import services as ex
from exams.models import Exam, GradeScale, Mark, Paper, Remark
from fees import services as s
from fees.models import (
    AcademicYear, ActivityLog, Enrollment, FeeCategory, FeeItem, FeeStructure, Payment,
    SchoolClass, SchoolSettings, Student, StudentFee, UserProfile, today,
)
from timetable import services as tt
from timetable.models import TeacherLeave

LOGINS = [("admin", "admin-demo-2026", "ADMIN", "Office admin"),
          ("accounts", "accounts-demo-2026", "ACCOUNTANT", "Accounts desk"),
          ("teacher", "teacher-demo-2026", "STAFF", "Kishore Kumar")]
PARENT_PASSWORD = "parent-demo-2026"
FIRST = ("Aarav Ananya Karthik Sahasra Vihaan Meghana Rohan Lasya Aditya Harini Tejas Sravani Manish Keerthana Charan "
         "Pranavi Nikhil Deepika Varun Bhavya Surya Tanvi Akhil Navya Rishi Sanvi Yashwanth Pooja Dhruv Ishita").split()
LAST = "Reddy Rao Sharma Naidu Goud Khan Varma Chary Yadav Joseph".split()
ADULT = "Ramesh Lakshmi Suresh Padma Venkat Swathi Imran Sunitha Mahesh Radha".split()


class Command(BaseCommand):
    help = "Fill an empty database with a sample school."

    @transaction.atomic
    def handle(self, **options):
        # Online, every sample login gets this one password instead of the known ones.
        secret = os.getenv("DEMO_PASSWORD", "")
        if not settings.DEBUG and (len(secret) < 8 or "demo-2026" in secret):
            raise CommandError("The sample passwords are public. Online, set DEMO_PASSWORD to a password of your own with 8 or more characters.")
        if Student.objects.exists():
            self.stdout.write("There are students already, so nothing was changed.")
            return
        rng = random.Random(7)
        call_command("setup_school", stdout=self.stdout)
        school = SchoolSettings.load()
        school.name, school.address = "Sunrise Model School", "Sample school, Hyderabad, Telangana"
        school.phone, school.email = "040 0000 0000", "office@school.example"
        # .example is reserved and is not a real UPI bank, so nobody can be paid by mistake.
        school.upi_id, school.upi_name, school.receipt_prefix = "sunrise.demo@bank.example", "Sunrise Model School", "SMS"
        school.library_fine = 2
        school.save()
        for username, password, role, name in LOGINS:
            user = User.objects.create_user(username, password=secret or password, first_name=name)
            user.is_staff = user.is_superuser = role == "ADMIN"
            user.save()
            UserProfile.objects.create(user=user, role=role, can_send=role == "ACCOUNTANT", certificates=2 if role == "ACCOUNTANT" else 0, message_categories={
                "ACCOUNTANT": ["FEES", "LIBRARY"], "STAFF": ["ATTENDANCE", "ACADEMICS"]}.get(role, []))
        clerk = User.objects.get(username="accounts")

        year = AcademicYear.objects.get(is_current=True)
        cat = {c.name: c for c in FeeCategory.objects.all()}
        classes = list(SchoolClass.objects.all())
        for n, cls in enumerate(classes):
            amounts = {"Admission": 5000, "Tuition": 24000 + 2000 * n, "Books": 2500 + 300 * n, "Uniform": 2400 + 100 * n,
                       "Examination": 900 + 100 * n, "Activity": 1800, "Transport": 13200}
            st = FeeStructure.objects.create(year=year, school_class=cls)
            for name, amount in amounts.items():
                FeeItem.objects.create(structure=st, category=cat[name], amount=amount,
                                       compulsory=name not in ("Activity", "Transport"))
        staff_child = FeeStructure.objects.create(year=year, school_class=classes[7], name="Staff child")
        for name, amount in {"Tuition": 19000, "Books": 4600, "Uniform": 3100, "Examination": 1600}.items():
            FeeItem.objects.create(structure=staff_child, category=cat[name], amount=amount)

        plans = {p.frequency: p for p in year.plans.all()}
        now = today()
        for n in range(48):
            last, cls = rng.choice(LAST), classes[n % 12] if n < 36 else classes[12]
            person = Student.objects.create(
                admission_no=f"SMS{year.start_date.year % 100}{n + 1:03d}", name=f"{FIRST[n % 30]} {last}",
                parent_name=f"{rng.choice(ADULT)} {last}", phone=f"{n + 1:010d}")  # not a possible mobile number, so nobody is messaged by mistake
            language = rng.choice(["te", "te", "en", "hi"])
            main = sync_primary(person, language, clerk if n % 12 != 5 else None)  # a few have no consent yet
            Guardian.objects.filter(pk=main.pk).update(relation=rng.choice(["Father", "Mother"]))
            if n % 4 == 0:
                Guardian.objects.create(student=person, name=f"{rng.choice(ADULT)} {last}", relation="Guardian", phone=f"{n + 101:010d}",
                                        language=language, consent_at=timezone.now(), consent_by=clerk, consent_how="Admission form")
            e = Enrollment.objects.create(
                student=person, year=year, school_class=cls, section="A", is_new=cls.order == 0 or rng.random() < .15,
                structure=staff_child if n == 7 else FeeStructure.objects.get(year=year, school_class=cls, name="Standard"),
                plan=plans[rng.choices(["YEARLY", "HALF", "TERM", "MONTHLY"], [1, 2, 5, 4])[0]])
            for name, chance in (("Transport", .45), ("Activity", .5)):
                if rng.random() < chance:
                    StudentFee.objects.create(enrollment=e, category=cat[name])
            s.generate_schedule(e)
            for inst in list(e.installments.filter(due_date__lte=now)):
                if rng.random() < .22:
                    break  # stopped paying from here
                day = min(inst.due_date + timedelta(days=rng.randint(-6, 20)), now)
                mode = rng.choice(["UPI", "UPI", "CASH", "BANK"])
                ref = "" if mode == "CASH" else str(rng.randint(10**11, 10**12 - 1))
                s.confirm_payment(Payment(enrollment=e, amount=inst.amount, mode=mode, reference=ref, paid_on=day), clerk)
        late = list(s.with_dues(Enrollment.objects.all()).filter(due_now__gt=0))
        for e in rng.sample(late, min(9, len(late))):  # some recent part payments
            s.confirm_payment(Payment(enrollment=e, amount=max(1, e.due_now // 200 * 100), mode="CASH",
                                      paid_on=now - timedelta(days=rng.randint(0, 11))), clerk)
        late = list(s.with_dues(Enrollment.objects.all()).filter(due_now__gt=0).order_by("pk"))
        for e in late[1:3]:
            Payment.objects.create(enrollment=e, amount=e.due_now, mode="UPI", reference=str(rng.randint(10**11, 10**12 - 1)))
        family = late[0].student
        parent = User.objects.create_user(family.phone, password=secret or PARENT_PASSWORD, first_name=family.parent_name)
        UserProfile.objects.create(user=parent, role="PARENT")
        other = Student.objects.filter(enrollments__school_class__name="10").exclude(pk=family.pk).first()
        Student.objects.filter(pk=other.pk).update(name=f"{other.name.split()[0]} {family.name.split()[-1]}")  # brother and sister
        Student.objects.filter(pk__in=[family.pk, other.pk]).update(parent=parent, phone=family.phone, parent_name=family.parent_name)
        for child in Student.objects.filter(pk__in=[family.pk, other.pk]):
            sync_primary(child, consent_by=clerk)
        self.school_day(rng, clerk, year)
        self.exams(rng, year)
        self.certificates(rng, clerk, year)
        self.messages(rng, clerk)
        ActivityLog.objects.all().delete()
        self.stdout.write("\nSample school ready. Log in with:")
        if secret:
            self.stdout.write(f"  admin, accounts, teacher, {family.phone}: the password you set in DEMO_PASSWORD")
            return
        for username, password, role, _ in LOGINS:
            self.stdout.write(f"  {role.title():<11} {username} / {password}")
        self.stdout.write(f"  Parent      {family.phone} / {PARENT_PASSWORD}")

    def messages(self, rng, clerk):
        """Today's absences, library books and a little history. The site prepares the waiting messages itself."""
        now, everyone = timezone.now(), list(Enrollment.objects.select_related("student", "school_class"))
        books = ["Panchatantra Stories", "Wings of Fire", "Telugu Vyakaranam", "The Jungle Book", "Science Around Us", "Malgudi Days"]
        for n, (e, book) in enumerate(zip(rng.sample(everyone, 6), books)):
            BookLoan.objects.create(enrollment=e, book=book, issued_on=today() - timedelta(days=20), due_on=today() + timedelta(days=[-6, -3, -1, 1, 5, 9][n]))
        meeting = MessageTemplate.objects.get(kind="meeting")
        for n, e in enumerate(everyone[:12]):
            g = e.student.guardians.first()
            facts = base_facts(e, g, "") | {"date": "09-01-2027", "time": "10:00", "details": "Main hall"}
            text, params = render(getattr(meeting, g.language), facts)
            failed = n == 4
            m = Message.objects.create(
                student=e.student, enrollment=e, guardian=g, to_name=g.name, to_phone=g.phone, category="GENERAL", template=meeting,
                language=g.language, text=text, params=params, status=Message.FAILED if failed else Message.SENT,
                error="Not sent from WhatsApp" if failed else "", attempts=1, sent_by=clerk, created_by=clerk,
                sent_at=now - timedelta(days=n % 5, minutes=7 * n))
            note(m, clerk, "Marked as not sent" if failed else "Confirmed it was sent")
            if n == 1:
                Reply.objects.create(student=e.student, guardian=g, phone=g.phone, text="Thank you, we will come.", noted_by=clerk)

    def school_day(self, rng, clerk, year):
        """Teachers, the timetable, and attendance for the last weeks."""
        plan = {"Telugu": (3, 6), "Hindi": (2, 4), "English": (3, 6), "Mathematics": (3, 7), "Science": (3, 6), "Social Studies": (3, 5), "Computer": (1, 2)}
        names = iter("Anitha Rao,Srinivas Goud,Kavitha Reddy,Rehana Khan,Mohan Sharma,Grace Joseph,Prakash Varma,Sujatha Naidu,Ravi Teja,Vani Chary,Bhaskar Rao,"
                     "Latha Yadav,Kiran Goud,Uma Devi,Naveen Reddy,Shobha Rani,Harish Naidu,Geetha Rao".split(","))
        rooms = [Room.objects.create(name=f"Room {n}", seats=20) for n in range(1, 14)]
        Room.objects.create(name="Computer lab", seats=30, is_lab=True)
        staff, first = {}, User.objects.get(username="teacher")
        for subject, (count, _) in plan.items():
            for n in range(count):
                if subject == "Mathematics" and n == 0:
                    user, _ = first, next(names)
                else:
                    name = next(names)
                    user = User(username=name.split()[0].lower(), first_name=name)
                    user.set_unusable_password()
                    user.save()
                    UserProfile.objects.create(user=user, role="STAFF", message_categories=["ATTENDANCE", "ACADEMICS"])
                staff.setdefault(subject, []).append(Teacher.objects.create(user=user, max_week=34, max_day=7))
        everyone = [t for group in staff.values() for t in group]
        rooms_of = list(sections(year))
        for n, section in enumerate(rooms_of):
            section.room, section.class_teacher, section.show_timetable = rooms[n], staff["Mathematics"][0] if n == 12 else everyone[n], True
            section.save()
            for subject, (count, periods) in plan.items():
                Teaching.objects.create(section=section, subject=Subject.objects.get(name=subject), periods=periods, lab=subject == "Computer",
                                        teacher=staff[subject][(12 - n) % count])
        tt.generate(rooms_of, clerk, keep=False, seconds=8)
        now = today()
        TeacherLeave.objects.create(teacher=staff["Science"][0], start=now + timedelta(days=1), end=now + timedelta(days=2), reason="Family function")
        StaffNotice.objects.all().delete()
        # attendance: a few students miss school often
        people = list(Enrollment.objects.filter(year=year).select_related("school_class"))
        weak, marks, day = {e.pk for e in rng.sample(people, 4)}, [], now - timedelta(days=45)
        alert = {e.pk: st for e, st in zip(rng.sample(people, 8), [Attendance.ABSENT] * 4 + [Attendance.LATE] * 2 + [Attendance.LEFT, Attendance.HALF])}
        while day <= now:
            if day.weekday() != 6 and day >= year.start_date:
                for section in rooms_of:
                    AttendanceSheet.objects.create(year=year, school_class=section.school_class, section=section.name, date=day, submitted_by=first)
                for e in people:
                    chance = rng.random()
                    status = alert.get(e.pk, Attendance.PRESENT) if day == now else (
                        Attendance.ABSENT if chance < (.36 if e.pk in weak else .05) else Attendance.LATE if chance > .97 else Attendance.PRESENT)
                    marks.append(Attendance(enrollment=e, date=day, status=status, marked_by=first,
                                            time={"LATE": time(9, 40), "LEFT": time(13, 15)}.get(status)))
            day += timedelta(days=1)
        Attendance.objects.bulk_create(marks)
        LeaveRequest.objects.create(enrollment=people[20], start=now + timedelta(days=2), end=now + timedelta(days=3), reason="Cousin's wedding in Vijayawada")

    def exams(self, rng, year):
        """One published exam and one still in marks entry, for classes 6 to 10."""
        admin, skill = User.objects.get(username="admin"), {}
        for name, days_ago, full in (("Half-yearly Exam", 80, True), ("Pre-final Exam", 12, False)):
            exam = Exam.objects.create(year=year, name=name, start_date=today() - timedelta(days=days_ago), scale=GradeScale.objects.first(),
                                       marks_deadline=today() + timedelta(days=5), centre="Sunrise Model School")
            exam.classes.set(SchoolClass.objects.filter(name__in=["6", "7", "8", "9", "10"]))
            for cls in exam.classes.all():
                for subject in Subject.objects.all():
                    lab = subject.name in ("Science", "Computer")
                    Paper.objects.create(exam=exam, school_class=cls, subject=subject, max_internal=20, max_practical=20 if lab else 0, max_external=60 if lab else 80, pass_marks=35)
                ex.spread_dates(exam, cls, time(10, 0), time(13, 0))
            for x in ex.sheet_list(exam):
                paper = x["paper"]
                if not full and (paper.subject.name == "Mathematics" or rng.random() < .3):
                    continue
                for e in ex.paper_writers(paper, x["section"]):
                    level = skill.setdefault(e.pk, rng.uniform(.42, .93))
                    parts = {part: round(top * min(max(level + rng.uniform(-.13, .13), .15), 1)) for part, top in paper.parts}
                    Mark.objects.create(paper=paper, enrollment=e, **parts)
                ex.verify(paper, x["section"], admin)
            if full:
                ex.approve(exam, admin)
                ex.move(exam, Exam.PUBLISHED, admin)
                for r in exam.results.all():
                    Remark.objects.create(exam=exam, enrollment=r.enrollment, principal="Keep it up." if r.percent >= 60 else "Please meet the class teacher.",
                                          teacher="Good effort. Read a little every day." if r.percent >= 60 else "Needs more practice in weak subjects.",
                                          activities=rng.choice(["Kho-kho team", "School choir", "Science club", "Drawing", ""]))
        ex.make_seating(exam, list(Room.objects.filter(is_lab=False)[:3]), admin)

    def certificates(self, rng, clerk, year):
        """Student details, a few certificates at different steps, and ID cards for class 10."""
        branch, admin = Branch.first(), User.objects.get(username="admin")
        branch.code, branch.affiliation = "SMS", "Recognised by the Government of Telangana (sample text)"
        branch.save()
        telugu = {"Reddy": "రెడ్డి", "Rao": "రావు", "Sharma": "శర్మ", "Naidu": "నాయుడు", "Goud": "గౌడ్", "Khan": "ఖాన్", "Varma": "వర్మ", "Chary": "చారి", "Yadav": "యాదవ్", "Joseph": "జోసెఫ్"}
        for e in Enrollment.objects.filter(year=year).select_related("student", "school_class"):
            st, age = e.student, 3 + e.school_class.order
            last = st.name.split()[-1]
            StudentInfo.objects.create(
                student=st, dob=date(year.start_date.year - age, rng.randint(1, 12), rng.randint(1, 28)), gender="", father=f"{rng.choice(ADULT[::2])} {last}", mother=f"{rng.choice(ADULT[1::2])} {last}",
                blood=rng.choice(["A+", "B+", "O+", "AB+", "O-"]), admitted_on=date(year.start_date.year - min(e.school_class.order, 3), 6, 12), admitted_class=str(SchoolClass.objects.get(order=max(e.school_class.order - 3, 0))),
                name_te=f"{ {'Aditya': 'ఆదిత్య', 'Lasya': 'లాస్య', 'Rohan': 'రోహన్', 'Harini': 'హరిణి', 'Tejas': 'తేజస్'}[st.name.split()[0]]} {telugu[last]}" if st.name.split()[0] in ("Aditya", "Lasya", "Rohan", "Harini", "Tejas") else "")
        ten = [e.student for e in Enrollment.objects.filter(year=year, school_class__name="10").select_related("student")]
        kinds = {t.code: t for t in CertType.objects.all()}
        for student, language in ((ten[0], "en"), (ten[1], "te")):
            desk.issue(desk.submit(desk.start(kinds["BON"], student, language, {"purpose": "a scholarship" if language == "en" else "స్కాలర్‌షిప్"}, clerk), clerk), clerk)
        for student, place in zip(ten[2:5], ("First place", "Second place", "Third place")):
            desk.issue(desk.submit(desk.start(kinds["ACH"], student, "en", {"event": "the 100 metre race, School Sports Day", "position": place, "event_date": "14-11-2026"}, clerk), clerk), clerk)
        desk.submit(desk.start(kinds["CON"], ten[5], "en", {}, clerk), clerk)
        desk.submit(desk.start(kinds["TC"], ten[6], "en", {"reason": "Family is moving to Vijayawada"}, clerk), clerk)
        desk.start(kinds["BON"], ten[7], "te", {"purpose": "బస్ పాస్"}, clerk, Certificate.REQUESTED)
        desk.make_cards(Enrollment.objects.filter(year=year, school_class__name="10").select_related("student"), [], year, admin)
