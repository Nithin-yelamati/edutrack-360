from django.urls import path

from . import attendance as a
from . import reports as r
from . import views as v

urlpatterns = [
    path("messages/", v.dashboard, name="messages"),
    path("messages/new/", v.compose, name="compose"),
    path("messages/selected/", v.selected, name="selected"),
    path("messages/group/<int:pk>/", v.group, name="group"),
    path("messages/group/<int:pk>/send/", v.queue, name="queue"),
    path("messages/<int:pk>/", v.message, name="message"),
    path("messages/<int:pk>/send/", v.message_send, name="message_send"),
    path("messages/<int:pk>/answer/", v.message_answer, name="message_answer"),
    path("messages/<int:pk>/cancel/", v.message_cancel, name="message_cancel"),
    path("messages/replies/", v.replies, name="replies"),
    path("messages/templates/", v.templates, name="templates"),
    path("messages/templates/new/", v.template_edit, name="template_new"),
    path("messages/templates/<int:pk>/", v.template_edit, name="template_edit"),
    path("messages/student/<int:pk>/", v.timeline, name="timeline"),
    path("messages/student/<int:pk>/fee/", v.fee_draft, name="fee_draft"),
    path("messages/student/<int:pk>/contact/", v.guardian_edit, name="guardian_new"),
    path("messages/contact/<int:pk>/", v.guardian_edit, name="guardian_edit"),
    path("messages/contact/<int:pk>/do/", v.guardian_do, name="guardian_do"),
    path("messages/reports/", r.report, name="message_reports"),
    path("messages/reports/export.<str:kind>", r.export, name="message_export"),
    path("notice/<str:token>/", v.notice, name="notice"),
    path("webhook/whatsapp/", v.webhook, name="whatsapp_webhook"),
    path("attendance/", a.register, name="attendance"),
    path("attendance/notify/", a.notify, name="notify"),
    path("attendance/leave/", a.leaves, name="student_leaves"),
    path("attendance/reports/", a.reports, name="attendance_reports"),
    path("attendance/student/<int:pk>/", a.history, name="attendance_history"),
    path("library/", v.library, name="library"),
    path("library/<int:pk>/return/", v.book_return, name="book_return"),
    path("library/<int:pk>/fine/", v.book_fine, name="book_fine"),
    path("settings/staff/", v.staff_list, name="staff_list"),
    path("settings/staff/<int:pk>/", v.staff_edit, name="staff_edit"),
]
