from django.urls import path

from . import cards as c
from . import views as v

urlpatterns = [
    path("certificates/", v.dashboard, name="certificates"),
    path("certificates/new/", v.create, name="certificate_new"),
    path("certificates/selected/", v.selected, name="certificates_selected"),
    path("certificates/<int:pk>/", v.certificate, name="certificate"),
    path("certificates/<int:pk>/step/", v.step, name="certificate_step"),
    path("certificates/<int:pk>/certificate.pdf", v.certificate_pdf, name="certificate_pdf"),
    path("certificates/register.<str:kind>", v.register, name="certificate_register"),
    path("certificates/designs/", v.designs, name="certificate_designs"),
    path("certificates/designs/new/", v.design, name="certificate_design_new"),
    path("certificates/designs/<int:pk>/", v.design, name="certificate_design"),
    path("certificates/designs/preview.pdf", v.design_preview, name="design_preview"),
    path("certificates/settings/", v.desk_settings, name="desk_settings"),
    path("certificates/branches/<int:pk>/", v.branch, name="branch"),
    path("certificates/details/", v.details, name="student_details"),
    path("certificates/details/sheet.xlsx", v.details_sheet, name="details_sheet"),
    path("certificates/details/<int:pk>/", v.student_info, name="student_info"),
    path("id-cards/", c.cards, name="id_cards"),
    path("id-cards/<int:pk>/replace/", c.replace, name="id_card_replace"),
    path("id-cards/staff/<int:pk>/", c.staff_info, name="staff_info"),
    path("verify/", v.verify, name="verify"),
    path("verify/certificate/<str:token>/", v.verify_certificate, name="verify_certificate"),
    path("verify/id/<str:token>/", c.verify_card, name="verify_card"),
    path("child/<int:pk>/certificates/", v.child, name="child_certificates"),
    path("child/<int:pk>/certificates/<int:cert>.pdf", v.child_pdf, name="child_certificate_pdf"),
]
