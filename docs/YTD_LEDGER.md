# YTD earnings/tax ledger

A materialized, organisation-scoped **year-to-date ledger** built from immutable
payslips of finalized/paid payroll runs. Annual filings (W-2, P60, 941/940, …)
and reporting read one accumulated row per employee / tax year / currency
instead of re-aggregating every payslip.

## Model

`ytd_ledger_entries` (one row per `org_id`, `employee_id`, `tax_year`, `currency`):

| Column | Meaning |
|---|---|
| `gross_earnings` | sum of payslip gross pay |
| `taxable_earnings` | earnings excluding components flagged `is_taxable=false` |
| `non_taxable_earnings` | earnings on non-taxable components |
| `total_deductions` | employee-side deductions (tax + contributions + other) |
| `employee_tax` | employee-side **tax** lines (`PayComponentType.TAX`) |
| `employee_contributions` | employee-side **non-tax** deduction lines (`PayComponentType.DEDUCTION`) |
| `employer_contributions` | `EMPLOYER_CONTRIBUTION` lines (not deducted from net pay) |
| `net_pay` | sum of payslip net pay |
| `payslip_count` | number of accrued payslips |

`ytd_ledger_accruals` records which payroll runs have already been accrued,
making accrual idempotent. Currency-keyed: a multi-currency employee gets one
row per currency; amounts are **not** FX-converted into a single reporting
currency, preserving source-currency fidelity.

`tax_year` is the calendar year of the run's `period_end`. Region packs may map
fiscal years on top; the core stays region-agnostic.

## Accrual

Accrual happens once per run at `finalize_payroll_run` (payslips become an
immutable snapshot then). `mark_paid_payroll_run` does not re-accrue. Off-cycle
loan-disbursement runs accrue their payout line like any other payslip. Only
`finalized`/`paid` runs are committed; `draft`/`processing`/`review`/`approved`
payslips are not counted yet.

## Rebuild

`POST /api/v1/ytd/rebuild` (admin/payroll) recomputes accumulators from payslip
source of truth, optionally `{"tax_year": 2026}`. Always safe; clears and
re-accrues. Also `peawork.services.ytd.rebuild_org_ytd(...)`.

## API (read roles: admin, hr, payroll, auditor)

- `GET /api/v1/ytd?tax_year=&employee_id=&currency=`
- `GET /api/v1/ytd/summary?tax_year=` — per year/currency totals across employees
- `GET /api/v1/ytd/{employee_id}?tax_year=&currency=`
- `GET /api/v1/ytd/{employee_id}/annual-totals?tax_year=&currency=` — compact
  annual-totals view for statutory filings (`peawork.services.ytd.annual_totals_for_filing`)
- `POST /api/v1/ytd/rebuild`

All reads/writes are organisation-scoped; mutations are audited.
