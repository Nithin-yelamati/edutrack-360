from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User

from .models import ActivityLog, SchoolClass, UserProfile


class ProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False


admin.site.unregister(User)


@admin.register(User)
class StaffAdmin(UserAdmin):
    """Fees are changed only through the site, so receipts and schedules always agree."""
    inlines = [ProfileInline]
    list_display = ["username", "first_name", "role", "is_active"]

    @admin.display(description="Role")
    def role(self, user):
        return "Admin" if user.is_superuser else getattr(getattr(user, "profile", None), "get_role_display", lambda: "-")()


@admin.register(SchoolClass)
class ClassAdmin(admin.ModelAdmin):
    list_display = ["name", "order"]


@admin.register(ActivityLog)
class LogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "user", "action"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
