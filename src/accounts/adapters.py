"""allauth adapters: invite-only accounts and encrypted authenticator secrets."""

from __future__ import annotations

from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.mfa.adapter import DefaultMFAAdapter
from django.http import HttpRequest

from core.crypto import decrypt, encrypt

MFA_PURPOSE = "allauth.mfa.secret"


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        # Accounts are created only by accepting an invitation (staff.views.accept_invitation).
        return False

    def get_login_redirect_url(self, request: HttpRequest) -> str:
        return "/desk/"


class MFAAdapter(DefaultMFAAdapter):
    """TOTP secrets and recovery-code seeds are encrypted with a Key Vault-wrapped platform key."""

    def encrypt(self, text: str) -> str:
        return encrypt(text, purpose=MFA_PURPOSE, platform=True)

    def decrypt(self, encrypted_text: str) -> str:
        return decrypt(encrypted_text, purpose=MFA_PURPOSE)

    def get_public_key_credential_rp_entity(self) -> dict[str, Any]:
        entity: dict[str, Any] = super().get_public_key_credential_rp_entity()
        entity["name"] = "RegC PracticeDesk"
        return entity
