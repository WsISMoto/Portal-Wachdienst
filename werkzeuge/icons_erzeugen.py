# -*- coding: utf-8 -*-
"""Erzeugt icon-192.png und icon-512.png (ohne Zusatzpakete). Start: python werkzeuge/icons_erzeugen.py"""
import math
import os
import struct
import zlib

ZIEL = os.path.join(os.path.dirname(__file__), "..", "app", "static")
BLAU, ROT, WEISS = (0x1F, 0x4E, 0x79), (0xC0, 0x00, 0x00), (255, 255, 255)


def pixel(x, y, n):
    u, v = x / n * 64, y / n * 64          # in SVG-Koordinaten (64×64)
    if v < 6:
        return ROT
    d = math.hypot(u - 32, v - 35)
    if abs(d - 19) <= 2.5:
        return WEISS
    # Zeiger: (32,23)→(32,36) und (32,36)→(40,41)
    def strecke(ax, ay, bx, by):
        dx, dy = bx - ax, by - ay
        t = max(0, min(1, ((u - ax) * dx + (v - ay) * dy) / (dx * dx + dy * dy)))
        return math.hypot(u - (ax + t * dx), v - (ay + t * dy))
    if min(strecke(32, 23, 32, 36), strecke(32, 36, 40, 41)) <= 2.5:
        return WEISS
    return BLAU


def png(n, pfad):
    roh = b"".join(b"\x00" + bytes(c for x in range(n) for c in pixel(x + .5, y + .5, n)) for y in range(n))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(pfad, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(roh, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    for n in (192, 512):
        png(n, os.path.join(ZIEL, f"icon-{n}.png"))
    print("ok")
