"""Verification that a request was sent by Alexa (#69), following Amazon's manual steps."""

from datetime import timedelta

import pytest
from cryptography.x509.verification import Store
from tests.alexa_fixtures import CERT_URL, NOW, build_chain, envelope, intent, raw

from app.adapters.alexa.verifier import AlexaRequestVerifier, normalized_cert_url
from app.core.exceptions import AlexaVerificationError


def _verifier(chain_pem: bytes, root: object, fetched: list[str] | None = None) -> AlexaRequestVerifier:
    """Build a verifier that trusts only the test root and serves the given chain."""
    calls = fetched if fetched is not None else []

    async def fetch(url: str) -> bytes:
        calls.append(url)
        return chain_pem

    return AlexaRequestVerifier(store=Store([root]), fetch=fetch, clock=lambda: NOW)  # type: ignore[list-item]


@pytest.mark.parametrize(
    ("url", "normalized"),
    [
        ("https://s3.amazonaws.com/echo.api/echo-api-cert.pem", "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"),
        (
            "https://s3.amazonaws.com:443/echo.api/echo-api-cert.pem",
            "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
        ),
        (
            "https://s3.amazonaws.com/echo.api/../echo.api/echo-api-cert.pem",
            "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
        ),
        ("HTTPS://S3.AMAZONAWS.COM/echo.api//echo-api-cert.pem", "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"),
    ],
)
def test_amazon_valid_url_forms_are_accepted(url: str, normalized: str) -> None:
    """The valid examples from Amazon's documentation normalize to one URL."""
    assert normalized_cert_url(url) == normalized


@pytest.mark.parametrize(
    "url",
    [
        "http://s3.amazonaws.com/echo.api/echo-api-cert.pem",
        "https://notamazon.com/echo.api/echo-api-cert.pem",
        "https://s3.amazonaws.com/EcHo.aPi/echo-api-cert.pem",
        "https://s3.amazonaws.com/invalid.path/echo-api-cert.pem",
        "https://s3.amazonaws.com:563/echo.api/echo-api-cert.pem",
        "",
    ],
)
def test_amazon_invalid_url_forms_are_rejected(url: str) -> None:
    """The invalid examples from Amazon's documentation never reach a download."""
    with pytest.raises(AlexaVerificationError):
        normalized_cert_url(url)


async def test_a_correctly_signed_request_passes_and_the_chain_is_cached() -> None:
    """A valid chain and signature are accepted; the chain is downloaded once."""
    chain = build_chain()
    body = raw(envelope(intent("UltimoInformeIntent")))
    fetched: list[str] = []
    verifier = _verifier(chain.pem, chain.root, fetched)

    await verifier.verify(CERT_URL, chain.sign(body), body)
    await verifier.verify(CERT_URL, chain.sign(body), body)

    assert fetched == [CERT_URL]


async def test_a_tampered_body_is_rejected() -> None:
    """The signature covers the exact body."""
    chain = build_chain()
    body = raw(envelope(intent("UltimoInformeIntent")))

    with pytest.raises(AlexaVerificationError):
        await _verifier(chain.pem, chain.root).verify(CERT_URL, chain.sign(body), body.replace(b"Ultimo", b"Nuevo"))


async def test_a_missing_or_garbled_signature_is_rejected() -> None:
    """An absent header or non-base64 value fails before any cryptography."""
    chain = build_chain()
    body = raw(envelope(intent("UltimoInformeIntent")))
    verifier = _verifier(chain.pem, chain.root)

    for signature in ("", "not base64 !!"):
        with pytest.raises(AlexaVerificationError):
            await verifier.verify(CERT_URL, signature, body)


@pytest.mark.parametrize("kwargs", [{"san": "echo-api.example.com"}, {"expired": True}])
async def test_a_wrong_or_expired_signing_certificate_is_rejected(kwargs: dict[str, object]) -> None:
    """The signing certificate must name echo-api.amazon.com and be valid now."""
    chain = build_chain(**kwargs)  # type: ignore[arg-type]
    body = raw(envelope(intent("UltimoInformeIntent")))

    with pytest.raises(AlexaVerificationError):
        await _verifier(chain.pem, chain.root).verify(CERT_URL, chain.sign(body), body)


async def test_a_chain_to_an_untrusted_root_is_rejected() -> None:
    """A self-made chain signed correctly still fails without a trusted root."""
    chain = build_chain()
    other = build_chain()
    body = raw(envelope(intent("UltimoInformeIntent")))

    with pytest.raises(AlexaVerificationError):
        await _verifier(chain.pem, other.root).verify(CERT_URL, chain.sign(body), body)


def test_the_timestamp_tolerance_is_150_seconds() -> None:
    """A request older or newer than 150 s is a replay; within it is accepted."""
    verifier = AlexaRequestVerifier(store=None, fetch=None, clock=lambda: NOW)

    verifier.verify_timestamp((NOW - timedelta(seconds=150)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for delta in (timedelta(seconds=151), timedelta(seconds=-151)):
        with pytest.raises(AlexaVerificationError):
            verifier.verify_timestamp((NOW - delta).strftime("%Y-%m-%dT%H:%M:%SZ"))
    with pytest.raises(AlexaVerificationError):
        verifier.verify_timestamp("ayer")
