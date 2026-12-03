"""Trace the logo raster into the clean vector mark, `static/img/mark.svg`.

    python tools/trace_logo.py [docs/mockups/assets/mark.png]

Run by hand once; the SVG is the source of every icon after that (see
tools/make_icons.py). Needs Pillow and numpy, which the venv has.

How: the mark's alpha, slightly blurred, is cut at 50% with marching squares
(so edges land between pixels, not on them), each outline is split at its sharp
corners, and each piece is fitted with as few cubic Bézier curves as keep it
within a fraction of a pixel (Schneider's method, Graphics Gems 1990). The
result is one path with the even-odd fill rule, in a 1000-unit box.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "mockups" / "assets" / "mark.png"
TARGET = ROOT / "static" / "img" / "mark.svg"

BLUR = 0.8  # px: rounds off single-pixel steps, keeps the shapes
LEVEL = 0.5
MIN_AREA = 12.0  # px²: specks smaller than this are dropped
CORNER_DEGREES = 110  # a turn sharper than this is a corner
TOLERANCE = 1.0  # px: how far a curve may stray from the outline
SIDE = 1000.0  # the longer side of the mark in the SVG

Point = tuple[float, float]


# ─────────────────────────────── Outlines ───────────────────────────────


def outlines(alpha: np.ndarray, level: float = LEVEL) -> list[list[Point]]:
    """Closed outlines where `alpha` crosses `level` (marching squares)."""
    a = np.pad(alpha, 1)
    inside = a >= level
    h, w = a.shape
    code = (inside[:-1, :-1].astype(np.uint8) * 8 + inside[:-1, 1:] * 4 + inside[1:, 1:] * 2 + inside[1:, :-1] * 1)

    def cross(p: tuple[int, int], q: tuple[int, int]) -> Point:
        (y0, x0), (y1, x1) = p, q
        v0, v1 = a[y0, x0], a[y1, x1]
        t = 0.5 if v1 == v0 else (level - v0) / (v1 - v0)
        return (x0 + (x1 - x0) * t - 1, y0 + (y1 - y0) * t - 1)

    # Edges of cell (y, x): top, right, bottom, left, each a hashable key.
    def edge(y: int, x: int, side: str) -> tuple[int, int, str]:
        if side == "t":
            return (y, x, "h")
        if side == "b":
            return (y + 1, x, "h")
        if side == "l":
            return (y, x, "v")
        return (y, x + 1, "v")

    def point(key: tuple[int, int, str]) -> Point:
        y, x, kind = key
        return cross((y, x), (y, x + 1)) if kind == "h" else cross((y, x), (y + 1, x))

    table = {1: [("l", "b")], 2: [("b", "r")], 3: [("l", "r")], 4: [("t", "r")], 6: [("t", "b")], 7: [("l", "t")],
             8: [("l", "t")], 9: [("t", "b")], 11: [("t", "r")], 12: [("l", "r")], 13: [("b", "r")], 14: [("l", "b")]}
    links: dict[tuple, list[tuple]] = {}
    ys, xs = np.nonzero((code > 0) & (code < 15))
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        c = int(code[y, x])
        if c in (5, 10):  # a saddle: the centre decides which corners join
            centre = (a[y, x] + a[y, x + 1] + a[y + 1, x] + a[y + 1, x + 1]) / 4 >= level
            pairs = [("l", "t"), ("b", "r")] if (c == 5) == centre else [("l", "b"), ("t", "r")]
        else:
            pairs = table[c]
        for s1, s2 in pairs:
            k1, k2 = edge(y, x, s1), edge(y, x, s2)
            links.setdefault(k1, []).append(k2)
            links.setdefault(k2, []).append(k1)

    loops: list[list[Point]] = []
    seen: set[tuple] = set()
    for start in links:
        if start in seen:
            continue
        loop = [start]
        seen.add(start)
        prev, here = None, start
        while True:
            options = [n for n in links[here] if n != prev and n not in seen]
            if not options:
                break
            prev, here = here, options[0]
            seen.add(here)
            loop.append(here)
        if len(loop) > 8:
            loops.append([point(k) for k in loop])
    return loops


def area(loop: list[Point]) -> float:
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(loop, loop[1:] + loop[:1], strict=True))) / 2


# ─────────────────────────────── Corners ───────────────────────────────


def corners(loop: list[Point], reach: int = 5) -> list[int]:
    """Indices where the outline turns sharply, at most one per stretch."""
    n = len(loop)
    turn = []
    for i in range(n):
        ax, ay = loop[(i - reach) % n]
        bx, by = loop[i]
        cx, cy = loop[(i + reach) % n]
        v1, v2 = (ax - bx, ay - by), (cx - bx, cy - by)
        d = math.hypot(*v1) * math.hypot(*v2)
        angle = 180.0 if d == 0 else math.degrees(math.acos(max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / d))))
        turn.append(angle)
    found = []
    for i in range(n):
        if turn[i] < CORNER_DEGREES and all(turn[i] <= turn[(i + k) % n] for k in range(-reach, reach + 1)):
            if not found or i - found[-1] > reach:
                found.append(i)
    return found


# ─────────────────────────────── Fitting ───────────────────────────────


def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1])


def _norm(v: Point) -> Point:
    d = math.hypot(*v)
    return (0.0, 0.0) if d == 0 else (v[0] / d, v[1] / d)


def _bez(c: list[Point], t: float) -> Point:
    m = 1 - t
    return (m**3 * c[0][0] + 3 * m * m * t * c[1][0] + 3 * m * t * t * c[2][0] + t**3 * c[3][0],
            m**3 * c[0][1] + 3 * m * m * t * c[1][1] + 3 * m * t * t * c[2][1] + t**3 * c[3][1])


def _bez1(c: list[Point], t: float) -> Point:
    m = 1 - t
    return (3 * (m * m * (c[1][0] - c[0][0]) + 2 * m * t * (c[2][0] - c[1][0]) + t * t * (c[3][0] - c[2][0])),
            3 * (m * m * (c[1][1] - c[0][1]) + 2 * m * t * (c[2][1] - c[1][1]) + t * t * (c[3][1] - c[2][1])))


def _bez2(c: list[Point], t: float) -> Point:
    m = 1 - t
    return (6 * (m * (c[2][0] - 2 * c[1][0] + c[0][0]) + t * (c[3][0] - 2 * c[2][0] + c[1][0])),
            6 * (m * (c[2][1] - 2 * c[1][1] + c[0][1]) + t * (c[3][1] - 2 * c[2][1] + c[1][1])))


def _params(points: list[Point]) -> list[float]:
    u = [0.0]
    for a, b in zip(points, points[1:], strict=False):
        u.append(u[-1] + math.hypot(*_sub(b, a)))
    total = u[-1] or 1.0
    return [x / total for x in u]


def _generate(points: list[Point], u: list[float], t1: Point, t2: Point) -> list[Point]:
    first, last = points[0], points[-1]
    c = [[0.0, 0.0], [0.0, 0.0]]
    x = [0.0, 0.0]
    for p, t in zip(points, u, strict=True):
        m = 1 - t
        a1 = (t1[0] * 3 * m * m * t, t1[1] * 3 * m * m * t)
        a2 = (t2[0] * 3 * m * t * t, t2[1] * 3 * m * t * t)
        c[0][0] += a1[0] * a1[0] + a1[1] * a1[1]
        c[0][1] += a1[0] * a2[0] + a1[1] * a2[1]
        c[1][1] += a2[0] * a2[0] + a2[1] * a2[1]
        base = (m**3 + 3 * m * m * t, m**3 + 3 * m * m * t)
        tail = (3 * m * t * t + t**3, 3 * m * t * t + t**3)
        tmp = (p[0] - (first[0] * base[0] + last[0] * tail[0]), p[1] - (first[1] * base[1] + last[1] * tail[1]))
        x[0] += a1[0] * tmp[0] + a1[1] * tmp[1]
        x[1] += a2[0] * tmp[0] + a2[1] * tmp[1]
    c[1][0] = c[0][1]
    det = c[0][0] * c[1][1] - c[1][0] * c[0][1]
    alpha1 = (x[0] * c[1][1] - x[1] * c[0][1]) / det if det else 0.0
    alpha2 = (c[0][0] * x[1] - c[1][0] * x[0]) / det if det else 0.0
    seg = math.hypot(*_sub(last, first))
    if alpha1 < seg * 1e-6 or alpha2 < seg * 1e-6:
        alpha1 = alpha2 = seg / 3
    return [first, (first[0] + t1[0] * alpha1, first[1] + t1[1] * alpha1),
            (last[0] + t2[0] * alpha2, last[1] + t2[1] * alpha2), last]


def _worst(points: list[Point], curve: list[Point], u: list[float]) -> tuple[float, int]:
    worst, index = 0.0, len(points) // 2
    for i, (p, t) in enumerate(zip(points, u, strict=True)):
        q = _bez(curve, t)
        d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
        if d > worst:
            worst, index = d, i
    return worst, index


def _reparam(points: list[Point], curve: list[Point], u: list[float]) -> list[float]:
    out = []
    for p, t in zip(points, u, strict=True):
        q, d1, d2 = _bez(curve, t), _bez1(curve, t), _bez2(curve, t)
        num = (q[0] - p[0]) * d1[0] + (q[1] - p[1]) * d1[1]
        den = d1[0] ** 2 + d1[1] ** 2 + (q[0] - p[0]) * d2[0] + (q[1] - p[1]) * d2[1]
        out.append(t if den == 0 else min(1.0, max(0.0, t - num / den)))
    return out


def fit(points: list[Point], t1: Point, t2: Point, tolerance: float = TOLERANCE) -> list[list[Point]]:
    """Cubic curves through `points` with end tangents t1 (out of the start) and t2 (into the end, reversed)."""
    if len(points) == 2:
        seg = math.hypot(*_sub(points[1], points[0])) / 3
        return [[points[0], (points[0][0] + t1[0] * seg, points[0][1] + t1[1] * seg),
                 (points[1][0] + t2[0] * seg, points[1][1] + t2[1] * seg), points[1]]]
    u = _params(points)
    curve = _generate(points, u, t1, t2)
    worst, split = _worst(points, curve, u)
    limit = tolerance * tolerance
    if worst < limit:
        return [curve]
    if worst < limit * 16:
        for _ in range(20):
            u = _reparam(points, curve, u)
            curve = _generate(points, u, t1, t2)
            worst, split = _worst(points, curve, u)
            if worst < limit:
                return [curve]
    split = max(1, min(len(points) - 2, split))
    centre = _norm(_sub(points[split - 1], points[split + 1]))
    return (fit(points[: split + 1], t1, centre, tolerance)
            + fit(points[split:], (-centre[0], -centre[1]), t2, tolerance))


def _tangent(points: list[Point], i: int, step: int, reach: int = 4) -> Point:
    """Direction from points[i] towards its neighbours `step` (+1 or -1), averaged."""
    n = len(points)
    total = (0.0, 0.0)
    for k in range(1, reach + 1):
        j = i + step * k
        if 0 <= j < n:
            d = _norm(_sub(points[j], points[i]))
            total = (total[0] + d[0], total[1] + d[1])
    return _norm(total)


def fit_loop(loop: list[Point]) -> list[list[Point]]:
    found = corners(loop)
    if not found:
        # A smooth outline: start anywhere with a shared tangent.
        found = [0]
        smooth = True
    else:
        smooth = False
    n = len(loop)
    curves: list[list[Point]] = []
    for k, start in enumerate(found):
        end = found[(k + 1) % len(found)]
        length = (end - start) % n or n
        piece = [loop[(start + i) % n] for i in range(length + 1)]
        if smooth:
            ahead = _norm(_sub(loop[(start + 3) % n], loop[(start - 3) % n]))
            t1, t2 = ahead, (-ahead[0], -ahead[1])
        else:
            t1, t2 = _tangent(piece, 0, 1), _tangent(piece, len(piece) - 1, -1)
        curves += fit(piece, t1, t2)
    return curves


# ─────────────────────────────── Writing ───────────────────────────────


def svg(loops: list[list[list[Point]]], box: tuple[float, float, float, float]) -> str:
    left, top, right, bottom = box
    scale = SIDE / max(right - left, bottom - top)
    width, height = (right - left) * scale, (bottom - top) * scale

    def f(p: Point) -> str:
        return f"{(p[0] - left) * scale:.1f} {(p[1] - top) * scale:.1f}"

    parts = []
    for curves in loops:
        parts.append("M" + f(curves[0][0]))
        parts += ["C" + " ".join(f(p) for p in c[1:]) for c in curves]
        parts.append("Z")
    body = "".join(parts).replace(".0 ", " ").replace(".0C", "C").replace(".0Z", "Z")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}">'
            f"<title>Project Athena</title>"
            f'<path fill="currentColor" fill-rule="evenodd" d="{body}"/></svg>\n')


def main(source: Path = SOURCE, target: Path = TARGET) -> None:
    image = Image.open(source).convert("RGBA")
    alpha = image.getchannel("A").filter(ImageFilter.GaussianBlur(BLUR))
    a = np.asarray(alpha, dtype=np.float64) / 255.0
    loops = [loop for loop in outlines(a) if area(loop) >= MIN_AREA]
    xs = [p[0] for loop in loops for p in loop]
    ys = [p[1] for loop in loops for p in loop]
    pad = 2.0
    box = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    fitted = [fit_loop(loop) for loop in loops]
    target.write_text(svg(fitted, box), encoding="utf-8")
    count = sum(len(c) for c in fitted)
    print(f"{target.relative_to(ROOT)}: {len(fitted)} outlines, {count} curves, {target.stat().st_size} bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else SOURCE)
