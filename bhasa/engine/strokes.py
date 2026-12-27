"""Deterministic SVG / polyline handwriting stroke evaluator.

Parses SVG path data (``M/m``, ``L/l``, ``H/h``, ``V/v``, ``Q/q``, ``C/c``, ``Z/z``)
or raw polyline point arrays, normalizes glyphs inside a shared bounding box to
preserve relative stroke placement, resamples strokes uniformly by arc length,
and scores them using discrete Fréchet distance and start-to-end direction cosine.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import List, Sequence, Tuple, Union

Point = Tuple[float, float]
StrokeInput = Union[str, Sequence[Sequence[float]]]

_TOKEN_RE = re.compile(r"[MmLlHhVvQqCcZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")
_COMMAND_CHARS = set("MmLlHhVvQqCcZz")
_EPS = 1e-6


@dataclass(frozen=True)
class StrokeResult:
    index: int
    frechet_distance: float
    direction_cos: float
    passed: bool
    reversed: bool


@dataclass(frozen=True)
class StrokeEvaluation:
    correct: bool
    score: float
    expected_count: int
    actual_count: int
    stroke_results: List[StrokeResult] = field(default_factory=list)
    error_tags: List[str] = field(default_factory=list)
    swapped_indices: List[Tuple[int, int]] = field(default_factory=list)
    feedback: str = ""


def _sample_quad_bezier(p0: Point, p1: Point, p2: Point, steps: int = 8) -> List[Point]:
    pts: List[Point] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0]
        y = mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1]
        pts.append((x, y))
    return pts


def _sample_cubic_bezier(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = 10) -> List[Point]:
    pts: List[Point] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            mt * mt * mt * p0[0]
            + 3.0 * mt * mt * t * p1[0]
            + 3.0 * mt * t * t * p2[0]
            + t * t * t * p3[0]
        )
        y = (
            mt * mt * mt * p0[1]
            + 3.0 * mt * mt * t * p1[1]
            + 3.0 * mt * t * t * p2[1]
            + t * t * t * p3[1]
        )
        pts.append((x, y))
    return pts


def _parse_svg_path(path_str: str) -> List[Point]:
    tokens = _TOKEN_RE.findall(path_str)
    if not tokens:
        raise ValueError("empty SVG path")

    # Verify there are no stray non-whitespace garbage characters.
    cleaned = _TOKEN_RE.sub("", path_str)
    cleaned = cleaned.replace(",", "").strip()
    if cleaned:
        raise ValueError(f"malformed SVG path token(s): {cleaned!r}")

    points: List[Point] = []
    idx = 0
    cmd: str | None = None
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0

    def next_float() -> float:
        nonlocal idx
        if idx >= len(tokens) or tokens[idx] in _COMMAND_CHARS:
            raise ValueError(f"missing numeric argument for SVG command {cmd!r}")
        val = float(tokens[idx])
        idx += 1
        return val

    while idx < len(tokens):
        if tokens[idx] in _COMMAND_CHARS:
            cmd = tokens[idx]
            idx += 1
        elif cmd is None:
            raise ValueError("SVG path must start with a command")

        if cmd in ("M", "m"):
            x, y = next_float(), next_float()
            if cmd == "m" and points:
                cx, cy = cx + x, cy + y
            else:
                cx, cy = x, y
            sx, sy = cx, cy
            points.append((cx, cy))
            # Subsequent coordinate pairs after M/m are treated as implicit L/l.
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            x, y = next_float(), next_float()
            if cmd == "l":
                cx, cy = cx + x, cy + y
            else:
                cx, cy = x, y
            points.append((cx, cy))
        elif cmd in ("H", "h"):
            x = next_float()
            cx = (cx + x) if cmd == "h" else x
            points.append((cx, cy))
        elif cmd in ("V", "v"):
            y = next_float()
            cy = (cy + y) if cmd == "v" else y
            points.append((cx, cy))
        elif cmd in ("Q", "q"):
            x1, y1 = next_float(), next_float()
            x, y = next_float(), next_float()
            if cmd == "q":
                p1 = (cx + x1, cy + y1)
                p2 = (cx + x, cy + y)
            else:
                p1 = (x1, y1)
                p2 = (x, y)
            points.extend(_sample_quad_bezier((cx, cy), p1, p2))
            cx, cy = p2
        elif cmd in ("C", "c"):
            x1, y1 = next_float(), next_float()
            x2, y2 = next_float(), next_float()
            x, y = next_float(), next_float()
            if cmd == "c":
                p1 = (cx + x1, cy + y1)
                p2 = (cx + x2, cy + y2)
                p3 = (cx + x, cy + y)
            else:
                p1 = (x1, y1)
                p2 = (x2, y2)
                p3 = (x, y)
            points.extend(_sample_cubic_bezier((cx, cy), p1, p2, p3))
            cx, cy = p3
        elif cmd in ("Z", "z"):
            if points:
                points.append((sx, sy))
            cx, cy = sx, sy
            cmd = None
        else:
            raise ValueError(f"unsupported SVG command {cmd!r}")

    if not points:
        raise ValueError("SVG path produced no points")
    return points


def parse_stroke(stroke: StrokeInput) -> List[Point]:
    """Parse an SVG path string or ``[[x, y], ...]`` polyline into float points."""
    if isinstance(stroke, str):
        return _parse_svg_path(stroke)
    if not isinstance(stroke, Sequence) or isinstance(stroke, (bytes, bytearray)):
        raise ValueError("stroke must be an SVG path string or sequence of [x, y] pairs")
    points: List[Point] = []
    for pair in stroke:
        if not isinstance(pair, Sequence) or isinstance(pair, (str, bytes)) or len(pair) != 2:
            raise ValueError("each polyline point must be a [x, y] pair")
        x, y = float(pair[0]), float(pair[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("polyline coordinates must be finite numbers")
        points.append((x, y))
    if not points:
        raise ValueError("empty polyline stroke")
    return points


def resample_polyline(points: Sequence[Point], n: int = 24) -> List[Point]:
    """Resample a polyline into ``n`` points uniformly spaced by arc length."""
    if n < 2:
        raise ValueError("n must be >= 2")
    if not points:
        raise ValueError("cannot resample empty polyline")
    if len(points) == 1:
        return [points[0]] * n

    cum_lengths = [0.0]
    for i in range(1, len(points)):
        dx = points[i][0] - points[i - 1][0]
        dy = points[i][1] - points[i - 1][1]
        cum_lengths.append(cum_lengths[-1] + math.hypot(dx, dy))

    total = cum_lengths[-1]
    if total <= _EPS:
        return [points[0]] * n

    result: List[Point] = [points[0]]
    seg = 0
    for k in range(1, n - 1):
        target = (total * k) / (n - 1)
        while seg < len(cum_lengths) - 2 and cum_lengths[seg + 1] < target:
            seg += 1
        seg_start = cum_lengths[seg]
        seg_end = cum_lengths[seg + 1]
        seg_len = seg_end - seg_start
        t = 0.0 if seg_len <= _EPS else (target - seg_start) / seg_len
        p0, p1 = points[seg], points[seg + 1]
        result.append((p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])))
    result.append(points[-1])
    return result


def normalize_strokes(strokes: Sequence[Sequence[Point]]) -> List[List[Point]]:
    """Normalize all strokes in one glyph inside a shared bounding box centered in [0, 1]^2."""
    all_pts = [pt for s in strokes for pt in s]
    if not all_pts:
        return []
    min_x = min(p[0] for p in all_pts)
    max_x = max(p[0] for p in all_pts)
    min_y = min(p[1] for p in all_pts)
    max_y = max(p[1] for p in all_pts)
    width = max_x - min_x
    height = max_y - min_y
    scale = max(width, height, _EPS)
    offset_x = (1.0 - width / scale) / 2.0
    offset_y = (1.0 - height / scale) / 2.0
    return [
        [((p[0] - min_x) / scale + offset_x, (p[1] - min_y) / scale + offset_y) for p in s]
        for s in strokes
    ]


def discrete_frechet_distance(p: Sequence[Point], q: Sequence[Point]) -> float:
    """Iterative dynamic-programming discrete Fréchet distance between two polylines."""
    if not p or not q:
        raise ValueError("polylines must be non-empty")
    m, n = len(p), len(q)
    dp = [[0.0] * n for _ in range(m)]
    dp[0][0] = math.hypot(p[0][0] - q[0][0], p[0][1] - q[0][1])
    for i in range(1, m):
        d = math.hypot(p[i][0] - q[0][0], p[i][1] - q[0][1])
        dp[i][0] = max(dp[i - 1][0], d)
    for j in range(1, n):
        d = math.hypot(p[0][0] - q[j][0], p[0][1] - q[j][1])
        dp[0][j] = max(dp[0][j - 1], d)
    for i in range(1, m):
        pi = p[i]
        row = dp[i]
        prev = dp[i - 1]
        for j in range(1, n):
            d = math.hypot(pi[0] - q[j][0], pi[1] - q[j][1])
            row[j] = max(min(prev[j], prev[j - 1], row[j - 1]), d)
    return dp[m - 1][n - 1]


def direction_cosine(p: Sequence[Point], q: Sequence[Point]) -> float:
    """Cosine similarity of start-to-end displacement vectors for two strokes."""
    vx1, vy1 = p[-1][0] - p[0][0], p[-1][1] - p[0][1]
    vx2, vy2 = q[-1][0] - q[0][0], q[-1][1] - q[0][1]
    len1 = math.hypot(vx1, vy1)
    len2 = math.hypot(vx2, vy2)
    if len1 <= _EPS and len2 <= _EPS:
        return 1.0
    if len1 <= _EPS or len2 <= _EPS:
        return 0.0
    cos_val = (vx1 * vx2 + vy1 * vy2) / (len1 * len2)
    return max(-1.0, min(1.0, cos_val))


def evaluate_handwriting(
    user_strokes: Sequence[StrokeInput],
    reference_strokes: Sequence[StrokeInput],
    *,
    distance_threshold: float = 0.28,
    direction_min_cos: float = 0.35,
    sample_points: int = 24,
) -> StrokeEvaluation:
    """Evaluate a learner's drawn strokes against a reference glyph deterministically."""
    ref_parsed = [parse_stroke(s) for s in reference_strokes]
    if not ref_parsed:
        raise ValueError("reference_strokes must be non-empty")

    user_parsed = [parse_stroke(s) for s in user_strokes]
    expected_count = len(ref_parsed)
    actual_count = len(user_parsed)

    if actual_count == 0:
        return StrokeEvaluation(
            correct=False,
            score=0.0,
            expected_count=expected_count,
            actual_count=0,
            error_tags=["empty_drawing"],
            feedback="Draw the character before submitting.",
        )

    if actual_count != expected_count:
        ratio = min(actual_count, expected_count) / max(actual_count, expected_count)
        return StrokeEvaluation(
            correct=False,
            score=round(max(0.0, min(60.0, ratio * 60.0)), 1),
            expected_count=expected_count,
            actual_count=actual_count,
            error_tags=["stroke_count"],
            feedback=f"Expected {expected_count} strokes, got {actual_count}.",
        )

    norm_user = normalize_strokes([resample_polyline(s, sample_points) for s in user_parsed])
    norm_ref = normalize_strokes([resample_polyline(s, sample_points) for s in ref_parsed])

    results: List[StrokeResult] = []
    stroke_scores: List[float] = []
    for i in range(expected_count):
        u_s, r_s = norm_user[i], norm_ref[i]
        dist = discrete_frechet_distance(u_s, r_s)
        cos = direction_cosine(u_s, r_s)
        d_rev = discrete_frechet_distance(list(reversed(u_s)), r_s)
        is_rev = (cos < direction_min_cos) and (d_rev < dist * 0.85 or d_rev <= distance_threshold)
        passed = (dist <= distance_threshold) and (cos >= direction_min_cos)
        results.append(
            StrokeResult(
                index=i,
                frechet_distance=round(dist, 4),
                direction_cos=round(cos, 4),
                passed=passed,
                reversed=is_rev,
            )
        )
        dist_score = max(0.0, 1.0 - dist / (distance_threshold * 2.5))
        dir_score = max(0.0, (cos + 1.0) / 2.0)
        stroke_scores.append(100.0 * (0.75 * dist_score + 0.25 * dir_score))

    avg_score = round(sum(stroke_scores) / len(stroke_scores), 1)
    if all(r.passed for r in results):
        return StrokeEvaluation(
            correct=True,
            score=avg_score,
            expected_count=expected_count,
            actual_count=actual_count,
            stroke_results=results,
            error_tags=[],
            feedback="Clean stroke order and shape.",
        )

    # Check whether a greedy out-of-order bijection matches every stroke.
    used_ref: set[int] = set()
    swapped: List[Tuple[int, int]] = []
    all_matched = True
    for u_idx in range(expected_count):
        best_r_idx = None
        best_dist = float("inf")
        for r_idx in range(expected_count):
            if r_idx in used_ref:
                continue
            d = discrete_frechet_distance(norm_user[u_idx], norm_ref[r_idx])
            c = direction_cosine(norm_user[u_idx], norm_ref[r_idx])
            if d <= distance_threshold and c >= direction_min_cos and d < best_dist:
                best_dist = d
                best_r_idx = r_idx
        if best_r_idx is None:
            all_matched = False
            break
        used_ref.add(best_r_idx)
        if best_r_idx != u_idx:
            swapped.append((u_idx, best_r_idx))

    if all_matched and swapped:
        capped_score = round(min(avg_score, 79.0), 1)
        return StrokeEvaluation(
            correct=False,
            score=capped_score,
            expected_count=expected_count,
            actual_count=actual_count,
            stroke_results=results,
            error_tags=["stroke_order"],
            swapped_indices=swapped,
            feedback="All stroke shapes match, but the stroke order is swapped.",
        )

    tags: List[str] = []
    for r in results:
        if not r.passed:
            if r.reversed and "reversed_stroke" not in tags:
                tags.append("reversed_stroke")
            elif not r.reversed and "stroke_shape" not in tags:
                tags.append("stroke_shape")

    if "reversed_stroke" in tags and "stroke_shape" not in tags:
        feedback = "Check stroke direction on the highlighted stroke(s)."
    elif "reversed_stroke" in tags:
        feedback = "Check both stroke direction and shape."
    else:
        feedback = "Adjust the shape or placement of the highlighted stroke(s)."

    return StrokeEvaluation(
        correct=False,
        score=avg_score,
        expected_count=expected_count,
        actual_count=actual_count,
        stroke_results=results,
        error_tags=tags,
        feedback=feedback,
    )
