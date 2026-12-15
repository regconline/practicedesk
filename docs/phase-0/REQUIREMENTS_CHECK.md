# Phase 0 · Requirements check

Status: **awaiting owner approval** · Prepared 15 December 2026 · Source: `docs/SPEC.md`

This file checks the specification against verified facts about Azure, South African rules and the
prototype built on 14 December 2026. It lists every conflict, gap and decision. Nothing in Phase 1 starts
until the decisions in section 1 are answered.

## 1. Decisions needed from the owner

| # | Decision | Why it matters | Recommendation |
| --- | --- | --- | --- |
| D1 | **Video provider and data location** | Azure Communication Services (ACS) stores resource data in a chosen *geography*, and "Africa" is offered. But calls use Microsoft's global endpoints for low latency, so live media may be relayed outside South Africa. The spec says to stop and ask (Part 6, Part 10 §1). | Build the `VideoProvider` interface with two providers: (a) **SA relay**: browser-to-browser WebRTC with our own TURN relay on a small VM in South Africa North, so media never leaves SA; (b) **ACS (Africa geography)**, switched on per practice only after a recorded section 72 assessment and the practice's approval. Default: (a). Cost: about R150–R300 a month for the relay VM after the free year. |
| D2 | **Email sender** | Booking messages carry names and email addresses (personal information, no clinical detail). | ACS Email if it can use the Africa geography; otherwise a sender with a recorded section 72 ground. Confirm in Phase 1. |
| D3 | **Platform seal certificate** | A seal that Adobe Acrobat trusts needs an organisation certificate from an Adobe-trusted (AATL) issuer, with the key in hardware (Key Vault Premium). This is a paid, yearly item and cannot come from the free tier. | Development: self-made certificate (clearly marked). Production: buy an AATL document-signing certificate before Phase 5 exit. Get 2 quotes. |
| D4 | **Accredited signature provider for prescriptions** | Regulation 33 requires an advanced electronic signature for e-prescriptions. | You contact LAWtrust and TrustFactory now (accreditation, remote-signing API, price per signature). Until connected, prescriptions are "Print and sign in ink". |
| D5 | **HPCSA verification process** | No public HPCSA API was found. Verification is manual on iRegister plus an identity check on video. | RegC admin does it, about 15 minutes per practitioner, re-checked every 3 months. Decide who is trained and whether there is a fee. |
| D6 | **Scope change from 14 December** | The spec removes the practice website and the "Video call now" button, and requires a **staff decision on every booking** (no auto-confirm). | Follow the spec. The prototype's mini-site becomes the one-page booking page; on-demand calls are dropped. Confirm. |
| D7 | **AI writing help** | Built in the prototype, but the spec does not include it, and Part 10 §1 forbids using patient data for AI. | Remove from the product. Revisit later as a separate, opt-in feature with its own legal review. |
| D8 | **Backups and recovery targets** | Target: lose at most 1 hour, restore within 8 hours. PostgreSQL point-in-time restore meets this in-region. Geo-redundant backup to South Africa West (Microsoft's in-country disaster-recovery region) must be chosen when the server is created and may not be offered on the free B1MS tier; geo copies can lag up to 1 hour. | Turn on geo-redundant backup if offered; also an encrypted nightly `pg_dump` to Blob Storage with GRS (South Africa North → West, stays in SA). Small cost (about R20–R60 a month). State honestly: free tier gives **no** high availability. |
| D9 | **SMS and WhatsApp** | Both cost money per message. | Launch email-only. Add an SA SMS gateway when a practice accepts the cost. WhatsApp Business later. |
| D10 | **ICD-10 file licence and scheme list** | The SA Master Industry Table is published free, but its licence terms must be confirmed. The scheme list must be checked against the Council for Medical Schemes. | You (or your attorney) confirm both before Phase 5. |
| D11 | **Legal drafts** | Privacy notice, terms, operator agreement, PAIA manual, impact assessment and confidentiality undertaking. | I draft them marked "Draft for legal review"; an attorney approves before launch. |

## 2. What the spec gets right and needs no change

- Django 5.2 LTS, PostgreSQL everywhere, modular monolith, HTMX/Alpine/Tailwind, allauth, WeasyPrint,
  pyHanko, django-storages: all suitable.
- Container Apps (Consumption) free grant confirmed: 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million
  requests a month. PostgreSQL B1MS free for 12 months: 750 hours, 32 GB storage, 32 GB backup.
- South Africa North hosts Container Apps, PostgreSQL Flexible Server, Blob Storage, Key Vault and Container Registry.
  Data at rest in South Africa North stays in South Africa (Microsoft data-residency chart).

## 3. Technical notes that change the prototype

| Area | Prototype (14 Dec) | Spec | Phase 1 action |
| --- | --- | --- | --- |
| Database roles | App connected as table owner with forced RLS | App user must not own tables or bypass RLS | Separate `pd_migrator` (owner) and `pd_app` (DML only) roles |
| RLS context | Session-level `set_config` per request | Per transaction | `SET LOCAL` inside each transaction via a transaction hook |
| Keys | Integer IDs in URLs | UUIDs | UUID primary keys on every main record |
| Encryption | One app-wide Fernet key | Data key per practice, wrapped by Key Vault | Envelope encryption with short in-memory cache |
| Auth | Custom TOTP | allauth with passkeys, 10 recovery codes, 12-char minimum, breached-password check, re-auth for risky actions | Replace |
| Jobs | Cron loop container | Outbox + Container Apps Job every 5 minutes, row locks | Replace |
| Booking | Auto-confirm option, website, instant video | Request → staff decision, holds (4 working hours), waiting list, DB-level overlap constraint | Rebuild; add PostgreSQL exclusion constraint |
| Documents | ReportLab PDFs, QR to token | WeasyPrint PDFs, platform seal (PAdES), fingerprint check, 128-bit codes stored hashed | Rebuild |
| Front end | Hand-written CSS, vanilla JS | Tailwind + HTMX + Alpine | Use the **Alpine CSP build** (normal Alpine needs `unsafe-eval`, which a strict CSP forbids) |
| Bot protection | Honeypot | Accessible, slow-connection-friendly | ALTCHA (self-hosted proof-of-work, no third party, works with screen readers) |
| Breached passwords | None | Required | Have I Been Pwned range API (only 5 hash characters leave the server) with an offline top-100k list as fallback |

Reusable with changes: pricing calculator (verified examples), SA ID validator, ICD-10 rules, audit hash chain,
Paystack and Yoco adapters with webhook verification, field-encryption helpers, the tenant-isolation test approach
and 62 existing tests. See `REUSE_MAP.md`.

## 4. Conflicts inside the spec, resolved by the stricter rule

| Conflict | Resolution |
| --- | --- |
| Part 3 allows HEIC uploads; Part 10 says scan and quarantine | Accept HEIC, convert to JPEG on the server after scanning, keep the original |
| Part 4 shows practice number on the booking page; Part 10 limits public details | Practice number and council number are public professional details: shown, as the spec lists |
| Part 7 "send reminders without clinical details" and Part 10 §8 "send notice, not document" | Same rule everywhere: messages never contain clinical details or attachments by default |
| Part 5 drag-to-reschedule vs Part 4 "new time also needs confirmation" | Staff-initiated moves are confirmed by staff in the same action; patient-initiated moves create a new request |
| Malware scanning on the free tier | Microsoft Defender for Storage costs money. Use ClamAV in a Container Apps Job (free compute) with quarantine container; revisit at scale |

## 5. Items I cannot do and you must

1. Create the Azure account (free account, ZA billing address) and a GitHub organisation repository.
2. Contact signature providers (D4) and seal-certificate issuers (D3).
3. Appoint and register the Information Officer; engage an attorney for D11.
4. Confirm ICD-10 licence and the CMS scheme list (D10).
5. Recruit two friendly pilot practices for the 4-week pilot.
