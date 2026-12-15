# Data dictionary

Classification of every field. **P** public · **I** internal (operational, no personal data) · **PI** personal
information · **SPI** special personal information (POPIA s26: health, sex life, race, religion, biometrics,
criminal) · **S** secret. 🔒 = encrypted at field level with the practice's data key. # = keyed-hash lookup column.

Rules: SPI and 🔒 fields never appear in URLs, logs, messages, search indexes outside the database, analytics or error
reports. Every PI/SPI field must have a `PROCESSING_REGISTER` entry before release (CI check, Part 10 §1). Common
columns (`id` UUID, `practice_id`, timestamps, actors) are **I**.

## Practice

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Practice | trading_name, practice_number, council display, address, phone, hours, welcome_line, policies | legal_name, status, plan, slug, timezone, noindex, published_at, verification state | information_officer_name, information_officer_email, owner contact | — | — |
| Site / Room | name, address, parking_notes, access_notes | capacity, active | — | — | — |
| Domain | hostname | verification_token, dns_status, cert_status, checked_at | — | — | — |
| Branding | logo, colours, photo | contrast_ok | — | — | — |
| PracticeSetting | — | key, value (hold hours, reminders, session limits, required fields, VAT) | — | — | — |
| BankingDetails | — | changed_at, changed_by | — | — | account_number 🔒, branch 🔒 (shown on documents only) |
| HolidayClosure | date, message | — | — | — | — |

## People

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| User | — | is_active, last_login, locale | email, first_names, surname, mobile | — | password hash, passkeys, TOTP secret 🔒, recovery code hashes |
| Membership | — | role, permissions, status, ended_at | — | — | — |
| PractitionerProfile | display name, profession, council, registration_number, practice_number, photo | signature_method, signing_identity_id | full registered names, qualifications, conditions on practice | — | — |
| RegistrationCheck | — | state, checked_by, checked_at, next_due, method | evidence notes, ID check record | — | evidence files (private storage) |
| ConfidentialityUndertaking | — | version, accepted_at | user | — | — |

## Booking

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Service | name, duration, price (if shown), visit types | active, order | — | — | — |
| AvailabilityRule / TimeOff | — | weekday, start, end, room, buffer | leave reason (internal) | — | — |
| BookingRequest | — | reference, status, hold_expires_at, source, payment_choice | booker name & contact, relationship to patient | reason_for_visit 🔒, urgent-symptom answers 🔒 | manage_token_hash |
| SlotHold | — | practitioner, range, expires_at | — | — | — |
| Appointment | — | start, end, status, visit_type, room, quoted_fee | patient_id, location for virtual visit, callback_number | — | — |
| StatusEvent | — | from, to, at, actor, reason_code | free-text reason | — | — |
| WaitingListEntry | — | service, window, status | contact | — | — |

## Patient and medical aid

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Patient | — | file_number, legacy_file_number, status, archived_at | first_names, surname, date_of_birth, sex, gender, language, access needs, address | — | — |
| PatientIdentifier | — | type (SA ID / passport / none) | — | — | value 🔒, value_hash # |
| PatientContact | — | type, verified_at | mobile, email, emergency contact | — | — |
| Relationship | — | type, authority, consent basis, confidentiality blocks | linked person | — | — |
| Allergy / Condition / Medication / Immunisation | — | status, dates, coded value | — | substance/condition/medicine names, reactions, notes 🔒 | — |
| Scheme (platform) | name, plans | active, CMS reference | — | — | — |
| PracticeScheme | patient-facing note | network status, order, active | — | — | private staff note |
| PatientMedicalAid | — | scheme, plan, dependant_code | main member name & contact | — | membership_number 🔒, main member ID 🔒, card images (private) |
| CoverCheck | — | status, reference, date, staff, expected patient portion | — | authorisation details 🔒 | — |

## Consent

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| ConsentTemplate / ConsentVersion | wording, version | purpose, required, legal-review flag | — | — | — |
| ConsentRecord | — | version, method, at, given_by, basis | signatory name, relationship | — | — |
| ConsentWithdrawal | — | at, method | reason | — | — |

## Clinical and telehealth

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Encounter | — | type, status, started/ended, restricted_to | — | reason for remote care 🔒 | — |
| ClinicalNote / NoteAddendum | — | template, status, signed_at, signed_by, lock | — | body 🔒 (SOAP sections), addendum text 🔒 + reason | — |
| VitalSet | — | taken_at, taken_by | — | values (BP, pulse, temp, weight, height, SpO₂, glucose) | — |
| Diagnosis | — | primary flag, ICD-10 code, MIT version | — | code + description | — |
| ResultReview | — | received, reviewed_at, reviewer | — | result file (private), comments 🔒 | — |
| VideoSession / Participant / ConnectionEvent | — | provider, room id, join/leave, duration, quality | participant name, location confirmed | — | access token (never stored) |

## Documents

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| DocumentTemplate | — | type, version, legal-review flag | — | — | — |
| ClinicalDocument / DocumentVersion | type, issue date, status (via verify page) | version, state, sha256, cert serial, signing time, replaced_by | patient initials (verify page), patient name | content 🔒 (structured), PDF (immutable private storage) | — |
| Signature | — | kind (practitioner / platform seal), method, device, session, time, validation report | signer | — | — |
| VerificationCode | — | status | — | — | code_hash # (128-bit code never stored) |
| DocumentDelivery | — | channel, status, expires_at, opened_at | recipient | — | link_token_hash, access-code hash |

## Billing

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Quote / Invoice / CreditNote | — | number, dates, status, totals (Decimal), VAT | patient, member details | ICD-10 codes on lines | — |
| InvoiceLine | — | code, description, qty, amount | — | ICD-10 | — |
| Payment / Allocation / Refund | — | method, amount, reference, gateway ref, status | payer | — | gateway secret never stored here |
| ClaimTracker | — | status, dates, reference, amounts | — | — | — |
| CashUp | — | date, staff, method totals, difference, explanation | — | — | — |

## Operations, platform and oversight

| Entity | P | I | PI | SPI | S |
| --- | --- | --- | --- | --- | --- |
| Task / FollowUp | — | due, priority, status, assignee | patient link | reason 🔒 when clinical | — |
| OutboxEvent / Message | — | template, channel, status, attempts, provider id | recipient address | — (templates hold no clinical text) | — |
| Notification | — | type, read_at | — | — | — |
| Plan / Subscription / UsageEvent / PlatformInvoice | plan names, prices | counts, amounts, status | billing contact | — | Paystack authorisation 🔒 |
| SupportAccess | — | reason, scope, approved_by, starts/ends | RegC staff name | — | — |
| FeatureFlag | — | key, value | — | — | — |
| AuditEvent | — | action, object, result, at, ip, device, reason, prev_hash, hash | actor, patient file id | never clinical text | — |
| ExportJob | — | scope, status, file, requested_by | — | export file (private, short-lived) | — |
| RetentionRule / LegalHold | rule text | basis, period, applies_to | — | — | — |
| PrivacyRequest | — | type, due_date, status, identity check | requester | — | — |
| Incident | — | type, severity, timeline, notified_at | affected people count | details 🔒 | — |
| ProcessingRegister | data type, purpose, legal basis, recipients, location, retention | — | — | — | — |
