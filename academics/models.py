"""Teachers, subjects, sections and rooms, shared by attendance, exams and the timetable."""
from io import BytesIO

from django.contrib.auth.models import User
from django.db import models
from PIL import Image, ImageOps

from fees.models import AcademicYear, SchoolClass


class Picture(models.Model):
    """School logo, signatures and student photos, kept in the database.
    key: logo, principal (or logo:<branch>, principal:<branch>), teacher:<id>, student:<id> or staff:<user id>"""
    key = models.CharField(max_length=40, unique=True)
    data = models.BinaryField()

    @classmethod
    def save_upload(cls, key, upload):
        """Reads the upload as a real image, shrinks it and stores a clean copy. Raises ValueError."""
        if upload.size > 8 * 1024 * 1024:
            raise ValueError("The picture is larger than 8 MB.")
        try:
            image = Image.open(upload)
            if image.format not in ("JPEG", "PNG") or image.width * image.height > 40_000_000:
                raise ValueError
            image = ImageOps.exif_transpose(image).convert("RGBA")
        except Exception as error:
            raise ValueError("Upload a JPG or PNG picture.") from error
        image.thumbnail((480, 480))
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
        out = BytesIO()
        flat.save(out, "PNG", optimize=True)
        cls.objects.update_or_create(key=key, defaults={"data": out.getvalue()})

    @classmethod
    def load(cls, keys):
        return {p.key: bytes(p.data) for p in cls.objects.filter(key__in=keys)}


class Subject(models.Model):
    name = models.CharField(max_length=60, unique=True)
    order = models.PositiveSmallIntegerField(default=50)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class Room(models.Model):
    name = models.CharField(max_length=40, unique=True)
    seats = models.PositiveSmallIntegerField(default=40)
    is_lab = models.BooleanField("Laboratory", default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Teacher(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="teacher")
    phone = models.CharField("WhatsApp number", max_length=10, blank=True)
    max_week = models.PositiveSmallIntegerField("Most periods in a week", default=30)
    max_day = models.PositiveSmallIntegerField("Most periods in a day", default=6)
    active = models.BooleanField("Teaching here", default=True)

    class Meta:
        ordering = ["user__first_name", "id"]

    @property
    def name(self):
        return self.user.first_name or self.user.username

    def __str__(self):
        return self.name


class Section(models.Model):
    """One class and section in one year, such as 5 A in 2026-27."""
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="sections")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="sections")
    name = models.CharField(max_length=5, blank=True)
    class_teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True, related_name="own_sections")
    room = models.ForeignKey(Room, on_delete=models.SET_NULL, null=True, blank=True)
    show_timetable = models.BooleanField(default=False)

    class Meta:
        ordering = ["school_class__order", "name"]
        unique_together = ("year", "school_class", "name")

    def __str__(self):
        return f"{self.school_class} {self.name}".strip()

    @property
    def enrollments(self):
        from fees.models import Enrollment
        return Enrollment.objects.filter(
            year=self.year, school_class=self.school_class, section=self.name, student__active=True,
        ).select_related("student", "school_class").order_by("student__name")


def sections(year):
    """All sections of a year. New ones appear by themselves when a student is added to them."""
    from fees.models import Enrollment
    have = set(Section.objects.filter(year=year).values_list("school_class_id", "name"))
    used = set(Enrollment.objects.filter(year=year).order_by().values_list("school_class_id", "section").distinct())
    Section.objects.bulk_create([Section(year=year, school_class_id=c, name=n) for c, n in used - have], ignore_conflicts=True)
    return Section.objects.filter(year=year).select_related("school_class", "class_teacher__user", "room", "year")


def section_of(enrollment):
    return Section.objects.get_or_create(
        year=enrollment.year, school_class=enrollment.school_class, name=enrollment.section)[0]


class Teaching(models.Model):
    """Who teaches a subject to a section. Decides marks entry and timetable rules."""
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="teachings")
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE)
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name="teachings")
    periods = models.PositiveSmallIntegerField("Periods a week", default=5)
    lab = models.BooleanField("Needs a laboratory", default=False)

    class Meta:
        ordering = ["subject__order", "subject__name"]
        unique_together = ("section", "subject")


class StaffNotice(models.Model):
    """A notice inside the site for one teacher, such as a substitute period."""
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name="notices")
    text = models.CharField(max_length=300)
    seen = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
