"""Certificates and signed requests for the Alexa tests (#69).

Nothing here is collected by pytest. A throwaway root, intermediate, and
signing certificate stand in for Amazon's chain, so the verifier is exercised
end to end with a trust store that contains only the test root.
"""

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CERT_URL = "https://s3.amazonaws.com/echo.api/echo-api-cert-test.pem"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SKILL_ID = "amzn1.ask.skill.test"
USER_ID = "amzn1.ask.account.owner"


def _key() -> rsa.RSAPrivateKey:
    """Generate one RSA key."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common: str) -> x509.Name:
    """Build a subject or issuer name."""
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _cert(
    subject: str,
    key: rsa.RSAPrivateKey,
    issuer: tuple[str, rsa.RSAPrivateKey] | None,
    *,
    ca: bool,
    san: str | None = None,
    not_after: datetime | None = None,
) -> x509.Certificate:
    """Issue one certificate, self-signed when no issuer is given."""
    issuer_name, issuer_key = issuer if issuer else (subject, key)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer_name))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=30))
        .not_valid_after(not_after or NOW + timedelta(days=300))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
        )
    else:
        builder = builder.add_extension(
            x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True
        ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    if san:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@dataclass
class Chain:
    """A test root, the PEM chain Alexa would publish, and the signing key."""

    root: x509.Certificate
    pem: bytes
    signing_key: rsa.RSAPrivateKey

    def sign(self, body: bytes) -> str:
        """Return the base64 Signature-256 value for a body."""
        signature = self.signing_key.sign(body, padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(signature).decode()


def build_chain(*, san: str = "echo-api.amazon.com", expired: bool = False) -> Chain:
    """Build root -> intermediate -> signing certificate and the published PEM chain."""
    root_key, inter_key, leaf_key = _key(), _key(), _key()
    root = _cert("Test Root", root_key, None, ca=True)
    inter = _cert("Test Intermediate", inter_key, ("Test Root", root_key), ca=True)
    leaf = _cert(
        "echo-api.amazon.com",
        leaf_key,
        ("Test Intermediate", inter_key),
        ca=False,
        san=san,
        not_after=NOW - timedelta(days=1) if expired else None,
    )
    pem = b"".join(cert.public_bytes(serialization.Encoding.PEM) for cert in (leaf, inter))
    return Chain(root=root, pem=pem, signing_key=leaf_key)


def envelope(
    request: dict[str, Any],
    *,
    skill_id: str = SKILL_ID,
    user_id: str = USER_ID,
    audio: dict[str, Any] | None = None,
    timestamp: datetime = NOW,
) -> dict[str, Any]:
    """Wrap one Alexa request with the session and context Alexa sends."""
    system = {"application": {"applicationId": skill_id}, "user": {"userId": user_id}}
    body: dict[str, Any] = {
        "version": "1.0",
        "session": {"new": True, "application": {"applicationId": skill_id}, "user": {"userId": user_id}},
        "context": {"System": system},
        "request": {"requestId": "req-1", "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"), "locale": "es-US"},
    }
    body["request"].update(request)
    if audio is not None:
        body["context"]["AudioPlayer"] = audio
    return body


def intent(name: str) -> dict[str, Any]:
    """Build an IntentRequest for one intent."""
    return {"type": "IntentRequest", "intent": {"name": name, "slots": {}}}


def raw(body: dict[str, Any]) -> bytes:
    """Serialize a request body exactly once, as Alexa signs it."""
    return json.dumps(body).encode()
