"""sRGB (D65) to CIELAB and CIE76 distance, independent of Blender."""

import csv
from functools import cache
from math import dist
from pathlib import Path


@cache
def lab(color):
    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    def f(t):
        d = 6 / 29
        return t ** (1 / 3) if t > d**3 else t / (3 * d * d) + 4 / 29

    if len(color) != 7 or color[0] != "#":
        raise ValueError(color)
    r, g, b = map(linear, bytes.fromhex(color[1:]))
    x = f((0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047)
    y = f(0.2126729 * r + 0.7151522 * g + 0.072175 * b)
    z = f((0.0193339 * r + 0.119192 * g + 0.9503041 * b) / 1.08883)
    return 116 * y - 16, 500 * (x - y), 200 * (y - z)


def delta_e(a, b):
    return dist(lab(a), lab(b))


def legacy_colors():
    path = Path(__file__).resolve().parents[2] / "review/visual-space-20261121/scene-index.csv"
    with path.open(encoding="utf-8-sig") as file:
        return {row["试样基色 sRGB"].upper() for row in csv.DictReader(file)}
