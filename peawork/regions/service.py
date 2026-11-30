"""Helpers that turn region-pack data into usable HR defaults."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .models import (
    PayrollComponents,
    RegionPack,
    holiday_date,
)
from .packs import REGION_PACKS

PERIODS_PER_YEAR = {
    "weekly": 52,
    "biweekly": 26,
    "semi_monthly": 24,
    "monthly": 12,
    "quarterly": 4,
    "annual": 1,
}


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def list_regions() -> tuple[RegionPack, ...]:
    """Return the packs in GDP rank order."""
    return REGION_PACKS


def get_region(code: str | None) -> RegionPack | None:
    if not code:
        return None
    wanted = code.strip().upper()
    for pack in REGION_PACKS:
        if pack.code == wanted:
            return pack
    return None


def region_for(obj: Any) -> RegionPack | None:
    """Resolve a pack from an Organization/Employee-like object."""
    if obj is None:
        return None
    for attr in ("region_code", "country_code", "country"):
        raw = getattr(obj, attr, None)
        pack = get_region(str(raw) if raw is not None else None)
        if pack is not None:
            return pack
    return None


def annual_leave_days(pack: RegionPack, *, years_of_service: float = 0) -> int:
    """Return the statutory leave entitlement for a tenure."""
    if not pack.leave.by_tenure:
        return pack.leave.annual_days
    eligible = [
        days for min_years, days in pack.leave.by_tenure if years_of_service >= min_years
    ]
    return max(eligible) if eligible else pack.leave.annual_days


def generate_public_holidays(pack: RegionPack, year: int | None = None) -> list[dict[str, Any]]:
    """Generate concrete holiday dates from the pack's rules."""
    year = year or date.today().year
    generated: list[dict[str, Any]] = []
    for rule in pack.holidays:
        resolved = holiday_date(year, rule)
        generated.append(
            {
                "name": rule.name,
                "date": resolved.isoformat(),
                "weekday": resolved.strftime("%A"),
                "is_weekend": resolved.weekday() >= 5,
                "kind": rule.kind,
                "note": rule.note,
            }
        )
    generated.sort(key=lambda item: item["date"])
    return generated


def payroll_components(
    pack: RegionPack,
    period_gross: Decimal | str | int | float,
    *,
    periods_per_year: int | None = None,
) -> PayrollComponents:
    """Calculate simplified income tax and social contributions.

    The calculation is intentionally transparent: annualise the period gross,
    apply annual tax brackets, then split everything back into period amounts.
    No deductions, credits, allowances or local surtaxes are assumed.
    """
    gross = Decimal(str(period_gross))
    if gross < 0:
        raise ValueError("Gross pay cannot be negative")
    periods = int(periods_per_year or PERIODS_PER_YEAR.get(pack.payroll_frequency, 12))
    if periods <= 0:
        raise ValueError("periods_per_year must be positive")
    annual_gross = gross * periods

    income_tax = Decimal("0")
    lower = Decimal("0")
    for bracket in pack.tax_brackets:
        upper = bracket.up_to if bracket.up_to is not None else annual_gross
        if upper < lower:
            raise ValueError(f"Tax brackets for {pack.code} are out of order")
        taxable_slice = max(Decimal("0"), min(annual_gross, upper) - lower)
        income_tax += taxable_slice * bracket.rate
        lower = upper
        if annual_gross <= upper and bracket.up_to is not None:
            break

    employee_contrib = Decimal("0")
    employer_contrib = Decimal("0")
    for contribution in pack.social_contributions:
        annual_base = annual_gross
        if contribution.annual_ceiling is not None:
            annual_base = min(annual_base, contribution.annual_ceiling)
        employee_contrib += annual_base * contribution.employee_rate / periods
        employer_contrib += annual_base * contribution.employer_rate / periods

    period_tax = _money(income_tax / periods)
    period_employee = _money(employee_contrib)
    period_employer = _money(employer_contrib)
    net_pay = _money(gross - period_tax - period_employee)
    return PayrollComponents(
        currency=pack.currency,
        period_gross=_money(gross),
        annual_gross=_money(annual_gross),
        periods_per_year=periods,
        income_tax=period_tax,
        employee_contributions=period_employee,
        employer_contributions=period_employer,
        net_pay=net_pay,
        employer_cost=_money(gross + period_employer),
    )


def social_contribution_lines(
    pack: RegionPack,
    period_gross: Decimal | str | int | float,
    *,
    periods_per_year: int | None = None,
) -> list[dict[str, Any]]:
    """Per-scheme period amounts, used by the pack-backed payroll engine."""
    gross = Decimal(str(period_gross))
    periods = int(
        PERIODS_PER_YEAR.get(pack.payroll_frequency, 12)
        if periods_per_year is None
        else periods_per_year
    )
    if periods <= 0:
        raise ValueError("periods_per_year must be positive")
    annual = gross * periods
    lines: list[dict[str, Any]] = []
    for contribution in pack.social_contributions:
        base = annual
        if contribution.annual_ceiling is not None:
            base = min(base, contribution.annual_ceiling)
        employee = _money(base * contribution.employee_rate / periods)
        employer = _money(base * contribution.employer_rate / periods)
        if employee == 0 and employer == 0:
            continue
        code = "_".join(
            "".join(char if char.isalnum() else "_" for char in contribution.name.lower()).split()
        )[:40]
        lines.append(
            {
                "code": code,
                "name": contribution.name,
                "employee_amount": employee,
                "employer_amount": employer,
                "base": _money(gross),
            }
        )
    return lines


def region_summary(pack: RegionPack, *, year: int | None = None) -> dict[str, Any]:
    """Serializable pack detail, including generated holidays for one year."""
    data = pack.as_dict()
    data["generated_holidays"] = generate_public_holidays(pack, year)
    data["annual_leave_at_0_years"] = annual_leave_days(pack)
    data["annual_leave_at_10_years"] = annual_leave_days(pack, years_of_service=10)
    data["annual_leave_at_25_years"] = annual_leave_days(pack, years_of_service=25)
    return data
