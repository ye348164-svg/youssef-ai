"""AES-GCM with the interface envelope.py and keyvault.py use."""

import aesgcm as _aesgcm


class InvalidTag(Exception):
    """The ciphertext, the nonce or the associated data was altered."""


class AESGCM:
    def __init__(self, key: bytes):
        self._cipher = _aesgcm.AESGCM(key)

    def encrypt(self, nonce: bytes, data: bytes, associated_data: bytes) -> bytes:
        return self._cipher.encrypt(nonce, data, associated_data or b"")

    def decrypt(self, nonce: bytes, data: bytes, associated_data: bytes) -> bytes:
        try:
            return self._cipher.decrypt(nonce, data, associated_data or b"")
        except _aesgcm.InvalidTag as exc:
            raise InvalidTag(str(exc)) from None
