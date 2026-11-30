# HRMS/HRIS/HCMS market requirements for SMBs — 2026

## Sources

1. ERP Flow Labs, *HR Software Features Checklist* —
   <https://erpflowlabs.com/hr-software/hr-software-features-checklist/>
2. Nialabs, *HRMS Software Features: 15 Must-Have Modules for Indian Businesses
   in 2026* —
   <https://nialabs.in/blog/hrms-software-features-15-must-have-modules-for-indian-businesses-2026>

These were used as checklists, not as a prescription to copy region-specific
statutory logic into the core.

## Decision: region-agnostic core

The core stores configurable organisation rules (currency, timezone, country,
statuses, workflow roles, consent purposes and webhook subscriptions). Region
packs for India, the US and the EU should supply statutory rules, form layouts
and filing adapters on top of the core.

## Must-have module set

| # | Market capability | PeaWork coverage after revamp |
| --- | --- | --- |
| 1 | Core HRIS / employee master | Existing v2 employees, departments, positions, assignments, documents. |
| 2 | Recruitment / ATS | `requisitions`, `candidates`, `interviews`, `offers`. |
| 3 | Onboarding & lifecycle | Existing onboarding plus `e_signatures`, `exit_interviews`. |
| 4 | Time & attendance | Existing v2 time, shifts, schedules and attendance. |
| 5 | Leave & absence | Existing v2 leave types, balances, requests and approvals. |
| 6 | Payroll & compliance | Existing UK/DE engines; region packs still required (see roadmap). |
| 7 | Employee self-service | Existing ESS plus self-service flags on expenses, learning, surveys, grievances, H&S, consent and DSAR modules. |
| 8 | Manager self-service | Approval inbox, team scoping, requisition/compensation/workforce modules. |
| 9 | Performance | Existing v2 performance workflows. |
| 10 | Learning & development | `courses`, `learning_enrollments`, `certifications`. |
| 11 | Engagement | `surveys`, `survey_responses`. |
| 12 | Employee relations / safety | `grievance_cases`, `health_safety_incidents`. |
| 13 | Privacy & DPDP/GDPR readiness | `consent_records`, `dsar_requests`, audit trail. |
| 14 | Assets & expenses | `assets`, `asset_assignments`, `expense_claims`. |
| 15 | Analytics & integrations | `analytics_snapshots`, `scheduled_reports`, `api_keys`, `webhook_endpoints`, `webhook_deliveries`, `approval_tasks`. |

Additional market expectations already present: compensation cycles/reviews,
workforce planning, bulk import, Excel reporting, audit logging, RBAC and
self-hosting.

## Functional expectations by buyer persona

- **Owner / HR lead:** one place to see every module, headcount, approvals and
  compliance deadlines.
- **Manager:** approve requests, raise requisitions, recommend compensation,
  view team-only records.
- **Employee:** submit expenses, enrol in learning, answer surveys, report
  incidents/grievances, manage consent and DSARs, sign documents.
- **Payroll/admin:** configure rules, export payroll-ready data, control API
  keys and webhooks.
- **Auditor:** read-only visibility with a complete audit trail.

## Non-functional expectations

- Data residency and self-hosting (already supported).
- Tenant isolation by `org_id` on every expansion record.
- Audit evidence for creates, updates, deletes and status changes.
- Least-privilege RBAC and self-service scoping.
- No plaintext credential storage; API keys are hashed and shown once.
- Extensible region packs instead of hard-coded country logic.
- Simple desktop startup for Windows SMB administrators with no visible console.

## What "breadth-first" means here

Every module above has a real table, org scoping, validation, status workflow,
API, server-rendered UI and tests. Depth items such as statutory form generation,
bank-file formats and jurisdiction-specific tax calculations are intentionally
deferred to region packs, where they can be tested against golden cases.
