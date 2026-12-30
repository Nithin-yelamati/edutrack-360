import hashlib
import json
import secrets

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q

from comms.models import LANGUAGES
from fees.models import AcademicYear, Enrollment, Student, phone_ok, today

color_ok = RegexValidator(r"^#[0-9a-fA-F]{6}$", "Choose a colour.")


def new_token():
    return secrets.token_urlsafe(15)


def new_code():
    """The short code printed on a certificate, without letters that look like digits."""
    return "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(8))


class Branch(models.Model):
    """Each branch has its own name, numbering, logo and signature on certificates and ID cards."""
    name = models.CharField("School or branch name", max_length=120)
    code = models.CharField("Short code for numbers", max_length=8, unique=True, validators=[RegexValidator(r"^[A-Z0-9]+$", "Use capital letters and digits only.")])
    address = models.CharField(max_length=250, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    affiliation = models.CharField("Affiliation or recognition line", max_length=200, blank=True)

    class Meta:
        ordering = ["id"]
        verbose_name_plural = "Branches"

    def __str__(self):
        return self.name

    @classmethod
    def first(cls):
        from fees.models import SchoolSettings
        school = SchoolSettings.load()
        return cls.objects.first() or cls.objects.create(name=school.name, code="MAIN", address=school.address, phone=school.phone)


class StudentInfo(models.Model):
    """Details needed for certificates and ID cards."""
    student = models.OneToOneField(Student, on_delete=models.CASCADE, related_name="info")
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True)
    dob = models.DateField("Date of birth", null=True, blank=True)
    gender = models.CharField(max_length=6, blank=True, choices=[("Male", "Male"), ("Female", "Female"), ("Other", "Other")])
    father = models.CharField("Father's name", max_length=120, blank=True)
    mother = models.CharField("Mother's name", max_length=120, blank=True)
    name_te = models.CharField("Name in Telugu", max_length=120, blank=True)
    name_hi = models.CharField("Name in Hindi", max_length=120, blank=True)
    blood = models.CharField("Blood group", max_length=3, blank=True, choices=[(b, b) for b in ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-")])
    emergency = models.CharField("Emergency contact number", max_length=10, blank=True, validators=[phone_ok])
    address = models.CharField(max_length=250, blank=True)
    admitted_on = models.DateField("Date of admission", null=True, blank=True)
    admitted_class = models.CharField("Class at admission", max_length=30, blank=True)
    left_on = models.DateField(null=True, blank=True, editable=False)
    extra = models.JSONField(default=dict, blank=True, editable=False)


class StaffInfo(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="staff_info")
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True)
    employee_no = models.CharField("Employee number", max_length=30, blank=True)
    designation = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=10, blank=True, validators=[phone_ok])
    blood = models.CharField("Blood group", max_length=3, blank=True, choices=StudentInfo._meta.get_field("blood").choices)
    emergency = models.CharField("Emergency contact number", max_length=10, blank=True, validators=[phone_ok])


class DeskSettings(models.Model):
    extra_fields = models.TextField("Extra student details your school needs", blank=True, help_text="One on each line, such as Mother tongue. Use them in a design as {x1}, {x2} and so on.")
    clearance = models.TextField("Things to check before a transfer certificate", blank=True, default="ID card returned\nLaboratory clear",
                                 help_text="One on each line. Fees and library books are always checked.")
    id_color = models.CharField("ID card colour", max_length=7, default="#2f3490", validators=[color_ok])
    id_blood = models.BooleanField("Show blood group", default=True)
    id_parent = models.BooleanField("Show parent's name and phone", default=True)
    id_address = models.BooleanField("Show home address on the back", default=False)
    id_back = models.TextField("Text on the back", default="This card belongs to the school.\nIf found, please return it to the address below.", max_length=300)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]

    @property
    def extras(self):
        return [x.strip() for x in self.extra_fields.splitlines() if x.strip()][:12]

    @property
    def checks(self):
        return [x.strip() for x in self.clearance.splitlines() if x.strip()][:12]


class CertType(models.Model):
    """A kind of certificate, with its wording in three languages and its design."""
    TC = "TC"
    BORDERS = [("NONE", "No border"), ("LINE", "Single line"), ("DOUBLE", "Double line"), ("MUGGU", "Muggu band")]
    name = models.CharField("Certificate name", max_length=60, unique=True)
    code = models.CharField("Code for numbers", max_length=6, unique=True, validators=[RegexValidator(r"^[A-Z0-9]+$", "Use capital letters and digits only.")])
    active = models.BooleanField("In use", default=True)
    needs_approval = models.BooleanField("Principal must approve", default=True)
    parents_ask = models.BooleanField("Parents can ask for it online", default=False)
    parents_download = models.BooleanField("Parents can download the PDF", default=True)
    current_only = models.BooleanField("Only for students studying here now", default=False)
    title_en = models.CharField("Title in English", max_length=80, blank=True)
    title_te = models.CharField("Title in Telugu", max_length=80, blank=True)
    title_hi = models.CharField("Title in Hindi", max_length=80, blank=True)
    en = models.TextField("English wording", blank=True, max_length=4000)
    te = models.TextField("Telugu wording", blank=True, max_length=4000)
    hi = models.TextField("Hindi wording", blank=True, max_length=4000)
    landscape = models.BooleanField("Wide page (landscape)", default=False)
    border = models.CharField(max_length=6, choices=BORDERS, default="DOUBLE")
    color = models.CharField("Colour", max_length=7, default="#2f3490", validators=[color_ok])
    align = models.CharField("Text position", max_length=6, default="LEFT", choices=[("LEFT", "Left"), ("CENTER", "Centre")])
    title_size = models.PositiveSmallIntegerField("Title size", default=24)
    text_size = models.PositiveSmallIntegerField("Text size", default=12)
    show_logo = models.BooleanField("Show the logo", default=True)
    show_photo = models.BooleanField("Show the student's photo", default=False)
    show_seal = models.BooleanField("Leave space for the school seal", default=True)
    sign_left = models.CharField("Left signature", max_length=40, blank=True, default="Class teacher")
    sign_right = models.CharField("Right signature", max_length=40, blank=True, default="Principal")

    DESIGN = ["landscape", "border", "color", "align", "title_size", "text_size", "show_logo", "show_photo", "show_seal", "sign_left", "sign_right"]

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.name

    @property
    def is_tc(self):
        return self.code == self.TC

    @property
    def design(self):
        return {k: getattr(self, k) for k in self.DESIGN}

    @property
    def languages(self):
        return [(k, label) for k, label in LANGUAGES if getattr(self, k)]


class Counter(models.Model):
    """The last number used, for each branch, kind and year."""
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8)
    year = models.CharField(max_length=20)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("branch", "kind", "year")


class Certificate(models.Model):
    REQUESTED, DRAFT, PENDING, APPROVED, ISSUED = "REQUESTED", "DRAFT", "PENDING", "APPROVED", "ISSUED"
    REJECTED, CANCELLED, REISSUED = "REJECTED", "CANCELLED", "REISSUED"
    STATUSES = [(REQUESTED, "Asked by parent"), (DRAFT, "Draft"), (PENDING, "Waiting for approval"), (APPROVED, "Approved, not issued"), (ISSUED, "Issued"),
                (REJECTED, "Not approved"), (CANCELLED, "Cancelled"), (REISSUED, "Replaced by a new one")]
    OPEN = [REQUESTED, DRAFT, PENDING, APPROVED]
    DONE = [ISSUED, CANCELLED, REISSUED]
    type = models.ForeignKey(CertType, on_delete=models.PROTECT)
    is_tc = models.BooleanField(default=False, editable=False)
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="certificates")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT)
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT)
    language = models.CharField(max_length=2, choices=LANGUAGES, default="en")
    values = models.JSONField(default=dict)  # what staff or the parent typed, such as the purpose
    checks = models.JSONField(default=list)  # clearance items ticked
    override = models.CharField(max_length=200, blank=True)  # why it was approved without clearance
    status = models.CharField(max_length=9, choices=STATUSES, default=DRAFT, db_index=True)
    note = models.CharField(max_length=250, blank=True)  # why it was refused or cancelled
    # Frozen when issued. save() refuses any later change.
    number = models.CharField(max_length=50, unique=True, null=True)
    issued_on = models.DateField(null=True)
    title = models.CharField(max_length=80, blank=True)
    text = models.TextField(blank=True)
    design = models.JSONField(default=dict)
    printed = models.JSONField(default=dict)  # names and school details as printed
    fingerprint = models.CharField(max_length=64, blank=True)
    token = models.CharField(max_length=30, unique=True, default=new_token)
    code = models.CharField(max_length=8, default=new_code)
    replaces = models.OneToOneField("self", on_delete=models.PROTECT, null=True, related_name="replaced_by")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    issued_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    FROZEN = ["type_id", "student_id", "enrollment_id", "branch_id", "language", "values", "number", "issued_on", "title", "text", "design", "printed", "fingerprint", "token", "code"]

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["student"], condition=Q(is_tc=True, status__in=["REQUESTED", "DRAFT", "PENDING", "APPROVED", "ISSUED"]), name="one_live_tc_per_student")]

    def save(self, *args, **kwargs):
        if self.pk:
            old = Certificate.objects.filter(pk=self.pk).first()
            if old and old.number and any(getattr(old, k) != getattr(self, k) for k in self.FROZEN):
                raise ValidationError("An issued certificate cannot be changed. Cancel it or issue a new one.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.number:
            raise ValidationError("An issued certificate cannot be deleted.")
        return super().delete(*args, **kwargs)

    def sum(self):
        """A fingerprint of what was issued. If the stored record is ever altered, it no longer matches."""
        content = [self.number, str(self.issued_on), self.title, self.text, self.design, self.printed, self.student_id, self.type_id, self.language]
        return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    @property
    def intact(self):
        return not self.number or self.fingerprint == self.sum()

    @property
    def parent_status(self):
        return {self.REQUESTED: "Pending", self.DRAFT: "Pending", self.PENDING: "Pending", self.APPROVED: "Approved", self.ISSUED: "Ready",
                self.REJECTED: "Not approved", self.CANCELLED: "Cancelled", self.REISSUED: "Replaced"}[self.status]


class CertEvent(models.Model):
    certificate = models.ForeignKey(Certificate, on_delete=models.CASCADE, related_name="events")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    what = models.CharField(max_length=300)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]


class IdCard(models.Model):
    ACTIVE, REPLACED, CANCELLED = "ACTIVE", "REPLACED", "CANCELLED"
    student = models.ForeignKey(Student, on_delete=models.CASCADE, null=True, blank=True, related_name="id_cards")
    staff = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name="id_cards")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, null=True, blank=True)
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT)
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE)
    number = models.CharField(max_length=50, unique=True)
    token = models.CharField(max_length=30, unique=True, default=new_token)
    status = models.CharField(max_length=9, default=ACTIVE, choices=[(ACTIVE, "Valid"), (REPLACED, "Replaced"), (CANCELLED, "Cancelled")])
    reason = models.CharField(max_length=200, blank=True)
    replaces = models.OneToOneField("self", on_delete=models.SET_NULL, null=True, related_name="replaced_by")
    made_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    made_at = models.DateTimeField(auto_now_add=True)
    printed_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["student", "year"], condition=Q(status="ACTIVE"), name="one_valid_card_per_student"),
            models.UniqueConstraint(fields=["staff", "year"], condition=Q(status="ACTIVE"), name="one_valid_card_per_staff"),
            models.CheckConstraint(condition=Q(student__isnull=False, staff__isnull=True) | Q(student__isnull=True, staff__isnull=False), name="card_has_one_owner"),
        ]

    @property
    def valid(self):
        owner = self.student.active if self.student else self.staff.is_active
        return self.status == self.ACTIVE and owner and self.year.end_date >= today()

    @property
    def owner(self):
        return self.student.name if self.student else self.staff.first_name or self.staff.username
