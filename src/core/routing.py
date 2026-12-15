"""Tenant-to-database routing layer (spec Part 3).

Today every practice lives in the "default" database. A Group client can later be moved to its own
database by setting Practice.db_alias and adding that alias to DATABASES; tenant-owned models are
then routed by the practice in context.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from core.context import current_practice_id


@lru_cache(maxsize=4096)
def _alias_for(practice_id: int) -> str:
    from practices.models import Practice

    return Practice.objects.filter(pk=practice_id).values_list("db_alias", flat=True).first() or "default"


def alias_for_practice(practice_id: int | None) -> str:
    return "default" if practice_id is None else _alias_for(practice_id)


class TenantDatabaseRouter:
    def _route(self, model: type[Any]) -> str | None:
        from core.models import TenantModel

        if issubclass(model, TenantModel):
            alias = alias_for_practice(current_practice_id())
            return alias if alias != "default" else None
        return None

    def db_for_read(self, model: type[Any], **hints: Any) -> str | None:
        return self._route(model)

    def db_for_write(self, model: type[Any], **hints: Any) -> str | None:
        return self._route(model)

    def allow_relation(self, obj1: Any, obj2: Any, **hints: Any) -> bool | None:
        return None

    def allow_migrate(self, db: str, app_label: str, model_name: str | None = None, **hints: Any) -> bool | None:
        return None
