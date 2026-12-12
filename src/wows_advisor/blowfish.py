"""Pure-Python Blowfish (decrypt only), enough to read replay files without a crypto library.

Blowfish's initial P-array and S-boxes are the fractional hexadecimal digits of pi, so they
are computed here (Machin's formula on integers) rather than typed out as 4 KB of constants.
Correctness is checked against the published test vectors in tests/test_replay.py.
"""

from __future__ import annotations

import struct
from functools import lru_cache

_WORDS = 18 + 4 * 256


def _arctan_inv(x: int, one: int) -> int:
    total = term = one // x
    x2, n, sign = x * x, 3, -1
    while term:
        term //= x2
        total += sign * (term // n)
        n += 2
        sign = -sign
    return total


@lru_cache(maxsize=1)
def _pi_words() -> tuple[int, ...]:
    bits = _WORDS * 32
    one = 1 << (bits + 64)
    pi = 4 * (4 * _arctan_inv(5, one) - _arctan_inv(239, one))
    frac = (pi - (3 << (bits + 64))) >> 64  # fractional part, `bits` bits wide
    return tuple((frac >> (bits - 32 * (i + 1))) & 0xFFFFFFFF for i in range(_WORDS))


class Blowfish:
    def __init__(self, key: bytes):
        words = _pi_words()
        self.p = list(words[:18])
        self.s = [list(words[18 + 256 * i: 18 + 256 * (i + 1)]) for i in range(4)]
        k = len(key)
        for i in range(18):
            w = 0
            for j in range(4):
                w = (w << 8) | key[(i * 4 + j) % k]
            self.p[i] ^= w
        left = right = 0
        for i in range(0, 18, 2):
            left, right = self._encrypt(left, right)
            self.p[i], self.p[i + 1] = left, right
        for box in self.s:
            for i in range(0, 256, 2):
                left, right = self._encrypt(left, right)
                box[i], box[i + 1] = left, right

    def _f(self, x: int) -> int:
        s0, s1, s2, s3 = self.s
        return ((((s0[x >> 24] + s1[(x >> 16) & 0xFF]) & 0xFFFFFFFF) ^ s2[(x >> 8) & 0xFF]) + s3[x & 0xFF]) & 0xFFFFFFFF

    def _encrypt(self, left: int, right: int) -> tuple[int, int]:
        p = self.p
        for i in range(16):
            left ^= p[i]
            right ^= self._f(left)
            left, right = right, left
        left, right = right, left
        return left ^ p[17], right ^ p[16]

    def encrypt_block(self, block: bytes) -> bytes:
        left, right = struct.unpack(">II", block)
        return struct.pack(">II", *self._encrypt(left, right))

    def decrypt_block(self, block: bytes) -> bytes:
        left, right = struct.unpack(">II", block)
        p, s0, s1, s2, s3 = self.p, *self.s
        for i in range(17, 1, -1):
            left ^= p[i]
            x = left
            right ^= ((((s0[x >> 24] + s1[(x >> 16) & 0xFF]) & 0xFFFFFFFF) ^ s2[(x >> 8) & 0xFF]) + s3[x & 0xFF]) & 0xFFFFFFFF
            left, right = right, left
        left, right = right, left
        return struct.pack(">II", left ^ p[0], right ^ p[1])
