import secrets
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Q
from django.utils import timezone

from fees.models import Enrollment, Student, phone_ok, today

LANGUAGES = [("en", "English"), ("te", "Telugu"), ("hi", "Hindi")]
CATEGORIES = [
    ("ATTENDANCE", "Attendance"), ("FEES", "Fees"), ("LIBRARY", "Library"), ("ACADEMICS", "Academics"),
    ("TRANSPORT", "Transport"), ("GENERAL", "General"), ("EMERGENCY", "Emergency"),
]


class Guardian(models.Model):
    RELATIONS = [(r, r) for r in ("Father", "Mother", "Guardian")]
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="guardians")
    name = models.CharField(max_length=120)
    relation = models.CharField(max_length=10, choices=RELATIONS, default="Guardian")
    phone = models.CharField("Mobile number", max_length=10, validators=[phone_ok])
    is_primary = models.BooleanField("Main contact", default=False)
    language = models.CharField("Preferred language", max_length=2, choices=LANGUAGES, default="en")
    muted = models.JSONField(default=list, blank=True)  # kinds of message they do not want
    verified_at = models.DateTimeField(null=True, blank=True)
    code = models.CharField(max_length=6, blank=True)
    code_at = models.DateTimeField(null=True, blank=True)
    consent_at = models.DateTimeField(null=True, blank=True)
    consent_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    consent_how = models.CharField(max_length=60, blank=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-is_primary", "id"]
        constraints = [
            models.UniqueConstraint(fields=["student", "phone"], name="one_guardian_per_number"),
            models.UniqueConstraint(fields=["student"], condition=Q(is_primary=True), name="one_main_contact"),
        ]

    def __str__(self):
        return self.name

    def problem(self, category):
        """Why this person cannot be messaged, or an empty string."""
        if self.opted_out_at:
            return "Has opted out of WhatsApp. Phone them instead."
        if not self.consent_at:
            return "No WhatsApp consent recorded. Record it, or phone them."
        if category in self.muted and category != "EMERGENCY":
            return f"Does not want {dict(CATEGORIES)[category].lower()} messages."
        return ""


class MessageTemplate(models.Model):
    """Staff can use their own templates at once. Everyone can use one after an admin approves it."""
    category = models.CharField(max_length=10, choices=CATEGORIES)
    kind = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    name = models.CharField(max_length=80)
    en = models.TextField("English", max_length=1000, blank=True)
    te = models.TextField("Telugu", max_length=1000, blank=True)
    hi = models.TextField("Hindi", max_length=1000, blank=True)
    meta_name = models.CharField(
        "Name of the matching template at Meta", max_length=100, blank=True,
        help_text="Only for the WhatsApp Business connection. The wording there must match, in the same three languages.",
    )
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.name


def new_token():
    return secrets.token_urlsafe(18)


class Attachment(models.Model):
    """A notice or circular. It is kept in the database, so it survives a server restart."""
    token = models.CharField(max_length=40, unique=True, default=new_token)
    name = models.CharField(max_length=120)
    mime = models.CharField(max_length=30)
    data = models.BinaryField()
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Batch(models.Model):
    """A group of messages reviewed and approved together."""
    title = models.CharField(max_length=120)
    form_key = models.UUIDField(unique=True, null=True)
    skipped = models.JSONField(default=list)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    approved_at = models.DateTimeField(null=True)


class Message(models.Model):
    DRAFT, SCHEDULED, SENDING, OPENED = "DRAFT", "SCHEDULED", "SENDING", "OPENED"
    PENDING, SENT, DELIVERED, READ = "PENDING", "SENT", "DELIVERED", "READ"
    FAILED, CANCELLED = "FAILED", "CANCELLED"
    STATUSES = [
        (DRAFT, "Waiting"), (SCHEDULED, "Scheduled"), (SENDING, "Sending"), (OPENED, "Opened in WhatsApp"),
        (PENDING, "Pending"), (SENT, "Sent"), (DELIVERED, "Delivered"), (READ, "Read"),
        (FAILED, "Failed"), (CANCELLED, "Cancelled"),
    ]
    UNSENT = [DRAFT, SCHEDULED, FAILED]
    GONE = [PENDING, SENT, DELIVERED, READ]

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="messages")
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="messages")
    guardian = models.ForeignKey(Guardian, on_delete=models.SET_NULL, null=True, related_name="messages")
    # Copied when sent, so history stays true if the contact changes later.
    to_name = models.CharField(max_length=120)
    to_phone = models.CharField(max_length=10)
    category = models.CharField(max_length=10, choices=CATEGORIES, db_index=True)
    template = models.ForeignKey(MessageTemplate, on_delete=models.SET_NULL, null=True, blank=True)
    language = models.CharField(max_length=2, choices=LANGUAGES)
    text = models.TextField(max_length=1000)
    params = models.JSONField(default=list, blank=True)  # values for the matching Meta template
    edited = models.BooleanField(default=False)
    attachment = models.ForeignKey(Attachment, on_delete=models.SET_NULL, null=True, blank=True)
    batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages")
    source = models.CharField(max_length=60, blank=True, db_index=True)  # what the system noticed, e.g. fee:12
    dedupe = models.CharField(max_length=100, unique=True, null=True, blank=True)
    status = models.CharField(max_length=9, choices=STATUSES, default=DRAFT, db_index=True)
    send_after = models.DateTimeField(null=True, blank=True)
    by_api = models.BooleanField(default=False)
    provider_id = models.CharField(max_length=120, blank=True, db_index=True)
    error = models.CharField(max_length=300, blank=True)
    cost = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def can_edit(self):
        return self.status in self.UNSENT


class MessageEvent(models.Model):
    """The audit trail: who did what to a message, and when."""
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="events")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    what = models.CharField(max_length=200)
    old_text = models.TextField(blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]


class Reply(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, null=True, related_name="replies")
    guardian = models.ForeignKey(Guardian, on_delete=models.SET_NULL, null=True)
    phone = models.CharField(max_length=15)
    text = models.TextField()
    provider_id = models.CharField(max_length=120, unique=True, null=True)
    noted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    seen = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]


class Attendance(models.Model):
    PRESENT, ABSENT, LATE, HALF, LEAVE, LEFT = "PRESENT", "ABSENT", "LATE", "HALF", "LEAVE", "LEFT"
    STATUSES = [(PRESENT, "Present"), (ABSENT, "Absent"), (LATE, "Late"), (HALF, "Half day"), (LEAVE, "On leave"), (LEFT, "Left early")]
    ALERTS = [ABSENT, LATE, LEFT]  # parents are told about these
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField(default=today, db_index=True)
    period = models.PositiveSmallIntegerField(default=0)  # 0 is the day register
    status = models.CharField(max_length=7, choices=STATUSES, default=PRESENT)
    time = models.TimeField(null=True, blank=True)
    reason = models.CharField(max_length=120, blank=True)
    marked_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    seen_at = models.DateTimeField(null=True, blank=True)  # when the parent confirmed the absence
    seen_note = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("enrollment", "date", "period")


class AttendanceSheet(models.Model):
    """One submitted register. There can be only one for a class, date and period."""
    year = models.ForeignKey("fees.AcademicYear", on_delete=models.CASCADE)
    school_class = models.ForeignKey("fees.SchoolClass", on_delete=models.CASCADE)
    section = models.CharField(max_length=5, blank=True)
    date = models.DateField()
    period = models.PositiveSmallIntegerField(default=0)
    submitted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("year", "school_class", "section", "date", "period")


class AttendanceChange(models.Model):
    mark = models.ForeignKey(Attendance, on_delete=models.CASCADE, related_name="changes")
    old = models.CharField(max_length=7)
    new = models.CharField(max_length=7)
    reason = models.CharField(max_length=200)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]


class LeaveRequest(models.Model):
    PENDING, APPROVED, REJECTED = "PENDING", "APPROVED", "REJECTED"
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="leaves")
    start = models.DateField("From")
    end = models.DateField("To")
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=8, default=PENDING, choices=[(PENDING, "Waiting"), (APPROVED, "Approved"), (REJECTED, "Not approved")])
    asked_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    decided_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start", "-id"]


class BookLoan(models.Model):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="loans")
    book = models.CharField(max_length=120)
    issued_on = models.DateField(default=today)
    due_on = models.DateField("Return by")
    returned_on = models.DateField(null=True, blank=True)
    fine_paid = models.BooleanField(default=False)

    class Meta:
        ordering = ["due_on", "id"]

    @property
    def days_late(self):
        return max(((self.returned_on or today()) - self.due_on).days, 0)


class PrepareRun(models.Model):
    """When the system last looked for new reminders."""
    at = models.DateTimeField()


def waiting():
    """Messages ready for staff now. A scheduled one joins when its time comes; it is never sent by itself."""
    return Message.objects.filter(
        Q(status=Message.DRAFT) | Q(status=Message.SCHEDULED, send_after__lte=timezone.now()))


def free_to_write(phone):
    """WhatsApp allows free text only within 24 hours of the parent's last message."""
    return Reply.objects.filter(phone=phone, provider_id__isnull=False, at__gt=timezone.now() - timedelta(hours=24)).exists()
