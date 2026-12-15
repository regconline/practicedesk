# Phase 1 report: Foundation

Exit check: **a user from Practice A cannot reach anything in Practice B**. Covered by
`src/tests/test_tenant_isolation.py` (18 tests). They check the pages, the Django layer and PostgreSQL, using the real non-owner app role.

## What works

| Area | What was built |
| --- | --- |
| Azure | `infra/bootstrap/azure-bootstrap.sh` (run once in Cloud Shell) creates the resource group, Key Vault, secrets, keys and the GitHub OIDC identity. Bicep creates the VNet, a **private** PostgreSQL (no public endpoint), storage with a write-once audit container, the registry, the Container Apps environment and a R500 budget, all in South Africa North. |
| Pipeline | CI runs Ruff, mypy (strict), pytest (85% gate), Bandit, pip-audit, gitleaks, Trivy and a Bicep build. Deploy works in two passes: it migrates first and changes the web app only if migrations succeed, then runs a health check. No secrets are stored in GitHub. |
| Tenants | Practices, verified hostnames (unknown hosts are rejected) and a tenant-to-database router. Each request runs in one transaction with `SET LOCAL app.practice_id`. Row-level security is enabled and forced on every practice-owned table. The app role owns nothing and cannot bypass RLS. |
| Accounts | Invite-only, single-use links that expire after 48 hours. Argon2id, 12+ characters and a breached-password check (k-anonymity). A passkey or authenticator app is **mandatory**, and there are 10 recovery codes. A fresh (≤5 min) second factor is required before adding staff, changing roles, approving resets and exports. Idle lock after 10 minutes (a practice can set less) keeps the open page. Sessions end after 12 hours. Users see their devices and sessions, can sign out everywhere, and get a new-device email. Rate limits apply, and responses never reveal whether an email address has an account. |
| Resets | A staff member who loses their factors asks for a reset; the owner confirms identity and approves. A solo owner gets a RegC identity check with a 24-hour delay and alerts. |
| Roles | Owner, Practitioner, Practice manager (staff rights only if granted), Reception, Billing and Nurse/Assistant. Custom permission sets on Practice/Group plans. Clinical rights need a verified registration (set in Phase 2). Plan limits come from admin rows: Solo allows 1 practitioner and 1 other staff member, Practice up to 5 practitioners. Shared or generic accounts are blocked. Removing someone ends all their sessions at once and keeps their history. Switching practice is explicit. |
| Audit | Append-only (no UPDATE/DELETE for any role, and the app role has insert and read only). Each practice has its own SHA-256 hash chain. A signed daily checkpoint goes to write-once storage. If a write fails, the action is refused. Owners can search and export (with spreadsheet-injection protection). Viewing or exporting the log is itself logged. `manage.py verify_audit` checks everything. |
| Encryption | AES-256-GCM field encryption with a data key per practice, wrapped by Key Vault (RSA-OAEP-256), and bound to the practice and the field. Keyed blind index per practice. Key rotation and Key Vault key rewrap commands. Authenticator secrets are encrypted with a platform key. |
| RegC console | Not linked anywhere. Needs a RegC admin with a recent second factor. Covers plans and prices, creating a practice (the owner is emailed an invitation), legal texts, the outbox, identity resets and users. |

## Tests

92 tests pass with 92.7% coverage. Ruff, mypy strict, Bandit and pip-audit are clean, and the GitHub CI run on `main` is green. That run includes the Docker build and the Trivy scan with no high or critical findings.

## Known gaps (planned, not hidden)

- **Email is "Not connected" in Azure** until Azure Communication Services is set up (decision D2). Until then, invitation emails wait in the outbox. The console shows them, and nothing is lost.
- Recovery codes use the account library's design: an encrypted seed, not individual hashes. The seed is encrypted with a Key Vault-wrapped key. **Decision needed (D12):** accept this, or have custom hashed codes built in Phase 10.
- Shared-account detection checks names and addresses now. Detecting simultaneous use from two places comes with the Phase 4 alerts.
- Key Vault and Storage use public endpoints with identity-only access. Private endpoints cost about R130 a month each, so they were left out. The database is private.
- The staff app has no custom domain yet. It runs on its Azure address until `practicedesk.regcdigital.co.za` is connected.

## Azure cost impact

All within the free year, except the private DNS zone for the database, about **R9 a month**.

## What you must do

1. Re-run `bash bootstrap.sh staging` in Cloud Shell. It's safe to repeat, and it now also creates the audit-signing key.
2. Run **Actions → Deploy → staging**.
3. Create the first RegC admin. In Cloud Shell, run `az containerapp exec -g rg-practicedesk-staging -n pd-staging-web --command "python manage.py create_regc_admin --email you@... --name 'Your Name'"`. It asks for the password, then you add a passkey at first sign-in.
