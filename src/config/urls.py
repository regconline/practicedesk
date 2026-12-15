from django.conf import settings
from django.urls import include, path
from django.views.generic import RedirectView

from accounts import views as account_views
from audit import views as audit_views
from billing import views as billing_views
from bookings import calendar_views
from bookings import staff_views as booking_views
from clinical import views as clinical_views
from operations import views as ops_views
from patients import views as patient_views
from platform_admin.admin import console
from portal import views as portal_views
from practices import setup_views
from practices import views as practice_views
from privacy import views as privacy_views
from reports import views as report_views
from staff import views as staff_views
from subscriptions import views as subscription_views
from telehealth import views as video_views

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
    # Daily work (Phase 4)
    path("desk/calendar/", calendar_views.calendar, name="calendar"),
    path("desk/calendar/new/", calendar_views.staff_booking, name="staff-booking"),
    path("desk/calendar/block/", calendar_views.block_time, name="calendar-block"),
    path("desk/calendar/print/", calendar_views.daily_printout, name="calendar-print"),
    path("desk/bookings/<uuid:public_id>/move/", calendar_views.move, name="booking-move"),
    path("desk/reception/", calendar_views.reception, name="reception"),
    path("desk/reception/<uuid:public_id>/check-in/", calendar_views.check_in, name="check-in"),
    path("desk/reception/<uuid:public_id>/queue/", calendar_views.set_queue, name="queue-set"),
    path("desk/reception/<uuid:public_id>/tablet/", calendar_views.tablet, name="tablet"),
    path("desk/reception/running-late/", calendar_views.running_late, name="running-late"),
    path("desk/patients/", patient_views.patient_list, name="patients"),
    path("desk/patients/new/", patient_views.patient_new, name="patient-new"),
    path("desk/patients/import/", ops_views.import_patients, name="import-patients"),
    path("desk/patients/import/<uuid:public_id>/rollback/", ops_views.import_rollback, name="import-rollback"),
    path("desk/patients/<uuid:public_id>/", patient_views.patient_file, name="patient-file"),
    path("desk/patients/<uuid:public_id>/edit/", patient_views.patient_edit, name="patient-edit"),
    path("desk/patients/<uuid:public_id>/link/", patient_views.relationship_add, name="patient-relationship"),
    path("desk/patients/<uuid:public_id>/merge/", patient_views.merge, name="patient-merge"),
    path("desk/patients/<uuid:public_id>/unmerge/", patient_views.unmerge, name="patient-unmerge"),
    path("desk/consents/<uuid:public_id>/withdraw/", patient_views.consent_withdraw, name="consent-withdraw"),
    path("desk/tasks/", ops_views.tasks, name="tasks"),
    path("desk/tasks/<uuid:public_id>/done/", ops_views.task_done, name="task-done"),
    # Clinical (Phase 5)
    path("desk/clinical/", clinical_views.inbox, name="clinical-inbox"),
    path("desk/clinical/sign-batch/", clinical_views.batch_sign, name="batch-sign"),
    path("desk/clinical/icd10/", clinical_views.icd_search, name="icd-search"),
    path("desk/patients/<uuid:patient_id>/consult/", clinical_views.encounter_start, name="encounter-start"),
    path("desk/encounters/<uuid:public_id>/", clinical_views.encounter, name="encounter"),
    path("desk/encounters/<uuid:public_id>/autosave/", clinical_views.note_autosave, name="note-autosave"),
    path("desk/encounters/<uuid:public_id>/sign/", clinical_views.note_sign, name="note-sign"),
    path("desk/encounters/<uuid:public_id>/addendum/", clinical_views.addendum, name="note-addendum"),
    path("desk/encounters/<uuid:public_id>/record/", clinical_views.record_clinical, name="clinical-record"),
    path("desk/encounters/<uuid:public_id>/results/", clinical_views.result_upload, name="result-upload"),
    path("desk/encounters/<uuid:public_id>/documents/new/", clinical_views.document_new, name="document-new"),
    path("desk/results/<uuid:public_id>/review/", clinical_views.result_review, name="result-review"),
    path("desk/results/<uuid:public_id>/file/", clinical_views.result_file, name="result-file"),
    path("desk/documents/<uuid:public_id>/", clinical_views.document, name="document"),
    path("desk/documents/<uuid:public_id>/issue/", clinical_views.document_issue, name="document-issue"),
    path("desk/documents/<uuid:public_id>/pdf/", clinical_views.document_pdf, name="document-pdf"),
    path("desk/documents/<uuid:public_id>/cancel/", clinical_views.document_cancel, name="document-cancel"),
    path("desk/documents/<uuid:public_id>/replace/", clinical_views.document_replace, name="document-replace"),
    path("verify/", clinical_views.verify, name="verify"),
    path("verify/<str:code>", clinical_views.verify, name="verify-code"),
    path("verify/<str:code>/report", clinical_views.verify_report, name="verify-report"),
    # Video (Phase 6)
    path("desk/video/<uuid:public_id>/", video_views.staff_call, name="video-staff"),
    path("desk/video/<uuid:public_id>/signal", video_views.staff_signal, name="video-staff-signal"),
    path("desk/video/<uuid:public_id>/action/", video_views.staff_action, name="video-action"),
    path("desk/video/<uuid:public_id>/status/", video_views.status_json, name="video-status"),
    # Portal delivery, reports, privacy (Phase 8); subscription and support (Phase 9)
    path("desk/documents/<uuid:public_id>/share/", portal_views.staff_share, name="document-share"),
    path("desk/reports/", report_views.index, name="reports"),
    path("desk/recalls/", report_views.recalls, name="recalls"),
    path("desk/privacy/", privacy_views.desk, name="privacy"),
    path("desk/export/", privacy_views.export, name="export"),
    path("desk/subscription/", subscription_views.subscription, name="subscription"),
    # Billing (Phase 7)
    path("desk/billing/", billing_views.invoices, name="invoices"),
    path("desk/billing/new/", billing_views.invoice_new, name="invoice-new"),
    path("desk/billing/cash-up/", billing_views.cash_up, name="cash-up"),
    path("desk/billing/ageing/", billing_views.ageing, name="ageing"),
    path("desk/billing/claims.csv", billing_views.claims_csv, name="claims-csv"),
    path("desk/billing/codes/", billing_views.items, name="billing-items"),
    path("desk/billing/banking/", billing_views.banking, name="banking"),
    path("desk/billing/online/", billing_views.gateways, name="gateways"),
    path("desk/billing/<uuid:public_id>/", billing_views.invoice_detail, name="invoice-detail"),
    path("desk/billing/<uuid:public_id>/pdf/", billing_views.invoice_pdf, name="invoice-pdf"),
    path("desk/patients/<uuid:patient_id>/statement/", billing_views.statement, name="statement"),
    path("webhooks/paystack/", billing_views.paystack_webhook, name="webhook-paystack"),
    path("webhooks/yoco/", billing_views.yoco_webhook, name="webhook-yoco"),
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
