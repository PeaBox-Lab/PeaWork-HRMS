"""Configurable country/region packs for the world's largest economies.

Packs are data, not law: they provide opinionated defaults for currency,
timezone, leave, public holidays, payroll tax and social contributions.  Every
organisation can override them through its own settings; the values here are a
safe starting point for breadth-first global HR support.
"""

from .apply import apply_region_pack
from .models import (
    HolidayRule,
    LeaveRule,
    PayrollComponents,
    RegionPack,
    SocialContribution,
    TaxBracket,
)
from .packs import REGION_CODES, REGION_PACKS
from .service import (
    annual_leave_days,
    generate_public_holidays,
    get_region,
    list_regions,
    payroll_components,
    region_for,
    region_summary,
    social_contribution_lines,
)

__all__ = [
    "apply_region_pack",
    "HolidayRule",
    "LeaveRule",
    "PayrollComponents",
    "RegionPack",
    "SocialContribution",
    "TaxBracket",
    "REGION_CODES",
    "REGION_PACKS",
    "annual_leave_days",
    "generate_public_holidays",
    "get_region",
    "list_regions",
    "payroll_components",
    "region_for",
    "region_summary",
    "social_contribution_lines",
]
