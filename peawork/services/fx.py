"""Organisation-scoped, effective-dated foreign-exchange rates.

Rates are data, not constants: an administrator records one or more rates per
currency pair and date, and payroll converts a compensation currency into the
payroll run currency using the latest rate effective on the period end date.

Resolution order is exact pair, inverse pair, then a two-hop cross rate through
a pivot currency already present in the organisation's table (USD, EUR and INR
are preferred for deterministic results). Missing paths are an explicit error —
the service never silently assumes 1:1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import AuditAction
from ..models import ExchangeRate, User
from ..security import utcnow
from . import audit as audit_service
from .errors import ValidationError

CENT = Decimal("0.01")
ONE = Decimal("1")
_ISO_CODE = re.compile(r"^[A-Z]{3}$")
_PIVOTS = ("USD", "EUR", "INR")


@dataclass(frozen=True)
class RateQuote:
    """The resolved rate for one conversion on a given date."""

    base: str
    quote: str
    rate: Decimal
    effective_date: date | None
    path: tuple[str, ...]
    source: str
    as_of: date

    def as_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "quote": self.quote,
            "rate": float(self.rate),
            "effective_date": self.effective_date.isoformat() if self.effective_date else None,
            "path": list(self.path),
            "source": self.source,
            "as_of": self.as_of.isoformat(),
        }


def normalize_code(value: str | None, field: str = "currency") -> str:
    """Validate and normalise an ISO 4217-style three-letter currency code."""
    code = str(value or "").strip().upper()
    if not _ISO_CODE.fullmatch(code):
        raise ValidationError(f"{field} must be a three-letter ISO 4217 code")
    return code


def _rate_value(value: Any) -> Decimal:
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("rate must be a positive decimal number") from exc
    if not rate.is_finite() or rate <= 0:
        raise ValidationError("rate must be a positive, finite decimal number")
    return rate


def _as_date(value: Any, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD)") from exc


def _latest(
    db: Session, org_id: UUID, base: str, quote: str, on: date
) -> ExchangeRate | None:
    return db.scalar(
        select(ExchangeRate)
        .where(
            ExchangeRate.org_id == org_id,
            ExchangeRate.base_currency == base,
            ExchangeRate.quote_currency == quote,
            ExchangeRate.effective_date <= on,
        )
        .order_by(ExchangeRate.effective_date.desc())
        .limit(1)
    )


def set_rate(
    db: Session,
    *,
    org_id: UUID,
    actor: User | None,
    base_currency: str,
    quote_currency: str,
    effective_date: date | str,
    rate: Any,
    source: str | None = None,
    notes: str | None = None,
) -> ExchangeRate:
    """Create or update one effective-dated rate for an organisation."""
    base = normalize_code(base_currency, "base_currency")
    quote = normalize_code(quote_currency, "quote_currency")
    if base == quote:
        raise ValidationError("base_currency and quote_currency must differ")
    effective = _as_date(effective_date, "effective_date")
    value = _rate_value(rate)

    existing = db.scalar(
        select(ExchangeRate).where(
            ExchangeRate.org_id == org_id,
            ExchangeRate.base_currency == base,
            ExchangeRate.quote_currency == quote,
            ExchangeRate.effective_date == effective,
        )
    )
    if existing:
        existing.rate = value
        existing.source = source or existing.source
        existing.notes = notes if notes is not None else existing.notes
        row, action = existing, AuditAction.UPDATE
    else:
        row = ExchangeRate(
            org_id=org_id,
            base_currency=base,
            quote_currency=quote,
            effective_date=effective,
            rate=value,
            source=source,
            notes=notes,
        )
        db.add(row)
        action = AuditAction.CREATE
    db.flush()
    audit_service.record(
        db,
        actor=actor,
        action=action,
        entity_type="exchange_rate",
        entity_id=row.id,
        details={
            "pair": f"{base}/{quote}",
            "effective_date": effective.isoformat(),
            "rate": float(value),
        },
        org_id=org_id,
    )
    return row


def list_rates(db: Session, org_id: UUID) -> list[ExchangeRate]:
    """All configured rates, newest date first for each pair."""
    return list(
        db.scalars(
            select(ExchangeRate)
            .where(ExchangeRate.org_id == org_id)
            .order_by(
                ExchangeRate.base_currency,
                ExchangeRate.quote_currency,
                ExchangeRate.effective_date.desc(),
            )
        ).all()
    )


def resolve_rate(
    db: Session, org_id: UUID, base_currency: str, quote_currency: str, as_of: date | str | None = None
) -> RateQuote:
    """Resolve an effective rate, including inverse and two-hop cross paths."""
    base = normalize_code(base_currency, "base_currency")
    quote = normalize_code(quote_currency, "quote_currency")
    on = _as_date(as_of, "as_of") if as_of is not None else utcnow().date()

    if base == quote:
        return RateQuote(base, quote, ONE, None, (base,), "identity", on)

    direct = _latest(db, org_id, base, quote, on)
    if direct is not None:
        return RateQuote(
            base, quote, direct.rate, direct.effective_date, (base, quote),
            direct.source or "direct", on,
        )

    inverse = _latest(db, org_id, quote, base, on)
    if inverse is not None and inverse.rate != 0:
        return RateQuote(
            base, quote, ONE / inverse.rate, inverse.effective_date,
            (base, quote), f"inverse of {quote}/{base}", on,
        )

    pivots = list(_PIVOTS)
    configured = db.execute(
        select(ExchangeRate.base_currency, ExchangeRate.quote_currency).where(
            ExchangeRate.org_id == org_id,
            ExchangeRate.effective_date <= on,
        )
    ).all()
    known = set(_PIVOTS)
    for row in configured:
        known.update(row)
    pivots.extend(sorted(known.difference(pivots)))

    for pivot in pivots:
        if pivot in {base, quote}:
            continue
        first = _latest(db, org_id, base, pivot, on)
        second = _latest(db, org_id, pivot, quote, on)
        if first is None or second is None:
            continue
        effective = min(first.effective_date, second.effective_date)
        return RateQuote(
            base,
            quote,
            first.rate * second.rate,
            effective,
            (base, pivot, quote),
            "cross rate",
            on,
        )

    raise ValidationError(
        f"No FX rate for {base}/{quote} effective on or before {on.isoformat()}. "
        "Configure a direct, inverse or cross rate first."
    )


def convert(
    db: Session,
    org_id: UUID,
    amount: Any,
    base_currency: str,
    quote_currency: str,
    as_of: date | str | None = None,
) -> tuple[Decimal, RateQuote]:
    """Convert ``amount`` and return the rounded result plus the quote used."""
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("amount must be a decimal number") from exc
    if not value.is_finite():
        raise ValidationError("amount must be a finite decimal number")
    quote = resolve_rate(db, org_id, base_currency, quote_currency, as_of)
    return (value * quote.rate).quantize(CENT, rounding=ROUND_HALF_UP), quote


def rate_dict(rate: ExchangeRate) -> dict[str, Any]:
    return {
        "id": str(rate.id),
        "base_currency": rate.base_currency,
        "quote_currency": rate.quote_currency,
        "effective_date": rate.effective_date.isoformat(),
        "rate": float(rate.rate),
        "source": rate.source,
        "notes": rate.notes,
    }


__all__ = [
    "RateQuote",
    "convert",
    "list_rates",
    "normalize_code",
    "rate_dict",
    "resolve_rate",
    "set_rate",
]
