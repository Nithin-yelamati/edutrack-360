"""Keeps the student's main phone number and the list of guardians in step."""
from django.utils import timezone

from .models import Guardian


def sync_primary(student, language=None, consent_by=None):
    """After the student form is saved, update the main contact."""
    main = student.guardians.filter(is_primary=True).first()
    twin = student.guardians.filter(phone=student.phone).first()
    if twin and twin != main:  # the new number belongs to another guardian: make them the main contact
        make_primary(twin)
        main = twin
    main = main or Guardian(student=student, is_primary=True)
    if main.pk and main.phone != student.phone:
        number_changed(main)
    main.name, main.phone = student.parent_name, student.phone
    if language:
        main.language = language
    if consent_by:
        main.consent_at, main.consent_by, main.consent_how = timezone.now(), consent_by, "Admission form"
    main.save()
    return main


def number_changed(guardian):
    """Consent and verification belong to a number, so a new number starts again."""
    guardian.verified_at = guardian.consent_at = guardian.opted_out_at = guardian.consent_by = None
    guardian.consent_how = guardian.code = ""


def make_primary(guardian):
    student = guardian.student
    student.guardians.filter(is_primary=True).exclude(pk=guardian.pk).update(is_primary=False)
    guardian.is_primary = True
    guardian.save()
    mirror(guardian)


def mirror(guardian):
    """The main contact is also the student's phone number, used for the parent login."""
    if guardian.is_primary:
        type(guardian.student).objects.filter(pk=guardian.student_id).update(
            parent_name=guardian.name, phone=guardian.phone)
