# Phases 4 to 10: what was built and tested

Date: 15 December 2026. Tested locally on PostgreSQL 16 with row-level security, the app connecting as the non-superuser `pd_app` role.

## Results
- 154 automated tests pass. Coverage 91.2% (gate 85%).
- ruff (lint and format), mypy strict, bandit and pip-audit are clean. `makemigrations --check` shows no missing migrations.

## Phase 4: front desk
Calendar (day and week), staff bookings with weekly repeats, blocked time and leave, moves with a confirmation step, reception queue, check-in with an identity tick, running-late notices, tablet hand-off with a staff lock, daily printout, tasks with backup escalation, patient files, relationships, merge and unmerge, consent withdrawal, and CSV patient import with mapping, preview and rollback.

## Phase 5: clinical
Encounters, autosaving notes with version checks, vitals with flags, allergies, conditions, medicines, immunisations, history, ICD-10 diagnoses from the active release, signing with a fresh second factor, addenda, batch signing, results upload and review, the seven document types, sealed PDFs, public verification by code or uploaded PDF, cancel and replace, and suspicious-document reports.

## Phase 6: video
Peer-to-peer WebRTC. The patient enters a joining code, consents and waits until admitted. Signalling by polling, admit, audio-only, end and convert to phone, with connection events and minute metering.

## Phase 7: billing
Invoices and quotes, VAT to the cent (half-up rounding), locking, number sequences, partial and over-payments with credit on account, refunds, credit notes, claim-ready checks, PDF and CSV, scheme payments, moving a balance to the patient, statements, ageing with reminders, cash-up, encrypted banking details (fresh sign-in, owner alert), and Paystack and Yoco online payments with signature checks, provider verification and idempotent webhooks.

## Phase 8: portal, reports, privacy
Patient sign-in by one-time code (no account enumeration), dependants through authorised carers, secure document delivery with 72-hour links and 5-minute file links, staff "stop access", eight reports with CSV (formula-injection safe), recalls, privacy requests and incidents, the processing register with an automated check, retention review, and full export.

## Phase 9: RegC admin
Monthly bill from fully paid visit invoices and the plan bands, grace period then a pause of new online bookings only, RegC Paystack payment (shows "not connected" until the key is set), owner-approved support access (maximum 60 minutes, banner, logged, no clinical data), and a platform health page.

## Phase 10: hardening
New tests cover the main journeys end to end. Defects found and fixed while testing:
- The public verification page failed to write its audit record (row-level security) and so refused every check. It now logs under the issuing practice.
- Staff bookings and moves could land on blocked time or leave. Both now refuse.
- The document screen crashed for prescriptions (template loop). Fixed.
- `import_icd10 --version` clashed with Django's own flag. It is now `--release`.
- An unknown reception queue value caused a server error. It now returns "bad request".

## Known gaps
- The Key Vault seal provider has not been tested against a real vault. The local provider is tested.
- No timestamp authority yet, so seals are not long-term (B-LTA).
- Video is peer-to-peer: no guests or interpreters, and a South African TURN relay must be configured (TURN_URLS).
- The video joining code goes by email, the same channel as the link. SMS is not built.
- Azure Communication Services video and email are "Not connected". iKhokha is not built.
- No accredited electronic signature provider, so prescriptions say "Print and sign in ink".
- Recovery codes are stored as an encrypted seed, not hashes (decision D12 is still open).
- Accessibility: forms have labels and status roles, but no automated accessibility audit has been run yet.
