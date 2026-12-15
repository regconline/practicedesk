from django.conf import settings
from django.urls import include, path
from django.views.generic import RedirectView

from accounts import views as account_views
from audit import views as audit_views
from bookings import staff_views as booking_views
from platform_admin.admin import console
from practices import setup_views
from practices import views as practice_views
from staff import views as staff_views

urlpatterns = [
    path("", RedirectView.as_view(url="/desk/", permanent=False)),
    # Accounts (allauth: sign-in, password reset, authenticator app, passkeys, recovery codes, sessions)
    path("accounts/", include("allauth.urls")),
    path("accounts/lost-authenticator/", account_views.lost_authenticator, name="lost-authenticator"),
    path("accounts/security/", account_views.devices, name="account-security"),
    path("accounts/mfa-required/", account_views.mfa_required, name="mfa-required"),
    path("session/unlock/", account_views.session_unlock, name="session-unlock"),
    path("session/lock/", account_views.session_lock, name="session-lock"),
    path("legal/accept/", account_views.legal_accept, name="legal-accept"),
    path("invite/<str:token>/", staff_views.accept_invitation, name="invite-accept"),
    # Desk
    path("desk/", practice_views.desk_home, name="desk-home"),
    path("desk/switch/", practice_views.practice_switch, name="practice-switch"),
    path("desk/settings/security/", practice_views.security_settings, name="security-settings"),
    path("desk/staff/", staff_views.staff_list, name="staff-list"),
    path("desk/staff/invite/", staff_views.staff_invite, name="staff-invite"),
    path("desk/staff/<uuid:public_id>/role/", staff_views.staff_change_role, name="staff-role"),
    path("desk/staff/<uuid:public_id>/remove/", staff_views.staff_remove, name="staff-remove"),
    path("desk/staff/invitations/<uuid:public_id>/cancel/", staff_views.invite_revoke, name="invite-revoke"),
    path("desk/staff/mfa-resets/", staff_views.mfa_resets, name="mfa-resets"),
    path("desk/staff/mfa-resets/<uuid:public_id>/", staff_views.mfa_reset_decide, name="mfa-reset-decide"),
    path("desk/audit/", audit_views.audit_log, name="audit-log"),
    # Bookings (Phase 3)
    path("desk/bookings/", booking_views.inbox, name="booking-inbox"),
    path("desk/bookings/waiting-list/", booking_views.waiting, name="booking-waiting"),
    path("desk/bookings/<uuid:public_id>/", booking_views.request_detail, name="booking-detail"),
    path("desk/bookings/<uuid:public_id>/decide/", booking_views.decide, name="booking-decide"),
    # Setup (Phase 2)
    path("desk/setup/", setup_views.setup_home, name="setup-home"),
    path("desk/setup/details/", setup_views.setup_details, name="setup-details"),
    path("desk/setup/terms/", setup_views.setup_terms, name="setup-terms"),
    path("desk/setup/practitioners/", setup_views.setup_practitioners, name="setup-practitioners"),
    path("desk/setup/mode/", setup_views.setup_mode, name="setup-mode"),
    path("desk/setup/services/", setup_views.setup_services, name="setup-services"),
    path("desk/setup/services/<uuid:public_id>/", setup_views.setup_services, name="setup-service-edit"),
    path("desk/setup/hours/", setup_views.setup_hours, name="setup-hours"),
    path("desk/setup/rooms/", setup_views.rooms_add, name="setup-rooms-add"),
    path("desk/setup/payments/", setup_views.setup_schemes, name="setup-schemes"),
    path("desk/setup/branding/", setup_views.setup_branding, name="setup-branding"),
    path("desk/setup/policies/", setup_views.setup_policies, name="setup-policies"),
    path("desk/setup/publish/", setup_views.setup_publish, name="setup-publish"),
    path("desk/setup/qr.svg", setup_views.booking_qr, name="setup-qr"),
    path("desk/audit/export.csv", audit_views.audit_export, name="audit-export"),
    # RegC admin console (MFA and RegC staff only)
    path(settings.ADMIN_PATH, console.urls),
]

handler403 = "core.views.permission_denied"
handler404 = "core.views.not_found"
handler500 = "core.views.server_error"
