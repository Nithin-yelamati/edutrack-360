from django.contrib import messages as flash
from django.contrib.auth.models import User
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from academics.models import Picture, sections
from exams.views import file
from fees.context import chosen_year
from fees.models import Enrollment, UserProfile
from fees.services import log

from . import pdf
from . import services as s
from .access import desk
from .forms import StaffInfoForm
from .models import Branch, DeskSettings, IdCard


def card_data(cards, request):
    """What is drawn on each card."""
    from .views import full_url
    look, out = DeskSettings.load(), []
    pictures = {b.pk: pdf.branch_pictures(b) for b in {c.branch for c in cards}}
    photos = Picture.load([f"student:{c.student_id}" if c.student_id else f"staff:{c.staff_id}" for c in cards])
    for c in cards:
        logo, sign = pictures[c.branch_id]
        d = {"school": c.branch.name, "address": c.branch.address, "phone": c.branch.phone, "logo": logo, "sign": sign, "name": c.owner, "number": c.number,
             "until": f"{c.year.end_date:%d %b %Y}", "link": full_url(request, reverse("verify_card", args=[c.token]))}
        if c.student_id:
            x, st = s.info(c.student), c.student
            guardian = st.guardians.filter(is_primary=True).first()
            d |= {"kind": f"Student, {c.year}", "photo": photos.get(f"student:{st.pk}"), "rows": [
                ("Class", c.enrollment.class_label), ("Adm. no.", st.admission_no), ("Born", s.day(x.dob)), ("Blood", x.blood if look.id_blood else ""), ("Parent", st.parent_name if look.id_parent else "")],
                "back": [f"Parent: {guardian.phone if guardian else st.phone}" if look.id_parent else "", f"Emergency: {x.emergency}" if x.emergency else "", x.address if look.id_address else ""]}
        else:
            x = s.staff_info(c.staff)
            d |= {"kind": f"Staff, {c.year}", "photo": photos.get(f"staff:{c.staff_id}"), "rows": [("Post", x.designation), ("Emp. no.", x.employee_no), ("Blood", x.blood if look.id_blood else "")],
                  "back": [f"Emergency: {x.emergency}" if x.emergency else ""]}
        out.append(d)
    return out


def staff_people():
    return User.objects.filter(is_active=True).exclude(profile__role=UserProfile.PARENT).filter(Q(profile__isnull=False) | Q(is_superuser=True)).select_related("staff_info").order_by("first_name", "username")


@desk()
def cards(request):
    year = chosen_year(request)
    if not year:
        return redirect("home")
    rooms = list(sections(year))
    people = list(Enrollment.objects.filter(year=year, student__active=True).select_related("student", "school_class").order_by("school_class__order", "section", "student__name"))
    if request.method == "POST":
        kind, _, pk = request.POST.get("what", "").partition(":")
        chosen, staff = [], []
        if kind == "all":
            chosen = people
        elif kind == "class":
            chosen = [e for e in people if str(e.school_class_id) == pk]
        elif kind == "section":
            room = next((r for r in rooms if str(r.pk) == pk), None)
            chosen = [e for e in people if room and (e.school_class_id, e.section) == (room.school_class_id, room.name)]
        elif kind == "staff":
            staff = list(staff_people())
        elif kind == "some":
            picked, who = set(request.POST.getlist("e")), set(request.POST.getlist("u"))
            chosen, staff = [e for e in people if str(e.pk) in picked], [u for u in staff_people() if str(u.pk) in who]
        if not chosen and not staff:
            flash.error(request, "Choose at least one person.")
            return redirect("id_cards")
        made = s.make_cards(chosen, staff, year, request.user)
        rows = IdCard.objects.filter(year=year, status=IdCard.ACTIVE).filter(Q(student__in=[e.student_id for e in chosen]) | Q(staff__in=staff)).select_related("student", "staff", "enrollment__school_class", "branch", "year")
        if "new" in request.POST:
            rows = rows.filter(printed_at=None)
        order = {e.student_id: n for n, e in enumerate(chosen)}
        rows = sorted(rows, key=lambda c: (c.student_id is None, order.get(c.student_id, 0), c.owner))
        if not rows:
            flash.info(request, "All these cards were already printed. Untick \"Only cards not printed yet\" to print them again.")
            return redirect("id_cards")
        IdCard.objects.filter(pk__in=[c.pk for c in rows], printed_at=None).update(printed_at=timezone.now())
        log(request.user, f"Printed {len(rows)} ID cards, {made} new")
        return file(pdf.id_sheets(card_data(rows, request), request.POST.get("sides") if request.POST.get("sides") in ("front", "back") else "both"), f"id cards {year}", "pdf")
    active = {c.student_id: c for c in IdCard.objects.filter(year=year, status=IdCard.ACTIVE, student__isnull=False)}
    photos = set(Picture.objects.filter(key__startswith="student:").values_list("key", flat=True))
    q = request.GET.get("q", "").strip()
    found = IdCard.objects.select_related("student", "staff", "year", "replaces")
    found = found.filter(Q(number__icontains=q) | Q(student__name__icontains=q) | Q(student__admission_no__icontains=q) | Q(staff__first_name__icontains=q)) if q else found.filter(Q(status=IdCard.REPLACED) | Q(replaces__isnull=False))
    staff = list(staff_people())
    return render(request, "certificates/cards.html", {
        "rooms": rooms, "classes": sorted({r.school_class for r in rooms}, key=lambda c: c.order), "people": people, "staff": staff, "level": request.level, "found": found[:60], "q": q,
        "pending": [e for e in people if e.student_id not in active], "unprinted": sum(c.printed_at is None for c in active.values()), "made": len(active),
        "no_photo": [e for e in people if f"student:{e.student_id}" not in photos]})


@desk(2)
@require_POST
def replace(request, pk):
    why = request.POST.get("why", "").strip()
    try:
        if not why:
            raise s.DeskError("Write why, for example lost or damaged.")
        new = s.replace_card(get_object_or_404(IdCard, pk=pk), request.user, why)
        flash.success(request, f"The old card is not valid any more. New card {new.number} is ready to print.")
    except s.DeskError as error:
        flash.error(request, str(error))
    return redirect(f"{reverse('id_cards')}?q={request.POST.get('q', '')[:40]}")


@desk()
def staff_info(request, pk):
    person = get_object_or_404(staff_people(), pk=pk)
    form = StaffInfoForm(request.POST or None, instance=s.staff_info(person))
    if Branch.objects.count() < 2:
        del form.fields["branch"]
    if request.method == "POST" and form.is_valid():
        form.save()
        if request.FILES.get("photo"):
            try:
                Picture.save_upload(f"staff:{pk}", request.FILES["photo"])
            except ValueError as error:
                flash.error(request, str(error))
        flash.success(request, "Saved.")
        return redirect("id_cards")
    return render(request, "certificates/staff_info.html", {"form": form, "person": person, "key": f"staff:{pk}", "photo": Picture.objects.filter(key=f"staff:{pk}").exists()})


def verify_card(request, token):
    card = IdCard.objects.select_related("student", "staff", "enrollment__school_class", "branch", "year").filter(token=token).first()
    return render(request, "certificates/verified_card.html", {"c": card, "post": s.staff_info(card.staff).designation if card and card.staff_id else ""}, status=200 if card else 404)
