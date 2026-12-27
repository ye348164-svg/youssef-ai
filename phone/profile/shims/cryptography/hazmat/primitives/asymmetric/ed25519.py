"""Ed25519 keys with the interface keys.py uses."""

from cryptography.exceptions import InvalidSignature

import ed25519 as _ed25519


class Ed25519PrivateKey:
    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise ValueError("an Ed25519 private key is 32 bytes")
        self._seed = bytes(seed)

    @classmethod
    def generate(cls):
        import os

        return cls(os.urandom(32))

    @classmethod
    def from_private_bytes(cls, data: bytes):
        return cls(data)

    def private_bytes(self, encoding=None, format=None, encryption_algorithm=None) -> bytes:
        return self._seed

    def public_key(self):
        return Ed25519PublicKey(_ed25519.public_key(self._seed))

    def sign(self, data: bytes) -> bytes:
        return _ed25519.sign(self._seed, bytes(data))


class Ed25519PublicKey:
    def __init__(self, raw: bytes):
        if len(raw) != 32:
            raise ValueError("an Ed25519 public key is 32 bytes")
        self._raw = bytes(raw)

    @classmethod
    def from_public_bytes(cls, data: bytes):
        return cls(data)

    def public_bytes(self, encoding=None, format=None) -> bytes:
        return self._raw

    def verify(self, signature: bytes, data: bytes) -> None:
        if not _ed25519.verify(self._raw, bytes(data), bytes(signature)):
            raise InvalidSignature("the signature does not match")
