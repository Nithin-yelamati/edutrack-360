from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect

from .models import UserProfile

ADMIN, ACCOUNTANT, STAFF, PARENT = UserProfile.ADMIN, UserProfile.ACCOUNTANT, UserProfile.STAFF, UserProfile.PARENT


def role_of(user):
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return ADMIN
    profile = getattr(user, "profile", None)
    return profile.role if profile else None


def message_categories(user):
    """The kinds of message this person may prepare."""
    from comms.models import CATEGORIES
    role = role_of(user)
    if role == ADMIN:
        return [key for key, _ in CATEGORIES]
    if role in (ACCOUNTANT, STAFF):
        return [key for key, _ in CATEGORIES if key in user.profile.message_categories]
    return []


def certificate_level(user):
    """0 none, 1 prepare, 2 issue what is approved, 3 approve."""
    role = role_of(user)
    return 3 if role == ADMIN else user.profile.certificates if role in (ACCOUNTANT, STAFF) else 0


def can_send(user):
    return role_of(user) == ADMIN or (role_of(user) in (ACCOUNTANT, STAFF) and user.profile.can_send)


def allow(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            role = role_of(request.user)
            if role is None and not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if role in roles:
                return view(request, *args, **kwargs)
            messages.error(request, "Your login does not have access to that page.")
            return redirect("home" if role else "landing")
        return wrapped
    return decorator


staff = allow(ADMIN, ACCOUNTANT)
admin_only = allow(ADMIN)
