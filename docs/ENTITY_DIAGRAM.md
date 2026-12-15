# Entity diagram

Every practice-owned table has `practice_id` (RLS), a UUID primary key, `created_at`, `updated_at`,
`created_by`, `updated_by`. Those common columns are omitted below. `practice_id` is the first column of
every common index. Records are archived, never deleted, except by the retention process.

```mermaid
erDiagram
  PRACTICE ||--o{ SITE : has
  SITE ||--o{ ROOM : has
  PRACTICE ||--o{ DOMAIN : "booking hosts"
  PRACTICE ||--|| BRANDING : has
  PRACTICE ||--o{ PRACTICE_SETTING : has
  PRACTICE ||--o{ HOLIDAY_CLOSURE : has
  PRACTICE ||--|| SUBSCRIPTION : billed_by
  PLAN ||--o{ SUBSCRIPTION : priced_by

  USER ||--o{ MEMBERSHIP : "belongs to"
  PRACTICE ||--o{ MEMBERSHIP : has
  ROLE ||--o{ MEMBERSHIP : grants
  ROLE }o--o{ PERMISSION : includes
  MEMBERSHIP ||--o| PRACTITIONER_PROFILE : "if clinician"
  PRACTITIONER_PROFILE ||--o{ REGISTRATION_CHECK : verified_by

  PRACTICE ||--o{ SERVICE : offers
  PRACTITIONER_PROFILE ||--o{ AVAILABILITY_RULE : works
  PRACTITIONER_PROFILE ||--o{ TIME_OFF : takes
  BOOKING_REQUEST ||--o| SLOT_HOLD : holds
  BOOKING_REQUEST ||--o| APPOINTMENT : "confirmed as"
  APPOINTMENT ||--o{ STATUS_EVENT : history
  SERVICE ||--o{ APPOINTMENT : for
  PRACTICE ||--o{ WAITING_LIST_ENTRY : has

  PATIENT ||--o{ PATIENT_IDENTIFIER : has
  PATIENT ||--o{ PATIENT_CONTACT : has
  PATIENT ||--o{ RELATIONSHIP : "linked to"
  PATIENT ||--o{ ALLERGY : has
  PATIENT ||--o{ CONDITION : has
  PATIENT ||--o{ MEDICATION : takes
  PATIENT ||--o{ IMMUNISATION : has
  PATIENT ||--o{ APPOINTMENT : attends
  PATIENT ||--o{ PATIENT_MEDICAL_AID : covered_by
  SCHEME ||--o{ PRACTICE_SCHEME : "accepted as"
  SCHEME ||--o{ PATIENT_MEDICAL_AID : of
  APPOINTMENT ||--o{ COVER_CHECK : checked

  CONSENT_TEMPLATE ||--o{ CONSENT_VERSION : versions
  CONSENT_VERSION ||--o{ CONSENT_RECORD : "agreed as"
  PATIENT ||--o{ CONSENT_RECORD : gives
  CONSENT_RECORD ||--o| CONSENT_WITHDRAWAL : "may end"

  APPOINTMENT ||--o| ENCOUNTER : becomes
  ENCOUNTER ||--o{ CLINICAL_NOTE : contains
  CLINICAL_NOTE ||--o{ NOTE_ADDENDUM : corrected_by
  ENCOUNTER ||--o{ VITAL_SET : records
  ENCOUNTER ||--o{ DIAGNOSIS : codes
  PATIENT ||--o{ RESULT_REVIEW : results

  APPOINTMENT ||--o| VIDEO_SESSION : "virtual via"
  VIDEO_SESSION ||--o{ PARTICIPANT : has
  VIDEO_SESSION ||--o{ CONNECTION_EVENT : logs

  DOCUMENT_TEMPLATE ||--o{ CLINICAL_DOCUMENT : renders
  CLINICAL_DOCUMENT ||--o{ DOCUMENT_VERSION : versions
  DOCUMENT_VERSION ||--o{ SIGNATURE : signed_by
  DOCUMENT_VERSION ||--|| VERIFICATION_CODE : verified_by
  DOCUMENT_VERSION ||--|| STORED_FILE : "stored as"
  DOCUMENT_VERSION ||--o{ DOCUMENT_DELIVERY : "shared via"

  PATIENT ||--o{ INVOICE : billed
  INVOICE ||--o{ INVOICE_LINE : has
  INVOICE ||--o{ ALLOCATION : settled_by
  PAYMENT ||--o{ ALLOCATION : allocates
  INVOICE ||--o{ CREDIT_NOTE : corrected_by
  PAYMENT ||--o{ REFUND : refunded_by
  INVOICE ||--o| CLAIM_TRACKER : tracks
  PRACTICE ||--o{ CASH_UP : daily

  PRACTICE ||--o{ TASK : has
  PATIENT ||--o{ FOLLOW_UP : needs
  PRACTICE ||--o{ OUTBOX_EVENT : sends
  OUTBOX_EVENT ||--o{ MESSAGE : produces

  SUBSCRIPTION ||--o{ USAGE_EVENT : counts
  SUBSCRIPTION ||--o{ PLATFORM_INVOICE : bills
  PRACTICE ||--o{ SUPPORT_ACCESS : grants
  PRACTICE ||--o{ AUDIT_EVENT : logs
  PRACTICE ||--o{ EXPORT_JOB : exports
  PRACTICE ||--o{ PRIVACY_REQUEST : receives
  PRACTICE ||--o{ INCIDENT : reports
  RETENTION_RULE ||--o{ LEGAL_HOLD : overridden_by
```

Platform-wide tables (no `practice_id`, no patient data): `PLAN`, `PERMISSION`, `SCHEME` (RegC-maintained),
`ICD10_VERSION`, `ICD10_CODE`, `FEATURE_FLAG`, `PROCESSING_REGISTER`, `RETENTION_RULE` (defaults).

Database-level rules:

- `APPOINTMENT` and `SLOT_HOLD`: exclusion constraint `EXCLUDE USING gist (practitioner_id WITH =, tstzrange(start, end) WITH &&) WHERE status in active statuses`.
- Status columns: check constraints plus a transitions table enforced in services; every change writes `STATUS_EVENT`.
- Number sequences (invoice, receipt, credit note, file): per-practice counters updated with row locks.
- `DOCUMENT_VERSION`, `SIGNATURE`, `AUDIT_EVENT`: no `UPDATE`/`DELETE` grants for the app role.
