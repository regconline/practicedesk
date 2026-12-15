# OWASP ASVS Level 2 checklist (tracking)

Target: ASVS 4.0.3 Level 2 for the staff app, booking page, portal, verify page and admin console. Each row is
updated with evidence (test name, config file or review note) as phases complete.

| Chapter | Key Level 2 requirements for PracticeDesk | Planned in | Evidence | Status |
| --- | --- | --- | --- | --- |
| V1 Architecture | Threat model, trust boundaries, central auth/access control, secure SDLC | P0 | `docs/security/THREAT_MODEL.md` | In progress |
| V2 Authentication | 12+ char passwords, breached-password check, MFA for all staff, passkeys, rate limiting, no enumeration, recovery codes hashed | P1 | | Planned |
| V3 Session | Host-only secure HttpOnly cookies, idle 10 min / absolute 12 h, re-auth for sensitive actions, logout everywhere | P1 | | Planned |
| V4 Access control | Deny by default, object-level checks, RLS, role matrix tests, no IDOR | P1–P9 | | Planned |
| V5 Validation & encoding | Server-side validation, auto-escaping, no raw SQL with input, safe redirects, CSV formula neutralising, SSRF guards | P1–P8 | | Planned |
| V6 Cryptography | Approved algorithms, per-practice data keys in Key Vault, key rotation, 128-bit random codes | P1, P5 | | Planned |
| V7 Errors & logging | No PII in logs, audit of security events, tamper-evident log | P1, P5 | | Planned |
| V8 Data protection | No sensitive data in URLs/caches, `Cache-Control: no-store` on authenticated pages, retention rules | P1, P8 | | Planned |
| V9 Communications | TLS 1.2+, HSTS, no mixed content | P1 | | Planned |
| V10 Malicious code | Dependency, secret and container scanning in CI; no unsafe deserialisation | P0 | `.github/workflows/ci.yml` | In progress |
| V11 Business logic | Booking holds, double-booking constraint, payment idempotency, signing rules | P3, P5, P7 | | Planned |
| V12 Files | Type sniffing, size limits, malware scan, quarantine, private storage, short-lived links | P4 | | Planned |
| V13 API | Versioned `/api/v1/`, auth on every endpoint, schema validation, rate limits | P3+ | | Planned |
| V14 Configuration | Strict CSP, security headers, no debug in prod, locked dependencies, secrets in Key Vault | P0–P1 | | Planned |
