# Gap analysis — revamp wave, November 2026

## Method

Each market module was compared with the primary v2 application before the
revamp. Items were classified as **present**, **stubbed** or **missing**. The
revamp added breadth using a declarative registry; the residual gaps below are
depth/hardening items that should not be mistaken for completed work.

## Before → after

| Capability | Before | After |
| --- | --- | --- |
| Job requisitions, candidates, interviews, offers | Not in primary app | Present with pipeline states and offer approval. |
| E-signature and exit interviews | Not in primary app | Present with signer audit fields and rehire eligibility. |
| Assets and asset assignments | Not in primary app | Present with tags, custodians and condition states. |
| Expense claims | Not in primary app | Present with receipt fields, approval and reimbursement states. |
| Courses, enrollments, certifications | Not in primary app | Present with mandatory flag, completion and expiry. |
| Surveys and responses | Not in primary app | Present with anonymous survey support and scoring. |
| Grievances and health & safety | Production controls existed as evidence workflows, not operational records | Present as operational case/incident records with escalation states. |
| Consent register and DSARs | Evidence-only workflows | Present as purpose-level consent and deadline-tracked DSAR records. |
| Compensation cycles/reviews | Payroll compensation existed, not review cycles | Present with budget and merit approvals. |
| Workforce plans | Not in primary app | Present with headcount/budget planning. |
| Analytics snapshots and scheduled reports | Dashboard metrics only | Present as persisted snapshots and report definitions. |
| API keys and webhooks | No scoped integration layer | Present with hashed keys, event subscriptions and delivery log. |
| Cross-module approval inbox | Fragmented approvals | Present as a single queue linked back to source records. |
| Windows desktop launcher | None; visible console | Present as hidden VBS/PowerShell launcher and desktop shortcuts. |

## Residual gaps (carried to roadmap)

### P1 — security and infrastructure hardening

- `peawork/sso.py` needs a security review; the current stub has a SQL
  injection risk. Do not enable SSO/SCIM until fixed and tested.
- MFA helpers exist but are not wired into the login flow.
- Billing is in-memory only; not suitable for a paid hosted deployment.
- Tenant feature flags are defined but not enforced at the service layer.
- High-availability components are in-process only.
- Several Prometheus counters are declared but not emitted from request paths.

### P1 — region payroll depth

- India: TDS, professional tax, ECR, Form 16, gratuity and final settlement.
- US: FICA, FUTA, SUTA and W-2.
- Multi-currency payroll and FX conversion.
- Loans/advances and off-cycle payroll runs.
- Golden-case test packs for each supported jurisdiction.

### P2 — deeper module workflows

- Webhook delivery is synchronous best-effort; move to a retry queue with
  exponential backoff and dead-letter handling.
- Scheduled reports are definitions only; add a worker and delivery adapters
  (email, S3, SFTP).
- Analytics snapshots are saved manually; add scheduled aggregation jobs.
- Interview scorecards are free text; add structured question sets per stage.
- Survey questions are JSON; add a questionnaire builder and response analytics.

### P3 — documentation drift in older files

- `docs/GAP_ANALYSIS_2026-11.md` references 17 migrations and head
  `e7a8b9c0d1e2`; the actual pre-revamp state was 18 migrations with head
  `f9c0d1e2f3a4`, now followed by `4557ffa1643a`.
- It also says notifications were never created and German A1–A6 were missing;
  both now exist. This document supersedes those specific claims.

## Risk notes

- The generic service deliberately exposes all declared fields through the API;
  field-level permission rules should be added before exposing sensitive
  fields such as grievance descriptions to broader roles.
- Self-service scoping resolves the linked employee by `user.employee_id` and
  falls back to `Employee.work_email == User.email`. Organisations that use
  different login and work email addresses must set `employee_id` explicitly.
- Approval task creation uses the employee's manager as assignee; if no manager
  exists the task is visible in the shared inbox for HR/admin action.
