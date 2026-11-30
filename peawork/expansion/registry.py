"""Declarative registry of all v3 expansion modules.

A module is a SQLAlchemy model plus its field metadata, workflow and access
rules. The generic API, service and web UI are driven entirely by this file,
so adding a new HR capability does not require duplicating CRUD code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..domain import Role
from . import models as m

# Field kinds: s=string, t=text, i=integer, f=float, m=money, d=date,
#              dt=datetime, b=boolean, j=json, u=uuid reference.
KINDS = {"s", "t", "i", "f", "m", "d", "dt", "b", "j", "u"}


@dataclass(frozen=True)
class Field:
    name: str
    kind: str = "s"
    required: bool = False
    options: tuple[str, ...] | None = None
    label: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"Unsupported field kind {self.kind!r} for {self.name}")

    @property
    def title(self) -> str:
        return self.label or self.name.replace("_", " ").title()


def f(
    name: str,
    kind: str = "s",
    required: bool = False,
    options: tuple[str, ...] | None = None,
    label: str = "",
) -> Field:
    return Field(name, kind, required, options, label)


HR = (Role.ADMIN, Role.HR, Role.MANAGER)
ADMINS = (Role.ADMIN, Role.SUPER_ADMIN)
PEOPLE = (Role.ADMIN, Role.HR, Role.MANAGER, Role.PAYROLL)

SIMPLE = {
    "draft": ("submitted", "cancelled"),
    "submitted": ("approved", "rejected", "draft"),
    "approved": ("cancelled",),
    "rejected": ("draft",),
    "cancelled": (),
}
REVIEW = {
    "open": ("in_review", "closed"),
    "in_review": ("resolved", "escalated", "open"),
    "escalated": ("resolved", "open"),
    "resolved": ("closed", "open"),
    "closed": ("open",),
}
ACTIVE = {
    "active": ("inactive",),
    "inactive": ("active",),
}
LEARNING = {
    "enrolled": ("in_progress", "cancelled"),
    "in_progress": ("completed", "cancelled"),
    "completed": ("enrolled",),
    "cancelled": ("enrolled",),
}


@dataclass(frozen=True)
class ModuleSpec:
    key: str
    label: str
    category: str
    phase: int
    model: type
    fields: tuple[Field, ...]
    transitions: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(SIMPLE))
    roles: tuple[Role, ...] = HR
    self_service: bool = False
    employee_field: str = "employee_id"
    approval_states: frozenset[str] = frozenset()
    description: str = ""

    @property
    def states(self) -> tuple[str, ...]:
        return tuple(self.transitions.keys())

    @property
    def status_field(self) -> str:
        return "status"

    def field(self, name: str) -> Field | None:
        return next((item for item in self.fields if item.name == name), None)

    @property
    def list_columns(self) -> tuple[Field, ...]:
        return tuple(self.fields[:6])


MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec(
        key="requisitions",
        label="Job requisitions",
        category="Talent acquisition",
        phase=1,
        model=m.Requisition,
        fields=(
            f("code", required=True), f("title", required=True), f("department_id", "u"),
            f("hiring_manager_id", "u"), f("location"), f("employment_type"),
            f("headcount", "i"), f("salary_min", "m"), f("salary_max", "m"), f("currency"),
            f("status", options=tuple(SIMPLE)), f("opened_on", "d"), f("closed_on", "d"),
            f("description", "t"),
        ),
        approval_states=frozenset({"submitted"}),
        description="Open, approve and close hiring requests with budget and headcount.",
    ),
    ModuleSpec(
        key="candidates",
        label="Candidates",
        category="Talent acquisition",
        phase=1,
        model=m.Candidate,
        fields=(
            f("first_name", required=True), f("last_name", required=True), f("email", required=True),
            f("phone"), f("source"), f("resume_url"), f("current_employer"),
            f("expected_salary", "m"), f("rating", "i"), f("status", options=(
                "new", "screening", "interview", "offer", "hired", "rejected")),
            f("requisition_id", "u"), f("consent_at", "dt"),
        ),
        transitions={
            "new": ("screening", "rejected"), "screening": ("interview", "rejected"),
            "interview": ("offer", "rejected"), "offer": ("hired", "rejected"),
            "hired": (), "rejected": ("new",),
        },
        description="Candidate pipeline with consent capture and structured stages.",
    ),
    ModuleSpec(
        key="interviews",
        label="Interviews",
        category="Talent acquisition",
        phase=1,
        model=m.Interview,
        fields=(
            f("candidate_id", "u"), f("requisition_id", "u"), f("interviewer_id", "u"),
            f("scheduled_at", "dt"), f("stage"), f("mode"),
            f("score", "f"), f("feedback", "t"),
            f("status", options=("scheduled", "completed", "cancelled", "no_show")),
        ),
        transitions={
            "scheduled": ("completed", "cancelled", "no_show"),
            "completed": (), "cancelled": ("scheduled",), "no_show": ("scheduled",),
        },
        description="Interview scheduling, scorecards and structured feedback.",
    ),
    ModuleSpec(
        key="offers",
        label="Offers",
        category="Talent acquisition",
        phase=1,
        model=m.Offer,
        fields=(
            f("candidate_id", "u"), f("requisition_id", "u"), f("salary", "m"), f("currency"),
            f("joining_date", "d"), f("status", options=(
                "draft", "submitted", "approved", "sent", "accepted", "declined", "cancelled")),
            f("sent_at", "dt"), f("accepted_at", "dt"), f("notes", "t"),
        ),
        transitions={
            "draft": ("submitted", "cancelled"), "submitted": ("approved", "rejected"),
            "approved": ("sent", "cancelled"), "sent": ("accepted", "declined"),
            "accepted": (), "declined": ("draft",), "rejected": ("draft",),
            "cancelled": ("draft",),
        },
        approval_states=frozenset({"submitted"}),
        description="Offer approval and acceptance tracking, ready to hand over to onboarding.",
    ),
    ModuleSpec(
        key="e_signatures",
        label="E-signatures",
        category="Onboarding & lifecycle",
        phase=1,
        model=m.ESignature,
        fields=(
            f("document_title", required=True), f("signer_employee_id", "u"), f("signer_email"),
            f("document_url"), f("signed_name"), f("ip"),
            f("status", options=("pending", "signed", "declined", "cancelled")),
            f("signed_at", "dt"),
        ),
        transitions={
            "pending": ("signed", "declined", "cancelled"),
            "signed": (), "declined": ("pending",), "cancelled": ("pending",),
        },
        self_service=True,
        employee_field="signer_employee_id",
        description="Electronic signature requests for contracts, policies and NDAs.",
    ),
    ModuleSpec(
        key="exit_interviews",
        label="Exit interviews",
        category="Onboarding & lifecycle",
        phase=2,
        model=m.ExitInterview,
        fields=(
            f("employee_id", "u"), f("interview_date", "d"), f("interviewer_id", "u"),
            f("reason", "t"), f("feedback", "t"),
            f("rehire_eligibility", options=("yes", "no", "conditional")),
            f("status", options=("scheduled", "completed", "cancelled")),
        ),
        transitions={
            "scheduled": ("completed", "cancelled"),
            "completed": (), "cancelled": ("scheduled",),
        },
        description="Structured exit feedback and rehire eligibility.",
    ),
    ModuleSpec(
        key="assets",
        label="Assets",
        category="Workforce operations",
        phase=2,
        model=m.Asset,
        fields=(
            f("asset_tag", required=True), f("name", required=True), f("category"),
            f("make_model"), f("serial_number"), f("location"), f("purchase_date", "d"),
            f("value", "m"), f("currency"), f("custodian_id", "u"),
            f("status", options=("available", "assigned", "maintenance", "retired")),
        ),
        transitions={
            "available": ("assigned", "maintenance", "retired"),
            "assigned": ("available", "maintenance", "retired"),
            "maintenance": ("available", "retired"), "retired": ("available",),
        },
        roles=PEOPLE,
        description="Asset register with tags, custodians and lifecycle states.",
    ),
    ModuleSpec(
        key="asset_assignments",
        label="Asset assignments",
        category="Workforce operations",
        phase=2,
        model=m.AssetAssignment,
        fields=(
            f("asset_id", "u"), f("employee_id", "u"), f("assigned_on", "d"),
            f("returned_on", "d"), f("condition"), f("notes", "t"),
            f("status", options=("assigned", "returned", "lost")),
        ),
        transitions={
            "assigned": ("returned", "lost"), "returned": (), "lost": ("returned",),
        },
        description="Issue and recover equipment with condition checks.",
    ),
    ModuleSpec(
        key="expense_claims",
        label="Expense claims",
        category="Workforce operations",
        phase=2,
        model=m.ExpenseClaim,
        fields=(
            f("title", required=True), f("employee_id", "u"), f("category"),
            f("amount", "m", required=True), f("currency"), f("spent_on", "d"),
            f("receipt_url"), f("description", "t"),
            f("status", options=("draft", "submitted", "approved", "reimbursed", "rejected")),
            f("approved_by", "u"), f("approved_at", "dt"), f("reimbursed_on", "d"),
        ),
        transitions={
            "draft": ("submitted", "cancelled"),
            "submitted": ("approved", "rejected", "draft"),
            "approved": ("reimbursed", "cancelled"), "reimbursed": (),
            "rejected": ("draft",), "cancelled": (),
        },
        self_service=True,
        approval_states=frozenset({"submitted"}),
        description="Receipt-backed claims with policy review and payroll-ready reimbursement.",
    ),
    ModuleSpec(
        key="courses",
        label="Courses",
        category="Learning & development",
        phase=3,
        model=m.Course,
        fields=(
            f("code", required=True), f("title", required=True), f("provider"), f("category"),
            f("duration_hours", "f"), f("mandatory", "b"), f("description", "t"),
            f("status", options=("active", "archived")),
        ),
        transitions={"active": ("archived",), "archived": ("active",)},
        description="Course catalogue including mandatory compliance training.",
    ),
    ModuleSpec(
        key="learning_enrollments",
        label="Learning enrollments",
        category="Learning & development",
        phase=3,
        model=m.LearningEnrollment,
        fields=(
            f("course_id", "u"), f("employee_id", "u"), f("enrolled_on", "d"), f("due_on", "d"),
            f("completed_on", "d"), f("score", "f"), f("certificate_url"),
            f("status", options=tuple(LEARNING)),
        ),
        transitions=LEARNING,
        self_service=True,
        description="Assignments, completion tracking and certificates.",
    ),
    ModuleSpec(
        key="certifications",
        label="Certifications",
        category="Learning & development",
        phase=3,
        model=m.Certification,
        fields=(
            f("employee_id", "u"), f("name", required=True), f("issuer"), f("credential_id"),
            f("issued_on", "d"), f("expires_on", "d"),
            f("status", options=("active", "expired", "revoked")),
        ),
        transitions={
            "active": ("expired", "revoked"), "expired": ("active",), "revoked": ("active",),
        },
        description="Credential register with expiry tracking.",
    ),
    ModuleSpec(
        key="surveys",
        label="Surveys",
        category="Engagement",
        phase=3,
        model=m.Survey,
        fields=(
            f("title", required=True), f("description", "t"), f("type"),
            f("anonymous", "b"), f("starts_on", "d"), f("ends_on", "d"),
            f("questions", "j"), f("status", options=("draft", "active", "closed")),
        ),
        transitions={
            "draft": ("active", "cancelled"), "active": ("closed",),
            "closed": ("active",), "cancelled": ("draft",),
        },
        description="Pulse and engagement surveys with configurable questions.",
    ),
    ModuleSpec(
        key="survey_responses",
        label="Survey responses",
        category="Engagement",
        phase=3,
        model=m.SurveyResponse,
        fields=(
            f("survey_id", "u"), f("employee_id", "u"), f("answers", "j"), f("score", "f"),
            f("submitted_at", "dt"), f("status", options=("submitted", "withdrawn")),
        ),
        transitions={"submitted": ("withdrawn",), "withdrawn": ("submitted",)},
        self_service=True,
        description="Employee responses, with anonymity supported at survey level.",
    ),
    ModuleSpec(
        key="grievance_cases",
        label="Grievance cases",
        category="Employee relations",
        phase=3,
        model=m.GrievanceCase,
        fields=(
            f("title", required=True), f("employee_id", "u"), f("category"),
            f("description", "t"), f("severity", options=("low", "medium", "high", "critical")),
            f("raised_by", "u"), f("assigned_to", "u"), f("resolution", "t"),
            f("status", options=tuple(REVIEW)), f("resolved_at", "dt"),
        ),
        transitions=REVIEW,
        self_service=True,
        approval_states=frozenset({"in_review"}),
        description="Confidential employee relations case tracking and resolution.",
    ),
    ModuleSpec(
        key="health_safety_incidents",
        label="Health & safety",
        category="Employee relations",
        phase=3,
        model=m.HealthSafetyIncident,
        fields=(
            f("title", required=True), f("description", "t"), f("incident_on", "d"),
            f("location"), f("employee_id", "u"),
            f("severity", options=("low", "medium", "high", "critical")), f("injury"),
            f("action_taken", "t"), f("reported_by", "u"),
            f("status", options=("open", "investigating", "closed")), f("closed_at", "dt"),
        ),
        transitions={
            "open": ("investigating", "closed"), "investigating": ("closed", "open"),
            "closed": ("open",),
        },
        self_service=True,
        approval_states=frozenset({"investigating"}),
        description="Incident reporting, investigation and corrective action.",
    ),
    ModuleSpec(
        key="consent_records",
        label="Consent register",
        category="Privacy & compliance",
        phase=3,
        model=m.ConsentRecord,
        fields=(
            f("employee_id", "u"), f("purpose", required=True), f("lawful_basis"),
            f("consented", "b"), f("consented_at", "dt"), f("withdrawn_at", "dt"),
            f("evidence_url"), f("status", options=("active", "withdrawn", "expired")),
        ),
        transitions={
            "active": ("withdrawn", "expired"), "withdrawn": ("active",),
            "expired": ("active",),
        },
        self_service=True,
        description="Purpose-level consent, lawful basis and withdrawal evidence.",
    ),
    ModuleSpec(
        key="dsar_requests",
        label="Data subject requests",
        category="Privacy & compliance",
        phase=3,
        model=m.DSARRequest,
        fields=(
            f("employee_id", "u"), f("requester_email"), f("request_type"),
            f("details", "t"), f("received_on", "d"), f("due_on", "d"), f("notes", "t"),
            f("status", options=("open", "in_progress", "fulfilled", "rejected")),
            f("fulfilled_at", "dt"),
        ),
        transitions={
            "open": ("in_progress", "rejected"), "in_progress": ("fulfilled", "rejected"),
            "fulfilled": (), "rejected": ("open",),
        },
        self_service=True,
        approval_states=frozenset({"in_progress"}),
        description="DSAR intake, deadlines, fulfilment and audit trail.",
    ),
    ModuleSpec(
        key="compensation_cycles",
        label="Compensation cycles",
        category="Compensation",
        phase=4,
        model=m.CompensationCycle,
        fields=(
            f("name", required=True), f("period"), f("budget", "m"), f("currency"),
            f("starts_on", "d"), f("ends_on", "d"), f("notes", "t"),
            f("status", options=tuple(SIMPLE)),
        ),
        approval_states=frozenset({"submitted"}),
        roles=(Role.ADMIN, Role.HR, Role.PAYROLL),
        description="Annual and mid-year review cycles with budget control.",
    ),
    ModuleSpec(
        key="compensation_reviews",
        label="Compensation reviews",
        category="Compensation",
        phase=4,
        model=m.CompensationReview,
        fields=(
            f("cycle_id", "u"), f("employee_id", "u"), f("current_salary", "m"),
            f("proposed_salary", "m"), f("increase_pct", "f"), f("rating"),
            f("recommendation", "t"), f("approved_by", "u"),
            f("status", options=tuple(SIMPLE)),
        ),
        approval_states=frozenset({"submitted"}),
        roles=(Role.ADMIN, Role.HR, Role.PAYROLL, Role.MANAGER),
        description="Per-employee merit recommendations and approvals.",
    ),
    ModuleSpec(
        key="workforce_plans",
        label="Workforce plans",
        category="Workforce planning",
        phase=4,
        model=m.WorkforcePlan,
        fields=(
            f("title", required=True), f("period"), f("department_id", "u"),
            f("current_headcount", "i"), f("planned_headcount", "i"),
            f("budget", "m"), f("currency"), f("notes", "t"),
            f("status", options=tuple(SIMPLE)),
        ),
        approval_states=frozenset({"submitted"}),
        roles=(Role.ADMIN, Role.HR, Role.MANAGER),
        description="Headcount budgets and hiring plans by department.",
    ),
    ModuleSpec(
        key="analytics_snapshots",
        label="Analytics snapshots",
        category="Analytics & integration",
        phase=4,
        model=m.AnalyticsSnapshot,
        fields=(
            f("period", required=True), f("metrics", "j"), f("generated_by", "u"),
            f("note", "t"), f("status", options=("saved", "archived")),
        ),
        transitions={"saved": ("archived",), "archived": ("saved",)},
        roles=ADMINS,
        description="Saved point-in-time people metrics for trend reporting.",
    ),
    ModuleSpec(
        key="scheduled_reports",
        label="Scheduled reports",
        category="Analytics & integration",
        phase=4,
        model=m.ScheduledReport,
        fields=(
            f("name", required=True), f("report_type"), f("recipients", "j"),
            f("schedule"), f("format", options=("csv", "xlsx", "pdf", "json")),
            f("last_run_at", "dt"), f("status", options=tuple(ACTIVE)),
        ),
        transitions=ACTIVE,
        roles=ADMINS,
        description="Recurring delivery of HR reports to configured recipients.",
    ),
    ModuleSpec(
        key="api_keys",
        label="API keys",
        category="Analytics & integration",
        phase=4,
        model=m.ApiKey,
        fields=(
            f("name", required=True), f("prefix"), f("scopes", "j"),
            f("last_used_at", "dt"), f("expires_at", "dt"),
            f("status", options=tuple(ACTIVE)),
        ),
        transitions=ACTIVE,
        roles=ADMINS,
        description="Scoped, hashed credentials for integrations (value shown once).",
    ),
    ModuleSpec(
        key="webhook_endpoints",
        label="Webhook endpoints",
        category="Analytics & integration",
        phase=4,
        model=m.WebhookEndpoint,
        fields=(
            f("name", required=True), f("url", required=True), f("events", "j"),
            f("secret_hash"), f("last_delivery_at", "dt"),
            f("status", options=tuple(ACTIVE)),
        ),
        transitions=ACTIVE,
        roles=ADMINS,
        description="Outbound event subscriptions for connected systems.",
    ),
    ModuleSpec(
        key="webhook_deliveries",
        label="Webhook deliveries",
        category="Analytics & integration",
        phase=4,
        model=m.WebhookDelivery,
        fields=(
            f("endpoint_id", "u"), f("event", required=True), f("payload", "j"),
            f("attempts", "i"), f("error", "t"), f("delivered_at", "dt"),
            f("status", options=("pending", "delivered", "failed")),
        ),
        transitions={
            "pending": ("delivered", "failed"), "failed": ("pending",),
            "delivered": (),
        },
        roles=ADMINS,
        description="Delivery log with retries and error details.",
    ),
    ModuleSpec(
        key="approval_tasks",
        label="Approval inbox",
        category="Analytics & integration",
        phase=4,
        model=m.ApprovalTask,
        fields=(
            f("module_key", required=True), f("record_id", "i", required=True),
            f("title", required=True), f("requester_id", "u"), f("assignee_id", "u"),
            f("due_on", "d"), f("decision", options=("approved", "rejected")),
            f("notes", "t"), f("decided_at", "dt"),
            f("status", options=("pending", "approved", "rejected", "cancelled")),
        ),
        transitions={
            "pending": ("approved", "rejected", "cancelled"),
            "approved": (), "rejected": (), "cancelled": (),
        },
        roles=HR,
        description="Cross-module approval queue with reminders and escalation hooks.",
    ),
)

BY_KEY: dict[str, ModuleSpec] = {spec.key: spec for spec in MODULES}

CATEGORIES: tuple[str, ...] = tuple(dict.fromkeys(spec.category for spec in MODULES))


def get_spec(key: str) -> ModuleSpec:
    try:
        return BY_KEY[key]
    except KeyError as exc:
        raise ValueError(f"Unknown module: {key}") from exc
