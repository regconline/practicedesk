"""Platform seal (RegC Digital) and practitioner signature, kept apart (spec Part 10, control 4).

Platform seal: shows the file came from PracticeDesk and has not changed. It is NOT a practitioner's
signature and does not satisfy the prescription signature rule.

Practitioner signature: only through an accredited South African provider (SignatureProvider). None is
connected yet, so prescriptions carry "Print and sign in ink before use" and cannot be sent as signed.
"""

from __future__ import annotations

import datetime as dt
import io
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from asn1crypto import x509 as asn1_x509
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class SealError(Exception):
    """Sealing or validation failed: the document must stay a draft."""


@dataclass
class SealResult:
    pdf: bytes
    key_id: str
    certificate_serial: str
    report: dict[str, Any] = field(default_factory=dict)


class SealProvider(Protocol):
    name: str

    def seal(self, pdf: bytes, *, reason: str) -> SealResult: ...
    def validate(self, pdf: bytes) -> dict[str, Any]: ...


def _check_certificate(cert: asn1_x509.Certificate, now: dt.datetime | None = None) -> None:
    now = now or dt.datetime.now(dt.UTC)
    validity = cert["tbs_certificate"]["validity"]
    if not (validity["not_before"].native <= now <= validity["not_after"].native):
        raise SealError("The seal certificate is not valid at this time.")


def _validate_with_roots(pdf: bytes, roots: list[asn1_x509.Certificate]) -> dict[str, Any]:
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    try:
        reader = PdfFileReader(io.BytesIO(pdf))
        sigs = reader.embedded_signatures
        if not sigs:
            return {"result": "no_seal"}
        status = validate_pdf_signature(sigs[-1], ValidationContext(trust_roots=roots, allow_fetching=False))
        coverage = getattr(status, "coverage", None)
        return {
            "result": "valid" if (status.intact and status.valid and status.bottom_line) else "altered",
            "intact": bool(status.intact),
            "valid": bool(status.valid),
            "trusted": bool(status.trusted),
            "signing_time": status.signer_reported_dt.isoformat() if status.signer_reported_dt else "",
            "coverage": str(coverage) if coverage is not None else "",
        }
    except Exception as exc:
        return {"result": "cannot_confirm", "error": type(exc).__name__}


class LocalSealProvider:
    """Development and tests only: a self-made RSA-3072 certificate. Refused when deployed."""

    name = "local"

    def __init__(self, folder: Path) -> None:
        if settings.IS_DEPLOYED:
            raise ImproperlyConfigured("The local seal is for development only.")
        self.folder = folder
        self.key_path, self.cert_path = folder / "seal-key.pem", folder / "seal-cert.pem"
        if not self.cert_path.exists():
            self._create()

    def _create(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        self.folder.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        name = x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, "PracticeDesk DEVELOPMENT seal (not trusted)"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "RegC Digital (development)"),
            ]
        )
        now = dt.datetime.now(dt.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=365))
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=True,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        self.key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        os.chmod(self.key_path, 0o600)
        self.cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    def _cert(self) -> asn1_x509.Certificate:
        from pyhanko.keys import load_cert_from_pemder

        return load_cert_from_pemder(str(self.cert_path))

    def seal(self, pdf: bytes, *, reason: str) -> SealResult:
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import fields, signers

        cert = self._cert()
        _check_certificate(cert)
        signer = signers.SimpleSigner.load(str(self.key_path), str(self.cert_path))
        if signer is None:
            raise SealError("Seal key could not be loaded.")
        out = io.BytesIO()
        writer = IncrementalPdfFileWriter(io.BytesIO(pdf))
        meta = signers.PdfSignatureMetadata(
            field_name="PracticeDeskSeal",
            reason=reason,
            md_algorithm="sha256",
            certify=True,
            docmdp_permissions=fields.MDPPerm.NO_CHANGES,
        )
        signers.sign_pdf(writer, meta, signer=signer, output=out)
        sealed = out.getvalue()
        report = self.validate(sealed)
        if report.get("result") != "valid":
            raise SealError("The sealed file failed validation.")
        return SealResult(sealed, "local-dev-seal", format(cert.serial_number, "x"), report)

    def validate(self, pdf: bytes) -> dict[str, Any]:
        return _validate_with_roots(pdf, [self._cert()])


class KeyVaultSealProvider:
    """Seal with the Key Vault certificate 'pdf-seal'; the private key never leaves Key Vault.

    Staging uses a self-signed Key Vault certificate (development trust only). Production must import a
    certificate from a CA that Adobe trusts (decision D3) before launch.
    """

    name = "azure-key-vault"

    def __init__(self, vault_url: str, cert_name: str = "pdf-seal") -> None:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.certificates import CertificateClient

        self.cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        kv_cert = CertificateClient(vault_url, self.cred).get_certificate(cert_name)
        self.key_id = str(kv_cert.key_id)
        self.cert = asn1_x509.Certificate.load(bytes(kv_cert.cer or b""))

    def seal(self, pdf: bytes, *, reason: str) -> SealResult:
        from azure.keyvault.keys.crypto import CryptographyClient, SignatureAlgorithm
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import fields, signers
        from pyhanko_certvalidator.registry import SimpleCertificateStore

        _check_certificate(self.cert)
        crypto = CryptographyClient(self.key_id, credential=self.cred)

        class _KVSigner(signers.ExternalSigner):
            async def async_sign_raw(self, data: bytes, digest_algorithm: str, dry_run: bool = False) -> bytes:
                import hashlib

                if dry_run:
                    return bytes(384)
                digest = hashlib.new(digest_algorithm, data).digest()
                return bytes(crypto.sign(SignatureAlgorithm.rs256, digest).signature)

        signer = _KVSigner(
            signing_cert=self.cert,
            signature_value=bytes(384),
            cert_registry=SimpleCertificateStore.from_certs([self.cert]),
        )
        out = io.BytesIO()
        meta = signers.PdfSignatureMetadata(
            field_name="PracticeDeskSeal",
            reason=reason,
            md_algorithm="sha256",
            certify=True,
            docmdp_permissions=fields.MDPPerm.NO_CHANGES,
        )
        signers.sign_pdf(IncrementalPdfFileWriter(io.BytesIO(pdf)), meta, signer=signer, output=out)
        sealed = out.getvalue()
        report = self.validate(sealed)
        if report.get("result") != "valid":
            raise SealError("The sealed file failed validation.")
        return SealResult(sealed, self.key_id, format(self.cert.serial_number, "x"), report)

    def validate(self, pdf: bytes) -> dict[str, Any]:
        return _validate_with_roots(pdf, [self.cert])


@lru_cache(maxsize=1)
def get_seal_provider() -> SealProvider:
    if settings.IS_DEPLOYED:
        if not settings.AZURE_KEY_VAULT_URL:
            raise ImproperlyConfigured("Key Vault is not configured for the PDF seal.")
        return KeyVaultSealProvider(settings.AZURE_KEY_VAULT_URL)
    return LocalSealProvider(Path(settings.LOCAL_STORAGE_DIR) / "seal")


# ---------- Practitioner signature (accredited provider) ----------


class CertificateStatusUnknown(Exception):  # noqa: N818
    pass


@dataclass
class CertificateStatus:
    valid_from: dt.datetime
    valid_to: dt.datetime
    owner_registration: str
    revoked_at: dt.datetime | None = None
    purpose_ok: bool = True
    chain_trusted: bool = True


class SignatureProvider(Protocol):
    """An accredited South African provider creating advanced electronic signatures (e.g. LAWtrust, TrustFactory)."""

    name: str
    connected: bool

    def certificate_status(self, registration_number: str) -> CertificateStatus: ...
    def sign(self, pdf: bytes, registration_number: str) -> bytes: ...


class NotConnectedSignatureProvider:
    name = "none"
    connected = False

    def certificate_status(self, registration_number: str) -> CertificateStatus:
        raise CertificateStatusUnknown("No accredited signature provider is connected.")

    def sign(self, pdf: bytes, registration_number: str) -> bytes:
        raise SealError("No accredited signature provider is connected.")


def check_practitioner_certificate(
    provider: SignatureProvider, registration_number: str, at: dt.datetime | None = None
) -> None:
    """Before each practitioner signature: dates, purpose, owner, chain and revocation (OCSP, then CRL).

    Unknown status, or the revocation service being down, stops signing. Never skipped silently.
    """
    at = at or dt.datetime.now(dt.UTC)
    status = provider.certificate_status(registration_number)  # raises CertificateStatusUnknown when offline
    if status.owner_registration != registration_number:
        raise SealError("The certificate belongs to someone else.")
    if not (status.valid_from <= at <= status.valid_to):
        raise SealError("The certificate is expired or not yet valid.")
    if status.revoked_at is not None and status.revoked_at <= at:
        raise SealError("The certificate has been revoked.")
    if not status.purpose_ok or not status.chain_trusted:
        raise SealError("The certificate is not trusted for signing.")


def judge_past_signature(status: CertificateStatus, signed_at: dt.datetime) -> str:
    """Past signatures are judged at their trusted signing time, not against today's status alone."""
    if not (status.valid_from <= signed_at <= status.valid_to):
        return "invalid"
    if status.revoked_at is not None and status.revoked_at <= signed_at:
        return "invalid"
    return "valid"


@lru_cache(maxsize=1)
def get_signature_provider() -> SignatureProvider:
    return NotConnectedSignatureProvider()
