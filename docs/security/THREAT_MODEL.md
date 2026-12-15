# Threat model (STRIDE)

Version 0.1 · Phase 0 · Review at the end of every phase and before launch.

## Assets, by value

1. Clinical records, documents and attachments (special personal information)
2. Identity data: SA ID, passport and medical aid numbers, contact details
3. Signing capability: practitioner signing sessions, platform seal key, verification codes
4. Audit trail and its daily checkpoints
5. Credentials: passwords, passkeys, TOTP secrets, recovery codes, sessions, API and gateway keys
6. Money flows: payment records, banking details shown on documents, RegC subscription billing
7. Availability of the booking page and the staff app during clinic hours

## Actors

Patient · carer/guardian · reception · nurse · practitioner · owner · practice manager · billing clerk ·
RegC admin · RegC support (time-boxed) · automated jobs · payment gateways (webhooks) · verifiers
(pharmacy, employer) · anonymous internet · a malicious insider at a practice · a malicious tenant.

## Trust boundaries

```
Internet ──▶ Container Apps ingress (TLS) ──▶ Django web ──▶ PostgreSQL (RLS)
                                         │            ├──▶ Blob Storage (private, SAS ≤ 5 min)
                                         │            ├──▶ Key Vault (data keys, seal key)
                                         │            └──▶ Outbox ──▶ Container Apps Job ──▶ email/SMS providers
Payment gateways ──webhook──▶ Django      Video provider ◀──▶ browsers      Verifier ──▶ public verify page
```

## Threats and mitigations

| # | STRIDE | Threat | Mitigation | Phase / test |
| --- | --- | --- | --- | --- |
| T1 | Information disclosure | Practice A reads Practice B data through a missing filter, IDOR or search | RLS on every tenant table with `SET LOCAL` per transaction; app DB role is not owner; UUIDs; object permission checks; tenant in cache keys, file paths, jobs | P1 · isolation suite (read, change, list, search, download, export) |
| T2 | Spoofing | Account takeover by phishing or reused passwords | Mandatory MFA (passkey/TOTP), breached-password check, rate limits by account, IP and practice, new-device alerts, no account enumeration | P1 |
| T3 | Elevation | Reception or owner without registration signs a clinical document | Signing service checks role, `Verified` registration, fresh MFA ≤ 5 min, certificate status; jobs and RegC staff have no signing path | P5 · Part 10 test 2–4 |
| T4 | Tampering | Issued PDF altered after issue | Platform seal (PAdES B-LTA), stored SHA-256, immutable storage, upload check returns `Altered` | P5 · test 1 |
| T5 | Spoofing | Fake document with a copied QR code | 128-bit random codes stored hashed; page shows status, type, date, practice and initials only; official address printed beside QR; PDF upload check | P5 |
| T6 | Repudiation | Staff deny opening a record | Append-only hash-chained audit, daily signed checkpoint in write-once Blob; action refused if the log write fails | P1, P5 · tests 10–11 |
| T7 | Information disclosure | Patient data in logs, URLs, emails, error reports | No identifiers in URLs; log scrubbing filter; message templates without clinical text; error reporting with PII scrubbing; automated test scans logs | P1 · test 12 |
| T8 | Information disclosure | Forwarded or guessed patient link opens a document | Link opens the portal only; one-time code (10 min, 5 tries); file link ≤ 5 min, bound to patient and version | P5–P8 · test 8 |
| T9 | Denial of service | Booking spam fills slots or sends mass email | ALTCHA proof-of-work, rate limits, holds expire, per-practice daily booking caps, outbox throttling | P3 |
| T10 | Tampering | Forged payment webhook marks invoices paid | Signature verification, amount and currency confirmed with the provider, idempotent references | P7 |
| T11 | Information disclosure | RegC staff browse patient records | Admin console has no clinical views; support access needs practice approval, reason, scope and ≤ 60 min, with banner and logging | P9 |
| T12 | Tampering | Malicious upload (malware, polyglot files) | Type sniffing, size limits, ClamAV scan, quarantine container, served only via short-lived SAS with `Content-Disposition` | P4 |
| T13 | Elevation | XSS or CSRF in staff app | Strict CSP (no inline, Alpine CSP build), auto-escaping, CSRF on all writes, `SameSite`, host-only cookies | P1 |
| T14 | Information disclosure | Key compromise | Key Vault with managed identities, non-exportable seal key, per-practice data keys, rotation runbook | P1, P5 |
| T15 | Spoofing | Unregistered person publishes a booking page as a doctor | Manual HPCSA iRegister check + ID video check before publishing; re-check every 3 months | P2 |
| T16 | Information disclosure | Child's confidential item shown to parent | Per-item confidentiality flag; portal and notices respect blocks | P4, P8 · journey 3 |
| T17 | Denial of service | Free-tier exhaustion or cold starts in clinic hours | Budget and usage alerts; scale-to-one during clinic hours when needed; printable day list | P1, P10 |
| T18 | Tampering | Double booking under race conditions | PostgreSQL exclusion constraint on (practitioner, time range) for active statuses | P3 · journey 4 |
| T19 | Information disclosure | Data leaves South Africa through a subprocessor | `SUBPROCESSORS.md`, section 72 record per transfer, practice approval; video default keeps media in SA (D1) | P0–P8 |
| T20 | Elevation | Supply-chain compromise | Locked dependencies (uv), Dependabot, pip-audit, Bandit, gitleaks, Trivy image scan, OIDC deploys with no stored secrets | P0 CI |
