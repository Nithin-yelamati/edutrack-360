from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.landing, name="landing"),
    path("login/", LoginView.as_view(template_name="login.html", redirect_authenticated_user=True), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("home/", v.home, name="home"),
    path("year/", v.choose_year, name="choose_year"),
    # parents
    path("my-fees/", v.my_fees, name="my_fees"),
    path("pay/<str:token>/", v.pay, name="pay"),
    path("pay/<str:token>/qr.svg", v.pay_qr, name="pay_qr"),
    path("pay/<str:token>/receipt/<int:pk>.pdf", v.pay_receipt, name="pay_receipt"),
    # office
    path("dashboard/", v.dashboard, name="dashboard"),
    path("students/", v.students, name="students"),
    path("students/new/", v.student_new, name="student_new"),
    path("students/<int:pk>/", v.student, name="student"),
    path("students/<int:pk>/edit/", v.student_edit, name="student_edit"),
    path("students/<int:pk>/fees/", v.student_fees_save, name="student_fees_save"),
    path("students/<int:pk>/collect/", v.collect, name="collect"),
    path("students/<int:pk>/login/", v.parent_login, name="parent_login"),
    path("payments/", v.payments, name="payments"),
    path("payments/<int:pk>/approve/", v.payment_approve, name="payment_approve"),
    path("payments/<int:pk>/reject/", v.payment_reject, name="payment_reject"),
    path("payments/<int:pk>/cancel/", v.payment_cancel, name="payment_cancel"),
    path("receipts/<int:pk>.pdf", v.receipt, name="receipt"),
    path("export/dues.csv", v.export_dues, name="export_dues"),
    path("export/payments.csv", v.export_payments, name="export_payments"),
    # fee setup
    path("setup/", v.setup, name="setup"),
    path("setup/structure/<int:pk>/", v.structure, name="structure"),
    path("setup/structure/new/", v.structure_new, name="structure_new"),
    path("setup/categories/", v.categories, name="categories"),
    path("setup/categories/<int:pk>/", v.category_edit, name="category_edit"),
    path("setup/plans/", v.plans, name="plans"),
    path("setup/plans/<int:pk>/", v.plan, name="plan"),
    path("setup/years/", v.years, name="years"),
    path("settings/", v.school_settings, name="school_settings"),
    path("activity/", v.activity, name="activity"),
]
