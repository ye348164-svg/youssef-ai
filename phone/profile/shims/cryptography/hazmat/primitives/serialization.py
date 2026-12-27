"""The three names keys.py passes to private_bytes and public_bytes."""


class Encoding:
    Raw = "raw"


class PrivateFormat:
    Raw = "raw"


class PublicFormat:
    Raw = "raw"


class NoEncryption:
    """Ed25519 raw keys are stored unencrypted in a 0600 file, as keys.py does."""
