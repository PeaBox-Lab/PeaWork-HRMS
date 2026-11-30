# Revamp roadmap — from breadth to depth

## Wave 0 — completed in this release (v2.2.0)

- [x] Audit primary app, legacy app, tests, migrations and Windows scripts.
- [x] Market checklist study and region-agnostic decision.
- [x] Declarative registry for 27 HRMS modules.
- [x] Generic org-scoped, audited CRUD/workflow service.
- [x] `/api/v2` REST API with catalog, CRUD, transitions, approvals and analytics.
- [x] Web hub, lists, detail pages, approval inbox and analytics page.
- [x] Alembic migration and `alembic check` verification.
- [x] Hidden-console Windows desktop launcher and shortcut creation.
- [x] Root Docker files repaired; pytest marker registered; versions unified.
- [x] Expansion tests and application import smoke test.

## Wave 1 — security and platform hardening (next)

1. Replace the SSO/SCIM stub with parameterised queries and a signed SAML/OIDC
   integration; add tests before enabling it.
2. Wire MFA helpers into login, with backup-code rotation and recovery flow.
3. Enforce tenant feature flags in the service layer, not just configuration.
4. Move billing state into the database with idempotent webhook events.
5. Emit the declared Prometheus metrics from middleware and service hooks.
6. Add a cross-process HA/session-store option for multi-worker deployments.
7. Route document storage through the existing object-storage adapter.

**Exit criteria:** no high-severity findings in a dependency/security review;
R5 infrastructure tests in CI; SSO disabled by default until verified.

## Wave 2 — regional payroll packs

Each pack implements a common interface: `validate`, `calculate`, `reports`,
`filings` and `golden_cases`.

- **India:** TDS, professional tax, ECR, Form 16, gratuity, final settlement.
- **US:** FICA, FUTA, SUTA, W-2, state configurations.
- **EU:** country-specific social contributions and GDPR-aligned retention.
- **Core:** multi-currency payroll, FX rate table, loans/advances, off-cycle runs.

**Exit criteria:** golden-case suites pass for each jurisdiction; payroll exports
reviewed by a local accountant; region packs independently versioned.

## Wave 3 — workflow depth

- Async webhook queue with retries, backoff and dead-letter inbox.
- Scheduled report worker with email/S3/SFTP delivery adapters.
- Automated analytics snapshot jobs and trend dashboards.
- Structured interview scorecards and survey question builder.
- Enhanced grievance/H&S escalation, SLA timers and evidence attachments.

## Wave 4 — product polish

- Field-level permissions and configurable form visibility per module.
- Bulk import/export templates for every expansion module.
- Notification digest integration for approvals and deadlines.
- Accessibility review of new module templates.
- Localisation of module labels and status names.

## Delivery principles

- Keep the existing FastAPI/SQLAlchemy/Alembic/Jinja2 stack; no rewrite.
- Add depth behind the registry contract so existing routes remain stable.
- Every new rule must be configurable by organisation, not hard-coded by country.
- Every workflow change must carry an audit event and a test.
