from django.urls import path

from . import views as v

urlpatterns = [
    path("timetable/", v.overview, name="timetable"),
    path("timetable/build/<int:pk>/", v.build, name="build"),
    path("timetable/build/<int:pk>/place/", v.place, name="slot_place"),
    path("timetable/view/<str:kind>/<int:pk>/", v.show, name="timetable_show"),
    path("timetable/auto/", v.auto, name="auto_timetable"),
    path("timetable/timings/", v.timings, name="timings"),
    path("timetable/timings/<int:pk>/", v.bell, name="bell"),
    path("timetable/rules/", v.rules, name="timetable_rules"),
    path("timetable/special/", v.special, name="special_days"),
    path("timetable/free/", v.free, name="free_teachers"),
    path("timetable/today/", v.day, name="timetable_day"),
    path("timetable/leave/", v.leaves, name="teacher_leaves"),
    path("timetable/leave/<int:pk>/", v.cover, name="cover"),
    path("timetable/cover/", v.cover_save, name="cover_save"),
    path("timetable/workload/", v.workload, name="workload"),
    path("timetable/history/", v.history, name="timetable_history"),
    path("my-day/", v.my_day, name="my_day"),
]
