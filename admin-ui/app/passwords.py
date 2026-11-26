"""Pure-python sha512-crypt (the $6$ format used by /etc/shadow).

Implements the algorithm from Ulrich Drepper's SHA-crypt specification:
http://www.akkadia.org/drepper/SHA-crypt.txt

No external dependencies; verified against the spec's published test vector
in tests/test_passwords.py.
"""

from __future__ import annotations

import hashlib
import secrets

ITOA64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
DEFAULT_ROUNDS = 5000
MAX_SALT_LEN = 16


def _b64_from_24bit(b2: int, b1: int, b0: int, count: int) -> str:
    w = (b2 << 16) | (b1 << 8) | b0
    return "".join(ITOA64[(w >> (6 * i)) & 0x3F] for i in range(count))


def _encode_digest(digest: bytes) -> str:
    # The permuted output order from the SHA-crypt spec.
    order = (
        (0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4),
        (47, 5, 26), (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51),
        (31, 52, 10), (53, 11, 32), (12, 33, 54), (34, 55, 13), (56, 14, 35),
        (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60), (40, 61, 19),
        (62, 20, 41),
    )
    out = [_b64_from_24bit(digest[a], digest[b], digest[c], 4) for a, b, c in order]
    out.append(_b64_from_24bit(0, 0, digest[63], 2))
    return "".join(out)


def sha512_crypt(password: str, salt: str | None = None, rounds: int = DEFAULT_ROUNDS) -> str:
    if not password:
        raise ValueError("password must not be empty")
    if salt is None:
        salt = "".join(secrets.choice(ITOA64) for _ in range(MAX_SALT_LEN))
    salt = salt[:MAX_SALT_LEN]
    rounds = min(max(rounds, 1000), 999_999_999)

    pw = password.encode()
    salt_b = salt.encode()

    ctx = hashlib.sha512()
    ctx.update(pw)
    ctx.update(salt_b)

    alt = hashlib.sha512()
    alt.update(pw)
    alt.update(salt_b)
    alt.update(pw)
    alt_digest = alt.digest()

    cnt = len(pw)
    while cnt > 0:
        ctx.update(alt_digest[: min(64, cnt)])
        cnt -= 64

    cnt = len(pw)
    while cnt:
        if cnt & 1:
            ctx.update(alt_digest)
        else:
            ctx.update(pw)
        cnt >>= 1
    digest = ctx.digest()

    p_ctx = hashlib.sha512()
    for _ in range(len(pw)):
        p_ctx.update(pw)
    p_bytes = (p_ctx.digest() * ((len(pw) + 63) // 64))[: len(pw)]

    s_ctx = hashlib.sha512()
    for _ in range(16 + digest[0]):
        s_ctx.update(salt_b)
    s_bytes = (s_ctx.digest() * ((len(salt_b) + 63) // 64))[: len(salt_b)]

    for i in range(rounds):
        ctx = hashlib.sha512()
        ctx.update(p_bytes if i & 1 else digest)
        if i % 3:
            ctx.update(s_bytes)
        if i % 7:
            ctx.update(p_bytes)
        ctx.update(digest if i & 1 else p_bytes)
        digest = ctx.digest()

    prefix = f"$6$rounds={rounds}${salt}$" if rounds != DEFAULT_ROUNDS else f"$6${salt}$"
    return prefix + _encode_digest(digest)
