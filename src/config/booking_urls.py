"""URLs served on a practice's booking address (subdomain or verified custom domain)."""

from django.urls import path

from bookings import public_views as v

urlpatterns = [
    path("", v.booking_home, name="public-home"),
    path("brand.css", v.brand_css, name="public-brand"),
    path("logo", v.logo, name="public-logo"),
    path("privacy", v.privacy, name="public-privacy"),
    path("book/", v.choose_time, name="public-times"),
    path("book/details/", v.details, name="public-details"),
    path("waiting-list/", v.waiting_list, name="public-wait"),
    path("manage/<str:token>/", v.manage, name="public-manage"),
    path("manage/<str:token>/visit.ics", v.calendar_file, name="public-ics"),
]

handler404 = "core.views.not_found"
handler500 = "core.views.server_error"
