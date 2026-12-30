from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect

from fees.access import certificate_level


def desk(level=1):
    """Staff with certificate access: 1 prepare, 2 issue, 3 approve."""
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            request.level = certificate_level(request.user)
            if request.level >= level:
                return view(request, *args, **kwargs)
            messages.error(request, "Your login does not have access to that page.")
            return redirect("certificates" if request.level else "landing")
        return wrapped
    return decorator
