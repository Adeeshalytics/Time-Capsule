import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def key_id(key: Ed25519PublicKey) -> str:
    return hashlib.sha256(key.public_bytes_raw()).hexdigest()[:16]


@dataclass(frozen=True)
class Signer:
    key: Ed25519PrivateKey

    @classmethod
    def generate(cls) -> "Signer":
        return cls(Ed25519PrivateKey.generate())

    @property
    def key_id(self) -> str:
        return key_id(self.key.public_key())

    @property
    def verifier(self) -> "Verifier":
        return Verifier({self.key_id: self.key.public_key()})

    def sign(self, purpose: str, digest: str) -> bytes:
        return self.key.sign(_message(purpose, digest))


@dataclass(frozen=True)
class Verifier:
    keys: Mapping[str, Ed25519PublicKey]

    def accepts(self, key_id: str, purpose: str, digest: str, signature: bytes) -> bool:
        key = self.keys.get(key_id)
        if key is None:
            return False
        try:
            key.verify(signature, _message(purpose, digest))
        except InvalidSignature:
            return False
        return True


def _message(purpose: str, digest: str) -> bytes:
    # The purpose stops a signature made for one kind of record being reused for another.
    return f"time-capsule/{purpose}/v1:{digest}".encode()
