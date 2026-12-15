"""Practice side: the RegC bill, paying it, and approving support access."""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.access import member_with
from staff.permissions import Cap
from subscriptions import services
from subscriptions.models import SubscriptionBill, SupportGrant


@require_http_methods(["GET", "POST"])
def subscription(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.SUBSCRIPTION, action="subscription.open")
    practice = m.practice
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "pay":
                bill = get_object_or_404(SubscriptionBill, pk=request.POST.get("bill"), practice=practice)
                return redirect(services.start_bill_payment(bill, m.user.email, request.build_absolute_uri()))
            grant = get_object_or_404(SupportGrant, pk=request.POST.get("grant"), practice=practice)
            if action == "approve":
                services.approve_support(grant, m, int(request.POST.get("minutes", "30") or 30))
                messages.success(request, "Support access approved. A banner shows while it's open.")
            elif action == "revoke":
                services.revoke_support(grant)
                messages.success(request, "Support access ended.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("subscription")
    month = services.month_start(timezone.localdate())
    return render(
        request,
        "subscriptions/index.html",
        {
            "bills": SubscriptionBill.objects.filter(practice=practice)[:24],
            "count_this_month": services.paid_consultations(practice, month),
            "grants": SupportGrant.objects.filter(practice=practice)[:10],
            "plan": practice.plan,
        },
    )
