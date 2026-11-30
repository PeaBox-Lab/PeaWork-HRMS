"""SQLAlchemy models for the v3 expansion modules.

All records are organisation-scoped, timestamped and use string statuses so
that workflows can be reconfigured without an enum migration.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import TimestampMixin, bigint_pk, utcnow


class OrgRecord(TimestampMixin):
    """Common columns for every expansion record."""

    id: Mapped[int] = bigint_pk()
    org_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )


def _money() -> Mapped[Decimal | None]:
    return mapped_column(Numeric(16, 2), nullable=True)


def _ref(table: str) -> Mapped[UUID | None]:
    return mapped_column(ForeignKey(f"{table}.id", ondelete="SET NULL"), nullable=True, index=True)


class Requisition(OrgRecord, Base):
    __tablename__ = "requisitions"

    code: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[UUID | None] = _ref("departments")
    hiring_manager_id: Mapped[UUID | None] = _ref("employees")
    location: Mapped[str | None] = mapped_column(String(120))
    employment_type: Mapped[str | None] = mapped_column(String(40))
    headcount: Mapped[int] = mapped_column(default=1, nullable=False)
    salary_min: Mapped[Decimal | None] = _money()
    salary_max: Mapped[Decimal | None] = _money()
    currency: Mapped[str | None] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)
    opened_on: Mapped[date | None] = mapped_column(Date)
    closed_on: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_requisitions_org_code", "org_id", "code", unique=True),)


class Candidate(OrgRecord, Base):
    __tablename__ = "candidates"

    requisition_id: Mapped[UUID | None] = _ref("requisitions")
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(40))
    source: Mapped[str | None] = mapped_column(String(60))
    resume_url: Mapped[str | None] = mapped_column(String(500))
    current_employer: Mapped[str | None] = mapped_column(String(160))
    expected_salary: Mapped[Decimal | None] = _money()
    rating: Mapped[int | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(String(40), default="new", nullable=False, index=True)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_candidates_org_email", "org_id", "email"),)


class Interview(OrgRecord, Base):
    __tablename__ = "interviews"

    candidate_id: Mapped[UUID | None] = _ref("candidates")
    requisition_id: Mapped[UUID | None] = _ref("requisitions")
    interviewer_id: Mapped[UUID | None] = _ref("employees")
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stage: Mapped[str | None] = mapped_column(String(60))
    mode: Mapped[str | None] = mapped_column(String(40))
    score: Mapped[float | None] = mapped_column(default=None)
    feedback: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="scheduled", nullable=False, index=True)


class Offer(OrgRecord, Base):
    __tablename__ = "offers"

    candidate_id: Mapped[UUID | None] = _ref("candidates")
    requisition_id: Mapped[UUID | None] = _ref("requisitions")
    salary: Mapped[Decimal | None] = _money()
    currency: Mapped[str | None] = mapped_column(String(3))
    joining_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)


class ExitInterview(OrgRecord, Base):
    __tablename__ = "exit_interviews"

    employee_id: Mapped[UUID | None] = _ref("employees")
    interview_date: Mapped[date | None] = mapped_column(Date)
    interviewer_id: Mapped[UUID | None] = _ref("employees")
    reason: Mapped[str | None] = mapped_column(Text)
    feedback: Mapped[str | None] = mapped_column(Text)
    rehire_eligibility: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40), default="scheduled", nullable=False, index=True)


class Asset(OrgRecord, Base):
    __tablename__ = "assets"

    asset_tag: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str | None] = mapped_column(String(60))
    make_model: Mapped[str | None] = mapped_column(String(120))
    serial_number: Mapped[str | None] = mapped_column(String(120))
    location: Mapped[str | None] = mapped_column(String(120))
    purchase_date: Mapped[date | None] = mapped_column(Date)
    value: Mapped[Decimal | None] = _money()
    currency: Mapped[str | None] = mapped_column(String(3))
    custodian_id: Mapped[UUID | None] = _ref("employees")
    status: Mapped[str] = mapped_column(String(40), default="available", nullable=False, index=True)
    __table_args__ = (Index("ix_assets_org_tag", "org_id", "asset_tag", unique=True),)


class AssetAssignment(OrgRecord, Base):
    __tablename__ = "asset_assignments"

    asset_id: Mapped[UUID | None] = _ref("assets")
    employee_id: Mapped[UUID | None] = _ref("employees")
    assigned_on: Mapped[date | None] = mapped_column(Date)
    returned_on: Mapped[date | None] = mapped_column(Date)
    condition: Mapped[str | None] = mapped_column(String(80))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="assigned", nullable=False, index=True)


class ExpenseClaim(OrgRecord, Base):
    __tablename__ = "expense_claims"

    employee_id: Mapped[UUID | None] = _ref("employees")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(60))
    amount: Mapped[Decimal] = mapped_column(Numeric(16, 2), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3))
    spent_on: Mapped[date | None] = mapped_column(Date)
    receipt_url: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)
    approved_by: Mapped[UUID | None] = _ref("employees")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reimbursed_on: Mapped[date | None] = mapped_column(Date)


class Course(OrgRecord, Base):
    __tablename__ = "courses"

    code: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(120))
    category: Mapped[str | None] = mapped_column(String(60))
    duration_hours: Mapped[float | None] = mapped_column(default=None)
    mandatory: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)
    __table_args__ = (Index("ix_courses_org_code", "org_id", "code", unique=True),)


class LearningEnrollment(OrgRecord, Base):
    __tablename__ = "learning_enrollments"

    course_id: Mapped[UUID | None] = _ref("courses")
    employee_id: Mapped[UUID | None] = _ref("employees")
    enrolled_on: Mapped[date | None] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date)
    completed_on: Mapped[date | None] = mapped_column(Date)
    score: Mapped[float | None] = mapped_column(default=None)
    certificate_url: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(40), default="enrolled", nullable=False, index=True)
    __table_args__ = (
        Index("ix_learning_enrollments_org_course_employee", "org_id", "course_id", "employee_id"),
    )


class Certification(OrgRecord, Base):
    __tablename__ = "certifications"

    employee_id: Mapped[UUID | None] = _ref("employees")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    issuer: Mapped[str | None] = mapped_column(String(160))
    credential_id: Mapped[str | None] = mapped_column(String(120))
    issued_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)


class Survey(OrgRecord, Base):
    __tablename__ = "surveys"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(String(60))
    anonymous: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    starts_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    questions: Mapped[Any | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)


class SurveyResponse(OrgRecord, Base):
    __tablename__ = "survey_responses"

    survey_id: Mapped[UUID | None] = _ref("surveys")
    employee_id: Mapped[UUID | None] = _ref("employees")
    answers: Mapped[Any | None] = mapped_column(JSON)
    score: Mapped[float | None] = mapped_column(default=None)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(40), default="submitted", nullable=False, index=True)
    __table_args__ = (
        Index("ix_survey_responses_org_survey_employee", "org_id", "survey_id", "employee_id"),
    )


class GrievanceCase(OrgRecord, Base):
    __tablename__ = "grievance_cases"

    employee_id: Mapped[UUID | None] = _ref("employees")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(60))
    description: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str | None] = mapped_column(String(40))
    raised_by: Mapped[UUID | None] = _ref("employees")
    assigned_to: Mapped[UUID | None] = _ref("employees")
    resolution: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="open", nullable=False, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HealthSafetyIncident(OrgRecord, Base):
    __tablename__ = "health_safety_incidents"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    incident_on: Mapped[date | None] = mapped_column(Date)
    location: Mapped[str | None] = mapped_column(String(120))
    employee_id: Mapped[UUID | None] = _ref("employees")
    severity: Mapped[str | None] = mapped_column(String(40))
    injury: Mapped[str | None] = mapped_column(String(120))
    action_taken: Mapped[str | None] = mapped_column(Text)
    reported_by: Mapped[UUID | None] = _ref("employees")
    status: Mapped[str] = mapped_column(String(40), default="open", nullable=False, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConsentRecord(OrgRecord, Base):
    __tablename__ = "consent_records"

    employee_id: Mapped[UUID | None] = _ref("employees")
    purpose: Mapped[str] = mapped_column(String(200), nullable=False)
    lawful_basis: Mapped[str | None] = mapped_column(String(80))
    consented: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence_url: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)


class DSARRequest(OrgRecord, Base):
    __tablename__ = "dsar_requests"

    employee_id: Mapped[UUID | None] = _ref("employees")
    requester_email: Mapped[str | None] = mapped_column(String(255))
    request_type: Mapped[str | None] = mapped_column(String(60))
    details: Mapped[str | None] = mapped_column(Text)
    received_on: Mapped[date | None] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="open", nullable=False, index=True)
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiKey(OrgRecord, Base):
    __tablename__ = "api_keys"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    scopes: Mapped[Any | None] = mapped_column(JSON)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)
    __table_args__ = (Index("ix_api_keys_org_prefix", "org_id", "prefix", unique=True),)


class WebhookEndpoint(OrgRecord, Base):
    __tablename__ = "webhook_endpoints"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    events: Mapped[Any | None] = mapped_column(JSON)
    secret_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookDelivery(OrgRecord, Base):
    __tablename__ = "webhook_deliveries"

    endpoint_id: Mapped[UUID | None] = _ref("webhook_endpoints")
    event: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[Any | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalTask(OrgRecord, Base):
    __tablename__ = "approval_tasks"

    module_key: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    record_id: Mapped[int] = mapped_column(nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    requester_id: Mapped[UUID | None] = _ref("employees")
    assignee_id: Mapped[UUID | None] = _ref("employees")
    due_on: Mapped[date | None] = mapped_column(Date)
    decision: Mapped[str | None] = mapped_column(String(40))
    notes: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)


class AnalyticsSnapshot(OrgRecord, Base):
    __tablename__ = "analytics_snapshots"

    period: Mapped[str] = mapped_column(String(40), nullable=False)
    metrics: Mapped[Any | None] = mapped_column(JSON)
    generated_by: Mapped[UUID | None] = _ref("users")
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="saved", nullable=False)


class ScheduledReport(OrgRecord, Base):
    __tablename__ = "scheduled_reports"

    name: Mapped[str] = mapped_column(String(160), nullable=False)
    report_type: Mapped[str | None] = mapped_column(String(60))
    recipients: Mapped[Any | None] = mapped_column(JSON)
    schedule: Mapped[str | None] = mapped_column(String(60))
    format: Mapped[str | None] = mapped_column(String(20))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(40), default="active", nullable=False, index=True)


class CompensationCycle(OrgRecord, Base):
    __tablename__ = "compensation_cycles"

    name: Mapped[str] = mapped_column(String(160), nullable=False)
    period: Mapped[str | None] = mapped_column(String(40))
    budget: Mapped[Decimal | None] = _money()
    currency: Mapped[str | None] = mapped_column(String(3))
    starts_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)
    notes: Mapped[str | None] = mapped_column(Text)


class CompensationReview(OrgRecord, Base):
    __tablename__ = "compensation_reviews"

    cycle_id: Mapped[UUID | None] = _ref("compensation_cycles")
    employee_id: Mapped[UUID | None] = _ref("employees")
    current_salary: Mapped[Decimal | None] = _money()
    proposed_salary: Mapped[Decimal | None] = _money()
    increase_pct: Mapped[float | None] = mapped_column(default=None)
    rating: Mapped[str | None] = mapped_column(String(40))
    recommendation: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)
    approved_by: Mapped[UUID | None] = _ref("employees")


class WorkforcePlan(OrgRecord, Base):
    __tablename__ = "workforce_plans"

    title: Mapped[str] = mapped_column(String(160), nullable=False)
    period: Mapped[str | None] = mapped_column(String(40))
    department_id: Mapped[UUID | None] = _ref("departments")
    current_headcount: Mapped[int | None] = mapped_column(default=None)
    planned_headcount: Mapped[int | None] = mapped_column(default=None)
    budget: Mapped[Decimal | None] = _money()
    currency: Mapped[str | None] = mapped_column(String(3))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False, index=True)


class ESignature(OrgRecord, Base):
    __tablename__ = "e_signatures"

    document_title: Mapped[str] = mapped_column(String(200), nullable=False)
    signer_employee_id: Mapped[UUID | None] = _ref("employees")
    signer_email: Mapped[str | None] = mapped_column(String(255))
    document_url: Mapped[str | None] = mapped_column(String(500))
    signed_name: Mapped[str | None] = mapped_column(String(160))
    ip: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
