"""Signed notices, in the asymmetric format of https://www.standardwebhooks.com.

Receivers only need the public key, so there is no shared secret to store or leak.
"""

import base64
import binascii
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

VERSION = "v1a"
PREFIX = "whpk_"
TOLERANCE = timedelta(minutes=5)


class NoticeRefused(ValueError):
    pass


@dataclass(frozen=True)
class NoticeKey:
    key: Ed25519PrivateKey

    @classmethod
    def from_secret(cls, secret: bytes) -> "NoticeKey":
        """A key of its own, so a notice's signature can never pass for a receipt's."""
        seed = hashlib.sha256(b"time-capsule/notices/v1:" + secret).digest()
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    @property
    def public(self) -> str:
        return PREFIX + base64.b64encode(self.key.public_key().public_bytes_raw()).decode()

    def headers(self, notice_id: str, sent_at: datetime, body: bytes) -> dict[str, str]:
        seconds = str(int(sent_at.timestamp()))
        signature = base64.b64encode(self.key.sign(_message(notice_id, seconds, body))).decode()
        return {
            "webhook-id": notice_id,
            "webhook-timestamp": seconds,
            "webhook-signature": f"{VERSION},{signature}",
        }


def check_notice(
    public_key: str, headers: Mapping[str, str], body: bytes, now: datetime | None = None
) -> str:
    """For receivers: return the notice's ID, or raise if it is forged, changed or old.

    A notice can arrive twice, so receivers should ignore an ID they have already handled.
    """
    found = {name.lower(): value for name, value in headers.items()}
    try:
        notice_id, seconds = found["webhook-id"], found["webhook-timestamp"]
        sent_at = datetime.fromtimestamp(int(seconds), UTC)
        signatures = found["webhook-signature"].split()
        key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key.removeprefix(PREFIX), validate=True)
        )
    except (KeyError, ValueError, OverflowError, OSError) as error:
        raise NoticeRefused("the signature headers are missing or malformed") from error
    if abs((now or datetime.now(UTC)) - sent_at) > TOLERANCE:
        raise NoticeRefused("the notice is too old, or from the future")
    for signature in signatures:
        version, _, value = signature.partition(",")
        if version != VERSION:
            continue
        try:
            key.verify(base64.b64decode(value, validate=True), _message(notice_id, seconds, body))
        except (InvalidSignature, binascii.Error):
            continue
        return notice_id
    raise NoticeRefused("the signature does not match")


def _message(notice_id: str, seconds: str, body: bytes) -> bytes:
    return f"{notice_id}.{seconds}.".encode() + body
