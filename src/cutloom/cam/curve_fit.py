"""Overshoot-guarded Schneider cubic Bezier fitting and exact circle detection."""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

_KAPPA = 4.0 * (math.sqrt(2.0) - 1.0) / 3.0
_MAX_FIT_DEPTH = 12


def _default_fmt(val: float) -> str:
    return f"{0.0 if abs(val) < 1e-9 else val:.4f}"


def _normalize_ring(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for x, y in coords:
        fx, fy = float(x), float(y)
        if not pts or math.hypot(fx - pts[-1][0], fy - pts[-1][1]) > 1e-9:
            pts.append((fx, fy))
    if len(pts) > 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-9:
        pts.pop()
    return pts


def detect_circle(
    pts: list[tuple[float, float]],
    *,
    tol_mm: float = 0.05,
) -> tuple[float, float, float] | None:
    """Return ``(cx, cy, radius)`` if a closed polygon ring is a circle within ``tol_mm``."""
    n = len(pts)
    if n < 12:
        return None
    arr = np.asarray(pts, dtype=np.float64)
    x = arr[:, 0]
    y = arr[:, 1]
    xm, ym = float(np.mean(x)), float(np.mean(y))
    u = x - xm
    v = y - ym
    a_mat = np.column_stack([2.0 * u, 2.0 * v, np.ones(n, dtype=np.float64)])
    b_vec = u * u + v * v
    try:
        sol, _, _, _ = np.linalg.lstsq(a_mat, b_vec, rcond=None)
    except np.linalg.LinAlgError:
        return None
    uc, vc, c0 = float(sol[0]), float(sol[1]), float(sol[2])
    r2 = uc * uc + vc * vc + c0
    if r2 <= 1e-9:
        return None
    r = math.sqrt(r2)
    cx = xm + uc
    cy = ym + vc
    if r <= tol_mm * 2.0:
        return None

    radii = np.hypot(x - cx, y - cy)
    if float(np.max(np.abs(radii - r))) > tol_mm:
        return None

    next_arr = np.roll(arr, -1, axis=0)
    mids = 0.5 * (arr + next_arr)
    mid_r = np.hypot(mids[:, 0] - cx, mids[:, 1] - cy)
    if float(np.max(np.abs(mid_r - r))) > tol_mm:
        return None

    angles = np.arctan2(y - cy, x - cx)
    diffs = np.diff(np.append(angles, angles[0]))
    diffs = (diffs + math.pi) % (2.0 * math.pi) - math.pi
    total_sweep = abs(float(np.sum(diffs)))
    if abs(total_sweep - 2.0 * math.pi) > 0.25:
        return None
    return (cx, cy, r)


def _circle_beziers(
    cx: float,
    cy: float,
    r: float,
) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    k = _KAPPA * r
    return [
        (
            np.array([cx + r, cy]),
            np.array([cx + r, cy + k]),
            np.array([cx + k, cy + r]),
            np.array([cx, cy + r]),
        ),
        (
            np.array([cx, cy + r]),
            np.array([cx - k, cy + r]),
            np.array([cx - r, cy + k]),
            np.array([cx - r, cy]),
        ),
        (
            np.array([cx - r, cy]),
            np.array([cx - r, cy - k]),
            np.array([cx - k, cy - r]),
            np.array([cx, cy - r]),
        ),
        (
            np.array([cx, cy - r]),
            np.array([cx + k, cy - r]),
            np.array([cx + r, cy - k]),
            np.array([cx + r, cy]),
        ),
    ]


def _unit(vec: np.ndarray) -> np.ndarray:
    norm = float(np.hypot(vec[0], vec[1]))
    if norm <= 1e-12:
        return np.array([1.0, 0.0], dtype=np.float64)
    return vec / norm


def _bezier_eval(
    ctrl: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    u: np.ndarray,
) -> np.ndarray:
    mu = 1.0 - u
    b0 = (mu**3)[:, None]
    b1 = (3.0 * u * mu * mu)[:, None]
    b2 = (3.0 * u * u * mu)[:, None]
    b3 = (u**3)[:, None]
    return b0 * ctrl[0] + b1 * ctrl[1] + b2 * ctrl[2] + b3 * ctrl[3]


def _chord_params(pts: np.ndarray) -> np.ndarray:
    diffs = np.diff(pts, axis=0)
    lens = np.hypot(diffs[:, 0], diffs[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(lens)])
    total = float(cum[-1])
    if total <= 1e-12:
        return np.linspace(0.0, 1.0, len(pts), dtype=np.float64)
    return cum / total


def _generate_bezier(
    pts: np.ndarray,
    u: np.ndarray,
    t1: np.ndarray,
    t2: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    p0 = pts[0]
    p3 = pts[-1]
    mu = 1.0 - u
    a1 = (3.0 * u * mu * mu)[:, None] * t1[None, :]
    a2 = (3.0 * u * u * mu)[:, None] * t2[None, :]
    c00 = float(np.sum(a1 * a1))
    c01 = float(np.sum(a1 * a2))
    c11 = float(np.sum(a2 * a2))
    base = (
        (mu**3 + 3.0 * u * mu * mu)[:, None] * p0[None, :]
        + (u**3 + 3.0 * u * u * mu)[:, None] * p3[None, :]
    )
    rhs = pts - base
    x0 = float(np.sum(a1 * rhs))
    x1 = float(np.sum(a2 * rhs))
    det = c00 * c11 - c01 * c01
    if abs(det) <= 1e-12:
        return None
    alpha_l = (c11 * x0 - c01 * x1) / det
    alpha_r = (c00 * x1 - c01 * x0) / det
    seg_len = float(np.hypot(p3[0] - p0[0], p3[1] - p0[1]))
    if seg_len <= 1e-9 or alpha_l <= 1e-6 * seg_len or alpha_r <= 1e-6 * seg_len:
        return None
    if alpha_l > 0.75 * seg_len or alpha_r > 0.75 * seg_len:
        return None
    return (p0, p0 + t1 * alpha_l, p3 + t2 * alpha_r, p3)


def _point_to_polyline_dists(samples: np.ndarray, poly: np.ndarray) -> np.ndarray:
    a = poly[:-1]
    b = poly[1:]
    ab = b - a
    ab2 = ab[:, 0] * ab[:, 0] + ab[:, 1] * ab[:, 1]
    safe_ab2 = np.where(ab2 > 1e-18, ab2, 1.0)
    # Vectorized distances (M samples, K segments).
    ap = samples[:, None, :] - a[None, :, :]
    t = (ap[:, :, 0] * ab[None, :, 0] + ap[:, :, 1] * ab[None, :, 1]) / safe_ab2[None, :]
    t = np.where(ab2[None, :] > 1e-18, np.clip(t, 0.0, 1.0), 0.0)
    proj = a[None, :, :] + t[:, :, None] * ab[None, :, :]
    diff = samples[:, None, :] - proj
    d2 = diff[:, :, 0] * diff[:, :, 0] + diff[:, :, 1] * diff[:, :, 1]
    return np.sqrt(np.min(d2, axis=1))


def _is_valid_bezier(
    pts: np.ndarray,
    ctrl: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
    tol_mm: float,
) -> bool:
    if ctrl is None:
        return False
    p0, p1, p2, p3 = ctrl
    chord_vec = p3 - p0
    chord = float(np.hypot(chord_vec[0], chord_vec[1]))
    if chord <= 1e-9:
        return False
    h1 = p1 - p0
    h2 = p2 - p3
    if float(np.hypot(h1[0], h1[1])) > 0.75 * chord:
        return False
    if float(np.hypot(h2[0], h2[1])) > 0.75 * chord:
        return False
    # Forbid backward-pointing handles that create loops/spikes.
    if float(h1[0] * chord_vec[0] + h1[1] * chord_vec[1]) < -1e-6 * chord * chord:
        return False
    if float(h2[0] * (-chord_vec[0]) + h2[1] * (-chord_vec[1])) < -1e-6 * chord * chord:
        return False

    # Keep control handles within local span envelope.
    pad = max(tol_mm * 2.0, 0.25 * chord)
    min_x, min_y = float(np.min(pts[:, 0])) - pad, float(np.min(pts[:, 1])) - pad
    max_x, max_y = float(np.max(pts[:, 0])) + pad, float(np.max(pts[:, 1])) + pad
    for cp in (p1, p2):
        if not (min_x <= float(cp[0]) <= max_x and min_y <= float(cp[1]) <= max_y):
            return False

    # Verify dense sampled points on the cubic stay close to the actual polyline.
    u_dense = np.linspace(0.05, 0.95, 17, dtype=np.float64)
    samples = _bezier_eval(ctrl, u_dense)
    max_dist = float(np.max(_point_to_polyline_dists(samples, pts)))
    return max_dist <= max(tol_mm * 1.25, tol_mm + 0.01)


def _polyline_fallback(
    pts: np.ndarray,
) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]]:
    return [(pts[i], pts[i], pts[i + 1], None) for i in range(len(pts) - 1)]


def _compute_max_error(
    pts: np.ndarray,
    ctrl: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    u: np.ndarray,
) -> tuple[float, int]:
    diff = _bezier_eval(ctrl, u) - pts
    dists2 = diff[:, 0] * diff[:, 0] + diff[:, 1] * diff[:, 1]
    if len(dists2) <= 2:
        return (0.0, 1)
    inner = dists2[1:-1]
    idx = int(np.argmax(inner)) + 1
    return (float(dists2[idx]), idx)


def _reparameterize(
    pts: np.ndarray,
    ctrl: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    u: np.ndarray,
) -> np.ndarray:
    p0, p1, p2, p3 = ctrl
    q = _bezier_eval(ctrl, u)
    mu = 1.0 - u
    q1 = (
        (3.0 * mu * mu)[:, None] * (p1 - p0)[None, :]
        + (6.0 * mu * u)[:, None] * (p2 - p1)[None, :]
        + (3.0 * u * u)[:, None] * (p3 - p2)[None, :]
    )
    q2 = (
        (6.0 * mu)[:, None] * (p2 - 2.0 * p1 + p0)[None, :]
        + (6.0 * u)[:, None] * (p3 - 2.0 * p2 + p1)[None, :]
    )
    diff = q - pts
    num = diff[:, 0] * q1[:, 0] + diff[:, 1] * q1[:, 1]
    den = q1[:, 0] * q1[:, 0] + q1[:, 1] * q1[:, 1] + diff[:, 0] * q2[:, 0] + diff[:, 1] * q2[:, 1]
    out = u.copy()
    safe = np.abs(den) > 1e-12
    out[safe] = np.clip(u[safe] - num[safe] / den[safe], 0.0, 1.0)
    out[0] = 0.0
    out[-1] = 1.0
    return out


def _max_chord_deviation(pts: np.ndarray) -> float:
    if len(pts) <= 2:
        return 0.0
    p0, p1 = pts[0], pts[-1]
    chord = p1 - p0
    clen = float(np.hypot(chord[0], chord[1]))
    if clen <= 1e-12:
        return float(np.max(np.hypot(pts[:, 0] - p0[0], pts[:, 1] - p0[1])))
    rel = pts[1:-1] - p0
    cross = np.abs(rel[:, 0] * chord[1] - rel[:, 1] * chord[0]) / clen
    return float(np.max(cross))


def _fit_cubic(
    pts: np.ndarray,
    t1: np.ndarray,
    t2: np.ndarray,
    tol_mm: float,
    depth: int = 0,
) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]]:
    """Fit span of points. A tuple with 4th elem ``None`` represents a straight line segment."""
    if len(pts) <= 2:
        return [(pts[0], pts[0], pts[-1], None)]

    if _max_chord_deviation(pts) <= tol_mm * 0.9:
        return [(pts[0], pts[0], pts[-1], None)]

    # Very sparse spans (3 pts) cannot reliably constrain a cubic without overshoot risk.
    if len(pts) == 3:
        return _polyline_fallback(pts)

    err2 = tol_mm * tol_mm
    iter_err2 = err2 * 16.0
    u = _chord_params(pts)
    ctrl = _generate_bezier(pts, u, t1, t2)
    split_idx = len(pts) // 2

    if ctrl is not None:
        max_err2, split_idx = _compute_max_error(pts, ctrl, u)
        if max_err2 <= err2 and _is_valid_bezier(pts, ctrl, tol_mm):
            return [ctrl]

        if max_err2 < iter_err2:
            for _ in range(4):
                u_prime = _reparameterize(pts, ctrl, u)
                cand = _generate_bezier(pts, u_prime, t1, t2)
                if cand is None:
                    break
                cand_err2, cand_split = _compute_max_error(pts, cand, u_prime)
                if cand_err2 <= err2 and _is_valid_bezier(pts, cand, tol_mm):
                    return [cand]
                ctrl = cand
                u = u_prime
                split_idx = cand_split

    if depth >= _MAX_FIT_DEPTH:
        return _polyline_fallback(pts)

    split_idx = max(1, min(len(pts) - 2, split_idx))
    center_tan = _unit(pts[split_idx - 1] - pts[split_idx + 1])
    left = _fit_cubic(pts[: split_idx + 1], t1, center_tan, tol_mm, depth + 1)
    right = _fit_cubic(pts[split_idx:], -center_tan, t2, tol_mm, depth + 1)
    return left + right


def _chord_neighbor(pts: np.ndarray, idx: int, step: int, min_dist: float) -> np.ndarray:
    """Walk backward/forward from ``idx`` until accumulated distance >= ``min_dist``."""
    n = len(pts)
    origin = pts[idx]
    curr = idx
    best = pts[(idx + step) % n]
    for _ in range(min(n - 1, 16)):
        nxt = (curr + step) % n
        vec = pts[nxt] - origin
        best = pts[nxt]
        if float(np.hypot(vec[0], vec[1])) >= min_dist:
            return best
        curr = nxt
    return best


def _detect_corners(
    pts: np.ndarray,
    corner_angle_deg: float = 35.0,
    tol_mm: float = 0.05,
) -> list[int]:
    n = len(pts)
    if n <= 3:
        return list(range(n))
    cos_sharp = math.cos(math.radians(corner_angle_deg))
    cos_edge_break = math.cos(math.radians(18.0))
    long_edge = max(12.0 * tol_mm, 2.5)
    window_dist = max(8.0 * tol_mm, 0.5)
    corners: list[int] = []
    for i in range(n):
        v_in = pts[i] - pts[(i - 1) % n]
        v_out = pts[(i + 1) % n] - pts[i]
        len_in = float(np.hypot(v_in[0], v_in[1]))
        len_out = float(np.hypot(v_out[0], v_out[1]))
        if len_in <= 1e-9 or len_out <= 1e-9:
            continue
        dot_adj = float((v_in[0] * v_out[0] + v_in[1] * v_out[1]) / (len_in * len_out))

        # Ignore 1px raster-staircase micro-jags when both adjacent edges are tiny.
        if len_in < window_dist and len_out < window_dist:
            p_prev = _chord_neighbor(pts, i, -1, window_dist)
            p_next = _chord_neighbor(pts, i, 1, window_dist)
            w_in = pts[i] - p_prev
            w_out = p_next - pts[i]
            wl_in = float(np.hypot(w_in[0], w_in[1]))
            wl_out = float(np.hypot(w_out[0], w_out[1]))
            if wl_in > 1e-9 and wl_out > 1e-9:
                dot_win = float((w_in[0] * w_out[0] + w_in[1] * w_out[1]) / (wl_in * wl_out))
                if dot_win < cos_sharp:
                    # Only mark the local turning-angle peak so corners stay single vertices.
                    if not corners or (i - corners[-1]) > 2:
                        corners.append(i)
            continue

        if dot_adj < cos_sharp:
            corners.append(i)
        elif (
            (len_in > long_edge or len_out > long_edge)
            and max(len_in, len_out) > 1.8 * min(len_in, len_out)
            and dot_adj < cos_edge_break
        ):
            # Break cleanly where a long straight edge transitions into a curve arc.
            corners.append(i)
    return corners


def _fit_ring_segments(
    pts: list[tuple[float, float]],
    *,
    tol_mm: float = 0.05,
    corner_angle_deg: float = 35.0,
) -> tuple[
    bool,
    tuple[float, float, float] | None,
    list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]],
]:
    circle = detect_circle(pts, tol_mm=tol_mm)
    if circle is not None:
        cx, cy, r = circle
        return (True, circle, [(b[0], b[1], b[2], b[3]) for b in _circle_beziers(cx, cy, r)])

    arr = np.asarray(pts, dtype=np.float64)
    n = len(arr)
    corners = _detect_corners(arr, corner_angle_deg=corner_angle_deg, tol_mm=tol_mm)

    if len(corners) == 0:
        mid = max(1, n // 2)
        spans = [arr[: mid + 1], np.vstack([arr[mid:], arr[0:1]])]
    elif len(corners) == 1:
        rolled = np.roll(arr, -corners[0], axis=0)
        mid = max(1, n // 2)
        spans = [rolled[: mid + 1], np.vstack([rolled[mid:], rolled[0:1]])]
    else:
        spans = []
        for idx, start_i in enumerate(corners):
            end_i = corners[(idx + 1) % len(corners)]
            span = (
                arr[start_i : end_i + 1]
                if end_i > start_i
                else np.vstack([arr[start_i:], arr[: end_i + 1]])
            )
            if len(span) >= 2:
                spans.append(span)

    segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]] = []
    for span in spans:
        if len(span) == 2:
            segments.append((span[0], span[0], span[1], None))
            continue
        if _max_chord_deviation(span) <= tol_mm * 0.9:
            segments.append((span[0], span[0], span[-1], None))
            continue
        t1 = _unit(span[1] - span[0])
        t2 = _unit(span[-2] - span[-1])
        segments.extend(_fit_cubic(span, t1, t2, tol_mm=tol_mm))
    return (False, None, segments)


def fit_ring_to_svg_path(
    coords: list[tuple[float, float]],
    *,
    tol_mm: float = 0.05,
    fmt_fn: Callable[[float], str] | None = None,
) -> tuple[str, int]:
    """Fit a closed polygon ring to compact SVG path commands (lines + cubic Beziers).

    Returns ``(path_d, segment_count)``.
    """
    fmt = fmt_fn or _default_fmt
    pts = _normalize_ring(coords)
    if len(pts) < 3:
        return ("", 0)

    _is_circle, _circle, segs = _fit_ring_segments(pts, tol_mm=tol_mm)
    if not segs:
        return ("", 0)

    start = segs[0][0]
    parts = [f"M {fmt(float(start[0]))} {fmt(float(start[1]))}"]
    for _p0, p1, p2, p3 in segs:
        if p3 is None:
            parts.append(f"L {fmt(float(p2[0]))} {fmt(float(p2[1]))}")
        else:
            parts.append(
                f"C {fmt(float(p1[0]))} {fmt(float(p1[1]))} "
                f"{fmt(float(p2[0]))} {fmt(float(p2[1]))} "
                f"{fmt(float(p3[0]))} {fmt(float(p3[1]))}"
            )
    parts.append("Z")
    return (" ".join(parts), len(segs))


def fit_ring_to_dxf_primitives(
    coords: list[tuple[float, float]],
    height_mm: float,
    *,
    tol_mm: float = 0.05,
) -> tuple[str, Any, int]:
    """Fit a closed polygon ring for DXF export.

    Returns ``(kind, payload, node_count)`` where ``kind`` is:
    - ``"circle"``: payload ``(cx, cy_dxf, r)``
    - ``"spline"``: payload ``(control_points_dxf, knots)`` for a degree-3 piecewise Bezier B-spline
    - ``"polyline"``: payload ``list[(x, y_dxf)]`` for straight-sided rings
    """
    pts = _normalize_ring(coords)
    if len(pts) < 3:
        return ("empty", None, 0)

    is_circle, circle, segs = _fit_ring_segments(pts, tol_mm=tol_mm)
    if is_circle and circle is not None:
        cx, cy, r = circle
        return ("circle", (float(cx), float(height_mm - cy), float(r)), 1)

    if not segs:
        return ("empty", None, 0)

    if all(seg[3] is None for seg in segs):
        poly_pts = [(float(seg[0][0]), float(height_mm - seg[0][1])) for seg in segs]
        return ("polyline", poly_pts, len(poly_pts))

    def flip(p: np.ndarray) -> tuple[float, float]:
        return (float(p[0]), float(height_mm - p[1]))

    ctrl_pts: list[tuple[float, float]] = [flip(segs[0][0])]
    knots: list[float] = [0.0, 0.0, 0.0, 0.0]
    n_segs = len(segs)
    for i, (p0, p1, p2, p3) in enumerate(segs):
        if p3 is None:
            c1 = p0 + (p2 - p0) / 3.0
            c2 = p0 + (p2 - p0) * (2.0 / 3.0)
            ctrl_pts.extend([flip(c1), flip(c2), flip(p2)])
        else:
            ctrl_pts.extend([flip(p1), flip(p2), flip(p3)])
        if i < n_segs - 1:
            t = float(i + 1)
            knots.extend([t, t, t])
    end_t = float(n_segs)
    knots.extend([end_t, end_t, end_t, end_t])
    return ("spline", (ctrl_pts, knots), n_segs)


def count_svg_path_nodes(d: str) -> int:
    """Count curve/line drawing commands in an SVG path ``d`` string."""
    return sum(1 for ch in d if ch in "LlCcQqSsTtAaHhVv")
