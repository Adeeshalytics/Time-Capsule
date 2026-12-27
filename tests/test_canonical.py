from datetime import UTC, datetime, timedelta, timezone

import pytest

from capsule.canonical import canonical, digest
from capsule.signing import Signer


def test_key_order_and_time_zone_do_not_matter() -> None:
    moment = datetime(2026, 12, 1, 10, 10, tzinfo=UTC)
    colombo = moment.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert digest({"a": 1, "b": moment}) == digest({"b": colombo, "a": 1})


def test_exact_bytes() -> None:
    moment = datetime(2026, 12, 1, 10, 10, tzinfo=UTC)
    assert canonical({"b": [True, None], "a": moment}) == (
        b'{"a":"2026-12-01T10:10:00.000000+00:00","b":[true,null]}'
    )


@pytest.mark.parametrize("value", [1.5, {1: "a"}, b"raw", {"nested": [0.1]}])
def test_values_without_an_exact_form_are_refused(value: object) -> None:
    with pytest.raises(TypeError):
        canonical(value)


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError):
        canonical(datetime(2026, 12, 1))


def test_a_signature_only_fits_its_purpose_digest_and_key() -> None:
    signer = Signer.generate()
    signature = signer.sign("facts", "abc")
    accepts = signer.verifier.accepts
    assert accepts(signer.key_id, "facts", "abc", signature)
    assert not accepts(signer.key_id, "receipts", "abc", signature)
    assert not accepts(signer.key_id, "facts", "abd", signature)
    assert not accepts("unknown", "facts", "abc", signature)
    assert not Signer.generate().verifier.accepts(signer.key_id, "facts", "abc", signature)
