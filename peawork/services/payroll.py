from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import (
    BankAccount,
    BenefitDependent,
    BenefitPlan,
    Compensation,
    CompensationComponent,
    Employee,
    EmployeeBenefit,
    EmployeeLoan,
    LegalEntity,
    Organization,
    PayComponent,
    PayrollRun,
    Payslip,
    PayslipLine,
    StatutoryRuleVersion,
    User,
)

from ..security import utcnow
from ..domain import (
    AuditAction,
    BenefitCoverageTier,
    BenefitType,
    DependentRelationship,
    EmployeeLoanStatus,
    EmployeeLoanType,
    PayComponentType,
    PayrollFrequency,
    PayrollRunKind,
    PayrollStatus,
    StatutoryRuleType,
)
from ..localization import get_country_profile, normalize_country
from ..payroll_engines import (
    STATUTORY_LABELS,
    PayrollResult,
    StatutoryRule,
    compute_country_payroll,
    money,
)
from . import audit as audit_service
from . import fx as fx_service
from . import policy
from .errors import ConflictError, NotFoundError, ValidationError

logger = logging.getLogger(__name__)


def _as_uuid(value) -> UUID:
    """Convert a string UUID to UUID object if needed."""
    if isinstance(value, str):
        return UUID(value)
    return value


def _as_date(value):
    """Convert an ISO date string to a date object if needed."""
    if isinstance(value, str):
        from datetime import date as _date
        return _date.fromisoformat(value)
    return value


def compute_statutory_item(rule_type: StatutoryRuleType, wages: Decimal, rates: dict) -> dict | None:
    """Pure calculation for one statutory rule.

    Returns a dict with employee/employer amounts, or None when the rule
    evaluates to a zero contribution.

    ``wage_ceiling`` semantics depend on ``ceiling_mode``:
    - ``"cap"`` (default, e.g. PF): contribution is computed on
      min(wages, ceiling).
    - ``"cutoff"`` (e.g. ESI): the rule does not apply at all above the ceiling.
    """
    if wages is None or wages <= 0:
        return None
    rates = rates or {}
    ceiling_raw = rates.get("wage_ceiling")
    ceiling = Decimal(str(ceiling_raw)) if ceiling_raw not in (None, "", 0) else Decimal("0")
    if ceiling > 0 and rates.get("ceiling_mode") == "cutoff" and wages > ceiling:
        return None
    base = min(wages, ceiling) if ceiling > 0 else wages

    flat_raw = rates.get("flat_amount")
    flat = Decimal(str(flat_raw)) if flat_raw not in (None, "", 0) else Decimal("0")
    emp_rate = Decimal(str(rates.get("employee_rate", 0) or 0))
    er_rate = Decimal(str(rates.get("employer_rate", 0) or 0))

    if flat > 0:
        employee_amount = flat.quantize(Decimal("0.01"))
        employer_amount = Decimal("0.00")
    else:
        employee_amount = (base * emp_rate / Decimal("100")).quantize(Decimal("0.01"))
        employer_amount = (base * er_rate / Decimal("100")).quantize(Decimal("0.01"))

    if employee_amount == 0 and employer_amount == 0:
        return None

    line_type = PayComponentType.TAX if rule_type == StatutoryRuleType.TDS else PayComponentType.DEDUCTION
    return {
        "rule_type": rule_type.value,
        "name": str(rates.get("label") or STATUTORY_LABELS[rule_type]),
        "line_type": line_type,
        "employee_amount": employee_amount,
        "employer_amount": employer_amount,
        "base": base,
    }


def statutory_items_for(db: Session, org_id: UUID, wages: Decimal) -> list[dict]:
    """Legacy helper: compute statutory items for the organisation's country."""
    org_country = db.scalar(
        select(Organization.country_code).where(Organization.id == org_id)
    )
    country = normalize_country(org_country or "IN")
    items, _ = country_statutory_items(db, org_id, country=country, gross=wages, as_of=None)
    return items


def resolve_employee_country(
    db: Session, org_id: UUID, employee: Employee | None
) -> str:
    """Country payroll engine selection: legal entity, employee, organisation."""
    if employee is not None:
        if employee.legal_entity_id:
            entity = db.get(LegalEntity, employee.legal_entity_id)
            if entity is not None and entity.country_code:
                return normalize_country(entity.country_code)
        if employee.country_code:
            return normalize_country(employee.country_code)
    org_country = db.scalar(
        select(Organization.country_code).where(Organization.id == org_id)
    )
    return normalize_country(org_country or "IN")


def active_statutory_rules(
    db: Session, org_id: UUID, country_code: str, as_of: date | None = None
) -> list[StatutoryRuleVersion]:
    """Latest effective rule per rule type for a country on ``as_of``."""
    on = as_of or utcnow().date()
    rows = db.scalars(
        select(StatutoryRuleVersion)
        .where(
            StatutoryRuleVersion.org_id == org_id,
            StatutoryRuleVersion.active.is_(True),
            StatutoryRuleVersion.country_code == country_code,
            StatutoryRuleVersion.effective_from <= on,
            or_(
                StatutoryRuleVersion.effective_to.is_(None),
                StatutoryRuleVersion.effective_to >= on,
            ),
        )
        .order_by(
            StatutoryRuleVersion.rule_type, StatutoryRuleVersion.effective_from.desc()
        )
    ).all()
    latest: dict[str, StatutoryRuleVersion] = {}
    for row in rows:
        key = row.rule_type.value if hasattr(row.rule_type, "value") else str(row.rule_type)
        latest.setdefault(key, row)
    return list(latest.values())


def country_statutory_items(
    db: Session,
    org_id: UUID,
    *,
    country: str,
    gross: Decimal,
    as_of: date | None,
    pay_frequency: str = "monthly",
    currency: str = "INR",
    tax_regime: str | None = None,
) -> tuple[list[dict], "PayrollResult"]:
    """Run the country payroll engine and return legacy-shaped items."""
    rules = [
        StatutoryRule(
            rule_type=row.rule_type.value if hasattr(row.rule_type, "value") else str(row.rule_type),
            country_code=row.country_code,
            rates=row.rates or {},
            effective_from=row.effective_from,
            effective_to=row.effective_to,
            state_code=row.state_code,
        )
        for row in active_statutory_rules(db, org_id, country, as_of)
    ]
    result = compute_country_payroll(
        country_code=country,
        gross=gross,
        currency=currency,
        pay_frequency=pay_frequency,
        as_of=as_of or utcnow().date(),
        rules=rules,
        tax_regime=tax_regime,
    )
    for warning in result.warnings:
        logger.warning("payroll engine %s: %s", result.engine, warning)
    items = [
        {
            "rule_type": line.code,
            "name": line.name,
            "line_type": (
                PayComponentType.TAX if line.category == "tax" else PayComponentType.DEDUCTION
            ),
            "employee_amount": money(line.employee_amount),
            "employer_amount": money(line.employer_amount),
            "base": line.base,
        }
        for line in result.lines
    ]
    return items, result


def filing_submission_for_country(
    db: Session,
    *,
    org_id: UUID,
    country: str,
    gross: Decimal,
    period_end: date,
    employee_id: str | None = None,
    currency: str = "EUR",
    pay_frequency: str = "monthly",
    doc_type: str | None = None,
) -> dict:
    """Build the legal filing for a country/period and return a submission view.

    The payload is a *review* view: ``url`` is the target API endpoint for
    countries that offer an automated submission (HMRC), ``method`` is ``PDF``
    for employee-facing documents. Live submission is not performed here.
    """
    from ..localization import get_country_profile
    from ..payroll_engines import filings_for, get_payroll_engine, submission_for_filing

    profile = get_country_profile(country)
    if profile is None:
        raise ValidationError(f"Unsupported country code: {country}")

    if not currency:
        currency = profile.currency
    rules = active_statutory_rules(db, org_id, profile.code, period_end)
    result, filings = filings_for(
        country_code=profile.code,
        gross=gross,
        as_of=period_end,
        rules=rules,
        currency=currency,
        pay_frequency=pay_frequency,
        employee_id=employee_id,
    )
    if doc_type:
        filings = [filing for filing in filings if filing.doc_type == doc_type]
    if not filings:
        raise ValidationError("No filing generated for this period")

    filing = filings[0]
    submission = submission_for_filing(get_payroll_engine(profile.code), filing)
    return {
        "country_code": filing.country_code,
        "doc_type": filing.doc_type,
        "engine": result.engine,
        "method": submission.method,
        "url": submission.url,
        "body": dict(submission.body),
        "notes": submission.notes,
    }


def next_payroll_number(db: Session, org_id: UUID) -> str:
    """Generate a payroll run name, e.g., PAY-2024-09-001."""
    now = utcnow()
    month = now.strftime("%m")
    year = now.strftime("%Y")
    prefix = f"PAY-{year}-{month}-"
    max_num = 0
    for rec in db.scalars(
        select(PayrollRun.name).where(
            PayrollRun.org_id == org_id, PayrollRun.name.like(f"{prefix}%")
        )
    ).all():
        tail = rec.split("-")[-1]
        if tail.isdigit():
            max_num = max(max_num, int(tail))
    return f"{prefix}{max_num + 1:03d}"


def create_pay_component(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> PayComponent:
    """Create a new pay component (e.g., Basic, HRA, PF)."""
    if actor.role.value not in {"admin", "super_admin", "hr", "payroll"}:
        raise ValidationError("Only HR/payroll roles may create pay components")

    # Check duplicate code within org
    if db.scalar(
        select(PayComponent.id).where(
            PayComponent.org_id == org_id, PayComponent.code == data["code"]
        )
    ):
        raise ConflictError(f"Pay component code {data['code']} already exists")

    pay_component = PayComponent(
        org_id=org_id,
        name=data["name"].strip(),
        code=data["code"].strip().upper(),
        component_type=data["component_type"],
        is_taxable=data.get("is_taxable", True),
        is_statutory=data.get("is_statutory", False),
        default_amount=data.get("default_amount", Decimal("0")),
        active=data.get("active", True),
    )
    db.add(pay_component)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="pay_component",
        entity_id=pay_component.id,
        details=data,
        org_id=org_id,
    )
    return pay_component


def list_pay_components(db: Session, org_id: UUID) -> list[PayComponent]:
    """List all pay components for an org."""
    return list(
        db.scalars(
            select(PayComponent).where(PayComponent.org_id == org_id).order_by(
                PayComponent.name
            )
        ).all()
    )


def get_compensation(
    db: Session, *, org_id: UUID, employee_id: UUID
) -> Compensation | None:
    """Get current compensation for an employee."""
    return db.scalar(
        select(Compensation)
        .where(Compensation.org_id == org_id, Compensation.employee_id == employee_id)
    )


def create_or_update_compensation(
    db: Session, *, org_id: UUID, actor: User, employee_id: UUID, data: dict
) -> Compensation:
    """Create or update compensation for an employee."""
    employee = db.get(Employee, employee_id)
    if not employee or employee.org_id != org_id:
        raise NotFoundError("Employee not found")

    if not policy.can_manage_employee(actor, employee):
        raise ValidationError("Not authorized to manage compensation")

    comp = get_compensation(db, org_id=org_id, employee_id=employee_id)
    if comp:
        # Update existing
        for field in [
            "base_salary", "currency", "payroll_frequency", "tax_regime",
            "pay_scale", "grade", "effective_to", "notes",
        ]:
            if field in data:
                setattr(comp, field, data[field])
        if "effective_to" not in data:
            comp.effective_to = utcnow().date()
        db.add(comp)
        db.flush()

        audit_service.record(
            db,
            actor=actor,
            action=AuditAction.UPDATE,
            entity_type="compensation",
            entity_id=comp.id,
            details=data,
            org_id=org_id,
        )
    else:
        # Create new
        comp = Compensation(
            org_id=org_id,
            employee_id=employee_id,
            base_salary=data["base_salary"],
            currency=data.get("currency", "INR"),
            payroll_frequency=data.get("payroll_frequency", PayrollFrequency.MONTHLY),
            tax_regime=data.get("tax_regime", "india_new"),
            pay_scale=data.get("pay_scale"),
            grade=data.get("grade"),
            effective_from=_as_date(data["effective_from"]),
            effective_to=_as_date(data.get("effective_to")) if data.get("effective_to") else None,
            notes=data.get("notes"),
        )
        db.add(comp)
        db.flush()

        audit_service.record(
            db,
            actor=actor,
            action=AuditAction.CREATE,
            entity_type="compensation",
            entity_id=comp.id,
            details=data,
            org_id=org_id,
        )

    # Create compensation component lines
    if "components" in data:
        for comp_data in data["components"]:
            comp_line = CompensationComponent(
                compensation_id=comp.id,
                component_id=_as_uuid(comp_data["component_id"]),
                amount=comp_data["amount"],
                effective_from=_as_date(comp_data.get("effective_from", utcnow().date())),
            )
            db.add(comp_line)

    return comp


def create_payroll_run(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> PayrollRun:
    """Create a new payroll run."""
    if actor.role.value not in {"admin", "super_admin", "hr", "payroll"}:
        raise ValidationError("Only HR/payroll roles may create payroll runs")

    # Check for existing run in period
    period_start = _as_date(data["period_start"])
    period_end = _as_date(data["period_end"])
    stmt = select(PayrollRun.id).where(
        PayrollRun.org_id == org_id,
        PayrollRun.period_start == period_start,
        PayrollRun.period_end == period_end,
    )
    if db.scalar(stmt):
        raise ConflictError("A payroll run already exists for this period")

    run_name = data.get("name") or next_payroll_number(db, org_id)
    run_currency = fx_service.normalize_code(data.get("currency") or "INR", "currency")
    # Off-cycle runs are created by the loan disbursement flow; regular runs keep
    # the one-run-per-period uniqueness check.
    try:
        run_kind = PayrollRunKind(data.get("kind") or PayrollRunKind.REGULAR.value)
    except ValueError as exc:
        raise ValidationError("kind must be 'regular' or 'off_cycle'") from exc
    run_loan_id = data.get("loan_id")

    period_start = _as_date(data["period_start"])
    period_end = _as_date(data["period_end"])
    stmt = select(PayrollRun.id).where(
        PayrollRun.org_id == org_id,
        PayrollRun.period_start == period_start,
        PayrollRun.period_end == period_end,
    )
    if run_kind != PayrollRunKind.OFF_CYCLE:
        if db.scalar(stmt):
            raise ConflictError("A payroll run already exists for this period")
    if run_loan_id is not None and run_kind == PayrollRunKind.OFF_CYCLE:
        if db.scalar(stmt.where(PayrollRun.loan_id == UUID(run_loan_id))):
            raise ConflictError(f"A payroll run already exists for loan {run_loan_id}")

    run = PayrollRun(
        org_id=org_id,
        name=run_name,
        period_start=period_start,
        period_end=period_end,
        pay_date=_as_date(data.get("pay_date")) if data.get("pay_date") else None,
        frequency=data.get("frequency", PayrollFrequency.MONTHLY),
        currency=run_currency,
        status=PayrollStatus.DRAFT,
        kind=run_kind,
        loan_id=run_loan_id,
        notes=data.get("notes"),
    )
    db.add(run)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="payroll_run",
        entity_id=run.id,
        details=data,
        org_id=org_id,
    )
    return run


def list_payroll_runs(db: Session, org_id: UUID) -> list[PayrollRun]:
    """List payroll runs for an org."""
    return list(
        db.scalars(
            select(PayrollRun).where(PayrollRun.org_id == org_id).order_by(
                PayrollRun.period_start.desc()
            )
        ).all()
    )


def _prorate_factor(
    employee: Employee | None,
    period_start: date | None,
    period_end: date | None,
) -> Decimal:
    """Fraction of a payroll period the employee covered.

    Joiners mid-period earn/pay only the covered days; the factor is ``1``
    when the period is fully covered, no employee/period is known, or the
    employee started before the period began.
    """
    if (
        employee is None
        or not employee.date_of_joining
        or not period_start
        or not period_end
    ):
        return Decimal("1")
    if employee.date_of_joining <= period_start:
        return Decimal("1")
    span = (period_end - period_start).days
    if span <= 0:
        return Decimal("1")
    elapsed = (period_end - employee.date_of_joining).days
    factor = Decimal(elapsed) / Decimal(span) if elapsed > 0 else Decimal("0")
    return max(Decimal("0"), min(Decimal("1"), factor))


def _compute_employee_payslip(
    db: Session,
    org_id: UUID,
    employee_id: UUID,
    as_of: date | None = None,
    period_start: date | None = None,
    target_currency: str | None = None,
) -> tuple[Decimal, Decimal, list[dict], fx_service.RateQuote | None]:
    """Compute gross, deductions and line dicts for one employee (no persistence).

    Amounts are first calculated in the employee's compensation currency, then
    converted into ``target_currency`` using the organisation's effective FX
    rate when one is supplied.
    """
    comp = get_compensation(db, org_id=org_id, employee_id=employee_id)
    if not comp:
        return Decimal("0"), Decimal("0"), [], None

    gross = Decimal("0")
    total_deductions = Decimal("0")
    lines: list[dict] = []

    comp_components = db.scalars(
        select(CompensationComponent).where(CompensationComponent.compensation_id == comp.id)
    ).all()
    for cc in comp_components:
        component = db.get(PayComponent, cc.component_id)
        if not component or not component.active:
            continue
        lines.append({
            "component_id": component.id,
            "component_name": component.name,
            "component_type": component.component_type,
            "amount": cc.amount,
        })
        if component.component_type == PayComponentType.EARNING:
            gross += cc.amount
        else:
            total_deductions += cc.amount

    # Statutory lines from the country engine selected for this employee.
    employee = db.get(Employee, employee_id)
    factor = _prorate_factor(employee, period_start, as_of)
    if factor != Decimal("1"):
        gross = (gross * factor).quantize(Decimal("0.01"))
    country = resolve_employee_country(db, org_id, employee)
    items, _result = country_statutory_items(
        db,
        org_id,
        country=country,
        gross=gross,
        as_of=as_of,
        pay_frequency=str(comp.payroll_frequency),
        currency=comp.currency,
        tax_regime=str(comp.tax_regime),
    )
    for item in items:
        lines.append({
            "component_id": None,
            "component_name": item["name"],
            "component_type": item["line_type"],
            "amount": item["employee_amount"],
        })
        total_deductions += item["employee_amount"]
        if item["employer_amount"] > 0:
            lines.append({
                "component_id": None,
                "component_name": f"{item['name']} (employer)",
                "component_type": PayComponentType.EMPLOYER_CONTRIBUTION,
                "amount": item["employer_amount"],
            })

    # Employee benefit premiums (health insurance, life cover, etc.).
    for item in benefit_deduction_items_for(db, org_id, employee_id, as_of):
        employee_amount = item["employee_amount"]
        employer_amount = item["employer_amount"]
        if factor != Decimal("1"):
            employee_amount = (employee_amount * factor).quantize(Decimal("0.01"))
            employer_amount = (employer_amount * factor).quantize(Decimal("0.01"))
        if employee_amount > 0:
            lines.append({
                "component_id": None,
                "component_name": item["name"],
                "component_type": item["line_type"],
                "amount": employee_amount,
            })
            total_deductions += employee_amount
        if employer_amount > 0:
            lines.append({
                "component_id": None,
                "component_name": f"{item['name']} (employer)",
                "component_type": PayComponentType.EMPLOYER_CONTRIBUTION,
                "amount": employer_amount,
            })

    fx_quote: fx_service.RateQuote | None = None
    if target_currency:
        source = fx_service.normalize_code(comp.currency or "INR")
        fx_quote = fx_service.resolve_rate(
            db,
            org_id,
            source,
            fx_service.normalize_code(target_currency),
            as_of or utcnow().date(),
        )
        if fx_quote.source != "identity":
            lines = [
                {**line, "amount": money(line["amount"] * fx_quote.rate)}
                for line in lines
            ]
            gross = money(gross * fx_quote.rate)
            total_deductions = money(total_deductions * fx_quote.rate)

    return gross, total_deductions, lines, fx_quote


def generate_payslips(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> list[Payslip]:
    """Generate payslips for a payroll run (process payroll)."""
    run = db.get(PayrollRun, run_id)
    if not run or run.org_id != org_id:
        raise NotFoundError("Payroll run not found")
    if run.frozen:
        raise ValidationError("Payroll run is frozen; unfreeze before processing")
    if run.status != PayrollStatus.DRAFT:
        raise ValidationError("Only draft payroll runs may be processed")

    # Determine employees to process: regular runs iterate all employees; off-cycle runs are tied to a loan
    employees_to_process: list[tuple[UUID, EmployeeLoan | None]] = []
    if run.kind == PayrollRunKind.OFF_CYCLE:
        loan = None
        if run.loan_id:
            loan = db.get(EmployeeLoan, run.loan_id)
            if loan is None or loan.org_id != org_id:
                raise ValidationError("Loan not found for this organisation")
            employees_to_process.append((loan.employee_id, loan))
    else:
        employee_ids = db.scalars(
            select(Employee.id).where(Employee.org_id == org_id)
        ).all()
        for eid in employee_ids:
            employees_to_process.append((eid, None))

    payslips: list[Payslip] = []
    for employee_id, loan in employees_to_process:
        if loan is not None:
            # Off-cycle run with linked loan: payout is the disbursed amount
            gross = Decimal(str(loan.disbursed_amount))
            total_deductions = Decimal("0")
            lines = [
                {
                    "component_id": None,
                    "component_name": f"{loan.loan_type.value.title()} disbursement",
                    "component_type": PayComponentType.EARNING,
                    "amount": gross,
                }
            ]
            # Resolve FX rate from loan's currency to run's currency
            source = fx_service.normalize_code(loan.currency or "INR")
            fx_quote = fx_service.resolve_rate(
                db, org_id, source, fx_service.normalize_code(run.currency), run.period_end
            )
            if fx_quote.source != "identity":
                lines = [
                    {**line, "amount": money(line["amount"] * fx_quote.rate)} for line in lines
                ]
                gross = money(gross * fx_quote.rate)
            source_currency = fx_quote.base
            fx_rate = fx_quote.rate if fx_quote and fx_quote.source != "identity" else None
        else:
            gross, total_deductions, line_dicts, fx_quote = _compute_employee_payslip(
                db,
                org_id,
                employee_id,
                as_of=run.period_end,
                period_start=run.period_start,
                target_currency=run.currency,
            )
            lines = line_dicts
            source_currency = fx_quote.base if fx_quote else "INR"
            fx_rate = fx_quote.rate if fx_quote and fx_quote.source != "identity" else None

        payslip = Payslip(
            org_id=org_id,
            run_id=run_id,
            employee_id=employee_id,
            gross_pay=gross,
            total_deductions=total_deductions,
            net_pay=gross - total_deductions,
            source_currency=source_currency,
            fx_rate=fx_rate,
            bank_account_last4=None,
            paid_at=None,
        )
        db.add(payslip)
        db.flush()

        for line_dict in lines:
            line = PayslipLine(
                payslip_id=payslip.id,
                component_id=line_dict["component_id"],
                component_name=line_dict["component_name"],
                component_type=line_dict["component_type"],
                amount=line_dict["amount"],
                quantity=None,
                unit=None,
            )
            db.add(line)
        payslips.append(payslip)

    # Update run status to processing
    run.status = PayrollStatus.PROCESSING
    run.total_gross = sum((p.gross_pay for p in payslips), Decimal("0"))
    run.total_net = sum((p.net_pay for p in payslips), Decimal("0"))
    db.add(run)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="payslip_batch",
        entity_id=run.id,
        details={"processed_count": len(payslips), "run_id": str(run.id)},
        org_id=org_id,
    )
    return payslips


def preview_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> dict:
    """Preview payslip figures for a run without persisting anything."""
    run = db.get(PayrollRun, run_id)
    if not run or run.org_id != org_id:
        raise NotFoundError("Payroll run not found")

    # Determine employees to process: regular runs iterate all employees; off-cycle runs are tied to a loan
    employees_to_process: list[tuple[UUID, EmployeeLoan | None]] = []
    if run.kind == PayrollRunKind.OFF_CYCLE:
        loan = None
        if run.loan_id:
            loan = db.get(EmployeeLoan, run.loan_id)
            if loan is None or loan.org_id != org_id:
                raise ValidationError("Loan not found for this organisation")
            employees_to_process.append((loan.employee_id, loan))
    else:
        employee_ids = db.scalars(
            select(Employee.id).where(Employee.org_id == org_id)
        ).all()
        for eid in employee_ids:
            employees_to_process.append((eid, None))

    employees: list[dict] = []
    total_gross = Decimal("0")
    total_deductions = Decimal("0")
    for employee_id, loan in employees_to_process:
        if loan is not None:
            gross = Decimal(str(loan.disbursed_amount))
            deductions = Decimal("0")
            lines = []
            source_currency = fx_service.normalize_code(loan.currency or "INR")
            fx_quote = fx_service.resolve_rate(
                db, org_id, source_currency, fx_service.normalize_code(run.currency), run.period_end
            )
            fx_rate = fx_quote.rate if fx_quote and fx_quote.source != "identity" else None
            fx_path = list(fx_quote.path) if fx_quote and fx_quote.source != "identity" else None
        else:
            gross, deductions, line_dicts, fx_quote = _compute_employee_payslip(
                db,
                org_id,
                employee_id,
                as_of=run.period_end,
                period_start=run.period_start,
                target_currency=run.currency,
            )
            source_currency = fx_quote.base if fx_quote else "INR"
            fx_rate = fx_quote.rate if fx_quote and fx_quote.source != "identity" else None
            fx_path = list(fx_quote.path) if fx_quote and fx_quote.source != "identity" else None
            lines = line_dicts
        if not lines:
            continue
        total_gross += gross
        total_deductions += deductions
        employees.append({
            "employee_id": str(employee_id),
            "source_currency": fx_quote.base if fx_quote else "INR",
            "fx_rate": float(fx_quote.rate) if fx_quote and fx_quote.source != "identity" else None,
            "fx_path": list(fx_quote.path) if fx_quote and fx_quote.source != "identity" else None,
            "gross_pay": float(gross),
            "total_deductions": float(deductions),
            "net_pay": float(gross - deductions),
        })

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.VIEW,
        entity_type="payroll_run_preview",
        entity_id=run.id,
        details={"employee_count": len(employees)},
        org_id=org_id,
    )
    return {
        "run_id": str(run.id),
        "name": run.name,
        "period_start": run.period_start.isoformat(),
        "period_end": run.period_end.isoformat(),
        "currency": run.currency,
        "employees": employees,
        "total_gross": float(total_gross),
        "total_deductions": float(total_deductions),
        "total_net": float(total_gross - total_deductions),
    }


def list_bank_accounts(db: Session, org_id: UUID) -> list[BankAccount]:
    """List all bank accounts for an org."""
    return list(
        db.scalars(
            select(BankAccount).where(BankAccount.org_id == org_id).order_by(
                BankAccount.is_primary.desc(), BankAccount.bank_name
            )
        ).all()
    )


def create_bank_account(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> BankAccount:
    """Add bank account for an employee."""
    employee_id = _as_uuid(data["employee_id"])
    employee = db.get(Employee, employee_id)
    if not employee or employee.org_id != org_id:
        raise NotFoundError("Employee not found")

    # Mask account number
    acc_num = data["account_number"].replace(" ", "")
    masked = f"****{acc_num[-4:]}"

    account = BankAccount(
        org_id=org_id,
        employee_id=employee_id,
        account_type=data["account_type"],
        bank_name=data["bank_name"].strip(),
        branch=data.get("branch"),
        account_holder=data["account_holder"].strip(),
        account_number_masked=masked,
        ifsc=data.get("ifsc"),
        swift=data.get("swift"),
        is_primary=data.get("is_primary", False),
        active=data.get("active", True),
    )
    db.add(account)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="bank_account",
        entity_id=account.id,
        details=data,
        org_id=org_id,
    )
    return account


BENEFIT_PLAN_MUTABLE_FIELDS = {
    "name",
    "provider",
    "policy_number",
    "country_code",
    "coverage_tier",
    "currency",
    "employer_contribution",
    "employee_contribution",
    "payroll_deduction",
    "waiting_period_days",
    "eligibility",
    "metadata_json",
    "active",
}


def _dec(value, default: str = "0") -> Decimal:
    """Coerce an API/form value to a two-place Decimal."""
    if value in (None, ""):
        return Decimal(default)
    return Decimal(str(value))


def _benefit_type(value) -> BenefitType:
    if isinstance(value, BenefitType):
        return value
    try:
        return BenefitType(str(value))
    except ValueError as exc:
        allowed = ", ".join(item.value for item in BenefitType)
        raise ValidationError(f"benefit_type must be one of: {allowed}") from exc


def _coverage_tier(value) -> BenefitCoverageTier:
    if isinstance(value, BenefitCoverageTier):
        return value
    try:
        return BenefitCoverageTier(str(value))
    except ValueError as exc:
        allowed = ", ".join(item.value for item in BenefitCoverageTier)
        raise ValidationError(f"coverage_tier must be one of: {allowed}") from exc


def _dependent_relationship(value) -> DependentRelationship:
    if isinstance(value, DependentRelationship):
        return value
    try:
        return DependentRelationship(str(value))
    except ValueError as exc:
        allowed = ", ".join(item.value for item in DependentRelationship)
        raise ValidationError(f"relationship must be one of: {allowed}") from exc


def _optional_country_code(value) -> str | None:
    if value in (None, ""):
        return None
    code = normalize_country(value)
    if get_country_profile(code) is None:
        raise ValidationError(f"Unsupported country code: {code}")
    return code


def _benefit_currency(data: dict, country_code: str | None, fallback: str = "INR") -> str:
    explicit = str(data.get("currency") or "").strip().upper()
    if explicit:
        if len(explicit) != 3:
            raise ValidationError("currency must be a three-letter ISO 4217 code")
        return explicit
    profile = get_country_profile(country_code) if country_code else None
    return profile.currency if profile else fallback


def benefit_plan_payload(plan: BenefitPlan) -> dict:
    """Serialize a benefit plan for API and web views."""
    return {
        "id": str(plan.id),
        "name": plan.name,
        "code": plan.code,
        "benefit_type": plan.benefit_type.value,
        "country_code": plan.country_code,
        "provider": plan.provider,
        "policy_number": plan.policy_number,
        "coverage_tier": plan.coverage_tier.value,
        "currency": plan.currency,
        "employer_contribution": float(plan.employer_contribution),
        "employee_contribution": float(plan.employee_contribution),
        "payroll_deduction": plan.payroll_deduction,
        "waiting_period_days": plan.waiting_period_days,
        "eligibility": plan.eligibility or {},
        "metadata": plan.metadata_json or {},
        "active": plan.active,
    }


def dependent_payload(dependent: BenefitDependent) -> dict:
    return {
        "id": str(dependent.id),
        "full_name": dependent.full_name,
        "relationship": dependent.relationship_type.value,
        "date_of_birth": dependent.date_of_birth.isoformat()
        if dependent.date_of_birth
        else None,
        "national_id_masked": dependent.national_id_masked,
    }


def employee_benefit_payload(enrollment: EmployeeBenefit) -> dict:
    """Serialize an enrollment, including plan and dependant summary."""
    plan = enrollment.plan
    return {
        "id": str(enrollment.id),
        "employee_id": str(enrollment.employee_id),
        "plan_id": str(enrollment.plan_id),
        "plan": benefit_plan_payload(plan) if plan else None,
        "enrolled_on": enrollment.enrolled_on.isoformat(),
        "effective_on": enrollment.effective_on.isoformat()
        if enrollment.effective_on
        else None,
        "coverage_tier": enrollment.coverage_tier.value,
        "coverage_amount": float(enrollment.coverage_amount)
        if enrollment.coverage_amount is not None
        else None,
        "employee_premium": float(enrollment.employee_premium),
        "employer_premium": float(enrollment.employer_premium),
        "currency": enrollment.currency,
        "payroll_deduction": enrollment.payroll_deduction,
        "status": enrollment.status,
        "ends_on": enrollment.ends_on.isoformat() if enrollment.ends_on else None,
        "dependents": [dependent_payload(item) for item in enrollment.dependents],
    }


def benefit_eligibility_issues(
    employee: Employee, plan: BenefitPlan, as_of: date
) -> list[str]:
    """Return human-readable reasons an employee cannot join a plan."""
    eligibility = plan.eligibility or {}
    issues: list[str] = []

    allowed_countries = [
        normalize_country(code)
        for code in (eligibility.get("countries") or [])
        if str(code).strip()
    ]
    if allowed_countries and employee.country_code:
        if normalize_country(employee.country_code) not in allowed_countries:
            issues.append(
                f"employee country {normalize_country(employee.country_code)} is outside the plan's coverage"
            )

    allowed_types = {
        str(item).strip() for item in (eligibility.get("employment_types") or []) if item
    }
    if allowed_types and employee.employment_type.value not in allowed_types:
        issues.append(
            f"employment type {employee.employment_type.value} is not eligible"
        )

    min_service = int(eligibility.get("min_service_days") or 0)
    if min_service and employee.date_of_joining:
        from datetime import timedelta

        eligible_from = employee.date_of_joining + timedelta(days=min_service)
        if as_of < eligible_from:
            issues.append(f"minimum service of {min_service} days not met until {eligible_from.isoformat()}")

    waiting = int(plan.waiting_period_days or 0)
    if waiting and employee.date_of_joining:
        from datetime import timedelta

        eligible_from = employee.date_of_joining + timedelta(days=waiting)
        if as_of < eligible_from:
            issues.append(f"plan waiting period ends on {eligible_from.isoformat()}")

    return issues


def list_benefit_plans(db: Session, org_id: UUID) -> list[BenefitPlan]:
    """List benefit plans for an org."""
    return list(
        db.scalars(
            select(BenefitPlan).where(BenefitPlan.org_id == org_id).order_by(
                BenefitPlan.name
            )
        ).all()
    )


def create_benefit_plan(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> BenefitPlan:
    """Create a country-aware benefit plan (e.g. global health insurance)."""
    if actor.role.value not in {"admin", "super_admin", "hr"}:
        raise ValidationError("Only HR roles may create benefit plans")

    code = str(data.get("code") or "").strip().upper()
    name = str(data.get("name") or "").strip()
    if not name or not code:
        raise ValidationError("Benefit plan name and code are required")

    # Check duplicate code
    if db.scalar(
        select(BenefitPlan.id).where(
            BenefitPlan.org_id == org_id, BenefitPlan.code == code
        )
    ):
        raise ConflictError(f"Benefit plan code {code} already exists")

    country_code = _optional_country_code(data.get("country_code"))
    plan = BenefitPlan(
        org_id=org_id,
        name=name,
        code=code,
        benefit_type=_benefit_type(data.get("benefit_type")),
        country_code=country_code,
        provider=data.get("provider"),
        policy_number=data.get("policy_number"),
        coverage_tier=_coverage_tier(
            data.get("coverage_tier", BenefitCoverageTier.EMPLOYEE_ONLY)
        ),
        currency=_benefit_currency(data, country_code),
        employer_contribution=_dec(data.get("employer_contribution")),
        employee_contribution=_dec(data.get("employee_contribution")),
        payroll_deduction=bool(data.get("payroll_deduction", True)),
        waiting_period_days=int(data.get("waiting_period_days") or 0),
        eligibility=data.get("eligibility") or None,
        metadata_json=data.get("metadata_json") or None,
        active=bool(data.get("active", True)),
    )
    db.add(plan)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="benefit_plan",
        entity_id=plan.id,
        details={key: value for key, value in data.items() if key in BENEFIT_PLAN_MUTABLE_FIELDS},
        org_id=org_id,
    )
    return plan


def update_benefit_plan(
    db: Session, *, org_id: UUID, actor: User, plan_id: UUID, data: dict
) -> BenefitPlan:
    """Update a benefit plan's commercial and eligibility terms."""
    if actor.role.value not in {"admin", "super_admin", "hr"}:
        raise ValidationError("Only HR roles may update benefit plans")
    plan = db.get(BenefitPlan, _as_uuid(plan_id))
    if not plan or plan.org_id != org_id:
        raise NotFoundError("Benefit plan not found")

    if "name" in data:
        plan.name = str(data["name"]).strip()
    if "provider" in data:
        plan.provider = data["provider"]
    if "policy_number" in data:
        plan.policy_number = data["policy_number"]
    if "country_code" in data:
        plan.country_code = _optional_country_code(data["country_code"])
    if "coverage_tier" in data:
        plan.coverage_tier = _coverage_tier(data["coverage_tier"])
    if "currency" in data:
        plan.currency = _benefit_currency(data, plan.country_code, plan.currency)
    if "employer_contribution" in data:
        plan.employer_contribution = _dec(data["employer_contribution"])
    if "employee_contribution" in data:
        plan.employee_contribution = _dec(data["employee_contribution"])
    if "payroll_deduction" in data:
        plan.payroll_deduction = bool(data["payroll_deduction"])
    if "waiting_period_days" in data:
        plan.waiting_period_days = int(data["waiting_period_days"] or 0)
    if "eligibility" in data:
        plan.eligibility = data["eligibility"] or None
    if "metadata_json" in data:
        plan.metadata_json = data["metadata_json"] or None
    if "active" in data:
        plan.active = bool(data["active"])

    db.add(plan)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="benefit_plan",
        entity_id=plan.id,
        details={key: value for key, value in data.items() if key in BENEFIT_PLAN_MUTABLE_FIELDS},
        org_id=org_id,
    )
    return plan


def enroll_employee_in_benefit(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> EmployeeBenefit:
    """Enroll an employee, applying country and service eligibility rules."""
    employee_id = _as_uuid(data["employee_id"])
    employee = db.get(Employee, employee_id)
    if not employee or employee.org_id != org_id:
        raise NotFoundError("Employee not found")

    plan_id = _as_uuid(data["plan_id"])
    plan = db.get(BenefitPlan, plan_id)
    if not plan or plan.org_id != org_id:
        raise NotFoundError("Benefit plan not found")
    if not plan.active:
        raise ValidationError("Benefit plan is not active")

    # Check if already enrolled
    existing = db.scalar(
        select(EmployeeBenefit.id).where(
            EmployeeBenefit.employee_id == employee_id,
            EmployeeBenefit.plan_id == plan_id,
        )
    )
    if existing:
        raise ConflictError("Employee already enrolled in this benefit plan")

    enrolled_on = _as_date(data.get("enrolled_on")) or utcnow().date()
    effective_on = _as_date(data.get("effective_on")) or enrolled_on
    issues = benefit_eligibility_issues(employee, plan, effective_on)
    if issues:
        raise ValidationError(
            "Employee is not eligible for this benefit plan: " + "; ".join(issues)
        )

    coverage_tier = _coverage_tier(
        data.get("coverage_tier", plan.coverage_tier)
    )
    enrollment = EmployeeBenefit(
        org_id=org_id,
        employee_id=employee_id,
        plan_id=plan_id,
        enrolled_on=enrolled_on,
        effective_on=effective_on,
        coverage_tier=coverage_tier,
        coverage_amount=_dec(data["coverage_amount"])
        if data.get("coverage_amount") not in (None, "")
        else None,
        employee_premium=_dec(
            data.get("employee_premium", plan.employee_contribution)
        ),
        employer_premium=_dec(
            data.get("employer_premium", plan.employer_contribution)
        ),
        currency=_benefit_currency(data, plan.country_code, plan.currency),
        payroll_deduction=bool(
            data.get("payroll_deduction", plan.payroll_deduction)
        ),
        status=data.get("status", "active"),
        ends_on=_as_date(data.get("ends_on")) if data.get("ends_on") else None,
    )
    db.add(enrollment)
    db.flush()

    for dependent in data.get("dependents") or []:
        _add_dependent_row(db, org_id, enrollment, dependent)

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="employee_benefit",
        entity_id=enrollment.id,
        details={
            "employee_id": str(employee_id),
            "plan_id": str(plan_id),
            "coverage_tier": coverage_tier.value,
            "currency": enrollment.currency,
            "dependent_count": len(enrollment.dependents),
        },
        org_id=org_id,
    )
    return enrollment


def _add_dependent_row(
    db: Session, org_id: UUID, enrollment: EmployeeBenefit, data: dict
) -> BenefitDependent:
    full_name = str(data.get("full_name") or "").strip()
    if not full_name:
        raise ValidationError("Dependent full_name is required")
    dependent = BenefitDependent(
        org_id=org_id,
        enrollment_id=enrollment.id,
        full_name=full_name,
        relationship_type=_dependent_relationship(data.get("relationship")),
        date_of_birth=_as_date(data.get("date_of_birth"))
        if data.get("date_of_birth")
        else None,
        national_id_masked=data.get("national_id_masked"),
    )
    db.add(dependent)
    db.flush()
    return dependent


def add_benefit_dependent(
    db: Session, *, org_id: UUID, actor: User, enrollment_id: UUID, data: dict
) -> BenefitDependent:
    """Add a family member to an existing enrollment."""
    enrollment = db.get(EmployeeBenefit, _as_uuid(enrollment_id))
    if not enrollment or enrollment.org_id != org_id:
        raise NotFoundError("Benefit enrollment not found")
    if enrollment.coverage_tier == BenefitCoverageTier.EMPLOYEE_ONLY:
        raise ValidationError(
            "Change the coverage tier before adding dependants"
        )
    dependent = _add_dependent_row(db, org_id, enrollment, data)
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="benefit_dependent",
        entity_id=dependent.id,
        details={
            "enrollment_id": str(enrollment.id),
            "relationship": dependent.relationship_type.value,
        },
        org_id=org_id,
    )
    return dependent


def list_employee_benefits(
    db: Session, org_id: UUID, *, employee_id: UUID | None = None
) -> list[EmployeeBenefit]:
    """List benefit enrollments, optionally for one employee."""
    stmt = select(EmployeeBenefit).where(EmployeeBenefit.org_id == org_id)
    if employee_id:
        stmt = stmt.where(EmployeeBenefit.employee_id == _as_uuid(employee_id))
    stmt = stmt.order_by(EmployeeBenefit.enrolled_on.desc(), EmployeeBenefit.id)
    return list(db.scalars(stmt).all())


def benefit_deduction_items_for(
    db: Session, org_id: UUID, employee_id: UUID, as_of: date | None = None
) -> list[dict]:
    """Build payroll lines for active, employee-paid benefit enrollments."""
    as_of = as_of or utcnow().date()
    enrollments = db.scalars(
        select(EmployeeBenefit).where(
            EmployeeBenefit.org_id == org_id,
            EmployeeBenefit.employee_id == employee_id,
            EmployeeBenefit.status == "active",
            EmployeeBenefit.payroll_deduction.is_(True),
        )
    ).all()

    items: list[dict] = []
    for enrollment in enrollments:
        effective_on = enrollment.effective_on or enrollment.enrolled_on
        if effective_on and effective_on > as_of:
            continue
        if enrollment.ends_on and enrollment.ends_on < as_of:
            continue
        plan_name = enrollment.plan.name if enrollment.plan else "Benefit"
        if enrollment.employee_premium > 0:
            items.append(
                {
                    "name": f"Benefit: {plan_name}",
                    "employee_amount": enrollment.employee_premium,
                    "employer_amount": enrollment.employer_premium,
                    "line_type": PayComponentType.DEDUCTION,
                }
            )
        elif enrollment.employer_premium > 0:
            items.append(
                {
                    "name": f"Benefit: {plan_name}",
                    "employee_amount": Decimal("0"),
                    "employer_amount": enrollment.employer_premium,
                    "line_type": PayComponentType.EMPLOYER_CONTRIBUTION,
                }
            )
    return items


def list_legal_entities(db: Session, org_id: UUID) -> list[LegalEntity]:
    """List legal entities for an org."""
    return list(
        db.scalars(
            select(LegalEntity).where(LegalEntity.org_id == org_id).order_by(
                LegalEntity.name
            )
        ).all()
    )


def list_statutory_rule_versions(db: Session, org_id: UUID) -> list[StatutoryRuleVersion]:
    """List statutory rule versions for an org."""
    return list(
        db.scalars(
            select(StatutoryRuleVersion).where(StatutoryRuleVersion.org_id == org_id).order_by(
                StatutoryRuleVersion.rule_type, StatutoryRuleVersion.effective_from.desc()
            )
        ).all()
    )


def create_statutory_rule_version(
    db: Session, *, org_id: UUID, actor: User, data: dict
) -> StatutoryRuleVersion:
    """Create a statutory rule version (PF, ESI, PT, TDS rates with effective dates)."""
    if actor.role.value not in {"admin", "super_admin", "hr"}:
        raise ValidationError("Only HR roles may create statutory rule versions")

    rule_type = data.get("rule_type")
    if rule_type not in {e.value for e in StatutoryRuleType}:
        raise ConflictError(f"Invalid rule_type. Must be one of: {[e.value for e in StatutoryRuleType]}")

    rule_enum = StatutoryRuleType(rule_type)
    country_code = normalize_country(data.get("country_code") or "IN")
    state_code = data.get("state_code")

    # One active version per (rule type, country, state) so multi-country
    # organisations can keep GB and IN rules side by side.
    existing = db.scalar(
        select(StatutoryRuleVersion.id).where(
            StatutoryRuleVersion.org_id == org_id,
            StatutoryRuleVersion.rule_type == rule_type,
            StatutoryRuleVersion.country_code == country_code,
            StatutoryRuleVersion.state_code.is_(None)
            if not state_code
            else StatutoryRuleVersion.state_code == state_code,
            StatutoryRuleVersion.active,
        )
    )
    if existing:
        raise ConflictError(
            f"An active statutory rule version already exists for {rule_type}/{country_code}"
        )

    plan = StatutoryRuleVersion(
        org_id=org_id,
        rule_type=rule_enum,
        country_code=country_code,
        state_code=state_code,
        effective_from=_as_date(data["effective_from"]),
        effective_to=_as_date(data.get("effective_to")) if data.get("effective_to") else None,
        version=data.get("version", 1),
        rates=data.get("rates", {}),
        active=True,
        notes=data.get("notes"),
    )
    db.add(plan)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.CREATE,
        entity_type="statutory_rule_version",
        entity_id=plan.id,
        details=data,
        org_id=org_id,
    )
    return plan


def update_statutory_rule_version(
    db: Session, *, org_id: UUID, rule_version_id: UUID, actor: User, data: dict
) -> StatutoryRuleVersion:
    """Update a statutory rule version."""
    rule_version = db.get(StatutoryRuleVersion, rule_version_id)
    if not rule_version or rule_version.org_id != org_id:
        raise NotFoundError("Statutory rule version not found")

    for field in ["effective_from", "effective_to", "version", "rates", "active", "notes"]:
        if field in data:
            setattr(rule_version, field, data[field])

    db.add(rule_version)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="statutory_rule_version",
        entity_id=rule_version.id,
        details=data,
        org_id=org_id,
    )
    return rule_version


def delete_statutory_rule_version(
    db: Session, *, org_id: UUID, rule_version_id: UUID, actor: User
) -> None:
    """Delete a statutory rule version (soft delete via active=False)."""
    rule_version = db.get(StatutoryRuleVersion, rule_version_id)
    if not rule_version or rule_version.org_id != org_id:
        raise NotFoundError("Statutory rule version not found")

    rule_version.active = False
    rule_version.effective_to = utcnow().date()
    db.add(rule_version)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.DELETE,
        entity_type="statutory_rule_version",
        entity_id=rule_version.id,
        details={"id": str(rule_version_id)},
        org_id=org_id,
    )


def apply_statutory_rule(
    db: Session, *, org_id: UUID, employee_id: UUID, rule_type: str, salary: Decimal
) -> Decimal:
    """Apply a statutory rule to calculate employee contribution."""
    try:
        rule_enum = StatutoryRuleType(rule_type)
    except ValueError:
        raise ValidationError(f"Unknown rule_type: {rule_type}") from None

    for item in statutory_items_for(db, org_id, salary):
        if item["rule_type"] == rule_enum.value:
            return item["employee_amount"]
    return Decimal("0")


def _get_run(db: Session, org_id: UUID, run_id: UUID) -> PayrollRun:
    run = db.get(PayrollRun, run_id)
    if not run or run.org_id != org_id:
        raise NotFoundError("Payroll run not found")
    return run


def _transition_run(
    db: Session,
    *,
    org_id: UUID,
    actor: User,
    run_id: UUID,
    expected: set[PayrollStatus],
    target: PayrollStatus,
    action: AuditAction,
    details: dict | None = None,
) -> PayrollRun:
    run = _get_run(db, org_id, run_id)
    if run.frozen:
        raise ValidationError("Payroll run is frozen; unfreeze first")
    if run.status not in expected:
        raise ValidationError(
            f"Payroll run is {run.status.value}; cannot transition to {target.value}"
        )
    run.status = target
    db.add(run)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=action,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name, **(details or {})},
        org_id=org_id,
    )
    return run


def submit_payroll_run_for_review(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """PROCESSING -> REVIEW (variance review gate)."""
    return _transition_run(
        db, org_id=org_id, actor=actor, run_id=run_id,
        expected={PayrollStatus.PROCESSING},
        target=PayrollStatus.REVIEW,
        action=AuditAction.UPDATE,
    )


def approve_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """REVIEW -> APPROVED; records approver and immutable approval timestamp."""
    run = _get_run(db, org_id, run_id)
    if run.frozen:
        raise ValidationError("Payroll run is frozen; unfreeze first")
    if run.status != PayrollStatus.REVIEW:
        raise ValidationError(f"Payroll run is {run.status.value}; approval requires review status")
    run.status = PayrollStatus.APPROVED
    run.approved_by = actor.id
    run.approved_at = utcnow()
    db.add(run)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.APPROVE,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name},
        org_id=org_id,
    )
    return run


def finalize_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """APPROVED -> FINALIZED; payslips become an immutable snapshot."""
    run = _get_run(db, org_id, run_id)
    if run.frozen:
        raise ValidationError("Payroll run is frozen; unfreeze first")
    if run.status != PayrollStatus.APPROVED:
        raise ValidationError(f"Payroll run is {run.status.value}; finalize requires approved status")
    run.status = PayrollStatus.FINALIZED
    run.finalized_at = utcnow()
    db.add(run)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name, "finalized_at": run.finalized_at.isoformat()},
        org_id=org_id,
    )
    return run


def mark_paid_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """FINALIZED -> PAID; stamps paid_at and primary bank last4 on each payslip."""
    run = _get_run(db, org_id, run_id)
    if run.frozen:
        raise ValidationError("Payroll run is frozen; unfreeze first")
    if run.status != PayrollStatus.FINALIZED:
        raise ValidationError(f"Payroll run is {run.status.value}; mark paid requires finalized status")

    payslips = db.scalars(select(Payslip).where(Payslip.run_id == run.id)).all()
    now = utcnow()
    for payslip in payslips:
        account = db.scalar(
            select(BankAccount)
            .where(
                BankAccount.org_id == org_id,
                BankAccount.employee_id == payslip.employee_id,
                BankAccount.active,
                BankAccount.is_primary,
            )
        )
        if account is not None:
            payslip.bank_account_last4 = account.account_number_masked[-4:]
        payslip.paid_at = now
        db.add(payslip)
    run.status = PayrollStatus.PAID
    run.pay_date = now.date()
    db.add(run)
    db.flush()

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name, "paid_count": len(payslips)},
        org_id=org_id,
    )
    return run


def freeze_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """Freeze a run; blocks processing/transitions until unfrozen."""
    run = _get_run(db, org_id, run_id)
    if run.frozen:
        raise ValidationError("Payroll run is already frozen")
    run.frozen = True
    db.add(run)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name, "frozen": True},
        org_id=org_id,
    )
    return run


def unfreeze_payroll_run(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> PayrollRun:
    """Unfreeze a run; allows processing/transitions again."""
    run = _get_run(db, org_id, run_id)
    if not run.frozen:
        raise ValidationError("Payroll run is not frozen")
    run.frozen = False
    db.add(run)
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="payroll_run",
        entity_id=run.id,
        details={"run_name": run.name, "frozen": False},
        org_id=org_id,
    )
    return run


def payroll_run_variance(
    db: Session, *, org_id: UUID, actor: User, run_id: UUID
) -> dict:
    """Compare a run's payslips against the previous run with payslips."""
    run = _get_run(db, org_id, run_id)

    previous = db.scalar(
        select(PayrollRun)
        .where(
            PayrollRun.org_id == org_id,
            PayrollRun.id != run.id,
            PayrollRun.period_start < run.period_start,
            PayrollRun.status.notin_([PayrollStatus.DRAFT, PayrollStatus.CANCELLED]),
        )
        .order_by(PayrollRun.period_start.desc())
    )

    current_payslips = db.scalars(
        select(Payslip).where(Payslip.run_id == run.id)
    ).all()
    current_by_employee = {p.employee_id: p for p in current_payslips}

    previous_by_employee = {}
    if previous is not None:
        previous_payslips = db.scalars(
            select(Payslip).where(Payslip.run_id == previous.id)
        ).all()
        previous_by_employee = {p.employee_id: p for p in previous_payslips}

    rows: list[dict] = []
    for employee_id, current in current_by_employee.items():
        prev = previous_by_employee.get(employee_id)
        prev_gross = prev.gross_pay if prev else None
        prev_net = prev.net_pay if prev else None
        rows.append({
            "employee_id": str(employee_id),
            "previous_gross": float(prev_gross) if prev_gross is not None else None,
            "current_gross": float(current.gross_pay),
            "gross_delta": float(current.gross_pay - prev_gross) if prev_gross is not None else None,
            "previous_net": float(prev_net) if prev_net is not None else None,
            "current_net": float(current.net_pay),
            "net_delta": float(current.net_pay - prev_net) if prev_net is not None else None,
        })

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.VIEW,
        entity_type="payroll_run_variance",
        entity_id=run.id,
        details={"employee_count": len(rows), "previous_run_id": str(previous.id) if previous else None},
        org_id=org_id,
    )
    return {
        "run_id": str(run.id),
        "previous_run_id": str(previous.id) if previous else None,
        "currency": run.currency,
        "rows": rows,
    }


def bank_export(db: Session, *, org_id: UUID, actor: User, run_id: UUID) -> dict:
    """Build a salary disbursement export with a control total."""
    run = _get_run(db, org_id, run_id)

    payslips = db.scalars(
        select(Payslip).where(Payslip.run_id == run.id)
    ).all()

    rows: list[dict] = []
    total_net = Decimal("0")
    for payslip in payslips:
        employee = db.get(Employee, payslip.employee_id)
        account = db.scalar(
            select(BankAccount)
            .where(
                BankAccount.org_id == org_id,
                BankAccount.employee_id == payslip.employee_id,
                BankAccount.active,
                BankAccount.is_primary,
            )
        )
        if account is None:
            account = db.scalar(
                select(BankAccount).where(
                    BankAccount.org_id == org_id,
                    BankAccount.employee_id == payslip.employee_id,
                    BankAccount.active,
                ).order_by(BankAccount.created_at)
            )
        total_net += payslip.net_pay
        rows.append({
            "employee_no": employee.employee_no if employee else None,
            "name": f"{employee.first_name} {employee.last_name}" if employee else None,
            "bank_name": account.bank_name if account else None,
            "account_number_masked": account.account_number_masked if account else None,
            "ifsc": account.ifsc if account else None,
            "net_pay": float(payslip.net_pay),
            "currency": run.currency,
        })

    control_total = total_net.quantize(Decimal("0.01"))
    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.DOWNLOAD,
        entity_type="payroll_bank_export",
        entity_id=run.id,
        details={"row_count": len(rows), "control_total": str(control_total)},
        org_id=org_id,
    )
    return {
        "run_id": str(run.id),
        "name": run.name,
        "currency": run.currency,
        "rows": rows,
        "control_total": float(control_total),
        "balanced": control_total == run.total_net,
        "note": "Account numbers are masked; unmasked disbursement files require treasury approval.",
    }


def accounting_export(db: Session, *, org_id: UUID, actor: User, run_id: UUID) -> dict:
    """Build balanced journal entries with a debit-credit proof."""
    run = _get_run(db, org_id, run_id)

    payslips = db.scalars(
        select(Payslip).where(Payslip.run_id == run.id)
    ).all()
    payslip_ids = [p.id for p in payslips]

    lines = db.scalars(
        select(PayslipLine).where(PayslipLine.payslip_id.in_(payslip_ids))
    ).all() if payslip_ids else []

    gross = sum((p.gross_pay for p in payslips), Decimal("0"))
    net = sum((p.net_pay for p in payslips), Decimal("0"))
    employee_statutory: dict[str, Decimal] = {}
    employer_statutory: dict[str, Decimal] = {}
    for line in lines:
        if line.component_type in (PayComponentType.DEDUCTION, PayComponentType.TAX):
            employee_statutory[line.component_name] = (
                employee_statutory.get(line.component_name, Decimal("0")) + line.amount
            )
        elif line.component_type == PayComponentType.EMPLOYER_CONTRIBUTION:
            employer_statutory[line.component_name] = (
                employer_statutory.get(line.component_name, Decimal("0")) + line.amount
            )

    entries: list[dict] = []
    entries.append({
        "account": "Salaries & Wages Expense", "debit": float(gross), "credit": 0.0,
    })
    for name, amount in sorted(employee_statutory.items()):
        base_name = name.replace(" Tax", "").replace("Provident Fund", "PF")
        entries.append({
            "account": f"{base_name} Payable", "debit": 0.0, "credit": float(amount),
        })
    if employer_statutory:
        entries.append({
            "account": "Employer Statutory Contribution Expense",
            "debit": float(sum(employer_statutory.values(), Decimal("0"))),
            "credit": 0.0,
        })
        entries.append({
            "account": "Employer Statutory Contribution Payable",
            "debit": 0.0,
            "credit": float(sum(employer_statutory.values(), Decimal("0"))),
        })
    entries.append({
        "account": f"Bank / Salary Clearing ({run.currency})",
        "debit": 0.0, "credit": float(net),
    })

    total_debit = sum((Decimal(str(e["debit"])) for e in entries), Decimal("0")).quantize(Decimal("0.01"))
    total_credit = sum((Decimal(str(e["credit"])) for e in entries), Decimal("0")).quantize(Decimal("0.01"))

    audit_service.record(
        db,
        actor=actor,
        action=AuditAction.DOWNLOAD,
        entity_type="payroll_accounting_export",
        entity_id=run.id,
        details={"entry_count": len(entries), "balanced": total_debit == total_credit},
        org_id=org_id,
    )
    return {
        "run_id": str(run.id),
        "name": run.name,
        "currency": run.currency,
        "entries": entries,
        "total_debit": float(total_debit),
        "total_credit": float(total_credit),
        "balanced": total_debit == total_credit,
        "boundary": "PeaWork is not a filing engine; statutory returns must be filed via the certified statutory portal.",
    }