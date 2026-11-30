from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..domain import AuditAction, DocumentCategory, JobStatus, Role, TimesheetStatus
from ..models import (
    AuditEvent,
    BiometricDevice,
    Department,
    Employee,
    LeaveType,
    PayrollRun,
    Position,
    Shift,
    User,
    WorkSchedule,
)
from ..schemas import (
    AuditEventOut,
    DepartmentCreate,
    DepartmentOut,
    DocumentOut,
    EmployeeCreate,
    EmployeeOut,
    EmployeeUpdate,
    LeaveBalanceOut,
    LeaveDecision,
    LeaveRequestCreate,
    LeaveRequestOut,
    LeaveTypeOut,
    MeOut,
    OrganizationOut,
    Page,
    PasswordChange,
    PositionCreate,
    PositionOut,
    UserOut,
)
from ..services import audit
from ..services import lifecycle as lifecycle_service
from ..services.auth import change_password
from ..services.documents import (
    acknowledge_document,
    document_bytes,
    get_document,
    list_documents,
    save_document,
)
from ..services.employees import (
    create_employee,
    get_employee_for,
    list_employees,
    update_employee,
)
from ..services import loans as loans_service
from ..services import ytd as ytd_service
from ..services.errors import ConflictError, NotFoundError, ValidationError
from ..services.leave import (
    balances_for,
    cancel_leave,
    decide_leave,
    get_leave,
    list_leave_requests,
    request_leave,
)
from ..services import attendance as attendance_service
from ..services import calendar as calendar_service
from ..services import jobs as jobs_service
from ..services import payroll as payroll_service
from ..services import timesheets as timesheets_service
from ..services import talent as talent_service
from ..services import job_change as job_change_service
from ..services import journeys as journey_service
from ..services.errors import BulkImportError
from ..security import new_token, password_problems, verify_password

router = APIRouter(prefix="/api/v1", tags=["v1"], dependencies=[Depends(csrf_guard)])


@router.get("/health", tags=["meta"])
def api_health():
    return {"status": "ok"}


@router.get("/me", response_model=MeOut)
def me(
    request: Request,
    user: User = Depends(require_user(allow_password_change=True)),
):
    org = getattr(request.state, "org", None)
    return MeOut(
        **UserOut.model_validate(user).model_dump(),
        organization=OrganizationOut.model_validate(org) if org else None,
    )


@router.post("/me/password", status_code=204)
def change_my_password(
    payload: PasswordChange,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(allow_password_change=True)),
):
    if not verify_password(payload.current_password, user.password_hash):
        raise ValidationError("Current password is incorrect")
    problems = password_problems(payload.new_password)
    if problems:
        raise ValidationError("Password " + "; ".join(problems))
    change_password(db, user, payload.new_password)
    return None


@router.get("/billing/plans", tags=["billing"])
def billing_plans(user: User = Depends(require_user())):
    from ..billing import list_plans

    return {
        "items": [
            {
                "code": plan.code,
                "name": plan.name,
                "price_monthly": str(plan.price_monthly),
                "price_annual": str(plan.price_annual) if plan.price_annual else None,
                "currency": plan.currency,
                "limits": plan.limits,
                "features": plan.features,
            }
            for plan in list_plans()
        ]
    }


@router.get("/billing/usage", tags=["billing"])
def billing_usage(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    from ..billing import format_usage, get_subscription, usage_from_model

    row = get_subscription(db, user.org_id)
    assert row is not None
    return format_usage(usage_from_model(row))


@router.post("/billing/plan", tags=["billing"])
def billing_set_plan(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    from ..billing import set_subscription_plan

    plan_code = str(payload.get("plan_code") or "")
    try:
        row = set_subscription_plan(db, user.org_id, plan_code)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return {"plan": row.plan_code, "status": row.status}


@router.get("/employees", response_model=Page[EmployeeOut])
def api_employees(
    search: str = "",
    department_id: UUID | None = None,
    status: str = "",
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    employees, total = list_employees(
        db,
        user=user,
        search=search or None,
        department_id=department_id,
        status=status or None,
        limit=limit,
        offset=offset,
    )
    return Page(
        items=[EmployeeOut.model_validate(e) for e in employees],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/employees", response_model=EmployeeOut, status_code=201)
def api_employee_create(
    payload: EmployeeCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    employee = create_employee(
        db, org_id=user.org_id, actor=user, data=payload, request=request
    )
    return EmployeeOut.model_validate(employee)


@router.get("/employees/{employee_id}", response_model=EmployeeOut)
def api_employee(
    employee_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return EmployeeOut.model_validate(get_employee_for(db, user, employee_id))


@router.patch("/employees/{employee_id}", response_model=EmployeeOut)
def api_employee_update(
    employee_id: UUID,
    payload: EmployeeUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    employee = get_employee_for(db, user, employee_id)
    update_employee(db, actor=user, employee=employee, data=payload, request=request)
    return EmployeeOut.model_validate(employee)


@router.get("/departments", response_model=list[DepartmentOut])
def api_departments(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    from ..services import policy

    stmt = select(Department).where(Department.active.is_(True))
    org_ids = policy.visible_org_ids(user)
    if org_ids is not None:
        stmt = stmt.where(Department.org_id.in_(org_ids))
    return list(db.scalars(stmt.order_by(Department.name)).all())


@router.post("/departments", response_model=DepartmentOut, status_code=201)
def api_department_create(
    payload: DepartmentCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    if db.scalar(
        select(Department.id).where(
            Department.org_id == user.org_id, Department.code == payload.code
        )
    ):
        raise ConflictError(f"Department code {payload.code} already exists")
    department = Department(
        org_id=user.org_id,
        name=payload.name,
        code=payload.code,
        parent_id=payload.parent_id,
        manager_employee_id=payload.manager_employee_id,
        cost_center=payload.cost_center,
    )
    db.add(department)
    db.flush()
    audit.record(
        db,
        actor=user,
        action=AuditAction.CREATE,
        entity_type="department",
        entity_id=department.id,
        details={"code": department.code},
        request=request,
    )
    return DepartmentOut.model_validate(department)


@router.get("/positions", response_model=list[PositionOut])
def api_positions(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    from ..services import policy

    stmt = select(Position).where(Position.active.is_(True))
    org_ids = policy.visible_org_ids(user)
    if org_ids is not None:
        stmt = stmt.where(Position.org_id.in_(org_ids))
    return list(db.scalars(stmt.order_by(Position.title)).all())


@router.post("/positions", response_model=PositionOut, status_code=201)
def api_position_create(
    payload: PositionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    position = Position(
        org_id=user.org_id,
        title=payload.title,
        code=payload.code,
        department_id=payload.department_id,
        grade=payload.grade,
        level=payload.level,
    )
    db.add(position)
    db.flush()
    audit.record(
        db,
        actor=user,
        action=AuditAction.CREATE,
        entity_type="position",
        entity_id=position.id,
        details={"code": position.code},
        request=request,
    )
    return PositionOut.model_validate(position)


@router.get("/leave-types", response_model=list[LeaveTypeOut])
def api_leave_types(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    from ..services import policy

    stmt = select(LeaveType).where(LeaveType.active.is_(True))
    org_ids = policy.visible_org_ids(user)
    if org_ids is not None:
        stmt = stmt.where(LeaveType.org_id.in_(org_ids))
    return list(db.scalars(stmt).all())


@router.get("/leave/balances", response_model=list[LeaveBalanceOut])
def api_leave_balances(
    employee_id: UUID | None = None,
    year: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    target_id = employee_id or user.employee_id
    if target_id is None:
        raise ValidationError("No employee record is linked to this account")
    if employee_id and employee_id != user.employee_id:
        get_employee_for(db, user, employee_id)
    balances = balances_for(
        db, org_id=user.org_id, employee_id=target_id, year=year or date.today().year
    )
    return [LeaveBalanceOut.model_validate(balance) for balance in balances]


@router.get("/leave-requests", response_model=Page[LeaveRequestOut])
def api_leave_requests(
    status: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    leaves, total = list_leave_requests(
        db, actor=user, status=status or None, limit=limit, offset=offset
    )
    return Page(
        items=[LeaveRequestOut.model_validate(leave) for leave in leaves],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/leave-requests", response_model=LeaveRequestOut, status_code=201)
def api_leave_create(
    payload: LeaveRequestCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    leave = request_leave(db, actor=user, data=payload, request=request)
    return LeaveRequestOut.model_validate(leave)


@router.get("/leave-requests/{leave_id}", response_model=LeaveRequestOut)
def api_leave(
    leave_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return LeaveRequestOut.model_validate(get_leave(db, user, leave_id))


@router.post("/leave-requests/{leave_id}/decision", response_model=LeaveRequestOut)
def api_leave_decision(
    leave_id: UUID,
    payload: LeaveDecision,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.MANAGER)),
):
    leave = decide_leave(db, actor=user, leave_id=leave_id, decision=payload, request=request)
    return LeaveRequestOut.model_validate(leave)


@router.post("/leave-requests/{leave_id}/cancel", response_model=LeaveRequestOut)
def api_leave_cancel(
    leave_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return LeaveRequestOut.model_validate(
        cancel_leave(db, actor=user, leave_id=leave_id, request=request)
    )


@router.get("/documents", response_model=list[DocumentOut])
def api_documents(
    employee_id: UUID | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return list_documents(db, actor=user, employee_id=employee_id)


@router.post("/documents", response_model=DocumentOut, status_code=201)
def api_document_upload(
    request: Request,
    employee_id: UUID = Form(...),
    title: str = Form(...),
    category: DocumentCategory = Form(DocumentCategory.OTHER),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    document = save_document(
        db,
        actor=user,
        employee_id=employee_id,
        title=title,
        category=category,
        upload=file,
        request=request,
    )
    return DocumentOut.model_validate(document)


@router.get("/documents/{document_id}/download")
def api_document_download(
    document_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    document = get_document(db, actor=user, document_id=document_id)
    data = document_bytes(document)
    audit.record(
        db,
        actor=user,
        action=AuditAction.DOWNLOAD,
        entity_type="document",
        entity_id=document.id,
        details={"filename": document.filename},
        request=request,
    )
    return Response(
        content=data,
        media_type=document.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{document.filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/documents/{document_id}/acknowledge")
def api_acknowledge_document(
    document_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    """Acknowledge reading a document."""
    acknowledge_document(db, actor=user, document_id=document_id, request=request)
    return {"detail": "Document acknowledged"}


@router.get("/audit", response_model=Page[AuditEventOut])
def api_audit(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.AUDITOR)),
):
    from sqlalchemy import func

    stmt = select(AuditEvent).where(AuditEvent.org_id == user.org_id)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(
        db.scalars(stmt.order_by(AuditEvent.created_at.desc()).limit(limit).offset(offset)).all()
    )
    return Page(
        items=[AuditEventOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


# --- Payroll Components ---
@router.get("/pay-components", response_model=list[dict])
def api_pay_components(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    components = payroll_service.list_pay_components(db, user.org_id)
    return [
        {
            "id": str(c.id),
            "name": c.name,
            "code": c.code,
            "component_type": c.component_type.value,
            "is_taxable": c.is_taxable,
            "is_statutory": c.is_statutory,
            "default_amount": float(c.default_amount),
            "active": c.active,
        }
        for c in components
    ]


@router.post("/pay-components", status_code=201)
def api_pay_component_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    component = payroll_service.create_pay_component(
        db, org_id=user.org_id, actor=user, data=payload
    )
    return {"id": str(component.id), "detail": "Pay component created"}


# --- Compensation ---
@router.get("/employees/{employee_id}/compensation", response_model=dict)
def api_compensation(
    employee_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    comp = payroll_service.get_compensation(db, org_id=user.org_id, employee_id=employee_id)
    if not comp:
        return {"detail": "No compensation record found"}
    # Get components
    from ..models import CompensationComponent
    comp_components = db.scalars(
        select(CompensationComponent).where(CompensationComponent.compensation_id == comp.id)
    ).all()
    components_data = []
    for cc in comp_components:
        from ..models import PayComponent
        pc = db.get(PayComponent, cc.component_id)
        if pc:
            components_data.append({
                "id": str(cc.id),
                "component_id": str(pc.id),
                "component_name": pc.name,
                "component_type": pc.component_type.value,
                "amount": float(cc.amount),
                "effective_from": cc.effective_from.isoformat(),
            })
    return {
        "id": str(comp.id),
        "base_salary": float(comp.base_salary),
        "currency": comp.currency,
        "payroll_frequency": comp.payroll_frequency.value,
        "tax_regime": comp.tax_regime.value,
        "pay_scale": comp.pay_scale,
        "grade": comp.grade,
        "effective_from": comp.effective_from.isoformat(),
        "effective_to": comp.effective_to.isoformat() if comp.effective_to else None,
        "notes": comp.notes,
        "components": components_data,
    }


@router.post("/employees/{employee_id}/compensation", status_code=201)
def api_compensation_create(
    employee_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    comp = payroll_service.create_or_update_compensation(
        db, org_id=user.org_id, actor=user, employee_id=employee_id, data=payload
    )
    return {"id": str(comp.id), "detail": "Compensation saved"}


# --- Payroll Runs ---
@router.get("/payroll-runs", response_model=list[dict])
def api_payroll_runs(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    runs = payroll_service.list_payroll_runs(db, user.org_id)
    return [
        {
            "id": str(r.id),
            "name": r.name,
            "period_start": r.period_start.isoformat(),
            "period_end": r.period_end.isoformat(),
            "pay_date": r.pay_date.isoformat() if r.pay_date else None,
            "frequency": r.frequency.value,
            "currency": r.currency,
            "status": r.status.value,
            "total_gross": float(r.total_gross),
            "total_net": float(r.total_net),
            "frozen": bool(r.frozen),
            "finalized_at": r.finalized_at.isoformat() if r.finalized_at else None,
            "notes": r.notes,
        }
        for r in runs
    ]


@router.post("/payroll-runs", status_code=201)
def api_payroll_run_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.create_payroll_run(db, org_id=user.org_id, actor=user, data=payload)
    return {"id": str(run.id), "name": run.name, "detail": "Payroll run created"}


@router.post("/payroll-runs/{run_id}/process", status_code=200)
def api_payroll_run_process(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    payslips = payroll_service.generate_payslips(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"detail": f"Generated {len(payslips)} payslips", "payslip_count": len(payslips)}


@router.post("/payroll-runs/{run_id}/preview", status_code=200)
def api_payroll_run_preview(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    return payroll_service.preview_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)


@router.post("/payroll-runs/{run_id}/review", status_code=200)
def api_payroll_run_review(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.submit_payroll_run_for_review(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "status": run.status.value, "detail": "Payroll run submitted for review"}


@router.post("/payroll-runs/{run_id}/approve", status_code=200)
def api_payroll_run_approve(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.approve_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "status": run.status.value, "detail": "Payroll run approved"}


@router.post("/payroll-runs/{run_id}/finalize", status_code=200)
def api_payroll_run_finalize(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.finalize_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "status": run.status.value, "detail": "Payroll run finalized; payslips are immutable"}


@router.post("/payroll-runs/{run_id}/mark-paid", status_code=200)
def api_payroll_run_mark_paid(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.mark_paid_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "status": run.status.value, "detail": "Payroll run marked paid"}


@router.post("/payroll-runs/{run_id}/freeze", status_code=200)
def api_payroll_run_freeze(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.freeze_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "frozen": bool(run.frozen), "detail": "Payroll run frozen"}


@router.post("/payroll-runs/{run_id}/unfreeze", status_code=200)
def api_payroll_run_unfreeze(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    run = payroll_service.unfreeze_payroll_run(db, org_id=user.org_id, actor=user, run_id=run_id)
    return {"id": str(run.id), "frozen": bool(run.frozen), "detail": "Payroll run unfrozen"}


@router.get("/payroll-runs/{run_id}/variance", response_model=dict)
def api_payroll_run_variance(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    return payroll_service.payroll_run_variance(db, org_id=user.org_id, actor=user, run_id=run_id)


@router.get("/payroll-runs/{run_id}/bank-export", response_class=Response)
def api_payroll_bank_export(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    result = payroll_service.bank_export(db, org_id=user.org_id, actor=user, run_id=run_id)
    header = "employee_no,name,bank_name,account_number_masked,ifsc,net_pay,currency\n"
    body = "\n".join(
        ",".join(
            [
                str(row["employee_no"] or ""),
                f'"{row["name"] or ""}"',
                str(row["bank_name"] or ""),
                str(row["account_number_masked"] or ""),
                str(row["ifsc"] or ""),
                f'{row["net_pay"]:.2f}',
                row["currency"] or "",
            ]
        )
        for row in result["rows"]
    )
    csv = header + body + f"\nTOTAL,,,,{result['control_total']:.2f},{result['currency']}\n"
    return Response(content=csv, media_type="text/csv")


@router.get("/payroll-runs/{run_id}/accounting-export", response_model=dict)
def api_payroll_accounting_export(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    return payroll_service.accounting_export(db, org_id=user.org_id, actor=user, run_id=run_id)


@router.post("/loans", response_model=dict)
def api_loan_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    employee_id = payload.get("employee_id")
    data = {k: payload[k] for k in ("loan_type", "principal", "currency", "monthly_repayment",
                                      "next_repayment_due", "status", "notes") if k in payload}
    if payload.get("disbursed_amount") is not None:
        data["disbursed_amount"] = payload["disbursed_amount"]
    loan = loans_service.create_employee_loan(
        db, org_id=user.org_id, actor=user, employee_id=employee_id, data=data
    )
    return {"id": str(loan.id), "detail": "Loan created"}


@router.get("/loans", response_model=list[dict])
def api_loan_list(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    loans = loans_service.list_employee_loans(db, org_id=user.org_id)
    return [loans_service.loan_summary(l) for l in loans]


@router.get("/loans/{loan_id}", response_model=dict)
def api_loan_get(
    loan_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    loan = loans_service.get_employee_loan(db, org_id=user.org_id, loan_id=loan_id)
    return loans_service.loan_summary(loan)


@router.post("/loans/{loan_id}/disburse", response_model=dict)
def api_loan_disburse(
    loan_id: UUID,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    loan = loans_service.disburse_employee_loan(db, org_id=user.org_id, actor=user, loan_id=loan_id, data=payload)
    return {"id": str(loan.id), "detail": "Loan disbursed, off-cycle run created"}


@router.post("/loans/{loan_id}/repay", response_model=dict)
def api_loan_repay(
    loan_id: UUID,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    loan = loans_service.repay_employee_loan(db, org_id=user.org_id, actor=user, loan_id=loan_id, data=payload)
    return {"id": str(loan.id), "detail": "Repayment recorded"}


# --- YTD earnings/tax ledger ---

_YTD_READ_ROLES = (Role.ADMIN, Role.HR, Role.PAYROLL, Role.AUDITOR)


@router.get("/ytd", response_model=list[dict])
def api_ytd_list(
    tax_year: int | None = None,
    employee_id: UUID | None = None,
    currency: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(*_YTD_READ_ROLES)),
):
    return ytd_service.list_ytd(
        db,
        org_id=user.org_id,
        tax_year=tax_year,
        employee_id=employee_id,
        currency=currency,
    )


@router.get("/ytd/summary", response_model=list[dict])
def api_ytd_summary(
    tax_year: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(*_YTD_READ_ROLES)),
):
    return ytd_service.ytd_summary(db, org_id=user.org_id, tax_year=tax_year)


@router.get("/ytd/{employee_id}", response_model=list[dict])
def api_ytd_employee(
    employee_id: UUID,
    tax_year: int,
    currency: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(*_YTD_READ_ROLES)),
):
    return ytd_service.get_ytd(
        db, org_id=user.org_id, employee_id=employee_id, tax_year=tax_year, currency=currency
    )


@router.get("/ytd/{employee_id}/annual-totals", response_model=dict)
def api_ytd_annual_totals(
    employee_id: UUID,
    tax_year: int,
    currency: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(*_YTD_READ_ROLES)),
):
    return ytd_service.annual_totals_for_filing(
        db, org_id=user.org_id, employee_id=employee_id, tax_year=tax_year, currency=currency
    )


@router.post("/ytd/rebuild", response_model=dict)
def api_ytd_rebuild(
    payload: dict | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.PAYROLL)),
):
    payload = payload or {}
    tax_year = payload.get("tax_year")
    if tax_year is not None:
        try:
            tax_year = int(tax_year)
        except (TypeError, ValueError) as exc:
            raise ValidationError("tax_year must be an integer year") from exc
    return ytd_service.rebuild_org_ytd(db, user.org_id, tax_year=tax_year, actor=user)


@router.get("/payroll-runs/{run_id}/payslips", response_model=list[dict])
def api_payroll_payslips(
    run_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    run = db.get(PayrollRun, run_id)
    if not run or run.org_id != user.org_id:
        from ..services.errors import NotFoundError
        raise NotFoundError("Payroll run not found")

    from ..models import Payslip
    payslips = db.scalars(
        select(Payslip).where(Payslip.run_id == run_id)
    ).all()
    audit.record(
        db,
        actor=user,
        action=AuditAction.VIEW,
        entity_type="payroll_run_payslips",
        entity_id=run.id,
        details={"payslip_count": len(payslips)},
        org_id=user.org_id,
        request=request,
    )
    return [
        {
            "id": str(p.id),
            "employee_id": str(p.employee_id),
            "gross_pay": float(p.gross_pay),
            "total_deductions": float(p.total_deductions),
            "net_pay": float(p.net_pay),
            "bank_account_last4": p.bank_account_last4,
            "paid_at": p.paid_at.isoformat() if p.paid_at else None,
        }
        for p in payslips
    ]


@router.get("/payslips/{payslip_id}", response_model=dict)
def api_payslip(
    payslip_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    from ..models import Payslip, PayslipLine
    payslip = db.get(Payslip, payslip_id)
    if not payslip or payslip.org_id != user.org_id:
        from ..services.errors import NotFoundError
        raise NotFoundError("Payslip not found")
    # Check access
    if user.employee_id and payslip.employee_id != user.employee_id:
        from ..services import policy
        employee = db.get(Employee, payslip.employee_id)
        if employee is None or not policy.can_view_employee(user, employee):
            from ..services.errors import ForbiddenError
            raise ForbiddenError("Not authorized to view this payslip")

    # Field-level masking: only payroll/admin see amounts; employee sees own.
    masked = user.role.value not in {"admin", "super_admin", "payroll"} and (
        not user.employee_id or payslip.employee_id != user.employee_id
    )
    lines = db.scalars(select(PayslipLine).where(PayslipLine.payslip_id == payslip_id)).all()
    audit.record(
        db,
        actor=user,
        action=AuditAction.VIEW,
        entity_type="payslip",
        entity_id=payslip.id,
        details={"masked": masked},
        org_id=user.org_id,
        request=request,
    )
    return {
        "id": str(payslip.id),
        "run_id": str(payslip.run_id),
        "employee_id": str(payslip.employee_id),
        "gross_pay": float(payslip.gross_pay) if not masked else None,
        "total_deductions": float(payslip.total_deductions) if not masked else None,
        "net_pay": float(payslip.net_pay) if not masked else None,
        "masked": masked,
        "bank_account_last4": payslip.bank_account_last4 if not masked else None,
        "paid_at": payslip.paid_at.isoformat() if payslip.paid_at else None,
        "lines": [
            {
                "id": str(line.id),
                "component_name": line.component_name,
                "component_type": line.component_type.value,
                "amount": float(line.amount) if not masked else None,
                "quantity": float(line.quantity) if line.quantity else None,
                "unit": line.unit,
            }
            for line in lines
        ],
    }


# --- Bank Accounts ---
@router.get("/bank-accounts", response_model=list[dict])
def api_bank_accounts(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    accounts = payroll_service.list_bank_accounts(db, user.org_id)
    return [
        {
            "id": str(a.id),
            "employee_id": str(a.employee_id),
            "account_type": a.account_type.value,
            "bank_name": a.bank_name,
            "branch": a.branch,
            "account_holder": a.account_holder,
            "account_number_masked": a.account_number_masked,
            "ifsc": a.ifsc,
            "swift": a.swift,
            "is_primary": a.is_primary,
            "active": a.active,
        }
        for a in accounts
    ]


@router.post("/bank-accounts", status_code=201)
def api_bank_account_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.PAYROLL)),
):
    account = payroll_service.create_bank_account(db, org_id=user.org_id, actor=user, data=payload)
    return {"id": str(account.id), "detail": "Bank account added"}


# --- Benefit Plans ---
@router.get("/benefit-plans", response_model=list[dict])
def api_benefit_plans(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    plans = payroll_service.list_benefit_plans(db, user.org_id)
    return [payroll_service.benefit_plan_payload(p) for p in plans]


@router.post("/benefit-plans", status_code=201)
def api_benefit_plan_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    plan = payroll_service.create_benefit_plan(db, org_id=user.org_id, actor=user, data=payload)
    return {
        "id": str(plan.id),
        "plan": payroll_service.benefit_plan_payload(plan),
        "detail": "Benefit plan created",
    }


@router.put("/benefit-plans/{plan_id}", status_code=200)
def api_benefit_plan_update(
    plan_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    plan = payroll_service.update_benefit_plan(
        db, org_id=user.org_id, actor=user, plan_id=plan_id, data=payload
    )
    return {
        "id": str(plan.id),
        "plan": payroll_service.benefit_plan_payload(plan),
        "detail": "Benefit plan updated",
    }


# --- Employee Benefits ---
@router.get("/benefits", response_model=list[dict])
def api_benefits(
    employee_id: UUID | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    enrollments = payroll_service.list_employee_benefits(
        db, user.org_id, employee_id=employee_id
    )
    return [payroll_service.employee_benefit_payload(e) for e in enrollments]


@router.get("/benefits/me", response_model=list[dict])
def api_my_benefits(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    if not user.employee_id:
        return []
    enrollments = payroll_service.list_employee_benefits(
        db, user.org_id, employee_id=user.employee_id
    )
    return [payroll_service.employee_benefit_payload(e) for e in enrollments]


@router.post("/benefits/enroll", status_code=201)
def api_benefit_enroll(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    enrollment = payroll_service.enroll_employee_in_benefit(
        db, org_id=user.org_id, actor=user, data=payload
    )
    return {
        "id": str(enrollment.id),
        "enrollment": payroll_service.employee_benefit_payload(enrollment),
        "detail": "Employee enrolled in benefit",
    }


@router.post("/benefits/{enrollment_id}/dependents", status_code=201)
def api_benefit_dependent_create(
    enrollment_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    dependent = payroll_service.add_benefit_dependent(
        db,
        org_id=user.org_id,
        actor=user,
        enrollment_id=enrollment_id,
        data=payload,
    )
    return {
        "id": str(dependent.id),
        "dependent": payroll_service.dependent_payload(dependent),
        "detail": "Dependant added",
    }


# --- Country and benefit metadata ---
@router.get("/metadata/countries", response_model=list[dict])
def api_countries(
    region: str | None = Query(None),
    user: User = Depends(require_user()),
):
    from ..localization import country_payload, list_country_profiles

    return [country_payload(p) for p in list_country_profiles(region=region)]


@router.get("/metadata/countries/{code}", response_model=dict)
def api_country(
    code: str,
    user: User = Depends(require_user()),
):
    from ..localization import country_payload, get_country_profile, reference_rule_templates
    from ..payroll_engines import get_payroll_engine

    profile = get_country_profile(code)
    if profile is None:
        raise NotFoundError(f"Unsupported country code: {code}")
    payload = country_payload(profile)
    payload["payroll_engine"] = get_payroll_engine(profile.code).capabilities()
    payload["reference_rules"] = reference_rule_templates(profile.code)
    from ..regions import get_region

    pack = get_region(profile.code)
    if pack is not None:
        payload["region_pack"] = pack.as_dict(include_rules=False)
    return payload


@router.get("/metadata/payroll-engines", response_model=list[dict])
def api_payroll_engines(user: User = Depends(require_user())):
    from ..payroll_engines import list_payroll_engines

    return list_payroll_engines()


@router.post("/payroll-filings/submit", response_model=dict)
def api_payroll_filing_submit(
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    """Build a jurisdiction's filing and return the submission payload."""
    from decimal import Decimal

    gross = Decimal(str(payload.get("gross") or "0"))
    period_end = payroll_service._as_date(payload.get("period_end")) or date.today()
    currency = str(payload.get("currency") or "").strip().upper()
    return payroll_service.filing_submission_for_country(
        db,
        org_id=user.org_id,
        country=(payload.get("country_code") or "").strip().upper(),
        gross=gross,
        period_end=period_end,
        employee_id=payload.get("employee_id"),
        currency=currency,
        pay_frequency=str(payload.get("pay_frequency") or "monthly"),
        doc_type=payload.get("doc_type"),
    )


@router.get("/metadata/benefit-catalog", response_model=dict)
def api_benefit_catalog(user: User = Depends(require_user())):
    from ..domain import BenefitCoverageTier, BenefitType, DependentRelationship

    return {
        "benefit_types": [item.value for item in BenefitType],
        "coverage_tiers": [item.value for item in BenefitCoverageTier],
        "dependent_relationships": [item.value for item in DependentRelationship],
    }


# --- Legal Entities ---
@router.get("/legal-entities", response_model=list[dict])
def api_legal_entities(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    entities = payroll_service.list_legal_entities(db, user.org_id)
    return [
        {
            "id": str(e.id),
            "name": e.name,
            "code": e.code,
            "country_code": e.country_code,
            "currency": e.currency,
            "tax_id": e.tax_id,
            "address": e.address,
            "active": e.active,
        }
        for e in entities
    ]


# --- Statutory Rule Versions ---
@router.get("/statutory-rule-versions", response_model=list[dict])
def api_statutory_rule_versions(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    versions = payroll_service.list_statutory_rule_versions(db, user.org_id)
    return [
        {
            "id": str(v.id),
            "rule_type": v.rule_type.value,
            "country_code": v.country_code,
            "state_code": v.state_code,
            "effective_from": v.effective_from.isoformat(),
            "effective_to": v.effective_to.isoformat() if v.effective_to else None,
            "version": v.version,
            "rates": v.rates,
            "active": v.active,
            "notes": v.notes,
        }
        for v in versions
    ]


@router.post("/statutory-rule-versions", status_code=201)
def api_statutory_rule_version_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    version = payroll_service.create_statutory_rule_version(db, org_id=user.org_id, actor=user, data=payload)
    return {"id": str(version.id), "detail": "Statutory rule version created"}


@router.put("/statutory-rule-versions/{rule_version_id}", status_code=200)
def api_statutory_rule_version_update(
    rule_version_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    version = payroll_service.update_statutory_rule_version(
        db, org_id=user.org_id, rule_version_id=rule_version_id, actor=user, data=payload
    )
    return {"id": str(version.id), "detail": "Statutory rule version updated"}


@router.delete("/statutory-rule-versions/{rule_version_id}", status_code=200)
def api_statutory_rule_version_delete(
    rule_version_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    payroll_service.delete_statutory_rule_version(db, org_id=user.org_id, rule_version_id=rule_version_id, actor=user)
    return {"detail": "Statutory rule version deleted"}


__all__ = ["router"]


def _as_utc(dt):
    """SQLite drops tzinfo on read; reattach UTC before serializing."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


# --- R2: Shifts & Work Schedules ---


def _shift_out(s: Shift) -> dict:
    return {
        "id": str(s.id),
        "name": s.name,
        "code": s.code,
        "start_time": s.start_time.strftime("%H:%M"),
        "end_time": s.end_time.strftime("%H:%M"),
        "break_minutes": s.break_minutes,
        "grace_minutes": s.grace_minutes,
        "minimum_hours": float(s.minimum_hours),
        "active": s.active,
    }


def _schedule_out(s: WorkSchedule) -> dict:
    return {
        "id": str(s.id),
        "name": s.name,
        "code": s.code,
        "weekly_off": [int(d) for d in (s.weekly_off or [])],
        "effective_from": s.effective_from.isoformat(),
        "effective_to": s.effective_to.isoformat() if s.effective_to else None,
        "active": s.active,
    }


@router.get("/shifts", response_model=list[dict])
def api_shifts(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    shifts = db.scalars(
        select(Shift).where(Shift.org_id == user.org_id).order_by(Shift.code)
    ).all()
    return [_shift_out(s) for s in shifts]


@router.post("/shifts", status_code=201)
def api_shift_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = str(payload.get("name") or "").strip()
    code = str(payload.get("code") or "").strip().upper()
    if not name or not code:
        raise ValidationError("name and code are required")
    try:
        start_time = datetime.strptime(str(payload.get("start_time") or "").strip(), "%H:%M").time()
        end_time = datetime.strptime(str(payload.get("end_time") or "").strip(), "%H:%M").time()
    except ValueError:
        raise ValidationError("start_time and end_time must be HH:MM") from None
    from decimal import Decimal as _Decimal

    shift = Shift(
        org_id=user.org_id,
        name=name,
        code=code,
        start_time=start_time,
        end_time=end_time,
        break_minutes=int(payload.get("break_minutes", 60)),
        grace_minutes=int(payload.get("grace_minutes", 10)),
        minimum_hours=_Decimal(str(payload.get("minimum_hours", 8))),
        active=bool(payload.get("active", True)),
    )
    db.add(shift)
    db.flush()
    audit.record(
        db, actor=user, action=AuditAction.CREATE, entity_type="shift",
        entity_id=shift.id, details={"code": shift.code}, org_id=user.org_id,
    )
    return _shift_out(shift)


@router.put("/shifts/{shift_id}", status_code=200)
def api_shift_update(
    shift_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    shift = db.get(Shift, shift_id)
    if not shift or shift.org_id != user.org_id:
        from ..services.errors import NotFoundError
        raise NotFoundError("Shift not found")
    if "name" in payload:
        shift.name = str(payload["name"]).strip() or shift.name
    if "start_time" in payload:
        shift.start_time = datetime.strptime(str(payload["start_time"]).strip(), "%H:%M").time()
    if "end_time" in payload:
        shift.end_time = datetime.strptime(str(payload["end_time"]).strip(), "%H:%M").time()
    for field in ("break_minutes", "grace_minutes"):
        if field in payload:
            setattr(shift, field, int(payload[field]))
    if "minimum_hours" in payload:
        from decimal import Decimal as _Decimal
        shift.minimum_hours = _Decimal(str(payload["minimum_hours"]))
    if "active" in payload:
        shift.active = bool(payload["active"])
    db.add(shift)
    audit.record(
        db, actor=user, action=AuditAction.UPDATE, entity_type="shift",
        entity_id=shift.id, details={"code": shift.code}, org_id=user.org_id,
    )
    return _shift_out(shift)


@router.get("/work-schedules", response_model=list[dict])
def api_work_schedules(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    schedules = db.scalars(
        select(WorkSchedule)
        .where(WorkSchedule.org_id == user.org_id)
        .order_by(WorkSchedule.effective_from.desc())
    ).all()
    return [_schedule_out(s) for s in schedules]


@router.post("/work-schedules", status_code=201)
def api_work_schedule_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = str(payload.get("name") or "").strip()
    code = str(payload.get("code") or "").strip().upper()
    weekly_off = payload.get("weekly_off")
    if not name or not code:
        raise ValidationError("name and code are required")
    if not isinstance(weekly_off, list):
        raise ValidationError("weekly_off must be a list of ISO weekday numbers (1=Mon..7=Sun)")
    try:
        days = sorted({int(d) for d in weekly_off})
        if any(d < 1 or d > 7 for d in days):
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("weekly_off entries must be integers 1..7") from None
    try:
        effective_from = date.fromisoformat(str(payload.get("effective_from") or "").strip())
    except ValueError:
        raise ValidationError("effective_from must be an ISO date (YYYY-MM-DD)") from None
    effective_to_raw = payload.get("effective_to")
    effective_to = date.fromisoformat(str(effective_to_raw)) if effective_to_raw else None

    schedule = WorkSchedule(
        org_id=user.org_id,
        name=name,
        code=code,
        weekly_off=days,
        effective_from=effective_from,
        effective_to=effective_to,
        active=bool(payload.get("active", True)),
    )
    db.add(schedule)
    db.flush()
    audit.record(
        db, actor=user, action=AuditAction.CREATE, entity_type="work_schedule",
        entity_id=schedule.id, details={"code": schedule.code}, org_id=user.org_id,
    )
    return _schedule_out(schedule)


# --- R2: Attendance ---


def _attendance_out(r) -> dict:
    return {
        "id": str(r.id),
        "employee_id": str(r.employee_id),
        "attendance_date": r.attendance_date.isoformat(),
        "shift_id": str(r.shift_id) if r.shift_id else None,
        "check_in": _as_utc(r.check_in).isoformat() if r.check_in else None,
        "check_out": _as_utc(r.check_out).isoformat() if r.check_out else None,
        "worked_minutes": r.worked_minutes,
        "overtime_minutes": r.overtime_minutes,
        "status": r.status.value,
        "source": r.source,
        "notes": r.notes,
    }


@router.get("/attendance", response_model=list[dict])
def api_attendance(
    request: Request,
    start: date = Query(...),
    end: date = Query(...),
    employee_id: UUID | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    records = attendance_service.list_attendance(
        db, org_id=user.org_id, user=user, start=start, end=end, employee_id=employee_id
    )
    audit.record(
        db, actor=user, action=AuditAction.VIEW, entity_type="attendance_list",
        details={"start": start.isoformat(), "end": end.isoformat(), "count": len(records)},
        org_id=user.org_id, request=request,
    )
    return [_attendance_out(r) for r in records]


@router.put("/attendance/{employee_id}/{attendance_date}", status_code=200)
def api_attendance_upsert(
    employee_id: UUID,
    attendance_date: date,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    data = {**payload, "attendance_date": attendance_date.isoformat()}
    record = attendance_service.upsert_attendance(
        db, org_id=user.org_id, actor=user, employee_id=employee_id, data=data
    )
    return _attendance_out(record)


@router.post("/attendance/import", status_code=200)
def api_attendance_import(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    raw = file.file.read()
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("CSV must be UTF-8 encoded") from None
    try:
        return attendance_service.import_attendance_csv(
            db, org_id=user.org_id, actor=user, content=content
        )
    except BulkImportError as exc:
        raise ValidationError("; ".join(exc.errors[:20])) from None


@router.post("/attendance/reconcile", status_code=200)
def api_attendance_reconcile(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    on_date_raw = payload.get("on_date")
    on_date = date.fromisoformat(str(on_date_raw)) if on_date_raw else None
    return attendance_service.reconcile_attendance(
        db, org_id=user.org_id, actor=user, on_date=on_date
    )


# --- R2: Timesheets ---


def _timesheet_entry_out(e) -> dict:
    return {
        "id": str(e.id),
        "work_date": e.work_date.isoformat(),
        "project_code": e.project_code,
        "activity": e.activity,
        "hours": float(e.hours),
        "notes": e.notes,
    }


def _timesheet_out(t) -> dict:
    from decimal import Decimal

    submitted = _as_utc(t.submitted_at)
    return {
        "id": str(t.id),
        "employee_id": str(t.employee_id),
        "week_start": t.week_start.isoformat(),
        "status": t.status.value,
        "submitted_at": submitted.isoformat() if submitted else None,
        "approver_id": str(t.approver_id) if t.approver_id else None,
        "approver_comment": t.approver_comment,
        "total_hours": float(sum((e.hours for e in t.entries), Decimal(0))),
        "entries": [_timesheet_entry_out(e) for e in t.entries],
    }


@router.post("/timesheets", status_code=201)
def api_timesheet_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    employee_id_raw = payload.get("employee_id") or (str(user.employee_id) if user.employee_id else None)
    if not employee_id_raw:
        raise ValidationError("employee_id is required")
    timesheet = timesheets_service.create_timesheet(
        db, org_id=user.org_id, actor=user,
        employee_id=UUID(str(employee_id_raw)), data=payload,
    )
    return _timesheet_out(timesheet)


@router.get("/timesheets", response_model=list[dict])
def api_timesheets(
    status: TimesheetStatus | None = Query(None),
    employee_id: UUID | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return [
        _timesheet_out(t)
        for t in timesheets_service.list_timesheets(
            db, org_id=user.org_id, user=user, status=status, employee_id=employee_id
        )
    ]


@router.post("/timesheets/{timesheet_id}/entries", status_code=201)
def api_timesheet_entry_create(
    timesheet_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    entry = timesheets_service.add_entry(
        db, org_id=user.org_id, actor=user, timesheet_id=timesheet_id, data=payload
    )
    return _timesheet_entry_out(entry)


@router.post("/timesheets/{timesheet_id}/submit", status_code=200)
def api_timesheet_submit(
    timesheet_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return _timesheet_out(
        timesheets_service.submit_timesheet(db, org_id=user.org_id, actor=user, timesheet_id=timesheet_id)
    )


@router.post("/timesheets/{timesheet_id}/decision", status_code=200)
def api_timesheet_decision(
    timesheet_id: UUID,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return _timesheet_out(
        timesheets_service.decide_timesheet(
            db, org_id=user.org_id, actor=user, timesheet_id=timesheet_id,
            decision=str(payload.get("decision") or ""), comment=payload.get("comment"),
        )
    )


# --- R2: Jobs (DB-backed queue) ---


def _job_out(j) -> dict:
    return {
        "id": str(j.id),
        "name": j.name,
        "idempotency_key": j.idempotency_key,
        "payload": j.payload,
        "status": j.status.value,
        "attempts": j.attempts,
        "max_attempts": j.max_attempts,
        "run_at": _as_utc(j.run_at).isoformat(),
        "last_error": j.last_error,
        "created_at": _as_utc(j.created_at).isoformat(),
        "finished_at": _as_utc(j.finished_at).isoformat() if j.finished_at else None,
    }


@router.get("/jobs", response_model=list[dict])
def api_jobs(
    status: JobStatus | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    from ..services import policy

    org_id = None if policy.is_super_admin(user) else user.org_id
    return [
        _job_out(j)
        for j in jobs_service.list_jobs(db, org_id=org_id, user=user, status=status)
    ]


@router.post("/jobs/enqueue", status_code=201)
def api_jobs_enqueue(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = str(payload.get("name") or "").strip()
    body = payload.get("payload") or {}
    if not isinstance(body, dict):
        raise ValidationError("payload must be an object")
    key = str(payload.get("idempotency_key") or "").strip()

    # Eager validation so callers get a 400 here instead of a dead-lettered job.
    if name == jobs_service.JOB_LEAVE_ACCRUAL:
        period = str(body.get("period") or "").strip()
        try:
            month = int(period[5:])
            assert 1 <= month <= 12 and len(period) == 7
        except (ValueError, AssertionError):
            raise ValidationError("leave_accrual requires payload.period YYYY-MM") from None
        if not body.get("leave_type_id"):
            raise ValidationError("leave_accrual requires payload.leave_type_id")
        if not key:
            key = f"leave_accrual:{period}:{body['leave_type_id']}"
    elif name == jobs_service.JOB_ATTENDANCE_RECONCILIATION:
        on_date_raw = str(body.get("on_date") or "").strip()
        try:
            date.fromisoformat(on_date_raw)
        except ValueError:
            raise ValidationError("attendance_reconciliation requires payload.on_date YYYY-MM-DD") from None
        if not key:
            key = f"attendance_reconciliation:{on_date_raw}"
    else:
        raise ValidationError(f"Unknown job type: {name!r}")

    job = jobs_service.enqueue(
        db, org_id=user.org_id, actor=user, name=name, payload=body, idempotency_key=key
    )
    return _job_out(job)


@router.post("/jobs/{job_id}/retry", status_code=200)
def api_jobs_retry(
    job_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return _job_out(
        jobs_service.retry_dead_letter(db, org_id=user.org_id, actor=user, job_id=job_id)
    )


# --- R2: Team calendar ---


@router.get("/calendar/team", response_model=dict)
def api_team_calendar(
    request: Request,
    month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    result = calendar_service.team_calendar(db, org_id=user.org_id, user=user, month=month)
    audit.record(
        db, actor=user, action=AuditAction.VIEW, entity_type="team_calendar",
        details={"month": month, "employees": len(result["employees"])},
        org_id=user.org_id, request=request,
    )
    return result


# --- R2: Biometric devices (admin management; punches go to devices router) ---


def _device_out(d, secret: str | None = None) -> dict:
    out = {
        "id": str(d.id),
        "name": d.name,
        "device_code": d.device_code,
        "location": d.location,
        "active": d.active,
        "last_sync_at": _as_utc(d.last_sync_at).isoformat() if d.last_sync_at else None,
    }
    if secret is not None:
        out["secret"] = secret  # returned exactly once, at creation
    return out


@router.get("/biometric-devices", response_model=list[dict])
def api_biometric_devices(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    devices = db.scalars(
        select(BiometricDevice)
        .where(BiometricDevice.org_id == user.org_id)
        .order_by(BiometricDevice.device_code)
    ).all()
    return [_device_out(d) for d in devices]


@router.post("/biometric-devices", status_code=201)
def api_biometric_device_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = str(payload.get("name") or "").strip()
    code = str(payload.get("device_code") or "").strip().upper()
    if not name or not code or len(code) > 32:
        raise ValidationError("name and device_code (max 32 chars) are required")
    exists = db.scalar(
        select(BiometricDevice).where(
            BiometricDevice.org_id == user.org_id, BiometricDevice.device_code == code
        )
    )
    if exists is not None:
        raise ConflictError("A device with this code already exists")

    secret = new_token()
    device = BiometricDevice(
        org_id=user.org_id,
        name=name,
        device_code=code,
        location=(str(payload.get("location") or "").strip() or None),
        secret=secret,
        active=bool(payload.get("active", True)),
    )
    db.add(device)
    db.flush()
    audit.record(
        db, actor=user, action=AuditAction.CREATE, entity_type="biometric_device",
        entity_id=device.id, details={"device_code": device.device_code},
        org_id=user.org_id, request=request,
    )
    return _device_out(device, secret=secret)


# --- R4: Review cycles ---


def _cycle_out(c) -> dict:
    return {
        "id": str(c.id),
        "name": c.name,
        "code": c.code,
        "start_date": c.start_date.isoformat(),
        "end_date": c.end_date.isoformat(),
        "status": c.status,
    }


@router.post("/review-cycles", status_code=201)
def api_review_cycle_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = str(payload.get("name") or "").strip()
    code = str(payload.get("code") or "").strip().upper()
    start = payload.get("start_date")
    end = payload.get("end_date")
    if not name or not code or not start or not end:
        raise ValidationError("name, code, start_date, end_date are required")
    try:
        start_date = date.fromisoformat(str(start))
        end_date = date.fromisoformat(str(end))
    except ValueError:
        raise ValidationError("start_date and end_date must be ISO dates (YYYY-MM-DD)")
    if start_date > end_date:
        raise ValidationError("start_date must not be after end_date.")
    return talent_service.create_cycle(
        db, org_id=user.org_id, actor=user,
        name=name, code=code, start_date=start_date, end_date=end_date,
    )


@router.get("/review-cycles", response_model=list[dict])
def api_review_cycles_list(
    status: str | None = Query(None, pattern="^(draft|active|closed)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_cycles(db, org_id=user.org_id, user=user)


@router.post("/review-cycles/{cycle_code}/close", status_code=200)
def api_review_cycle_close(
    cycle_code: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return talent_service.close_cycle(
        db, org_id=user.org_id, actor=user, cycle_code=cycle_code,
    )


@router.post("/review-cycles/{cycle_code}/enroll", status_code=200)
def api_review_cycle_enroll(
    cycle_code: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    employee_id = payload.get("employee_id")
    if not employee_id:
        raise ValidationError("employee_id is required")
    return talent_service.enroll_employee(
        db, org_id=user.org_id, actor=user,
        cycle_code=cycle_code, employee_id=str(employee_id),
    )


@router.get("/review-cycles/{cycle_code}", response_model=dict)
def api_review_cycle_detail(
    cycle_code: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    cycle = talent_service.get_cycle(db, org_id=user.org_id, cycle_code=cycle_code)
    return cycle


# --- Goals / OKRs ---


@router.post("/goals", status_code=201)
def api_goal_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    code = str(payload.get("code") or "").strip().upper()
    title = str(payload.get("title") or "").strip()
    objective = str(payload.get("objective") or "").strip()
    employee_id = payload.get("employee_id")
    due_date = payload.get("due_date")
    if not code or not title or not objective:
        raise ValidationError("code, title, objective are required")
    due = date.fromisoformat(str(due_date)) if due_date else None
    return talent_service.create_goal(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=employee_id,
        code=code,
        title=title,
        objective=objective,
        due_date=due,
    )


@router.get("/goals", response_model=list[dict])
def api_goals_list(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_goals(db, org_id=user.org_id, user=user)


@router.get("/goals/{goal_id}", response_model=dict)
def api_goal_detail(
    goal_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.get_goal(db, org_id=user.org_id, goal_id=goal_id)


@router.post("/goals/{goal_id}/progress", status_code=200)
def api_goal_progress(
    goal_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    progress = payload.get("progress")
    note = payload.get("note")
    if progress is None:
        raise ValidationError("progress is required")
    try:
        progress_val = float(progress)
    except (TypeError, ValueError):
        raise ValidationError("progress must be a number")
    return talent_service.update_goal_progress(
        db,
        org_id=user.org_id,
        actor=user,
        goal_id=goal_id,
        progress=progress_val,
        note=note,
    )


@router.get("/goals/{goal_id}/progress", response_model=list[dict])
def api_goal_progress_history(
    goal_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_goal_progress(db, org_id=user.org_id, goal_id=goal_id)


# --- Talent: check-ins ---


@router.post("/check-ins", status_code=201)
def api_check_in_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    cycle_code = payload.get("cycle_code")
    employee_id = payload.get("employee_id")
    due_on = payload.get("due_on")
    if not cycle_code or not employee_id:
        raise ValidationError("cycle_code and employee_id are required")
    due = date.fromisoformat(str(due_on)) if due_on else None
    return talent_service.create_check_in(
        db,
        org_id=user.org_id,
        actor=user,
        cycle_code=str(cycle_code),
        employee_id=str(employee_id),
        due_on=due,
    )


@router.get("/check-ins", response_model=list[dict])
def api_check_ins_list(
    cycle_code: str | None = Query(None),
    status: str | None = Query(None, pattern="^(pending|submitted|skipped)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_check_ins(
        db, org_id=user.org_id, user=user, cycle_code=cycle_code, status=status
    )


@router.get("/check-ins/{check_in_id}", response_model=dict)
def api_check_in_detail(
    check_in_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.get_check_in(
        db, org_id=user.org_id, user=user, check_in_id=check_in_id
    )


@router.post("/check-ins/{check_in_id}/submit", response_model=dict)
def api_check_in_submit(
    check_in_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.submit_check_in(
        db,
        org_id=user.org_id,
        actor=user,
        check_in_id=check_in_id,
        employee_notes=payload.get("employee_notes"),
        manager_notes=payload.get("manager_notes"),
        rating=payload.get("rating"),
    )


# --- Talent: 360 feedback ---


@router.post("/feedback-requests", status_code=201)
def api_feedback_request_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    subject_employee_id = payload.get("subject_employee_id")
    if not subject_employee_id:
        raise ValidationError("subject_employee_id is required")
    due_on = payload.get("due_on")
    due = date.fromisoformat(str(due_on)) if due_on else None
    return talent_service.create_feedback_request(
        db,
        org_id=user.org_id,
        actor=user,
        subject_employee_id=str(subject_employee_id),
        reviewer_employee_id=payload.get("reviewer_employee_id"),
        cycle_code=payload.get("cycle_code"),
        relationship=str(payload.get("relationship") or "peer"),
        anonymous=bool(payload.get("anonymous", False)),
        due_on=due,
    )


@router.get("/feedback-requests", response_model=list[dict])
def api_feedback_inbox(
    status: str | None = Query(None, pattern="^(pending|submitted|declined)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_my_feedback_requests(
        db, org_id=user.org_id, actor=user, status=status
    )


@router.post("/feedback-requests/{request_id}/submit", response_model=dict)
def api_feedback_submit(
    request_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.submit_feedback(
        db,
        org_id=user.org_id,
        actor=user,
        request_id=request_id,
        strengths=payload.get("strengths"),
        improvements=payload.get("improvements"),
        comments=payload.get("comments"),
        rating=payload.get("rating"),
    )


@router.post("/feedback-requests/{request_id}/decline", response_model=dict)
def api_feedback_decline(
    request_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.decline_feedback(
        db, org_id=user.org_id, actor=user, request_id=request_id
    )


@router.get("/feedback/{employee_id}", response_model=list[dict])
def api_feedback_for_employee(
    employee_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_feedback_for_employee(
        db, org_id=user.org_id, actor=user, employee_id=employee_id
    )


# --- Lifecycle: job changes (event + reason) ---


@router.get("/job-changes/reasons", response_model=dict)
def api_job_change_reasons(
    event: str | None = Query(None),
    user: User = Depends(require_user()),
):
    if event:
        return {"event": event, "reasons": job_change_service.reason_options(event)}
    return {
        "events": job_change_service.event_options(),
        "reasons": {
            item.value: [
                {"code": code, "label": label}
                for code, label in job_change_service.EVENT_REASONS[item]
            ]
            for item in job_change_service.EVENT_REASONS
        },
    }


@router.post("/job-changes", status_code=201)
def api_job_change_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    employee_id = payload.get("employee_id")
    event = payload.get("event")
    reason_code = payload.get("reason_code")
    effective = payload.get("effective_date")
    if not employee_id or not event or not reason_code or not effective:
        raise ValidationError(
            "employee_id, event, reason_code and effective_date are required"
        )
    try:
        effective_date = date.fromisoformat(str(effective))
    except ValueError:
        raise ValidationError("effective_date must be an ISO date (YYYY-MM-DD)")
    return job_change_service.create_job_change(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=str(employee_id),
        event=str(event),
        reason_code=str(reason_code),
        effective_date=effective_date,
        proposed=payload.get("proposed") or payload.get("details") or {},
        notes=payload.get("notes"),
    )


@router.get("/job-changes", response_model=list[dict])
def api_job_changes_list(
    status: str | None = Query(None),
    event: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return job_change_service.list_job_changes(
        db, org_id=user.org_id, user=user, status=status, event=event
    )


@router.post("/job-changes/apply-due", response_model=list[dict])
def api_job_changes_apply_due(
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return job_change_service.apply_due_job_changes(db, org_id=user.org_id, actor=user)


@router.get("/job-changes/{cr_id}", response_model=dict)
def api_job_change_detail(
    cr_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return job_change_service.get_job_change(
        db, org_id=user.org_id, actor=user, cr_id=cr_id
    )


@router.post("/job-changes/{cr_id}/submit", response_model=dict)
def api_job_change_submit(
    cr_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return job_change_service.submit_job_change(
        db, org_id=user.org_id, actor=user, cr_id=cr_id
    )


@router.post("/job-changes/{cr_id}/approve", response_model=dict)
def api_job_change_approve(
    cr_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return job_change_service.approve_job_change(
        db, org_id=user.org_id, actor=user, cr_id=cr_id
    )


@router.post("/job-changes/{cr_id}/reject", response_model=dict)
def api_job_change_reject(
    cr_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return job_change_service.reject_job_change(
        db, org_id=user.org_id, actor=user, cr_id=cr_id, reason=payload.get("reason")
    )


@router.post("/job-changes/{cr_id}/cancel", response_model=dict)
def api_job_change_cancel(
    cr_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return job_change_service.cancel_job_change(
        db, org_id=user.org_id, actor=user, cr_id=cr_id
    )


# --- Lifecycle: journeys and offboarding ---


@router.get("/journey-templates", response_model=list[dict])
def api_journey_templates(
    journey_type: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    rows = journey_service.list_templates(
        db, org_id=user.org_id, journey_type=journey_type
    )
    return [
        {
            "id": str(row.id),
            "code": row.code,
            "name": row.name,
            "journey_type": row.journey_type.value,
        }
        for row in rows
    ]


@router.post("/journeys", status_code=201)
def api_journey_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    employee_id = payload.get("employee_id")
    journey_type = payload.get("journey_type")
    anchor = payload.get("anchor_date")
    if not employee_id or not journey_type or not anchor:
        raise ValidationError("employee_id, journey_type and anchor_date are required")
    try:
        anchor_date = date.fromisoformat(str(anchor))
    except ValueError:
        raise ValidationError("anchor_date must be an ISO date (YYYY-MM-DD)")
    return journey_service.start_journey(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=str(employee_id),
        journey_type=str(journey_type),
        anchor_date=anchor_date,
        template_id=payload.get("template_id"),
        notes=payload.get("notes"),
    )


@router.get("/journeys", response_model=list[dict])
def api_journeys_list(
    journey_type: str | None = Query(None),
    status: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return journey_service.list_journeys(
        db,
        org_id=user.org_id,
        user=user,
        journey_type=journey_type,
        status=status,
    )


@router.get("/journeys/{journey_id}", response_model=dict)
def api_journey_detail(
    journey_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return journey_service.get_journey(
        db, org_id=user.org_id, user=user, journey_id=journey_id
    )


@router.post("/journeys/{journey_id}/tasks/{task_id}/complete", response_model=dict)
def api_journey_task_complete(
    journey_id: str,
    task_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return journey_service.complete_task(
        db,
        org_id=user.org_id,
        actor=user,
        journey_id=journey_id,
        task_id=task_id,
        notes=payload.get("notes"),
    )


@router.post("/journeys/{journey_id}/tasks/{task_id}/skip", response_model=dict)
def api_journey_task_skip(
    journey_id: str,
    task_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return journey_service.skip_task(
        db,
        org_id=user.org_id,
        actor=user,
        journey_id=journey_id,
        task_id=task_id,
        reason=payload.get("reason"),
    )


@router.post("/journeys/{journey_id}/complete", response_model=dict)
def api_journey_complete(
    journey_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return journey_service.complete_journey(
        db,
        org_id=user.org_id,
        actor=user,
        journey_id=journey_id,
        force=bool(payload.get("force", False)),
    )


@router.post("/separations", status_code=201)
def api_separation_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    employee_id = payload.get("employee_id")
    exit_type = payload.get("exit_type")
    last_working_day = payload.get("last_working_day")
    if not employee_id or not exit_type or not last_working_day:
        raise ValidationError("employee_id, exit_type and last_working_day are required")
    try:
        last_day = date.fromisoformat(str(last_working_day))
        notice = (
            date.fromisoformat(str(payload["notice_date"]))
            if payload.get("notice_date")
            else None
        )
    except ValueError:
        raise ValidationError("Dates must be ISO dates (YYYY-MM-DD)")
    return journey_service.create_separation(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=str(employee_id),
        exit_type=str(exit_type),
        last_working_day=last_day,
        notice_date=notice,
        reason_code=payload.get("reason_code"),
        rehire_eligible=bool(payload.get("rehire_eligible", True)),
        notes=payload.get("notes"),
    )


@router.get("/separations", response_model=list[dict])
def api_separations_list(
    status: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return journey_service.list_separations(
        db, org_id=user.org_id, user=user, status=status
    )


@router.get("/separations/{separation_id}", response_model=dict)
def api_separation_detail(
    separation_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return journey_service.get_separation(
        db, org_id=user.org_id, user=user, separation_id=separation_id
    )


@router.post("/separations/{separation_id}/advance", response_model=dict)
def api_separation_advance(
    separation_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return journey_service.advance_separation(
        db,
        org_id=user.org_id,
        actor=user,
        separation_id=separation_id,
        status=payload.get("status"),
        final_pay_ready=payload.get("final_pay_ready"),
        exit_interview_done=payload.get("exit_interview_done"),
        rehire_eligible=payload.get("rehire_eligible"),
    )


# --- Skills & Competencies ---

@router.get("/skills", response_model=list[dict])
def api_skills_list(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_employee_skills(
        db, org_id=user.org_id, employee_id=None
    )

@router.post("/skills", status_code=201)
def api_skill_upsert(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.MANAGER)),
):
    employee_id = payload.get("employee_id")
    skill = payload.get("skill")
    proficiency = payload.get("proficiency")
    verified = payload.get("verified", False)
    years_experience = payload.get("years_experience")
    notes = payload.get("notes")
    if not employee_id or not skill:
        raise ValidationError("employee_id and skill are required")
    return talent_service.upsert_employee_skill(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=str(employee_id),
        skill=str(skill),
        proficiency=proficiency,
        verified=verified,
        years_experience=years_experience,
        notes=notes,
    )

@router.get("/skills/{employee_id}", response_model=list[dict])
def api_skills_for_employee(
    employee_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_employee_skills(
        db, org_id=user.org_id, employee_id=employee_id
    )

# --- Development Goals ---

@router.get("/development-goals", response_model=list[dict])
def api_dev_goals_list(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_development_goals(
        db, org_id=user.org_id
    )

@router.post("/development-goals", status_code=201)
def api_dev_goal_upsert(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.MANAGER)),
):
    employee_id = payload.get("employee_id")
    skill = payload.get("skill")
    current_proficiency = payload.get("current_proficiency")
    target_proficiency = payload.get("target_proficiency")
    target_date = payload.get("target_date")
    rationale = payload.get("rationale")
    actions = payload.get("actions")
    status = payload.get("status")
    if not employee_id or not skill or not target_date:
        raise ValidationError("employee_id, skill and target_date are required")
    try:
        target_date_obj = date.fromisoformat(str(target_date))
    except ValueError:
        raise ValidationError("target_date must be an ISO date (YYYY-MM-DD)")
    return talent_service.upsert_development_goal(
        db,
        org_id=user.org_id,
        actor=user,
        employee_id=str(employee_id),
        skill=str(skill),
        current_proficiency=current_proficiency,
        target_proficiency=target_proficiency,
        target_date=target_date_obj.isoformat(),
        rationale=rationale,
        actions=actions,
        status=status,
    )

@router.get("/development-goals/{employee_id}", response_model=list[dict])
def api_dev_goals_for_employee(
    employee_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_development_goals(
        db, org_id=user.org_id, employee_id=employee_id
    )

# --- Calibration ---

@router.get("/calibration-rounds", response_model=list[dict])
def api_calibration_rounds_list(
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_calibration_rounds(
        db, org_id=user.org_id
    )

@router.post("/calibration-rounds", status_code=201)
def api_calibration_round_upsert(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    name = payload.get("name")
    description = payload.get("description")
    start_date = payload.get("start_date")
    end_date = payload.get("end_date")
    status = payload.get("status")
    if not name or not start_date or not end_date:
        raise ValidationError("name, start_date and end_date are required")
    try:
        start = date.fromisoformat(str(start_date))
        end = date.fromisoformat(str(end_date))
    except ValueError:
        raise ValidationError("Dates must be ISO dates (YYYY-MM-DD)")
    if start > end:
        raise ValidationError("start_date must not be after end_date")
    return talent_service.upsert_calibration_round(
        db,
        org_id=user.org_id,
        actor=user,
        name=name,
        description=description,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        status=status,
    )

@router.get("/calibration-rounds/{round_id}/entries", response_model=list[dict])
def api_calibration_entries_list(
    round_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return talent_service.list_calibration_entries(
        db, org_id=user.org_id, round_id=round_id
    )

@router.post("/calibration-rounds/{round_id}/entries", status_code=201)
def api_calibration_entry_upsert(
    round_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.MANAGER)),
):
    employee_id = payload.get("employee_id")
    skill = payload.get("skill")
    proposed_rating = payload.get("proposed_rating")
    rationale_proposed = payload.get("rationale_proposed")
    if not employee_id or not proposed_rating:
        raise ValidationError("employee_id and proposed_rating are required")
    return talent_service.upsert_calibration_entry(
        db,
        org_id=user.org_id,
        actor=user,
        round_id=round_id,
        employee_id=str(employee_id),
        skill=skill,
        proposed_rating=proposed_rating,
        rationale_proposed=rationale_proposed,
    )


# --- Lifecycle change requests (R5 candidate) ---


@router.post("/lifecycle", status_code=201)
def api_lifecycle_create(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    code = str(payload.get("code") or "").strip().upper()
    change_type = payload.get("change_type")
    description = payload.get("description")
    old_value = payload.get("old_value")
    new_value = payload.get("new_value")
    details = payload.get("details")
    notes = payload.get("notes")
    effective_date = payload.get("effective_date")
    employee_id = payload.get("employee_id")

    if not code:
        raise ValidationError("code is required")
    if not change_type:
        raise ValidationError("change_type is required")

    return lifecycle_service.create_change_request(
        db,
        org_id=user.org_id,
        actor=user,
        code=code,
        change_type=change_type,
        employee_id=employee_id,
        effective_date=effective_date,
        description=description,
        old_value=old_value,
        new_value=new_value,
        details=details,
        notes=notes,
    )


@router.get("/lifecycle", response_model=list[dict])
def api_lifecycle_list(
    status: str | None = Query(None),
    change_type: str | None = Query(None),
    employee_id: UUID | None = Query(None),
    limit: int | None = Query(None, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return lifecycle_service.list_change_requests(
        db,
        org_id=user.org_id,
        user=user,
        status=status,
        change_type=change_type,
        employee_id=employee_id,
        limit=limit,
        offset=offset,
    )


@router.get("/lifecycle/{request_id}", response_model=dict)
def api_lifecycle_get(
    request_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return lifecycle_service.get_change_request(
        db, org_id=user.org_id, cr_id=str(request_id), actor=user
    )


@router.post("/lifecycle/{request_id}/approve", response_model=dict)
def api_lifecycle_approve(
    request_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return lifecycle_service.approve_change_request(
        db, org_id=user.org_id, actor=user, cr_id=str(request_id)
    )


@router.post("/lifecycle/{request_id}/reject", response_model=dict)
def api_lifecycle_reject(
    request_id: UUID,
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    reason = payload.get("reason")
    return lifecycle_service.reject_change_request(
        db, org_id=user.org_id, actor=user, cr_id=str(request_id), reason=reason
    )


@router.post("/lifecycle/{request_id}/cancel", response_model=dict)
def api_lifecycle_cancel(
    request_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return lifecycle_service.cancel_change_request(
        db, org_id=user.org_id, actor=user, cr_id=str(request_id)
    )


@router.patch("/lifecycle/{request_id}", response_model=dict)
def api_lifecycle_update(
    request_id: UUID,
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return lifecycle_service.update_change_request(
        db,
        org_id=user.org_id,
        actor=user,
        cr_id=str(request_id),
        changes=dict(payload),
    )


@router.post("/lifecycle/{request_id}/submit", response_model=dict)
def api_lifecycle_submit(
    request_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    return lifecycle_service.submit_change_request(
        db, org_id=user.org_id, actor=user, cr_id=str(request_id)
    )


@router.post("/lifecycle/{request_id}/complete", response_model=dict)
def api_lifecycle_complete(
    request_id: UUID,
    payload: dict | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    details = (payload or {}).get("details")
    return lifecycle_service.complete_change_request(
        db,
        org_id=user.org_id,
        actor=user,
        cr_id=str(request_id),
        details=details,
    )
