# PeaWork HRMS code audit — November 2026

## Scope

Audit of the checked-out repository at the start of the revamp. Two generations
 coexist:

| Area | Role | Observations |
| --- | --- | --- |
| `peawork/` | Primary v2 FastAPI application | 51 ORM models, ~140 JSON API routes, ~88 server-rendered web routes, 381 tests, 18 Alembic migrations, Jinja2/HTMX UI. |
| `app/` | Legacy v1.2 reference | Kept for migration/audit comparison; not the deployment target. |
| `deploy/` | Production assets | Working v2 Dockerfile, Compose, Caddy and systemd-style entrypoint. |
| Windows scripts | Local desktop use | `install.bat` installed legacy `requirements.txt`; `start_peawork.bat` force-killed any listener on port 8090; no desktop launcher existed. |

## Confirmed strengths

- Clean separation of `models.py`, `services/`, `api/`, `web/`, `schemas.py`,
  `templating.py`, `security.py`, `middleware.py` and `migrations/`.
- SQLAlchemy 2.0 typed models, UUID primary keys, organisation scoping and a
  consistent audit trail via `services/audit.py`.
- Cookie-session authentication with CSRF double-submit, login throttling,
  password hashing upgrades and hardened response headers.
- Alembic migration history and a test suite covering v2 workflows.
- Existing payroll engines for UK and Germany, leave, documents, onboarding,
  performance, time/attendance and reporting.

## Findings addressed in this revamp

| ID | Finding | Resolution |
| --- | --- | --- |
| A1 | No market-complete module catalogue; many HRMS capabilities existed only as stubs or not at all. | Added a declarative registry of 27 org-scoped modules with generic CRUD, workflow and UI. |
| A2 | No cross-module approval inbox or consistent status transitions. | Added `ApprovalTask`, transition validation and a single approval inbox. |
| A3 | No API-key/webhook integration layer. | Added hashed API keys, scoped webhook endpoints and a delivery log. |
| A4 | No employee-facing privacy consent/DSAR records in the v2 primary app. | Added `ConsentRecord` and `DSARRequest` modules. |
| A5 | `install.bat` installed v1 dependencies and left a visible console. | Now installs `requirements/v2.txt`, runs migrations and creates a hidden desktop launcher. |
| A6 | `start_peawork.bat` killed arbitrary processes on port 8090. | Removed; background start/stop now tracks only its own recorded PID. |
| A7 | Root `Dockerfile`/`docker-compose.yml` pointed at legacy `run.py` and `PEAWORK_SECRET`. | Root Docker files now use the maintained v2 image and `PEAWORK_SECRET_KEY`. |
| A8 | `@pytest.mark.v2` generated 381 unregistered-marker warnings. | Registered the `v2` marker in `pyproject.toml`. |
| A9 | Version drift: tag `v2.1.23`, `__version__ = 2.1.0`, config `2.0.0`. | Unified on `2.2.0`; `Settings.version` now derives from the single `VERSION` constant. |
| A10 | Alembic `env.py` and `create_all()` did not register expansion models. | Both now import `peawork.expansion` so autogenerate and test schema creation see them. |

## Findings deliberately not changed in this pass

These are real gaps but were outside the breadth-first scope. They are carried
into the roadmap rather than papered over with shallow code:

- **Region payroll depth:** India TDS/PT/ECR/Form 16/gratuity/final settlement,
  US FICA/FUTA/SUTA/W-2, multi-currency FX, loans/advances and off-cycle runs
  are not implemented by the generic expansion registry.
- **R5 infrastructure stubs:** MFA helpers are unwired; SSO/SCIM contains a SQL
  injection risk and needs a security review; billing is in-memory; tenant
  feature flags are unused; HA is in-process; several Prometheus metrics are
  declared but not emitted; R5 infrastructure has no dedicated tests.
- **Documents:** the object-storage adapter is not yet used by the document
  service.
- **Legacy surface:** `app/` remains for comparison only and is not maintained.

## Verification performed

- `alembic revision --autogenerate` produced a single migration
  (`4557ffa1643a_v3_expansion_hr_modules.py`).
- `alembic upgrade head` and `alembic check` completed with no drift.
- `pytest tests/v2/test_expansion.py -q`: 7 passed.
- Application import smoke test: 27 modules registered, 259 routes exposed.

## Conclusion

The repository now has the breadth expected of an SMB HRMS while preserving the
existing FastAPI/SQLAlchemy/Alembic/Jinja2 stack. The remaining work is depth:
region packs, payroll statutory detail and hardening of the previously stubbed
R5 infrastructure.
