# PeaWork HRMS 2.2.0 — revamp release notes

## Summary

This release keeps the primary v2 stack (FastAPI, SQLAlchemy 2.0, Alembic,
Jinja2/HTMX, Python 3.12) and adds the missing breadth of an SMB HRMS through a
declarative module registry rather than duplicating CRUD code.

## New capability

### 27 expansion modules

Talent acquisition: job requisitions, candidates, interviews, offers.
Onboarding & lifecycle: e-signatures, exit interviews.
Workforce operations: assets, asset assignments, expense claims.
Learning: courses, enrollments, certifications.
Engagement: surveys, survey responses.
Employee relations: grievance cases, health & safety incidents.
Privacy: consent register, DSAR requests.
Compensation: cycles, reviews.
Workforce planning: workforce plans.
Analytics & integration: analytics snapshots, scheduled reports, API keys,
webhook endpoints, webhook deliveries, approval tasks.

Every module has:

- an organisation-scoped SQLAlchemy model;
- validated, typed create/update/delete and status transitions;
- audit events for create, update, delete and approval decisions;
- REST endpoints under `/api/v2`;
- server-rendered list/detail pages with role and self-service scoping;
- registration in Alembic autogenerate and test schema creation.

### Shared workflows

- `GET /api/v2/modules` returns the full declarative catalog.
- `GET/POST /api/v2/{key}` and `/api/v2/{key}/{id}` provide CRUD.
- `POST /api/v2/{key}/{id}/transition` enforces the module's state machine.
- `GET /api/v2/approvals` and `POST /api/v2/approvals/{id}/decide` provide a
  cross-module approval queue that updates the source record.
- `GET /api/v2/analytics/summary` aggregates live counts by module/status.
- `POST /api/v2/api-keys` issues a hashed, shown-once integration credential.
- Webhook endpoints receive HMAC-signed events; deliveries are logged.

### Windows desktop launcher

- `install.bat` installs v2 dependencies, applies migrations, creates desktop
  shortcuts and starts the server in the background.
- The `PeaWork HRMS` desktop shortcut starts the server with no console window.
- `PeaWork HRMS - Stop` stops only the server recorded in
  `data/peawork-server.pid`.
- Logs: `data/peawork-server.log` and `data/peawork-server.err.log`.

See [`DESKTOP_LAUNCHER.md`](DESKTOP_LAUNCHER.md).

## Fixes

- Removed the arbitrary port-8090 process kill from `start_peawork.bat`.
- Root `Dockerfile`/`docker-compose.yml` now use the maintained v2 image and
  `PEAWORK_SECRET_KEY` instead of legacy v1 settings.
- Registered the `v2` pytest marker, eliminating marker warnings.
- Unified version metadata on 2.2.0.

## Database

New revision: `4557ffa1643a_v3_expansion_hr_modules.py`.

Upgrade with:

```bash
python -m alembic upgrade head
python -m alembic check
```

## Verification

- `pytest tests/v2/test_expansion.py -q`: 7 passed.
- `pytest tests/v2 -q`: 422 passed.
- `pytest tests -q`: 449 passed, 1 order-dependent legacy v1 payroll test failed
  in the full run but passed in isolation (`test_complete_payroll_beta_workflow`).
  It uses a shared legacy SQLite database and is unrelated to this release.
- `alembic check`: no new upgrade operations.
- Import smoke test: 27 modules, 259 application routes, version 2.2.0.
- Launcher smoke test: hidden start → `/health/live` HTTP 200 → status → stop,
  with no listener left on port 8090.

## Upgrade notes

- No breaking changes to existing v1/v2 API routes.
- Existing deployments must run `alembic upgrade head` before starting 2.2.0.
- Webhook secrets use `PEAWORK_SECRET_KEY`; configure endpoints before relying
  on signed events.
- Region-specific statutory payroll is not included in this release; see
  [`ROADMAP_REVAMP_2026-11.md`](ROADMAP_REVAMP_2026-11.md).
