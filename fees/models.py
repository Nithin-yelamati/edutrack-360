"""All money is stored in whole rupees."""
import uuid

from django.contrib.auth.models import User
from django.core import signing
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

phone_ok = RegexValidator(r"^[6-9]\d{9}$", "Enter a 10-digit Indian mobile number.")


def today():
    return timezone.localdate()


class UserProfile(models.Model):
    ADMIN, ACCOUNTANT, STAFF, PARENT = "ADMIN", "ACCOUNTANT", "STAFF", "PARENT"
    ROLES = [(ADMIN, "Admin"), (ACCOUNTANT, "Accountant"), (STAFF, "Office staff or teacher"), (PARENT, "Parent")]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=12, choices=ROLES, default=PARENT)
    # Which kinds of parent message this person may prepare. Admins may do everything.
    message_categories = models.JSONField(default=list, blank=True)
    can_send = models.BooleanField(default=False)
    certificates = models.PositiveSmallIntegerField(default=0, choices=[
        (0, "No access"), (1, "Prepare only"), (2, "Prepare and issue"), (3, "Prepare, approve and issue")])

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class SchoolSettings(models.Model):
    ENGLISH, TELUGU, HINDI = "en", "te", "hi"
    name = models.CharField("School name", max_length=120, default="Your School Name")
    address = models.CharField(max_length=250, blank=True)
    phone = models.CharField("Office phone", max_length=20, blank=True)
    email = models.EmailField("Office email", blank=True)
    upi_id = models.CharField(
        "UPI ID", max_length=100, blank=True,
        validators=[RegexValidator(r"^[\w.\-]{2,}@[A-Za-z][A-Za-z0-9.\-]+$", "A UPI ID looks like name@bank.")],
        help_text="Every QR code pays into this UPI ID.",
    )
    upi_name = models.CharField("Name shown in the UPI app", max_length=60, blank=True)
    receipt_prefix = models.CharField(max_length=10, default="REC")
    last_receipt = models.PositiveIntegerField(default=0, editable=False)
    reminder_language = models.CharField(
        "Message language for new parents", max_length=2, default=ENGLISH,
        choices=[(ENGLISH, "English"), (TELUGU, "Telugu"), (HINDI, "Hindi")],
    )
    library_fine = models.PositiveIntegerField("Library fine per day (₹)", default=0)
    min_attendance = models.PositiveSmallIntegerField("Lowest acceptable attendance (%)", default=75)
    leave_counts = models.BooleanField(
        "Count approved leave as a missed day", default=True, help_text="Turn off to leave those days out of attendance percentages.")
    message_cost = models.DecimalField(
        "Cost of one WhatsApp message (₹)", max_digits=6, decimal_places=3, default=0,
        help_text="Used in reports, only for messages sent through the WhatsApp Business connection.",
    )

    class Meta:
        verbose_name_plural = "School settings"

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]

    def __str__(self):
        return self.name


class AcademicYear(models.Model):
    name = models.CharField(max_length=20, unique=True, help_text="For example 2026-27")
    start_date = models.DateField()
    end_date = models.DateField()
    is_current = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start_date"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_current:
            AcademicYear.objects.exclude(pk=self.pk).update(is_current=False)

    def __str__(self):
        return self.name


class SchoolClass(models.Model):
    name = models.CharField(max_length=30, unique=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "Class"
        verbose_name_plural = "Classes"

    def __str__(self):
        return self.name


class FeeCategory(models.Model):
    SPLIT, ONCE = "SPLIT", "ONCE"
    name = models.CharField(max_length=60, unique=True)
    billing = models.CharField(
        "How it is charged", max_length=5, default=SPLIT,
        choices=[(SPLIT, "Split across the installments"), (ONCE, "Once, with the first installment")],
    )
    compulsory = models.BooleanField("Compulsory by default", default=True)
    new_only = models.BooleanField("Only for new admissions", default=False)
    order = models.PositiveSmallIntegerField(default=50)

    class Meta:
        ordering = ["order", "name"]
        verbose_name_plural = "Fee categories"

    def __str__(self):
        return self.name


class FeeStructure(models.Model):
    """A class's fees for one year. A class can have several, such as Standard and Staff child."""
    STANDARD = "Standard"
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="structures")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.CASCADE, related_name="structures")
    name = models.CharField(max_length=60, default=STANDARD)

    class Meta:
        ordering = ["school_class__order", "id"]
        unique_together = ("year", "school_class", "name")

    def __str__(self):
        return f"{self.school_class} {self.name}"


class FeeItem(models.Model):
    structure = models.ForeignKey(FeeStructure, on_delete=models.CASCADE, related_name="items")
    category = models.ForeignKey(FeeCategory, on_delete=models.PROTECT)
    amount = models.PositiveIntegerField()
    compulsory = models.BooleanField(default=True)

    class Meta:
        ordering = ["category__order", "category__name"]
        unique_together = ("structure", "category")


class InstallmentPlan(models.Model):
    YEARLY, HALF, TERM, MONTHLY, CUSTOM = "YEARLY", "HALF", "TERM", "MONTHLY", "CUSTOM"
    FREQUENCIES = [
        (YEARLY, "Yearly"), (HALF, "6 months"), (TERM, "Term-wise"),
        (MONTHLY, "Monthly"), (CUSTOM, "Custom"),
    ]
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="plans")
    name = models.CharField(max_length=40)
    frequency = models.CharField(max_length=8, choices=FREQUENCIES)

    class Meta:
        ordering = ["id"]
        unique_together = ("year", "name")

    def __str__(self):
        return self.name


class PlanSlot(models.Model):
    plan = models.ForeignKey(InstallmentPlan, on_delete=models.CASCADE, related_name="slots")
    label = models.CharField(max_length=40)
    due_date = models.DateField()
    share = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])

    class Meta:
        ordering = ["due_date", "id"]


class Student(models.Model):
    admission_no = models.CharField("Admission number", max_length=30, unique=True)
    name = models.CharField("Student name", max_length=120)
    parent_name = models.CharField("Parent or guardian", max_length=120)
    phone = models.CharField("Parent WhatsApp number", max_length=10, validators=[phone_ok])
    parent = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="children", editable=False
    )
    active = models.BooleanField("Studying here", default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.admission_no})"


class Enrollment(models.Model):
    """One student in one academic year."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="enrollments")
    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="enrollments")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, verbose_name="Class")
    section = models.CharField(max_length=5, blank=True, default="A")
    structure = models.ForeignKey(FeeStructure, on_delete=models.PROTECT, verbose_name="Fee structure")
    plan = models.ForeignKey(InstallmentPlan, on_delete=models.PROTECT, verbose_name="Payment plan")
    is_new = models.BooleanField("New admission this year", default=False)
    joined_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["school_class__order", "section", "student__name"]
        unique_together = ("student", "year")

    def __str__(self):
        return f"{self.student.name}, {self.year}"

    @property
    def class_label(self):
        return f"{self.school_class} {self.section}".strip()

    @property
    def token(self):
        return signing.dumps(self.pk, salt="pay-link")

    @property
    def pay_path(self):
        return reverse("pay", args=[self.token])


class StudentFee(models.Model):
    """What differs for one student: an optional fee they take, or their own amount."""
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="custom_fees")
    category = models.ForeignKey(FeeCategory, on_delete=models.CASCADE)
    included = models.BooleanField(default=True)
    amount = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        unique_together = ("enrollment", "category")


class Installment(models.Model):
    """Generated by services.generate_schedule. `paid` is refreshed by services.reallocate."""
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="installments")
    label = models.CharField(max_length=40)
    due_date = models.DateField(db_index=True)
    amount = models.PositiveIntegerField()
    paid = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["due_date", "id"]

    @property
    def balance(self):
        return self.amount - self.paid

    @property
    def status(self):
        if self.balance <= 0:
            return "paid"
        if self.due_date < today():
            return "overdue"
        if self.due_date == today():
            return "due"
        return "part" if self.paid else "upcoming"

    @property
    def status_label(self):
        return {"paid": "Paid", "overdue": "Overdue", "due": "Due today",
                "part": "Part paid", "upcoming": "Upcoming"}[self.status]

    @property
    def days_late(self):
        return (today() - self.due_date).days


class InstallmentLine(models.Model):
    installment = models.ForeignKey(Installment, on_delete=models.CASCADE, related_name="lines")
    category = models.ForeignKey(FeeCategory, on_delete=models.PROTECT)
    amount = models.PositiveIntegerField()
    paid = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["category__order", "id"]


class Payment(models.Model):
    PENDING, CONFIRMED, REJECTED, CANCELLED = "PENDING", "CONFIRMED", "REJECTED", "CANCELLED"
    STATUSES = [(PENDING, "Waiting for approval"), (CONFIRMED, "Received"),
                (REJECTED, "Not found"), (CANCELLED, "Cancelled")]
    MODES = [("CASH", "Cash"), ("UPI", "UPI"), ("BANK", "Bank transfer"), ("CHEQUE", "Cheque"), ("CARD", "Card")]

    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT, related_name="payments")
    amount = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    mode = models.CharField(max_length=6, choices=MODES, default="CASH")
    reference = models.CharField("Reference number", max_length=60, blank=True)
    paid_on = models.DateField(default=today, db_index=True)
    status = models.CharField(max_length=9, choices=STATUSES, default=PENDING, db_index=True)
    receipt_no = models.CharField(max_length=30, unique=True, null=True, blank=True)
    # Frozen when the payment is confirmed, so a receipt never changes later.
    breakdown = models.JSONField(default=list, blank=True)
    balance_after = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    form_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_on", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["reference"], name="one_payment_per_upi_reference",
                condition=models.Q(mode="UPI", status__in=["PENDING", "CONFIRMED"]) & ~models.Q(reference=""),
            )
        ]

    def __str__(self):
        return self.receipt_no or f"Payment {self.pk}"


class ActivityLog(models.Model):
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=250)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
