from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect

from fees.access import ADMIN, role_of


def teacher_of(user):
    teacher = getattr(user, "teacher", None) if user.is_authenticated else None
    return teacher if teacher and teacher.active else None


def teaching_staff(view):
    """Admins and teachers. Sets request.is_admin and request.teacher."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        request.is_admin, request.teacher = role_of(request.user) == ADMIN, teacher_of(request.user)
        if request.is_admin or request.teacher:
            return view(request, *args, **kwargs)
        messages.error(request, "Only teachers and admins can open that page.")
        return redirect("home")
    return wrapped
