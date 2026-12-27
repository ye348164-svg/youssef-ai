"""Ed25519 (RFC 8032) in pure Python.

The phone has no `cryptography` wheel to install: that package is a Rust
extension with no Android build. The backend uses exactly one signature scheme,
Ed25519, to sign the audit anchor, so this is a straight implementation of the
RFC instead of a dependency the phone cannot have.

It is not constant time. It signs one checkpoint every AUDIT_ANCHOR_EVERY audit
rows on a device only its owner holds, so the timing signal it leaks is his own
process talking to itself.
"""

import hashlib

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * _inv(_D * y * y + 1)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * _inv(5) % _P
_BX = _xrecover(_BY)
_B = (_BX % _P, _BY % _P, 1, (_BX * _BY) % _P)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    dd = z1 * 2 * z2 % _P
    e = b - a
    f = dd - c
    g = dd + c
    h = b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _double(p):
    return _add(p, p)


def _mul(p, e: int):
    result = (0, 1, 1, 0)
    addend = p
    while e > 0:
        if e & 1:
            result = _add(result, addend)
        addend = _double(addend)
        e >>= 1
    return result


def _encode_point(p) -> bytes:
    x, y, z, _t = p
    zinv = _inv(z)
    x = x * zinv % _P
    y = y * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decode_point(s: bytes):
    if len(s) != 32:
        raise ValueError("an Ed25519 point is 32 bytes")
    y = int.from_bytes(s, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    if y >= _P:
        raise ValueError("not a point on the curve")
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _P - x
    p = (x, y, 1, x * y % _P)
    if not _is_on_curve(p):
        raise ValueError("not a point on the curve")
    return p


def _is_on_curve(p) -> bool:
    x, y, z, t = p
    return (-x * x + y * y - 1 - _D * t * t) % _P == 0 and (x * y) % _P == t % _P


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _expand(seed: bytes):
    if len(seed) != 32:
        raise ValueError("an Ed25519 private key is 32 bytes")
    h = _sha512(seed)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed: bytes) -> bytes:
    a, _prefix = _expand(seed)
    return _encode_point(_mul(_B, a))


def sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _expand(seed)
    public = _encode_point(_mul(_B, a))
    r = int.from_bytes(_sha512(prefix + message), "little") % _L
    big_r = _encode_point(_mul(_B, r))
    k = int.from_bytes(_sha512(big_r + public + message), "little") % _L
    s = (r + k * a) % _L
    return big_r + int.to_bytes(s, 32, "little")


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(signature) != 64 or len(public) != 32:
        return False
    try:
        a_point = _decode_point(public)
        big_r = _decode_point(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(_sha512(signature[:32] + public + message), "little") % _L
    left = _mul(_B, s)
    right = _add(big_r, _mul(a_point, k))
    return _encode_point(left) == _encode_point(right)
