"""Patient files: numbering, search, duplicate warnings, SA ID checks and clinical access rules."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet

from audit.services import record
from core.crypto import blind_index
from patients.models import FileNumberCounter, Patient

ID_PURPOSE = "patients.patient.id_number"


def validate_sa_id(number: str) -> date:
    """Check an SA ID number's format, date and Luhn check digit. Returns the date of birth it encodes."""
    n = re.sub(r"\s", "", number)
    if not re.fullmatch(r"\d{13}", n):
        raise ValidationError("An SA ID number has 13 digits.")
    total = 0
    for i, ch in enumerate(reversed(n)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    if total % 10 != 0:
        raise ValidationError("That ID number's check digit doesn't match. Please check it.")
    yy, mm, dd = int(n[0:2]), int(n[2:4]), int(n[4:6])
    century = 2000 if yy <= date.today().year % 100 else 1900
    try:
        return date(century + yy, mm, dd)
    except ValueError as exc:
        raise ValidationError("That ID number has an impossible date of birth.") from exc


def next_file_number() -> str:
    with transaction.atomic():
        counter, _ = FileNumberCounter.objects.get_or_create()
        counter = FileNumberCounter.objects.select_for_update().get(pk=counter.pk)
        n = counter.next_number
        counter.next_number = n + 1
        counter.save(update_fields=["next_number"])
    return f"P{n:05d}"


def create_patient(**fields: Any) -> Patient:
    id_number = (fields.get("id_number") or "").replace(" ", "")
    if id_number:
        fields["id_number"] = id_number
        fields["id_index"] = blind_index(id_number, purpose=ID_PURPOSE)
    fields.setdefault("file_number", next_file_number())
    patient: Patient = Patient.objects.create(**fields)
    record("patient.created", target_type="patient", target_id=patient.public_id, patient_ref=patient.public_id)
    return patient


def set_id_number(patient: Patient, id_number: str) -> None:
    patient.id_number = id_number.replace(" ", "")
    patient.id_index = blind_index(patient.id_number, purpose=ID_PURPOSE) if patient.id_number else ""


def search(term: str) -> QuerySet[Patient]:
    """Name, date of birth (YYYY-MM-DD), phone, file number, or exact ID number."""
    term = term.strip()
    qs = Patient.objects.filter(is_archived=False, merged_into__isnull=True)
    if not term:
        return qs.none()
    digits = re.sub(r"\D", "", term)
    if len(digits) == 13 and digits == term.replace(" ", ""):
        return qs.filter(id_index=blind_index(digits, purpose=ID_PURPOSE))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", term):
        return qs.filter(date_of_birth=term)
    q = Q(file_number__iexact=term) | Q(legacy_file_number__iexact=term)
    if len(digits) >= 6:
        q |= Q(mobile__endswith=digits[-9:])
    for part in term.split():
        q |= Q(first_names__icontains=part) | Q(surname__icontains=part)
    if len(term.split()) > 1:
        a, b = term.split()[0], term.split()[-1]
        return qs.filter(Q(first_names__icontains=a, surname__icontains=b) | Q(file_number__iexact=term))
    return qs.filter(q)


def possible_duplicates(
    first_names: str, surname: str, date_of_birth: date, id_number: str = "", mobile: str = ""
) -> QuerySet[Patient]:
    q = Q(surname__iexact=surname, date_of_birth=date_of_birth) | Q(
        first_names__iexact=first_names, surname__iexact=surname, date_of_birth=date_of_birth
    )
    if id_number:
        q |= Q(id_index=blind_index(id_number.replace(" ", ""), purpose=ID_PURPOSE))
    if mobile:
        q |= Q(mobile=mobile, date_of_birth=date_of_birth)
    return Patient.objects.filter(q, merged_into__isnull=True)


def find_or_create_from_booking(data: dict[str, Any]) -> tuple[Patient, bool]:
    """Match a returning patient only on a strong signal (ID number, or name + DOB + phone/email)."""
    if data.get("id_number"):
        found = Patient.objects.filter(
            id_index=blind_index(data["id_number"].replace(" ", ""), purpose=ID_PURPOSE), merged_into__isnull=True
        ).first()
        if found:
            return found, False
    contact = Q()
    if data.get("mobile"):
        contact |= Q(mobile=data["mobile"])
    if data.get("email"):
        contact |= Q(email__iexact=data["email"])
    if contact:
        found = Patient.objects.filter(
            contact,
            first_names__iexact=data["first_names"],
            surname__iexact=data["surname"],
            date_of_birth=data["date_of_birth"],
            merged_into__isnull=True,
        ).first()
        if found:
            return found, False
    fields = {
        k: data.get(k, "")
        for k in (
            "first_names",
            "surname",
            "sex",
            "gender",
            "id_number",
            "passport_number",
            "mobile",
            "email",
            "address",
            "language",
            "access_needs",
        )
    }
    fields["date_of_birth"] = data["date_of_birth"]
    return create_patient(**fields), True


@transaction.atomic
def merge(keep: Patient, duplicate: Patient, reason: str) -> None:
    """Point the duplicate at the kept file. Nothing is deleted, so it can be undone."""
    if keep.pk == duplicate.pk:
        raise ValidationError("Choose two different files.")
    duplicate.merged_into = keep
    duplicate.is_archived = True
    duplicate.save(update_fields=["merged_into", "is_archived"])
    record(
        "patient.merged",
        target_type="patient",
        target_id=duplicate.public_id,
        patient_ref=keep.public_id,
        reason=reason,
    )


@transaction.atomic
def unmerge(duplicate: Patient, reason: str) -> None:
    duplicate.merged_into = None
    duplicate.is_archived = False
    duplicate.save(update_fields=["merged_into", "is_archived"])
    record("patient.unmerged", target_type="patient", target_id=duplicate.public_id, reason=reason)
