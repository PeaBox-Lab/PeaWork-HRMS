"""Opt-in application of region-pack defaults to an organisation.

Applying a pack seeds the two areas that core HR actually consumes — statutory
leave entitlement and public holidays — and can optionally align the
organisation's country, currency and timezone.  Payroll tax bands remain in
versioned statutory rules so this never silently replaces reviewed rates.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import AuditAction
from ..services import audit
from ..models import Holiday, LeaveType, Organization
from .models import RegionPack
from .service import generate_public_holidays, get_region


def apply_region_pack(
    db: Session,
    org: Organization,
    code: str,
    *,
    year: int | None = None,
    update_org: bool = False,
    actor: Any = None,
) -> dict[str, Any]:
    """Apply a pack and return a summary of what changed."""
    pack = get_region(code)
    if pack is None:
        raise ValueError(f"Unknown region: {code}")

    summary: dict[str, Any] = {
        "code": pack.code,
        "country": pack.name,
        "currency": pack.currency,
        "leave_type_created": 0,
        "leave_type_updated": 0,
        "holidays_created": 0,
        "holidays_skipped": 0,
        "org_updated": False,
        "notes": list(pack.statutory_notes),
    }

    if update_org:
        org.country_code = pack.code
        org.currency = pack.currency
        org.timezone = pack.timezone
        summary["org_updated"] = True

    entitlement = Decimal(pack.leave.annual_days)
    if entitlement > 0:
        leave_type = db.scalar(
            select(LeaveType).where(LeaveType.org_id == org.id, LeaveType.code == "EL")
        )
        if leave_type is None:
            leave_type = db.scalar(
                select(LeaveType).where(LeaveType.org_id == org.id, LeaveType.code == "AL")
            )
        if leave_type is None:
            db.add(
                LeaveType(
                    org_id=org.id,
                    name="Annual Leave",
                    code="AL",
                    annual_entitlement=entitlement,
                    carry_forward_limit=Decimal("0"),
                )
            )
            summary["leave_type_created"] = 1
        else:
            leave_type.annual_entitlement = entitlement
            leave_type.active = True
            summary["leave_type_updated"] = 1
    else:
        summary["notes"].append(
            "No statutory paid leave; configure a company PTO policy instead."
        )

    today = date.today()
    years = (year or today.year, (year or today.year) + 1)
    existing_dates = set(
        db.scalars(select(Holiday.holiday_date).where(Holiday.org_id == org.id)).all()
    )
    for holiday_year in years:
        for item in generate_public_holidays(pack, holiday_year):
            resolved = date.fromisoformat(item["date"])
            if resolved in existing_dates:
                summary["holidays_skipped"] += 1
                continue
            db.add(
                Holiday(
                    org_id=org.id,
                    holiday_date=resolved,
                    name=item["name"][:120],
                    location="All",
                    optional=False,
                )
            )
            existing_dates.add(resolved)
            summary["holidays_created"] += 1

    db.flush()
    audit.record(
        db,
        actor=actor,
        action=AuditAction.UPDATE,
        entity_type="region_pack",
        entity_id=org.id,
        details=summary,
        org_id=org.id,
    )
    return summary
