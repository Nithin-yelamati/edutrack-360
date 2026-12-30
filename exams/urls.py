from django.urls import path

from . import views as v

urlpatterns = [
    path("exams/", v.exams, name="exams"),
    path("exams/new/", v.exam_edit, name="exam_new"),
    path("exams/grades/", v.grades, name="grades"),
    path("exams/design/", v.design, name="card_design"),
    path("exams/reviews/", v.reviews, name="exam_reviews"),
    path("exams/student/<int:pk>/", v.student_exams, name="student_exams"),
    path("exams/<int:pk>/", v.exam, name="exam"),
    path("exams/<int:pk>/edit/", v.exam_edit, name="exam_edit"),
    path("exams/<int:pk>/step/", v.exam_step, name="exam_step"),
    path("exams/<int:pk>/papers/<int:cls>/", v.papers, name="papers"),
    path("exams/<int:pk>/student/<int:enr>/", v.student_marks, name="student_marks"),
    path("exams/<int:pk>/results/", v.results, name="exam_results"),
    path("exams/<int:pk>/ranks.<str:kind>", v.rank_export, name="rank_export"),
    path("exams/<int:pk>/remarks/<int:section>/", v.remarks, name="remarks"),
    path("exams/<int:pk>/cards/", v.cards, name="cards"),
    path("exams/<int:pk>/tickets/", v.tickets, name="tickets"),
    path("exams/<int:pk>/seating/", v.seating, name="seating"),
    path("exams/<int:pk>/retest/", v.retest, name="retest"),
    path("exams/marks/<int:paper>/<int:section>/", v.marks, name="marks"),
    path("exams/marks/<int:paper>/<int:section>/sheet.xlsx", v.marks_sheet, name="marks_sheet"),
    path("verify/ticket/<str:token>/", v.verify_ticket, name="verify_ticket"),
]
