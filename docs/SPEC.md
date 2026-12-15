# RegC PracticeDesk: build specification

## Part 1. Role, product and scope

### Your role

Act as the senior product engineer, security engineer, UX designer and QA lead for **RegC PracticeDesk**, a product of REGC Digital Services (Pty) Ltd, South Africa. Build a production-quality, multi-tenant practice management and telehealth platform in Django on Microsoft Azure.

### The product in one paragraph

PracticeDesk lets a South African healthcare practice run its whole working day, in its rooms and online. Patients book through a branded booking page. The practice confirms every booking, checks the patient in, consults, writes notes, issues documents, invoices, records payment and follows up. RegC Digital sells it by subscription.

### Rules you must follow

1. Build everything as original work. Do not copy another product's code, text, layout or branding, and do not name any competing product in code, comments, commits, documentation or the interface.
2. Everything must work. No dead buttons, fake data, "coming soon" screens or silent failures. If a feature needs credentials you lack, build it fully behind an adapter, supply a local test adapter, and show "Not connected" in settings.
3. Never weaken security or patient privacy for speed. If a requirement conflicts with that, stop and ask.
4. Never invent legal, clinical or tariff content. Use editable templates marked for review.
5. Never put secrets or real patient data in code, tests, logs or the repository.
6. Design for a phone at 360 px wide first, then tablet and desktop.
7. Use South African defaults: English (South Africa), Africa/Johannesburg, Rand, +27 numbers, SA ID numbers and public holidays.
8. Keep plan limits, prices, tax settings and legal text in admin settings, never hard-coded.
9. At the end of each phase, report what works, what was tested, what failed and what I must do.

### Plans

| Plan | Practitioners | Other staff | Branding and address | Launch price |
| --- | --- | --- | --- | --- |
| Solo | 1 | 1 receptionist | RegC subdomain, "Powered by RegC Digital" shown | R799 a month, 50 consultations included, then R45 each, cap R3,750 |
| Practice | Up to 5 | Unlimited | Own booking domain, white label | R2,299 for up to 50 consultations, R3,750 for 51 to 100, then R15 each, cap R6,750 |
| Group | 20 or more, or several sites | Unlimited | White label, option of a dedicated database | Custom quote |

- Practices with 6 to 19 practitioners get a custom quote.
- Once-off setup: Solo R1,500, Practice R3,500. Solo gets a 30-day free trial. No VAT is added.
- A consultation counts once, when its invoice is fully paid. Cancelled bookings, extra documents and corrections never count.

### In scope

- One booking page per practice, with in-person and virtual booking
- Guided practice onboarding and booking page setup
- Calendar, booking inbox, reception desk and waiting room
- Patient files, clinical notes, documents and follow-ups
- Secure video consultations
- Invoices, receipts, payment recording and claim-ready documents
- Notifications, tasks, reports and a patient portal
- Security, MFA, audit, export and retention tools
- A RegC admin console for subscriptions and support

### Out of scope

- **A practice website.** RegC sells websites separately, so do not build home, about, blog, gallery, team or service-detail pages, a page builder, or extra pages. See the limits in Part 4.
- Submitting medical aid claims, checking benefits electronically or receiving remittances. The practice does this itself.
- Holding patient money. Patients pay the practice directly.
- A public directory or marketplace of doctors.
- Automated diagnosis or treatment advice.
- Emergency care. Every patient-facing page says so and shows 10177 and 112.

## Part 2. Azure and Django architecture

### Application stack

- Python and **Django 5.2 LTS**, [supported until April 2028](https://www.djangoproject.com/download/). Plan the upgrade to the next LTS.
- PostgreSQL in every environment, including local development.
- Server-rendered Django templates with HTMX, Alpine.js and Tailwind CSS. Use JavaScript modules only where needed, such as video and the calendar.
- A modular monolith, not microservices. Put business logic in service functions, not views or templates.
- Django REST Framework for a versioned API at `/api/v1/`, enabled only for features that need it.
- `django-allauth` for accounts, MFA and passkeys. WeasyPrint for PDFs. `django-storages` for Azure Blob Storage.
- Docker for a repeatable build, `uv` for locked dependencies, Ruff, mypy, pytest and Playwright.

### Django apps

`accounts`, `practices`, `staff`, `booking`, `scheduling`, `patients`, `consents`, `clinical`, `telehealth`, `documents`, `billing`, `medical_aid`, `notifications`, `tasks`, `reports`, `subscriptions`, `platform_admin`, `audit`, `integrations` and `core`.

### Azure services and free limits

| Need | Service | Free allowance | Period |
| --- | --- | --- | --- |
| Web app and jobs | Container Apps, Consumption plan | 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests a month | Always |
| Database | PostgreSQL Flexible Server B1MS | 750 hours, 32 GB storage, 32 GB backup | 12 months |
| Files | Blob Storage | 5 GB, 20,000 reads, 10,000 writes | 12 months |
| Secrets and keys | Key Vault | 10,000 transactions | 12 months |
| Images | Container Registry, Standard | 100 GB | 12 months |

Figures are from [Azure free services](https://azure.microsoft.com/en-gb/pricing/free-services/). Confirm them in the portal before provisioning.

### Working within the free tier

- The compute grant equals about 200 running hours a month at 0.25 vCPU and 0.5 GiB. Set minimum replicas to 0 and maximum to 1 at first. [Nothing is charged at zero replicas](https://learn.microsoft.com/azure/container-apps/billing).
- Show a light loading state for cold starts. Measure memory, because PDF generation may need 1 GiB, which halves the free hours.
- Do not use App Service Free in production. Its free allowance is 1 hour of compute a day.
- Use no Redis, Kubernetes, Front Door or always-on worker at launch. Use PostgreSQL for queues and short-lived cache.
- Write outgoing messages to a database outbox in the same transaction as the change. Try urgent messages straight after commit. A scheduled Container Apps Job retries failures and sends reminders every 5 minutes.
- Make every job safe to run twice. Use row locks so two workers never send the same message.
- Cache unwrapped encryption keys in memory for a short time, to stay within the Key Vault allowance.
- Set budget alerts at R100, R300 and R500, plus 50%, 80% and 100% of each free limit.
- Produce `docs/COSTS.md` with expected monthly costs after the free year and at 10, 50 and 200 practices.

Video, SMS and WhatsApp messages cost money from the first use or after small allowances. Never describe them as free.

### Environments and region

- Local, staging and production, with separate databases, storage, keys and credentials. Staging uses invented patients only.
- Prefer **South Africa North** for the database, files, backups and app. If a service is unavailable there, stop and show me the options before placing personal information elsewhere.
- Define all Azure resources in Bicep. Deploy through GitHub Actions with OpenID Connect, not stored passwords.
- Use managed identities. Give each service only the access it needs.

### Addresses

- Staff app: `practicedesk.regcdigital.co.za`
- Default booking page: `practicedesk.regcdigital.co.za/b/<practice-slug>/`
- Optional Solo address: `<practice-slug>.regcdigital.co.za`
- Practice plan: own booking address, such as `book.drexample.co.za`

Resolve the practice from verified hostnames stored in the database. Reject unknown hosts. Container Apps can issue a [free certificate for a custom domain](https://learn.microsoft.com/azure/container-apps/custom-domains-managed-certificates) when its CNAME points directly to the app. Build a domain setup screen that shows the exact DNS records, checks them and reports certificate status.

Keep the default booking link working even when a custom domain fails.

## Part 3. Tenants, roles, logins and security

### Tenant isolation

- Use one database with a `practice_id` on every practice-owned record.
- Enforce isolation twice: in Django managers and services, and with PostgreSQL row-level security.
- Set the practice context per transaction. The app's database user must not own the tables or bypass row-level security.
- Use UUIDs in URLs, and still check permission on every object.
- Include the practice in file paths, cache keys, jobs, exports and search.
- Write automated tests that try to read, change, list, search, download and export another practice's data. They must all fail.
- Keep a tenant-to-database routing layer so a Group client can move to its own database later.

### Roles and permissions

| Capability | Owner | Practitioner | Reception | Billing | Practice manager |
| --- | --- | --- | --- | --- | --- |
| Bookings and calendar | Yes | Yes | Yes | View | Yes |
| Patient contact details | Yes | Yes | Yes | Yes | Yes |
| Clinical notes | Only if a registered practitioner | Yes | No | No | No |
| Sign clinical documents | Only if a registered practitioner | Yes | No | No | No |
| Invoices and payments | Yes | Own patients | Record payment | Yes | Yes |
| Reports | All | Own | Daily list | Financial | Operational |
| Staff and security settings | Yes | No | No | No | If granted |
| Subscription and export | Yes | No | No | No | No |

- Add a Nurse or Assistant role for vitals and triage, with no signing rights unless the practice enables documents within that person's scope.
- Support custom permission sets on the Practice and Group plans.
- One person may belong to several practices with a different role in each. Make switching practice explicit.
- Allow a practitioner to restrict a sensitive note to named clinicians.
- Provide emergency access to a restricted note. It needs a written reason, alerts the owner and is always logged.

### Staff sign-in

- Invite-only accounts with single-use links that expire after 48 hours.
- Email and password, plus passkeys. Minimum 12 characters, check against known breached passwords, and hash with Argon2id.
- **MFA is mandatory for all staff and RegC admins.** Offer passkeys and authenticator apps. Do not use SMS as the main second factor.
- Give 10 single-use recovery codes, stored as hashes. Require a verified owner to approve MFA resets, then notify the user.
- A solo owner who loses every factor must pass a documented identity check by RegC, with a 24-hour delay and alerts to all known contacts.
- Ask for MFA again before exports, changing banking details, adding staff, changing roles or signing a batch of documents.
- Lock the screen after 10 idle minutes by default. End sessions after 12 hours. Let owners set shorter limits.
- Never lose an unsaved note when the screen locks.
- Show active devices and sessions, with "sign out everywhere". Alert the user to a new device.
- Rate limit by account, IP and practice. Never reveal whether an email address has an account.
- Removing a staff member ends all their sessions at once and keeps their history.

### Patient access

- No account is needed to book.
- The patient portal uses a one-time code sent by email or SMS, valid for 10 minutes and 5 attempts. Offer passkeys.
- Opening a clinical document needs the code. Never rely on a link alone.
- Never reveal on the booking page that someone is already a patient.

### Application security

- Target OWASP ASVS Level 2 and keep a checklist in the repository.
- HTTPS only, HSTS, strict Content Security Policy, secure and HTTP-only cookies, CSRF protection, and no framing except an approved booking embed.
- Use host-only cookies, so one subdomain can never read another's session.
- Encrypt ID numbers, passport numbers, medical aid numbers, clinical notes, integration credentials and banking details at field level. Use a data key per practice, wrapped by Key Vault. Build key rotation.
- Use keyed hashes for exact-match lookup of encrypted ID numbers.
- Keep files in private storage with short-lived access. Check real file type and size, scan for malware, and quarantine until clean.
- Accept PDF, JPG, PNG and HEIC up to 10 MB by default.
- Protect against injection, cross-site scripting, request forgery, unsafe redirects, server-side request forgery, mass assignment and spreadsheet formula injection.
- Put bot protection on the booking form. Choose one that works for slow connections and screen readers.
- Keep patient details out of URLs, logs, analytics, error reports, email subjects and push messages.
- Run dependency, secret, container and static security scans on every pull request.
- Use no advertising or tracking pixels anywhere patient data may appear.

### Audit trail

Record sign-ins, views of patient files, edits, signatures, downloads, exports, permission changes, setting changes, payments and support access. Store who, what, when, practice, device, IP and the reason where one is required. Make entries append-only, with a hash chain that reveals tampering. Owners can search and export their own log. Never copy clinical text into it.

### Backups and recovery

- Use automatic database backups with point-in-time restore, plus storage versioning and soft delete.
- Targets: lose no more than 1 hour of data and restore within 8 hours. State clearly if the free tier cannot meet this.
- Keep an encrypted second copy in another approved location. Test a full restore before launch and every quarter.
- Write runbooks for lost access, data breach, outage, failed release and wrong-patient incidents.

## Part 4. Booking page and patient journey

### What the booking page shows

Each practice gets one page whose only job is to get a patient booked. Show only:

- Logo, practice name, brand colours and one short welcome line of up to 160 characters
- Practitioner name, photo, profession, HPCSA or other council number, and practice number
- Services, with duration, price if the practice chooses to show it, and in-person or virtual options
- Medical aids the practice works with, and "Cash patients welcome" if enabled
- Address, map link, parking and access notes, and hours
- Call and WhatsApp buttons, shown only during hours the practice sets
- Payment, cancellation and late-arrival policies
- Emergency notice, privacy notice and a "Manage my booking" link

### Limits that protect RegC website services

- One page only. No menu, blog, gallery, testimonials, long biography, custom HTML or extra pages.
- Set the page to `noindex` by default. Only a RegC admin can change this.
- Offer a booking link, QR code and a "Book now" button for use on a separate website.
- In the dashboard, add one quiet "Need a full website?" link to RegC Digital. Do not show it to patients.

### Booking steps

1. **Who is it for?** Myself, my child, or someone I care for. New or returning patient.
2. **Visit type.** In person or virtual. Show only what the practice offers.
3. **Service and practitioner.** Include "First available".
4. **Date and time.** Show live slots, and offer a waiting list when full.
5. **Patient details.** Use the fields below.
6. **Reason for visit.** Short and optional detail, with urgent-symptom guidance approved by the practice.
7. **How will you pay?** Cash, card, EFT or medical aid.
8. **Consent.** Separate, unticked boxes.
9. **Review and send.** Show everything, with an edit link for each part.
10. **Request received.** Give a reference, and state clearly that the booking is **not yet confirmed**.

Save progress on the device only with permission, and never store ID or medical aid numbers there. Aim for under 3 minutes on a phone.

### Patient details

| Field | Rule |
| --- | --- |
| First names, surname, date of birth | Required |
| SA ID or passport number | Set by the practice. Check the SA ID format and digit, and allow people without one |
| Sex, and gender if the patient wishes | Sex required for clinical documents, gender optional |
| Mobile number and email | At least one required, email required for virtual visits |
| Home address | Requested when a document or invoice needs it |
| Preferred language and access needs | Optional |
| Emergency contact | Optional at booking, can be completed later |
| Allergies, conditions and medicines | Optional pre-visit form sent after confirmation |

### Medical aid details

Show this step only when the patient chooses medical aid.

- Scheme, chosen from the practice's active list, or "My scheme is not listed"
- Plan or option, membership number and dependant code
- Main member's name, ID number and contact details, if the patient is a dependant
- Photos of the front and back of the card, optional
- Permission to share the details with the scheme for checking and claiming
- An acknowledgement that cover is not guaranteed and the patient may owe a balance

Say plainly: "The practice will check your medical aid and handle any claim. Your booking is confirmed only once the practice contacts you." PracticeDesk does not contact the scheme.

### Extra rules for virtual visits

- Confirm the patient's physical location on the day, and a callback number in case the call drops.
- Explain the limits of remote care, and that the practitioner may ask the patient to come in.
- Take separate telehealth consent covering what Part 6 requires.
- Offer a camera, microphone and connection test.
- Let the practice require payment or proof of payment before the call. Never block urgent clinical contact automatically.

### Children and dependants

- Give each child a separate file. Link parents, guardians and caregivers with their relationship and authority.
- Record who gave consent and on what basis. Do not assume every person under 18 needs a parent: South African law lets some minors consent to certain care. Let the clinician record this.
- Allow a file to block notices and portal access for a linked adult when confidentiality requires it.

### Confirming a booking

**Every request needs a staff decision, whether cash or medical aid.** Never confirm automatically.

Statuses: `Requested`, `More information needed`, `Confirmed`, `Arrived`, `In consultation`, `Completed`. Other outcomes: `Declined`, `Cancelled by patient`, `Cancelled by practice`, `No-show`, `Expired`. Log rescheduling as an event that keeps the history.

- Hold the requested slot while it waits. Default to 4 working hours, and let the practice change it.
- Remind staff before the hold ends. On expiry, release the slot and tell the patient how to rebook.
- Prevent double bookings with a database constraint, not just a screen check.
- Staff can confirm, propose another time, ask for information or decline with a polite reason.
- For medical aid, staff record the check done outside PracticeDesk: `Not checked`, `Checked`, `Authorisation needed`, `Authorised`, `Not covered`. Add the reference, date, staff member and expected patient portion.
- For cash, staff record the quoted fee, any deposit and the payment status.
- On confirmation, send a message with the date, time, place or video link, what to bring, cost, policy, calendar file and manage link.
- Let patients cancel or ask to reschedule within the practice's policy. A new time also needs confirmation.
- Offer freed slots to the waiting list. Staff still confirm.

## Part 5. Practice dashboard and daily operations

### Guided setup

Build a resumable checklist with progress, help text and a preview. A solo practitioner should finish the basics in 30 minutes.

1. Verify the owner's email, set a password or passkey, and set up MFA.
2. Enter practice details: legal and trading name, practice number, contacts, address and information officer.
3. Accept the subscription terms and data operator agreement. Store the version, name and time.
4. Add practitioners: name, qualifications, council, registration number, practice number and signature method.
5. Choose how the practice works: in rooms, virtual or both.
6. Add services, durations, prices and visit types.
7. Set working hours, breaks, rooms, buffers and leave.
8. Choose medical aids and payment methods.
9. Brand the booking page and documents.
10. Review consent text, policies and message templates.
11. Invite staff.
12. Run a test booking, then publish.

A RegC admin must verify each practitioner's registration before the booking page goes live. Record the evidence, date and expiry, and remind the practice before annual registration lapses.

### Booking page settings

- Logo, colours with a contrast check, photo, welcome line and language
- Which services, practitioners, prices, hours and contact buttons to show
- Booking window, minimum notice, buffers, daily limits and hold time
- Required and optional patient fields, and up to 5 extra questions
- Policies and consent text with version history
- Live preview for phone and desktop, draft and publish, pause bookings, and a holiday message
- Link, QR code, printable poster and button code
- Custom domain setup on eligible plans

### Medical aid settings

- Provide a starter list of South African schemes that RegC admins maintain. Verify it against the Council for Medical Schemes before launch.
- The practice selects schemes, adds missing ones, sets order and switches each on or off.
- For each scheme, store accepted plans, network status, a patient-facing note and private staff notes, such as the authorisation number to call.
- Display scheme names as text by default. Show a logo only if the practice confirms it may use it.
- Switching a scheme off hides it from new bookings and keeps past records.

### Home screen

Show what needs attention now, by role:

- **Reception:** new requests with time left, today's list, arrivals, missing details and unpaid visits
- **Practitioner:** next patient, waiting room, unsigned notes, results to review and follow-ups due
- **Owner:** today's bookings, income received, unpaid invoices, no-shows and setup warnings

Every number opens the list behind it.

### Calendar and reception

- Day, week and list views by practitioner, room and visit type
- Walk-ins, phone bookings, recurring visits, blocked time, leave and public holidays
- Drag to reschedule, with a confirmation step and a patient message
- Check-in with identity check, details to update and forms to sign
- Live queue: Arrived, With nurse, Ready, In consultation, Checkout, Left
- Running-late notice to affected patients, sent by staff
- Reception tablet mode that shows one patient's form and never the list
- Daily printout for load-shedding or internet loss

### Patients

- Search by name, date of birth, phone, file number or exact ID number
- Warn about possible duplicates. Merging needs permission, a side-by-side review and an undo period
- Contacts, medical aids, linked family, consents, documents, invoices and history on one file
- Import from CSV with column mapping, preview, error report and rollback. Keep old paper file numbers
- Show allergies and critical alerts at the top of each clinical screen
- Always display name, date of birth and file number, to prevent wrong-patient errors

### Tasks and follow-ups

- Assign tasks to a person or role, with a due date, priority and linked patient
- Create follow-ups from a consultation, result, referral or unpaid invoice
- Recall lists for chronic care, screening and repeat visits, with consent respected
- Show overdue clinical tasks to the practitioner, and escalate them to a named backup

### Help

- Search across patients, bookings and settings within the user's permissions
- Short help beside complex fields, printable quick guides and a support form
- Installable web app. Cache only the app shell, never patient data

## Part 6. Clinical records, video and signed documents

### Consultation workspace

- Put the patient summary, past visits, current note and actions on one screen. On a phone, use clear tabs.
- Offer SOAP and free-text notes, plus editable templates by profession and reason for visit.
- Record presenting complaint, history, examination, vitals, assessment, plan and follow-up.
- Calculate BMI and chart vitals over time. Flag out-of-range entries as prompts to check, not as diagnoses.
- Maintain allergies, conditions, medicines, procedures, family history, social history and immunisations.
- Search South African ICD-10 codes by code or description. Load them from a versioned official file and confirm its licence. Support primary and secondary codes.
- Save drafts every few seconds, with a visible status and protection against two people overwriting each other.
- **Signed notes are locked.** Corrections are added as a dated addendum with a reason. The original always remains.
- Attach results and images. Require the practitioner to mark each result reviewed.
- Structure the modules so dental charting, physiotherapy and psychology can be added later. Give psychology notes stricter access from the start.

### Telehealth rules to support

Build the flow around [HPCSA Booklet 10, December 2021](https://foh.fra1.digitaloceanspaces.com/activity/14666/article/RnMy1UigBepNcPjogLRmHxE8VCYh47hOUueRcZq9.pdf):

- Confirm the patient's identity and location, and show the practitioner's identity and practice number.
- Record consent to the transmission type, privacy risks, security measures, cost, who may see the information, and sharing with others.
- File the consent in the record and give the patient a copy.
- A prior relationship is preferred but not compulsory. Ask the practitioner to record why remote care is suitable.
- Require a documented evaluation and history before any prescription. Never allow a questionnaire alone to lead to one.
- Do not consult over WhatsApp or social media. Use WhatsApp only for short notices without clinical details.

### Video consultation

- Put video behind a `VideoProvider` interface. Start with **Azure Communication Services**, and include a local test provider.
- The rate is [$0.004 per participant per minute](https://learn.microsoft.com/azure/communication-services/concepts/pricing), so a 15-minute call with 2 people costs about $0.12. Meter it per practice.
- Check its data location options before launch. Stop and tell me if patient data would leave South Africa.
- The patient opens a link, confirms with a code, tests their device and enters a waiting room. The practitioner admits them.
- Create short-lived tokens for one person and one visit. Rooms cannot be reused.
- Include mute, camera switch, screen sharing by the practitioner, invited guests or interpreters, secure file sharing and an audio-only fallback.
- Let the practitioner write notes beside the video.
- Switch recording off and provide no recording option. Record only join times, duration and connection quality.
- If the call drops, let both sides rejoin and show the callback number. Let the practitioner change the visit to phone or in person, with a reason.
- Test on low-end Android phones, iPhone Safari and slow mobile data.

### Clinical documents

Build these with the practice's branding, preview, versions and PDF output:

| Document | Must include |
| --- | --- |
| Prescription | The particulars listed below |
| Medical certificate | Examination date and time, fitness period, date issued, practitioner details, and whether it rests on observation or the patient's account |
| Referral letter | Recipient, reason, relevant history, medicines, allergies and urgency |
| Laboratory and radiology request | Tests, clinical information, ICD-10 code where required, and recipient |
| Visit summary | Plain-language plan, medicines, warning signs and follow-up date |
| Consent form | Version, signatory, relationship, witness if needed, date and method |
| Motivation or general letter | Recipient, purpose and practitioner details |

Show a diagnosis on a medical certificate only with the patient's recorded consent.

### Prescriptions

[Regulation 33](https://www.acts.co.za/medicines-/n859_33__particulars_which_mus) sets the content and signature rules. Capture:

- Prescriber's name, qualification, council number and address
- Patient's name, ID number, address, age and gender
- Issue date, medicine name, dosage form, strength, quantity and permitted repeats
- Directions for use. For Schedule 6, the quantity in figures and words

**Signature rule.** An electronic prescription needs an *advanced electronic signature*. A typed name, drawn signature or QR code does not qualify.

- Build a `SignatureProvider` interface for a South African accredited provider.
- Until one is connected, label the PDF "Print and sign in ink before use". Block sending it electronically as a signed prescription.
- Show allergy and duplicate-medicine alerts from the patient's file. State clearly that this is not a full interaction check.
- Let practices build favourites. Do not supply doses or a medicines database without a licensed source.
- Let the practitioner mark the schedule. Confirm current Schedule 5 and 6 limits with a pharmacist before adding automatic limits.

### Verifying a document

- Add a QR code and a random, unguessable code to issued documents.
- The public page shows only valid, replaced or cancelled, document type, issue date, practice and practitioner. Show the patient's initials, never clinical details.
- Let a verifier upload the PDF to confirm that its fingerprint matches.
- Never change an issued document. Cancel it with a reason and issue a new version.
- State on the page that verification does not replace the pharmacist's own checks.

## Part 7. Billing, messages, reports and RegC admin

### Practice billing

- Create quotes, invoices, receipts, credit notes and patient statements, with a separate number sequence per practice.
- Build invoice lines from services, procedures, materials and adjustments. Let each practice maintain its own codes and prices. Do not ship copyrighted tariff codes without a licence.
- Use decimal amounts, never floating point. Support VAT settings for practices registered for VAT.
- Lock issued invoices. Correct them with a credit note.
- Record cash, card machine, EFT, payment link and medical aid payments, including part payments, deposits, refunds and split payments.
- Offer optional online payment through the practice's **own** Paystack account. Add Yoco and iKhokha behind the same interface after checking their current APIs.
- Verify webhook signatures, handle repeats safely and confirm amounts with the provider. Never store card numbers.
- Show banking details only in authenticated or sent documents. Require MFA and alert the owner when they change.
- Provide a daily cash-up by staff member and payment method, with differences explained.
- Track ageing at current, 30, 60, 90 and 120 days or more. Send polite reminders that contain no clinical details.

### Claim-ready documents

PracticeDesk prepares the paperwork. The practice submits the claim elsewhere.

- Include practice and practitioner numbers, patient and member details, scheme, plan, dependant code, dates, codes, ICD-10, amounts and authorisation number.
- Run a missing-information check before issue. Explain that it does not guarantee payment.
- Export one claim as a PDF, or a selection as CSV.
- Let staff track `Not submitted`, `Submitted by practice`, `Paid`, `Part paid`, `Rejected` and `Patient to pay`, with dates, references and notes.
- Let staff move the unpaid balance to the patient account.

### Messages

- Email first. Add SMS and the official WhatsApp Business API through adapters when the practice accepts the cost.
- Templates: request received, more information, confirmed, changed, declined, cancelled, reminder, video link, running late, document ready, invoice, receipt, follow-up and staff alerts.
- Send reminders 48 hours and 2 hours before by default, and let the practice change this.
- Keep clinical details out of every message. Ask patients to sign in to see them.
- Show queued, sent, delivered, failed and retried. Alert staff if a confirmation fails.
- Keep service messages separate from marketing. Marketing needs its own opt-in and an easy opt-out.
- Write templates in English first, with the structure ready for isiZulu, Sesotho, Setswana, Afrikaans and isiXhosa. A fluent person must approve translations.

### Patient portal

Patients can see upcoming visits, request changes, join video, complete forms, update details, open shared documents, download invoices, upload results and manage consents. Give carers access only where authorised. The practitioner chooses which clinical items to release.

### Reports

- Bookings by source, type, service, practitioner and status
- Response time to booking requests, no-shows and cancellations
- New and returning patients
- Income, unpaid balances, payment methods and daily cash-up
- Cash and medical aid mix, and claim status by scheme
- Unsigned notes, unreviewed results and overdue follow-ups
- Consultation usage and the expected PracticeDesk bill

Add date filters, clear definitions and CSV or PDF export. Apply permissions and log every export.

### RegC admin console

- Create, verify, suspend, reactivate and close practices
- Manage plans, trials, setup fees, limits, prices, discounts and feature switches
- Count consultations from paid invoices, apply tiers and caps, and show each calculation
- Collect subscriptions through RegC's Paystack account. Issue invoices and receipts automatically
- On failed payment: remind, allow a 14-day grace period, then pause new bookings. **Never block access to existing patient records or export.**
- View system health, message failures, domain status, usage and support tickets
- Maintain scheme lists, ICD-10 versions, templates and legal text
- Let RegC staff see account information only, not patient records
- For support access, the practice must approve a reason, scope and time limit of up to 60 minutes. Show a banner throughout and log everything
- Require MFA. Keep Django's built-in admin off the public address

### Leaving PracticeDesk

Give owners a full export at any time: patients and bookings as CSV, records as structured JSON and readable PDFs, plus original files and an index. Notice is 30 days. Confirm the export opens correctly before closure, then follow the agreed retention and deletion process.

## Part 8. Data model, design and compliance

### Core data model

| Area | Main records |
| --- | --- |
| Practice | Practice, Site, Room, Domain, Branding, PracticeSetting, HolidayClosure |
| People | User, Membership, Role, Permission, PractitionerProfile, RegistrationCheck |
| Booking | Service, AvailabilityRule, TimeOff, SlotHold, BookingRequest, Appointment, StatusEvent, WaitingListEntry |
| Patient | Patient, PatientIdentifier, PatientContact, Relationship, Allergy, Condition, Medication, Immunisation |
| Medical aid | Scheme, PracticeScheme, PatientMedicalAid, CoverCheck, ClaimTracker |
| Consent | ConsentTemplate, ConsentVersion, ConsentRecord, ConsentWithdrawal |
| Clinical | Encounter, ClinicalNote, NoteAddendum, VitalSet, Diagnosis, ResultReview |
| Telehealth | VideoSession, Participant, ConnectionEvent |
| Documents | DocumentTemplate, ClinicalDocument, DocumentVersion, Signature, VerificationCode, StoredFile |
| Billing | Quote, Invoice, InvoiceLine, Payment, Allocation, CreditNote, Refund, CashUp |
| Operations | Task, FollowUp, Message, OutboxEvent, Notification |
| Platform | Plan, Subscription, UsageEvent, PlatformInvoice, SupportAccess, FeatureFlag |
| Oversight | AuditEvent, ExportJob, RetentionRule, LegalHold, PrivacyRequest, Incident |

- Use UUID keys, created and updated times, and the acting user on every main record.
- Store times in UTC and display them in Africa/Johannesburg.
- Enforce uniqueness, valid status changes and slot overlaps in the database.
- Index the practice ID first in common queries.
- Archive records instead of deleting them. Permanent deletion follows the retention process.
- Produce an entity diagram and data dictionary before building screens. Mark each field as public, personal, special personal or secret.

### Design direction

- Calm, clinical and quick to scan. Use RegC's navy, purple and magenta in the staff app. Use the practice's own colours on its booking page and documents.
- Put the main action within thumb reach on phones. Use buttons at least 44 px high.
- Use plain words, one main action per screen, and clear empty, loading, error and success states.
- Never rely on colour alone to show a status.
- Meet WCAG 2.2 AA, including keyboard use, screen readers, focus, contrast and 200% zoom.
- Support light and dark themes in the staff app.
- Keep the booking page under 300 KB on first load, excluding the practice's photo. Keep main content under 2.5 seconds on a mid-range phone with 4G, once the app is warm.

### Privacy under POPIA

- Treat the practice as the responsible party and RegC Digital as its operator. Support a written operator agreement.
- Collect only what a step needs, and explain why beside sensitive fields.
- Record each consent with its exact wording, version, time, method and person. Let people withdraw consent without erasing history.
- Build requests for access, correction, objection and deletion, with due dates and identity checks.
- List every outside service, its purpose, data type, location and agreement in `docs/SUBPROCESSORS.md`. Assess transfers outside South Africa before use.
- Keep a breach process: contain, assess, inform the affected practice immediately, and support its notices to the Information Regulator and patients.
- Provide draft privacy notice, terms, operator agreement, PAIA information and impact assessment. Mark each "Draft for legal review".

### Keeping records

Set retention rules from HPCSA guidance, and let a practice keep records for longer:

- At least [6 years after the record becomes dormant](https://www.hpcsa-blogs.co.za/?p=5123)
- For minors, at least until their 21st birthday
- For patients unable to make their own decisions, [for their lifetime](https://www.medicalprotection.org/uk/articles/medicolegal-matters-in-healthcare-practice-rsa)
- Longer for occupational illness and legal holds

Where several rules apply, use the longest. Never delete automatically. Show due records to the owner, require two approvals where possible, and keep a deletion certificate.

### Claims the product must not make

Do not say "HPCSA approved", "POPIA certified", "100% secure" or "guaranteed medical aid payment". Describe the actual controls instead.

## Part 9. Build phases, testing, launch and scaling

Build one phase at a time. Each phase includes its screens, permissions, audit events, tests, help text and migrations.

| Phase | Build | Exit check |
| --- | --- | --- |
| 0. Design | Requirements check, threat model, entity diagram, screen map, cost estimate and repository setup | I approve the plan |
| 1. Foundation | Azure setup, deployment pipeline, tenants, accounts, MFA, roles, audit and encryption | A user from Practice A cannot reach anything in Practice B |
| 2. Setup | Onboarding, practitioners, services, hours, medical aids, branding and publishing | A solo practice completes setup in 30 minutes, and cannot publish until RegC verifies its practitioner |
| 3. Booking | Booking page, holds, inbox, confirmation, messages, waiting list and manage link | Cash and medical aid requests both reach a staff decision |
| 4. Daily work | Calendar, reception, queue, patient files, import, tasks and home screens | Staff can run a full day of in-person visits |
| 5. Clinical | Notes, signing, addenda, results, documents and verification | Any change to a signed PDF is detected, and the Part 10 signing, verification and revocation tests pass |
| 6. Virtual | Consent, device test, waiting room, video and fallback | A visit completes on Android and iPhone over mobile data |
| 7. Billing | Invoices, payments, claim-ready documents, cash-up and statements | Totals match to the cent across all test cases |
| 8. Portal and reports | Patient portal, reports, recalls, privacy requests and export | A full export opens and matches the records |
| 9. RegC admin | Plans, usage, Paystack subscriptions, support access and health | Sample bills match the published pricing |
| 10. Hardening | Security test, load test, restore test, accessibility, guides and pilot | Every launch item below and every Part 10 test passes |

### Prompt to start each phase

```text
Build Phase [number] from docs/SPEC.md.
First list the user stories, data changes, permissions, screens and tests.
Show which Part 10 controls apply to this phase.
Then implement them in small commits.
Run formatting, type checks, unit, integration, tenant-isolation and browser tests.
Fix failures. Do not skip or weaken tests.
Finish with: what works, how I can check it, test results, known gaps,
security notes, Azure cost impact and anything I must configure.
Do not start the next phase.
```

### Full journeys to test

1. A new cash patient books in person, is confirmed, arrives, consults, pays and receives a receipt.
2. A medical aid dependant books a virtual visit. Staff check cover outside the system, confirm, consult and issue a claim-ready invoice.
3. A parent books for a child, and the child's confidential item stays hidden from the parent.
4. Two patients request the last slot at the same moment. Only one gets it.
5. A request expires, and the slot goes to the waiting list.
6. A patient cancels late, and another does not arrive.
7. A video call drops and continues by phone.
8. A practitioner corrects a signed note and replaces a medical certificate.
9. A prescription cannot be emailed as signed without an accredited signature.
10. Reception tries to open a clinical note and is refused.
11. A staff member leaves and loses access at once.
12. A medical aid pays part of an invoice, and the balance moves to the patient.
13. A practice cancels, exports everything and can read it.

Also test these sample bills: Solo with 80 paid consultations is R2,149. Practice with 150 is R4,500.

### Quality targets

- At least 85% test coverage overall, and 100% of permission, billing and signing rules tested
- No critical or high security finding open at launch
- Booking works on the latest two versions of Chrome, Safari, Edge, Firefox and Samsung Internet
- Load test at 200 users at once on staging sized for production. Report the real free-tier limit separately
- Database migrations run without taking the app offline, and every release can be rolled back

### Launch checklist

- [ ] Legal, clinical and pharmacist reviews completed
- [ ] Independent security test completed and findings fixed
- [ ] Backup restored successfully into a clean environment
- [ ] Production has no test accounts, debug mode or default passwords
- [ ] Domain, certificates and email sending records verified
- [ ] Uptime, error, cost, failed-message and unusual-access alerts tested
- [ ] Privacy notice, terms, operator agreement and PAIA information approved
- [ ] Support hours, incident contacts and runbooks ready
- [ ] Two friendly practices complete a 4-week pilot, starting with invented patients
- [ ] Issues fixed and written go-ahead given before wider sales

### How it grows

| Stage | Trigger | Change |
| --- | --- | --- |
| Pilot | Up to 3 practices | Free tier, one small app, scale to zero |
| Early sales | Cold starts or memory affect users | Keep one replica running, and separate web from jobs |
| Growth | Database CPU above 60%, or connections above 70%, for a week | Larger database tier, connection pooling and Redis |
| Scale | Heavy reporting, or 50 or more practices | Read replica, queue service, web firewall and high availability |
| Group clients | Contract or size requires isolation | Dedicated database through the tenant router |

Keep the web app stateless so more replicas can be added without code changes. Do not promise an uptime guarantee while the app uses free or burstable services.

### Documents to deliver

README, architecture, entity diagram, data dictionary, permission matrix, API reference, threat model, security checklist, cost forecast, deployment guide, backup guide, incident runbooks, admin guide, and short practice guides for reception, practitioners and owners.

### Definition of done

PracticeDesk is done when a solo practitioner and a five-practitioner practice can each complete a full working day, in rooms and online, without spreadsheets or outside note-taking. Claim submission and any accredited signature service remain the only planned outside steps.

## Part 10. Patient data and document trust

These eight controls are mandatory and apply to every phase. Design them in Phase 0 and never leave them for hardening. If another part conflicts with this one, follow the stricter rule and tell me.

| Control | Start | Complete by |
| --- | --- | --- |
| 1. POPIA processing and storage | Phase 0 | Phase 8 |
| 2. Individual practitioner authentication | Phase 1 | Phase 5 |
| 3. HPCSA registration verification | Phase 2 | Phase 2 |
| 4. Tamper-evident signed PDFs | Phase 1 | Phase 5 |
| 5. Secure document verification | Phase 5 | Phase 5 |
| 6. Document access logs | Phase 1 | Phase 5 |
| 7. Revocation and certificate validation | Phase 5 | Phase 5 |
| 8. Secure patient document delivery | Phase 5 | Phase 8 |

### 1. POPIA processing and storage

- Keep a processing register in the database: each data type, purpose, legal basis, who can see it, where it is stored, retention period and outside recipients.
- Block the release of any new personal data field that has no register entry. Enforce this with an automated check.
- Process patient information only on the practice's instructions. Never use it for RegC marketing, analytics, AI training or product testing.
- Bind every RegC and practice user to a confidentiality undertaking before access. Store the version and date accepted.
- Record yearly privacy and security training for staff, and remind those who are overdue.
- Keep patient data, files, logs and backups in South Africa by default. Any transfer elsewhere needs a recorded [section 72 ground](https://nhimg.org/south-africa-popia-guide) and the practice's approval.
- If unauthorised access is reasonably suspected, notify the practice immediately, with a target of 24 hours at most. Prepare the facts it needs to report through the Information Regulator's eServices Portal.
- Use the [2026 POPIA health information regulations](https://www.fasken.com/en/knowledge/2026/04/health-data-under-the-microscope-new-popia-regulations) as a design baseline. Published summaries name schemes, insurers and employers, not medical practices, so a lawyer must confirm what applies.
- Destroy data so that it cannot be recovered, including keys and expired backups. Keep proof of destruction.

### 2. Individual practitioner authentication

- One named account per practitioner. Detect and block shared accounts, generic names and reused email addresses.
- Link each account to one verified person, one council registration and one signing identity.
- Require a passkey or authenticator app at sign-in. Require a fresh check, no older than 5 minutes, at the moment of signing.
- Show exactly what will be signed, with the patient's name and date of birth, before asking for that check.
- Reception, owners, RegC staff and automated jobs can never sign for a practitioner. They may prepare drafts only.
- For batch signing, show every document, limit a batch to 20, and exclude prescriptions.
- Record the method, device, time and session used for each signature.
- Stop signing at once when an account is suspended, a device is reported lost or a registration is no longer valid.

### 3. HPCSA registration verification

- Capture full names as registered, registration number, profession, register category, specialities and any conditions on practice.
- Check the number's format first. A correct format is not proof of registration.
- A trained RegC admin then checks the HPCSA's public iRegister and compares name, number, profession and status.
- Build a `RegistrationVerifier` interface. Use manual checks at launch, because no public HPCSA API was found. Do not scrape the register without written permission.
- Confirm the account holder is the registered person, using an ID check and a live video call or an approved identity provider.
- Store the result, evidence, checker, time and next check date. Use the states `Pending`, `Verified`, `Mismatch`, `Expired`, `Suspended` and `Not found`.
- Only `Verified` practitioners can be published, consult by video or sign clinical documents.
- Recheck at least every 3 months, around annual renewal, and whenever a concern is reported. Warn at 30, 14 and 7 days before a check is due.
- On suspension or removal, stop signing and new bookings, alert the owner, and help the practice reassign patients. Keep existing records available.
- Support other councils, such as nursing, pharmacy and allied health, as separate verifiers.
- Show "Registration checked on \[date\]". Never show "HPCSA approved".

### 4. Tamper-evident signed PDFs

Keep two different things separate in code, on screen and in documentation:

|  | Practitioner signature | Platform seal |
| --- | --- | --- |
| Shows | Who approved the content | The file came from PracticeDesk and has not changed |
| Belongs to | The individual practitioner | RegC Digital |
| Certificate | Personal certificate from an accredited South African provider | Organisation certificate held by RegC |
| Meets the prescription signature rule | Yes, if issued through an accredited process | **No** |

- Accredited options to contact include [LAWtrust](https://security.altron.com/solutions/cryptography/advanced-electronic-signatures/) and [TrustFactory](https://help.zoho.com/portal/en/kb/zoho-sign/digital-signatures-guide/articles/digitally-sign-documents-with-trustfactory). Confirm current accreditation, API access, remote signing and price in writing.
- Seal every issued PDF, even before an accredited provider is connected. A seal does not change the print-and-sign rule for prescriptions.
- Create PDFs on the server from the locked record. Embed fonts, and remove scripts, hidden data and outside links that load content.
- Use [pyHanko](https://docsearch.algolia.com/mcp/docs/repo/matthiasvalvekens/pyhanko) with the PAdES standard. Target B-LTA: signature, trusted timestamp, certificate chain, revocation evidence and archive timestamp.
- Use SHA-256 or stronger, with RSA 3072-bit or P-256 keys or stronger.
- Keep the seal key in Key Vault as non-exportable. Only the signing service may use it. Never place a key in code, the database, a container or a developer's computer.
- Never hold a practitioner's private signing key. The accredited provider or the practitioner's own secure device holds it.
- Lock the document against all changes after the final signature.
- Store the original file, SHA-256 fingerprint, certificate serial number, signing time and validation report. Use storage that prevents overwriting.
- If signing, timestamping or validation fails, do not issue the document. Keep it as a draft, explain the problem and allow a retry.
- Confirm that Adobe Acrobat trusts the chosen certificate. A self-made certificate is for development only.

### 5. Secure document verification

Extend the verification page in Part 6:

- Put at least 128 bits of randomness in each code. Store only its hash. Never use sequential numbers.
- Print the official web address beside the QR code, so people can spot a fake page.
- Offer two checks. The QR code shows the record's status. Uploading the PDF checks its fingerprint, signature, seal, timestamp and certificates.
- Return one clear result: `Valid`, `Altered`, `Cancelled`, `Replaced`, `Expired`, `Cannot confirm` or `Not found`. Never show `Valid` when a check could not be completed.
- Process uploads in memory, limit them to 10 MB, scan them and delete them straight after the check.
- Show only the limited details listed in Part 6. Never reveal a diagnosis, medicine or full patient name.
- Rate limit, block guessing, set `noindex` and avoid caching results.
- Let a pharmacy report a suspicious document. Alert the practitioner and practice owner.

### 6. Document access logs

- Log every create, view, preview, print, download, share, send, sign, verify, cancel, replace, export, failed attempt and denied attempt.
- Record person, role, practice, patient file, document version, action, result, time, device, IP address and reason where needed.
- Log support access and automated jobs under their own identities.
- Write to an append-only log with linked hashes. Each day, store a signed checkpoint in separate write-once storage that app administrators cannot change.
- If a log entry cannot be written, refuse the view or download.
- Give owners a readable history for each document and patient. Let patients request who accessed their information.
- Alert on unusual activity, such as bulk downloads, after-hours access, repeated denials, or staff opening a colleague's or relative's file.
- Keep logs at least as long as the record they describe. Restrict and log access to the logs themselves.

### 7. Revocation and certificate validation

Handle three events separately:

| Event | What must happen |
| --- | --- |
| A document is cancelled or replaced | Update its public status at once, keep the original, record who and why, and notify people it was sent to |
| A certificate expires or is revoked | Stop new signatures immediately. Work out which documents were signed before and after the revocation time |
| A practitioner loses registration or leaves | Stop signing. Keep earlier valid documents unless a separate review cancels them |

- Before each signature, check the certificate's dates, purpose, owner, chain, trusted root and revocation status through OCSP, with CRL as backup.
- If the status is unknown or the service is down, do not sign. Never skip the check silently.
- Embed the revocation evidence, so the signature can be checked years later.
- Judge past signatures at their trusted signing time, not only against today's certificate status.
- Only the signing practitioner can cancel a clinical document. If they are unavailable, the owner and another registered practitioner must both approve.
- Explain that a downloaded or printed copy cannot update itself. The verification page gives the current status.
- Monitor certificate expiry at 90, 60, 30 and 7 days. Renew archive timestamps before their protection weakens.
- Write and rehearse a runbook for a stolen key, a compromised account and a failed certificate provider.

### 8. Secure patient document delivery

- Send a notice, not the document. The email or SMS says only that the practice has shared a document.
- The link opens the portal, where the patient confirms a one-time code before viewing. The link alone never opens the file.
- Links expire after 72 hours by default. The document stays available in the portal after a new sign-in.
- After authorisation, issue a file link that works for 5 minutes or less and only for that patient and document version.
- Confirm contact details at check-in. After a phone or email change, require a fresh identity check before releasing documents.
- Before sending, show staff the patient's name, date of birth, file number, recipient and document together.
- Let staff stop access to a document sent by mistake. Then open an incident, and state that a completed download cannot be recalled.
- Sending to a pharmacy, employer, scheme or family member needs recorded consent, a verified recipient and its own access code.
- Offer a printed copy at reception for patients without email, data or a smartphone.
- If a patient insists on an email attachment, record the request and explain the risk. Send it encrypted, with the password through a different channel.
- Never send clinical documents over WhatsApp.
- Show sent, opened, downloaded, expired and stopped, without tracking pixels.

### Tests that must pass

1. Changing a single byte in a signed PDF returns `Altered`.
2. Reception, an owner without registration and a RegC admin each fail to sign.
3. An unverified, expired or suspended practitioner cannot sign or be published.
4. A revoked, expired, wrong-person or untrusted certificate blocks signing.
5. If the revocation service is offline, signing stops with a clear message.
6. A document signed before its certificate was revoked is judged at the trusted signing time.
7. A cancelled document shows `Cancelled` within 10 seconds.
8. A forwarded, expired, reused or guessed link opens nothing.
9. Practice A cannot verify, open or log against Practice B's private records.
10. Every view and denied attempt appears in the log, and removing or editing an entry is detected.
11. If the log is unavailable, documents cannot be opened.
12. No patient name or clinical detail appears in URLs, message text, error reports or server logs.
13. A prescription with only the platform seal is never shown as electronically signed.

## Sources

- [RegC PracticeDesk plans and pricing](https://regcdigital.co.za/practicedesk)
- [Azure free services](https://azure.microsoft.com/en-gb/pricing/free-services/)
- [Container Apps billing](https://learn.microsoft.com/azure/container-apps/billing)
- [Container Apps custom domains](https://learn.microsoft.com/azure/container-apps/custom-domains-managed-certificates)
- [Azure Communication Services pricing](https://learn.microsoft.com/azure/communication-services/concepts/pricing)
- [Django supported versions](https://www.djangoproject.com/download/)
- [HPCSA Booklet 10, telehealth](https://foh.fra1.digitaloceanspaces.com/activity/14666/article/RnMy1UigBepNcPjogLRmHxE8VCYh47hOUueRcZq9.pdf)
- [Medicines Act General Regulations, regulation 33](https://www.acts.co.za/medicines-/n859_33__particulars_which_mus)
- [HPCSA record retention](https://www.hpcsa-blogs.co.za/?p=5123)
- [Medical Protection on record keeping](https://www.medicalprotection.org/uk/articles/medicolegal-matters-in-healthcare-practice-rsa)

POPIA, medical certificate and minor-consent points come from general knowledge and need legal confirmation.
