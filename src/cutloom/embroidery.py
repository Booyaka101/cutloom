"""Embroidery digitizer: auto-satin columns, tatami fill, underlay, pull comp, lock stitches, and multi-format export."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

import numpy as np
import pyembroidery
from scipy.ndimage import distance_transform_edt
from shapely.affinity import rotate as shp_rotate
from shapely.geometry import GeometryCollection, LineString, MultiLineString, Point, Polygon
from skimage.draw import polygon as draw_polygon
from skimage.morphology import skeletonize

from cutloom.cam.cutprep import CutLayer, CutPrepResult, prepare_cut
from cutloom.cam.palettes import snap_color_to_palette
from cutloom.inference.classic_trace import _trace_skeleton_chains

# pyembroidery uses 0.1 mm internal units; hardware limits jump/stitch steps <= 12.1 mm.
UNITS_PER_MM = 10.0
HARD_MAX_STEP_MM = 11.5
_MIN_UNDERLAY_AREA_MM2 = 2.0
_SATIN_RASTER_PX_MM = 0.2
_SATIN_MIN_AUTO_WIDTH_MM = 1.0
_SATIN_CONTOUR_UNDERLAY_MIN_MM = 3.0
_SATIN_SHORT_STITCH_RATIO = 0.35

EMBROIDERY_FORMATS: tuple[str, ...] = ("pes", "dst", "jef", "vp3", "exp", "xxx")
_EMBROIDERY_WRITERS: dict[str, Callable[[pyembroidery.EmbPattern, str], None]] = {
    "pes": pyembroidery.write_pes,
    "dst": pyembroidery.write_dst,
    "jef": pyembroidery.write_jef,
    "vp3": pyembroidery.write_vp3,
    "exp": pyembroidery.write_exp,
    "xxx": pyembroidery.write_xxx,
}
_VALID_STITCH_MODES = frozenset({"auto", "tatami", "satin"})
_VALID_LAYER_STITCH_MODES = _VALID_STITCH_MODES | frozenset({"run", "bean"})

EMBROIDERY_DEFAULTS: dict[str, Any] = {
    "row_spacing_mm": 0.4,
    "stitch_length_mm": 3.5,
    "fill_angle_deg": 45.0,
    "trim_jump_mm": 2.0,
    "include_perimeter": True,
    "underlay": True,
    "pull_comp_mm": 0.0,
    "lock_stitches": True,
    "score_stitch_type": "run",
    "stitch_mode": "auto",
    "satin_max_width_mm": 6.5,
    "satin_split_mm": 7.0,
}

FABRIC_PRESET_LABELS: dict[str, str] = {
    "light_cotton": "Light Cotton",
    "patch_twill": "Patch Twill",
    "stretchy_knit": "Stretchy Knit",
    "cap": "Cap",
}

FABRIC_PRESETS: dict[str, dict[str, Any]] = {
    "light_cotton": {
        "row_spacing_mm": 0.42,
        "pull_comp_mm": 0.15,
        "underlay": True,
        "satin_max_width_mm": 6.5,
        "satin_split_mm": 7.0,
    },
    "patch_twill": {
        "row_spacing_mm": 0.38,
        "pull_comp_mm": 0.22,
        "underlay": True,
        "satin_max_width_mm": 7.0,
        "satin_split_mm": 7.5,
    },
    "stretchy_knit": {
        "row_spacing_mm": 0.42,
        "pull_comp_mm": 0.35,
        "underlay": True,
        "satin_max_width_mm": 6.0,
        "satin_split_mm": 6.5,
    },
    "cap": {
        "row_spacing_mm": 0.40,
        "pull_comp_mm": 0.25,
        "underlay": True,
        "satin_max_width_mm": 6.5,
        "satin_split_mm": 7.0,
    },
}


def list_fabric_presets() -> dict[str, dict[str, Any]]:
    """Return fabric stabilization presets with display labels for API/UI clients."""
    return {
        key: {"label": FABRIC_PRESET_LABELS[key], **params}
        for key, params in FABRIC_PRESETS.items()
    }


def resolve_embroidery_preset(
    preset_name: str | None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve EMBROIDERY_DEFAULTS merged with a named fabric preset and explicit overrides."""
    resolved = dict(EMBROIDERY_DEFAULTS)
    if preset_name is not None:
        key = str(preset_name).strip().lower()
        if key and key != "none":
            if key not in FABRIC_PRESETS:
                expected = ", ".join(FABRIC_PRESETS)
                raise ValueError(
                    f"Unknown fabric_preset '{preset_name}'. Expected one of: {expected}."
                )
            resolved.update(FABRIC_PRESETS[key])
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                resolved[k] = v
    return resolved


def normalize_layer_stitch_modes(
    layer_stitch_modes: Mapping[str, str] | None,
) -> dict[str, str]:
    """Validate and normalize per-layer stitch mode overrides."""
    if not layer_stitch_modes:
        return {}
    normalized: dict[str, str] = {}
    for raw_id, raw_mode in layer_stitch_modes.items():
        lid = str(raw_id).strip()
        if not lid:
            raise ValueError("layer_stitch_modes keys must be non-empty layer IDs.")
        mode = str(raw_mode).strip().lower()
        if mode not in _VALID_LAYER_STITCH_MODES:
            raise ValueError(
                f"Invalid stitch mode '{raw_mode}' for layer '{lid}'. "
                "Expected one of: auto, tatami, satin, run, bean."
            )
        normalized[lid] = mode
    return normalized


@dataclass(frozen=True)
class StitchBlockPreview:
    """Stitch path data in mm coordinates for UI Canvas simulation."""

    layer_id: str
    color_hex: str
    thread_code: str
    thread_name: str
    stitch_count: int
    points: tuple[tuple[float, float, str, str], ...]
    stitch_mode: str = "tatami"


@dataclass(frozen=True)
class EmbroideryStats:
    """Summary metrics for digitized embroidery output."""

    stitch_count: int
    color_blocks: int
    trim_count: int
    jump_count: int
    max_step_mm: float
    width_mm: float
    height_mm: float
    estimated_minutes: float
    underlay_stitches: int = 0
    satin_stitches: int = 0
    travel_distance_mm: float = 0.0

    @property
    def total_stitches(self) -> int:
        return self.stitch_count

    @property
    def trims(self) -> int:
        return self.trim_count

    @property
    def est_minutes(self) -> float:
        return self.estimated_minutes


@dataclass(frozen=True)
class EmbroideryResult:
    """Digitized pyembroidery pattern, summary stats, and preview stitch blocks."""

    pattern: pyembroidery.EmbPattern
    stats: EmbroideryStats
    blocks: tuple[StitchBlockPreview, ...]


def _hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    h = color_hex.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _rotate_point(
    x: float,
    y: float,
    angle_deg: float,
    origin: tuple[float, float],
) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    ox, oy = origin
    dx, dy = x - ox, y - oy
    return (ox + dx * ca - dy * sa, oy + dx * sa + dy * ca)


def _subdivide_segment(
    p0: tuple[float, float],
    p1: tuple[float, float],
    step_mm: float,
    phase_offset_mm: float = 0.0,
) -> list[tuple[float, float]]:
    """Sample intermediate points from p0 (exclusive) to p1 (inclusive) with max step_mm."""
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 1e-4:
        return []
    if dist <= step_mm:
        return [p1]

    pts: list[tuple[float, float]] = []
    s = max(0.3, min(step_mm, HARD_MAX_STEP_MM))
    first = phase_offset_mm % s
    if first < 0.35:
        first += s
    cur = first
    while cur < dist - 0.35:
        t = cur / dist
        pts.append((p0[0] + dx * t, p0[1] + dy * t))
        cur += s
    pts.append(p1)
    return pts


def _extract_scan_segments(
    geom: Any,
    y: float,
    x_min: float,
    x_max: float,
) -> list[tuple[float, float]]:
    scan = LineString([(x_min - 2.0, y), (x_max + 2.0, y)])
    hit = geom.intersection(scan)
    if hit.is_empty:
        return []
    segs: list[tuple[float, float]] = []

    def _collect(g: Any) -> None:
        if isinstance(g, LineString):
            coords = list(g.coords)
            if len(coords) >= 2:
                xs = [c[0] for c in coords]
                x0, x1 = min(xs), max(xs)
                if x1 - x0 >= 0.25:
                    segs.append((x0, x1))
        elif isinstance(g, (MultiLineString, GeometryCollection)):
            for sub in g.geoms:
                _collect(sub)

    _collect(hit)
    segs.sort(key=lambda s: s[0])
    return segs


def _build_scanline_chains(
    rot_poly: Polygon,
    minx: float,
    miny: float,
    maxx: float,
    maxy: float,
    row_spacing_mm: float,
    stitch_length_mm: float,
) -> list[list[tuple[int, float, float, float]]]:
    """Decompose horizontal scanline intervals into vertically connected monotone chains."""
    chains: list[list[tuple[int, float, float, float]]] = []
    active: list[list[tuple[int, float, float, float]]] = []

    row_idx = 0
    y = miny + 0.5 * row_spacing_mm
    overlap_tol = stitch_length_mm * 0.5
    while y <= maxy - 0.1 * row_spacing_mm:
        segs = _extract_scan_segments(rot_poly, y, minx, maxx)
        used_active: set[int] = set()
        next_active: list[list[tuple[int, float, float, float]]] = []

        for x0, x1 in segs:
            best_idx = -1
            best_overlap = -1.0
            for a_idx, chain in enumerate(active):
                if a_idx in used_active:
                    continue
                _, py, px0, px1 = chain[-1]
                if abs(y - py) > row_spacing_mm * 1.6:
                    continue
                ov = min(px1, x1) - max(px0, x0)
                if ov >= -overlap_tol and ov > best_overlap:
                    best_overlap = ov
                    best_idx = a_idx

            if best_idx >= 0:
                used_active.add(best_idx)
                chain = active[best_idx]
                chain.append((row_idx, y, x0, x1))
                next_active.append(chain)
            else:
                next_active.append([(row_idx, y, x0, x1)])

        for a_idx, chain in enumerate(active):
            if a_idx not in used_active:
                chains.append(chain)
        active = next_active
        row_idx += 1
        y += row_spacing_mm

    chains.extend(active)
    return chains


def _emit_lock_tie(
    cmds: list[tuple[float, float, str, str]],
    anchor: tuple[float, float],
    direction: tuple[float, float],
) -> None:
    """Emit 3 short micro tie-in/tie-off stitches (~0.35 mm) around a trim."""
    dx, dy = direction
    norm = math.hypot(dx, dy)
    if norm <= 1e-6:
        ux, uy = 1.0, 0.0
    else:
        ux, uy = dx / norm, dy / norm
    step = 0.35
    p1 = (anchor[0] + ux * step, anchor[1] + uy * step)
    cmds.append((p1[0], p1[1], "STITCH", "lock"))
    cmds.append((anchor[0], anchor[1], "STITCH", "lock"))
    cmds.append((p1[0], p1[1], "STITCH", "lock"))


def _route_chains_nearest(
    chains: list[list[tuple[int, float, float, float]]],
    start_pos_rot: tuple[float, float] | None,
) -> list[tuple[list[tuple[int, float, float, float]], bool]]:
    """Order chains greedily by closest entry across BOTH ends (top/bottom, left/right)."""
    remaining = list(chains)
    ordered: list[tuple[list[tuple[int, float, float, float]], bool]] = []
    cur = start_pos_rot

    while remaining:
        if cur is None:
            ordered.append((remaining.pop(0), False))
            _, ey, ex0, ex1 = ordered[-1][0][-1]
            cur = (ex1, ey)
            continue

        best_i = 0
        best_rev = False
        best_d = float("inf")
        for ci, ch in enumerate(remaining):
            for rev, row in ((False, ch[0]), (True, ch[-1])):
                _, ry, rx0, rx1 = row
                d = min(math.hypot(rx0 - cur[0], ry - cur[1]), math.hypot(rx1 - cur[0], ry - cur[1]))
                if d < best_d:
                    best_d = d
                    best_i = ci
                    best_rev = rev
        chosen = remaining.pop(best_i)
        ordered.append((chosen, best_rev))
        end_row = chosen[0] if best_rev else chosen[-1]
        cur = (end_row[3], end_row[1])
    return ordered


def _emit_scan_fill(
    rot_poly: Polygon,
    angle_deg: float,
    origin: tuple[float, float],
    row_spacing_mm: float,
    stitch_length_mm: float,
    trim_jump_mm: float,
    role: str,
    cmds: list[tuple[float, float, str, str]],
    cur_pos: tuple[float, float] | None,
    lock_stitches: bool,
) -> tuple[float, float] | None:
    minx, miny, maxx, maxy = rot_poly.bounds
    if maxx - minx < 0.2 or maxy - miny < 0.2:
        return cur_pos

    def _emit_move(target_rot: tuple[float, float], kind: str) -> None:
        nonlocal cur_pos
        target = _rotate_point(target_rot[0], target_rot[1], angle_deg, origin)
        if cur_pos is None:
            cmds.append((target[0], target[1], kind, role))
            cur_pos = target
            return
        dist = math.hypot(target[0] - cur_pos[0], target[1] - cur_pos[1])
        if dist < 0.05 and kind == "STITCH":
            return
        if kind == "JUMP" or dist > HARD_MAX_STEP_MM:
            base_x, base_y = cur_pos
            steps = max(1, int(math.ceil(dist / HARD_MAX_STEP_MM)))
            for i in range(1, steps + 1):
                t = i / steps
                cmds.append((base_x + (target[0] - base_x) * t, base_y + (target[1] - base_y) * t, kind, role))
        else:
            cmds.append((target[0], target[1], kind, role))
        cur_pos = target

    chains = _build_scanline_chains(
        rot_poly,
        minx,
        miny,
        maxx,
        maxy,
        row_spacing_mm=row_spacing_mm,
        stitch_length_mm=stitch_length_mm,
    )
    start_rot_hint = _rotate_point(cur_pos[0], cur_pos[1], -angle_deg, origin) if cur_pos is not None else None
    routed = _route_chains_nearest(chains, start_rot_hint)

    prev_end_rot: tuple[float, float] | None = start_rot_hint
    first_in_fill = cur_pos is None
    for chain, rev in routed:
        rows = list(reversed(chain)) if rev else chain
        for local_i, (row_idx, y, x0, x1) in enumerate(rows):
            if local_i == 0 and prev_end_rot is not None:
                d0 = math.hypot(x0 - prev_end_rot[0], y - prev_end_rot[1])
                d1 = math.hypot(x1 - prev_end_rot[0], y - prev_end_rot[1])
                forward = d0 <= d1
            else:
                forward = (row_idx % 2) == 0

            start_x, end_x = (x0, x1) if forward else (x1, x0)
            start_rot = (start_x, y)
            end_rot = (end_x, y)

            if prev_end_rot is None or first_in_fill:
                _emit_move(start_rot, "JUMP")
                if lock_stitches and cur_pos is not None:
                    end_world = _rotate_point(end_rot[0], end_rot[1], angle_deg, origin)
                    _emit_lock_tie(cmds, cur_pos, (end_world[0] - cur_pos[0], end_world[1] - cur_pos[1]))
                first_in_fill = False
            else:
                travel = math.hypot(start_rot[0] - prev_end_rot[0], start_rot[1] - prev_end_rot[1])
                if travel > trim_jump_mm:
                    if cur_pos is not None:
                        if lock_stitches:
                            _emit_lock_tie(cmds, cur_pos, (1.0, 0.0))
                        cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))
                    _emit_move(start_rot, "JUMP")
                    if lock_stitches and cur_pos is not None:
                        end_world = _rotate_point(end_rot[0], end_rot[1], angle_deg, origin)
                        _emit_lock_tie(cmds, cur_pos, (end_world[0] - cur_pos[0], end_world[1] - cur_pos[1]))
                else:
                    for pt in _subdivide_segment(prev_end_rot, start_rot, stitch_length_mm):
                        _emit_move(pt, "STITCH")

            phase = (row_idx % 3) * (stitch_length_mm / 3.0)
            for pt in _subdivide_segment(start_rot, end_rot, stitch_length_mm, phase_offset_mm=phase):
                _emit_move(pt, "STITCH")
            prev_end_rot = end_rot

    return cur_pos


def _emit_ring_running(
    coords: list[tuple[float, float]],
    step_mm: float,
    trim_jump_mm: float,
    role: str,
    cmds: list[tuple[float, float, str, str]],
    cur_pos: tuple[float, float] | None,
    lock_stitches: bool,
    *,
    bean: bool = False,
) -> tuple[float, float] | None:
    if len(coords) < 2:
        return cur_pos
    start = (float(coords[0][0]), float(coords[0][1]))
    if cur_pos is None:
        cmds.append((start[0], start[1], "JUMP", role))
        cur_pos = start
        if lock_stitches:
            nxt = coords[1]
            _emit_lock_tie(cmds, start, (float(nxt[0]) - start[0], float(nxt[1]) - start[1]))
    else:
        travel = math.hypot(start[0] - cur_pos[0], start[1] - cur_pos[1])
        if travel > trim_jump_mm:
            if lock_stitches:
                _emit_lock_tie(cmds, cur_pos, (1.0, 0.0))
            cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))
            base_x, base_y = cur_pos
            steps = max(1, int(math.ceil(travel / HARD_MAX_STEP_MM)))
            for i in range(1, steps + 1):
                t = i / steps
                cmds.append((base_x + (start[0] - base_x) * t, base_y + (start[1] - base_y) * t, "JUMP", role))
            cur_pos = start
            if lock_stitches:
                nxt = coords[1]
                _emit_lock_tie(cmds, start, (float(nxt[0]) - start[0], float(nxt[1]) - start[1]))
        else:
            for pt in _subdivide_segment(cur_pos, start, step_mm):
                cmds.append((pt[0], pt[1], "STITCH", role))
                cur_pos = pt

    for nxt in coords[1:]:
        p1 = (float(nxt[0]), float(nxt[1]))
        for pt in _subdivide_segment(cur_pos, p1, step_mm):
            if bean:
                # Triple-bean stitch: forward -> back -> forward for bold linework.
                prev = cur_pos
                cmds.append((pt[0], pt[1], "STITCH", role))
                cmds.append((prev[0], prev[1], "STITCH", role))
                cmds.append((pt[0], pt[1], "STITCH", role))
            else:
                cmds.append((pt[0], pt[1], "STITCH", role))
            cur_pos = pt
    return cur_pos


def _tatami_polygon_stitches(
    poly: Polygon,
    angle_deg: float,
    row_spacing_mm: float,
    stitch_length_mm: float,
    trim_jump_mm: float,
    include_perimeter: bool,
    *,
    underlay: bool = True,
    lock_stitches: bool = True,
    start_pos: tuple[float, float] | None = None,
) -> tuple[list[tuple[float, float, str, str]], tuple[float, float] | None]:
    """Generate underlay, routed monotone-chain tatami fill, and perimeter running stitches."""
    origin = (poly.centroid.x, poly.centroid.y)
    cmds: list[tuple[float, float, str, str]] = []
    cur_pos = start_pos

    # 1. Underlay (skip tiny fragments < 2.0 mm2 to avoid thread buildup).
    # Keep transitions inside the same polygon untrimmed so top cover stitches hide them.
    if underlay and poly.area >= _MIN_UNDERLAY_AREA_MM2:
        underlay_trim_mm = max(trim_jump_mm, 12.0)
        inset = poly.buffer(-0.25, join_style="round", quad_segs=8)
        underlay_polys = [inset] if isinstance(inset, Polygon) and inset.area >= 0.5 else [poly]
        for upoly in underlay_polys:
            ext_coords = list(upoly.exterior.coords)
            if len(ext_coords) >= 3:
                cur_pos = _emit_ring_running(
                    ext_coords,
                    step_mm=min(3.0, stitch_length_mm),
                    trim_jump_mm=underlay_trim_mm,
                    role="underlay",
                    cmds=cmds,
                    cur_pos=cur_pos,
                    lock_stitches=lock_stitches,
                )
            perp_angle = angle_deg + 90.0
            rot_u = shp_rotate(upoly, -perp_angle, origin=origin)
            cur_pos = _emit_scan_fill(
                rot_u,
                angle_deg=perp_angle,
                origin=origin,
                row_spacing_mm=max(row_spacing_mm * 3.0, 1.2),
                stitch_length_mm=min(stitch_length_mm * 1.25, 4.5),
                trim_jump_mm=underlay_trim_mm,
                role="underlay",
                cmds=cmds,
                cur_pos=cur_pos,
                lock_stitches=False,
            )

    # 2. Top cover tatami fill (avoid needless trim right after same-polygon underlay).
    rot_poly = shp_rotate(poly, -angle_deg, origin=origin)
    cover_trim_mm = max(trim_jump_mm, 10.0) if (underlay and poly.area >= _MIN_UNDERLAY_AREA_MM2) else trim_jump_mm
    cur_pos = _emit_scan_fill(
        rot_poly,
        angle_deg=angle_deg,
        origin=origin,
        row_spacing_mm=row_spacing_mm,
        stitch_length_mm=stitch_length_mm,
        trim_jump_mm=cover_trim_mm,
        role="fill",
        cmds=cmds,
        cur_pos=cur_pos,
        lock_stitches=lock_stitches,
    )

    # 3. Crisp perimeter running stitch.
    if include_perimeter:
        perim_step = min(2.5, stitch_length_mm)
        for ring in [poly.exterior, *poly.interiors]:
            coords = list(ring.coords)
            if len(coords) >= 3:
                cur_pos = _emit_ring_running(
                    coords,
                    step_mm=perim_step,
                    trim_jump_mm=trim_jump_mm,
                    role="perim",
                    cmds=cmds,
                    cur_pos=cur_pos,
                    lock_stitches=lock_stitches,
                )

    return cmds, cur_pos


@dataclass(frozen=True)
class _PolygonSkeleton:
    """Local raster EDT + skeleton data for stroke-width routing and satin columns."""

    skel: np.ndarray
    dt_px: np.ndarray
    px_mm: float
    minx: float
    miny: float
    pad: int
    p90_width_mm: float
    median_width_mm: float

    def radius_mm_at(self, x_mm: float, y_mm: float) -> float:
        h, w = self.dt_px.shape
        col = int(round((x_mm - self.minx) / self.px_mm + self.pad - 0.5))
        row = int(round((y_mm - self.miny) / self.px_mm + self.pad - 0.5))
        col = max(0, min(w - 1, col))
        row = max(0, min(h - 1, row))
        val = float(self.dt_px[row, col])
        if val <= 0.5:
            # Sample 3x3 neighborhood when rounding lands just outside the mask.
            r0, r1 = max(0, row - 1), min(h, row + 2)
            c0, c1 = max(0, col - 1), min(w, col + 2)
            val = float(self.dt_px[r0:r1, c0:c1].max())
        return max(0.0, val - 0.5) * self.px_mm

    def is_leaf_pixel(self, cx_px: float, ry_px: float) -> bool:
        h, w = self.skel.shape
        col = int(round(cx_px - 0.5))
        row = int(round(ry_px - 0.5))
        if row < 0 or row >= h or col < 0 or col >= w or not self.skel[row, col]:
            return False
        r0, r1 = max(0, row - 1), min(h, row + 2)
        c0, c1 = max(0, col - 1), min(w, col + 2)
        # 8-connected neighbors excluding self.
        return int(self.skel[r0:r1, c0:c1].sum()) - 1 == 1


def _analyze_polygon_skeleton(
    poly: Polygon,
    px_mm: float = _SATIN_RASTER_PX_MM,
) -> _PolygonSkeleton | None:
    """Rasterize ``poly`` at ~0.2 mm/px, compute EDT stroke widths, and extract its skeleton."""
    minx, miny, maxx, maxy = poly.bounds
    span_w = maxx - minx
    span_h = maxy - miny
    if span_w < 0.3 or span_h < 0.3 or poly.area < 0.25:
        return None

    # Cap max raster side at 1200 px to keep memory bounded on large banners.
    eff_px = max(px_mm, max(span_w, span_h) / 1200.0)
    pad = 2
    w_px = int(math.ceil(span_w / eff_px)) + 2 * pad
    h_px = int(math.ceil(span_h / eff_px)) + 2 * pad
    if w_px < 5 or h_px < 5:
        return None

    mask = np.zeros((h_px, w_px), dtype=bool)

    def _ring_rc(coords: Sequence[tuple[float, float]]) -> tuple[np.ndarray, np.ndarray]:
        arr = np.asarray(coords, dtype=np.float64)
        rs = (arr[:, 1] - miny) / eff_px + pad - 0.5
        cs = (arr[:, 0] - minx) / eff_px + pad - 0.5
        return rs, cs

    rr, cc = draw_polygon(*_ring_rc(list(poly.exterior.coords)), shape=mask.shape)
    mask[rr, cc] = True
    for interior in poly.interiors:
        rr_h, cc_h = draw_polygon(*_ring_rc(list(interior.coords)), shape=mask.shape)
        mask[rr_h, cc_h] = False

    if not np.any(mask):
        return None

    dt_px = distance_transform_edt(mask)
    skel = skeletonize(mask)
    if not np.any(skel):
        return None

    skel_widths = 2.0 * np.maximum(0.0, dt_px[skel] - 0.5) * eff_px
    return _PolygonSkeleton(
        skel=skel,
        dt_px=dt_px,
        px_mm=eff_px,
        minx=minx,
        miny=miny,
        pad=pad,
        p90_width_mm=float(np.percentile(skel_widths, 90)),
        median_width_mm=float(np.median(skel_widths)),
    )


def _smooth_polyline(
    pts: list[tuple[float, float]],
    *,
    closed: bool,
    iterations: int = 2,
) -> list[tuple[float, float]]:
    """Apply light Laplacian smoothing to remove 8-connected pixel stair-stepping."""
    n = len(pts)
    if n < 3:
        return list(pts)
    cur = list(pts)
    for _ in range(iterations):
        nxt: list[tuple[float, float]] = []
        for i in range(n):
            if not closed and (i == 0 or i == n - 1):
                nxt.append(cur[i])
                continue
            p_prev = cur[(i - 1) % n]
            p_cur = cur[i]
            p_next = cur[(i + 1) % n]
            nxt.append((
                0.25 * p_prev[0] + 0.5 * p_cur[0] + 0.25 * p_next[0],
                0.25 * p_prev[1] + 0.5 * p_cur[1] + 0.25 * p_next[1],
            ))
        cur = nxt
    return cur


def _extract_linestrings(geom: Any) -> list[LineString]:
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if isinstance(geom, (MultiLineString, GeometryCollection)):
        out: list[LineString] = []
        for sub in geom.geoms:
            out.extend(_extract_linestrings(sub))
        return out
    return []


def _extend_leaf_endpoint(
    pts: list[tuple[float, float]],
    rail_poly: Polygon,
    local_radius_mm: float,
    *,
    at_start: bool,
) -> list[tuple[float, float]]:
    """Extend a free skeleton leaf endpoint along its outward tangent toward the flat endcap."""
    if len(pts) < 2 or local_radius_mm <= 0.15:
        return pts
    span_idx = min(4, len(pts) - 1)
    if at_start:
        p_end = pts[0]
        p_ref = pts[span_idx]
    else:
        p_end = pts[-1]
        p_ref = pts[-1 - span_idx]
    dx = p_end[0] - p_ref[0]
    dy = p_end[1] - p_ref[1]
    norm = math.hypot(dx, dy)
    if norm <= 1e-6:
        return pts
    ux, uy = dx / norm, dy / norm
    max_ext = max(0.3, local_radius_mm * 1.15)
    ray = LineString([p_end, (p_end[0] + ux * max_ext, p_end[1] + uy * max_ext)])
    segs = _extract_linestrings(rail_poly.intersection(ray))
    if not segs:
        return pts
    end_pt = Point(p_end)
    best = min(segs, key=lambda s: s.distance(end_pt))
    if best.distance(end_pt) > 0.35:
        return pts
    # Stop 0.12 mm short of the cap edge so the terminal normal intersects cleanly.
    ext_dist = max(0.0, best.length - 0.12)
    if ext_dist < 0.15:
        return pts
    new_end = (p_end[0] + ux * ext_dist, p_end[1] + uy * ext_dist)
    return [new_end, *pts] if at_start else [*pts, new_end]


def _order_satin_branches(
    branches: list[tuple[list[tuple[float, float]], bool]],
    start_pos: tuple[float, float] | None,
) -> list[tuple[list[tuple[float, float]], bool]]:
    """Order skeleton branches greedily by nearest endpoint, flipping open branches when closer."""
    if len(branches) <= 1:
        return list(branches)
    remaining = list(branches)
    ordered: list[tuple[list[tuple[float, float]], bool]] = []
    cur = start_pos

    while remaining:
        if cur is None:
            idx = min(
                range(len(remaining)),
                key=lambda i: (remaining[i][0][0][0] + remaining[i][0][0][1]),
            )
            pts, closed = remaining.pop(idx)
            ordered.append((pts, closed))
            cur = pts[-1]
            continue

        best_i = 0
        best_rev = False
        best_d = float("inf")
        for bi, (pts, closed) in enumerate(remaining):
            d_head = math.hypot(pts[0][0] - cur[0], pts[0][1] - cur[1])
            if d_head < best_d:
                best_d = d_head
                best_i = bi
                best_rev = False
            if not closed:
                d_tail = math.hypot(pts[-1][0] - cur[0], pts[-1][1] - cur[1])
                if d_tail < best_d:
                    best_d = d_tail
                    best_i = bi
                    best_rev = True
        pts, closed = remaining.pop(best_i)
        if best_rev and not closed:
            pts = list(reversed(pts))
        ordered.append((pts, closed))
        cur = pts[-1]
    return ordered


def _sample_branch_rungs(
    pts: list[tuple[float, float]],
    closed: bool,
    rail_poly: Polygon,
    analysis: _PolygonSkeleton,
    row_spacing_mm: float,
    pull_comp_mm: float,
    max_rung_mm: float,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Step along a skeleton branch and intersect smoothed normals with ``rail_poly``."""
    ring_pts = [*pts, pts[0]] if closed and pts[0] != pts[-1] else pts
    line = LineString(ring_pts)
    total_len = float(line.length)
    if total_len < row_spacing_mm * 0.5:
        return []

    n_steps = max(2, int(round(total_len / row_spacing_mm)))
    if closed:
        n_steps = max(6, n_steps)
        centers = [
            (float(p.x), float(p.y))
            for i in range(n_steps)
            for p in (line.interpolate((i / n_steps) * total_len),)
        ]
    else:
        centers = [
            (float(p.x), float(p.y))
            for i in range(n_steps + 1)
            for p in (line.interpolate((i / n_steps) * total_len),)
        ]

    n = len(centers)
    win = 2 if n >= 5 else 1
    rungs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []

    for i, c in enumerate(centers):
        if closed:
            p_prev = centers[(i - win) % n]
            p_next = centers[(i + win) % n]
        else:
            p_prev = centers[max(0, i - win)]
            p_next = centers[min(n - 1, i + win)]
        tx = p_next[0] - p_prev[0]
        ty = p_next[1] - p_prev[1]
        tnorm = math.hypot(tx, ty)
        if tnorm <= 1e-6:
            continue
        nx, ny = -ty / tnorm, tx / tnorm

        # Bound probe length by local EDT radius so normals at L/T corners never shoot down adjacent arms.
        local_r = analysis.radius_mm_at(c[0], c[1])
        probe_half = min(
            max_rung_mm * 0.65,
            max(local_r * 1.65 + pull_comp_mm + 0.35, 0.9),
        )
        probe = LineString([
            (c[0] - nx * probe_half, c[1] - ny * probe_half),
            (c[0] + nx * probe_half, c[1] + ny * probe_half),
        ])
        segs = _extract_linestrings(rail_poly.intersection(probe))
        if not segs:
            continue
        cpt = Point(c)
        best = min(segs, key=lambda s: s.distance(cpt))
        if best.distance(cpt) > max(0.6, local_r + pull_comp_mm + 0.25):
            continue
        coords = list(best.coords)
        if len(coords) < 2:
            continue
        a = (float(coords[0][0]), float(coords[0][1]))
        b = (float(coords[-1][0]), float(coords[-1][1]))
        proj_a = (a[0] - c[0]) * nx + (a[1] - c[1]) * ny
        proj_b = (b[0] - c[0]) * nx + (b[1] - c[1]) * ny
        left_pt, right_pt = (a, b) if proj_a <= proj_b else (b, a)
        rung_w = math.hypot(right_pt[0] - left_pt[0], right_pt[1] - left_pt[1])
        if rung_w < 0.35 or rung_w > max_rung_mm:
            continue
        rungs.append((c, left_pt, right_pt))

    if closed and len(rungs) >= 3:
        rungs.append(rungs[0])
    return rungs


def _apply_corner_short_stitch(
    rungs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]],
    row_spacing_mm: float,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Inset crowded inner-rail points on tight curves/corners to prevent thread buildup."""
    if len(rungs) < 3:
        return list(rungs)

    thresh = _SATIN_SHORT_STITCH_RATIO * row_spacing_mm
    insets = (0.32, 0.50)
    adjusted: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = [rungs[0]]
    last_full_l = rungs[0][1]
    last_full_r = rungs[0][2]
    crowd_l = 0
    crowd_r = 0

    for c, l_pt, r_pt in rungs[1:]:
        dl = math.hypot(l_pt[0] - last_full_l[0], l_pt[1] - last_full_l[1])
        dr = math.hypot(r_pt[0] - last_full_r[0], r_pt[1] - last_full_r[1])
        out_l, out_r = l_pt, r_pt

        if dl < thresh and dl <= dr:
            crowd_l += 1
            crowd_r = 0
            # Inset 2 of every 3 crowded rungs, anchoring every 3rd on the inner rail.
            if crowd_l % 3 != 0:
                frac = insets[(crowd_l % 3) - 1]
                out_l = (
                    l_pt[0] + (r_pt[0] - l_pt[0]) * frac,
                    l_pt[1] + (r_pt[1] - l_pt[1]) * frac,
                )
            else:
                last_full_l = l_pt
            last_full_r = r_pt
        elif dr < thresh and dr < dl:
            crowd_r += 1
            crowd_l = 0
            if crowd_r % 3 != 0:
                frac = insets[(crowd_r % 3) - 1]
                out_r = (
                    r_pt[0] + (l_pt[0] - r_pt[0]) * frac,
                    r_pt[1] + (l_pt[1] - r_pt[1]) * frac,
                )
            else:
                last_full_r = r_pt
            last_full_l = l_pt
        else:
            crowd_l = 0
            crowd_r = 0
            last_full_l = l_pt
            last_full_r = r_pt

        adjusted.append((c, out_l, out_r))
    return adjusted


def _resample_polyline(
    pts: list[tuple[float, float]],
    step_mm: float,
) -> list[tuple[float, float]]:
    """Resample a dense polyline to uniform ``step_mm`` segments for clean running underlay."""
    if len(pts) < 2:
        return list(pts)
    line = LineString(pts)
    total_len = float(line.length)
    if total_len <= step_mm:
        return [pts[0], pts[-1]]
    n = max(2, int(math.ceil(total_len / step_mm)))
    return [
        (float(p.x), float(p.y))
        for i in range(n + 1)
        for p in (line.interpolate((i / n) * total_len),)
    ]


def _split_satin_segment(
    p0: tuple[float, float],
    p1: tuple[float, float],
    satin_split_mm: float,
    pass_idx: int,
) -> list[tuple[float, float]]:
    """Subdivide a wide satin crossing with staggered split-satin midpoints <= satin_split_mm."""
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 1e-4:
        return []
    # Leave a 0.15 mm margin so 0.1 mm unit rounding never pushes a split stitch past the cap.
    max_seg = max(0.5, min(satin_split_mm, HARD_MAX_STEP_MM) - 0.15)
    if dist <= max_seg:
        return [p1]

    k = max(2, int(math.ceil(dist / max_seg)))
    base_step = 1.0 / k
    # Stagger interior needle drops across 3 phases while keeping every sub-segment <= max_seg.
    max_shift = max(0.0, min(0.14, (max_seg / dist) - base_step - 0.01))
    phase_sign = (-1.0, 1.0, 0.0)[pass_idx % 3]
    shift = phase_sign * max_shift

    pts: list[tuple[float, float]] = []
    for j in range(1, k):
        t = j * base_step + shift
        t = max(0.05, min(0.95, t))
        pts.append((p0[0] + dx * t, p0[1] + dy * t))
    pts.append(p1)
    return pts


def _satin_polygon_stitches(
    poly: Polygon,
    row_spacing_mm: float,
    stitch_length_mm: float,
    trim_jump_mm: float,
    *,
    underlay: bool = True,
    pull_comp_mm: float = 0.0,
    lock_stitches: bool = True,
    satin_split_mm: float = 7.0,
    max_rung_mm: float = 14.0,
    start_pos: tuple[float, float] | None = None,
    analysis: _PolygonSkeleton | None = None,
) -> tuple[list[tuple[float, float, str, str]], tuple[float, float] | None]:
    """Digitize a stroke-like polygon into satin columns with underlay, corner relief, and split-satin."""
    skel_info = analysis if analysis is not None else _analyze_polygon_skeleton(poly)
    if skel_info is None:
        return [], start_pos

    if pull_comp_mm > 0.0:
        buffered = poly.buffer(pull_comp_mm, join_style="round", quad_segs=16)
        rail_poly = buffered if isinstance(buffered, Polygon) and buffered.area > 0.05 else poly
    else:
        rail_poly = poly

    raw_chains = _trace_skeleton_chains(skel_info.skel)
    if not raw_chains:
        return [], start_pos

    min_branch_mm = max(0.5, row_spacing_mm * 1.2)
    branches: list[tuple[list[tuple[float, float]], bool]] = []
    for pts_px, is_closed in raw_chains:
        if len(pts_px) < 3:
            continue
        pts_mm = [
            (
                skel_info.minx + (cx - skel_info.pad) * skel_info.px_mm,
                skel_info.miny + (ry - skel_info.pad) * skel_info.px_mm,
            )
            for cx, ry in pts_px
        ]
        if LineString(pts_mm).length < min_branch_mm:
            continue
        smoothed = _smooth_polyline(pts_mm, closed=is_closed, iterations=2)
        if not is_closed:
            if skel_info.is_leaf_pixel(pts_px[0][0], pts_px[0][1]):
                smoothed = _extend_leaf_endpoint(
                    smoothed, rail_poly, skel_info.radius_mm_at(*smoothed[0]), at_start=True
                )
            if skel_info.is_leaf_pixel(pts_px[-1][0], pts_px[-1][1]):
                smoothed = _extend_leaf_endpoint(
                    smoothed, rail_poly, skel_info.radius_mm_at(*smoothed[-1]), at_start=False
                )
        branches.append((smoothed, is_closed))

    if not branches:
        return [], start_pos

    ordered_branches = _order_satin_branches(branches, start_pos)
    cmds: list[tuple[float, float, str, str]] = []
    cur_pos = start_pos
    underlay_step = min(2.5, stitch_length_mm)
    underlay_trim_mm = max(trim_jump_mm, 12.0)

    for b_idx, (pts_mm, is_closed) in enumerate(ordered_branches):
        raw_rungs = _sample_branch_rungs(
            pts_mm,
            is_closed,
            rail_poly,
            skel_info,
            row_spacing_mm=row_spacing_mm,
            pull_comp_mm=pull_comp_mm,
            max_rung_mm=max_rung_mm,
        )
        if len(raw_rungs) < 2:
            continue

        rungs = _apply_corner_short_stitch(raw_rungs, row_spacing_mm)
        widths = [math.hypot(r[0] - l[0], r[1] - l[1]) for _, l, r in raw_rungs]
        median_w = float(np.median(widths))
        branch_locked_in = False

        # 1. Underlay: center-walk (< 3.0 mm) or inset contour (>= 3.0 mm), ending at rung 0.
        if underlay:
            if median_w < _SATIN_CONTOUR_UNDERLAY_MIN_MM:
                center_path = _resample_polyline([c for c, _, _ in reversed(raw_rungs)], underlay_step)
                cur_pos = _emit_ring_running(
                    center_path,
                    step_mm=underlay_step,
                    trim_jump_mm=trim_jump_mm,
                    role="underlay",
                    cmds=cmds,
                    cur_pos=cur_pos,
                    lock_stitches=lock_stitches,
                )
                branch_locked_in = lock_stitches
            else:
                inset_l = _resample_polyline(
                    [
                        (l[0] + (c[0] - l[0]) * 0.20, l[1] + (c[1] - l[1]) * 0.20)
                        for c, l, _ in raw_rungs
                    ],
                    underlay_step,
                )
                inset_r = _resample_polyline(
                    [
                        (r[0] + (c[0] - r[0]) * 0.20, r[1] + (c[1] - r[1]) * 0.20)
                        for c, _, r in reversed(raw_rungs)
                    ],
                    underlay_step,
                )
                cur_pos = _emit_ring_running(
                    inset_l,
                    step_mm=underlay_step,
                    trim_jump_mm=trim_jump_mm,
                    role="underlay",
                    cmds=cmds,
                    cur_pos=cur_pos,
                    lock_stitches=lock_stitches,
                )
                cur_pos = _emit_ring_running(
                    inset_r,
                    step_mm=underlay_step,
                    trim_jump_mm=underlay_trim_mm,
                    role="underlay",
                    cmds=cmds,
                    cur_pos=cur_pos,
                    lock_stitches=False,
                )
                branch_locked_in = lock_stitches

        # 2. Entry move to first satin rail point.
        first_l = rungs[0][1]
        first_r = rungs[0][2]
        if cur_pos is None:
            cmds.append((first_l[0], first_l[1], "JUMP", "satin"))
            cur_pos = first_l
            if lock_stitches:
                _emit_lock_tie(cmds, first_l, (first_r[0] - first_l[0], first_r[1] - first_l[1]))
                branch_locked_in = True
        else:
            travel = math.hypot(first_l[0] - cur_pos[0], first_l[1] - cur_pos[1])
            eff_trim = underlay_trim_mm if branch_locked_in else trim_jump_mm
            if travel > eff_trim:
                if lock_stitches:
                    _emit_lock_tie(cmds, cur_pos, (1.0, 0.0))
                cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))
                base_x, base_y = cur_pos
                steps = max(1, int(math.ceil(travel / HARD_MAX_STEP_MM)))
                for s_i in range(1, steps + 1):
                    t = s_i / steps
                    cmds.append((
                        base_x + (first_l[0] - base_x) * t,
                        base_y + (first_l[1] - base_y) * t,
                        "JUMP",
                        "satin",
                    ))
                cur_pos = first_l
                if lock_stitches:
                    _emit_lock_tie(cmds, first_l, (first_r[0] - first_l[0], first_r[1] - first_l[1]))
                    branch_locked_in = True
            else:
                entry_step = min(underlay_step, max(0.5, satin_split_mm - 0.15))
                for pt in _subdivide_segment(cur_pos, first_l, entry_step):
                    cmds.append((pt[0], pt[1], "STITCH", "satin"))
                    cur_pos = pt
                if lock_stitches and not branch_locked_in:
                    _emit_lock_tie(cmds, first_l, (first_r[0] - first_l[0], first_r[1] - first_l[1]))

        # 3. Alternating zig-zag satin rungs with split-satin midpoints.
        pass_idx = 0
        for idx, (_, l_pt, r_pt) in enumerate(rungs):
            if idx > 0:
                for pt in _split_satin_segment(cur_pos, l_pt, satin_split_mm, pass_idx):
                    cmds.append((pt[0], pt[1], "STITCH", "satin"))
                    cur_pos = pt
                pass_idx += 1
            for pt in _split_satin_segment(cur_pos, r_pt, satin_split_mm, pass_idx):
                cmds.append((pt[0], pt[1], "STITCH", "satin"))
                cur_pos = pt
            pass_idx += 1

        # Emit exit lock tie on the final branch only; intermediate trims emit their own tie-off.
        if lock_stitches and cur_pos is not None and b_idx == len(ordered_branches) - 1:
            last_l = rungs[-1][1]
            _emit_lock_tie(cmds, cur_pos, (last_l[0] - cur_pos[0], last_l[1] - cur_pos[1]))

    return cmds, cur_pos


def _order_polygons_nearest(
    polys: Sequence[Polygon],
    start_pos: tuple[float, float] | None,
) -> list[Polygon]:
    if len(polys) <= 1:
        return list(polys)
    remaining = list(polys)
    ordered: list[Polygon] = []
    cur = start_pos
    while remaining:
        if cur is None:
            # Start from the top-left-most polygon for deterministic routing.
            idx = min(range(len(remaining)), key=lambda i: (remaining[i].centroid.x + remaining[i].centroid.y))
        else:
            idx = min(
                range(len(remaining)),
                key=lambda i: math.hypot(remaining[i].centroid.x - cur[0], remaining[i].centroid.y - cur[1]),
            )
        chosen = remaining.pop(idx)
        ordered.append(chosen)
        cur = (chosen.centroid.x, chosen.centroid.y)
    return ordered


def _append_unit_cmd(
    pattern: pyembroidery.EmbPattern,
    kind: str,
    role: str,
    ux: int,
    uy: int,
    center_x: float,
    center_y: float,
    preview_pts: list[tuple[float, float, str, str]],
) -> int:
    if kind == "JUMP":
        pattern.move_abs(ux, uy)
        preview_pts.append((ux / UNITS_PER_MM + center_x, uy / UNITS_PER_MM + center_y, "JUMP", role))
        return 1
    pattern.stitch_abs(ux, uy)
    preview_pts.append((ux / UNITS_PER_MM + center_x, uy / UNITS_PER_MM + center_y, "STITCH", role))
    return 0


def _sanitize_and_emit_block(
    pattern: pyembroidery.EmbPattern,
    raw_cmds: list[tuple[float, float, str, str]],
    center_x: float,
    center_y: float,
    last_unit_pos: tuple[int, int] | None,
) -> tuple[list[tuple[float, float, str, str]], tuple[int, int] | None, int, int, float, float]:
    """Center commands, enforce <=11.5 mm steps in 0.1 mm units, and append to EmbPattern."""
    preview_pts: list[tuple[float, float, str, str]] = []
    trims = 0
    jumps = 0
    max_step_mm = 0.0
    travel_mm = 0.0
    cur_u = last_unit_pos

    for x_mm, y_mm, kind, role in raw_cmds:
        ux = round((x_mm - center_x) * UNITS_PER_MM)
        uy = round((y_mm - center_y) * UNITS_PER_MM)

        if kind == "TRIM":
            pattern.add_command(pyembroidery.TRIM)
            trims += 1
            continue

        if cur_u is None:
            if ux != 0 or uy != 0:
                dist_mm = math.hypot(ux, uy) / UNITS_PER_MM
                travel_mm += dist_mm
                steps = max(1, int(math.ceil(dist_mm / HARD_MAX_STEP_MM)))
                for i in range(1, steps + 1):
                    jumps += _append_unit_cmd(
                        pattern,
                        "JUMP",
                        role,
                        round(ux * (i / steps)),
                        round(uy * (i / steps)),
                        center_x,
                        center_y,
                        preview_pts,
                    )
            _append_unit_cmd(pattern, "STITCH", role, ux, uy, center_x, center_y, preview_pts)
            cur_u = (ux, uy)
            continue

        dx_u = ux - cur_u[0]
        dy_u = uy - cur_u[1]
        if dx_u == 0 and dy_u == 0:
            continue

        step_mm = math.hypot(dx_u, dy_u) / UNITS_PER_MM
        if kind == "JUMP":
            travel_mm += step_mm

        if step_mm > HARD_MAX_STEP_MM:
            base_x, base_y = cur_u
            steps = int(math.ceil(step_mm / HARD_MAX_STEP_MM))
            for i in range(1, steps + 1):
                t = i / steps
                sx = round(base_x + dx_u * t)
                sy = round(base_y + dy_u * t)
                if (sx, sy) == cur_u:
                    continue
                sub_mm = math.hypot(sx - cur_u[0], sy - cur_u[1]) / UNITS_PER_MM
                max_step_mm = max(max_step_mm, sub_mm)
                jumps += _append_unit_cmd(pattern, kind, role, sx, sy, center_x, center_y, preview_pts)
                cur_u = (sx, sy)
        else:
            max_step_mm = max(max_step_mm, step_mm)
            jumps += _append_unit_cmd(pattern, kind, role, ux, uy, center_x, center_y, preview_pts)
            cur_u = (ux, uy)

    return preview_pts, cur_u, trims, jumps, max_step_mm, travel_mm


def layers_to_embroidery(
    layers: Sequence[CutLayer],
    width_mm: float,
    height_mm: float,
    *,
    row_spacing_mm: float = EMBROIDERY_DEFAULTS["row_spacing_mm"],
    stitch_length_mm: float = EMBROIDERY_DEFAULTS["stitch_length_mm"],
    fill_angle_deg: float = EMBROIDERY_DEFAULTS["fill_angle_deg"],
    trim_jump_mm: float = EMBROIDERY_DEFAULTS["trim_jump_mm"],
    include_perimeter: bool = EMBROIDERY_DEFAULTS["include_perimeter"],
    thread_palette: str | None = None,
    underlay: bool = EMBROIDERY_DEFAULTS["underlay"],
    pull_comp_mm: float = EMBROIDERY_DEFAULTS["pull_comp_mm"],
    lock_stitches: bool = EMBROIDERY_DEFAULTS["lock_stitches"],
    score_paths: Sequence[Sequence[tuple[float, float]]] = (),
    score_stitch_type: str = EMBROIDERY_DEFAULTS["score_stitch_type"],
    stitch_mode: str = EMBROIDERY_DEFAULTS["stitch_mode"],
    satin_max_width_mm: float = EMBROIDERY_DEFAULTS["satin_max_width_mm"],
    satin_split_mm: float = EMBROIDERY_DEFAULTS["satin_split_mm"],
    layer_stitch_modes: Mapping[str, str] | None = None,
) -> EmbroideryResult:
    """Convert CutLayer polygons and/or open score paths into a machine-ready EmbPattern."""
    if not layers and not score_paths:
        raise ValueError("Cannot digitize empty layers and score paths into embroidery.")
    if row_spacing_mm <= 0.05:
        raise ValueError("row_spacing_mm must be > 0.05 mm.")
    if stitch_length_mm <= 0.2:
        raise ValueError("stitch_length_mm must be > 0.2 mm.")
    if pull_comp_mm < 0.0 or pull_comp_mm > 1.0:
        raise ValueError("pull_comp_mm must be between 0.0 and 1.0 mm.")
    if score_stitch_type not in {"run", "bean"}:
        raise ValueError("score_stitch_type must be 'run' or 'bean'.")
    stitch_mode_l = stitch_mode.strip().lower()
    if stitch_mode_l not in _VALID_STITCH_MODES:
        raise ValueError("stitch_mode must be 'auto', 'tatami', or 'satin'.")
    if satin_max_width_mm < 1.0 or satin_max_width_mm > 20.0:
        raise ValueError("satin_max_width_mm must be between 1.0 and 20.0 mm.")
    if satin_split_mm < 2.0 or satin_split_mm > HARD_MAX_STEP_MM:
        raise ValueError(f"satin_split_mm must be between 2.0 and {HARD_MAX_STEP_MM} mm.")
    layer_modes = normalize_layer_stitch_modes(layer_stitch_modes)

    pal_key = thread_palette.strip().lower() if thread_palette and thread_palette.strip().lower() != "none" else None
    pattern = pyembroidery.EmbPattern()
    center_x = width_mm * 0.5
    center_y = height_mm * 0.5

    angle_cycle = (fill_angle_deg, -fill_angle_deg, fill_angle_deg + 30.0, fill_angle_deg - 30.0)
    blocks: list[StitchBlockPreview] = []
    total_trims = 0
    total_jumps = 0
    total_stitches = 0
    total_underlay = 0
    total_satin = 0
    total_travel_mm = 0.0
    max_step = 0.0
    last_u: tuple[int, int] | None = None
    last_mm_pos: tuple[float, float] | None = None

    for idx, layer in enumerate(layers):
        layer_angle = angle_cycle[idx % len(angle_cycle)]
        layer_mode = layer_modes.get(layer.id, stitch_mode_l)
        is_outline = layer_mode in ("run", "bean")
        ordered_raw_polys = _order_polygons_nearest(layer.polygons, last_mm_pos)
        layer_cmds: list[tuple[float, float, str, str]] = []
        cur_pos = last_mm_pos
        for p_idx, raw_poly in enumerate(ordered_raw_polys):
            if not is_outline and p_idx > 0 and layer_cmds and cur_pos is not None:
                dist_next = math.hypot(raw_poly.centroid.x - cur_pos[0], raw_poly.centroid.y - cur_pos[1])
                if dist_next > trim_jump_mm:
                    if lock_stitches:
                        _emit_lock_tie(layer_cmds, cur_pos, (1.0, 0.0))
                    layer_cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))

            poly_cmds: list[tuple[float, float, str, str]] = []
            if is_outline:
                ring_step = min(2.5, stitch_length_mm, HARD_MAX_STEP_MM)
                use_bean = layer_mode == "bean"
                for ring in [raw_poly.exterior, *raw_poly.interiors]:
                    coords = list(ring.coords)
                    if len(coords) >= 3:
                        cur_pos = _emit_ring_running(
                            coords,
                            step_mm=ring_step,
                            trim_jump_mm=trim_jump_mm,
                            role="outline",
                            cmds=poly_cmds,
                            cur_pos=cur_pos,
                            lock_stitches=lock_stitches,
                            bean=use_bean,
                        )
            elif layer_mode != "tatami":
                analysis = _analyze_polygon_skeleton(raw_poly)
                use_satin = False
                max_rung = satin_max_width_mm * 1.35 + pull_comp_mm * 2.0
                if analysis is not None:
                    if layer_mode == "auto":
                        use_satin = _SATIN_MIN_AUTO_WIDTH_MM <= analysis.p90_width_mm <= satin_max_width_mm
                    else:
                        use_satin = 0.4 <= analysis.p90_width_mm <= 2.0 * satin_split_mm
                        max_rung = 2.0 * satin_split_mm + pull_comp_mm * 2.0 + 1.0
                if use_satin:
                    poly_cmds, cur_pos = _satin_polygon_stitches(
                        raw_poly,
                        row_spacing_mm=row_spacing_mm,
                        stitch_length_mm=stitch_length_mm,
                        trim_jump_mm=trim_jump_mm,
                        underlay=underlay,
                        pull_comp_mm=pull_comp_mm,
                        lock_stitches=lock_stitches,
                        satin_split_mm=satin_split_mm,
                        max_rung_mm=max_rung,
                        start_pos=cur_pos,
                        analysis=analysis,
                    )

            if not is_outline and not poly_cmds:
                if pull_comp_mm > 0.0:
                    bp = raw_poly.buffer(pull_comp_mm, join_style="round", quad_segs=16)
                    tatami_poly = bp if isinstance(bp, Polygon) and bp.area > 0.05 else None
                else:
                    tatami_poly = raw_poly
                if tatami_poly is not None:
                    poly_cmds, cur_pos = _tatami_polygon_stitches(
                        tatami_poly,
                        angle_deg=layer_angle,
                        row_spacing_mm=row_spacing_mm,
                        stitch_length_mm=stitch_length_mm,
                        trim_jump_mm=trim_jump_mm,
                        include_perimeter=include_perimeter,
                        underlay=underlay,
                        lock_stitches=lock_stitches,
                        start_pos=cur_pos,
                    )
            layer_cmds.extend(poly_cmds)

        if not layer_cmds:
            continue

        if blocks:
            if lock_stitches and last_mm_pos is not None:
                ux0 = round((last_mm_pos[0] - center_x) * UNITS_PER_MM)
                uy0 = round((last_mm_pos[1] - center_y) * UNITS_PER_MM)
                pattern.stitch_abs(ux0 + 3, uy0)
                pattern.stitch_abs(ux0, uy0)
                pattern.stitch_abs(ux0 + 3, uy0)
            pattern.add_command(pyembroidery.TRIM)
            total_trims += 1
            pattern.color_change()

        if pal_key is not None:
            match = snap_color_to_palette(layer.color_hex, pal_key)
            thread_hex = str(match["hex"]).lower()
            thread_code = str(match["code"])
            thread_name = str(match["name"])
        else:
            thread_hex = layer.color_hex.lower()
            thread_code = layer.color_hex.lstrip("#").upper()
            thread_name = layer.name

        r, g, b = _hex_to_rgb(thread_hex)
        thread = pyembroidery.EmbThread()
        thread.color = (r << 16) | (g << 8) | b
        thread.description = thread_name
        thread.catalog_number = thread_code
        thread.brand = "CutLoom"
        pattern.add_thread(thread)

        preview_pts, last_u, b_trims, b_jumps, b_max, b_travel = _sanitize_and_emit_block(
            pattern, layer_cmds, center_x, center_y, last_u
        )
        b_stitches = sum(1 for _, _, k, _ in preview_pts if k == "STITCH")
        if b_stitches == 0:
            continue

        b_satin = sum(1 for _, _, k, role in preview_pts if k == "STITCH" and role == "satin")
        b_fill = sum(1 for _, _, k, role in preview_pts if k == "STITCH" and role == "fill")
        if is_outline:
            eff_mode = layer_mode
        elif b_satin > 0 and b_fill > 0:
            eff_mode = "mixed"
        elif b_satin > 0:
            eff_mode = "satin"
        else:
            eff_mode = "tatami"

        total_trims += b_trims
        total_jumps += b_jumps
        total_stitches += b_stitches
        total_underlay += sum(1 for _, _, k, role in preview_pts if k == "STITCH" and role == "underlay")
        total_satin += b_satin
        total_travel_mm += b_travel
        max_step = max(max_step, b_max)
        last_mm_pos = cur_pos

        blocks.append(
            StitchBlockPreview(
                layer_id=layer.id,
                color_hex=thread_hex,
                thread_code=thread_code,
                thread_name=thread_name,
                stitch_count=b_stitches,
                points=tuple(preview_pts),
                stitch_mode=eff_mode,
            )
        )

    # Digitize optional open/closed score paths into running or triple-bean stitches.
    valid_scores = [list(pts) for pts in score_paths if len(pts) >= 2]
    if valid_scores:
        score_cmds: list[tuple[float, float, str, str]] = []
        cur_pos = last_mm_pos
        s_step = min(2.5, stitch_length_mm)
        use_bean = score_stitch_type == "bean"
        for s_idx, pts in enumerate(valid_scores):
            coords = [(float(x), float(y)) for x, y in pts]
            if s_idx > 0 and cur_pos is not None:
                travel = math.hypot(coords[0][0] - cur_pos[0], coords[0][1] - cur_pos[1])
                if travel > trim_jump_mm:
                    if lock_stitches:
                        _emit_lock_tie(score_cmds, cur_pos, (1.0, 0.0))
                    score_cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))
            cur_pos = _emit_ring_running(
                coords,
                step_mm=s_step,
                trim_jump_mm=trim_jump_mm,
                role="score",
                cmds=score_cmds,
                cur_pos=cur_pos,
                lock_stitches=lock_stitches,
                bean=use_bean,
            )

        if score_cmds:
            if blocks:
                pattern.add_command(pyembroidery.TRIM)
                total_trims += 1
                pattern.color_change()
            score_hex = "#0095c8"
            score_code = "SCORE"
            score_name = "Score Bean Stitch" if use_bean else "Score Run Stitch"
            if pal_key is not None:
                smatch = snap_color_to_palette(score_hex, pal_key)
                score_hex = str(smatch["hex"]).lower()
                score_code = str(smatch["code"])
                score_name = str(smatch["name"])
            sr, sg, sb = _hex_to_rgb(score_hex)
            sthread = pyembroidery.EmbThread()
            sthread.color = (sr << 16) | (sg << 8) | sb
            sthread.description = score_name
            sthread.catalog_number = score_code
            sthread.brand = "CutLoom"
            pattern.add_thread(sthread)

            preview_pts, last_u, b_trims, b_jumps, b_max, b_travel = _sanitize_and_emit_block(
                pattern, score_cmds, center_x, center_y, last_u
            )
            b_stitches = sum(1 for _, _, k, _ in preview_pts if k == "STITCH")
            if b_stitches > 0:
                total_trims += b_trims
                total_jumps += b_jumps
                total_stitches += b_stitches
                total_travel_mm += b_travel
                max_step = max(max_step, b_max)
                blocks.append(
                    StitchBlockPreview(
                        layer_id="layer-score",
                        color_hex=score_hex,
                        thread_code=score_code,
                        thread_name=score_name,
                        stitch_count=b_stitches,
                        points=tuple(preview_pts),
                        stitch_mode="bean" if use_bean else "run",
                    )
                )

    if not blocks:
        raise ValueError("No stitchable polygons or score paths found at the requested stitch spacing.")

    pattern.end()

    # Estimate stitch time at 650 stitches/min + ~8 sec per trim/color change.
    est_minutes = (total_stitches / 650.0) + ((total_trims + max(0, len(blocks) - 1)) * 8.0 / 60.0)
    stats = EmbroideryStats(
        stitch_count=total_stitches,
        color_blocks=len(blocks),
        trim_count=total_trims,
        jump_count=total_jumps,
        max_step_mm=round(max_step, 3),
        width_mm=round(width_mm, 3),
        height_mm=round(height_mm, 3),
        estimated_minutes=round(est_minutes, 2),
        underlay_stitches=total_underlay,
        satin_stitches=total_satin,
        travel_distance_mm=round(total_travel_mm, 2),
    )
    return EmbroideryResult(pattern=pattern, stats=stats, blocks=tuple(blocks))


def svg_to_embroidery(
    svg_text: str,
    *,
    width_mm: float = 100.0,
    num_colors: int | None = 6,
    palette: str | None = "dmc",
    row_spacing_mm: float = EMBROIDERY_DEFAULTS["row_spacing_mm"],
    stitch_length_mm: float = EMBROIDERY_DEFAULTS["stitch_length_mm"],
    fill_angle_deg: float = EMBROIDERY_DEFAULTS["fill_angle_deg"],
    trim_jump_mm: float = EMBROIDERY_DEFAULTS["trim_jump_mm"],
    include_perimeter: bool = EMBROIDERY_DEFAULTS["include_perimeter"],
    underlay: bool = EMBROIDERY_DEFAULTS["underlay"],
    pull_comp_mm: float = EMBROIDERY_DEFAULTS["pull_comp_mm"],
    lock_stitches: bool = EMBROIDERY_DEFAULTS["lock_stitches"],
    score_strokes: bool = False,
    score_stitch_type: str = EMBROIDERY_DEFAULTS["score_stitch_type"],
    stitch_mode: str = EMBROIDERY_DEFAULTS["stitch_mode"],
    satin_max_width_mm: float = EMBROIDERY_DEFAULTS["satin_max_width_mm"],
    satin_split_mm: float = EMBROIDERY_DEFAULTS["satin_split_mm"],
    layer_stitch_modes: Mapping[str, str] | None = None,
) -> tuple[CutPrepResult, EmbroideryResult]:
    """Run CutPrep and digitize into machine embroidery stitches."""
    cut_res = prepare_cut(
        svg_text,
        width_mm=width_mm,
        mode="punch-through",
        num_colors=num_colors,
        palette=palette,
        score_strokes=score_strokes,
    )
    emb_res = layers_to_embroidery(
        cut_res.layers,
        width_mm=cut_res.width_mm,
        height_mm=cut_res.height_mm,
        row_spacing_mm=row_spacing_mm,
        stitch_length_mm=stitch_length_mm,
        fill_angle_deg=fill_angle_deg,
        trim_jump_mm=trim_jump_mm,
        include_perimeter=include_perimeter,
        thread_palette=palette,
        underlay=underlay,
        pull_comp_mm=pull_comp_mm,
        lock_stitches=lock_stitches,
        score_paths=cut_res.score_paths_mm,
        score_stitch_type=score_stitch_type,
        stitch_mode=stitch_mode,
        satin_max_width_mm=satin_max_width_mm,
        satin_split_mm=satin_split_mm,
        layer_stitch_modes=layer_stitch_modes,
    )
    return cut_res, emb_res


def write_embroidery_files(
    result: EmbroideryResult,
    pes_path: str | Path | None = None,
    dst_path: str | Path | None = None,
    extra_paths: dict[str, str | Path] | None = None,
) -> list[Path]:
    """Write machine embroidery files (.pes, .dst, .jef, .vp3, .exp, .xxx) via pyembroidery."""
    targets: dict[str, str | Path] = {}
    if pes_path is not None:
        targets["pes"] = pes_path
    if dst_path is not None:
        targets["dst"] = dst_path
    if extra_paths:
        for raw_fmt, raw_path in extra_paths.items():
            if raw_path is None:
                continue
            fmt = raw_fmt.strip().lower().lstrip(".")
            if fmt not in _EMBROIDERY_WRITERS:
                raise ValueError(
                    f"Unsupported embroidery format '{raw_fmt}'. "
                    f"Expected one of: {', '.join(EMBROIDERY_FORMATS)}."
                )
            targets[fmt] = raw_path

    written: list[Path] = []
    for fmt, raw_path in targets.items():
        out = Path(raw_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        _EMBROIDERY_WRITERS[fmt](result.pattern, str(out))
        written.append(out)
    return written


def embroidery_preview_dict(result: EmbroideryResult) -> dict[str, Any]:
    """Serialize EmbroideryResult into a JSON-ready dict for UI Stitch Sim preview."""
    st = result.stats
    return {
        "stats": {
            "total_stitches": st.stitch_count,
            "stitch_count": st.stitch_count,
            "color_blocks": st.color_blocks,
            "trims": st.trim_count,
            "trim_count": st.trim_count,
            "jump_count": st.jump_count,
            "max_step_mm": st.max_step_mm,
            "width_mm": st.width_mm,
            "height_mm": st.height_mm,
            "est_minutes": st.estimated_minutes,
            "estimated_minutes": st.estimated_minutes,
            "underlay_stitches": st.underlay_stitches,
            "satin_stitches": st.satin_stitches,
            "travel_distance_mm": st.travel_distance_mm,
        },
        "blocks": [
            {
                "layer_id": blk.layer_id,
                "color_hex": blk.color_hex,
                "thread_code": blk.thread_code,
                "thread_name": blk.thread_name,
                "stitch_count": blk.stitch_count,
                "stitch_mode": blk.stitch_mode,
                "points": [[round(x, 2), round(y, 2), k, role] for x, y, k, role in blk.points],
            }
            for blk in result.blocks
        ],
    }
