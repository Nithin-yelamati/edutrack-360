from decimal import Decimal

from django.contrib.auth.models import User
from django.core import signing
from django.core.validators import RegexValidator
from django.db import models

from academics.models import Room, Section, Subject
from fees.models import AcademicYear, Enrollment, FeeCategory, SchoolClass


class GradeScale(models.Model):
    name = models.CharField(max_length=60, unique=True)

    def __str__(self):
        return self.name

    def grade(self, percent):
        """The grade for an exact percentage; 90.9 is below a band that starts at 91."""
        return next((b.grade for b in sorted(self.bands.all(), key=lambda b: -b.start) if percent >= b.start), "")


class GradeBand(models.Model):
    scale = models.ForeignKey(GradeScale, on_delete=models.CASCADE, related_name="bands")
    grade = models.CharField(max_length=6)
    start = models.DecimalField("From %", max_digits=5, decimal_places=2)

    class Meta:
        ordering = ["-start"]


class Exam(models.Model):
    ENTRY, APPROVED, PUBLISHED = "ENTRY", "APPROVED", "PUBLISHED"
    STAGES = [(ENTRY, "Marks entry"), (APPROVED, "Approved by principal"), (PUBLISHED, "Published to parents")]
    SKIP, DENSE, SUBJECT = "SKIP", "DENSE", "SUBJECT"
    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="exams")
    name = models.CharField("Exam name", max_length=80, help_text="For example Final Exam 2026")
    classes = models.ManyToManyField(SchoolClass)
    start_date = models.DateField("First day")
    marks_deadline = models.DateField("Last day for teachers to enter marks", null=True, blank=True)
    scale = models.ForeignKey(GradeScale, on_delete=models.PROTECT, verbose_name="Grades")
    pass_percent = models.PositiveSmallIntegerField("Pass mark for a new paper (%)", default=35)
    tie_rule = models.CharField("When two students tie", max_length=7, default=SKIP, choices=[
        (SKIP, "Same rank, then skip (1, 2, 2, 4)"), (DENSE, "Same rank, no skip (1, 2, 2, 3)"),
        (SUBJECT, "Higher marks in one subject wins")])
    tie_subject = models.ForeignKey(Subject, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Subject that breaks a tie")
    rank_failed = models.BooleanField("Give ranks to students who failed", default=False)
    centre = models.CharField("Exam centre", max_length=120, blank=True)
    instructions = models.TextField("Instructions on the hall ticket", blank=True, default=(
        "Bring this hall ticket to every exam.\nReach the exam hall 15 minutes early.\nMobile phones and notes are not allowed."))
    hold = models.CharField("Hold hall tickets for unpaid fees", max_length=4, blank=True, default="", choices=[
        ("", "Never"), ("FEE", "If the fee chosen below is due"), ("ANY", "If any fee is due")])
    hold_fee = models.ForeignKey(FeeCategory, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Exam fee")
    parent = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="retests", editable=False)
    stage = models.CharField(max_length=9, choices=STAGES, default=ENTRY, editable=False)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, editable=False, related_name="+")
    published_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        ordering = ["-start_date", "-id"]
        unique_together = ("year", "name")

    def __str__(self):
        return self.name


class Paper(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="papers")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT)
    date = models.DateField(null=True, blank=True)
    start = models.TimeField(null=True, blank=True)
    end = models.TimeField(null=True, blank=True)
    max_internal = models.PositiveSmallIntegerField("Internal", default=0)
    max_practical = models.PositiveSmallIntegerField("Practical", default=0)
    max_external = models.PositiveSmallIntegerField("External", default=100)
    pass_marks = models.PositiveSmallIntegerField("Pass", default=35)
    pass_external = models.PositiveSmallIntegerField("Pass in external", default=0)

    class Meta:
        ordering = ["date", "start", "subject__order", "subject__name"]
        unique_together = ("exam", "school_class", "subject")

    PARTS = ("internal", "practical", "external")

    @property
    def maximum(self):
        return self.max_internal + self.max_practical + self.max_external

    @property
    def parts(self):
        """[(name, maximum)] for the parts this paper has."""
        return [(p, getattr(self, f"max_{p}")) for p in self.PARTS if getattr(self, f"max_{p}")]

    def __str__(self):
        return f"{self.subject}, class {self.school_class}"


class Sheet(models.Model):
    """A teacher's confirmation that one section's marks for one paper are complete and correct."""
    paper = models.ForeignKey(Paper, on_delete=models.CASCADE, related_name="sheets")
    section = models.ForeignKey(Section, on_delete=models.CASCADE)
    verified_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    verified_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("paper", "section")


class Mark(models.Model):
    OK, ABSENT, EXEMPT = "OK", "AB", "EX"
    STATES = [(OK, "Wrote"), (ABSENT, "Absent"), (EXEMPT, "Exempted")]
    paper = models.ForeignKey(Paper, on_delete=models.CASCADE, related_name="marks")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="exam_marks")
    internal = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    practical = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    external = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    state = models.CharField(max_length=2, choices=STATES, default=OK)

    class Meta:
        unique_together = ("paper", "enrollment")

    def words(self):
        if self.state != self.OK:
            return self.get_state_display()
        return ", ".join(f"{p} {plain(getattr(self, p))}" for p, _ in self.paper.parts if getattr(self, p) is not None) or "empty"


def plain(number):
    """35.50 becomes 35.5 and 35.00 becomes 35."""
    return "" if number is None else f"{Decimal(number).normalize():f}"


class MarkChange(models.Model):
    mark = models.ForeignKey(Mark, on_delete=models.CASCADE, related_name="changes")
    old = models.CharField(max_length=120)
    new = models.CharField(max_length=120)
    reason = models.CharField(max_length=200)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]


class Retest(models.Model):
    """Who writes which paper in a supplementary exam."""
    paper = models.ForeignKey(Paper, on_delete=models.CASCADE, related_name="entries")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE)

    class Meta:
        unique_together = ("paper", "enrollment")


class Remark(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="remarks")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE)
    teacher = models.CharField(max_length=250, blank=True)
    principal = models.CharField(max_length=250, blank=True)
    activities = models.CharField(max_length=250, blank=True)

    class Meta:
        unique_together = ("exam", "enrollment")


class Result(models.Model):
    """Saved when the principal approves, and again after any later correction."""
    PASS, FAIL = "PASS", "FAIL"
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="results")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="results")
    total = models.DecimalField(max_digits=7, decimal_places=2)
    maximum = models.PositiveIntegerField()
    percent = models.DecimalField(max_digits=5, decimal_places=2)
    grade = models.CharField(max_length=6, blank=True)
    status = models.CharField(max_length=4)
    class_rank = models.PositiveIntegerField(null=True)
    section_rank = models.PositiveIntegerField(null=True)
    school_rank = models.PositiveIntegerField(null=True)
    attendance = models.DecimalField(max_digits=5, decimal_places=1, null=True)
    rows = models.JSONField()

    class Meta:
        unique_together = ("exam", "enrollment")


class Seat(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="seats")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE)
    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    number = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["room__name", "number"]
        constraints = [
            models.UniqueConstraint(fields=["exam", "enrollment"], name="one_seat_per_student"),
            models.UniqueConstraint(fields=["exam", "room", "number"], name="one_student_per_seat"),
        ]


class Review(models.Model):
    """A parent asking for marks to be checked again."""
    PENDING, CHANGED, SAME = "PENDING", "CHANGED", "SAME"
    paper = models.ForeignKey(Paper, on_delete=models.CASCADE, related_name="reviews")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE)
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=7, default=PENDING, choices=[(PENDING, "Being checked"), (CHANGED, "Marks changed"), (SAME, "No change")])
    answer = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)

    class Meta:
        ordering = ["-id"]
        unique_together = ("paper", "enrollment")


class CardDesign(models.Model):
    """How report cards look."""
    title = models.CharField(max_length=60, default="Report card")
    color = models.CharField("Main colour", max_length=7, default="#2f3490", validators=[RegexValidator(r"^#[0-9a-fA-F]{6}$", "Choose a colour.")])
    show_rank = models.BooleanField("Show class rank", default=True)
    show_attendance = models.BooleanField("Show attendance", default=True)
    show_activities = models.BooleanField("Show co-curricular activities", default=True)
    show_photo = models.BooleanField("Show the student's photo", default=True)
    footer = models.CharField("Line at the bottom", max_length=160, blank=True)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


def ticket_token(exam, enrollment):
    return signing.dumps([exam.pk, enrollment.pk], salt="hall-ticket")
