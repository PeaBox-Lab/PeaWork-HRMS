"""PeaWork v3 expansion modules.

This package adds the HR/HCMS capabilities that were missing from v2 while
keeping the existing FastAPI + SQLAlchemy + Alembic + Jinja2 stack intact.

Modules are described declaratively in :mod:`peawork.expansion.registry` and
share a generic, org-scoped, audited service layer. New modules can therefore
be added by defining a model plus one registry entry.
"""

from . import models  # noqa: F401  (register SQLAlchemy mappings)

__all__ = ["models"]
