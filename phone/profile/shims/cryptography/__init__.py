"""The part of `cryptography` this backend uses, in pure Python.

The real package is a Rust extension and publishes no Android wheel, so the
phone cannot install it. Only two algorithms are used anywhere in the app:
Ed25519 for the audit anchor signature, and AES-GCM for sealed audit details.
Both are implemented here, behind the same import paths, so app/services/keys.py
and app/services/envelope.py are not modified at all.
"""
