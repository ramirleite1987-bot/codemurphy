"""libsodium sealed boxes (crypto_box_seal) in pure Python, to store GitHub Actions secrets.

GitHub only accepts a secret encrypted to the repository's public key with a sealed box. The project has no runtime
dependencies, so the panel carries this small implementation: X25519, HSalsa20/XSalsa20, Poly1305 and the
BLAKE2b nonce, as libsodium defines them. It only encrypts (the panel never decrypts a secret); `seal_open` exists
for the tests. Values are short (API keys and a PEM), so speed does not matter. Not constant time: it runs on the
panel host, on values the panel's own operator typed, never on attacker-chosen ciphertexts.
"""
import hashlib
import hmac
import os
import struct

P = 2**255 - 19
_A24 = 121665
_MASK32 = 0xFFFFFFFF


# --- X25519 (RFC 7748) --------------------------------------------------------------------------

def _clamp(scalar):
    k = bytearray(scalar)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    return int.from_bytes(k, "little")


def x25519(scalar, point):
    if len(scalar) != 32 or len(point) != 32:
        raise ValueError("X25519 needs 32-byte inputs")
    k = _clamp(scalar)
    u = int.from_bytes(point, "little") & ((1 << 255) - 1)
    x1, x2, z2, x3, z3, swap = u, 1, 0, u, 1, 0
    for t in reversed(range(255)):
        bit = (k >> t) & 1
        swap ^= bit
        if swap:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b = (x2 + z2) % P, (x2 - z2) % P
        aa, bb = a * a % P, b * b % P
        e = (aa - bb) % P
        c, d = (x3 + z3) % P, (x3 - z3) % P
        da, cb = d * a % P, c * b % P
        x3 = (da + cb) ** 2 % P
        z3 = x1 * (da - cb) ** 2 % P
        x2 = aa * bb % P
        z2 = e * (aa + _A24 * e) % P
    if swap:
        x2, z2 = x3, z3
    shared = (x2 * pow(z2, P - 2, P) % P).to_bytes(32, "little")
    if not any(shared):
        raise ValueError("X25519 produced the all-zero shared secret")
    return shared


def public_key(secret):
    return x25519(secret, (9).to_bytes(32, "little"))


# --- Salsa20 family -----------------------------------------------------------------------------

def _rotl(v, n):
    return ((v << n) | (v >> (32 - n))) & _MASK32


def _rounds(x):
    for _ in range(10):
        for a, b, c, d in ((0, 4, 8, 12), (5, 9, 13, 1), (10, 14, 2, 6), (15, 3, 7, 11),
                           (0, 1, 2, 3), (5, 6, 7, 4), (10, 11, 8, 9), (15, 12, 13, 14)):
            x[b] ^= _rotl((x[a] + x[d]) & _MASK32, 7)
            x[c] ^= _rotl((x[b] + x[a]) & _MASK32, 9)
            x[d] ^= _rotl((x[c] + x[b]) & _MASK32, 13)
            x[a] ^= _rotl((x[d] + x[c]) & _MASK32, 18)
    return x


_SIGMA = struct.unpack("<4I", b"expand 32-byte k")


def _state(key, sixteen):
    k = struct.unpack("<8I", key)
    n = struct.unpack("<4I", sixteen)
    return [_SIGMA[0], *k[:4], _SIGMA[1], *n, _SIGMA[2], *k[4:], _SIGMA[3]]


def hsalsa20(key, nonce16):
    x = _rounds(_state(key, nonce16))
    return struct.pack("<8I", *(x[i] for i in (0, 5, 10, 15, 6, 7, 8, 9)))


def salsa20_stream(key, nonce8, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        start = _state(key, nonce8 + struct.pack("<Q", counter))
        x = _rounds(list(start))
        out += struct.pack("<16I", *(((a + b) & _MASK32) for a, b in zip(x, start)))
        counter += 1
    return bytes(out[:length])


# --- Poly1305 (RFC 8439) ------------------------------------------------------------------------

def poly1305(key, message):
    r = int.from_bytes(key[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    s = int.from_bytes(key[16:32], "little")
    acc, p = 0, (1 << 130) - 5
    for i in range(0, len(message), 16):
        block = message[i:i + 16] + b"\x01"
        acc = (acc + int.from_bytes(block, "little")) * r % p
    return ((acc + s) & ((1 << 128) - 1)).to_bytes(16, "little")


# --- crypto_box and sealed boxes ----------------------------------------------------------------

def _secretbox(message, nonce, key):
    subkey = hsalsa20(key, nonce[:16])
    stream = salsa20_stream(subkey, nonce[16:], 32 + len(message))
    cipher = bytes(a ^ b for a, b in zip(message, stream[32:]))
    return poly1305(stream[:32], cipher) + cipher


def _secretbox_open(box, nonce, key):
    subkey = hsalsa20(key, nonce[:16])
    tag, cipher = box[:16], box[16:]
    stream = salsa20_stream(subkey, nonce[16:], 32 + len(cipher))
    if not hmac.compare_digest(poly1305(stream[:32], cipher), tag):
        raise ValueError("Sealed box authentication failed")
    return bytes(a ^ b for a, b in zip(cipher, stream[32:]))


def _box_key(secret, public):
    return hsalsa20(x25519(secret, public), bytes(16))


def _nonce(ephemeral_public, recipient_public):
    return hashlib.blake2b(ephemeral_public + recipient_public, digest_size=24).digest()


def seal(message, recipient_public, ephemeral_secret=None):
    """crypto_box_seal: anyone can encrypt to the public key; only its owner can open it."""
    if isinstance(message, str):
        message = message.encode("utf-8")
    if len(recipient_public) != 32:
        raise ValueError("The recipient public key must have 32 bytes")
    ephemeral_secret = ephemeral_secret or os.urandom(32)
    ephemeral_public = public_key(ephemeral_secret)
    box = _secretbox(message, _nonce(ephemeral_public, recipient_public), _box_key(ephemeral_secret, recipient_public))
    return ephemeral_public + box


def seal_open(sealed, recipient_secret):
    """crypto_box_seal_open, for tests."""
    if len(sealed) < 48:
        raise ValueError("Sealed box too short")
    ephemeral_public, box = sealed[:32], sealed[32:]
    recipient_public = public_key(recipient_secret)
    return _secretbox_open(box, _nonce(ephemeral_public, recipient_public),
                           _box_key(recipient_secret, ephemeral_public))
