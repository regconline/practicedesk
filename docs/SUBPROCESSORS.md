# Subprocessors and outside services

RegC Digital is the operator; each practice is the responsible party. A service may receive personal information
only after this list is updated, a section 72 assessment is recorded for any transfer outside South Africa, and
affected practices are told. Status: **draft for legal review**.

| Service | Purpose | Data received | Location | Agreement | Status |
| --- | --- | --- | --- | --- | --- |
| Microsoft Azure (Container Apps, PostgreSQL, Blob, Key Vault, Registry, Monitor) | Hosting, database, files, keys, logs | All practice data (encrypted at rest) | South Africa North; backup copies South Africa West | Microsoft Products and Services DPA | Planned (Phase 1) |
| Video: SA relay (own TURN on Azure VM) | Relay encrypted call media when direct connection fails | Encrypted media in transit, IP addresses | South Africa North | Covered by Azure DPA | Recommended default (D1) |
| Video: Azure Communication Services | Optional video provider | Display names, call metadata, media in transit | Resource data in "Africa" geography; media via global endpoints | Microsoft DPA | Needs section 72 assessment and practice approval (D1) |
| Email sender (ACS Email or other) | Booking and service notices without clinical details | Name, email address, message text | To confirm (D2) | DPA | Phase 1 decision |
| Paystack (RegC account) | Collect RegC subscriptions from practices | Practice billing contact, card token | Paystack infrastructure (outside SA) | Paystack terms + DPA | Planned (Phase 9); no patient data |
| Practice's own Paystack / Yoco / iKhokha | Patient payments to the practice | Payer email, amount, invoice reference | Provider | Between practice and provider (practice is responsible party) | Optional per practice (Phase 7) |
| Have I Been Pwned (Pwned Passwords range API) | Breached-password check | First 5 characters of a SHA-1 hash only (no personal data) | Global | Public API terms | Planned (Phase 1) |
| Accredited signature provider (LAWtrust / TrustFactory, to confirm) | Practitioner advanced electronic signatures | Practitioner identity, document hash | To confirm | To negotiate | Pending (D4) |
| AATL seal certificate issuer | Platform seal certificate | Organisation details only | To confirm | Certificate terms | Pending (D3) |
| Trusted timestamp authority | PAdES timestamps | Document hash only | To confirm | TSA terms | Phase 5 |
| SA SMS gateway | Optional SMS notices and codes | Mobile number, short text without clinical details | To confirm | DPA | Optional (D9) |
| GitHub | Source code and CI | No personal data (synthetic test data only) | Global | GitHub terms | Planned (Phase 0) |

Never permitted: advertising or tracking pixels, analytics tools on pages with patient data, AI services that receive
patient data, WhatsApp for clinical content.
