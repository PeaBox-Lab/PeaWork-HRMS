# PeaWork HRMS

PeaWork is an open-source HRMS designed for self-hosting on Linux. The repository
contains two generations:

| Package | Status | Purpose |
| --- | --- | --- |
| `peawork/` | **v2.0 — primary** | Modular FastAPI/PostgreSQL rebuild for production use |
| `app/` | Legacy v1.2 | Reference implementation kept for migration and audit comparison |

The v2 package is the target for new deployments. It provides authentication,
employee records, leave, documents, audit logging, an admin area and a JSON API,
with Alembic migrations, tests, Docker Compose and systemd assets.

## v2 quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements/v2-dev.txt

export PEAWORK_ENV=dev
export PEAWORK_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export PEAWORK_DATABASE_URL="sqlite:///./data/peawork_v2.db"
export PEAWORK_BOOTSTRAP_ADMIN_EMAIL="admin@example.com"
export PEAWORK_BOOTSTRAP_ADMIN_PASSWORD="DevSmokePass123!"

python -m alembic upgrade head
python -m peawork init --demo
python -m uvicorn peawork.main:app --reload --port 8090
```

Open <http://127.0.0.1:8090>. Demo login: `employee@example.com` /
`EmployeeDemo123!` (manager: `manager@example.com` / `ManagerDemo123!`).

### Full HRMS module catalogue (v2.2)

The primary app now includes 27 additional organisation-scoped modules driven by
a declarative registry: recruitment (requisitions, candidates, interviews,
offers), e-signatures, exit interviews, assets, expense claims, learning,
surveys, grievances, health & safety, consent/DSAR, compensation cycles and
reviews, workforce plans, analytics snapshots, scheduled reports, API keys,
webhooks and a cross-module approval inbox.

Explore them at `/modules`, `/approvals` and `/analytics`, or through the
versioned API at `/api/v2/modules`. See
[`docs/MARKET_REQUIREMENTS_2026.md`](docs/MARKET_REQUIREMENTS_2026.md) and
[`docs/RELEASE_NOTES_2.2.0.md`](docs/RELEASE_NOTES_2.2.0.md).

### Region packs (top 10 economies)

Configurable country defaults for the US, China, Germany, Japan, UK, India,
France, Russia, Italy and Brazil cover payroll bands, social contributions,
statutory leave and generated public holidays. Browse `/regions` or query
`/api/v2/regions`; see [`docs/REGION_PACKS_2026.md`](docs/REGION_PACKS_2026.md).

Payroll is selected per employee country: dedicated engines handle UK PAYE/NI,
German Lohnsteuer/social insurance, US federal withholding/FICA/FUTA/SUTA and
India's configured PF/ESI/PT/TDS rules. The remaining top-10 economies use a
clearly-labelled pack-backed preview until reviewed statutory rule versions are
configured. See [`docs/PAYROLL_ENGINES_2026.md`](docs/PAYROLL_ENGINES_2026.md).

Multi-currency payroll converts compensation into the payroll run's currency
using effective-dated FX rates (direct, inverse or cross paths) recorded per
organisation via `/api/v2/fx`; previews and payslips retain the source currency
and applied rate.

Employee loans and salary advances support off-cycle disbursement runs that pay
out the disbursed amount in a single payslip. The `/api/v1/loans` API manages the
loan lifecycle: create, list, disburse (creates an off-cycle run), and record
repayments. Outstanding balances persist across runs and can be queried via the
API. See [`/api/v1/loans`](/api/v1/loans) for details.

A year-to-date earnings/tax ledger accumulates org-scoped, currency-keyed
totals per employee and tax year from finalized/paid payslips. `/api/v1/ytd`
and `/api/v1/ytd/{employee_id}/annual-totals` expose YTD and annual figures for
reporting and annual statutory filings; `POST /api/v1/ytd/rebuild` recomputes
the ledger from source payslips. See [`docs/YTD_LEDGER.md`](docs/YTD_LEDGER.md).


### Windows desktop launcher

`install.bat` now installs v2 dependencies, applies migrations, creates a
desktop shortcut and starts the server in the background with **no visible
console window**. Use the `PeaWork HRMS` shortcut to start and
`PeaWork HRMS - Stop` to stop it. See
[`docs/DESKTOP_LAUNCHER.md`](docs/DESKTOP_LAUNCHER.md).

### Sample data, bulk import and Excel reports

The admin area now ships three data-management features:

- **Sample data** — generate a 100-employee hierarchy (CEO → department heads →
  managers → individual contributors) from `/admin/settings` or
  `python -m peawork seed-sample --count 100`. Sample records are flagged with
  `is_sample` and can be removed with `python -m peawork clean-sample` without
  touching real employees, users, departments or positions.
- **Bulk import** — upload CSV or XLSX from `/admin/import`. The whole file is
  validated first; any failing row rolls back the entire upload. Download
  templates from the same page. Unknown departments and positions can be
  created automatically, and managers are resolved after every employee exists.
- **Excel reports** — export the employee register
  (`/admin/reports/employees.xlsx`) or the full organisation workbook
  (`/admin/reports/full.xlsx`, nine sheets: summary, employees, departments,
  positions, leave requests, leave balances, documents, users and audit log).
  Formula injection is neutralised on every cell.

Run the v2 tests with `pytest tests/v2 -q`. Full setup, production Compose,
systemd, backups and the security checklist are in
[`docs/V2_QUICKSTART.md`](docs/V2_QUICKSTART.md). Design and delivery context:

- [`docs/ARCHITECTURE_V2.md`](docs/ARCHITECTURE_V2.md) — target architecture and ADRs
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — R0–R5 release plan
- [`docs/AUDIT_2026-11.md`](docs/AUDIT_2026-11.md) — v1 audit findings and pilot gates

## Legacy v1.2.0 reference

Employee and manager experience platform built on Global Core HR. v1.2 adds self-service, unified work, approvals, notifications, documents, team calendar and a mobile-ready PWA while preserving production controls.  
### Included
#### HR foundation
- Secure login, PBKDF2 password hashing, role-based access and audit events  
- Employee master, effective-dated hire history, departments, positions and manager relationships  
- Leave requests and approvals, India holiday calendar, document register and CSV export  
- Operational dashboard, reports, REST API, SQLite local mode and Docker local-server mode  
#### v1.2 Employee Experience
- Employee profile, assignment, documents and request self-service
- Approval-gated profile changes and HR service resolution
- Document acknowledgements and notification preferences
- Unified inbox linked to existing source workflows
- Manager team overview, approval inbox, tasks and calendar
- Installable responsive PWA with static-shell offline fallback

#### v1.1 Global Core HR
- Global legal entities, work locations, cost centers and projects
- Job families, job profiles, grades, levels and required skills
- Global employee identifiers and effective-dated assignments
- Approval-gated transfers and salary-history changes
- Job-to-employee skill-gap views
- Reusable onboarding and employee-transition journeys
- Employee lifecycle event history
- Approval-gated offboarding with evidence-based access, asset, handover and payroll tasks

#### v1.0 Production hardening candidate
- CSRF, secure response headers, login throttling and revocable tenant-bound sessions
- Versioned password hashing and default-secret/bootstrap startup gates
- Upload type/MIME/size controls and fail-closed malware-scanner option
- Retention policies, legal holds, data-subject requests, grievance and breach workflows
- English/Hindi shell localization and global accessibility improvements
- Accessibility findings, DR exercises and load-test evidence records
- Eight evidence-based production gates for independent security, privacy, accessibility, localization, resilience and performance review
- Readiness command that fails while evidence is missing or high-risk events remain open

#### v0.6 Cloud beta
- Separate cloud control plane and cloud audit trail
- Database-per-tenant SQLite and schema-per-tenant PostgreSQL isolation
- Tenant-bound sessions, subscription limits and custom-domain state
- OIDC/SAML configuration and hashed one-time SCIM provisioning tokens
- Tenant-prefixed local or S3-compatible object storage
- Health checks, metrics, backup/PITR policies and backup history
- Local SQLite preflight and migration into SQLite or PostgreSQL tenant targets
- Cloud Compose, environment template and deployment preflight scripts

#### v0.5 India payroll beta
- Configurable earnings, deductions, reimbursements and employer costs
- Effective-dated salary structures and employee compensation
- Attendance-linked payable days and loss-of-pay proration
- Approved variable inputs, arrears, recoveries and reimbursements
- Payroll preview, prior-period variance checks and finalization controls
- Employee payslips and debit-credit-balanced accounting export
- Validation gates for statutory components; no statutory rates are represented as filing-ready

#### v0.4 Talent
- Performance cycles, participants and review deadlines
- Weighted goals/OKRs with alignment, metrics and update history
- Structured check-ins and evidence-based self/manager reviews
- 360 feedback with relationship and visibility controls
- Skill and competency profiles with manager verification
- Development plans and measurable actions
- Calibration sessions, adjusted ratings, performance/potential buckets and rationale

#### v0.3 Workforce
- Shifts, weekly-off patterns and effective-dated employee assignments  
- Attendance with calculated worked/overtime hours and duplicate-safe daily upserts  
- Overtime requests and approvals  
- Weekly timesheets, project/activity entries, submission, correction and approval  
- Biometric device register, CSV import and authenticated punch API  
- Transactional monthly leave accrual jobs with duplicate-run protection  
- Monthly manager calendar combining attendance and leave events  
- One-click Windows setup that remains visible and launches the application  
#### v0.2 Hire-to-onboard
- Requisitions with openings, target dates, hiring managers and lifecycle status  
- Candidate directory, r  sum   registration and source tracking  
- Candidate-to-requisition applications with a controlled pipeline  
- Interviews, structured scorecards, ratings, feedback and recommendations  
- Offers with compensation, joining date and acceptance lifecycle  
- Configurable onboarding journeys and relative-due-date task templates  
- Generated onboarding plans with task ownership, blockers and completion tracking  
- Probation review scheduling, ratings and confirm/extend/exit recommendations  
- Atomic employee conversion that creates employee history and closes the successful application/requisition  
- New authenticated APIs for requisitions, candidates, applications and onboarding plans  
### Run locally
#### Windows     one-click setup
1. Double-click `install.bat`.  
2. The setup window remains open and reports any installation failure.  
3. After successful setup, press a key to launch the server and open PeaWork in your browser.  
4. For later use, double-click `start_peawork.bat`; installation is not repeated.  
Command-line alternative:  
```bat  
install.bat  
```  
#### Linux/macOS
```bash  
chmod +x install_local.sh  
./install_local.sh  
. .venv/bin/activate  
python run.py  
```  
Open `http://127.0.0.1:8090`.  
Demo credentials: `admin` / `ChangeMe123!`  
**Change the password and `PEAWORK_SECRET` before real use.** This remains a functional MVP, not a production compliance certification.  
### Docker local server
```bash  
export PEAWORK_SECRET='a-long-random-secret'  
docker compose up -d --build  
```  
### Test
```bash  
pytest -q  
```  
### API
Interactive documentation: `/docs`  
- `GET /api/v1/employees`  
- `GET /api/v1/departments`  
- `GET /api/v1/leave-requests`  
- `GET /api/v1/requisitions`  
- `GET /api/v1/candidates`  
- `GET /api/v1/applications`  
- `GET /api/v1/onboardings`  
- `GET /api/v1/attendance`  
- `GET /api/v1/shifts`  
- `GET /api/v1/timesheets`  
- `POST /api/v1/biometric-punch`
- `GET /api/v1/performance-cycles`
- `GET /api/v1/goals`
- `GET /api/v1/feedback-requests`
- `GET /api/v1/skills`
- `GET /api/v1/development-plans`
- `GET /api/v1/payroll-periods`
- `GET /api/v1/payroll-runs`
- `GET /api/v1/payslips`
- `GET /api/v1/cloud/tenants`
- `GET /api/v1/cloud/service-checks`
- `POST /scim/v2/Users`
- `GET /metrics`
- `GET /api/v1/core-hr/assignments`
- `GET /api/v1/core-hr/events`
- `GET /api/v1/core-hr/journeys`
- `GET /api/v1/core-hr/offboarding`
- `GET /api/v1/experience/inbox`
- `GET /api/v1/experience/team-calendar`  
See `docs/ARCHITECTURE.md`, `docs/PRODUCT_REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, and `docs/V02_HIRE_TO_ONBOARD.md`, `docs/V03_WORKFORCE.md`, and `docs/V04_TALENT.md`, and `docs/V05_PAYROLL_BETA.md`, and `docs/V06_CLOUD_BETA.md`, `docs/V10_PRODUCTION_HARDENING.md`, and `docs/PRODUCTION_CONTROLS.md`, and `docs/V11_GLOBAL_CORE_HR.md`, and `docs/V12_EMPLOYEE_EXPERIENCE.md`.


### Cloud beta quick start

```bash
cp .env.cloud.example .env
# Replace every placeholder secret in .env
docker compose -f docker-compose.cloud.yml up -d --build
python scripts/create_object_bucket.py
```

Run `python scripts/cloud_preflight.py` in the configured application environment before opening cloud access. The cloud beta records SSO, domain, TLS and PITR orchestration state but requires provider integration and independent validation before production use.


### Production readiness

The repository is a production-hardening candidate, not a self-certified production release. Configure approved secrets and scanning, complete independent assessments and operational exercises, attach evidence in Production Readiness, then run:

```bash
python scripts/readiness_check.py
```

The command exits unsuccessfully until every required gate is verified and no open high/critical security event remains.
