from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("certificates.urls")),
    path("", include("academics.urls")),
    path("", include("exams.urls")),
    path("", include("timetable.urls")),
    path("", include("comms.urls")),
    path("", include("fees.urls")),
]
