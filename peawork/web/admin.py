from __future__ import annotations

from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..domain import AuditAction, BenefitCoverageTier, BenefitType, Role
from ..localization import get_country_profile, list_country_profiles
from ..models import AuditEvent, Department, Employee, Organization, Position, User
from ..schemas import UserCreate
from ..security import generate_password, hash_password, password_problems
from ..services import audit
from ..services import payroll as payroll_service
from ..services.auth import revoke_all_sessions
from ..services.bulk_import import (
    RowError,
    import_employees,
    template_csv,
    template_workbook,
)
from ..services.errors import BulkImportError, ConflictError, ValidationError
from ..services.reports import employees_workbook, full_workbook
from ..services.sample_data import clean_sample, sample_employee_count, seed_sample
from ..templating import render
from .forms import parse_date, parse_decimal, parse_uuid, text, validation_message

router = APIRouter(dependencies=[Depends(csrf_guard)])


@router.get("/i18n")
def i18n_switch(request: Request, lang: str = ""):
    """Set the locale cookie and redirect back to the referring page."""
    from ..i18n import SUPPORTED

    if lang in SUPPORTED:
        response = RedirectResponse(
            url=request.headers.get("referer", "/"), status_code=303
        )
        response.set_cookie(
            key="pw_lang", value=lang, httponly=False, samesite="lax", max_age=60 * 60 * 24 * 365
        )
        return response
    return RedirectResponse(url=request.headers.get("referer", "/"), status_code=303)


AUDIT_LIMIT = 50
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _data_counts(db: Session, org_id) -> dict:
    def count(stmt) -> int:
        return int(db.scalar(stmt) or 0)

    return {
        "employee_count": count(
            select(func.count(Employee.id)).where(Employee.org_id == org_id)
        ),
        "sample_count": sample_employee_count(db, org_id),
        "department_count": count(
            select(func.count(Department.id)).where(Department.org_id == org_id)
        ),
        "position_count": count(
            select(func.count(Position.id)).where(Position.org_id == org_id)
        ),
    }


def _xlsx_response(content: bytes, filename: str) -> Response:
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _users_context(db: Session, user: User) -> dict:
    stmt = select(User).order_by(User.full_name)
    if not user.is_super_admin:
        stmt = stmt.where(User.org_id == user.org_id)
    users = list(db.scalars(stmt).all())
    stmt = select(Employee)
    if not user.is_super_admin:
        stmt = stmt.where(Employee.org_id == user.org_id)
    stmt = stmt.order_by(Employee.first_name, Employee.last_name)
    employees = list(db.scalars(stmt).all())
    return {"users": users, "employees": employees, "roles": list(Role)}


def _selected_org(db: Session, user: User, org_id: str | None = None) -> Organization | None:
    """A super admin may select any organisation; others see only their own."""
    if user.is_super_admin and org_id:
        try:
            org = db.get(Organization, UUID(org_id))
        except (ValueError, TypeError):
            org = None
        if org is not None:
            return org
    return db.get(Organization, user.org_id)


@router.get("/admin/users")
def admin_users(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    return render(
        request,
        "admin/users.html",
        created_password=None,
        created_email=None,
        **_users_context(db, user),
    )


@router.post("/admin/users")
def admin_user_create(
    request: Request,
    email: str = Form(""),
    full_name: str = Form(""),
    role: str = Form("employee"),
    employee_id: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    generated: str | None = None
    try:
        raw_password = password or generate_password()
        problems = password_problems(raw_password)
        if problems:
            raise ValidationError("Password " + "; ".join(problems))
        data = UserCreate(
            email=email,
            full_name=full_name,
            role=role,
            employee_id=parse_uuid(employee_id, "Employee"),
            password=raw_password,
        )
        if data.role.is_admin_role and not user.is_super_admin:
            raise ValidationError("Only super admins can create administrators")
        existing = db.scalar(select(User.id).where(User.email == str(data.email).lower()))
        if existing:
            raise ConflictError("A user with this email already exists")
        if data.employee_id:
            employee = db.get(Employee, data.employee_id)
            if employee is None or employee.org_id != user.org_id:
                raise ValidationError("Employee not found in this organisation")
            linked = db.scalar(
                select(User.id).where(
                    User.org_id == user.org_id,
                    User.employee_id == data.employee_id,
                    User.active.is_(True),
                )
            )
            if linked:
                raise ConflictError("This employee is already linked to a user")
        created = User(
            org_id=user.org_id,
            email=str(data.email).lower(),
            full_name=data.full_name.strip(),
            password_hash=hash_password(raw_password),
            role=data.role,
            employee_id=data.employee_id,
            must_change_password=not password,
        )
        db.add(created)
        db.flush()
        if not password:
            generated = raw_password
        audit.record(
            db,
            actor=user,
            action=AuditAction.CREATE,
            entity_type="user",
            entity_id=created.id,
            details={"email": created.email, "role": created.role.value},
            request=request,
        )
    except (PydanticValidationError, ValidationError, ConflictError) as exc:
        message = validation_message(exc) if isinstance(exc, PydanticValidationError) else str(exc)
        return RedirectResponse(f"/admin/users?error={quote(message)}", status_code=303)

    return render(
        request,
        "admin/users.html",
        created_password=generated,
        created_email=created.email,
        **_users_context(db, user),
    )


@router.post("/admin/users/{user_id}/role")
def admin_user_role(
    user_id: UUID,
    request: Request,
    role: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    target = db.get(User, user_id)
    if target is None or target.org_id != user.org_id:
        return RedirectResponse("/admin/users?error=User+not+found", status_code=303)
    new_role = Role(role)
    if not user.is_super_admin and new_role.is_admin_role:
        return RedirectResponse(
            "/admin/users?error=Only+super+admins+can+add+admins", status_code=303
        )
    if target.role.is_admin_role and not new_role.is_admin_role:
        active_admins = int(
            db.scalar(
                select(func.count(User.id)).where(
                    User.org_id == user.org_id,
                    User.role.in_([Role.ADMIN, Role.SUPER_ADMIN]),
                    User.active.is_(True),
                )
            )
            or 0
        )
        if active_admins <= 1:
            return RedirectResponse(
                "/admin/users?error=The+last+active+administrator+cannot+be+demoted", status_code=303
            )
    target.role = new_role
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="user",
        entity_id=target.id,
        details={"role": new_role.value},
        request=request,
    )
    return RedirectResponse("/admin/users?msg=Role+updated", status_code=303)


@router.post("/admin/users/{user_id}/active")
def admin_user_active(
    user_id: UUID,
    request: Request,
    active: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    target = db.get(User, user_id)
    if target is None or target.org_id != user.org_id:
        return RedirectResponse("/admin/users?error=User+not+found", status_code=303)
    if target.id == user.id and active != "1":
        return RedirectResponse("/admin/users?error=You+cannot+deactivate+yourself", status_code=303)
    target.active = active == "1"
    if not target.active:
        revoke_all_sessions(db, target.id)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="user",
        entity_id=target.id,
        details={"active": target.active},
        request=request,
    )
    return RedirectResponse("/admin/users?msg=User+status+updated", status_code=303)


@router.post("/admin/users/{user_id}/reset-password")
def admin_user_reset_password(
    user_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    target = db.get(User, user_id)
    if target is None or target.org_id != user.org_id:
        return RedirectResponse("/admin/users?error=User+not+found", status_code=303)
    new_password = generate_password()
    target.password_hash = hash_password(new_password)
    target.must_change_password = True
    revoke_all_sessions(db, target.id)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="user",
        entity_id=target.id,
        details={"password_reset": True},
        request=request,
    )
    return render(
        request,
        "admin/users.html",
        created_password=new_password,
        created_email=target.email,
        **_users_context(db, user),
    )


@router.get("/admin/audit")
def admin_audit(
    request: Request,
    action: str = "",
    entity: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.AUDITOR)),
):
    page = max(1, page)
    stmt = select(AuditEvent).where(AuditEvent.org_id == user.org_id)
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    if entity:
        stmt = stmt.where(AuditEvent.entity_type == entity)
    total = int(db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)
    events = list(
        db.scalars(
            stmt.order_by(AuditEvent.created_at.desc())
            .limit(AUDIT_LIMIT)
            .offset((page - 1) * AUDIT_LIMIT)
        ).all()
    )
    entity_types = list(
        db.scalars(
            select(AuditEvent.entity_type)
            .where(AuditEvent.org_id == user.org_id)
            .distinct()
            .order_by(AuditEvent.entity_type)
        ).all()
    )
    return render(
        request,
        "admin/audit.html",
        events=events,
        total=total,
        page=page,
        pages=max(1, (total + AUDIT_LIMIT - 1) // AUDIT_LIMIT),
        action=action,
        entity=entity,
        actions=list(AuditAction),
        entity_types=entity_types,
    )


@router.get("/admin/settings")
def admin_settings(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
    org_id: str | None = None,
):
    org = _selected_org(db, user, org_id)
    if org is None:
        return RedirectResponse("/admin/settings?error=Organisation+not+found", status_code=303)
    organisations = []
    if user.is_super_admin:
        organisations = list(
            db.scalars(select(Organization).order_by(Organization.name)).all()
        )
    return render(
        request,
        "admin/settings.html",
        organization=org,
        organisations=organisations,
        countries=list_country_profiles(),
        **_data_counts(db, org.id),
    )


@router.post("/admin/settings")
async def admin_settings_update(
    request: Request,
    name: str = Form(...),
    legal_name: str = Form(""),
    country_code: str = Form(""),
    timezone: str = Form("Asia/Kolkata"),
    currency: str = Form("INR"),
    address: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
    org_id: str | None = None,
):
    org = _selected_org(db, user, org_id)
    if org is None or (not user.is_super_admin and org.id != user.org_id):
        return RedirectResponse("/admin/settings?error=Organisation+not+found", status_code=303)
    org.name = name.strip()
    org.legal_name = legal_name.strip() or None
    if country_code.strip():
        country = get_country_profile(country_code)
        if country is not None:
            org.country_code = country.code
    org.timezone = timezone.strip() or "Asia/Kolkata"
    org.currency = currency.strip().upper()[:3] or "INR"
    org.address = address.strip() or None
    form = await request.form()
    from ..features import set_feature

    changed_features = {}
    for flag in ("sso", "scim", "mfa_required", "billing", "object_storage"):
        if "features_form" in form:
            enabled = str(form.get(flag)).lower() in {"on", "1", "true", "yes"}
            set_feature(org, flag, enabled)
            changed_features[flag] = enabled
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="organization",
        entity_id=org.id,
        details={
            "name": org.name,
            "country_code": org.country_code,
            "timezone": org.timezone,
            "currency": org.currency,
            "features": changed_features,
        },
        request=request,
    )
    return RedirectResponse("/admin/settings?msg=Settings+saved", status_code=303)


@router.post("/admin/settings/region")
def admin_settings_apply_region(
    request: Request,
    country_code: str = Form(...),
    year: str = Form(""),
    update_org: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
    org_id: str | None = None,
):
    """Seed leave types and public holidays from a top-10 economy region pack."""
    from ..regions import apply_region_pack, get_region

    org = _selected_org(db, user, org_id)
    pack = get_region(country_code)
    if org is None or pack is None:
        return RedirectResponse("/admin/settings?error=Unknown+region", status_code=303)
    try:
        parsed_year = int(year) if year.strip() else None
    except ValueError:
        parsed_year = None
    try:
        summary = apply_region_pack(
            db,
            org,
            pack.code,
            year=parsed_year,
            update_org=update_org.lower() in {"on", "1", "true", "yes"},
            actor=user,
        )
    except ValueError as exc:
        return RedirectResponse(
            f"/admin/settings?error={quote(str(exc))}", status_code=303
        )
    message = (
        f"Applied {summary['country']}: {summary['leave_type_created'] + summary['leave_type_updated']} "
        f"leave type, {summary['holidays_created']} holidays"
    )
    return RedirectResponse(f"/admin/settings?msg={quote(message)}", status_code=303)


@router.get("/admin/billing")
def admin_billing(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    from ..billing import format_usage, get_subscription, list_plans, usage_from_model

    org = _selected_org(db, user, None)
    row = get_subscription(db, org.id if org else user.org_id)
    assert row is not None
    return render(
        request,
        "admin/billing.html",
        organization=org,
        plans=list_plans(),
        usage=format_usage(usage_from_model(row)),
        current_plan=row.plan_code,
    )


@router.post("/admin/billing")
def admin_billing_update(
    request: Request,
    plan_code: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    from ..billing import set_subscription_plan

    try:
        row = set_subscription_plan(db, user.org_id, plan_code)
    except ValueError as exc:
        return RedirectResponse(f"/admin/billing?error={exc}", status_code=303)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="subscription",
        entity_id=str(row.id),
        details={"plan": row.plan_code},
        request=request,
    )
    return RedirectResponse("/admin/billing?msg=Plan+updated", status_code=303)


@router.post("/admin/sample-data")
def admin_sample_seed(
    request: Request,
    count: int = Form(100),
    replace: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    if count < 10 or count > 1000:
        return RedirectResponse(
            "/admin/settings?error=Sample+headcount+must+be+between+10+and+1000",
            status_code=303,
        )
    try:
        result = seed_sample(
            db,
            org_id=user.org_id,
            actor=user,
            count=count,
            replace=replace == "1",
            request=request,
        )
    except (ValueError, ConflictError, ValidationError) as exc:
        return RedirectResponse(
            f"/admin/settings?error={quote(str(exc))}", status_code=303
        )
    message = (
        f"Sample data ready: {result.employees} employees, "
        f"{result.departments} departments, {result.positions} positions."
    )
    return RedirectResponse(f"/admin/settings?msg={quote(message)}", status_code=303)


@router.post("/admin/sample-data/clean")
def admin_sample_clean(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN)),
):
    result = clean_sample(db, org_id=user.org_id, actor=user, request=request)
    message = (
        f"Sample data removed: {result.employees} employees, "
        f"{result.departments} departments, {result.positions} positions. "
        "Real records were preserved."
    )
    return RedirectResponse(f"/admin/settings?msg={quote(message)}", status_code=303)


@router.get("/admin/import")
def admin_import(
    request: Request,
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return render(
        request,
        "admin/import.html",
        result=None,
        errors=[],
        auto_create=True,
        filename=None,
    )


@router.get("/admin/import/template.csv")
def admin_import_template_csv(
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return Response(
        content=template_csv(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="peawork-employee-import-template.csv"'
        },
    )


@router.get("/admin/import/template.xlsx")
def admin_import_template_xlsx(
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return _xlsx_response(template_workbook(), "peawork-employee-import-template.xlsx")


@router.post("/admin/import")
async def admin_import_upload(
    request: Request,
    file: UploadFile = File(...),
    auto_create: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    content = await file.read()
    filename = file.filename or ""
    try:
        result = import_employees(
            db,
            org_id=user.org_id,
            actor=user,
            filename=filename,
            content=content,
            auto_create=auto_create == "1",
            request=request,
        )
    except BulkImportError as exc:
        return render(
            request,
            "admin/import.html",
            status_code=422,
            result=None,
            errors=exc.errors,
            auto_create=auto_create == "1",
            filename=filename,
        )
    except ValidationError as exc:
        return render(
            request,
            "admin/import.html",
            status_code=422,
            result=None,
            errors=[RowError(0, str(exc))],
            auto_create=auto_create == "1",
            filename=filename,
        )
    return render(
        request,
        "admin/import.html",
        result=result,
        errors=[],
        auto_create=auto_create == "1",
        filename=filename,
    )


@router.get("/admin/reports")
def admin_reports(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.AUDITOR)),
):
    org = db.get(Organization, user.org_id)
    return render(
        request,
        "admin/reports.html",
        organization=org,
        **_data_counts(db, user.org_id),
    )


@router.get("/admin/reports/employees.xlsx")
def admin_report_employees(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.AUDITOR)),
):
    org = db.get(Organization, user.org_id)
    content = employees_workbook(db, org=org)
    audit.record(
        db,
        actor=user,
        action=AuditAction.DOWNLOAD,
        entity_type="report",
        entity_id="employees",
        details={"format": "xlsx"},
        request=request,
    )
    return _xlsx_response(content, "peawork-employees.xlsx")


@router.get("/admin/reports/full.xlsx")
def admin_report_full(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR, Role.AUDITOR)),
):
    org = db.get(Organization, user.org_id)
    content = full_workbook(db, org=org)
    audit.record(
        db,
        actor=user,
        action=AuditAction.DOWNLOAD,
        entity_type="report",
        entity_id="full",
        details={"format": "xlsx"},
        request=request,
    )
    return _xlsx_response(content, "peawork-full-report.xlsx")


@router.get("/admin/benefits")
def admin_benefits(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    return _render_benefits(request, db, user)


@router.post("/admin/benefits")
def admin_benefit_create(
    request: Request,
    name: str = Form(""),
    code: str = Form(""),
    benefit_type: str = Form("health_insurance"),
    country_code: str = Form(""),
    provider: str = Form(""),
    policy_number: str = Form(""),
    coverage_tier: str = Form("employee_only"),
    currency: str = Form(""),
    employer_contribution: str = Form("0"),
    employee_contribution: str = Form("0"),
    payroll_deduction: str = Form(""),
    waiting_period_days: str = Form("0"),
    active: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    values = {
        "name": name,
        "code": code,
        "benefit_type": benefit_type,
        "country_code": country_code,
        "provider": provider,
        "policy_number": policy_number,
        "coverage_tier": coverage_tier,
        "currency": currency,
        "employer_contribution": employer_contribution,
        "employee_contribution": employee_contribution,
        "waiting_period_days": waiting_period_days,
    }
    try:
        data = {
            **values,
            "name": text(name),
            "code": text(code),
            "country_code": text(country_code),
            "provider": text(provider),
            "policy_number": text(policy_number),
            "currency": text(currency),
            "employer_contribution": parse_decimal(employer_contribution) or 0,
            "employee_contribution": parse_decimal(employee_contribution) or 0,
            "payroll_deduction": payroll_deduction == "1",
            "waiting_period_days": int(waiting_period_days or 0),
            "active": active == "1",
        }
        payroll_service.create_benefit_plan(
            db, org_id=user.org_id, actor=user, data=data
        )
    except (ValueError, ValidationError, ConflictError) as exc:
        return _render_benefits(
            request, db, user, status_code=422, form_error=str(exc), values=values
        )
    return RedirectResponse(url="/admin/benefits", status_code=303)


@router.post("/admin/benefits/enroll")
def admin_benefit_enroll(
    request: Request,
    employee_id: str = Form(""),
    plan_id: str = Form(""),
    coverage_tier: str = Form(""),
    employee_premium: str = Form(""),
    employer_premium: str = Form(""),
    enrolled_on: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(Role.ADMIN, Role.HR)),
):
    try:
        employee_uuid = parse_uuid(employee_id, "employee")
        plan_uuid = parse_uuid(plan_id, "plan")
        if employee_uuid is None or plan_uuid is None:
            raise ValueError("Employee and plan are required")
        data = {
            "employee_id": str(employee_uuid),
            "plan_id": str(plan_uuid),
            "enrolled_on": parse_date(enrolled_on, "enrolled_on"),
        }
        if text(coverage_tier):
            data["coverage_tier"] = coverage_tier
        if text(employee_premium):
            data["employee_premium"] = parse_decimal(
                employee_premium, "employee premium"
            )
        if text(employer_premium):
            data["employer_premium"] = parse_decimal(
                employer_premium, "employer premium"
            )
        payroll_service.enroll_employee_in_benefit(
            db, org_id=user.org_id, actor=user, data=data
        )
    except (ValueError, ValidationError, ConflictError) as exc:
        return _render_benefits(
            request, db, user, status_code=422, form_error=str(exc)
        )
    return RedirectResponse(url="/admin/benefits", status_code=303)


def _render_benefits(
    request: Request,
    db: Session,
    user: User,
    *,
    status_code: int = 200,
    form_error: str | None = None,
    values: dict | None = None,
):
    plans = payroll_service.list_benefit_plans(db, user.org_id)
    enrollments = payroll_service.list_employee_benefits(db, user.org_id)
    employees = db.scalars(
        select(Employee)
        .where(Employee.org_id == user.org_id)
        .order_by(Employee.first_name, Employee.last_name)
    ).all()
    return render(
        request,
        "admin/benefits.html",
        status_code=status_code,
        form_error=form_error,
        values=values or {},
        plans=[payroll_service.benefit_plan_payload(plan) for plan in plans],
        family_plans=sum(
            1
            for plan in plans
            if plan.coverage_tier
            in {
                BenefitCoverageTier.FAMILY,
                BenefitCoverageTier.EMPLOYEE_SPOUSE,
                BenefitCoverageTier.EMPLOYEE_CHILDREN,
            }
        ),
        enrollments=[
            payroll_service.employee_benefit_payload(item) for item in enrollments
        ],
        employees=employees,
        employee_names={str(item.id): item.full_name for item in employees},
        countries=list_country_profiles(),
        benefit_types=[item.value for item in BenefitType],
        coverage_tiers=[item.value for item in BenefitCoverageTier],
    )


__all__ = ["router"]
