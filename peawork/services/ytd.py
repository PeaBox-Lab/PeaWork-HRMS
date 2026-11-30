"""Year-to-date earnings/tax ledger.

Materialized, org-scoped accumulators built from immutable payslips of
finalized/paid payroll runs. Annual filings (W-2, P60, 941/940, ...) and
statutory ceilings can read a single ledger row per employee / tax year /
currency instead of re-aggregating every payslip.

Design notes
------------
* Accrual happens once per payroll run, at ``finalize_payroll_run`` (payslips
  become an immutable snapshot then). The ``ytd_ledger_accruals`` marker makes
  accrual idempotent.
* ``tax_year`` is the calendar year of the run's ``period_end``; region packs
  may map fiscal years on top. The core stays region-agnostic.
* Currency-keyed: an employee paid in multiple currencies gets one row per
  currency. Amounts are NOT FX-converted into a single reporting currency;
  source-currency fidelity is preserved, matching payslip ``source_currency``.
* ``taxable_earnings`` / ``non_taxable_earnings`` split earnings using
  ``PayComponent.is_taxable``; statutory or off-cycle earning lines with no
  component are counted as taxable.
* ``employee_tax`` = employee-side TAX lines; ``employee_contributions`` =
  employee-side DEDUCTION lines; ``employer_contributions`` =
  EMPLOYER_CONTRIBUTION lines (not deducted from net pay).
* ``rebuild_org_ytd`` recomputes the ledger from scratch for an org (and
  optionally a single year), making the accumulators always verifiable against
  the payslip source of truth.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..domain import AuditAction, PayComponentType, PayrollStatus
from ..models import (
    PayComponent,
    PayrollRun,
    Payslip,
    PayslipLine,
    User,
    YtdLedgerAccrual,
    YtdLedgerEntry,
)
from ..payroll_engines import money
from . import audit as audit_service

ZERO = Decimal("0")

# Runs whose payslips are immutable and count toward YTD / annual filings.
COMMITTED_STATUSES = (PayrollStatus.FINALIZED, PayrollStatus.PAID)


def _d(value: Decimal | int | str | None) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value))


def _norm_ccy(code: str | None, default: str = "INR") -> str:
    return (code or default).strip().upper() or default


def _entry_for(
    db: Session,
    *,
    org_id: UUID,
    employee_id: UUID,
    tax_year: int,
    currency: str,
) -> YtdLedgerEntry:
    entry = db.scalar(
        select(YtdLedgerEntry).where(
            YtdLedgerEntry.org_id == org_id,
            YtdLedgerEntry.employee_id == employee_id,
            YtdLedgerEntry.tax_year == tax_year,
            YtdLedgerEntry.currency == currency,
        )
    )
    if entry is None:
        entry = YtdLedgerEntry(
            org_id=org_id,
            employee_id=employee_id,
            tax_year=tax_year,
            currency=currency,
            gross_earnings=ZERO,
            taxable_earnings=ZERO,
            non_taxable_earnings=ZERO,
            total_deductions=ZERO,
            employee_tax=ZERO,
            employee_contributions=ZERO,
            employer_contributions=ZERO,
            net_pay=ZERO,
            payslip_count=0,
        )
        db.add(entry)
    return entry


def _component_taxable(db: Session, component_id: UUID | None) -> bool:
    if component_id is None:
        return True
    component = db.get(PayComponent, component_id)
    if component is None:
        return True
    return bool(component.is_taxable)


def _payslip_breakdown(db: Session, payslip: Payslip) -> dict[str, Decimal]:
    """Split one payslip into YTD accumulator buckets."""
    employee_tax = ZERO
    employee_contributions = ZERO
    employer_contributions = ZERO
    taxable = ZERO
    non_taxable = ZERO
    lines = db.scalars(
        select(PayslipLine).where(PayslipLine.payslip_id == payslip.id)
    ).all()
    for line in lines:
        amount = _d(line.amount)
        ltype = line.component_type
        if ltype == PayComponentType.TAX:
            employee_tax += amount
        elif ltype == PayComponentType.DEDUCTION:
            employee_contributions += amount
        elif ltype == PayComponentType.EMPLOYER_CONTRIBUTION:
            employer_contributions += amount
        elif ltype == PayComponentType.EARNING:
            if _component_taxable(db, line.component_id):
                taxable += amount
            else:
                non_taxable += amount
    return {
        "employee_tax": employee_tax,
        "employee_contributions": employee_contributions,
        "employer_contributions": employer_contributions,
        "taxable_earnings": taxable,
        "non_taxable_earnings": non_taxable,
    }


def _accrue_payslip(db: Session, run: PayrollRun, payslip: Payslip, tax_year: int) -> None:
    currency = _norm_ccy(run.currency)
    entry = _entry_for(
        db,
        org_id=run.org_id,
        employee_id=payslip.employee_id,
        tax_year=tax_year,
        currency=currency,
    )
    breakdown = _payslip_breakdown(db, payslip)
    gross = _d(payslip.gross_pay)
    net = _d(payslip.net_pay)
    entry.gross_earnings = money(_d(entry.gross_earnings) + gross)
    entry.taxable_earnings = money(_d(entry.taxable_earnings) + breakdown["taxable_earnings"])
    entry.non_taxable_earnings = money(
        _d(entry.non_taxable_earnings) + breakdown["non_taxable_earnings"]
    )
    entry.total_deductions = money(_d(entry.total_deductions) + _d(payslip.total_deductions))
    entry.employee_tax = money(_d(entry.employee_tax) + breakdown["employee_tax"])
    entry.employee_contributions = money(
        _d(entry.employee_contributions) + breakdown["employee_contributions"]
    )
    entry.employer_contributions = money(
        _d(entry.employer_contributions) + breakdown["employer_contributions"]
    )
    entry.net_pay = money(_d(entry.net_pay) + net)
    entry.payslip_count = int(entry.payslip_count or 0) + 1
    db.add(entry)


def accrue_run(db: Session, org_id: UUID, run_id: UUID, actor: User | None = None) -> int:
    """Accrue one finalized/paid run's payslips into the YTD ledger.

    Idempotent: a run already recorded in ``ytd_ledger_accruals`` is skipped.
    Returns the number of payslips accrued this call.
    """
    run = db.get(PayrollRun, run_id)
    if run is None or run.org_id != org_id:
        return 0
    if run.status not in COMMITTED_STATUSES:
        return 0
    if db.get(YtdLedgerAccrual, run.id) is not None:
        return 0

    tax_year = run.period_end.year
    payslips = db.scalars(select(Payslip).where(Payslip.run_id == run.id)).all()
    for payslip in payslips:
        _accrue_payslip(db, run, payslip, tax_year)

    db.add(
        YtdLedgerAccrual(
            run_id=run.id,
            org_id=org_id,
            accrued_at=datetime.now(timezone.utc),
        )
    )
    db.flush()
    if actor is not None:
        audit_service.record(
            db,
            actor=actor,
            action=AuditAction.UPDATE,
            entity_type="ytd_ledger",
            entity_id=run.id,
            details={
                "run_name": run.name,
                "tax_year": tax_year,
                "payslips_accrued": len(payslips),
            },
            org_id=org_id,
        )
    return len(payslips)


def rebuild_org_ytd(
    db: Session, org_id: UUID, *, tax_year: int | None = None, actor: User | None = None
) -> dict:
    """Recompute YTD accumulators from payslips; returns accrual stats."""
    entry_delete = delete(YtdLedgerEntry).where(YtdLedgerEntry.org_id == org_id)
    if tax_year is not None:
        entry_delete = entry_delete.where(YtdLedgerEntry.tax_year == tax_year)
    db.execute(entry_delete)

    runs = db.scalars(
        select(PayrollRun)
        .where(
            PayrollRun.org_id == org_id,
            PayrollRun.status.in_(COMMITTED_STATUSES),
        )
        .order_by(PayrollRun.period_end, PayrollRun.created_at)
    ).all()

    replay_runs = [
        r for r in runs if tax_year is None or r.period_end.year == tax_year
    ]
    rebuildable_run_ids = {r.id for r in replay_runs}
    # Drop markers for runs we are about to replay; drop all org markers on full rebuild.
    markers = db.scalars(
        select(YtdLedgerAccrual).where(YtdLedgerAccrual.org_id == org_id)
    ).all()
    for marker in markers:
        if tax_year is None or marker.run_id in rebuildable_run_ids:
            db.delete(marker)
    db.flush()

    accrued_runs = 0
    accrued_payslips = 0
    for run in replay_runs:
        n = accrue_run(db, org_id, run.id, actor=None)
        if n or db.get(YtdLedgerAccrual, run.id) is not None:
            accrued_runs += 1
            accrued_payslips += n

    db.flush()
    if actor is not None:
        audit_service.record(
            db,
            actor=actor,
            action=AuditAction.UPDATE,
            entity_type="ytd_ledger",
            entity_id=org_id,
            details={
                "rebuild": True,
                "tax_year": tax_year,
                "accrued_runs": accrued_runs,
                "accrued_payslips": accrued_payslips,
            },
            org_id=org_id,
        )
    return {
        "accrued_runs": accrued_runs,
        "accrued_payslips": accrued_payslips,
        "tax_year": tax_year,
    }


def _entry_to_dict(entry: YtdLedgerEntry, employee_name: str | None = None) -> dict:
    return {
        "id": str(entry.id),
        "org_id": str(entry.org_id),
        "employee_id": str(entry.employee_id),
        "employee_name": employee_name,
        "tax_year": entry.tax_year,
        "currency": entry.currency,
        "gross_earnings": float(money(_d(entry.gross_earnings))),
        "taxable_earnings": float(money(_d(entry.taxable_earnings))),
        "non_taxable_earnings": float(money(_d(entry.non_taxable_earnings))),
        "total_deductions": float(money(_d(entry.total_deductions))),
        "employee_tax": float(money(_d(entry.employee_tax))),
        "employee_contributions": float(money(_d(entry.employee_contributions))),
        "employer_contributions": float(money(_d(entry.employer_contributions))),
        "net_pay": float(money(_d(entry.net_pay))),
        "payslip_count": int(entry.payslip_count or 0),
    }


def get_ytd(
    db: Session,
    *,
    org_id: UUID,
    employee_id: UUID,
    tax_year: int,
    currency: str | None = None,
) -> list[dict]:
    """YTD rows for one employee/year (one row per currency)."""
    stmt = select(YtdLedgerEntry).where(
        YtdLedgerEntry.org_id == org_id,
        YtdLedgerEntry.employee_id == employee_id,
        YtdLedgerEntry.tax_year == tax_year,
    )
    if currency:
        stmt = stmt.where(YtdLedgerEntry.currency == _norm_ccy(currency))
    stmt = stmt.order_by(YtdLedgerEntry.currency)
    return [_entry_to_dict(e) for e in db.scalars(stmt).all()]


def list_ytd(
    db: Session,
    *,
    org_id: UUID,
    tax_year: int | None = None,
    employee_id: UUID | None = None,
    currency: str | None = None,
) -> list[dict]:
    """Org-scoped YTD listing with optional filters."""
    stmt = select(YtdLedgerEntry).where(YtdLedgerEntry.org_id == org_id)
    if tax_year is not None:
        stmt = stmt.where(YtdLedgerEntry.tax_year == tax_year)
    if employee_id is not None:
        stmt = stmt.where(YtdLedgerEntry.employee_id == employee_id)
    if currency:
        stmt = stmt.where(YtdLedgerEntry.currency == _norm_ccy(currency))
    stmt = stmt.order_by(
        YtdLedgerEntry.tax_year.desc(), YtdLedgerEntry.employee_id, YtdLedgerEntry.currency
    )
    return [_entry_to_dict(e) for e in db.scalars(stmt).all()]


def ytd_summary(db: Session, *, org_id: UUID, tax_year: int | None = None) -> list[dict]:
    """Totals per tax year + currency across all employees."""
    stmt = select(YtdLedgerEntry).where(YtdLedgerEntry.org_id == org_id)
    if tax_year is not None:
        stmt = stmt.where(YtdLedgerEntry.tax_year == tax_year)
    rows = db.scalars(stmt).all()
    buckets: dict[tuple[int, str], dict] = {}
    for e in rows:
        key = (e.tax_year, e.currency)
        b = buckets.setdefault(
            key,
            {
                "tax_year": e.tax_year,
                "currency": e.currency,
                "employee_count": 0,
                "payslip_count": 0,
                "gross_earnings": ZERO,
                "taxable_earnings": ZERO,
                "non_taxable_earnings": ZERO,
                "total_deductions": ZERO,
                "employee_tax": ZERO,
                "employee_contributions": ZERO,
                "employer_contributions": ZERO,
                "net_pay": ZERO,
            },
        )
        b["employee_count"] += 1
        b["payslip_count"] += int(e.payslip_count or 0)
        for col in (
            "gross_earnings", "taxable_earnings", "non_taxable_earnings",
            "total_deductions", "employee_tax", "employee_contributions",
            "employer_contributions", "net_pay",
        ):
            b[col] += _d(getattr(e, col))
    out = []
    for b in sorted(buckets.values(), key=lambda x: (-x["tax_year"], x["currency"])):
        out.append(
            {
                **b,
                "gross_earnings": float(money(b["gross_earnings"])),
                "taxable_earnings": float(money(b["taxable_earnings"])),
                "non_taxable_earnings": float(money(b["non_taxable_earnings"])),
                "total_deductions": float(money(b["total_deductions"])),
                "employee_tax": float(money(b["employee_tax"])),
                "employee_contributions": float(money(b["employee_contributions"])),
                "employer_contributions": float(money(b["employer_contributions"])),
                "net_pay": float(money(b["net_pay"])),
            }
        )
    return out


def annual_totals_for_filing(
    db: Session, *, org_id: UUID, employee_id: UUID, tax_year: int, currency: str | None = None
) -> dict:
    """Compact annual-totals view feeding annual statutory filings."""
    rows = get_ytd(db, org_id=org_id, employee_id=employee_id, tax_year=tax_year, currency=currency)
    totals = {
        "employee_id": str(employee_id),
        "tax_year": tax_year,
        "currency": _norm_ccy(currency) if currency else None,
        "gross_earnings": 0.0,
        "taxable_earnings": 0.0,
        "non_taxable_earnings": 0.0,
        "total_deductions": 0.0,
        "employee_tax": 0.0,
        "employee_contributions": 0.0,
        "employer_contributions": 0.0,
        "net_pay": 0.0,
        "payslip_count": 0,
        "currencies": sorted({r["currency"] for r in rows}),
        "by_currency": rows,
    }
    for r in rows:
        for col in (
            "gross_earnings", "taxable_earnings", "non_taxable_earnings",
            "total_deductions", "employee_tax", "employee_contributions",
            "employer_contributions", "net_pay",
        ):
            totals[col] = round(totals[col] + r[col], 2)
        totals["payslip_count"] += r["payslip_count"]
    return totals


__all__ = [
    "COMMITTED_STATUSES",
    "accrue_run",
    "annual_totals_for_filing",
    "get_ytd",
    "list_ytd",
    "rebuild_org_ytd",
    "ytd_summary",
]
