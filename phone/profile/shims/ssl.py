"""The surface of `ssl` that httpx and httpcore touch, on a phone with no OpenSSL.

Nothing on the phone talks TLS: no provider is configured, nothing leaves the
device, and the app runs on airplane mode. But httpcore imports `ssl` at module
import time, so the module has to exist and has to answer the names it asks for.
Anything that would really open a TLS connection raises, with a message that
says why, instead of failing somewhere deep in a handshake that can never work.
"""

import os


class SSLError(OSError):
    """A TLS-level failure."""


class SSLZeroReturnError(SSLError):
    pass


class SSLWantReadError(SSLError):
    pass


class SSLWantWriteError(SSLError):
    pass


class SSLSyscallError(SSLError):
    pass


class SSLEOFError(SSLError):
    pass


class SSLCertVerificationError(SSLError, ValueError):
    pass


class CertificateError(ValueError):
    pass


CERT_NONE = 0
CERT_OPTIONAL = 1
CERT_REQUIRED = 2

PROTOCOL_TLS = 2
PROTOCOL_TLS_CLIENT = 16
PROTOCOL_TLS_SERVER = 17
PROTOCOL_SSLv23 = PROTOCOL_TLS

OP_ALL = 0x80000
OP_NO_SSLv2 = 0
OP_NO_SSLv3 = 0
OP_NO_TLSv1 = 0
OP_NO_TLSv1_1 = 0
OP_NO_TLSv1_2 = 0
OP_NO_TLSv1_3 = 0
OP_SINGLE_DH_USE = 0
OP_SINGLE_ECDH_USE = 0

HAS_SNI = True
HAS_ALPN = False
HAS_ECDH = False
HAS_TLSv1_3 = False
OPENSSL_VERSION = "not built into this phone build"
OPENSSL_VERSION_INFO = (0, 0, 0, 0, 0)
OPENSSL_VERSION_NUMBER = 0
ALERT_DESCRIPTION_HANDSHAKE_FAILURE = 40

_NO_TLS = "this phone build has no TLS: no OpenSSL was compiled in, and nothing leaves the device"


class SSLContext:
    def __init__(self, protocol=None):
        self.protocol = protocol if protocol is not None else PROTOCOL_TLS_CLIENT
        self.verify_mode = CERT_NONE
        self.check_hostname = False
        self.minimum_version = None
        self.maximum_version = None
        self.options = 0

    def load_default_certs(self, purpose=None):
        return None

    def load_verify_locations(self, cafile=None, capath=None, cadata=None):
        return None

    def set_ciphers(self, ciphers):
        return None

    def set_alpn_protocols(self, protocols):
        return None

    def set_default_verify_paths(self):
        return None

    def wrap_socket(self, sock, *args, **kwargs):
        raise SSLError(_NO_TLS)

    def wrap_bio(self, *args, **kwargs):
        raise SSLError(_NO_TLS)


def create_default_context(purpose=None, *, cafile=None, capath=None, cadata=None):
    return SSLContext(PROTOCOL_TLS_CLIENT)


def create_urllib3_context(*args, **kwargs):
    return SSLContext(PROTOCOL_TLS_CLIENT)


def get_default_verify_paths():
    return (None, None, None, None)


def RAND_bytes(n):
    return os.urandom(n)


def RAND_status():
    return 1


def cert_time_to_seconds(text):
    raise CertificateError(_NO_TLS)
