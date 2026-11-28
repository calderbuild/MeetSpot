import hmac

import pytest

from app.payment.signature import SignatureValidator, quick_sign, quick_validate


def test_callback_signature_matches_canonical_utf8_form():
    params = {
        "meta": {"z": "a/b", "a": [{"y": 2, "x": "店"}]},
        "empty": "",
        "null": None,
        "list": [],
        "object": {},
        "sign": "ignored",
        "signature": "ignored",
        "enabled": False,
        "amount": 0,
    }
    canonical = (
        "amount=0&enabled=false&meta=%7B%22a%22%3A%5B%7B%22x%22%3A%22"
        "%E5%BA%97%22%2C%22y%22%3A2%7D%5D%2C%22z%22%3A%22a%2Fb%22%7D"
    )
    digest = hmac.digest(b"callback-fixture", canonical.encode("ascii"), "sha256").hex()
    assert quick_sign(params, "callback-fixture") == digest
    assert quick_validate(params, digest, "callback-fixture")
    assert not quick_validate({**params, "amount": 1}, digest, "callback-fixture")


@pytest.mark.parametrize(
    ("timestamp", "accepted"),
    [("995", True), (1005, True), (994, False), (1006, False), ("invalid", False)],
)
def test_timestamp_tolerance_is_inclusive(monkeypatch, timestamp, accepted):
    monkeypatch.setattr("app.payment.signature.time.time", lambda: 1000)
    validator = SignatureValidator("clock-fixture")
    params = {"order": "local-order", "timestamp": timestamp}
    signature = validator.generate_signature(params)
    assert validator.validate(params, signature, timestamp_tolerance=5) is accepted


def test_explicit_timestamp_is_signed_and_empty_secret_rejected():
    validator = SignatureValidator("clock-fixture")
    params = {"order": "local-order", "timestamp": 1}
    signature = validator.generate_signature(params, timestamp=2)
    assert validator.validate({**params, "timestamp": 2}, signature)
    assert not validator.validate(params, signature)
    with pytest.raises(ValueError):
        SignatureValidator(" ")
