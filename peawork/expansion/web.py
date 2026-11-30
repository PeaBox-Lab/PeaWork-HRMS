"""Server-rendered pages for the expansion modules."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..models import User
from ..services.errors import DomainError, ValidationError
from ..templating import render
from . import models as m
from . import service
from .registry import BY_KEY, CATEGORIES, MODULES

router = APIRouter(dependencies=[Depends(csrf_guard)])


async def _payload(request: Request) -> dict[str, str]:
    form = await request.form()
    return {
        key: str(value)
        for key, value in form.items()
        if key != "_csrf" and str(value) != ""
    }


def _module_context(db: Session, user: User, category: str | None = None) -> dict:
    counts: dict[str, int] = {}
    for spec in MODULES:
        counts[spec.key] = int(
            db.scalar(
                select(func.count())
                .select_from(spec.model)
                .where(spec.model.org_id == user.org_id)
            )
            or 0
        )
    grouped = [
        {
            "category": name,
            "modules": [spec for spec in MODULES if spec.category == name],
        }
        for name in CATEGORIES
        if category is None or category == name
    ]
    return {"grouped_modules": grouped, "counts": counts}


@router.get("/modules")
def modules_hub(
    request: Request,
    category: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return render(
        request,
        "modules/hub.html",
        **_module_context(db, user, category or None),
        selected_category=category,
    )


@router.get("/modules/{key}")
def module_list(
    key: str,
    request: Request,
    status: str = "",
    search: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = BY_KEY.get(key)
    if spec is None:
        return render(
            request, "error.html", status_code=404, code=404, message="Unknown module"
        )
    rows, total = service.list_records(db, spec, user, search=search, status=status, limit=100)
    return render(
        request,
        "modules/list.html",
        spec=spec,
        records=rows,
        total=total,
        status_filter=status,
        search=search,
        can_manage=service._can_manage(spec, user) or spec.self_service,
        can_delete=service._can_manage(spec, user),
    )


@router.post("/modules/{key}")
async def module_create(
    key: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = BY_KEY.get(key)
    if spec is None:
        return RedirectResponse("/modules?error=Unknown+module", status_code=303)
    try:
        row = service.create_record(db, spec, await _payload(request), user, request)
        message = f"{spec.label} created"
        return RedirectResponse(
            f"/modules/{key}/{row.id}?msg={quote(message)}", status_code=303
        )
    except (ValidationError, DomainError) as exc:
        return RedirectResponse(
            f"/modules/{key}?error={quote(str(exc))}", status_code=303
        )


@router.get("/modules/{key}/{record_id}")
def module_detail(
    key: str,
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = BY_KEY.get(key)
    if spec is None:
        return render(
            request, "error.html", status_code=404, code=404, message="Unknown module"
        )
    try:
        row = service.get_record(db, spec, record_id, user)
    except DomainError as exc:
        return render(
            request, "error.html", status_code=exc.status_code, code=exc.status_code,
            message=str(exc),
        )
    current = str(getattr(row, spec.status_field, "") or "")
    tasks = list(
        db.scalars(
            select(m.ApprovalTask).where(
                m.ApprovalTask.org_id == user.org_id,
                m.ApprovalTask.module_key == key,
                m.ApprovalTask.record_id == record_id,
            )
        ).all()
    )
    return render(
        request,
        "modules/detail.html",
        spec=spec,
        record=row,
        current_status=current,
        next_statuses=spec.transitions.get(current, ()),
        tasks=tasks,
        can_manage=service._can_manage(spec, user) or spec.self_service,
        can_delete=service._can_manage(spec, user),
    )


@router.post("/modules/{key}/{record_id}/transition")
async def module_transition(
    key: str,
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = BY_KEY.get(key)
    if spec is None:
        return RedirectResponse("/modules?error=Unknown+module", status_code=303)
    data = await _payload(request)
    try:
        row = service.get_record(db, spec, record_id, user)
        service.transition_record(db, spec, row, data.get("to_status", ""), user, request)
        return RedirectResponse(
            f"/modules/{key}/{record_id}?msg={quote('Status updated')}", status_code=303
        )
    except (ValidationError, DomainError) as exc:
        return RedirectResponse(
            f"/modules/{key}/{record_id}?error={quote(str(exc))}", status_code=303
        )


@router.post("/modules/{key}/{record_id}/delete")
def module_delete(
    key: str,
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    spec = BY_KEY.get(key)
    if spec is None:
        return RedirectResponse("/modules?error=Unknown+module", status_code=303)
    try:
        row = service.get_record(db, spec, record_id, user)
        service.delete_record(db, spec, row, user, request)
        return RedirectResponse(f"/modules/{key}?msg={quote('Record deleted')}", status_code=303)
    except (ValidationError, DomainError) as exc:
        return RedirectResponse(
            f"/modules/{key}?error={quote(str(exc))}", status_code=303
        )


@router.get("/approvals")
def approvals_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    tasks = service.list_approvals(db, user)
    return render(request, "modules/approvals.html", tasks=tasks)


@router.post("/approvals/{task_id}/decide")
async def approval_decide(
    task_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    data = await _payload(request)
    task = db.scalar(
        select(m.ApprovalTask).where(
            m.ApprovalTask.id == task_id, m.ApprovalTask.org_id == user.org_id
        )
    )
    if task is None:
        return RedirectResponse("/approvals?error=Approval+not+found", status_code=303)
    try:
        service.decide_approval(db, task, data.get("decision", ""), user, request)
        return RedirectResponse("/approvals?msg=Decision+recorded", status_code=303)
    except (ValidationError, DomainError) as exc:
        return RedirectResponse(f"/approvals?error={quote(str(exc))}", status_code=303)


@router.get("/analytics")
def analytics_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return render(request, "modules/analytics.html", analytics=service.summary(db, user))
