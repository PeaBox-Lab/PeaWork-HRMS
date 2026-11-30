"""Versioned REST API for all v3 expansion modules (``/api/v2``)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..models import User
from ..services.errors import NotFoundError
from . import models as m
from . import service
from .registry import CATEGORIES, MODULES, BY_KEY, get_spec

router = APIRouter(prefix="/api/v2", tags=["v2"], dependencies=[Depends(csrf_guard)])


def _serialize(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _serialize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(item) for item in value]
    return value


def _row(row: Any) -> dict[str, Any]:
    result = {
        column.name: _serialize(getattr(row, column.name))
        for column in row.__table__.columns
    }
    # Never expose stored credential hashes through the generic API.
    for secret in ("key_hash", "secret_hash"):
        if secret in result and result[secret] is not None:
            result[secret] = "***"
    return result


def _spec_or_404(key: str):
    spec = BY_KEY.get(key)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Unknown module: {key}")
    return spec


@router.get("/modules")
def module_catalog(user: User = Depends(require_user())):
    return {
        "categories": list(CATEGORIES),
        "modules": [
            {
                "key": spec.key,
                "label": spec.label,
                "category": spec.category,
                "phase": spec.phase,
                "description": spec.description,
                "self_service": spec.self_service,
                "states": list(spec.states),
                "fields": [
                    {
                        "name": item.name,
                        "label": item.title,
                        "kind": item.kind,
                        "required": item.required,
                        "options": list(item.options) if item.options else None,
                    }
                    for item in spec.fields
                ],
            }
            for spec in MODULES
        ],
    }


@router.get("/analytics/summary")
def analytics_summary(db: Session = Depends(get_db), user: User = Depends(require_user())):
    return service.summary(db, user)


@router.get("/approvals")
def approvals(
    mine: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    tasks = service.list_approvals(db, user, mine=mine)
    return {"items": [_row(task) for task in tasks], "total": len(tasks)}


@router.post("/approvals/{task_id}/decide")
def decide_approval(
    task_id: int,
    decision: str = Body(embed=True),
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    task = db.scalar(
        select(m.ApprovalTask).where(
            m.ApprovalTask.id == task_id, m.ApprovalTask.org_id == user.org_id
        )
    )
    if task is None:
        raise NotFoundError("Approval task not found")
    service.decide_approval(db, task, decision, user, request)
    return {"detail": f"Approval {decision}", "task": _row(task)}


@router.post("/api-keys", status_code=201)
def issue_api_key(
    name: str = Body(...),
    scopes: list[str] = Body(default_factory=list),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = get_spec("api_keys")
    if not service._can_manage(spec, user):
        raise HTTPException(status_code=403, detail="Administrator role required")
    row, plaintext = service.create_api_key(db, name, scopes, user)
    return {**_row(row), "key": plaintext}


@router.get("/{key}")
def list_module_records(
    key: str,
    search: str = "",
    status: str = "",
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    rows, total = service.list_records(
        db, spec, user, search=search, status=status, limit=limit, offset=offset
    )
    return {"items": [_row(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.post("/{key}", status_code=201)
def create_module_record(
    key: str,
    payload: dict[str, Any] = Body(default_factory=dict),
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    row = service.create_record(db, spec, payload, user, request)
    return _row(row)


@router.get("/{key}/{record_id}")
def get_module_record(
    key: str,
    record_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    return _row(service.get_record(db, spec, record_id, user))


@router.patch("/{key}/{record_id}")
def update_module_record(
    key: str,
    record_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    row = service.get_record(db, spec, record_id, user)
    return _row(service.update_record(db, spec, row, payload, user, request))


@router.delete("/{key}/{record_id}", status_code=204)
def delete_module_record(
    key: str,
    record_id: int,
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    row = service.get_record(db, spec, record_id, user)
    service.delete_record(db, spec, row, user, request)
    return None


@router.post("/{key}/{record_id}/transition")
def transition_module_record(
    key: str,
    record_id: int,
    to_status: str = Body(embed=True),
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = _spec_or_404(key)
    row = service.get_record(db, spec, record_id, user)
    return _row(service.transition_record(db, spec, row, to_status, user, request))
