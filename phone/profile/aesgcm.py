"""AES-GCM in pure Python.

The backend seals audit details and wraps the audit key with AES-GCM. On the
phone there is no `cryptography` wheel (a Rust extension with no Android build),
and AES-GCM is small enough to implement correctly rather than to drop: an audit
trail that cannot be sealed is not the same trail.

Only the forward cipher is needed: GCM decrypts by running AES over the counter
blocks, so no inverse cipher is implemented. Correctness is checked against the
NIST GCM test vectors in phone/tests/test_phone_crypto.py.
"""


def _gmul(a: int, b: int) -> int:
    """Multiplication in GF(2^8) with the AES polynomial."""
    product = 0
    for _ in range(8):
        if b & 1:
            product ^= a
        high = a & 0x80
        a = (a << 1) & 0xFF
        if high:
            a ^= 0x1B
        b >>= 1
    return product


def _rotl8(value: int, shift: int) -> int:
    return ((value << shift) | (value >> (8 - shift))) & 0xFF


def _build_sbox():
    inverse = [0] * 256
    for a in range(1, 256):
        for b in range(1, 256):
            if _gmul(a, b) == 1:
                inverse[a] = b
                break
    box = []
    for a in range(256):
        s = inverse[a]
        s ^= _rotl8(s, 1) ^ _rotl8(s, 2) ^ _rotl8(s, 3) ^ _rotl8(s, 4) ^ 0x63
        box.append(s)
    return box


_SBOX = _build_sbox()


def _expand_key(key: bytes):
    if len(key) not in (16, 24, 32):
        raise ValueError("an AES key is 16, 24 or 32 bytes")
    nk = len(key) // 4
    rounds = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (rounds + 1)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = _gmul(rcon, 2)
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - nk][j] ^ temp[j] for j in range(4)])
    return words, rounds


def _add_round_key(state, words, rnd):
    for c in range(4):
        word = words[rnd * 4 + c]
        for r in range(4):
            state[r][c] ^= word[r]


def _sub_bytes(state):
    for r in range(4):
        for c in range(4):
            state[r][c] = _SBOX[state[r][c]]


def _shift_rows(state):
    for r in range(1, 4):
        state[r] = state[r][r:] + state[r][:r]


def _mix_columns(state):
    for c in range(4):
        a = [state[r][c] for r in range(4)]
        state[0][c] = _gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3]
        state[1][c] = a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3]
        state[2][c] = a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3)
        state[3][c] = _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)


def _encrypt_block(words, rounds, block: bytes) -> bytes:
    state = [[block[r + 4 * c] for c in range(4)] for r in range(4)]
    _add_round_key(state, words, 0)
    for rnd in range(1, rounds):
        _sub_bytes(state)
        _shift_rows(state)
        _mix_columns(state)
        _add_round_key(state, words, rnd)
    _sub_bytes(state)
    _shift_rows(state)
    _add_round_key(state, words, rounds)
    return bytes(state[r][c] for c in range(4) for r in range(4))


_R = 0xE1 << 120


def _gf_multiply(x: int, y: int) -> int:
    z = 0
    v = y
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= v
        if v & 1:
            v = (v >> 1) ^ _R
        else:
            v >>= 1
    return z


def _ghash(h: int, data: bytes) -> int:
    y = 0
    for i in range(0, len(data), 16):
        y = _gf_multiply(y ^ int.from_bytes(data[i:i + 16], "big"), h)
    return y


def _pad(data: bytes) -> bytes:
    return data + b"\x00" * (-len(data) % 16)


def _tag(words, rounds, h: int, nonce: bytes, aad: bytes, ciphertext: bytes) -> bytes:
    if len(nonce) == 12:
        j0 = nonce + b"\x00\x00\x00\x01"
    else:
        j0 = _ghash(h, _pad(nonce) + b"\x00" * 8 + (len(nonce) * 8).to_bytes(8, "big")).to_bytes(16, "big")
    lengths = (len(aad) * 8).to_bytes(8, "big") + (len(ciphertext) * 8).to_bytes(8, "big")
    s = _ghash(h, _pad(aad) + _pad(ciphertext) + lengths)
    mask = _encrypt_block(words, rounds, j0)
    return bytes(a ^ b for a, b in zip(s.to_bytes(16, "big"), mask))


def _counter_crypt(words, rounds, j0: bytes, data: bytes) -> bytes:
    out = bytearray()
    counter = int.from_bytes(j0, "big")
    for start in range(0, len(data), 16):
        counter = (counter & ~0xFFFFFFFF) | ((counter + 1) & 0xFFFFFFFF)
        stream = _encrypt_block(words, rounds, counter.to_bytes(16, "big"))
        chunk = data[start:start + 16]
        out.extend(a ^ b for a, b in zip(chunk, stream))
    return bytes(out)


class AESGCM:
    """The two calls the backend makes: encrypt and decrypt, with associated data."""

    def __init__(self, key: bytes):
        self._words, self._rounds = _expand_key(bytes(key))
        self._h = int.from_bytes(_encrypt_block(self._words, self._rounds, b"\x00" * 16), "big")

    def encrypt(self, nonce: bytes, data: bytes, associated_data: bytes = b"") -> bytes:
        if len(nonce) < 8:
            raise ValueError("a GCM nonce is at least 8 bytes")
        aad = bytes(associated_data or b"")
        if len(nonce) == 12:
            j0 = bytes(nonce) + b"\x00\x00\x00\x01"
        else:
            j0 = _ghash(self._h, _pad(bytes(nonce)) + b"\x00" * 8 + (len(nonce) * 8).to_bytes(8, "big")).to_bytes(16, "big")
        ciphertext = _counter_crypt(self._words, self._rounds, j0, bytes(data))
        return ciphertext + _tag(self._words, self._rounds, self._h, bytes(nonce), aad, ciphertext)

    def decrypt(self, nonce: bytes, data: bytes, associated_data: bytes = b"") -> bytes:
        data = bytes(data)
        if len(data) < 16:
            raise ValueError("the sealed data is shorter than its tag")
        ciphertext, tag = data[:-16], data[-16:]
        aad = bytes(associated_data or b"")
        if len(nonce) == 12:
            j0 = bytes(nonce) + b"\x00\x00\x00\x01"
        else:
            j0 = _ghash(self._h, _pad(bytes(nonce)) + b"\x00" * 8 + (len(nonce) * 8).to_bytes(16, "big")[:8]).to_bytes(16, "big")
        expected = _tag(self._words, self._rounds, self._h, bytes(nonce), aad, ciphertext)
        if not _constant_time_equal(expected, tag):
            raise InvalidTag("the sealed data did not authenticate")
        return _counter_crypt(self._words, self._rounds, j0, ciphertext)


def _constant_time_equal(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= x ^ y
    return diff == 0


class InvalidTag(Exception):
    """The ciphertext or its associated data was altered."""
