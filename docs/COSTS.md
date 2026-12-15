# Cost forecast

**Estimate, not a quote.** Based on public Azure list prices in USD, converted at **R18 = US$1**. South Africa North
prices can differ from US prices by about ±20%. Confirm every line in the Azure pricing calculator for
South Africa North before provisioning, and again before each scale step. Excludes VAT.

## Usage assumptions per practice per month

| Driver | Solo | Practice (5 doctors) |
| --- | --- | --- |
| Paid consultations | 100 | 400 |
| Share virtual | 25% | 15% |
| Video participant-minutes (2 people × 15 min) | 750 | 1,800 |
| Emails sent | 600 | 2,400 |
| Stored files and PDFs | 0.3 GB | 1.5 GB |

## Unit prices used

| Item | Price |
| --- | --- |
| Container Apps (Consumption) | ~$0.000024 per vCPU-second, ~$0.000003 per GiB-second, after the always-free 180,000 vCPU-s / 360,000 GiB-s / 2M requests |
| PostgreSQL Flexible B1MS | ~$15/month + storage ~$0.13/GB (free 12 months: 750 h, 32 GB, 32 GB backup) |
| PostgreSQL B2ms / General Purpose D2ds / D4ds | ~$60 / ~$170 / ~$340 per month (HA doubles compute) |
| Blob Storage hot | ~$0.02–0.05/GB (GRS ≈ double LRS) |
| Key Vault Standard / Premium HSM key | $0.03 per 10,000 operations / ~$1 per key per month + operations |
| Video, ACS option | $0.004 per participant-minute (15-min, 2-person call ≈ $0.12 ≈ R2.16) |
| Video, SA relay option (D1) | TURN relay VM B2ats v2 (free 12 months), then ~$10–20/month + bandwidth |
| Email | ~$0.00025 per email (provider-dependent) |
| SMS (SA gateway, optional) | ~R0.25–R0.40 per SMS, passed through to practices that switch it on |
| Log Analytics | 5 GB/month free, then ~$2.30/GB |
| Platform seal certificate (D3) | Quote needed; budget R8,000–R20,000 a year |

## Monthly estimates

| Line | Free year (pilot, ≤3 practices) | 10 practices, after free year | 50 practices | 200 practices |
| --- | --- | --- | --- | --- |
| Web + jobs (Container Apps) | R0 (within free grant) | R600 (1 replica 0.5 vCPU / 1 GiB) | R2,500 (2 × 1 vCPU / 2 GiB) | R5,400 (3–4 replicas) |
| PostgreSQL | R0 (B1MS free) | R350 (B1MS + 32 GB) | R1,300 (B2ms + 128 GB) | R12,500 (D4ds with HA + 512 GB) |
| Backups (geo / dump to GRS Blob) | R20–R60 | R80 | R300 | R900 |
| Blob Storage | R0 (5 GB free) | R40 | R200 | R700 |
| Key Vault (+ HSM seal key) | R20 | R40 | R60 | R150 |
| Container Registry | R0 (12 months) | R90 (Basic) | R90 | R360 (Standard) |
| Monitoring / logs | R0 | R100 | R550 | R1,450 |
| Redis, Front Door / WAF | — | — | — | R1,300 |
| TURN relay (video, SA option) | R0 | R300 | R700 | R2,200 |
| Email | R5 | R30 | R150 | R600 |
| **Platform subtotal** | **≈ R50–R100** | **≈ R1,650** | **≈ R5,850** | **≈ R25,500** |
| Seal certificate (yearly ÷ 12) | R0 (dev cert) | R700–R1,700 | R700–R1,700 | R700–R1,700 |
| Video if ACS is used instead | ~R14 per Solo / R32 per Practice per month at the assumptions above | R250 | R1,300 | R5,100 |

## Against revenue

A Solo practice with 100 paid consultations pays R799 + 50 × R45 = **R3,049** a month. Ten such practices bring in about
R30,500 a month against about R1,650–R3,350 of infrastructure. Infrastructure stays under 10% of subscription revenue at
every stage shown, before support time, legal costs, payment fees and tax.

## Budget alerts (set in Phase 1)

- Amount alerts: R100, R300, R500 a month during the free year.
- Free-grant alerts at 50%, 80% and 100% for Container Apps vCPU-seconds, GiB-seconds and requests,
  PostgreSQL hours and storage, and Blob storage.

## Free-tier limits stated plainly

- The free compute grant is about 200 running hours a month at 0.25 vCPU / 0.5 GiB. With scale-to-zero, the first
  request after idle waits for a cold start (several seconds). PDF rendering may need 1 GiB, which halves free hours.
- No high availability on the free tier: a database or zone outage means downtime until restore.
- Recovery target (lose ≤ 1 hour, restore ≤ 8 hours) is met by point-in-time restore in-region; geo-copies can lag
  up to an hour.
