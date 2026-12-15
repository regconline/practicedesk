"""Small form helpers."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.db.models import QuerySet


def limit_choices(field: forms.Field, queryset: QuerySet[Any]) -> None:
    """Restrict a model choice field to a queryset (always the current practice's rows)."""
    cast(forms.ModelChoiceField, field).queryset = queryset  # type: ignore[type-arg]
