"""URLs served on a practice's booking address (subdomain or verified custom domain)."""

from django.urls import path

from bookings import public_views as v
from portal import views as portal
from telehealth import views as video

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
    path("video/<str:token>/", video.patient_join, name="video-join"),
    path("video/<str:token>/call/", video.patient_call, name="video-call"),
    path("video/<str:token>/signal", video.patient_signal, name="video-signal"),
    path("portal/", portal.sign_in, name="portal-sign-in"),
    path("portal/code/", portal.enter_code, name="portal-code"),
    path("portal/home/", portal.home, name="portal-home"),
    path("portal/details/", portal.details, name="portal-details"),
    path("portal/upload/", portal.upload_result, name="portal-upload"),
    path("portal/consent/<uuid:public_id>/withdraw/", portal.withdraw_consent, name="portal-consent-withdraw"),
    path("portal/pay/<uuid:public_id>/", portal.pay_invoice, name="portal-pay"),
    path("portal/document/<str:token>/", portal.shared_document, name="portal-document"),
    path("portal/file/<str:signed>", portal.file_download, name="portal-file"),
    path("portal/sign-out/", portal.sign_out, name="portal-sign-out"),
]

handler404 = "core.views.not_found"
handler500 = "core.views.server_error"
