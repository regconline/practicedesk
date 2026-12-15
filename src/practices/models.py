"""The tenant registry. These tables hold no patient data and are readable by host resolution."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from core.models import TenantModel

slug_validator = RegexValidator(
    r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$",
    "Use 3 to 40 lowercase letters, numbers and hyphens, not starting or ending with a hyphen.",
)

RESERVED_SLUGS = frozenset(
    {"www", "practicedesk", "docs", "api", "admin", "mail", "app", "static", "status", "help", "support", "book", "b"}
)


class Practice(models.Model):
    class Status(models.TextChoices):
        TRIAL = "trial", "Free trial"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Bookings paused"  # unpaid: new bookings stop; records and export stay available
        CANCELLED = "cancelled", "Cancelled"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    slug = models.SlugField(max_length=40, unique=True, validators=[slug_validator])
    name = models.CharField(max_length=120)
    plan = models.ForeignKey("subscriptions.Plan", on_delete=models.PROTECT, related_name="practices")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.TRIAL)
    trial_ends_on = models.DateField(null=True, blank=True)

    idle_lock_minutes = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(10)],
        help_text="Lock the screen after this many idle minutes (10 at most).",
    )
    session_max_hours = models.PositiveSmallIntegerField(
        default=12,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        help_text="Sign staff out after this many hours (12 at most).",
    )

    # ---- Practice details (setup step 2) ----
    legal_name = models.CharField(max_length=160, blank=True)
    practice_number = models.CharField(max_length=30, blank=True, help_text="BHF practice number.")
    phone = models.CharField(max_length=20, blank=True)
    whatsapp = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    map_link = models.URLField(blank=True)
    parking_notes = models.CharField(max_length=300, blank=True)
    information_officer = models.CharField(max_length=150, blank=True)

    # ---- How the practice works and booking rules ----
    class Mode(models.TextChoices):
        IN_PERSON = "in_person", "In rooms"
        VIRTUAL = "virtual", "Virtual"
        BOTH = "both", "Both"

    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.IN_PERSON)
    hold_hours = models.PositiveSmallIntegerField(
        default=4,
        validators=[MinValueValidator(1), MaxValueValidator(72)],
        help_text="Working hours a requested slot is held while staff decide.",
    )
    booking_window_days = models.PositiveSmallIntegerField(default=60, validators=[MaxValueValidator(365)])
    min_notice_hours = models.PositiveSmallIntegerField(default=2, validators=[MaxValueValidator(168)])
    buffer_minutes = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(120)])
    cash_welcome = models.BooleanField(default=True)
    show_prices = models.BooleanField(default=True)
    accepts_medical_aid = models.BooleanField(default=True)
    require_id_number = models.BooleanField(default=False)
    reminder_hours = models.CharField(
        max_length=40, default="48,2", help_text="Hours before a visit to remind, comma separated."
    )
    payment_methods = models.CharField(max_length=80, default="cash,card,eft", help_text="cash, card, eft, link")
    require_payment_before_video = models.BooleanField(default=False)

    # ---- Booking page and branding ----
    welcome_line = models.CharField(max_length=160, blank=True)
    brand_primary = models.CharField(max_length=7, default="#1E2A5A", validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$")])
    brand_accent = models.CharField(max_length=7, default="#B0127A", validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$")])
    logo = models.BinaryField(null=True, blank=True, editable=False)
    logo_type = models.CharField(max_length=40, blank=True)
    payment_policy = models.TextField(blank=True)
    cancellation_policy = models.TextField(blank=True)
    late_policy = models.TextField(blank=True)
    emergency_notice = models.TextField(
        blank=True, help_text="Shown on the booking page. The practice writes and approves this text."
    )
    urgent_guidance = models.TextField(blank=True, help_text="Urgent-symptom guidance approved by the practice.")
    extra_questions = models.JSONField(default=list, blank=True, help_text="Up to 5 extra booking questions.")
    holiday_message = models.CharField(max_length=200, blank=True)
    bookings_paused = models.BooleanField(default=False)

    published_at = models.DateTimeField(null=True, blank=True)
    noindex = models.BooleanField(default=True, help_text="Only a RegC admin can change this.")
    setup_progress = models.JSONField(default=dict, blank=True, editable=False)
    terms_accepted = models.JSONField(default=dict, blank=True, editable=False)

    # ---- Billing ----
    vat_registered = models.BooleanField(default=False)
    vat_number = models.CharField(max_length=20, blank=True)
    vat_rate_percent = models.DecimalField(max_digits=5, decimal_places=2, default=15)
    invoice_due_days = models.PositiveSmallIntegerField(default=0)
    retention_extra_years = models.PositiveSmallIntegerField(
        default=0, help_text="Keep records longer than the minimum."
    )

    # Tenant router: a Group client can later move to its own database alias.
    db_alias = models.CharField(max_length=40, default="default", editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def accepts_online_bookings(self) -> bool:
        """Paused by the practice, or by an unpaid RegC bill (records and export stay available)."""
        return not self.bookings_paused and self.status not in (self.Status.PAUSED, self.Status.CANCELLED)

    @property
    def shows_powered_by(self) -> bool:
        return not self.plan.white_label


class PracticeHost(models.Model):
    """A verified booking address. Unknown hosts are rejected before any view runs."""

    class Kind(models.TextChoices):
        REGC_SUBDOMAIN = "regc", "RegC subdomain"
        CUSTOM = "custom", "Own domain"

    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="hosts")
    hostname = models.CharField(max_length=253, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["hostname"]

    def __str__(self) -> str:
        return self.hostname

    def save(self, *args: object, **kwargs: object) -> None:
        self.hostname = self.hostname.strip().lower().rstrip(".")
        super().save(*args, **kwargs)  # type: ignore[arg-type]


class PracticeDataKey(TenantModel):
    """A practice's data-encryption key, stored only in wrapped form (wrapped by the Key Vault key)."""

    version = models.PositiveIntegerField()
    wrapped_key = models.BinaryField()
    kek_id = models.CharField(max_length=300, help_text="Key Vault key version (or 'local') that wrapped it.")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["practice", "version"], name="uniq_practice_key_version"),
            models.UniqueConstraint(
                fields=["practice"], condition=models.Q(is_active=True), name="one_active_key_per_practice"
            ),
        ]

    def __str__(self) -> str:
        return f"Data key v{self.version}"


class Room(TenantModel):
    name = models.CharField(max_length=60)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "name"], name="uniq_room_name")]

    def __str__(self) -> str:
        return self.name


class PractitionerProfile(TenantModel):
    """The clinical identity of one member. Verified by RegC before publishing, video or signing."""

    class Council(models.TextChoices):
        HPCSA = "hpcsa", "HPCSA"
        SANC = "sanc", "SA Nursing Council"
        SAPC = "sapc", "SA Pharmacy Council"
        AHPCSA = "ahpcsa", "Allied Health Professions Council"

    membership = models.OneToOneField("staff.Membership", on_delete=models.PROTECT, related_name="practitioner")
    registered_name = models.CharField(max_length=150, help_text="Full names exactly as registered.")
    council = models.CharField(max_length=10, choices=Council.choices, default=Council.HPCSA)
    registration_number = models.CharField(max_length=20)
    profession = models.CharField(max_length=80, help_text="e.g. Medical practitioner")
    register_category = models.CharField(max_length=80, blank=True, help_text="e.g. Independent practice")
    specialities = models.CharField(max_length=200, blank=True)
    conditions_on_practice = models.CharField(max_length=300, blank=True)
    qualifications = models.CharField(max_length=200, blank=True)
    practice_number = models.CharField(max_length=30, blank=True)
    show_on_booking_page = models.BooleanField(default=True)
    photo = models.BinaryField(null=True, blank=True, editable=False)
    photo_type = models.CharField(max_length=40, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["practice", "council", "registration_number"], name="uniq_registration")
        ]

    def __str__(self) -> str:
        return self.registered_name

    @property
    def latest_check(self) -> RegistrationCheck | None:
        return self.checks.order_by("-checked_at").first()

    @property
    def is_verified(self) -> bool:
        from django.utils import timezone

        c = self.latest_check
        return bool(c and c.status == RegistrationCheck.Status.VERIFIED and c.next_check_due >= timezone.localdate())


class RegistrationCheck(TenantModel):
    """One manual check of the public register by a trained RegC admin (no API exists; never scrape)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VERIFIED = "verified", "Verified"
        MISMATCH = "mismatch", "Mismatch"
        EXPIRED = "expired", "Expired"
        SUSPENDED = "suspended", "Suspended"
        NOT_FOUND = "not_found", "Not found"

    practitioner = models.ForeignKey(PractitionerProfile, on_delete=models.CASCADE, related_name="checks")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    method = models.CharField(max_length=40, default="manual-register")
    evidence = models.TextField(blank=True, help_text="What was compared: name, number, profession, status.")
    identity_confirmed = models.BooleanField(default=False, help_text="ID check and live video call done.")
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    checked_at = models.DateTimeField(auto_now_add=True)
    next_check_due = models.DateField()

    def __str__(self) -> str:
        return f"{self.practitioner} {self.status}"


class Service(TenantModel):
    class VisitType(models.TextChoices):
        IN_PERSON = "in_person", "In person"
        VIRTUAL = "virtual", "Virtual"
        BOTH = "both", "In person or virtual"

    name = models.CharField(max_length=100)
    duration_minutes = models.PositiveSmallIntegerField(validators=[MinValueValidator(5), MaxValueValidator(480)])
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    show_price = models.BooleanField(default=True)
    visit_type = models.CharField(max_length=10, choices=VisitType.choices, default=VisitType.IN_PERSON)
    code = models.CharField(max_length=20, blank=True, help_text="The practice's own billing code.")
    practitioners = models.ManyToManyField(PractitionerProfile, blank=True, related_name="services")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    def offers(self, visit: str) -> bool:
        return self.visit_type in (visit, self.VisitType.BOTH)


class AvailabilityRule(TenantModel):
    """Weekly working hours for one practitioner (local time)."""

    practitioner = models.ForeignKey(PractitionerProfile, on_delete=models.CASCADE, related_name="hours")
    weekday = models.PositiveSmallIntegerField(validators=[MaxValueValidator(6)], help_text="0 = Monday")
    start = models.TimeField()
    end = models.TimeField()
    room = models.ForeignKey(Room, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["practitioner", "weekday", "start"]
        constraints = [
            models.CheckConstraint(condition=models.Q(end__gt=models.F("start")), name="hours_end_after_start")
        ]

    def __str__(self) -> str:
        return f"{self.get_weekday_display()} {self.start}-{self.end}"

    def get_weekday_display(self) -> str:
        return ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][self.weekday]


class TimeOff(TenantModel):
    """Leave, breaks or blocked time. practitioner empty = whole practice (e.g. public holiday)."""

    practitioner = models.ForeignKey(
        PractitionerProfile, on_delete=models.CASCADE, null=True, blank=True, related_name="time_off"
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = models.CharField(max_length=120, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")), name="timeoff_end_after_start"
            )
        ]

    def __str__(self) -> str:
        return self.reason or "Time off"


class Scheme(models.Model):
    """Medical scheme list maintained by RegC admins. Verify against the Council for Medical Schemes before launch."""

    name = models.CharField(max_length=120, unique=True)
    is_active = models.BooleanField(default=True)
    verified_against_cms_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class PracticeScheme(TenantModel):
    scheme = models.ForeignKey(Scheme, on_delete=models.PROTECT, null=True, blank=True)
    custom_name = models.CharField(max_length=120, blank=True, help_text="For a scheme not on RegC's list.")
    accepted_plans = models.CharField(max_length=300, blank=True)
    network_status = models.CharField(max_length=80, blank=True)
    patient_note = models.CharField(max_length=200, blank=True)
    staff_notes = models.TextField(blank=True, help_text="Private, e.g. the authorisation number to call.")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return self.display_name

    @property
    def display_name(self) -> str:
        return self.scheme.name if self.scheme else self.custom_name
