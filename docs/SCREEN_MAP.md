# Screen map

Phone-first (360 px). Every screen has empty, loading, error and success states. **Bold** = main action.

## 1. Booking page — `practicedesk.regcdigital.co.za/b/<slug>/` or verified custom host (noindex)
1. Practice card (logo, name, welcome line, practitioners with council numbers, services, schemes, address/map, hours, call/WhatsApp in hours, policies, emergency 10177 / 112, privacy notice, "Manage my booking")
2. Booking wizard: who → visit type → service & practitioner ("First available") → date & time (waiting list when full) → patient details → medical aid (only if chosen) → reason → payment choice → consents (separate, unticked) → review → **Send request**
3. Request received (reference, "not yet confirmed")
4. Manage booking (code check) → cancel / request new time
5. Virtual visit: device test → location & callback → telehealth consent → waiting room → call

## 2. Patient portal — `/portal/` (one-time code)
Sign-in (email/SMS code, passkey) · Upcoming visits · Forms · My details · Documents (code per open) · Invoices & receipts · Consents · Carer access · Join video

## 3. Staff app — `practicedesk.regcdigital.co.za/app/`
- **Sign-in**: password + passkey/TOTP · recovery · lock screen (keeps drafts) · practice switcher · devices & sessions
- **Setup checklist** (12 steps, resumable, live preview, publish — blocked until practitioner `Verified`)
- **Home** by role (reception / practitioner / owner); every number opens its list
- **Booking inbox**: requests with hold timer → confirm / propose time / ask info / decline; cover check; quote & deposit
- **Calendar**: day / week / list by practitioner, room, visit type; walk-in, phone booking, recurring, blocked time; drag → confirm dialog
- **Reception desk**: check-in (identity, details, forms), live queue, running-late notice, tablet mode, daily printout
- **Patients**: search, duplicate warnings, merge (review + undo), import CSV wizard, patient file (summary banner: name, DOB, file no., alerts)
- **Consultation workspace**: summary · history · note (autosave, conflict guard) · vitals chart · ICD-10 search · results to review · actions
- **Documents**: compose → preview → fresh-MFA sign screen (shows exactly what is signed) → issued; cancel/replace; deliver (recipient check)
- **Video room**: admit from waiting room, notes beside video, guests, screen share, audio fallback, convert to phone/in-person
- **Billing**: quotes, invoices, credit notes, payments, allocations, refunds, statements, claim-ready PDF/CSV, claim tracker, ageing, cash-up
- **Tasks & follow-ups**, recalls
- **Reports** (with definitions, filters, CSV/PDF export, MFA re-check)
- **Settings**: practice, sites & rooms, practitioners & registration, team & roles, services, hours, schemes, payments, booking page, domains, consents & templates, messages, security & sessions, data export, retention, audit log, subscription
- "Need a full website?" (quiet link, staff only)

## 4. Public verification — `/v/` (noindex, rate-limited)
Scan result (status, type, date, practice, practitioner, initials) · upload PDF → `Valid / Altered / Cancelled / Replaced / Expired / Cannot confirm / Not found` · report suspicious document

## 5. RegC admin console — separate host, MFA, no clinical views
Practices (create, verify, suspend, close) · Practitioner verification queue · Plans, prices, discounts, flags · Usage & bills (with calculations) · Platform invoices & Paystack · Support access requests · Health, message failures, domain status · Schemes, ICD-10 versions, templates, legal text · Incidents
