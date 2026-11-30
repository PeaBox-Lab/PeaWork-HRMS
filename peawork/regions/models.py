"""Typed data structures for region packs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class TaxBracket:
    """A simplified annual taxable-income bracket in local currency."""

    up_to: Decimal | None  # ``None`` means no upper bound
    rate: Decimal

    def as_dict(self) -> dict[str, str | None]:
        return {
            "up_to": str(self.up_to) if self.up_to is not None else None,
            "rate": str(self.rate),
        }


@dataclass(frozen=True)
class SocialContribution:
    """Employee/employer contribution rates for one social programme."""

    name: str
    employee_rate: Decimal
    employer_rate: Decimal
    annual_ceiling: Decimal | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "name": self.name,
            "employee_rate": str(self.employee_rate),
            "employer_rate": str(self.employer_rate),
            "annual_ceiling": str(self.annual_ceiling) if self.annual_ceiling else None,
        }


@dataclass(frozen=True)
class HolidayRule:
    """A generated public holiday.

    A rule is either fixed (``day``), nth weekday (``weekday`` + ``nth``), or
    relative to Easter (``easter_offset``).  ``observed`` shifts weekend dates
    to the nearest Monday/Friday, where that convention is used.
    """

    name: str
    month: int | None = None
    day: int | None = None
    weekday: int | None = None  # 0=Monday … 6=Sunday
    nth: int | None = None  # 1..5, -1 = last
    easter_offset: int | None = None
    observed: bool = False
    note: str = ""

    @property
    def kind(self) -> str:
        if self.easter_offset is not None:
            return "easter"
        if self.weekday is not None and self.nth is not None:
            return "nth_weekday"
        return "fixed"

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind,
            "month": self.month,
            "day": self.day,
            "weekday": self.weekday,
            "nth": self.nth,
            "easter_offset": self.easter_offset,
            "observed": self.observed,
            "note": self.note,
        }


@dataclass(frozen=True)
class LeaveRule:
    """Statutory paid-leave defaults."""

    annual_days: int
    unit: str = "working_days"  # or "calendar_days"
    by_tenure: tuple[tuple[int, int], ...] = ()  # (minimum years, days)
    bonus_rate: Decimal = Decimal("0")  # e.g. Brazil's 1/3 vacation bonus

    def as_dict(self) -> dict[str, object]:
        return {
            "annual_days": self.annual_days,
            "unit": self.unit,
            "by_tenure": [{"min_years": y, "days": d} for y, d in self.by_tenure],
            "bonus_rate": str(self.bonus_rate),
        }


@dataclass(frozen=True)
class RegionPack:
    """All configurable defaults for one country/economy."""

    code: str  # ISO 3166-1 alpha-2
    name: str
    gdp_rank_2026: int
    gdp_usd_billions_2026: Decimal
    currency: str
    timezone: str
    locale: str
    week_start: int  # 0=Monday, 6=Sunday
    payroll_frequency: str
    leave: LeaveRule
    public_holiday_count: int
    holidays: tuple[HolidayRule, ...]
    tax_brackets: tuple[TaxBracket, ...]
    social_contributions: tuple[SocialContribution, ...]
    tax_note: str
    statutory_notes: tuple[str, ...] = ()

    def as_dict(self, *, include_rules: bool = True) -> dict[str, object]:
        data: dict[str, object] = {
            "code": self.code,
            "name": self.name,
            "gdp_rank_2026": self.gdp_rank_2026,
            "gdp_usd_billions_2026": str(self.gdp_usd_billions_2026),
            "currency": self.currency,
            "timezone": self.timezone,
            "locale": self.locale,
            "week_start": self.week_start,
            "payroll_frequency": self.payroll_frequency,
            "leave": self.leave.as_dict(),
            "public_holiday_count": self.public_holiday_count,
            "tax_note": self.tax_note,
            "statutory_notes": list(self.statutory_notes),
        }
        if include_rules:
            data["holiday_rules"] = [rule.as_dict() for rule in self.holidays]
            data["tax_brackets"] = [bracket.as_dict() for bracket in self.tax_brackets]
            data["social_contributions"] = [
                contribution.as_dict() for contribution in self.social_contributions
            ]
        return data


@dataclass(frozen=True)
class PayrollComponents:
    """Result of a simplified payroll calculation for one period."""

    currency: str
    period_gross: Decimal
    annual_gross: Decimal
    periods_per_year: int
    income_tax: Decimal
    employee_contributions: Decimal
    employer_contributions: Decimal
    net_pay: Decimal
    employer_cost: Decimal

    def as_dict(self) -> dict[str, str | int]:
        return {
            "currency": self.currency,
            "period_gross": str(self.period_gross),
            "annual_gross": str(self.annual_gross),
            "periods_per_year": self.periods_per_year,
            "income_tax": str(self.income_tax),
            "employee_contributions": str(self.employee_contributions),
            "employer_contributions": str(self.employer_contributions),
            "net_pay": str(self.net_pay),
            "employer_cost": str(self.employer_cost),
        }


def holiday_date(year: int, rule: HolidayRule) -> date:
    """Resolve one holiday rule to a concrete date."""
    if rule.easter_offset is not None:
        base = easter(year)
        resolved = base.fromordinal(base.toordinal() + rule.easter_offset)
    elif rule.weekday is not None and rule.nth is not None:
        resolved = _nth_weekday(year, int(rule.month or 1), rule.weekday, rule.nth)
    elif rule.month is not None and rule.day is not None:
        resolved = date(year, rule.month, rule.day)
    else:
        raise ValueError(f"Incomplete holiday rule: {rule.name}")
    if rule.observed:
        if resolved.weekday() == 5:
            resolved = resolved.fromordinal(resolved.toordinal() - 1)
        elif resolved.weekday() == 6:
            resolved = resolved.fromordinal(resolved.toordinal() + 1)
    return resolved


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date:
    if nth == -1:
        last = _last_day(year, month)
        offset = (last.weekday() - weekday) % 7
        return last.fromordinal(last.toordinal() - offset)
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = 1 + offset + (nth - 1) * 7
    if day > _last_day(year, month).day:
        raise ValueError(f"Weekday {weekday} #{nth} does not exist in {year}-{month}")
    return date(year, month, day)


def _last_day(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1).fromordinal(date(year, month + 1, 1).toordinal() - 1)


def easter(year: int) -> date:
    """Anonymous Gregorian Easter algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)
