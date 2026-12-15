"""RegC admin console: RegC staff only, with a second factor, at a path that is not linked anywhere.

The console manages plans, prices, practices, legal texts and the email outbox. It never shows
patient data; support access to a practice's records arrives in Phase 9 with its own consent and log.
"""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import path
from django.utils import timezone

from accounts.models import MfaReset, User
from accounts.services import has_mfa, has_recent_mfa
from notifications.models import OutboxMessage
from platform_admin.models import LegalAcceptance, LegalDocument
from practices.models import Practice, PracticeHost
from privacy.models import ProcessingActivity
from subscriptions.models import Plan, PlanPriceBand, SubscriptionBill, SupportGrant


class ConsoleSite(admin.AdminSite):
    site_header = "RegC PracticeDesk console"
    site_title = "RegC console"
    index_title = "Plans, practices and platform settings"

    def has_permission(self, request: HttpRequest) -> bool:
        user = request.user
        return bool(
            user.is_active
            and user.is_authenticated
            and getattr(user, "is_regc_admin", False)
            and user.is_staff
            and has_mfa(user)
            and has_recent_mfa(request, max_age=12 * 3600)
        )

    def get_urls(self) -> list[Any]:
        from platform_admin import console_views

        extra = [
            path("registrations/", self.admin_view(console_views.registrations), name="registrations"),
            path(
                "registrations/<uuid:practice_id>/<uuid:profile_id>/",
                self.admin_view(console_views.registration_check),
                name="registration-check",
            ),
            path("health/", self.admin_view(console_views.health), name="health"),
            path("billing-run/", self.admin_view(console_views.run_billing), name="billing-run"),
            path("support/<uuid:practice_id>/", self.admin_view(console_views.support), name="support"),
        ]
        return extra + super().get_urls()

    def login(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        # Always use the main sign-in (with its second factor), never a separate admin password form.
        return redirect(f"/accounts/login/?next={request.get_full_path()}")


console = ConsoleSite(name="console")


class ConsoleAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Access is decided by ConsoleSite.has_permission (RegC admin, second factor), not per-model perms."""

    def _ok(self, request: HttpRequest) -> bool:
        return bool(getattr(request.user, "is_regc_admin", False))

    def has_module_permission(self, request: HttpRequest) -> bool:
        return self._ok(request)

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return self._ok(request)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return self._ok(request)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return self._ok(request)

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # nothing is deleted from the console; deactivate instead


class ConsoleInline(admin.TabularInline):  # type: ignore[type-arg]
    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return bool(getattr(request.user, "is_regc_admin", False))

    has_add_permission = has_change_permission = has_view_permission

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return bool(getattr(request.user, "is_regc_admin", False))


class PriceBandInline(ConsoleInline):
    model = PlanPriceBand
    extra = 0


@admin.register(Plan, site=console)
class PlanAdmin(ConsoleAdmin):
    list_display = (
        "name",
        "code",
        "is_active",
        "max_practitioners",
        "max_other_staff",
        "white_label",
        "monthly_cap_cents",
    )
    inlines = [PriceBandInline]


class CreatePracticeForm(forms.ModelForm):  # type: ignore[type-arg]
    owner_name = forms.CharField(max_length=150, label="Owner's full name")
    owner_email = forms.EmailField(label="Owner's own email address")
    owner_practises = forms.BooleanField(required=False, initial=True, label="The owner also consults")

    class Meta:
        model = Practice
        fields = ["name", "slug", "plan"]


class PracticeHostInline(ConsoleInline):
    model = PracticeHost
    extra = 0
    readonly_fields = ("created_at",)


@admin.register(Practice, site=console)
class PracticeAdmin(ConsoleAdmin):
    list_display = ("name", "slug", "plan", "status", "trial_ends_on", "created_at")
    list_filter = ("status", "plan")
    search_fields = ("name", "slug")
    readonly_fields = ("public_id", "db_alias", "created_at", "created_by")
    inlines = [PracticeHostInline]

    def get_form(self, request: HttpRequest, obj: Any = None, change: bool = False, **kwargs: Any) -> Any:
        if obj is None:
            kwargs["form"] = CreatePracticeForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fields(self, request: HttpRequest, obj: Any = None) -> Any:
        if obj is None:
            return ["name", "slug", "plan", "owner_name", "owner_email", "owner_practises"]
        return super().get_fields(request, obj)

    def get_inlines(self, request: HttpRequest, obj: Any = None) -> Any:
        return self.inlines if obj is not None else []

    def save_model(self, request: HttpRequest, obj: Practice, form: Any, change: bool) -> None:
        if change:
            super().save_model(request, obj, form, change)
            return
        from practices.services import create_practice

        try:
            practice, _ = create_practice(
                name=form.cleaned_data["name"],
                slug=form.cleaned_data["slug"],
                plan=form.cleaned_data["plan"],
                owner_name=form.cleaned_data["owner_name"],
                owner_email=form.cleaned_data["owner_email"],
                owner_practises=form.cleaned_data["owner_practises"],
                created_by=request.user,  # type: ignore[arg-type]
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            raise
        obj.pk = practice.pk
        messages.success(request, f"{practice.name} created. The owner was emailed a 48-hour invitation.")


@admin.register(LegalDocument, site=console)
class LegalDocumentAdmin(ConsoleAdmin):
    list_display = ("title", "kind", "version", "is_current", "needs_legal_review", "published_at")
    actions = ["publish"]

    @admin.action(description="Make the selected version current (staff must accept it again)")
    def publish(self, request: HttpRequest, queryset: Any) -> None:
        for doc in queryset[:1]:
            LegalDocument.objects.filter(kind=doc.kind, is_current=True).update(is_current=False)
            doc.is_current = True
            doc.published_at = timezone.now()
            doc.save(update_fields=["is_current", "published_at"])
            messages.success(request, f"{doc} is now current.")


@admin.register(LegalAcceptance, site=console)
class LegalAcceptanceAdmin(ConsoleAdmin):
    list_display = ("user", "document", "accepted_at")
    readonly_fields = ("user", "document", "accepted_at", "ip")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(OutboxMessage, site=console)
class OutboxAdmin(ConsoleAdmin):
    list_display = ("created_at", "status", "attempts", "last_error")
    list_filter = ("status",)
    fields = ("status", "attempts", "next_attempt_at", "last_error", "created_at", "sent_at")
    readonly_fields = fields

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class IdentityResetForm(forms.Form):
    email = forms.EmailField(label="Account email")
    notes = forms.CharField(widget=forms.Textarea, label="Identity check performed (ID document, live video call)")


@admin.register(MfaReset, site=console)
class MfaResetAdmin(ConsoleAdmin):
    list_display = ("user", "practice", "status", "not_before", "created_at")
    list_filter = ("status",)
    readonly_fields = (
        "user",
        "practice",
        "reason",
        "status",
        "requested_by",
        "approved_by",
        "identity_check_notes",
        "not_before",
        "created_at",
        "completed_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def get_urls(self) -> list[Any]:
        return [
            path("identity-reset/", self.admin_site.admin_view(self.identity_reset), name="identity-reset"),
            *super().get_urls(),
        ]

    def identity_reset(self, request: HttpRequest) -> HttpResponse:
        from django.template.response import TemplateResponse

        from accounts.services import regc_identity_reset

        form = IdentityResetForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            user = User.objects.filter(email=form.cleaned_data["email"].lower()).first()
            if user is None:
                messages.error(request, "No account with that email.")
            else:
                regc_identity_reset(user, request.user, form.cleaned_data["notes"])  # type: ignore[arg-type]
                messages.success(request, "Reset scheduled. It completes after 24 hours; the person has been alerted.")
                return redirect("console:accounts_mfareset_changelist")
        return TemplateResponse(
            request, "platform_admin/identity_reset.html", {**self.admin_site.each_context(request), "form": form}
        )


@admin.register(User, site=console)
class UserAdmin(ConsoleAdmin):
    list_display = ("full_name", "email", "is_active", "is_regc_admin", "last_login")
    search_fields = ("full_name", "email")
    fields = ("full_name", "email", "is_active", "is_staff", "is_regc_admin", "date_joined", "last_login")
    readonly_fields = ("date_joined", "last_login")


@admin.register(SubscriptionBill, site=console)
class SubscriptionBillAdmin(ConsoleAdmin):
    list_display = ("practice", "month", "paid_consultations", "total_rand", "status", "due_on", "paid_at")
    list_filter = ("status",)
    readonly_fields = (
        "practice",
        "month",
        "plan_code",
        "paid_consultations",
        "amount_cents",
        "vat_cents",
        "total_cents",
        "gateway_reference",
        "paid_at",
    )
    fields = (*readonly_fields, "status", "due_on")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False  # bills come from the monthly run


@admin.register(SupportGrant, site=console)
class SupportGrantAdmin(ConsoleAdmin):
    list_display = ("practice", "requested_by", "reason", "approved_at", "expires_at", "revoked_at")
    readonly_fields = ("practice", "requested_by", "reason", "approved_by", "approved_at", "expires_at", "revoked_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False  # use the support screen, so the owner is asked

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(ProcessingActivity, site=console)
class ProcessingActivityAdmin(ConsoleAdmin):
    list_display = ("name", "model_label", "storage_location", "region", "leaves_south_africa", "reviewed_at")
