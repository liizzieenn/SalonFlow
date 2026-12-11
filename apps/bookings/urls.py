from django.urls import path

from . import views

app_name = "bookings"

urlpatterns = [
    path("", views.services_step, name="services"),
    path("staff/", views.staff_step, name="staff"),
    path("dates/", views.dates_step, name="dates"),
    path("slots/", views.slots_step, name="slots"),
    path("details/", views.details_step, name="details"),
    path("confirm/", views.confirm, name="confirm"),
]

# Client self-service, reached through the signed link in the confirmation.
urlpatterns += [
    path("manage/<str:token>/", views.manage, name="manage"),
    path("manage/<str:token>/cancel/", views.manage_cancel, name="manage_cancel"),
    path("manage/<str:token>/move/", views.manage_dates, name="manage_dates"),
    path("manage/<str:token>/move/slots/", views.manage_slots, name="manage_slots"),
    path(
        "manage/<str:token>/move/confirm/",
        views.manage_reschedule,
        name="manage_reschedule",
    ),
]
