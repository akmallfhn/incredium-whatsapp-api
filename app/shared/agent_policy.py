"""Mode uji Ailene diterapkan pada pesan masuk dan guard pekerja."""

from sqlalchemy import true
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import settings
from app.modules.tenant.entity import Tenant


def ai_tenant_allowed() -> ColumnElement[bool]:
    if not settings.ailene_ai_test_mode:
        return true()
    return Tenant.slug.is_distinct_from("ailene")
