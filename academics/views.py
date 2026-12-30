import re
import secrets

from django import forms
from django.contrib import messages as flash
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import ProtectedError, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from fees.access import ADMIN, ACCOUNTANT, STAFF, admin_only, allow
from fees.context import chosen_year
from fees.models import Student, UserProfile, phone_ok
from fees.services import log

from .models import Picture, Room, Subject, Teacher, Teaching, sections


class TeacherForm(forms.ModelForm):
    login = forms.ModelChoiceField(User.objects.none(), required=False, label="Existing staff login", empty_label="Make a new login")
    name = forms.CharField(max_length=150, required=False)
    username = forms.RegexField(r"^[\w.@+-]+$", max_length=150, required=False)
    signature = forms.ImageField(required=False, label="Signature picture (for report cards)")

    class Meta:
        model = Teacher
        fields = ["phone", "max_week", "max_day", "active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].validators.append(phone_ok)
        if self.instance.pk:
            del self.fields["login"], self.fields["username"]
            self.initial["name"] = self.instance.name
        else:
            self.fields["login"].queryset = User.objects.filter(teacher=None, is_active=True, profile__role__in=["STAFF", "ACCOUNTANT", "ADMIN"])
            del self.fields["active"]
            self.order_fields(["login", "name", "username"])

    def clean(self):
        data = super().clean()
        if not data.get("login") and not data.get("name"):
            self.add_error("name", "Enter the teacher's name.")
        if "username" in self.fields and not data.get("login"):
            if not data.get("username"):
                self.add_error("username", "Choose a username.")
            elif User.objects.filter(username__iexact=data["username"]).exists():
                self.add_error("username", "This username is taken.")
        return data


@admin_only
def teachers(request, pk=None):
    teacher = get_object_or_404(Teacher, pk=pk) if pk else None
    form = TeacherForm(request.POST or None, request.FILES or None, instance=teacher)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            new = form.save(commit=False)
            if not teacher:
                user = d["login"]
                if not user:
                    user, password = User(username=d["username"], first_name=d["name"]), secrets.token_urlsafe(9)
                    user.set_password(password)
                    user.save()
                    UserProfile.objects.create(user=user, role=STAFF, message_categories=["ATTENDANCE", "ACADEMICS"])
                    request.session["staff_login"] = [user.username, password]
                new.user = user
            elif d["name"] != teacher.name:
                User.objects.filter(pk=teacher.user_id).update(first_name=d["name"])
            new.save()
            log(request.user, f"Saved the teacher {d['name'] or new.name}")
        if request.FILES.get("signature"):
            request.FILES["signature"].seek(0)
            try:
                Picture.save_upload(f"teacher:{new.pk}", request.FILES["signature"])
            except ValueError as error:
                flash.error(request, str(error))
        flash.success(request, "Teacher saved.")
        return redirect("teachers")
    rows = Teacher.objects.select_related("user").prefetch_related("teachings__subject", "teachings__section__school_class")
    return render(request, "academics/teachers.html", {
        "form": form, "teacher": teacher, "rows": rows, "login": not pk and request.session.pop("staff_login", None)})


SubjectForm = forms.modelform_factory(Subject, fields=["name", "order"])
RoomForm = forms.modelform_factory(Room, fields=["name", "seats", "is_lab"])


@admin_only
def lists(request):
    """Subjects and rooms: two short lists on one page."""
    subject, room = SubjectForm(prefix="s"), RoomForm(prefix="r")
    if request.method == "POST":
        if "delete" in request.POST:
            kind, _, pk = request.POST["delete"].partition(":")
            try:
                {"subject": Subject, "room": Room}[kind].objects.filter(pk=int(pk)).delete()
                flash.success(request, "Deleted.")
            except (ProtectedError, KeyError, ValueError):
                flash.error(request, "This is in use, so it cannot be deleted.")
            return redirect("academic_lists")
        subject = SubjectForm(request.POST if "s-name" in request.POST else None, prefix="s")
        room = RoomForm(request.POST if "r-name" in request.POST else None, prefix="r")
        form = subject if "s-name" in request.POST else room
        if form.is_valid():
            form.save()
            flash.success(request, "Added.")
            return redirect("academic_lists")
    return render(request, "academics/lists.html", {"subject": subject, "room": room, "subjects": Subject.objects.all(), "rooms": Room.objects.all()})


@admin_only
def allocation(request):
    """Who teaches what, one section at a time."""
    year = chosen_year(request)
    all_sections = list(sections(year)) if year else []
    if not all_sections:
        flash.error(request, "Add students first. Their classes and sections then appear here.")
        return redirect("students")
    wanted = request.POST.get("section") or request.GET.get("section")
    section = next((x for x in all_sections if str(x.pk) == wanted), all_sections[0])
    staff, rooms = Teacher.objects.filter(active=True).select_related("user"), Room.objects.all()
    if request.method == "POST":
        by_id, room_ids = {str(t.pk): t for t in staff}, {str(r.pk): r for r in rooms}
        with transaction.atomic():
            for subject in Subject.objects.all():
                teacher = by_id.get(request.POST.get(f"t_{subject.pk}"))
                if teacher:
                    count = request.POST.get(f"n_{subject.pk}", "")
                    Teaching.objects.update_or_create(section=section, subject=subject, defaults={
                        "teacher": teacher, "periods": min(int(count), 40) if count.isdigit() else 5, "lab": f"l_{subject.pk}" in request.POST})
                else:
                    Teaching.objects.filter(section=section, subject=subject).delete()
            section.class_teacher = by_id.get(request.POST.get("class_teacher"))
            section.room = room_ids.get(request.POST.get("room"))
            section.save()
            log(request.user, f"Changed who teaches {section}")
        flash.success(request, f"Saved for {section}.")
        return redirect(f"{request.path}?section={section.pk}")
    source = next((x for x in all_sections if str(x.pk) == request.GET.get("copy")), section)
    have = {t.subject_id: t for t in source.teachings.all()}
    load = dict(Teaching.objects.filter(section__year=year).order_by().values_list("teacher").annotate(n=Sum("periods")))
    staff = list(staff)
    for t in staff:
        t.load = load.get(t.pk, 0)
    return render(request, "academics/allocation.html", {
        "sections": all_sections, "section": section, "staff": staff, "rooms": rooms, "copied": source != section and source,
        "rows": [(x, have.get(x.pk)) for x in Subject.objects.all()], "total": sum(t.periods for t in have.values())})


@admin_only
def pictures(request):
    if request.method == "POST":
        for key in ("logo", "principal"):
            if request.FILES.get(key):
                try:
                    Picture.save_upload(key, request.FILES[key])
                    flash.success(request, "Picture saved.")
                except ValueError as error:
                    flash.error(request, str(error))
        return redirect("pictures")
    return render(request, "academics/pictures.html", {"have": set(Picture.objects.filter(key__in=["logo", "principal"]).values_list("key", flat=True))})


@allow(ADMIN, ACCOUNTANT, STAFF)
def picture(request, key):
    if not re.fullmatch(r"(logo|principal)(:\d+)?|(student|teacher|staff):\d+", key):
        raise Http404
    response = HttpResponse(bytes(get_object_or_404(Picture, key=key).data), content_type="image/png")
    response["Cache-Control"] = "private, max-age=60"
    return response


@allow(ADMIN, ACCOUNTANT)
def student_photo(request, pk):
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST" and request.FILES.get("photo"):
        try:
            Picture.save_upload(f"student:{pk}", request.FILES["photo"])
            flash.success(request, "Photo saved.")
        except ValueError as error:
            flash.error(request, str(error))
    return redirect("student", pk=student.pk)
