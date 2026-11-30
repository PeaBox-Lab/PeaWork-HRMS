"""Generic, org-scoped, audited service layer for the expansion modules."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..domain import AuditAction, NotificationKind, Role
from ..models import Employee, Notification, User
from ..security import new_token
from ..services import audit
from ..services.errors import NotFoundError, ValidationError
from . import models as m
from .registry import MODULES as MODULE_SPECS
from .registry import Field, ModuleSpec, get_spec

log = logging.getLogger("peawork.expansion")


def _coerce(spec_field: Field, value: Any) -> Any:
    if value is None or value == "":
        return None
    kind = spec_field.kind
    try:
        if kind in {"s", "t"}:
            result = str(value).strip()
            if spec_field.options and result not in spec_field.options:
                raise ValidationError(
                    f"{spec_field.title} must be one of: {', '.join(spec_field.options)}"
                )
            return result or None
        if kind == "i":
            return int(value)
        if kind == "f":
            return float(value)
        if kind == "m":
            return Decimal(str(value))
        if kind == "d":
            return date.fromisoformat(str(value)[:10])
        if kind == "dt":
            text = str(value).replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        if kind == "b":
            return str(value).lower() in {"1", "true", "yes", "on"}
        if kind == "j":
            return json.loads(value) if isinstance(value, str) else value
        if kind == "u":
            return UUID(str(value))
    except (ValueError, TypeError, InvalidOperation, json.JSONDecodeError) as exc:
        raise ValidationError(f"Invalid value for {spec_field.title}: {value}") from exc
    raise ValidationError(f"Unsupported field type for {spec_field.title}")


def _validate_payload(
    spec: ModuleSpec, payload: dict[str, Any], *, creating: bool
) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    allowed = {item.name: item for item in spec.fields}
    for name, value in payload.items():
        if name in {"org_id", "id", "created_at", "updated_at"} or name not in allowed:
            continue
        cleaned[name] = _coerce(allowed[name], value)
    if creating:
        for item in spec.fields:
            if item.required and cleaned.get(item.name) in (None, ""):
                raise ValidationError(f"{item.title} is required")
    return cleaned


def _report_roles(user: User) -> set[str]:
    roles = {user.role.value}
    if user.role in {Role.ADMIN, Role.SUPER_ADMIN}:
        roles.update({Role.ADMIN.value, Role.SUPER_ADMIN.value})
    return roles


def _can_manage(spec: ModuleSpec, user: User) -> bool:
    roles = _report_roles(user)
    return bool(roles & {role.value for role in spec.roles})


def _user_employee_id(db: Session, user: User) -> UUID | None:
    """Resolve the employee record linked to a user, including email fallback."""
    if user.employee_id:
        return user.employee_id
    return db.scalar(
        select(Employee.id).where(
            Employee.org_id == user.org_id, Employee.work_email == user.email
        )
    )


def _team_employee_ids(db: Session, user: User) -> set[UUID]:
    employee_id = _user_employee_id(db, user)
    if not employee_id:
        return set()
    return set(db.scalars(select(Employee.id).where(Employee.manager_id == employee_id)).all())


def _visible(db: Session, spec: ModuleSpec, user: User) -> Any:
    """Return a SQLAlchemy filter restricting records to what the user may see."""
    base = spec.model.org_id == user.org_id
    if _can_manage(spec, user) or user.role == Role.AUDITOR:
        return base
    employee_field = getattr(spec.model, spec.employee_field, None)
    if spec.self_service and employee_field is not None:
        own = {resolved} if (resolved := _user_employee_id(db, user)) else set()
        if user.role == Role.MANAGER:
            own |= _team_employee_ids(db, user)
        return base & employee_field.in_(own) if own else base & (employee_field.is_(None))
    return base & (spec.model.id < 0)  # no access


def list_records(
    db: Session,
    spec: ModuleSpec,
    user: User,
    *,
    search: str = "",
    status: str = "",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Any], int]:
    filt = _visible(db, spec, user)
    if status:
        filt = filt & (spec.model.status == status)
    if search:
        terms = []
        for item in spec.fields:
            column = getattr(spec.model, item.name, None)
            if column is not None and item.kind in {"s", "t"}:
                terms.append(column.ilike(f"%{search}%"))
        if terms:
            filt = filt & or_(*terms)
    total = int(db.scalar(select(func.count()).select_from(spec.model).where(filt)) or 0)
    rows = list(
        db.scalars(
            select(spec.model)
            .where(filt)
            .order_by(spec.model.created_at.desc(), spec.model.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return rows, total


def get_record(db: Session, spec: ModuleSpec, record_id: int, user: User) -> Any:
    row = db.scalar(
        select(spec.model).where(spec.model.id == record_id, spec.model.org_id == user.org_id)
    )
    if row is None:
        raise NotFoundError(f"{spec.label} record not found")
    allowed = _visible(db, spec, user)
    if not db.scalar(select(spec.model.id).where(spec.model.id == record_id).where(allowed)):
        raise NotFoundError(f"{spec.label} record not found")
    return row


def _record_title(spec: ModuleSpec, row: Any) -> str:
    for item in spec.fields:
        if item.kind in {"s", "t"} and getattr(row, item.name, None):
            return str(getattr(row, item.name))
    return f"{spec.label} #{getattr(row, 'id', '?')}"


def _notify(db: Session, employee_id: UUID | None, title: str, link: str, org_id: UUID) -> None:
    """Notify the user linked to an employee record (not the employee UUID)."""
    if not employee_id:
        return
    recipient = db.scalar(
        select(User).where(User.employee_id == employee_id, User.org_id == org_id)
    )
    if recipient:
        db.add(
            Notification(
                org_id=org_id,
                user_id=recipient.id,
                kind=NotificationKind.ACTION,
                title=title[:160],
                body="An HR workflow needs your attention.",
                link=link,
            )
        )


APPROVER_ROLES = frozenset({Role.ADMIN, Role.SUPER_ADMIN, Role.HR, Role.MANAGER})

# Fields owned by the workflow engine, not by self-service users.
SYSTEM_FIELDS = frozenset({
    "approved_by", "approved_at", "reimbursed_on", "resolved_at", "closed_at",
    "signed_at", "signed_name", "sent_at", "accepted_at", "consented_at",
    "key_hash", "secret_hash", "prefix", "last_used_at", "last_delivery_at",
    "last_run_at", "attempts", "delivered_at", "error", "fulfilled_at",
    "generated_by", "submitted_at", "decision", "decided_at",
})

# Statuses that represent an approval decision rather than a submission.
DECISION_STATES = frozenset({
    "approved", "rejected", "declined", "hired", "accepted", "reimbursed",
    "fulfilled", "resolved", "escalated",
})


def _can_approve(user: User) -> bool:
    return user.role in APPROVER_ROLES


def _may_decide(db: Session, task: m.ApprovalTask, user: User) -> bool:
    if user.role in {Role.ADMIN, Role.SUPER_ADMIN, Role.HR}:
        return True
    employee_id = _user_employee_id(db, user)
    return employee_id is not None and task.assignee_id == employee_id


def list_approvals(db: Session, user: User, *, mine: bool = False) -> list[m.ApprovalTask]:
    """Pending approvals the user is allowed to action."""
    query = select(m.ApprovalTask).where(
        m.ApprovalTask.org_id == user.org_id, m.ApprovalTask.status == "pending"
    )
    if mine or not _can_approve(user):
        employee_id = _user_employee_id(db, user)
        query = query.where(
            m.ApprovalTask.assignee_id == employee_id if employee_id else m.ApprovalTask.id < 0
        )
    return list(db.scalars(query.order_by(m.ApprovalTask.created_at.desc())).all())


def _guard_self_service_fields(
    spec: ModuleSpec, values: dict[str, Any], user: User, *, creating: bool
) -> None:
    """Prevent self-service users from forging workflow-owned data."""
    if _can_manage(spec, user):
        return
    protected = set(SYSTEM_FIELDS) | {spec.employee_field}
    if creating:
        protected.add("status")
    forbidden = sorted(set(values) & protected)
    if forbidden:
        raise ValidationError(
            "You may not set system-managed fields: " + ", ".join(forbidden)
        )


def create_record(
    db: Session,
    spec: ModuleSpec,
    payload: dict[str, Any],
    user: User,
    request: Any = None,
) -> Any:
    if not (_can_manage(spec, user) or spec.self_service):
        raise ValidationError("You may not create records in this module")
    values = _validate_payload(spec, payload, creating=True)
    _guard_self_service_fields(spec, values, user, creating=True)
    row = spec.model(org_id=user.org_id, **values)
    if spec.self_service and not _can_manage(spec, user):
        employee_field = getattr(row, spec.employee_field, None)
        employee_id = _user_employee_id(db, user)
        if employee_field is None and employee_id:
            setattr(row, spec.employee_field, employee_id)
    db.add(row)
    db.flush()
    audit.record(
        db,
        actor=user,
        action=AuditAction.CREATE,
        entity_type=spec.key,
        entity_id=row.id,
        details={"title": _record_title(spec, row)},
        request=request,
    )
    dispatch_event(
        db,
        f"{spec.key}.created",
        {"id": row.id, "module": spec.key, "org_id": str(user.org_id)},
    )
    return row


def update_record(
    db: Session,
    spec: ModuleSpec,
    row: Any,
    payload: dict[str, Any],
    user: User,
    request: Any = None,
) -> Any:
    if not _can_manage(spec, user) and not (
        spec.self_service
        and getattr(row, spec.employee_field, None) == _user_employee_id(db, user)
    ):
        raise ValidationError("You may not edit this record")
    values = _validate_payload(spec, payload, creating=False)
    _guard_self_service_fields(spec, values, user, creating=False)
    target_status = values.pop("status", None)
    if target_status and target_status != getattr(row, "status", None):
        _apply_transition(db, spec, row, target_status, user, request)
    for name, value in values.items():
        setattr(row, name, value)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type=spec.key,
        entity_id=row.id,
        details={"fields": sorted(values)},
        request=request,
    )
    return row


def delete_record(
    db: Session, spec: ModuleSpec, row: Any, user: User, request: Any = None
) -> None:
    if not _can_manage(spec, user):
        raise ValidationError("You may not delete records in this module")
    audit.record(
        db,
        actor=user,
        action=AuditAction.DELETE,
        entity_type=spec.key,
        entity_id=row.id,
        details={"title": _record_title(spec, row)},
        request=request,
    )
    db.delete(row)
    db.flush()


def _create_approval_task(
    db: Session, spec: ModuleSpec, row: Any, user: User, to_status: str
) -> None:
    requester_id = getattr(row, spec.employee_field, None) or _user_employee_id(db, user)
    assignee_id = None
    if requester_id:
        manager = db.scalar(select(Employee).where(Employee.id == requester_id))
        if manager and manager.manager_id:
            assignee_id = manager.manager_id
    task = m.ApprovalTask(
        org_id=user.org_id,
        module_key=spec.key,
        record_id=row.id,
        title=f"{spec.label}: {_record_title(spec, row)}",
        requester_id=requester_id,
        assignee_id=assignee_id,
        status="pending",
    )
    db.add(task)
    db.flush()
    _notify(
        db,
        assignee_id,
        f"Approval requested: {spec.label}",
        f"/modules/{spec.key}/{row.id}",
        user.org_id,
    )


def _apply_transition(
    db: Session,
    spec: ModuleSpec,
    row: Any,
    to_status: str,
    user: User,
    request: Any = None,
) -> Any:
    current = str(getattr(row, spec.status_field, "") or "")
    allowed = spec.transitions.get(current, ())
    if to_status not in allowed:
        raise ValidationError(f"Cannot move from '{current}' to '{to_status}' in {spec.label}")
    setattr(row, spec.status_field, to_status)
    if to_status == "approved" and hasattr(row, "approved_at"):
        row.approved_at = datetime.now(timezone.utc)
        if hasattr(row, "approved_by"):
            row.approved_by = _user_employee_id(db, user)
    if to_status in {"reimbursed", "completed"} and hasattr(row, "reimbursed_on"):
        row.reimbursed_on = date.today()
    if to_status in {"fulfilled", "resolved", "closed", "completed"} and hasattr(row, "resolved_at"):
        row.resolved_at = datetime.now(timezone.utc)
    if hasattr(row, "closed_at") and to_status == "closed":
        row.closed_at = datetime.now(timezone.utc)
    if hasattr(row, "signed_at") and to_status == "signed":
        row.signed_at = datetime.now(timezone.utc)
        if hasattr(row, "signed_name"):
            row.signed_name = user.full_name
    if hasattr(row, "sent_at") and to_status == "sent":
        row.sent_at = datetime.now(timezone.utc)
    if hasattr(row, "accepted_at") and to_status == "accepted":
        row.accepted_at = datetime.now(timezone.utc)
    if hasattr(row, "consented_at") and to_status == "active" and getattr(row, "consented", False):
        row.consented_at = datetime.now(timezone.utc)
    if to_status in spec.approval_states:
        _create_approval_task(db, spec, row, user, to_status)
    action = (
        AuditAction.APPROVE
        if to_status in {"approved", "fulfilled", "resolved"}
        else AuditAction.REJECT
        if to_status in {"rejected", "declined"}
        else AuditAction.UPDATE
    )
    audit.record(
        db,
        actor=user,
        action=action,
        entity_type=spec.key,
        entity_id=row.id,
        details={"from": current, "to": to_status},
        request=request,
    )
    dispatch_event(
        db,
        f"{spec.key}.{to_status}",
        {
            "id": row.id,
            "module": spec.key,
            "status": to_status,
            "org_id": str(user.org_id),
        },
    )
    return row


def transition_record(
    db: Session,
    spec: ModuleSpec,
    row: Any,
    to_status: str,
    user: User,
    request: Any = None,
) -> Any:
    if not (_can_manage(spec, user) or spec.self_service):
        raise ValidationError("You may not change this record")
    if not _can_manage(spec, user) and to_status in DECISION_STATES:
        raise ValidationError("Only a manager or HR user may make this decision")
    return _apply_transition(db, spec, row, to_status, user, request)


def decide_approval(
    db: Session, task: m.ApprovalTask, decision: str, user: User, request: Any = None
) -> m.ApprovalTask:
    if decision not in {"approved", "rejected"}:
        raise ValidationError("Decision must be approved or rejected")
    if task.status != "pending":
        raise ValidationError("This approval has already been decided")
    if not _may_decide(db, task, user):
        raise ValidationError("You may not decide this approval")
    spec = get_spec(task.module_key)
    row = db.scalar(
        select(spec.model).where(spec.model.id == task.record_id, spec.model.org_id == user.org_id)
    )
    if row is None:
        raise NotFoundError("Linked record not found")
    _apply_transition(db, spec, row, decision, user, request)
    task.status = decision
    task.decision = decision
    task.decided_at = datetime.now(timezone.utc)
    audit.record(
        db,
        actor=user,
        action=AuditAction.APPROVE if decision == "approved" else AuditAction.REJECT,
        entity_type="approval_task",
        entity_id=task.id,
        details={"module": spec.key, "record_id": task.record_id},
        request=request,
    )
    _notify(
        db,
        task.requester_id,
        f"Your {spec.label} request was {decision}",
        f"/modules/{spec.key}/{task.record_id}",
        user.org_id,
    )
    return task


def dispatch_event(db: Session, event: str, payload: dict[str, Any]) -> None:
    """Best-effort webhook delivery; failures are recorded, never raised."""
    raw_org = payload.get("org_id")
    if not raw_org:
        return
    try:
        org_id = raw_org if isinstance(raw_org, UUID) else UUID(str(raw_org))
    except ValueError:
        return
    endpoints = db.scalars(
        select(m.WebhookEndpoint).where(
            m.WebhookEndpoint.org_id == org_id,
            m.WebhookEndpoint.status == "active",
        )
    ).all()
    if not endpoints:
        return
    settings = get_settings()
    body = json.dumps({"event": event, "data": payload}, default=str, sort_keys=True).encode()
    signature = hmac.new(settings.secret_key.encode(), body, hashlib.sha256).hexdigest()
    for endpoint in endpoints:
        events = endpoint.events or []
        if isinstance(events, str):
            try:
                events = json.loads(events)
            except json.JSONDecodeError:
                events = []
        if events and event not in events and event.split(".", 1)[0] + ".*" not in events:
            continue
        delivery = m.WebhookDelivery(
            org_id=endpoint.org_id,
            endpoint_id=endpoint.id,
            event=event,
            payload=payload,
            status="pending",
            attempts=0,
        )
        db.add(delivery)
        db.flush()
        try:
            response = httpx.post(
                endpoint.url,
                content=body,
                headers={
                    "content-type": "application/json",
                    "x-peawork-event": event,
                    "x-peawork-signature": signature,
                },
                timeout=5.0,
            )
            delivery.status = "delivered" if response.is_success else "failed"
            delivery.error = None if response.is_success else f"HTTP {response.status_code}"
            if response.is_success:
                delivery.delivered_at = datetime.now(timezone.utc)
                endpoint.last_delivery_at = delivery.delivered_at
        except httpx.HTTPError as exc:
            delivery.status = "failed"
            delivery.error = str(exc)[:500]
        delivery.attempts = 1
    log.debug("dispatched %s to %d endpoint(s)", event, len(endpoints))


def create_api_key(db: Session, name: str, scopes: list[str], user: User) -> tuple[Any, str]:
    """Create a hashed API key and return (record, plaintext value shown once)."""
    value = new_token()
    prefix = value[:8]
    row = m.ApiKey(
        org_id=user.org_id,
        name=name,
        key_hash=hashlib.sha256(value.encode()).hexdigest(),
        prefix=prefix,
        scopes=scopes,
    )
    db.add(row)
    db.flush()
    audit.record(
        db, actor=user, action=AuditAction.CREATE, entity_type="api_key", entity_id=row.id,
        details={"name": name}, request=None,
    )
    return row, value


def summary(db: Session, user: User) -> dict[str, Any]:
    """Cross-module counts for the analytics dashboard."""
    result: dict[str, Any] = {"modules": {}, "approvals_pending": 0}
    for spec in MODULE_SPECS:
        count = int(
            db.scalar(
                select(func.count())
                .select_from(spec.model)
                .where(_visible(db, spec, user))
            )
            or 0
        )
        result["modules"][spec.key] = {"label": spec.label, "total": count}
        if hasattr(spec.model, "status"):
            by_status = db.execute(
                select(spec.model.status, func.count())
                .where(spec.model.org_id == user.org_id)
                .group_by(spec.model.status)
            ).all()
            result["modules"][spec.key]["by_status"] = {str(k): int(v) for k, v in by_status}
    result["approvals_pending"] = int(
        db.scalar(
            select(func.count()).select_from(m.ApprovalTask).where(
                m.ApprovalTask.org_id == user.org_id, m.ApprovalTask.status == "pending"
            )
        )
        or 0
    )
    return result
