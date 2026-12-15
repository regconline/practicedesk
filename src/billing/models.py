"""Practice billing: quotes, invoices, payments, allocations, credit notes, cash-up and claim-ready documents.

Money is Decimal with 2 places, never floating point. Issued invoices are locked; corrections are credit notes.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models

from core.crypto import EncryptedTextField
from core.models import TenantModel

ZERO = Decimal("0.00")


class NumberSequence(TenantModel):
    kind = models.CharField(max_length=4)  # INV, QUO, RCT, CRN
    next_number = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "kind"], name="uniq_number_sequence")]

    def __str__(self) -> str:
        return f"{self.kind} {self.next_number}"


class BillingItem(TenantModel):
    """The practice's own codes and prices (no copyrighted tariff codes are shipped)."""

    code = models.CharField(max_length=20)
    description = models.CharField(max_length=200)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    kind = models.CharField(
        max_length=12,
        default="service",
        choices=[("service", "Service"), ("procedure", "Procedure"), ("material", "Material")],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "code"], name="uniq_billing_code")]
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.description}"


class Invoice(TenantModel):
    class Kind(models.TextChoices):
        INVOICE = "invoice", "Invoice"
        QUOTE = "quote", "Quote"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ISSUED = "issued", "Issued"
        PART_PAID = "part_paid", "Part paid"
        PAID = "paid", "Paid"
        CREDITED = "credited", "Credited"

    class Claim(models.TextChoices):
        NOT_SUBMITTED = "not_submitted", "Not submitted"
        SUBMITTED = "submitted", "Submitted by practice"
        PAID = "paid", "Paid"
        PART_PAID = "part_paid", "Part paid"
        REJECTED = "rejected", "Rejected"
        PATIENT_TO_PAY = "patient_to_pay", "Patient to pay"

    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.INVOICE)
    number = models.CharField(max_length=20, blank=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="invoices")
    appointment = models.ForeignKey(
        "bookings.Appointment", on_delete=models.SET_NULL, null=True, blank=True, related_name="invoices"
    )
    practitioner = models.ForeignKey(
        "practices.PractitionerProfile", on_delete=models.PROTECT, null=True, blank=True, related_name="invoices"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    issued_at = models.DateTimeField(null=True, blank=True)
    service_date = models.DateField()
    due_on = models.DateField(null=True, blank=True)
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=ZERO)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    vat = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    paid = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    credited = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    # Medical aid (claim-ready). PracticeDesk prepares; the practice submits elsewhere.
    bill_medical_aid = models.BooleanField(default=False)
    scheme_name = models.CharField(max_length=120, blank=True)
    scheme_plan = models.CharField(max_length=120, blank=True)
    membership_number = EncryptedTextField(blank=True)
    dependant_code = models.CharField(max_length=10, blank=True)
    main_member_name = models.CharField(max_length=150, blank=True)
    authorisation_number = models.CharField(max_length=60, blank=True)
    icd10_codes = models.CharField(max_length=120, blank=True, help_text="Comma separated, primary first.")
    claim_status = models.CharField(max_length=16, choices=Claim.choices, default=Claim.NOT_SUBMITTED)
    claim_reference = models.CharField(max_length=60, blank=True)
    claim_updated_on = models.DateField(null=True, blank=True)
    claim_notes = models.CharField(max_length=300, blank=True)
    medical_aid_portion = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO, help_text="Expected from the scheme."
    )
    moved_to_patient = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["practice", "kind", "number"], condition=~models.Q(number=""), name="uniq_invoice_number"
            ),
            models.CheckConstraint(
                condition=models.Q(paid__gte=0, credited__gte=0, total__gte=0), name="invoice_amounts_not_negative"
            ),
        ]
        indexes = [models.Index(fields=["practice", "status", "issued_at"])]

    def __str__(self) -> str:
        return self.number or "Draft"

    @property
    def balance(self) -> Decimal:
        return (self.total - self.paid - self.credited).quantize(Decimal("0.01"))

    @property
    def is_locked(self) -> bool:
        return self.status != self.Status.DRAFT


class InvoiceLine(TenantModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    code = models.CharField(max_length=20, blank=True)
    description = models.CharField(max_length=200)
    icd10 = models.CharField(max_length=40, blank=True)
    quantity = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("1"))
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.description


class Payment(TenantModel):
    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Card machine"
        EFT = "eft", "EFT"
        LINK = "link", "Payment link"
        ONLINE = "online", "Online card"
        MEDICAL_AID = "medical_aid", "Medical aid"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=12, choices=Method.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Negative for a refund.")
    is_refund = models.BooleanField(default=False)
    is_deposit = models.BooleanField(default=False)
    reference = models.CharField(max_length=80, blank=True)
    provider_reference = models.CharField(max_length=100, null=True, blank=True, unique=True)
    receipt_number = models.CharField(max_length=20, blank=True)
    received_at = models.DateTimeField()
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-received_at"]
        indexes = [models.Index(fields=["practice", "received_at"])]

    def __str__(self) -> str:
        return self.receipt_number or "Payment"


class Allocation(TenantModel):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="allocations")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    def __str__(self) -> str:
        return str(self.amount)


class CreditNote(TenantModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="credit_notes")
    number = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=300)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    issued_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.number


class CashUp(TenantModel):
    day = models.DateField()
    staff = models.ForeignKey("staff.Membership", on_delete=models.PROTECT)
    method = models.CharField(max_length=12, choices=Payment.Method.choices)
    expected = models.DecimalField(max_digits=12, decimal_places=2)
    declared = models.DecimalField(max_digits=12, decimal_places=2)
    difference_reason = models.CharField(max_length=300, blank=True)
    closed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "day", "staff", "method"], name="uniq_cashup")]

    def __str__(self) -> str:
        return f"Cash-up {self.day}"

    @property
    def difference(self) -> Decimal:
        return self.declared - self.expected


class PracticeBanking(TenantModel):
    """Shown only on authenticated or sent documents. Changes need a fresh second factor and alert the owner."""

    bank_name = models.CharField(max_length=60)
    account_holder = models.CharField(max_length=120)
    account_number = EncryptedTextField()
    branch_code = models.CharField(max_length=10)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice"], name="uniq_practice_banking")]

    def __str__(self) -> str:
        return self.bank_name


class GatewayAccount(TenantModel):
    """The practice's OWN online payment account. Card numbers never touch PracticeDesk."""

    class Provider(models.TextChoices):
        PAYSTACK = "paystack", "Paystack"
        YOCO = "yoco", "Yoco"

    provider = models.CharField(max_length=10, choices=Provider.choices)
    secret_key = EncryptedTextField()
    webhook_secret = EncryptedTextField(blank=True)
    is_active = models.BooleanField(default=True)
    connected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "provider"], name="uniq_gateway")]

    def __str__(self) -> str:
        return self.get_provider_display()


class OnlinePayment(TenantModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="online_payments")
    provider = models.CharField(max_length=10)
    reference = models.CharField(max_length=60, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=10, default="pending")
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.reference


class OnlineReference(models.Model):
    """Maps a provider reference to its practice so webhooks (which carry no practice) can be routed safely."""

    reference = models.CharField(max_length=60, unique=True)
    practice_id = models.BigIntegerField()
    provider = models.CharField(max_length=10)

    def __str__(self) -> str:
        return self.reference
