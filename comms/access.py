from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect

from fees.access import can_send, message_categories


def team(category=None):
    """Staff who may prepare messages; with a category, only those allowed that kind."""
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            request.allowed = message_categories(request.user)
            request.can_send = can_send(request.user)
            if request.allowed and (not category or category in request.allowed):
                return view(request, *args, **kwargs)
            messages.error(request, "Your login does not have access to that page.")
            return redirect("landing")
        return wrapped
    return decorator
