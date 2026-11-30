"""Billing & subscription management for PeaWork HRMS (commercial SaaS path).

Plans and limit checks are pure functions; subscription state is persisted in
the ``subscriptions`` table (one row per organisation).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Subscription

METRIC_FIELDS = {
    "users": "users",
    "storage_mb": "storage_mb",
    "api_calls_today": "api_calls_today",
    "api_calls_per_day": "api_calls_today",
}


@dataclass
class Plan:
    """Subscription plan definition."""

    code: str
    name: str
    price_monthly: Decimal
    price_annual: Decimal | None
    currency: str
    limits: dict[str, int]  # users, storage_mb, api_calls_per_day
    features: list[str]


DEFAULT_PLANS: dict[str, Plan] = {
    "free": Plan(
        code="free",
        name="Free",
        price_monthly=Decimal("0"),
        price_annual=None,
        currency="INR",
        limits={"users": 10, "storage_mb": 100, "api_calls_per_day": 1000},
        features=["core_hr", "leave", "documents"],
    ),
    "starter": Plan(
        code="starter",
        name="Starter",
        price_monthly=Decimal("999"),
        price_annual=Decimal("9999"),
        currency="INR",
        limits={"users": 50, "storage_mb": 1000, "api_calls_per_day": 10000},
        features=["core_hr", "leave", "documents", "payroll", "attendance", "talent"],
    ),
    "pro": Plan(
        code="pro",
        name="Professional",
        price_monthly=Decimal("4999"),
        price_annual=Decimal("49999"),
        currency="INR",
        limits={"users": 200, "storage_mb": 5000, "api_calls_per_day": 50000},
        features=["core_hr", "leave", "documents", "payroll", "attendance", "talent", "analytics", "sso", "api"],
    ),
    "enterprise": Plan(
        code="enterprise",
        name="Enterprise",
        price_monthly=Decimal("19999"),
        price_annual=Decimal("199999"),
        currency="INR",
        limits={"users": 2000, "storage_mb": 50000, "api_calls_per_day": 200000},
        features=["core_hr", "leave", "documents", "payroll", "attendance", "talent", "analytics", "sso", "api", "custom_integrations", "dedicated_support"],
    ),
}


@dataclass
class Usage:
    """Current usage for a tenant."""

    tenant_id: str
    plan_code: str
    users: int = 0
    storage_mb: int = 0
    api_calls_today: int = 0
    last_reset: str = ""  # date ISO


def get_plan(code: str) -> Plan | None:
    return DEFAULT_PLANS.get(code)


def list_plans() -> list[Plan]:
    return list(DEFAULT_PLANS.values())


def check_limit(usage: Usage, metric: str) -> tuple[bool, int, int]:
    """Return ``(within_limit, current, limit)`` for a plan metric."""
    plan = get_plan(usage.plan_code)
    if not plan:
        return False, 0, 0
    field = METRIC_FIELDS.get(metric, metric)
    # Plan limits use ``api_calls_per_day`` while usage stores the current
    # count as ``api_calls_today``; both names must resolve to the same limit.
    plan_metric = "api_calls_per_day" if field == "api_calls_today" else field
    limit = int(plan.limits.get(plan_metric, 0))
    current = int(getattr(usage, field, 0) or 0)
    return current < limit, current, limit


def is_overage(usage: Usage) -> dict[str, Any]:
    overages: dict[str, Any] = {}
    for metric in ("users", "storage_mb", "api_calls_per_day"):
        ok, current, limit = check_limit(usage, metric)
        if not ok:
            overages[metric] = {"current": current, "limit": limit, "overage": current - limit}
    return {"has_overage": bool(overages), "details": overages}


def format_usage(usage: Usage) -> dict[str, Any]:
    plan = get_plan(usage.plan_code)
    return {
        "tenant_id": usage.tenant_id,
        "plan": usage.plan_code,
        "plan_name": plan.name if plan else "Unknown",
        "limits": plan.limits if plan else {},
        "features": plan.features if plan else [],
        "current": {
            "users": usage.users,
            "storage_mb": usage.storage_mb,
            "api_calls_today": usage.api_calls_today,
        },
        "overage": is_overage(usage),
    }


# ---------------------------------------------------------------------------
# Persisted subscriptions
# ---------------------------------------------------------------------------

def usage_from_model(row: Subscription) -> Usage:
    return Usage(
        tenant_id=str(row.org_id),
        plan_code=row.plan_code,
        users=int(row.users),
        storage_mb=int(row.storage_mb),
        api_calls_today=int(row.api_calls_today),
        last_reset=row.last_reset.isoformat() if row.last_reset else "",
    )


def get_subscription(db: Session, org_id: UUID, *, create: bool = True) -> Subscription | None:
    row = db.scalar(select(Subscription).where(Subscription.org_id == org_id))
    if row is None and create:
        settings = get_settings()
        plan_code = settings.billing_default_plan
        if plan_code not in DEFAULT_PLANS:
            plan_code = "free"
        row = Subscription(
            org_id=org_id,
            plan_code=plan_code,
            status="active",
            last_reset=date.today(),
        )
        if settings.billing_trial_days:
            row.trial_ends_at = datetime.now(timezone.utc) + timedelta(days=settings.billing_trial_days)
        db.add(row)
        db.flush()
        _emit_metrics([row])
    return row


def set_subscription_plan(db: Session, org_id: UUID, plan_code: str) -> Subscription:
    if plan_code not in DEFAULT_PLANS:
        raise ValueError(f"Unknown plan: {plan_code}")
    row = get_subscription(db, org_id)
    assert row is not None
    row.plan_code = plan_code
    row.updated_at = datetime.now(timezone.utc)
    db.flush()
    _emit_metrics([row])
    return row


def increment_subscription_usage(
    db: Session, org_id: UUID, metric: str, amount: int = 1
) -> Subscription | None:
    field = METRIC_FIELDS.get(metric)
    if field is None or amount <= 0:
        return None
    row = get_subscription(db, org_id)
    assert row is not None
    if field == "api_calls_today" and row.last_reset != date.today():
        row.api_calls_today = 0
        row.last_reset = date.today()
    setattr(row, field, int(getattr(row, field)) + int(amount))
    db.flush()
    _emit_metrics([row])
    return row


def reset_daily_counters(db: Session | None = None) -> int:
    """Reset stale API counters.  Returns the number of rows reset."""
    if db is None:
        # Legacy in-memory path kept for callers that have no DB session.
        today = date.today().isoformat()
        changed = 0
        for usage in _SUBSCRIPTIONS.values():
            if usage.last_reset != today:
                usage.api_calls_today = 0
                usage.last_reset = today
                changed += 1
        return changed
    today = date.today()
    rows = db.scalars(select(Subscription).where(Subscription.last_reset != today)).all()
    for row in rows:
        row.api_calls_today = 0
        row.last_reset = today
    if rows:
        db.flush()
    return len(rows)


def _emit_metrics(rows: list[Subscription] | None = None) -> None:
    from .metrics import BILLING_OVERAGE, BILLING_PLANS_TOTAL, BILLING_USAGE

    BILLING_PLANS_TOTAL.set(len(DEFAULT_PLANS))
    for row in rows or []:
        usage = usage_from_model(row)
        tenant = str(row.org_id)
        for metric in ("users", "storage_mb", "api_calls_today"):
            BILLING_USAGE.labels(tenant, metric).set(getattr(usage, metric))
        for metric, info in is_overage(usage)["details"].items():
            BILLING_OVERAGE.labels(tenant, metric).inc(int(info["overage"]))


# Deprecated in-memory helpers retained for backwards compatibility.
_SUBSCRIPTIONS: dict[str, Usage] = {}


def get_usage(tenant_id: str) -> Usage:
    if tenant_id not in _SUBSCRIPTIONS:
        _SUBSCRIPTIONS[tenant_id] = Usage(
            tenant_id=tenant_id,
            plan_code=get_settings().billing_default_plan,
            last_reset=date.today().isoformat(),
        )
    return _SUBSCRIPTIONS[tenant_id]


def set_plan(tenant_id: str, plan_code: str) -> Usage:
    usage = get_usage(tenant_id)
    if plan_code not in DEFAULT_PLANS:
        raise ValueError(f"Unknown plan: {plan_code}")
    usage.plan_code = plan_code
    return usage


def increment_usage(tenant_id: str, metric: str, amount: int = 1) -> Usage:
    usage = get_usage(tenant_id)
    field = METRIC_FIELDS.get(metric)
    if field:
        setattr(usage, field, int(getattr(usage, field)) + int(amount))
    return usage


__all__ = [
    "Plan",
    "Usage",
    "get_plan",
    "list_plans",
    "check_limit",
    "is_overage",
    "format_usage",
    "usage_from_model",
    "get_subscription",
    "set_subscription_plan",
    "increment_subscription_usage",
    "reset_daily_counters",
    "get_usage",
    "set_plan",
    "increment_usage",
    "DEFAULT_PLANS",
]
