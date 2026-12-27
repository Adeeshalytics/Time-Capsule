import io
import logging

import pytest

from capsule.privacy.masking import HIDDEN, MaskingFormatter
from tests.features.helpers import CONTEXT

FORMATTER = MaskingFormatter(logging.Formatter("%(message)s"), CONTEXT.personal_data)


@pytest.mark.parametrize(
    "text",
    [
        '{"name": "Nimali Perera", "segment": "retail"}',
        "{'name': 'Nimali Perera'}",
        "name=Nimali",
        'record {"name":"Nimali \\"Nim\\" Perera","x":1}',
        "call +94700000123 now",
        "account 000022709396 is closed",
        'DETAIL: Failing row contains (1, {"phone": "+94700000123", "name": "Nimali"}).',
    ],
)
def test_personal_data_is_masked(text: str) -> None:
    masked = FORMATTER.mask(text)
    assert HIDDEN in masked
    for secret in ("Nimali", "Perera", "94700000123", "22709396"):
        assert secret not in masked


@pytest.mark.parametrize(
    "text",
    [
        "case-1001 cleared in 12 ms",
        "receipt 3bc5622a-ce08-4c5a-bbe5-099056940479",
        "trace 0af7651916cd43dd8448eb211c80319c",
        "2026-12-27T15:23:12.930109+00:00",
        "filename and username are fine",
    ],
)
def test_other_text_is_left_alone(text: str) -> None:
    assert FORMATTER.mask(text) == text


def test_tracebacks_are_masked() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(FORMATTER)
    log = logging.getLogger("masking-test")
    log.addHandler(handler)
    log.propagate = False
    try:
        raise ValueError('{"name": "Nimali Perera"}')
    except ValueError:
        log.exception("could not store %s", {"phone": "+94700000123"})
    assert "ValueError" in stream.getvalue()
    assert "Nimali" not in stream.getvalue()
    assert "94700000123" not in stream.getvalue()
