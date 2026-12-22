"""2D CAM cut-prep geometry engine built on svgpathtools and Shapely 2.x."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
import hashlib
import inspect
import logging
import math
import re
from typing import Any

_logger = logging.getLogger(__name__)

from lxml import etree
import numpy as np
from PIL import ImageColor
from shapely import affinity, make_valid, unary_union
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
    Polygon,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize
from svgpathtools import Arc, CubicBezier, Line, Path as SvgPath, QuadraticBezier, parse_path

from cutloom.cam.palettes import snap_color_to_palette, srgb_to_lab
from cutloom.svg.sanitize import sanitize_svg

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

_SKIP_TAGS = {
    "defs",
    "clippath",
    "mask",
    "pattern",
    "symbol",
    "lineargradient",
    "radialgradient",
    "style",
    "title",
    "desc",
    "metadata",
    "filter",
    "script",
    "stop",
}

_LENGTH_UNITS_TO_PX = {
    "": 1.0,
    "px": 1.0,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
    "in": 96.0,
    "mm": 96.0 / 25.4,
    "cm": 96.0 / 2.54,
}

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_URL_RE = re.compile(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)")
_UNIT_RE = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$")
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3,8})$")
_RGB_FUNC_RE = re.compile(r"^rgba?\(\s*([^)]+)\s*\)$")
_MIN_AREA_MM2 = 1e-9
_OVERLAP_EPS_MM2 = 1e-7
_VALID_MODES = {"punch-through", "layered"}


@dataclass
class CutLayer:
    """Single color-grouped cut layer in millimeter coordinates."""

    id: str
    name: str
    color_hex: str
    polygons: list[Polygon]
    area_mm2: float
    node_count: int
    bbox_mm: tuple[float, float, float, float] | None = None
    is_backing: bool = False


@dataclass
class SliverWarning:
    """Warning for a polygon fragment thinner than the minimum cuttable width."""

    layer_id: str
    polygon_index: int
    area_mm2: float
    min_dim_mm: float
    bbox_mm: tuple[float, float, float, float]
    id: str = ""
    center_mm: tuple[float, float] = (0.0, 0.0)


@dataclass
class ScorePath:
    """Single-line open or stroked path preserved for laser scoring / pen plotting."""

    id: str
    color_hex: str
    points: list[tuple[float, float]]
    closed: bool
    stroke_width_mm: float
    length_mm: float


@dataclass
class CutPrepResult:
    """Processed multi-layer cut-ready geometry in millimeters."""

    layers: list[CutLayer]
    width_mm: float
    height_mm: float
    mode: str
    overlap_area_mm2: float
    slivers: list[SliverWarning]
    node_count: int
    registration_marks: bool
    weeding_box: bool
    text_elements_skipped: int = 0
    score_paths: list[ScorePath] = field(default_factory=list)
    raw_node_count: int = 0
    palette_name: str | None = None
    palette_matches: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    sanitize_report: Any = None
    mirror_x: bool = False
    rotate_deg: int = 0
    backing_layer_id: str | None = None
    score_paths_mm: tuple[tuple[tuple[float, float], ...], ...] = ()


@dataclass
class _GradientDef:
    kind: str  # "linear" | "radial"
    units: str  # "objectBoundingBox" | "userSpaceOnUse"
    stops: list[tuple[float, tuple[int, int, int]]]
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 1.0
    y2: float = 0.0
    cx: float = 0.5
    cy: float = 0.5
    r: float = 0.5

    def average_hex(self) -> str:
        if not self.stops:
            return "#000000"
        avg_r = round(sum(c[0] for _, c in self.stops) / len(self.stops))
        avg_g = round(sum(c[1] for _, c in self.stops) / len(self.stops))
        avg_b = round(sum(c[2] for _, c in self.stops) / len(self.stops))
        return _rgb_to_hex(avg_r, avg_g, avg_b)

    def sample_hex(self, t: float) -> str:
        if not self.stops:
            return "#000000"
        clamped = max(0.0, min(1.0, float(t)))
        if clamped <= self.stops[0][0]:
            return _rgb_to_hex(*self.stops[0][1])
        if clamped >= self.stops[-1][0]:
            return _rgb_to_hex(*self.stops[-1][1])
        for i in range(len(self.stops) - 1):
            t0, c0 = self.stops[i]
            t1, c1 = self.stops[i + 1]
            if t0 <= clamped <= t1:
                span = t1 - t0
                u = (clamped - t0) / span if span > 1e-9 else 0.0
                r = round(c0[0] + (c1[0] - c0[0]) * u)
                g = round(c0[1] + (c1[1] - c0[1]) * u)
                b = round(c0[2] + (c1[2] - c0[2]) * u)
                return _rgb_to_hex(r, g, b)
        return _rgb_to_hex(*self.stops[-1][1])


def _local_tag(elem: etree._Element) -> str:
    tag = elem.tag
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _parse_length(value: str | None) -> float | None:
    if not value:
        return None
    match = _UNIT_RE.match(value)
    if not match:
        return None
    num = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "%":
        return None
    return num * _LENGTH_UNITS_TO_PX.get(unit, 1.0)


def _parse_coord(value: str | None, default: float) -> float:
    if not value:
        return default
    raw = value.strip()
    if raw.endswith("%"):
        try:
            return float(raw[:-1]) / 100.0
        except ValueError:
            return default
    try:
        return float(raw)
    except ValueError:
        return default


def _parse_style(style_attr: str | None) -> dict[str, str]:
    props: dict[str, str] = {}
    if not style_attr:
        return props
    for item in style_attr.split(";"):
        if ":" not in item:
            continue
        k, v = item.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k:
            props[k] = v
    return props


def _get_prop(
    elem: etree._Element,
    style: dict[str, str],
    name: str,
    inherited: dict[str, str],
) -> str | None:
    if name in style:
        return style[name]
    attr = elem.get(name)
    if attr is not None:
        return attr.strip()
    return inherited.get(name)


def _identity_matrix() -> np.ndarray:
    return np.eye(3, dtype=np.float64)


def _parse_transform(transform_str: str | None) -> np.ndarray:
    mat = _identity_matrix()
    if not transform_str:
        return mat
    for match in _TRANSFORM_RE.finditer(transform_str):
        op = match.group(1).lower()
        vals = [float(v) for v in _NUM_RE.findall(match.group(2))]
        t = _identity_matrix()
        if op == "matrix" and len(vals) >= 6:
            a, b, c, d, e, f = vals[:6]
            t = np.array([[a, c, e], [b, d, f], [0.0, 0.0, 1.0]], dtype=np.float64)
        elif op == "translate" and len(vals) >= 1:
            t[0, 2] = vals[0]
            t[1, 2] = vals[1] if len(vals) >= 2 else 0.0
        elif op == "scale" and len(vals) >= 1:
            sx = vals[0]
            sy = vals[1] if len(vals) >= 2 else sx
            t[0, 0] = sx
            t[1, 1] = sy
        elif op == "rotate" and len(vals) >= 1:
            rad = math.radians(vals[0])
            cos_a, sin_a = math.cos(rad), math.sin(rad)
            rot = np.array(
                [[cos_a, -sin_a, 0.0], [sin_a, cos_a, 0.0], [0.0, 0.0, 1.0]],
                dtype=np.float64,
            )
            if len(vals) >= 3:
                cx, cy = vals[1], vals[2]
                pre = np.array([[1.0, 0.0, cx], [0.0, 1.0, cy], [0.0, 0.0, 1.0]])
                post = np.array([[1.0, 0.0, -cx], [0.0, 1.0, -cy], [0.0, 0.0, 1.0]])
                t = pre @ rot @ post
            else:
                t = rot
        elif op == "skewx" and len(vals) >= 1:
            t[0, 1] = math.tan(math.radians(vals[0]))
        elif op == "skewy" and len(vals) >= 1:
            t[1, 0] = math.tan(math.radians(vals[0]))
        mat = mat @ t
    return mat


def _apply_matrix(mat: np.ndarray, x: float, y: float) -> tuple[float, float]:
    return (
        float(mat[0, 0] * x + mat[0, 1] * y + mat[0, 2]),
        float(mat[1, 0] * x + mat[1, 1] * y + mat[1, 2]),
    )


def _hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    s = color_hex.lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _parse_rgb_channel(token: str) -> int:
    t = token.strip()
    if t.endswith("%"):
        return max(0, min(255, round(float(t[:-1]) * 2.55)))
    return max(0, min(255, round(float(t))))


def _parse_alpha(token: str) -> float:
    t = token.strip()
    if t.endswith("%"):
        return max(0.0, min(1.0, float(t[:-1]) / 100.0))
    return max(0.0, min(1.0, float(t)))


def _parse_rgb_func(low: str) -> tuple[bool, str | None]:
    """Parse CSS rgb()/rgba() with integer, percentage, and float/percentage alpha."""
    m = _RGB_FUNC_RE.match(low)
    if not m:
        return (False, None)
    body = m.group(1).strip()
    alpha: float | None = None
    if "/" in body:
        rgb_part, alpha_part = body.split("/", 1)
        alpha_str = alpha_part.strip()
        channels = [p for p in re.split(r"[\s,]+", rgb_part.strip()) if p]
    else:
        parts = [p for p in re.split(r"[\s,]+", body) if p]
        channels = parts[:3]
        alpha_str = parts[3] if len(parts) >= 4 else None
    if len(channels) != 3:
        return (True, "#000000")
    try:
        r, g, b = (_parse_rgb_channel(c) for c in channels)
        if alpha_str is not None:
            alpha = _parse_alpha(alpha_str)
    except ValueError:
        return (True, "#000000")
    if alpha is not None and alpha <= 0.0:
        return (True, None)
    return (True, _rgb_to_hex(r, g, b))


def _parse_color_to_hex(
    value: str | None,
    gradients: dict[str, _GradientDef],
) -> str | None:
    if not value:
        return "#000000"
    raw = value.strip()
    low = raw.lower()
    if low in {"none", "transparent"}:
        return None
    if low in {"currentcolor", "inherit"}:
        return "#000000"
    url_match = _URL_RE.search(raw)
    if url_match:
        ref_id = url_match.group(1)
        gdef = gradients.get(ref_id)
        return gdef.average_hex() if gdef is not None else "#000000"
    hex_match = _HEX_RE.match(low)
    if hex_match:
        h = hex_match.group(1)
        if len(h) == 3:
            return f"#{h[0]*2}{h[1]*2}{h[2]*2}"
        if len(h) == 4:
            if h[3] == "0":
                return None
            return f"#{h[0]*2}{h[1]*2}{h[2]*2}"
        if len(h) == 6:
            return f"#{h}"
        if len(h) == 8:
            if int(h[6:8], 16) == 0:
                return None
            return f"#{h[:6]}"
    matched_rgb, rgb_result = _parse_rgb_func(low)
    if matched_rgb:
        return rgb_result
    try:
        rgba = ImageColor.getrgb(low)
        if len(rgba) == 4 and rgba[3] == 0:
            return None
        return _rgb_to_hex(rgba[0], rgba[1], rgba[2])
    except ValueError:
        return "#000000"


def _collect_gradients(root: etree._Element) -> dict[str, _GradientDef]:
    raw_defs: dict[str, tuple[_GradientDef, str | None]] = {}
    for elem in root.iter():
        tag = _local_tag(elem)
        if tag not in {"lineargradient", "radialgradient"}:
            continue
        gid = elem.get("id")
        if not gid:
            continue
        stops: list[tuple[float, tuple[int, int, int]]] = []
        stop_children = [ch for ch in elem if _local_tag(ch) == "stop"]
        for s_idx, child in enumerate(stop_children):
            style = _parse_style(child.get("style"))
            sc = style.get("stop-color") or child.get("stop-color")
            parsed = _parse_color_to_hex(sc, {}) if sc else "#000000"
            if parsed is None:
                continue
            off_raw = style.get("offset") or child.get("offset")
            default_off = s_idx / max(len(stop_children) - 1, 1)
            offset = max(0.0, min(1.0, _parse_coord(off_raw, default_off)))
            stops.append((offset, _hex_to_rgb(parsed)))
        stops.sort(key=lambda item: item[0])
        href = elem.get(f"{{{XLINK_NS}}}href") or elem.get("href")
        ref = href.lstrip("#") if href and href.startswith("#") else None
        kind = "linear" if tag == "lineargradient" else "radial"
        units = (elem.get("gradientUnits") or "objectBoundingBox").strip()
        gdef = _GradientDef(
            kind=kind,
            units=units,
            stops=stops,
            x1=_parse_coord(elem.get("x1"), 0.0),
            y1=_parse_coord(elem.get("y1"), 0.0),
            x2=_parse_coord(elem.get("x2"), 1.0),
            y2=_parse_coord(elem.get("y2"), 0.0),
            cx=_parse_coord(elem.get("cx"), 0.5),
            cy=_parse_coord(elem.get("cy"), 0.5),
            r=_parse_coord(elem.get("r"), 0.5),
        )
        raw_defs[gid] = (gdef, ref)

    resolved: dict[str, _GradientDef] = {}
    for gid, (gdef, _ref) in raw_defs.items():
        seen: set[str] = set()
        curr: str | None = gid
        stops = gdef.stops
        while not stops and curr and curr not in seen and curr in raw_defs:
            seen.add(curr)
            candidate, ref = raw_defs[curr]
            if candidate.stops:
                stops = candidate.stops
                break
            curr = ref
        resolved[gid] = _GradientDef(
            kind=gdef.kind,
            units=gdef.units,
            stops=stops,
            x1=gdef.x1,
            y1=gdef.y1,
            x2=gdef.x2,
            y2=gdef.y2,
            cx=gdef.cx,
            cy=gdef.cy,
            r=gdef.r,
        )
    return resolved


def _parse_float_safe(value: str | None, default: float = 1.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _extract_polygons(geom: BaseGeometry | None, min_area: float = 0.0) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > min_area else []
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        out: list[Polygon] = []
        for part in geom.geoms:
            out.extend(_extract_polygons(part, min_area=min_area))
        return out
    return []


def _clean_geometry(geom: BaseGeometry | None, min_area: float = 0.0) -> BaseGeometry:
    if geom is None or geom.is_empty:
        return GeometryCollection()
    if not geom.is_valid:
        geom = make_valid(geom)
    polys = _extract_polygons(geom, min_area=min_area)
    if not polys:
        return GeometryCollection()
    if len(polys) == 1:
        return polys[0]
    merged = unary_union(polys)
    if not merged.is_valid:
        merged = make_valid(merged)
    return merged


def _flatten_subpath(
    subpath: SvgPath,
    mat: np.ndarray,
    max_step: float,
    *,
    close_dedup: bool = True,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    if len(subpath) == 0:
        return pts

    start = subpath[0].start
    pts.append(_apply_matrix(mat, start.real, start.imag))
    for seg in subpath:
        if isinstance(seg, Line):
            pts.append(_apply_matrix(mat, seg.end.real, seg.end.imag))
        elif isinstance(seg, (CubicBezier, QuadraticBezier, Arc)):
            try:
                seg_len = seg.length()
            except Exception:
                seg_len = abs(seg.end - seg.start)
            steps = max(8, min(64, int(math.ceil(seg_len / max(max_step, 1e-6)))))
            if isinstance(seg, Arc):
                steps = max(steps, 12)
            for i in range(1, steps + 1):
                p = seg.point(i / steps)
                pts.append(_apply_matrix(mat, p.real, p.imag))
        else:
            pts.append(_apply_matrix(mat, seg.end.real, seg.end.imag))

    deduped: list[tuple[float, float]] = []
    for p in pts:
        if not deduped or math.hypot(p[0] - deduped[-1][0], p[1] - deduped[-1][1]) > 1e-9:
            deduped.append(p)
    if (
        close_dedup
        and len(deduped) > 1
        and math.hypot(deduped[0][0] - deduped[-1][0], deduped[0][1] - deduped[-1][1]) <= 1e-9
    ):
        deduped.pop()
    return deduped


def _winding_number(pt: Point, ring: list[tuple[float, float]]) -> int:
    px, py = pt.x, pt.y
    wn = 0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if y1 <= py:
            if y2 > py and ((x2 - x1) * (py - y1) - (px - x1) * (y2 - y1)) > 0:
                wn += 1
        elif y2 <= py and ((x2 - x1) * (py - y1) - (px - x1) * (y2 - y1)) < 0:
            wn -= 1
    return wn


def _rings_to_geometry(
    rings: list[list[tuple[float, float]]],
    fill_rule: str,
) -> BaseGeometry | None:
    valid_ring_polys: list[Polygon] = []
    valid_rings: list[list[tuple[float, float]]] = []

    for ring in rings:
        if len(ring) < 3:
            continue
        poly = Polygon(ring)
        cleaned = _clean_geometry(poly)
        polys = _extract_polygons(cleaned)
        if not polys:
            continue
        valid_rings.append(ring)
        valid_ring_polys.append(polys[0] if len(polys) == 1 else unary_union(polys))  # type: ignore[arg-type]

    if not valid_ring_polys:
        return None
    if len(valid_ring_polys) == 1:
        return _clean_geometry(valid_ring_polys[0])

    if fill_rule == "evenodd":
        result = valid_ring_polys[0]
        for poly in valid_ring_polys[1:]:
            result = result.symmetric_difference(poly)
        return _clean_geometry(result)

    boundaries = [LineString(list(ring) + [ring[0]]) for ring in valid_rings]
    faces = list(polygonize(unary_union(boundaries)))
    if not faces:
        return _clean_geometry(unary_union(valid_ring_polys))

    kept = [
        face
        for face in faces
        if face.area > 1e-12 and sum(_winding_number(face.representative_point(), r) for r in valid_rings) != 0
    ]
    if not kept:
        return _clean_geometry(unary_union(valid_ring_polys))
    return _clean_geometry(unary_union(kept))


def _primitive_to_d(elem: etree._Element, tag: str) -> str | None:
    if tag == "path":
        return elem.get("d")
    if tag == "rect":
        x = _parse_float_safe(elem.get("x"), 0.0)
        y = _parse_float_safe(elem.get("y"), 0.0)
        w = _parse_float_safe(elem.get("width"), 0.0)
        h = _parse_float_safe(elem.get("height"), 0.0)
        if w <= 0 or h <= 0:
            return None
        return f"M {x} {y} L {x + w} {y} L {x + w} {y + h} L {x} {y + h} Z"
    if tag == "polygon":
        vals = [float(v) for v in _NUM_RE.findall(elem.get("points") or "")]
        if len(vals) < 6:
            return None
        pts = [f"{vals[i]} {vals[i+1]}" for i in range(0, len(vals) - 1, 2)]
        return "M " + " L ".join(pts) + " Z"
    if tag == "circle":
        cx = _parse_float_safe(elem.get("cx"), 0.0)
        cy = _parse_float_safe(elem.get("cy"), 0.0)
        r = _parse_float_safe(elem.get("r"), 0.0)
        if r <= 0:
            return None
        return f"M {cx - r} {cy} A {r} {r} 0 1 0 {cx + r} {cy} A {r} {r} 0 1 0 {cx - r} {cy} Z"
    if tag == "ellipse":
        cx = _parse_float_safe(elem.get("cx"), 0.0)
        cy = _parse_float_safe(elem.get("cy"), 0.0)
        rx = _parse_float_safe(elem.get("rx"), 0.0)
        ry = _parse_float_safe(elem.get("ry"), 0.0)
        if rx <= 0 or ry <= 0:
            return None
        return f"M {cx - rx} {cy} A {rx} {ry} 0 1 0 {cx + rx} {cy} A {rx} {ry} 0 1 0 {cx - rx} {cy} Z"
    return None


def _line_or_polyline_to_d(elem: etree._Element, tag: str) -> str | None:
    if tag == "line":
        x1 = _parse_float_safe(elem.get("x1"), 0.0)
        y1 = _parse_float_safe(elem.get("y1"), 0.0)
        x2 = _parse_float_safe(elem.get("x2"), 0.0)
        y2 = _parse_float_safe(elem.get("y2"), 0.0)
        return f"M {x1} {y1} L {x2} {y2}"
    if tag == "polyline":
        vals = [float(v) for v in _NUM_RE.findall(elem.get("points") or "")]
        if len(vals) < 4:
            return None
        pts = [f"{vals[i]} {vals[i+1]}" for i in range(0, len(vals) - 1, 2)]
        return "M " + " L ".join(pts)
    return None


def _stroke_fallback_geom(
    d_attr: str,
    mat: np.ndarray,
    stroke_width: float,
    max_step: float,
) -> BaseGeometry | None:
    if stroke_width <= 0:
        return None
    try:
        path = parse_path(d_attr)
    except Exception:
        return None
    lines: list[LineString] = []
    for sub in path.continuous_subpaths():
        pts = _flatten_subpath(sub, mat, max_step)
        if len(pts) >= 2:
            if sub.isclosed():
                pts = pts + [pts[0]]
            lines.append(LineString(pts))
    if not lines:
        return None
    scale_x = math.hypot(mat[0, 0], mat[1, 0])
    scale_y = math.hypot(mat[0, 1], mat[1, 1])
    eff_w = stroke_width * 0.5 * (scale_x + scale_y)
    return _clean_geometry(unary_union([ln.buffer(eff_w / 2.0, quad_segs=16) for ln in lines]))


def _slice_gradient_bands(
    geom: BaseGeometry,
    gdef: _GradientDef,
    bands: int,
    mat: np.ndarray,
) -> list[tuple[str, BaseGeometry]]:
    """Slice ``geom`` into ``bands`` solid-colored polygons sampled from ``gdef``."""
    n = max(1, int(bands))
    if n <= 1 or not gdef.stops:
        return [(gdef.average_hex(), geom)]

    minx, miny, maxx, maxy = geom.bounds
    bw = max(maxx - minx, 1e-6)
    bh = max(maxy - miny, 1e-6)
    pad = math.hypot(bw, bh) * 2.5
    results: list[tuple[str, BaseGeometry]] = []

    if gdef.kind == "linear":
        if gdef.units == "userSpaceOnUse":
            p1 = np.array(_apply_matrix(mat, gdef.x1, gdef.y1), dtype=np.float64)
            p2 = np.array(_apply_matrix(mat, gdef.x2, gdef.y2), dtype=np.float64)
        else:
            p1 = np.array([minx + gdef.x1 * bw, miny + gdef.y1 * bh], dtype=np.float64)
            p2 = np.array([minx + gdef.x2 * bw, miny + gdef.y2 * bh], dtype=np.float64)
        axis = p2 - p1
        alen = float(np.hypot(axis[0], axis[1]))
        if alen <= 1e-6:
            return [(gdef.average_hex(), geom)]
        d_vec = axis / alen
        n_vec = np.array([-d_vec[1], d_vec[0]], dtype=np.float64)

        for i in range(n):
            t0 = i / n
            t1 = (i + 1) / n
            a = p1 + d_vec * (t0 * alen)
            b = p1 + d_vec * (t1 * alen)
            if i == 0:
                a = a - d_vec * pad
            if i == n - 1:
                b = b + d_vec * pad
            strip = Polygon([a - n_vec * pad, b - n_vec * pad, b + n_vec * pad, a + n_vec * pad])
            piece = _clean_geometry(geom.intersection(strip))
            if not piece.is_empty:
                results.append((gdef.sample_hex((t0 + t1) * 0.5), piece))
        return results or [(gdef.average_hex(), geom)]

    # Radial gradient: concentric ring slices centered at (cx, cy).
    if gdef.units == "userSpaceOnUse":
        center = Point(_apply_matrix(mat, gdef.cx, gdef.cy))
        sx = math.hypot(mat[0, 0], mat[1, 0])
        sy = math.hypot(mat[0, 1], mat[1, 1])
        max_r = max(gdef.r * 0.5 * (sx + sy), 1e-6)
    else:
        center = Point(minx + gdef.cx * bw, miny + gdef.cy * bh)
        max_r = max(gdef.r * max(bw, bh), 1e-6)

    prev_disk: BaseGeometry = GeometryCollection()
    for i in range(n):
        t0 = i / n
        t1 = (i + 1) / n
        if i == n - 1:
            ring = geom.difference(prev_disk) if not prev_disk.is_empty else geom
        else:
            disk = center.buffer(t1 * max_r, quad_segs=48)
            raw_ring = disk.difference(prev_disk) if not prev_disk.is_empty else disk
            ring = geom.intersection(raw_ring)
            prev_disk = disk
        piece = _clean_geometry(ring)
        if not piece.is_empty:
            results.append((gdef.sample_hex((t0 + t1) * 0.5), piece))
    return results or [(gdef.average_hex(), geom)]


def _parse_viewbox(root: etree._Element) -> tuple[float, float, float, float] | None:
    vb = root.get("viewBox")
    if vb:
        vals = [float(v) for v in _NUM_RE.findall(vb)]
        if len(vals) == 4 and vals[2] > 0 and vals[3] > 0:
            return (vals[0], vals[1], vals[2], vals[3])
    w = _parse_length(root.get("width"))
    h = _parse_length(root.get("height"))
    if w and h and w > 0 and h > 0:
        return (0.0, 0.0, w, h)
    return None


def _extract_score_strokes_from_svg(
    svg_text: str,
) -> tuple[str, list[tuple[str, list[tuple[float, float]], bool, float]]]:
    """Pull open/stroked centerline paths out before sanitize_svg expands them into ribbons.

    Returns ``(svg_without_score_elements, [(color_hex, pts_svg, closed, stroke_w_svg), ...])``.
    """
    parser = etree.XMLParser(recover=True, huge_tree=True)
    try:
        root = etree.fromstring(svg_text.encode("utf-8"), parser=parser)
    except Exception:
        return (svg_text, [])
    if root is None:
        return (svg_text, [])

    vb = _parse_viewbox(root)
    max_step = max(vb[2], vb[3]) / 512.0 if vb else 1.0
    gradients = _collect_gradients(root)
    extracted: list[tuple[str, list[tuple[float, float]], bool, float]] = []
    to_remove: list[etree._Element] = []

    def walk(elem: etree._Element, parent_mat: np.ndarray, inherited: dict[str, str]) -> None:
        tag = _local_tag(elem)
        if tag in _SKIP_TAGS or not tag:
            return
        style = _parse_style(elem.get("style"))
        display = _get_prop(elem, style, "display", {})
        if display and display.lower() == "none":
            return
        visibility = _get_prop(elem, style, "visibility", inherited)
        opacity = _parse_float_safe(_get_prop(elem, style, "opacity", {}), 1.0)
        if opacity <= 0.0:
            return

        mat = parent_mat @ _parse_transform(elem.get("transform"))
        new_inh = dict(inherited)
        for prop in ("fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "visibility"):
            val = style.get(prop) if prop in style else elem.get(prop)
            if val is not None:
                new_inh[prop] = val.strip()

        if tag in {"svg", "g", "a"}:
            for child in list(elem):
                walk(child, mat, new_inh)
            return

        if visibility and visibility.lower() in {"hidden", "collapse"}:
            return

        stroke_raw = _get_prop(elem, style, "stroke", new_inh)
        stroke_hex = _parse_color_to_hex(stroke_raw, gradients) if stroke_raw else None
        stroke_w = _parse_length(_get_prop(elem, style, "stroke-width", new_inh)) or 0.0
        stroke_op = _parse_float_safe(_get_prop(elem, style, "stroke-opacity", new_inh), 1.0)
        if not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.0:
            return

        fill_raw = _get_prop(elem, style, "fill", new_inh)
        fill_none = fill_raw is not None and fill_raw.strip().lower() in {"none", "transparent"}
        is_score_tag = tag in {"line", "polyline"}
        d_str = _line_or_polyline_to_d(elem, tag) if is_score_tag else elem.get("d")
        if not d_str or (not is_score_tag and not (tag == "path" and fill_none)):
            return

        try:
            svg_path = parse_path(d_str)
        except Exception:
            return
        subpaths = svg_path.continuous_subpaths()
        if not (is_score_tag or (tag == "path" and fill_none)):
            return

        sx = math.hypot(mat[0, 0], mat[1, 0])
        sy = math.hypot(mat[0, 1], mat[1, 1])
        eff_sw = stroke_w * 0.5 * (sx + sy)
        found_any = False
        for sub in subpaths:
            is_closed = bool(sub.isclosed())
            pts = _flatten_subpath(sub, mat, max_step, close_dedup=is_closed)
            if len(pts) >= 2:
                extracted.append((stroke_hex, pts, is_closed, eff_sw))
                found_any = True
        if found_any:
            to_remove.append(elem)

    walk(root, _identity_matrix(), {})
    for elem in to_remove:
        parent = elem.getparent()
        if parent is not None:
            parent.remove(elem)
    if not to_remove:
        return (svg_text, [])
    return (etree.tostring(root, encoding="unicode"), extracted)


def _collect_elements(
    elem: etree._Element,
    parent_mat: np.ndarray,
    inherited: dict[str, str],
    gradients: dict[str, _GradientDef],
    max_step: float,
    out: list[tuple[str, BaseGeometry]],
    stats: dict[str, int] | None = None,
    *,
    gradient_bands: int = 1,
    score_strokes: bool = False,
    score_out: list[tuple[str, list[tuple[float, float]], bool, float]] | None = None,
) -> None:
    tag = _local_tag(elem)
    if tag in _SKIP_TAGS or not tag:
        return

    style = _parse_style(elem.get("style"))
    display = _get_prop(elem, style, "display", {})
    if display and display.lower() == "none":
        return

    visibility = _get_prop(elem, style, "visibility", inherited)
    opacity = _parse_float_safe(_get_prop(elem, style, "opacity", {}), 1.0)
    if opacity <= 0.0:
        return

    if tag == "text":
        if stats is not None and (not visibility or visibility.lower() not in {"hidden", "collapse"}):
            stats["text_elements_skipped"] = stats.get("text_elements_skipped", 0) + 1
        return

    mat = parent_mat @ _parse_transform(elem.get("transform"))
    new_inherited = dict(inherited)
    for prop in ("fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "visibility"):
        val = style.get(prop) if prop in style else elem.get(prop)
        if val is not None:
            new_inherited[prop] = val.strip()

    if tag in {"svg", "g", "a"}:
        if tag == "svg" and elem.getparent() is not None:
            tx = _parse_length(elem.get("x")) or 0.0
            ty = _parse_length(elem.get("y")) or 0.0
            if tx or ty:
                shift = _identity_matrix()
                shift[0, 2] = tx
                shift[1, 2] = ty
                mat = mat @ shift
        for child in elem:
            _collect_elements(
                child,
                mat,
                new_inherited,
                gradients,
                max_step,
                out,
                stats,
                gradient_bands=gradient_bands,
                score_strokes=score_strokes,
                score_out=score_out,
            )
        return

    if visibility and visibility.lower() in {"hidden", "collapse"}:
        return

    d_attr = _primitive_to_d(elem, tag)
    if not d_attr:
        if tag in {"polyline", "line"}:
            stroke_raw = _get_prop(elem, style, "stroke", new_inherited)
            stroke_hex = _parse_color_to_hex(stroke_raw, gradients) if stroke_raw else None
            stroke_w = _parse_length(_get_prop(elem, style, "stroke-width", new_inherited)) or 1.0
            d_line = _line_or_polyline_to_d(elem, tag)
            if stroke_hex and stroke_w > 0 and d_line:
                if score_strokes and score_out is not None:
                    try:
                        sub_p = parse_path(d_line)
                        for sub in sub_p.continuous_subpaths():
                            pts = _flatten_subpath(sub, mat, max_step, close_dedup=False)
                            if len(pts) >= 2:
                                score_out.append((stroke_hex, pts, False, stroke_w))
                    except Exception as exc:
                        _logger.debug("Skipping unparseable score line/polyline: %s", exc)
                else:
                    sg = _stroke_fallback_geom(d_line, mat, stroke_w, max_step)
                    if sg is not None and not sg.is_empty:
                        out.append((stroke_hex, sg))
        return

    fill_raw = _get_prop(elem, style, "fill", new_inherited)
    fill_hex = _parse_color_to_hex(fill_raw, gradients)
    fill_opacity = _parse_float_safe(_get_prop(elem, style, "fill-opacity", new_inherited), 1.0)
    fill_rule = (_get_prop(elem, style, "fill-rule", new_inherited) or "nonzero").lower()

    if fill_hex is not None and fill_opacity > 0.0:
        try:
            svg_path = parse_path(d_attr)
        except Exception:
            return
        subpaths = svg_path.continuous_subpaths()
        rings = [_flatten_subpath(sp, mat, max_step) for sp in subpaths]
        geom = _rings_to_geometry(rings, fill_rule=fill_rule)
        if geom is not None and not geom.is_empty:
            url_match = _URL_RE.search(fill_raw or "") if fill_raw else None
            gdef = gradients.get(url_match.group(1)) if url_match else None
            if gradient_bands > 1 and gdef is not None and len(gdef.stops) >= 2:
                out.extend(_slice_gradient_bands(geom, gdef, gradient_bands, mat))
            else:
                out.append((fill_hex, geom))

    stroke_raw = _get_prop(elem, style, "stroke", new_inherited)
    stroke_opacity = _parse_float_safe(_get_prop(elem, style, "stroke-opacity", new_inherited), 1.0)
    stroke_w = _parse_length(_get_prop(elem, style, "stroke-width", new_inherited)) or 0.0
    if stroke_raw and stroke_opacity > 0.0 and stroke_w > 0.0:
        stroke_hex = _parse_color_to_hex(stroke_raw, gradients)
        if stroke_hex is not None:
            if score_strokes and score_out is not None and fill_hex is None:
                try:
                    sub_p = parse_path(d_attr)
                    for sub in sub_p.continuous_subpaths():
                        is_closed = bool(sub.isclosed())
                        pts = _flatten_subpath(sub, mat, max_step, close_dedup=is_closed)
                        if len(pts) >= 2:
                            score_out.append((stroke_hex, pts, is_closed, stroke_w))
                except Exception as exc:
                    _logger.debug("Skipping unparseable score path: %s", exc)
            else:
                sg = _stroke_fallback_geom(d_attr, mat, stroke_w, max_step)
                if sg is not None and not sg.is_empty:
                    out.append((stroke_hex, sg))


def _quantize_colors_lab(
    elements: list[tuple[str, BaseGeometry]],
    num_colors: int,
) -> list[tuple[str, BaseGeometry]]:
    area_by_color: dict[str, float] = {}
    for color, geom in elements:
        area_by_color[color] = area_by_color.get(color, 0.0) + float(geom.area)

    unique_colors = list(area_by_color.keys())
    if num_colors <= 0 or len(unique_colors) <= num_colors:
        return elements

    rgb = np.array([_hex_to_rgb(c) for c in unique_colors], dtype=np.float64)
    weights = np.array([max(area_by_color[c], 1e-9) for c in unique_colors], dtype=np.float64)
    lab = srgb_to_lab(rgb)

    k = min(num_colors, len(unique_colors))
    centers = np.empty((k, 3), dtype=np.float64)
    centers[0] = lab[int(np.argmax(weights))]
    for ci in range(1, k):
        dists = np.min(np.sum((lab[:, None, :] - centers[None, :ci, :]) ** 2, axis=2), axis=1)
        centers[ci] = lab[int(np.argmax(dists * weights))]

    labels = np.zeros(len(unique_colors), dtype=np.int64)
    for _ in range(30):
        dists = np.sum((lab[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for ci in range(k):
            mask = labels == ci
            if np.any(mask):
                w = weights[mask]
                centers[ci] = np.sum(lab[mask] * w[:, None], axis=0) / np.sum(w)

    cluster_hex: dict[int, str] = {}
    for ci in range(k):
        idxs = np.where(labels == ci)[0]
        if len(idxs) > 0:
            cluster_hex[ci] = unique_colors[int(max(idxs, key=lambda idx: weights[idx]))]

    color_map = {unique_colors[i]: cluster_hex[int(labels[i])] for i in range(len(unique_colors))}
    return [(color_map[c], g) for c, g in elements]


def _polygon_node_count(poly: Polygon) -> int:
    total = max(0, len(poly.exterior.coords) - 1)
    for interior in poly.interiors:
        total += max(0, len(interior.coords) - 1)
    return total


def _min_rotated_dim(poly: Polygon) -> float:
    mrr = poly.minimum_rotated_rectangle
    if not isinstance(mrr, Polygon):
        minx, miny, maxx, maxy = poly.bounds
        return min(maxx - minx, maxy - miny)
    coords = list(mrr.exterior.coords)
    if len(coords) < 4:
        minx, miny, maxx, maxy = poly.bounds
        return min(maxx - minx, maxy - miny)
    e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
    e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
    return min(e1, e2)


def _polygon_min_dim_mm(poly: Polygon) -> float:
    minx, miny, maxx, maxy = poly.bounds
    bbox_min = min(maxx - minx, maxy - miny)
    mrr_min = _min_rotated_dim(poly)
    perim = max(poly.length, 1e-9)
    factor = 2.0 if len(poly.interiors) > 0 else 4.0
    hydraulic = factor * poly.area / perim
    return float(min(bbox_min, mrr_min, hydraulic))


def _polygon_center_mm(poly: Polygon) -> tuple[float, float]:
    c = poly.centroid
    return (float(c.x), float(c.y))


def _make_sliver_id(color_hex: str, poly: Polygon) -> str:
    cx, cy = _polygon_center_mm(poly)
    sig = f"{color_hex.lower()}|{cx:.2f}|{cy:.2f}|{poly.area:.2f}"
    digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:8]
    return f"slv-{color_hex.lstrip('#').lower()}-{digest}"


def _pairwise_overlap_area(layers: Iterable[CutLayer]) -> float:
    layer_geoms = [
        unary_union(layer.polygons) if len(layer.polygons) > 1 else layer.polygons[0]
        for layer in layers
        if layer.polygons
    ]
    total = 0.0
    for i in range(len(layer_geoms)):
        for j in range(i + 1, len(layer_geoms)):
            inter = layer_geoms[i].intersection(layer_geoms[j])
            if not inter.is_empty:
                total += float(inter.area)
    return 0.0 if total < _OVERLAP_EPS_MM2 else total


def _make_layer_id(index: int, color_hex: str) -> str:
    return f"layer-{index:02d}-{color_hex.lstrip('#').lower()}"


def _validate_hex_color(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a hex color string like '#rrggbb'")
    raw = value.strip().lower()
    m = _HEX_RE.match(raw)
    if not m:
        raise ValueError(f"Invalid hex color for {label}: {value!r}")
    h = m.group(1)
    if len(h) == 3:
        return f"#{h[0]*2}{h[1]*2}{h[2]*2}"
    if len(h) == 6:
        return f"#{h}"
    raise ValueError(f"Invalid hex color for {label}: {value!r}")


def _layer_bbox_mm(layer: CutLayer) -> tuple[float, float, float, float] | None:
    if not layer.polygons:
        return None
    bs = [p.bounds for p in layer.polygons]
    return (
        float(min(b[0] for b in bs)),
        float(min(b[1] for b in bs)),
        float(max(b[2] for b in bs)),
        float(max(b[3] for b in bs)),
    )


def _apply_layer_merges(
    layers: list[CutLayer],
    slivers: list[SliverWarning],
    merge_layer_groups: Sequence[Sequence[str]],
    *,
    mode: str,
) -> tuple[list[CutLayer], list[SliverWarning]]:
    id_remap: dict[str, str] = {}
    for group in merge_layer_groups:
        ids = [str(g) for g in group if g]
        if len(ids) < 2:
            continue
        by_id = {lyr.id: lyr for lyr in layers}
        present = [by_id[lid] for lid in ids if lid in by_id]
        if len(present) < 2:
            continue
        target = present[0]
        drop_set = {lyr.id for lyr in present[1:]}
        combined_polys: list[Polygon] = list(target.polygons)
        for src in present[1:]:
            combined_polys.extend(src.polygons)
            id_remap[src.id] = target.id
        merged = _clean_geometry(unary_union(combined_polys), min_area=_MIN_AREA_MM2)
        polys = _extract_polygons(merged, min_area=_MIN_AREA_MM2)
        target.polygons = polys
        target.area_mm2 = float(sum(p.area for p in polys))
        target.node_count = int(sum(_polygon_node_count(p) for p in polys))
        layers = [lyr for lyr in layers if lyr.id not in drop_set]

    if id_remap and mode == "punch-through":
        # Re-enforce zero overlap top-down after merging layers.
        occupied: BaseGeometry = GeometryCollection()
        kept_rev: list[CutLayer] = []
        for lyr in reversed(layers):
            if lyr.is_backing:
                kept_rev.append(lyr)
                continue
            geom = _clean_geometry(unary_union(lyr.polygons), min_area=_MIN_AREA_MM2) if lyr.polygons else GeometryCollection()
            if not occupied.is_empty and not geom.is_empty:
                geom = _clean_geometry(geom.difference(occupied), min_area=_MIN_AREA_MM2)
            polys = _extract_polygons(geom, min_area=_MIN_AREA_MM2)
            if not polys:
                continue
            occupied = _clean_geometry(geom if occupied.is_empty else occupied.union(geom), min_area=_MIN_AREA_MM2)
            lyr.polygons = polys
            lyr.area_mm2 = float(sum(p.area for p in polys))
            lyr.node_count = int(sum(_polygon_node_count(p) for p in polys))
            kept_rev.append(lyr)
        layers = list(reversed(kept_rev))

    if id_remap:
        valid_ids = {lyr.id for lyr in layers}
        updated_slivers: list[SliverWarning] = []
        for s in slivers:
            mapped = id_remap.get(s.layer_id, s.layer_id)
            if mapped in valid_ids:
                s.layer_id = mapped
                updated_slivers.append(s)
        slivers = updated_slivers
    return (layers, slivers)


def _transform_point_2d(
    x: float,
    y: float,
    w: float,
    h: float,
    rotate_deg: int,
    mirror_x: bool,
) -> tuple[float, float]:
    if rotate_deg == 90:
        x, y = h - y, x
        new_w = h
    elif rotate_deg == 180:
        x, y = w - x, h - y
        new_w = w
    elif rotate_deg == 270:
        x, y = y, w - x
        new_w = h
    else:
        new_w = w
    if mirror_x:
        x = new_w - x
    return (float(x), float(y))


def _apply_canvas_transforms(
    layers: list[CutLayer],
    score_paths: list[ScorePath],
    slivers: list[SliverWarning],
    w: float,
    h: float,
    *,
    rotate_deg: int,
    mirror_x: bool,
) -> tuple[list[CutLayer], list[ScorePath], list[SliverWarning], float, float]:
    new_w, new_h = (h, w) if rotate_deg in {90, 270} else (w, h)

    def xform_ring(coords: Iterable[tuple[float, ...]]) -> list[tuple[float, float]]:
        return [_transform_point_2d(float(c[0]), float(c[1]), w, h, rotate_deg, mirror_x) for c in coords]

    for lyr in layers:
        new_polys: list[Polygon] = []
        for poly in lyr.polygons:
            ext = xform_ring(poly.exterior.coords)
            holes = [xform_ring(r.coords) for r in poly.interiors]
            tp = Polygon(ext, holes)
            cleaned = _clean_geometry(tp, min_area=_MIN_AREA_MM2)
            new_polys.extend(_extract_polygons(cleaned, min_area=_MIN_AREA_MM2))
        lyr.polygons = new_polys
        lyr.area_mm2 = float(sum(p.area for p in new_polys))
        lyr.node_count = int(sum(_polygon_node_count(p) for p in new_polys))

    new_scores: list[ScorePath] = []
    for sp in score_paths:
        pts = [_transform_point_2d(px, py, w, h, rotate_deg, mirror_x) for px, py in sp.points]
        new_scores.append(
            ScorePath(
                id=sp.id,
                color_hex=sp.color_hex,
                points=pts,
                closed=sp.closed,
                stroke_width_mm=sp.stroke_width_mm,
                length_mm=sp.length_mm,
            )
        )

    for s in slivers:
        x0, y0, x1, y1 = s.bbox_mm
        corners = [
            _transform_point_2d(x0, y0, w, h, rotate_deg, mirror_x),
            _transform_point_2d(x1, y0, w, h, rotate_deg, mirror_x),
            _transform_point_2d(x0, y1, w, h, rotate_deg, mirror_x),
            _transform_point_2d(x1, y1, w, h, rotate_deg, mirror_x),
        ]
        s.bbox_mm = (
            min(c[0] for c in corners),
            min(c[1] for c in corners),
            max(c[0] for c in corners),
            max(c[1] for c in corners),
        )
        s.center_mm = _transform_point_2d(s.center_mm[0], s.center_mm[1], w, h, rotate_deg, mirror_x)

    return (layers, new_scores, slivers, new_w, new_h)


def _scale_geom_to_mm(geom: BaseGeometry, vb_x: float, vb_y: float, scale: float) -> BaseGeometry:
    shifted = affinity.translate(geom, xoff=-vb_x, yoff=-vb_y)
    scaled = affinity.scale(shifted, xfact=scale, yfact=scale, origin=(0.0, 0.0))
    return _clean_geometry(scaled, min_area=_MIN_AREA_MM2)


def _call_sanitize(svg_text: str, *, outline_text: bool, strip_bg: bool = False) -> tuple[str, Any]:
    sig = inspect.signature(sanitize_svg)
    kwargs: dict[str, Any] = {}
    if "outline_text" in sig.parameters:
        kwargs["outline_text"] = outline_text
    if "strip_bg" in sig.parameters:
        kwargs["strip_bg"] = strip_bg
    return sanitize_svg(svg_text, **kwargs)


def _polyline_length(pts: list[tuple[float, float]], closed: bool) -> float:
    if len(pts) < 2:
        return 0.0
    total = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
    if closed:
        total += math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1])
    return float(total)


def _should_drop_polygon(
    color_hex: str,
    poly: Polygon,
    *,
    min_sliver_mm: float,
    drop_slivers: bool,
    drop_ids: set[str],
) -> bool:
    if _polygon_min_dim_mm(poly) >= min_sliver_mm:
        return False
    if drop_slivers:
        return True
    return bool(drop_ids) and _make_sliver_id(color_hex, poly) in drop_ids


def _empty_result(
    *,
    width_mm: float,
    height_mm: float,
    mode: str,
    registration_marks: bool,
    weeding_box: bool,
    text_elements_skipped: int = 0,
    score_paths: list[ScorePath] | None = None,
    palette_name: str | None = None,
    warnings: list[str] | None = None,
    sanitize_report: Any = None,
) -> CutPrepResult:
    return CutPrepResult(
        layers=[],
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        mode=mode,
        overlap_area_mm2=0.0,
        slivers=[],
        node_count=0,
        registration_marks=registration_marks,
        weeding_box=weeding_box,
        text_elements_skipped=text_elements_skipped,
        score_paths=score_paths or [],
        raw_node_count=0,
        palette_name=palette_name,
        palette_matches={},
        warnings=warnings or [],
        sanitize_report=sanitize_report,
    )


def prepare_cut(
    svg_text: str,
    *,
    width_mm: float = 80.0,
    mode: str = "punch-through",
    num_colors: int | None = None,
    min_sliver_mm: float = 1.5,
    drop_slivers: bool = False,
    drop_sliver_ids: Collection[str] | None = None,
    registration_marks: bool = False,
    weeding_box: bool = False,
    already_sanitized: bool = False,
    score_strokes: bool = False,
    palette: str | None = None,
    gradient_bands: int = 1,
    outline_text: bool = True,
    strip_bg: bool = False,
    offset_mm: float = 0.0,
    kerf_mm: float = 0.0,
    mirror_x: bool = False,
    rotate_deg: int = 0,
    exclude_layer_ids: Sequence[str] = (),
    merge_layer_groups: Sequence[Sequence[str]] = (),
    layer_color_overrides: dict[str, str] | None = None,
    layer_order: Sequence[str] = (),
    add_backing_layer: bool = False,
    backing_offset_mm: float = 2.0,
    backing_color_hex: str = "#ffffff",
) -> CutPrepResult:
    """Convert an SVG string into validated, scaled, multi-layer cut geometry."""
    if width_mm <= 0:
        raise ValueError(f"width_mm must be positive, got {width_mm}")
    if mode not in _VALID_MODES:
        raise ValueError(f"mode must be one of {sorted(_VALID_MODES)}, got {mode!r}")
    if offset_mm < 0:
        raise ValueError(f"offset_mm must be >= 0, got {offset_mm}")
    if kerf_mm < 0:
        raise ValueError(f"kerf_mm must be >= 0, got {kerf_mm}")
    if rotate_deg not in {0, 90, 180, 270}:
        raise ValueError(f"rotate_deg must be one of 0, 90, 180, 270; got {rotate_deg}")
    if backing_offset_mm < 0:
        raise ValueError(f"backing_offset_mm must be >= 0, got {backing_offset_mm}")
    norm_backing_hex = _validate_hex_color(backing_color_hex, "backing_color_hex")
    norm_overrides: dict[str, str] = {}
    if layer_color_overrides:
        for lid, hx in layer_color_overrides.items():
            norm_overrides[str(lid)] = _validate_hex_color(hx, f"layer_color_overrides[{lid!r}]")

    palette_key = palette.strip().lower() if palette and palette.strip().lower() != "none" else None
    drop_ids = set(drop_sliver_ids or ())
    warnings: list[str] = []

    raw_scores: list[tuple[str, list[tuple[float, float]], bool, float]] = []
    svg_for_sanitize = svg_text
    if score_strokes and not already_sanitized:
        svg_for_sanitize, raw_scores = _extract_score_strokes_from_svg(svg_text)

    if already_sanitized:
        sanitized_svg = svg_text
        san_report = None
    else:
        sanitized_svg, san_report = _call_sanitize(
            svg_for_sanitize,
            outline_text=outline_text,
            strip_bg=strip_bg,
        )
        san_warnings = getattr(san_report, "warnings", ())
        if san_warnings:
            warnings.extend(str(w) for w in san_warnings)

    parser = etree.XMLParser(recover=True, huge_tree=True)
    root = etree.fromstring(sanitized_svg.encode("utf-8"), parser=parser)
    if root is None:
        return _empty_result(
            width_mm=width_mm,
            height_mm=width_mm,
            mode=mode,
            registration_marks=registration_marks,
            weeding_box=weeding_box,
            palette_name=palette_key,
            warnings=warnings,
            sanitize_report=san_report,
        )

    vb = _parse_viewbox(root)
    max_step = max(vb[2], vb[3]) / 512.0 if vb else 1.0

    gradients = _collect_gradients(root)
    raw_elements: list[tuple[str, BaseGeometry]] = []
    stats: dict[str, int] = {"text_elements_skipped": 0}
    _collect_elements(
        root,
        _identity_matrix(),
        {},
        gradients,
        max_step,
        raw_elements,
        stats,
        gradient_bands=max(1, int(gradient_bands)),
        score_strokes=score_strokes,
        score_out=raw_scores,
    )
    text_skipped = int(stats["text_elements_skipped"])
    if text_skipped > 0:
        warnings.append(
            f"{text_skipped} <text> element(s) were not outlined and were skipped."
        )

    if not raw_elements and not raw_scores:
        height_mm = float(width_mm * (vb[3] / vb[2])) if vb else float(width_mm)
        return _empty_result(
            width_mm=width_mm,
            height_mm=height_mm,
            mode=mode,
            registration_marks=registration_marks,
            weeding_box=weeding_box,
            text_elements_skipped=text_skipped,
            palette_name=palette_key,
            warnings=warnings,
            sanitize_report=san_report,
        )

    if vb is None:
        geom_items = [g for _, g in raw_elements]
        if raw_scores:
            geom_items.extend(LineString(pts) for _, pts, _, _ in raw_scores if len(pts) >= 2)
        all_bounds = unary_union(geom_items).bounds
        vb_x, vb_y = all_bounds[0], all_bounds[1]
        vb_w = max(all_bounds[2] - all_bounds[0], 1.0)
        vb_h = max(all_bounds[3] - all_bounds[1], 1.0)
    else:
        vb_x, vb_y, vb_w, vb_h = vb

    scale = float(width_mm) / float(vb_w)
    height_mm = float(vb_h) * scale

    score_paths: list[ScorePath] = []
    for idx, (s_color, pts, closed, sw) in enumerate(raw_scores, start=1):
        mm_pts = [((x - vb_x) * scale, (y - vb_y) * scale) for x, y in pts]
        length_mm = _polyline_length(mm_pts, closed)
        if length_mm <= 1e-6:
            continue
        score_paths.append(
            ScorePath(
                id=f"score-{idx:02d}",
                color_hex=s_color,
                points=mm_pts,
                closed=closed,
                stroke_width_mm=float(sw * scale),
                length_mm=length_mm,
            )
        )

    scaled_elements: list[tuple[str, BaseGeometry]] = []
    for color, geom in raw_elements:
        sg = _scale_geom_to_mm(geom, vb_x, vb_y, scale)
        if not sg.is_empty:
            scaled_elements.append((color, sg))

    if num_colors is not None:
        scaled_elements = _quantize_colors_lab(scaled_elements, num_colors)

    swatch_by_color: dict[str, dict[str, Any]] = {}
    if palette_key is not None:
        remapped: list[tuple[str, BaseGeometry]] = []
        for color, geom in scaled_elements:
            match = snap_color_to_palette(color, palette_key)
            snapped_hex = match["hex"].lower()
            swatch_by_color.setdefault(snapped_hex, match)
            remapped.append((snapped_hex, geom))
        scaled_elements = remapped

    # Pre-filter dropped slivers BEFORE top-down punch-through subtraction so
    # dropping a speck or upper sliver heals the lower layer underneath.
    if (drop_slivers or drop_ids) and mode == "punch-through":
        filtered_elements: list[tuple[str, BaseGeometry]] = []
        for color, geom in scaled_elements:
            kept = [
                p
                for p in _extract_polygons(geom, min_area=_MIN_AREA_MM2)
                if not _should_drop_polygon(
                    color, p, min_sliver_mm=min_sliver_mm, drop_slivers=drop_slivers, drop_ids=drop_ids
                )
            ]
            if kept:
                cleaned = kept[0] if len(kept) == 1 else _clean_geometry(unary_union(kept), min_area=_MIN_AREA_MM2)
                filtered_elements.append((color, cleaned))
        scaled_elements = filtered_elements

    paint_order: list[str] = []
    for color, _ in scaled_elements:
        if color not in paint_order:
            paint_order.append(color)

    grouped: dict[str, list[BaseGeometry]] = {c: [] for c in paint_order}
    if mode == "punch-through":
        covered: BaseGeometry = GeometryCollection()
        for color, geom in reversed(scaled_elements):
            visible = geom.difference(covered) if not covered.is_empty else geom
            visible = _clean_geometry(visible, min_area=_MIN_AREA_MM2)
            if not visible.is_empty:
                grouped[color].append(visible)
            covered = _clean_geometry(geom if covered.is_empty else covered.union(geom), min_area=_MIN_AREA_MM2)
    else:
        for color, geom in scaled_elements:
            grouped[color].append(geom)

    ordered_colors = list(reversed(paint_order)) if mode == "punch-through" else paint_order
    occupied: BaseGeometry = GeometryCollection()
    built_layers: list[CutLayer] = []

    for color in ordered_colors:
        parts = grouped[color]
        if not parts:
            continue
        merged = _clean_geometry(unary_union(parts), min_area=_MIN_AREA_MM2)
        if mode == "punch-through" and not occupied.is_empty and not merged.is_empty:
            merged = _clean_geometry(merged.difference(occupied), min_area=_MIN_AREA_MM2)
        polys = _extract_polygons(merged, min_area=_MIN_AREA_MM2)
        if (drop_slivers or drop_ids) and mode == "punch-through":
            polys = [
                p
                for p in polys
                if not _should_drop_polygon(
                    color, p, min_sliver_mm=min_sliver_mm, drop_slivers=drop_slivers, drop_ids=drop_ids
                )
            ]
        if not polys:
            continue
        if mode == "punch-through":
            kept_geom = polys[0] if len(polys) == 1 else _clean_geometry(unary_union(polys), min_area=_MIN_AREA_MM2)
            occupied = _clean_geometry(kept_geom if occupied.is_empty else occupied.union(kept_geom), min_area=_MIN_AREA_MM2)
        built_layers.append(
            CutLayer(
                id="",
                name=color.upper(),
                color_hex=color,
                polygons=polys,
                area_mm2=float(sum(p.area for p in polys)),
                node_count=int(sum(_polygon_node_count(p) for p in polys)),
            )
        )

    if mode == "punch-through":
        built_layers.reverse()

    layers: list[CutLayer] = []
    slivers: list[SliverWarning] = []
    palette_matches: dict[str, dict[str, Any]] = {}

    for idx, layer in enumerate(built_layers, start=1):
        layer.id = _make_layer_id(idx, layer.color_hex)
        kept_polys: list[Polygon] = []
        for p_idx, poly in enumerate(layer.polygons):
            min_dim = _polygon_min_dim_mm(poly)
            if min_dim < min_sliver_mm:
                if _should_drop_polygon(
                    layer.color_hex,
                    poly,
                    min_sliver_mm=min_sliver_mm,
                    drop_slivers=drop_slivers,
                    drop_ids=drop_ids,
                ):
                    continue
                minx, miny, maxx, maxy = poly.bounds
                slivers.append(
                    SliverWarning(
                        layer_id=layer.id,
                        polygon_index=p_idx,
                        area_mm2=float(poly.area),
                        min_dim_mm=min_dim,
                        bbox_mm=(float(minx), float(miny), float(maxx), float(maxy)),
                        id=_make_sliver_id(layer.color_hex, poly),
                        center_mm=_polygon_center_mm(poly),
                    )
                )
            kept_polys.append(poly)

        if not kept_polys:
            continue
        layer.polygons = kept_polys
        layer.area_mm2 = float(sum(p.area for p in kept_polys))
        layer.node_count = int(sum(_polygon_node_count(p) for p in kept_polys))
        layers.append(layer)

    # Re-index IDs cleanly if sliver removal dropped an entire layer.
    if (drop_slivers or drop_ids) and len(layers) != len(built_layers):
        id_remap: dict[str, str] = {}
        for idx, layer in enumerate(layers, start=1):
            new_id = _make_layer_id(idx, layer.color_hex)
            id_remap[layer.id] = new_id
            layer.id = new_id
        for s in slivers:
            s.layer_id = id_remap.get(s.layer_id, s.layer_id)

    if palette_key is not None:
        for layer in layers:
            match = swatch_by_color.get(layer.color_hex)
            if match is not None:
                palette_matches[layer.id] = match
                layer.name = f"{match['name']} ({match['code']})"

    # Optional die-cut sticker offset contour behind artwork.
    if offset_mm > 0.0 and layers:
        all_polys = [p for lyr in layers for p in lyr.polygons]
        art_union = _clean_geometry(unary_union(all_polys), min_area=_MIN_AREA_MM2)
        if not art_union.is_empty:
            outer = _clean_geometry(
                art_union.buffer(float(offset_mm), join_style="round", quad_segs=24),
                min_area=_MIN_AREA_MM2,
            )
            offset_geom = (
                _clean_geometry(outer.difference(art_union), min_area=_MIN_AREA_MM2)
                if mode == "punch-through"
                else outer
            )
            offset_polys = _extract_polygons(offset_geom, min_area=_MIN_AREA_MM2)
            if offset_polys:
                layers.insert(
                    0,
                    CutLayer(
                        id="layer-offset",
                        name="Offset Contour",
                        color_hex="#ffffff",
                        polygons=offset_polys,
                        area_mm2=float(sum(p.area for p in offset_polys)),
                        node_count=int(sum(_polygon_node_count(p) for p in offset_polys)),
                    ),
                )

    # Optional laser kerf compensation: expands exterior +kerf/2 and shrinks holes -kerf/2.
    if kerf_mm > 0.0 and layers:
        half_kerf = float(kerf_mm) * 0.5
        kerfed_layers: list[CutLayer] = []
        for layer in layers:
            k_polys: list[Polygon] = []
            for poly in layer.polygons:
                buf = poly.buffer(half_kerf, join_style="mitre", mitre_limit=2.0, quad_segs=16)
                k_polys.extend(_extract_polygons(_clean_geometry(buf, min_area=_MIN_AREA_MM2), min_area=_MIN_AREA_MM2))
            if not k_polys:
                continue
            merged_k = _clean_geometry(unary_union(k_polys), min_area=_MIN_AREA_MM2)
            final_k = _extract_polygons(merged_k, min_area=_MIN_AREA_MM2)
            if not final_k:
                continue
            layer.polygons = final_k
            layer.area_mm2 = float(sum(p.area for p in final_k))
            layer.node_count = int(sum(_polygon_node_count(p) for p in final_k))
            kerfed_layers.append(layer)
        layers = kerfed_layers

    # Layer editing ops: exclude -> merge -> color overrides -> reorder.
    if exclude_layer_ids:
        excl = set(exclude_layer_ids)
        layers = [lyr for lyr in layers if lyr.id not in excl]
        slivers = [s for s in slivers if s.layer_id not in excl]

    if merge_layer_groups:
        layers, slivers = _apply_layer_merges(layers, slivers, merge_layer_groups, mode=mode)

    if norm_overrides:
        for lyr in layers:
            if lyr.id in norm_overrides:
                lyr.color_hex = norm_overrides[lyr.id]
                lyr.name = norm_overrides[lyr.id].upper()

    if layer_order:
        by_id = {lyr.id: lyr for lyr in layers}
        ordered: list[CutLayer] = []
        seen_ids: set[str] = set()
        for lid in layer_order:
            if lid in by_id and lid not in seen_ids:
                ordered.append(by_id[lid])
                seen_ids.add(lid)
        for lyr in layers:
            if lyr.id not in seen_ids:
                ordered.append(lyr)
        layers = ordered

    backing_layer_id: str | None = None
    if add_backing_layer and layers:
        all_art = [p for lyr in layers if not lyr.is_backing for p in lyr.polygons]
        if all_art:
            art_union = _clean_geometry(unary_union(all_art), min_area=_MIN_AREA_MM2)
            if not art_union.is_empty:
                backing_geom = (
                    _clean_geometry(
                        art_union.buffer(float(backing_offset_mm), join_style="round", quad_segs=24),
                        min_area=_MIN_AREA_MM2,
                    )
                    if backing_offset_mm > 0.0
                    else art_union
                )
                backing_polys = _extract_polygons(backing_geom, min_area=_MIN_AREA_MM2)
                if backing_polys:
                    backing_layer_id = "layer-backing"
                    layers.insert(
                        0,
                        CutLayer(
                            id=backing_layer_id,
                            name="Backing",
                            color_hex=norm_backing_hex,
                            polygons=backing_polys,
                            area_mm2=float(sum(p.area for p in backing_polys)),
                            node_count=int(sum(_polygon_node_count(p) for p in backing_polys)),
                            is_backing=True,
                        ),
                    )

    # Geometry transforms: rotate clockwise around canvas, then optional horizontal mirror.
    out_w = float(width_mm)
    out_h = float(height_mm)
    if rotate_deg or mirror_x:
        layers, score_paths, slivers, out_w, out_h = _apply_canvas_transforms(
            layers, score_paths, slivers, out_w, out_h, rotate_deg=rotate_deg, mirror_x=mirror_x
        )

    for lyr in layers:
        lyr.bbox_mm = _layer_bbox_mm(lyr)

    span_w = out_w
    span_h = out_h
    if layers:
        all_bounds = [p.bounds for lyr in layers for p in lyr.polygons]
        if all_bounds:
            minx = min(b[0] for b in all_bounds)
            miny = min(b[1] for b in all_bounds)
            maxx = max(b[2] for b in all_bounds)
            maxy = max(b[3] for b in all_bounds)
            span_w = max(span_w, float(maxx - minx))
            span_h = max(span_h, float(maxy - miny))

    if span_w > 292.0 or span_h > 292.0:
        mat_warn = "Design exceeds standard 11.5 x 11.5 in (292 x 292 mm) Cricut mat."
        if mat_warn not in warnings:
            warnings.append(mat_warn)

    art_layers = [lyr for lyr in layers if not lyr.is_backing]
    overlap_area_mm2 = _pairwise_overlap_area(art_layers)
    if mode == "punch-through" and overlap_area_mm2 < _OVERLAP_EPS_MM2:
        overlap_area_mm2 = 0.0

    total_nodes = int(sum(layer.node_count for layer in layers))
    score_paths_mm = tuple(tuple((float(x), float(y)) for x, y in sp.points) for sp in score_paths)

    return CutPrepResult(
        layers=layers,
        width_mm=out_w,
        height_mm=out_h,
        mode=mode,
        overlap_area_mm2=float(overlap_area_mm2),
        slivers=slivers,
        node_count=total_nodes,
        registration_marks=registration_marks,
        weeding_box=weeding_box,
        text_elements_skipped=text_skipped,
        score_paths=score_paths,
        raw_node_count=total_nodes,
        palette_name=palette_key,
        palette_matches=palette_matches,
        warnings=warnings,
        sanitize_report=san_report,
        mirror_x=bool(mirror_x),
        rotate_deg=int(rotate_deg),
        backing_layer_id=backing_layer_id,
        score_paths_mm=score_paths_mm,
    )
