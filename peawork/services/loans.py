"""Employee loans and salary advances with off-cycle payroll disbursements.

A loan or advance is an org-scoped, audited record tied to an employee.
Disbursement creates an off-cycle payroll run whose single employee payout is
the disbursed amount; repayments reduce the outstanding balance until it reaches
zero. The contracts stay org-scoped and audited like every payroll entity.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import (
    AuditAction,
    EmployeeLoanStatus,
    EmployeeLoanType,
    PayComponentType,
    PayrollFrequency,
    PayrollRunKind,
    PayrollStatus,
)
from ..models import Employee, EmployeeLoan, PayrollRun, User
from ..security import utcnow
from . import audit as audit_service
from . import fx as fx_service
from . import policy
from .errors import ConflictError, NotFoundError, ValidationError
from .payroll import get_compensation, next_payroll_number


def _as_date(value: Any, field: str = "date") -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD)") from exc


def _as_decimal(value: Any, field: str = "amount") -> Decimal:
    try:
        amount = Decimal(str(value))
    except Exception as exc:
        raise ValidationError(f"{field} must be a decimal number") from exc
    if not amount.is_finite() or amount < 0:
        raise ValidationError(f"{field} must be a non-negative decimal number")
    return amount


def _month_offset(value: date, months: int) -> date:
    total = value.year * 12 + value.month - 1 + months
    year, month = divmod(total, 12)
    day = min(value.day, calendar.monthrange(year, month + 1)[1])
    return date(year, month + 1, day)


def list_employee_loans(
    db: Session,
    org_id: UUID,
    employee_id: UUID | None = None,
) -> list[EmployeeLoan]:
    """Org-scoped loans, newest first."""
    stmt = select(EmployeeLoan).where(EmployeeLoan.org_id == org_id)
    if employee_id:
        stmt = stmt.where(EmployeeLoan.employee_id == employee_id)
    stmt = stmt.order_by(EmployeeLoan.created_at.desc())
    return list(db.scalars(stmt).all())


def get_employee_loan(db: Session, *, org_id: UUID, loan_id: UUID) -> EmployeeLoan:
    """Fetch one loan, asserting organisation scope."""
    loan = db.get(EmployeeLoan, loan_id)
    if loan is None or loan.org_id != org_id:
        raise NotFoundError("Employee loan not found")
    return loan


def create_employee_loan(
    db: Session, *, org_id: UUID, actor: User, employee_id: UUID, data: dict
) -> EmployeeLoan:
    """Create a draft loan or advance for an employee."""
    if isinstance(employee_id, str):
        try:
            employee_id = UUID(employee_id)
        except (ValueError, AttributeError) as exc:
            raise ValidationError("employee_id must be a valid UUID") from exc
    employee = db.get(Employee, employee_id)
    if not employee or employee.org_id != org_id:
        raise NotFoundError("Employee not found")
    if not policy.can_manage_employee(actor, employee):
        raise ValidationError("Not authorized to manage employee loans")

    loan_type_str = str(data.get("loan_type") or EmployeeLoanType.LOAN.value)
    try:
        loan_type = EmployeeLoanType(loan_type_str)
    except ValueError as exc:
        raise ValidationError("loan_type must be 'loan' or 'advance'") from exc

    status_str = str(data.get("status") or EmployeeLoanStatus.DRAFT.value)
    if status_str not in {EmployeeLoanStatus.DRAFT.value}:
        raise ValidationError("New loans may only be created as drafts")

    principal = _as_decimal(data.get("principal"), "principal")
    if principal <= 0:
        raise ValidationError("principal must be greater than zero")
    disbursed_amount = _as_decimal(data.get("disbursed_amount") or principal, "disbursed_amount")
    currency = fx_service.normalize_code(data.get("currency"), "currency")

    loan = EmployeeLoan(
        org_id=org_id,
        employee_id=employee_id,
        loan_type=loan_type,
        status=EmployeeLoanStatus.DRAFT,
        principal=principal,
        disbursed_amount=disbursed_amount,
        disbursed_at=_as_date(data.get("disbursed_at"), "disbursed_at")
        if data.get("disbursed_at")
        else None,
        outstanding_balance=Decimal("0"),
        currency=currency,
        monthly_repayment=_as_decimal(
            data.get("monthly_repayment"), "monthly_repayment"
        ) if data.get("monthly_repayment") is not None else None,
        next_repayment_due=_as_date(data.get("next_repayment_due"), "next_repayment_due")
        if data.get("next_repayment_due")
        else None,
        notes=data.get("notes"),
    )
    db.add(loan)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="employee_loan",
        entity_id=loan.id,
        details={
            "employee_id": str(employee_id),
            "loan_type": loan_type.value,
            "principal": float(principal),
            "currency": currency,
        },
        org_id=org_id,
    )
    return loan


def disburse_employee_loan(
    db: Session, *, org_id: UUID, actor: User, loan_id: UUID, data: dict | None = None
) -> EmployeeLoan:
    """Disburse a draft loan/advance and create an off-cycle payout run."""
    data = data or {}
    loan = get_employee_loan(db, org_id=org_id, loan_id=loan_id)
    if loan.status != EmployeeLoanStatus.DRAFT:
        raise ValidationError("Only draft loans may be disbursed")

    disbursed_amount = _as_decimal(
        data.get("disbursed_amount") or loan.disbursed_amount or loan.principal,
        "disbursed_amount",
    )
    currency = fx_service.normalize_code(
        data.get("currency") or loan.currency or "INR", "currency"
    )
    disbursement_date = _as_date(
        data.get("disbursed_at") or data.get("disbursement_date") or utcnow().date(),
        "disbursed_at",
    )

    loan.status = EmployeeLoanStatus.DISBURSED
    loan.disbursed_amount = disbursed_amount
    loan.currency = currency
    loan.disbursed_at = disbursement_date
    loan.outstanding_balance = disbursed_amount
    if loan.monthly_repayment is None:
        loan.monthly_repayment = disbursed_amount
    if loan.next_repayment_due is None:
        loan.next_repayment_due = _month_offset(disbursement_date, 1)
    db.add(loan)

    run_name = data.get("run_name") or next_payroll_number(db, org_id)
    run = PayrollRun(
        org_id=org_id,
        name=run_name,
        period_start=disbursement_date,
        period_end=disbursement_date,
        frequency=PayrollFrequency.MONTHLY,
        currency=currency,
        status=PayrollStatus.DRAFT,
        kind=PayrollRunKind.OFF_CYCLE,
        loan_id=loan.id,
        notes=data.get("notes")
        or f"{loan.loan_type} disbursement disbursed on {disbursement_date.isoformat()}",
    )
    db.add(run)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="employee_loan",
        entity_id=loan.id,
        details={
            "employee_id": str(loan.employee_id),
            "loan_type": loan.loan_type.value,
            "disbursed_amount": float(disbursed_amount),
            "currency": currency,
            "off_cycle_run_id": str(run.id),
        },
        org_id=org_id,
    )
    return loan


def repay_employee_loan(
    db: Session,
    *,
    org_id: UUID,
    actor: User,
    loan_id: UUID,
    data: dict | None = None,
) -> EmployeeLoan:
    """Record a repayment against a disbursed loan/advance."""
    data = data or {}
    loan = get_employee_loan(db, org_id=org_id, loan_id=loan_id)
    if loan.status not in {EmployeeLoanStatus.DISBURSED}:
        raise ValidationError("Only disbursed loans may be repaid")

    payment = _as_decimal(data.get("amount") or loan.monthly_repayment, "amount")
    if payment <= 0:
        raise ValidationError("Repayment must be greater than zero")
    repayment_date = _as_date(data.get("repayment_date") or utcnow().date(), "repayment_date")

    loan.outstanding_balance = max(Decimal("0"), loan.outstanding_balance - payment)
    if loan.outstanding_balance <= 0:
        loan.status = EmployeeLoanStatus.REPAID
        loan.next_repayment_due = None
    else:
        loan.next_repayment_due = _month_offset(repayment_date, 1)
    db.add(loan)

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="employee_loan",
        entity_id=loan.id,
        details={
            "employee_id": str(loan.employee_id),
            "loan_type": loan.loan_type.value,
            "payment": float(payment),
            "repayment_date": repayment_date.isoformat(),
            "outstanding_balance": float(loan.outstanding_balance),
        },
        org_id=org_id,
    )
    return loan


def loan_summary(loan: EmployeeLoan) -> dict[str, Any]:
    return {
        "id": str(loan.id),
        "employee_id": str(loan.employee_id),
        "loan_type": loan.loan_type.value,
        "status": loan.status.value,
        "principal": float(loan.principal),
        "disbursed_amount": float(loan.disbursed_amount),
        "outstanding_balance": float(loan.outstanding_balance),
        "currency": loan.currency,
        "monthly_repayment": float(loan.monthly_repayment) if loan.monthly_repayment else None,
        "disbursed_at": loan.disbursed_at.isoformat() if loan.disbursed_at else None,
        "next_repayment_due": loan.next_repayment_due.isoformat() if loan.next_repayment_due else None,
        "notes": loan.notes,
    }


__all__ = [
    "create_employee_loan",
    "disburse_employee_loan",
    "get_employee_loan",
    "list_employee_loans",
    "loan_summary",
    "repay_employee_loan",
]
