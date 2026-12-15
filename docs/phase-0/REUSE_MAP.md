# Reuse map: 14 December prototype → specification build

The prototype is kept as git tag `prototype-2026-12-14` for reference. Code moves across only after it is
rewritten to the spec's rules and covered by tests.

| Prototype module | Goes to | Change needed |
| --- | --- | --- |
| `core/plans.py` pricing | `subscriptions/pricing.py` | Read prices, caps and bands from admin-managed `Plan` rows, not constants. Keep the 80 → R2,149 and 150 → R4,500 tests |
| `patients/validators.py` SA ID | `patients/validators.py` | Keep; add passport and "no ID" paths |
| `clinical/icd10.py` | `clinical/icd10.py` | Keep the rules; add primary/secondary flags and versioned MIT imports |
| `core/models.AuditEvent` hash chain | `audit` | Add device, reason, result, document version; daily signed checkpoint to immutable Blob storage; refuse the action if the write fails |
| `core/crypto.py` | `core/crypto.py` | Replace the app-wide key with per-practice data keys wrapped by Key Vault |
| `core/apps.apply_rls` | `core/rls.py` + migrations | Policies created in migrations; `SET LOCAL` per transaction; app role without ownership |
| `billing/gateways.py`, `core/paystack.py` | `integrations/payments/` | Keep signature checks; put behind a `PaymentProvider` interface with a local test provider; add iKhokha after an API check |
| `subscriptions/billing.py` | `subscriptions/` | Grace period becomes 14 days; on failure **pause new bookings only**, never block records or export |
| `telehealth` signalling | `telehealth/providers/sa_relay.py` | Becomes one `VideoProvider`; add waiting-room admit, device test, codes, audio-only fallback |
| `tests/` | `tests/` | Port the tenant-isolation and billing tests; extend to UUIDs, search, download and export |
| Templates and CSS | — | Not reused: rebuilt with Tailwind, HTMX and Alpine (CSP build) |
| Practice mini-site, "Video call now", AI help | — | Removed (out of scope, decisions D6 and D7) |
