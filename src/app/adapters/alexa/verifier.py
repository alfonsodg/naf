"""Verify that a request was sent by Alexa (#69).

Implements Amazon's manual verification steps
(https://developer.amazon.com/en-US/docs/alexa/custom-skills/host-a-custom-skill-as-a-web-service.html):
the certificate chain URL must have Alexa's form, the downloaded signing
certificate must be valid now, name ``echo-api.amazon.com`` and chain to a
trusted root, the ``Signature-256`` header must be an RSA SHA-256 signature of
the exact body, and the request timestamp must be within 150 seconds.
"""

import base64
import binascii
import posixpath
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

import certifi
import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509 import Certificate, DNSName, load_pem_x509_certificates
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

from app.core.exceptions import AlexaVerificationError

CERT_HOST = "s3.amazonaws.com"
CERT_PATH_PREFIX = "/echo.api/"
SIGNING_NAME = "echo-api.amazon.com"
TOLERANCE_SECONDS = 150
MAX_CHAIN_BYTES = 64 * 1024
FETCH_TIMEOUT_SECONDS = 5.0

Fetch = Callable[[str], Awaitable[bytes]]


def normalized_cert_url(url: str) -> str:
    """Normalize the chain URL and check it has the form Alexa uses, or raise."""
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() != CERT_HOST:
        raise AlexaVerificationError("the certificate URL is not an Alexa URL")
    try:
        port = parts.port
    except ValueError as exc:
        raise AlexaVerificationError("the certificate URL has an invalid port") from exc
    if port not in (None, 443):
        raise AlexaVerificationError("the certificate URL uses a port other than 443")
    path = posixpath.normpath(parts.path or "/")
    if not path.startswith(CERT_PATH_PREFIX):
        raise AlexaVerificationError("the certificate URL path is not under /echo.api/")
    return f"https://{CERT_HOST}{path}"


async def download_chain(url: str) -> bytes:
    """Download the PEM chain with a size cap and a short timeout."""
    async with (
        httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=False) as client,
        client.stream("GET", url) as response,
    ):
        if response.status_code != 200:
            raise AlexaVerificationError(f"the certificate chain answered {response.status_code}")
        body = b""
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_CHAIN_BYTES:
                raise AlexaVerificationError("the certificate chain is too large")
        return body


def default_store() -> Store:
    """Trust the public roots certifi ships."""
    with open(certifi.where(), "rb") as handle:
        return Store(load_pem_x509_certificates(handle.read()))


class AlexaRequestVerifier:
    """Check the signature and the timestamp of one Alexa request."""

    def __init__(
        self,
        store: Store | None = None,
        fetch: Fetch | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Bind the trust store, the downloader, and the clock; defaults are the real ones."""
        self._store = store
        self._fetch = fetch or download_chain
        self._clock = clock or (lambda: datetime.now(UTC))
        self._chains: dict[str, list[Certificate]] = {}

    async def verify(self, cert_url: str, signature: str, body: bytes) -> None:
        """Raise unless the body carries a valid Alexa signature."""
        url = normalized_cert_url(cert_url)
        try:
            raw_signature = base64.b64decode(signature, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AlexaVerificationError("the signature is not base64") from exc
        if not raw_signature:
            raise AlexaVerificationError("the request carries no signature")
        leaf = await self._signing_certificate(url)
        key = leaf.public_key()
        if not isinstance(key, rsa.RSAPublicKey):
            raise AlexaVerificationError("the signing certificate does not hold an RSA key")
        try:
            key.verify(raw_signature, body, padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature as exc:
            raise AlexaVerificationError("the signature does not match the body") from exc

    def verify_timestamp(self, timestamp: str) -> None:
        """Raise unless the request timestamp is within the replay tolerance."""
        try:
            sent = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except (AttributeError, ValueError) as exc:
            raise AlexaVerificationError("the request timestamp is not ISO 8601") from exc
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=UTC)
        if abs((self._clock() - sent).total_seconds()) > TOLERANCE_SECONDS:
            raise AlexaVerificationError("the request timestamp is outside the 150 s tolerance")

    async def _signing_certificate(self, url: str) -> Certificate:
        """Return the validated signing certificate, downloading the chain once per URL."""
        chain = self._chains.get(url)
        if chain is None:
            try:
                chain = load_pem_x509_certificates(await self._fetch(url))
            except ValueError as exc:
                raise AlexaVerificationError("the certificate chain is not PEM") from exc
        leaf, intermediates = chain[0], chain[1:]
        builder = PolicyBuilder().store(self._store or default_store()).time(self._clock())
        try:
            builder.build_server_verifier(DNSName(SIGNING_NAME)).verify(leaf, intermediates)
        except VerificationError as exc:
            self._chains.pop(url, None)
            raise AlexaVerificationError(f"the signing certificate is not valid: {exc}") from exc
        self._chains[url] = chain
        return leaf
