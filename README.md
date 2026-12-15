# RegC PracticeDesk

Multi-tenant practice management and telehealth for South African practices, by REGC Digital Services (Pty) Ltd.
Django 5.2 LTS · PostgreSQL 16 with row-level security · Azure Container Apps (South Africa North).

**Status: Phase 0 (design) — awaiting owner approval.** The build specification is `docs/SPEC.md`.

## Phase 0 documents
| Document | Purpose |
| --- | --- |
| `docs/phase-0/REQUIREMENTS_CHECK.md` | Decisions needed, conflicts, verified Azure facts |
| `docs/phase-0/REUSE_MAP.md` | What moves across from the 14 December prototype |
| `docs/security/THREAT_MODEL.md` | STRIDE threat model |
| `docs/ENTITY_DIAGRAM.md` | Entity diagram (Mermaid) and database rules |
| `docs/DATA_DICTIONARY.md` | Every field classified public / internal / personal / special / secret |
| `docs/SCREEN_MAP.md` | Every screen by surface |
| `docs/COSTS.md` | Cost forecast: free year, 10, 50 and 200 practices |
| `docs/SUBPROCESSORS.md` | Outside services, data, location, status |
| `docs/security/ASVS-L2.md` | OWASP ASVS Level 2 tracking |
| `infra/bicep/main.bicep` | Azure resources (validated with `bicep build`) |

## Local development
```bash
uv sync                                   # locked dependencies
createdb practicedesk                     # PostgreSQL 16
export DJANGO_SECRET_KEY=dev DB_USER=$USER DB_PASSWORD=
uv run ruff check src && uv run mypy src && uv run pytest
```
CI runs lint, types, tests (85% coverage gate), Bandit, pip-audit, gitleaks, Trivy and a Bicep build on every pull request.
Deploys use GitHub OpenID Connect (`.github/workflows/deploy.yml`); no passwords are stored in GitHub.
