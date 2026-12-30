from django.contrib.auth.models import User
from django.db import models

from academics.models import Room, Section, Subject, Teacher
from fees.models import AcademicYear, SchoolClass

DAYS = [(0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"), (4, "Friday"), (5, "Saturday"), (6, "Sunday")]


class Bell(models.Model):
    """A set of period timings, such as Normal day or Saturday."""
    name = models.CharField(max_length=40, unique=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.name


class Period(models.Model):
    bell = models.ForeignKey(Bell, on_delete=models.CASCADE, related_name="periods")
    name = models.CharField(max_length=30)
    start = models.TimeField()
    end = models.TimeField()
    is_break = models.BooleanField("Break or lunch", default=False)

    class Meta:
        ordering = ["start"]

    @property
    def session(self):
        return "Morning" if self.start.hour < 12 else "Afternoon"

    def __str__(self):
        return self.name


class BellDay(models.Model):
    """Which timings a weekday uses. A class can have its own, such as an early finish for Nursery."""
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE)
    weekday = models.PositiveSmallIntegerField(choices=DAYS)
    school_class = models.ForeignKey(SchoolClass, on_delete=models.CASCADE, null=True, blank=True)
    bell = models.ForeignKey(Bell, on_delete=models.CASCADE, null=True, blank=True)  # empty: no school

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["year", "weekday", "school_class"], name="one_bell_per_class_day"),
            models.UniqueConstraint(fields=["year", "weekday"], condition=models.Q(school_class=None), name="one_bell_per_day"),
        ]


class Rules(models.Model):
    WARN, BLOCK = "WARN", "BLOCK"
    CHOICES = [(WARN, "Warn, but allow"), (BLOCK, "Do not allow")]
    unavailable = models.CharField("Teacher is marked unavailable", max_length=5, choices=CHOICES, default=BLOCK)
    unassigned = models.CharField("Teacher is not assigned this subject for the class", max_length=5, choices=CHOICES, default=WARN)
    workload = models.CharField("Teacher goes over the workload limit", max_length=5, choices=CHOICES, default=WARN)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class Unavailable(models.Model):
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name="unavailable")
    weekday = models.PositiveSmallIntegerField(choices=DAYS)
    start = models.TimeField()
    end = models.TimeField()

    class Meta:
        ordering = ["weekday", "start"]


class Slot(models.Model):
    """One subject for one section in one weekly period."""
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="slots")
    weekday = models.PositiveSmallIntegerField(choices=DAYS)
    period = models.ForeignKey(Period, on_delete=models.PROTECT, related_name="slots")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT)
    teacher = models.ForeignKey(Teacher, on_delete=models.PROTECT, related_name="slots")
    room = models.ForeignKey(Room, on_delete=models.SET_NULL, null=True, blank=True, related_name="slots")

    class Meta:
        ordering = ["weekday", "period__start"]
        unique_together = ("section", "weekday", "period")


class Change(models.Model):
    """What is different on one date: a substitute teacher or a cancelled class."""
    SUBSTITUTE, CANCELLED = "SUB", "CANCEL"
    slot = models.ForeignKey(Slot, on_delete=models.CASCADE, related_name="changes")
    date = models.DateField(db_index=True)
    kind = models.CharField(max_length=6, choices=[(SUBSTITUTE, "Substitute"), (CANCELLED, "Cancelled")])
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, null=True, blank=True, related_name="substitutions")
    by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("slot", "date")


class SpecialDay(models.Model):
    """Holidays, exam weeks and events."""
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="special_days")
    title = models.CharField(max_length=80)
    start = models.DateField("From")
    end = models.DateField("To")
    classes = models.ManyToManyField(SchoolClass, blank=True, help_text="Leave empty for the whole school.")
    follow = models.PositiveSmallIntegerField("Classes on these days", null=True, blank=True, choices=[(n, f"Follow the {d} timetable") for n, d in DAYS])

    class Meta:
        ordering = ["start"]


class TeacherLeave(models.Model):
    PENDING, APPROVED, REJECTED = "PENDING", "APPROVED", "REJECTED"
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name="leaves")
    start = models.DateField("From")
    end = models.DateField("To")
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=8, default=PENDING, choices=[(PENDING, "Waiting"), (APPROVED, "Approved"), (REJECTED, "Not approved")])
    decided_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start", "-id"]


class History(models.Model):
    section = models.ForeignKey(Section, on_delete=models.CASCADE, null=True)
    text = models.CharField(max_length=250)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]
