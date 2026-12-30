from .access import certificate_level, message_categories, role_of
from .models import AcademicYear, Payment, SchoolSettings


def chosen_year(request):
    years = AcademicYear.objects.all()
    picked = years.filter(pk=request.session.get("year")).first() if request.session.get("year") else None
    return picked or years.filter(is_current=True).first() or years.first()


def shell(request):
    data = {"school": SchoolSettings.load(), "role": role_of(request.user) if hasattr(request, "user") else None}
    if data["role"] in ("ADMIN", "ACCOUNTANT", "STAFF"):
        from comms.models import waiting
        data["cert_level"] = certificate_level(request.user)
        data["my_categories"] = message_categories(request.user)
        data["message_count"] = waiting().filter(category__in=data["my_categories"]).count()
        data["years"] = AcademicYear.objects.all()
        data["year"] = chosen_year(request)
        data["pending_count"] = Payment.objects.filter(status=Payment.PENDING).count()
    return data
