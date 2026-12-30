from django.urls import path

from . import portal as p
from . import views as v

urlpatterns = [
    path("school/teachers/", v.teachers, name="teachers"),
    path("school/teachers/<int:pk>/", v.teachers, name="teacher_edit"),
    path("school/lists/", v.lists, name="academic_lists"),
    path("school/teaching/", v.allocation, name="allocation"),
    path("school/pictures/", v.pictures, name="pictures"),
    path("school/picture/<str:key>/", v.picture, name="picture"),
    path("students/<int:pk>/photo/", v.student_photo, name="student_photo"),
    path("child/<int:pk>/attendance/", p.attendance, name="child_attendance"),
    path("child/<int:pk>/results/", p.results, name="child_results"),
    path("child/<int:pk>/results/<int:exam>.pdf", p.card, name="child_card"),
    path("child/<int:pk>/timetable/", p.timetable, name="child_timetable"),
]
