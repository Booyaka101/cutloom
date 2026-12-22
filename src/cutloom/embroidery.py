"""Embroidery digitizer v2: underlay, pull comp, lock stitches, score paths, and PES/DST export."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

import pyembroidery
from shapely.affinity import rotate as shp_rotate
from shapely.geometry import GeometryCollection, LineString, MultiLineString, Polygon

from cutloom.cam.cutprep import CutLayer, CutPrepResult, prepare_cut
from cutloom.cam.palettes import snap_color_to_palette

# pyembroidery uses 0.1 mm internal units; hardware limits jump/stitch steps <= 12.1 mm.
UNITS_PER_MM = 10.0
HARD_MAX_STEP_MM = 11.5
_MIN_UNDERLAY_AREA_MM2 = 2.0


@dataclass(frozen=True)
class StitchBlockPreview:
    """Stitch path data in mm coordinates for UI Canvas simulation."""

    layer_id: str
    color_hex: str
    thread_code: str
    thread_name: str
    stitch_count: int
    points: tuple[tuple[float, float, str, str], ...]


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
    row_spacing_mm: float = 0.40,
    stitch_length_mm: float = 3.5,
    fill_angle_deg: float = 45.0,
    trim_jump_mm: float = 2.0,
    include_perimeter: bool = True,
    thread_palette: str | None = None,
    underlay: bool = True,
    pull_comp_mm: float = 0.0,
    lock_stitches: bool = True,
    score_paths: Sequence[Sequence[tuple[float, float]]] = (),
    score_stitch_type: str = "run",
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
    total_travel_mm = 0.0
    max_step = 0.0
    last_u: tuple[int, int] | None = None
    last_mm_pos: tuple[float, float] | None = None

    for idx, layer in enumerate(layers):
        layer_angle = angle_cycle[idx % len(angle_cycle)]
        # Apply optional pull compensation uniformly so circles stay round.
        polys: list[Polygon] = []
        for p in layer.polygons:
            if pull_comp_mm > 0.0:
                bp = p.buffer(pull_comp_mm, join_style="round", quad_segs=16)
                if isinstance(bp, Polygon) and bp.area > 0.05:
                    polys.append(bp)
            else:
                polys.append(p)

        ordered_polys = _order_polygons_nearest(polys, last_mm_pos)
        layer_cmds: list[tuple[float, float, str, str]] = []
        cur_pos = last_mm_pos
        for p_idx, poly in enumerate(ordered_polys):
            if p_idx > 0 and layer_cmds and cur_pos is not None:
                dist_next = math.hypot(poly.centroid.x - cur_pos[0], poly.centroid.y - cur_pos[1])
                if dist_next > trim_jump_mm:
                    if lock_stitches:
                        _emit_lock_tie(layer_cmds, cur_pos, (1.0, 0.0))
                    layer_cmds.append((cur_pos[0], cur_pos[1], "TRIM", "lock"))
            poly_cmds, cur_pos = _tatami_polygon_stitches(
                poly,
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

        total_trims += b_trims
        total_jumps += b_jumps
        total_stitches += b_stitches
        total_underlay += sum(1 for _, _, k, role in preview_pts if k == "STITCH" and role == "underlay")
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
        travel_distance_mm=round(total_travel_mm, 2),
    )
    return EmbroideryResult(pattern=pattern, stats=stats, blocks=tuple(blocks))


def svg_to_embroidery(
    svg_text: str,
    *,
    width_mm: float = 100.0,
    num_colors: int | None = 6,
    palette: str | None = "dmc",
    row_spacing_mm: float = 0.40,
    stitch_length_mm: float = 3.5,
    fill_angle_deg: float = 45.0,
    trim_jump_mm: float = 2.0,
    include_perimeter: bool = True,
    underlay: bool = True,
    pull_comp_mm: float = 0.0,
    lock_stitches: bool = True,
    score_strokes: bool = False,
    score_stitch_type: str = "run",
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
    )
    return cut_res, emb_res


def write_embroidery_files(
    result: EmbroideryResult,
    pes_path: str | Path | None = None,
    dst_path: str | Path | None = None,
) -> list[Path]:
    """Write .pes and/or .dst embroidery files using pyembroidery."""
    written: list[Path] = []
    if pes_path is not None:
        out = Path(pes_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        pyembroidery.write_pes(result.pattern, str(out))
        written.append(out)
    if dst_path is not None:
        out = Path(dst_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        pyembroidery.write_dst(result.pattern, str(out))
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
            "travel_distance_mm": st.travel_distance_mm,
        },
        "blocks": [
            {
                "layer_id": blk.layer_id,
                "color_hex": blk.color_hex,
                "thread_code": blk.thread_code,
                "thread_name": blk.thread_name,
                "stitch_count": blk.stitch_count,
                "points": [[round(x, 2), round(y, 2), k, role] for x, y, k, role in blk.points],
            }
            for blk in result.blocks
        ],
    }
