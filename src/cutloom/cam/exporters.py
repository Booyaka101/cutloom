"""Cricut SVG, LightBurn DXF, preflight JSON, and compliance validator exporters."""

from __future__ import annotations

from dataclasses import asdict
import io
import json
import math
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile

import ezdxf
from ezdxf import colors as dxf_colors
from lxml import etree
from shapely import affinity
from shapely.geometry import Polygon

from cutloom.cam.curve_fit import (
    count_svg_path_nodes,
    fit_ring_to_dxf_primitives,
    fit_ring_to_svg_path,
)
from cutloom.cam.cutprep import CutLayer, CutPrepResult, ScorePath
from cutloom.svg.sanitize import SanitizeReport

SVG_NS = "http://www.w3.org/2000/svg"
_REG_MARGIN_MM = 5.0
_REG_SIZE_MM = 3.0
_WEED_MARGIN_MM = 2.0
_SCI_RE = re.compile(r"\d[eE][+-]?\d")
_NEG_ZERO_RE = re.compile(r"(?<![\d.])-0+\.0+(?!\d*[1-9])")
_FORBIDDEN_SVG_TAGS = {"clippath", "mask", "filter", "text", "image"}
_NUMERIC_SVG_ATTRS = {
    "d",
    "viewbox",
    "x",
    "y",
    "x1",
    "y1",
    "x2",
    "y2",
    "width",
    "height",
    "points",
    "cx",
    "cy",
    "r",
    "rx",
    "ry",
    "stroke-width",
}


def _fmt_mm(val: float) -> str:
    return f"{0.0 if abs(val) < 1e-9 else val:.4f}"


def _ring_to_d(
    coords: list[tuple[float, float]],
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> tuple[str, int]:
    if fit_curves:
        return fit_ring_to_svg_path(coords, tol_mm=tol_mm, fmt_fn=_fmt_mm)
    if len(coords) < 3:
        return ("", 0)
    pts = coords[:-1] if coords[0] == coords[-1] else coords
    if len(pts) < 3:
        return ("", 0)
    head = f"M {_fmt_mm(pts[0][0])} {_fmt_mm(pts[0][1])}"
    body = " ".join(f"L {_fmt_mm(x)} {_fmt_mm(y)}" for x, y in pts[1:])
    return (f"{head} {body} Z", len(pts))


def _polygon_to_d(
    poly: Polygon,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> tuple[str, int]:
    ext_d, ext_n = _ring_to_d(list(poly.exterior.coords), fit_curves=fit_curves, tol_mm=tol_mm)
    parts = [ext_d] if ext_d else []
    total_n = ext_n
    for interior in poly.interiors:
        hole_d, hole_n = _ring_to_d(list(interior.coords), fit_curves=fit_curves, tol_mm=tol_mm)
        if hole_d:
            parts.append(hole_d)
            total_n += hole_n
    return (" ".join(parts), total_n)


def _open_polyline_to_d(pts: list[tuple[float, float]], closed: bool) -> str:
    if len(pts) < 2:
        return ""
    head = f"M {_fmt_mm(pts[0][0])} {_fmt_mm(pts[0][1])}"
    body = " ".join(f"L {_fmt_mm(x)} {_fmt_mm(y)}" for x, y in pts[1:])
    return f"{head} {body}" + (" Z" if closed else "")


def _artwork_bounds_mm(result: CutPrepResult) -> tuple[float, float, float, float]:
    """Return (minx, miny, maxx, maxy) covering canvas plus any offset/kerf overhang."""
    minx = 0.0
    miny = 0.0
    maxx = float(result.width_mm)
    maxy = float(result.height_mm)
    for layer in result.layers:
        for poly in layer.polygons:
            bx0, by0, bx1, by1 = poly.bounds
            minx = min(minx, float(bx0))
            miny = min(miny, float(by0))
            maxx = max(maxx, float(bx1))
            maxy = max(maxy, float(by1))
    for sp in result.score_paths:
        for px, py in sp.points:
            minx = min(minx, float(px))
            miny = min(miny, float(py))
            maxx = max(maxx, float(px))
            maxy = max(maxy, float(py))
    return (minx, miny, maxx, maxy)


def _canvas_extents_mm(result: CutPrepResult) -> tuple[float, float, float, float]:
    """Return (origin_x, origin_y, total_w, total_h) including overhang and optional marks."""
    minx, miny, maxx, maxy = _artwork_bounds_mm(result)
    pad = 0.0
    if result.registration_marks:
        pad = _REG_MARGIN_MM + _REG_SIZE_MM
    elif result.weeding_box:
        pad = _WEED_MARGIN_MM + 0.5
    ox = minx - pad
    oy = miny - pad
    if abs(ox) < 1e-9:
        ox = 0.0
    if abs(oy) < 1e-9:
        oy = 0.0
    total_w = (maxx - minx) + 2.0 * pad
    total_h = (maxy - miny) + 2.0 * pad
    return (ox, oy, total_w, total_h)


def export_cricut_svg(
    result: CutPrepResult,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> str:
    """Export cut-ready SVG with explicit mm dimensions and grouped color layers.

    Contains zero <clipPath> definitions and zero CSS class attributes.
    """
    ox, oy, total_w, total_h = _canvas_extents_mm(result)
    root = etree.Element(
        f"{{{SVG_NS}}}svg",
        nsmap={None: SVG_NS},
        attrib={
            "width": f"{_fmt_mm(total_w)}mm",
            "height": f"{_fmt_mm(total_h)}mm",
            "viewBox": f"{_fmt_mm(ox)} {_fmt_mm(oy)} {_fmt_mm(total_w)} {_fmt_mm(total_h)}",
            "version": "1.1",
        },
    )

    for layer in result.layers:
        paths_d = [
            d
            for poly in layer.polygons
            if (d := _polygon_to_d(poly, fit_curves=fit_curves, tol_mm=tol_mm)[0])
        ]
        if not paths_d:
            continue
        group = etree.SubElement(root, f"{{{SVG_NS}}}g", attrib={"id": layer.id})
        for p_idx, d in enumerate(paths_d):
            etree.SubElement(
                group,
                f"{{{SVG_NS}}}path",
                attrib={
                    "id": f"{layer.id}-p{p_idx}",
                    "d": d,
                    "fill": layer.color_hex,
                    "fill-rule": "evenodd",
                    "stroke": "none",
                },
            )

    if result.score_paths:
        score_items = [
            (sp, d) for sp in result.score_paths if (d := _open_polyline_to_d(sp.points, sp.closed))
        ]
        if score_items:
            score_group = etree.SubElement(root, f"{{{SVG_NS}}}g", attrib={"id": "layer-score"})
            for sp, d in score_items:
                etree.SubElement(
                    score_group,
                    f"{{{SVG_NS}}}path",
                    attrib={
                        "id": sp.id,
                        "d": d,
                        "fill": "none",
                        "stroke": "#0095c8",
                        "stroke-width": _fmt_mm(max(sp.stroke_width_mm, 0.2)),
                    },
                )

    art_minx, art_miny, art_maxx, art_maxy = _artwork_bounds_mm(result)
    if result.weeding_box:
        wx = art_minx - _WEED_MARGIN_MM
        wy = art_miny - _WEED_MARGIN_MM
        ww = (art_maxx - art_minx) + 2.0 * _WEED_MARGIN_MM
        wh = (art_maxy - art_miny) + 2.0 * _WEED_MARGIN_MM
        weed_group = etree.SubElement(root, f"{{{SVG_NS}}}g", attrib={"id": "layer-weeding-box"})
        d = (
            f"M {_fmt_mm(wx)} {_fmt_mm(wy)} "
            f"L {_fmt_mm(wx + ww)} {_fmt_mm(wy)} "
            f"L {_fmt_mm(wx + ww)} {_fmt_mm(wy + wh)} "
            f"L {_fmt_mm(wx)} {_fmt_mm(wy + wh)} Z"
        )
        etree.SubElement(
            weed_group,
            f"{{{SVG_NS}}}path",
            attrib={
                "id": "weeding-box-path",
                "d": d,
                "fill": "none",
                "stroke": "#000000",
                "stroke-width": "0.2",
            },
        )

    if result.registration_marks:
        reg_group = etree.SubElement(root, f"{{{SVG_NS}}}g", attrib={"id": "layer-registration-marks"})
        half = _REG_SIZE_MM / 2.0
        centers = [
            (art_minx - _REG_MARGIN_MM, art_miny - _REG_MARGIN_MM),
            (art_maxx + _REG_MARGIN_MM, art_miny - _REG_MARGIN_MM),
            (art_minx - _REG_MARGIN_MM, art_maxy + _REG_MARGIN_MM),
            (art_maxx + _REG_MARGIN_MM, art_maxy + _REG_MARGIN_MM),
        ]
        for idx, (cx, cy) in enumerate(centers):
            d = (
                f"M {_fmt_mm(cx - half)} {_fmt_mm(cy)} L {_fmt_mm(cx + half)} {_fmt_mm(cy)} "
                f"M {_fmt_mm(cx)} {_fmt_mm(cy - half)} L {_fmt_mm(cx)} {_fmt_mm(cy + half)}"
            )
            etree.SubElement(
                reg_group,
                f"{{{SVG_NS}}}path",
                attrib={
                    "id": f"reg-mark-{idx}",
                    "d": d,
                    "fill": "none",
                    "stroke": "#000000",
                    "stroke-width": "0.25",
                },
            )

    return etree.tostring(root, encoding="unicode", pretty_print=True)


def _hex_to_rgb_tuple(color_hex: str) -> tuple[int, int, int]:
    h = color_hex.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _nearest_aci_color(rgb: tuple[int, int, int], used_aci: set[int]) -> int:
    """Return the nearest DXF ACI color index (1..255), preferring unused indices."""
    r0, g0, b0 = rgb
    best_aci = 7
    best_dist = float("inf")
    candidates = [i for i in range(1, 256) if i not in used_aci] or list(range(1, 256))
    for aci in candidates:
        ar, ag, ab = dxf_colors.aci2rgb(aci)
        dist = (r0 - ar) ** 2 + (g0 - ag) ** 2 + (b0 - ab) ** 2
        if aci == 7 and (r0 + g0 + b0) < 90:
            dist += 50000
        if dist < best_dist:
            best_dist = dist
            best_aci = aci
    return best_aci


def _assign_dxf_layer_color(dxf_layer: Any, rgb: tuple[int, int, int], used_aci: set[int]) -> None:
    aci = _nearest_aci_color(rgb, used_aci)
    used_aci.add(aci)
    dxf_layer.color = aci
    dxf_layer.dxf.true_color = dxf_colors.rgb2int(rgb)


def _dxf_safe_layer_name(name: str) -> str:
    invalid = set('<>/\\":;?*|=,`')
    cleaned = "".join("_" if ch in invalid else ch for ch in name)
    return cleaned[:200] or "layer"


def _add_ring_dxf(
    msp: Any,
    coords: list[tuple[float, float]],
    height_mm: float,
    layer_name: str,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> None:
    if fit_curves:
        kind, payload, _n = fit_ring_to_dxf_primitives(coords, height_mm, tol_mm=tol_mm)
        if kind == "circle":
            cx, cy_dxf, r = payload
            msp.add_circle((cx, cy_dxf), radius=r, dxfattribs={"layer": layer_name})
            return
        if kind == "spline":
            ctrl_pts, knots = payload
            msp.add_open_spline(ctrl_pts, degree=3, knots=knots, dxfattribs={"layer": layer_name})
            return
        if kind == "polyline":
            msp.add_lwpolyline(payload, close=True, dxfattribs={"layer": layer_name})
            return
        return

    if len(coords) < 3:
        return
    pts = coords[:-1] if coords[0] == coords[-1] else coords
    if len(pts) < 3:
        return
    flipped = [(float(x), float(height_mm - y)) for x, y in pts]
    msp.add_lwpolyline(flipped, close=True, dxfattribs={"layer": layer_name})


def export_lightburn_dxf(
    result: CutPrepResult,
    out_path: Path | str,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> Path:
    """Export cut geometry to an ezdxf R2010 DXF with millimeter units."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    msp = doc.modelspace()
    used_aci: set[int] = set()

    for layer in result.layers:
        layer_name = _dxf_safe_layer_name(layer.id)
        if layer_name not in doc.layers:
            dxf_layer = doc.layers.add(layer_name)
            _assign_dxf_layer_color(dxf_layer, _hex_to_rgb_tuple(layer.color_hex), used_aci)

        for poly in layer.polygons:
            _add_ring_dxf(
                msp, list(poly.exterior.coords), result.height_mm, layer_name, fit_curves=fit_curves, tol_mm=tol_mm
            )
            for interior in poly.interiors:
                _add_ring_dxf(
                    msp, list(interior.coords), result.height_mm, layer_name, fit_curves=fit_curves, tol_mm=tol_mm
                )

    if result.score_paths:
        score_layer = "SCORE"
        if score_layer not in doc.layers:
            dxf_layer = doc.layers.add(score_layer)
            _assign_dxf_layer_color(dxf_layer, (0, 170, 220), used_aci)
        for sp in result.score_paths:
            if len(sp.points) < 2:
                continue
            flipped = [(float(x), float(result.height_mm - y)) for x, y in sp.points]
            msp.add_lwpolyline(flipped, close=sp.closed, dxfattribs={"layer": score_layer})

    if result.weeding_box:
        wb_layer = "weeding-box"
        if wb_layer not in doc.layers:
            dxf_layer = doc.layers.add(wb_layer)
            _assign_dxf_layer_color(dxf_layer, (0, 170, 170), used_aci)
        wx = -_WEED_MARGIN_MM
        wy = -_WEED_MARGIN_MM
        ww = result.width_mm + 2.0 * _WEED_MARGIN_MM
        wh = result.height_mm + 2.0 * _WEED_MARGIN_MM
        rect = [(wx, wy), (wx + ww, wy), (wx + ww, wy + wh), (wx, wy + wh)]
        flipped_rect = [(float(x), float(result.height_mm - y)) for x, y in rect]
        msp.add_lwpolyline(flipped_rect, close=True, dxfattribs={"layer": wb_layer})

    if result.registration_marks:
        reg_layer = "registration-marks"
        if reg_layer not in doc.layers:
            dxf_layer = doc.layers.add(reg_layer)
            _assign_dxf_layer_color(dxf_layer, (255, 0, 255), used_aci)
        half = _REG_SIZE_MM / 2.0
        centers = [
            (-_REG_MARGIN_MM, -_REG_MARGIN_MM),
            (result.width_mm + _REG_MARGIN_MM, -_REG_MARGIN_MM),
            (-_REG_MARGIN_MM, result.height_mm + _REG_MARGIN_MM),
            (result.width_mm + _REG_MARGIN_MM, result.height_mm + _REG_MARGIN_MM),
        ]
        for cx, cy in centers:
            dy = result.height_mm - cy
            msp.add_line((cx - half, dy), (cx + half, dy), dxfattribs={"layer": reg_layer})
            msp.add_line((cx, dy - half), (cx, dy + half), dxfattribs={"layer": reg_layer})

    doc.saveas(str(target), encoding="utf-8")
    return target


def validate_exports(svg_text: str, dxf_path: Path | str) -> dict[str, Any]:
    """Validate exported Cricut SVG and LightBurn DXF against real machine constraints."""
    errors: list[str] = []

    svg_info: dict[str, Any] = {
        "has_xmlns": f'xmlns="{SVG_NS}"' in svg_text,
        "has_neg_zero": False,
        "has_sci_notation": False,
        "forbidden_tags": [],
        "empty_groups": 0,
        "has_class_attr": 'class="' in svg_text,
    }
    if not svg_info["has_xmlns"]:
        errors.append("SVG missing xmlns='http://www.w3.org/2000/svg'")
    if svg_info["has_class_attr"]:
        errors.append("SVG contains CSS class attributes")
    try:
        root = etree.fromstring(svg_text.encode("utf-8"))
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            local = el.tag.rsplit("}", 1)[-1].lower()
            if local in _FORBIDDEN_SVG_TAGS:
                svg_info["forbidden_tags"].append(local)
            if local == "g" and len(el) == 0:
                svg_info["empty_groups"] += 1
            for attr_name, attr_val in el.attrib.items():
                attr_local = attr_name.rsplit("}", 1)[-1].lower()
                if attr_local in _NUMERIC_SVG_ATTRS:
                    if _NEG_ZERO_RE.search(attr_val):
                        svg_info["has_neg_zero"] = True
                    if _SCI_RE.search(attr_val):
                        svg_info["has_sci_notation"] = True
        if svg_info["has_neg_zero"]:
            errors.append("SVG contains negative zero (-0.0)")
        if svg_info["has_sci_notation"]:
            errors.append("SVG contains scientific notation coordinates")
        if svg_info["forbidden_tags"]:
            errors.append(f"SVG contains forbidden tag(s): {sorted(set(svg_info['forbidden_tags']))}")
        if svg_info["empty_groups"] > 0:
            errors.append(f"SVG contains {svg_info['empty_groups']} empty <g> element(s)")
    except etree.XMLSyntaxError as exc:
        errors.append(f"SVG XML parse error: {exc}")

    svg_ok = not errors
    dxf_errors_start = len(errors)

    dxf_info: dict[str, Any] = {
        "dxf_version": None,
        "insunits": None,
        "audit_errors": None,
        "layer_count": 0,
        "distinct_aci": 0,
        "missing_true_color": [],
    }
    try:
        doc = ezdxf.readfile(str(dxf_path))
        auditor = doc.audit()
        dxf_info["dxf_version"] = doc.dxfversion
        dxf_info["insunits"] = doc.header.get("$INSUNITS")
        dxf_info["audit_errors"] = len(auditor.errors)
        if dxf_info["insunits"] != 4:
            errors.append(f"DXF $INSUNITS expected 4 (mm), got {dxf_info['insunits']}")
        if len(auditor.errors) > 0:
            errors.append(f"DXF audit reported {len(auditor.errors)} error(s)")

        used_layers = sorted(
            {e.dxf.layer for e in doc.modelspace() if e.dxf.hasattr("layer") and e.dxf.layer != "0"}
        )
        dxf_info["layer_count"] = len(used_layers)
        aci_set: set[int] = set()
        for lname in used_layers:
            lyr = doc.layers.get(lname)
            aci_set.add(int(lyr.color))
            if not lyr.dxf.hasattr("true_color"):
                dxf_info["missing_true_color"].append(lname)
        dxf_info["distinct_aci"] = len(aci_set)
        if len(used_layers) > 1 and len(aci_set) < len(used_layers):
            errors.append(f"DXF layers share duplicate ACI colors ({len(aci_set)}/{len(used_layers)} distinct)")
        if dxf_info["missing_true_color"]:
            errors.append(f"DXF layers missing true_color: {dxf_info['missing_true_color']}")
    except Exception as exc:
        errors.append(f"DXF read error: {exc}")

    dxf_ok = len(errors) == dxf_errors_start
    return {
        "valid": svg_ok and dxf_ok,
        "svg_ok": svg_ok,
        "dxf_ok": dxf_ok,
        "errors": errors,
        "svg": svg_info,
        "dxf": dxf_info,
    }


def _estimate_layer_exported_nodes(layer: Any, *, fit_curves: bool, tol_mm: float) -> int:
    if not fit_curves:
        return int(layer.node_count)
    total = 0
    for poly in layer.polygons:
        d, seg_n = _polygon_to_d(poly, fit_curves=True, tol_mm=tol_mm)
        total += seg_n if seg_n > 0 else count_svg_path_nodes(d)
    return int(total)


def preflight_report(
    result: CutPrepResult,
    sanitize_report: SanitizeReport | None = None,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> dict[str, Any]:
    """Build a JSON-serializable preflight report dictionary."""
    layers_summary = []
    exported_nodes = 0
    for layer in result.layers:
        lyr_exported = _estimate_layer_exported_nodes(layer, fit_curves=fit_curves, tol_mm=tol_mm)
        exported_nodes += lyr_exported
        layers_summary.append(
            {
                "id": layer.id,
                "name": layer.name,
                "color_hex": layer.color_hex,
                "polygon_count": len(layer.polygons),
                "area_mm2": round(layer.area_mm2, 4),
                "node_count": layer.node_count,
                "exported_node_count": lyr_exported,
                "bbox_mm": [round(v, 4) for v in layer.bbox_mm] if layer.bbox_mm else None,
                "is_backing": bool(getattr(layer, "is_backing", False)),
            }
        )
    slivers_summary = [
        {
            "id": s.id,
            "layer_id": s.layer_id,
            "polygon_index": s.polygon_index,
            "area_mm2": round(s.area_mm2, 4),
            "min_dim_mm": round(s.min_dim_mm, 4),
            "bbox_mm": [round(v, 4) for v in s.bbox_mm],
            "center_mm": [round(s.center_mm[0], 4), round(s.center_mm[1], 4)],
        }
        for s in result.slivers
    ]
    effective_san = sanitize_report if sanitize_report is not None else getattr(result, "sanitize_report", None)
    sanitize_summary = asdict(effective_san) if effective_san is not None else None
    raw_nodes = result.raw_node_count or result.node_count

    combined_warnings = list(result.warnings)
    if effective_san is not None:
        for w in getattr(effective_san, "warnings", ()):
            ws = str(w)
            if ws not in combined_warnings:
                combined_warnings.append(ws)
    if result.width_mm > 292.0 or result.height_mm > 292.0:
        mat_warn = "Design exceeds standard 11.5 x 11.5 in (292 x 292 mm) Cricut mat."
        if mat_warn not in combined_warnings:
            combined_warnings.append(mat_warn)

    return {
        "dimensions_mm": {
            "width": round(result.width_mm, 4),
            "height": round(result.height_mm, 4),
        },
        "mode": result.mode,
        "layer_count": len(result.layers),
        "layers": layers_summary,
        "overlap_area_mm2": round(result.overlap_area_mm2, 6),
        "sliver_count": len(result.slivers),
        "slivers": slivers_summary,
        "node_count": result.node_count,
        "raw_node_count": raw_nodes,
        "exported_node_count": exported_nodes,
        "score_path_count": len(result.score_paths),
        "palette_name": result.palette_name,
        "palette_matches": result.palette_matches,
        "registration_marks": result.registration_marks,
        "weeding_box": result.weeding_box,
        "text_elements_skipped": result.text_elements_skipped,
        "mirror_x": bool(getattr(result, "mirror_x", False)),
        "rotate_deg": int(getattr(result, "rotate_deg", 0)),
        "backing_layer_id": getattr(result, "backing_layer_id", None),
        "warnings": combined_warnings,
        "sanitize": sanitize_summary,
    }


def tile_cut_result(
    result: CutPrepResult,
    copies: int = 1,
    gap_mm: float = 4.0,
    sheet_width_mm: float | None = None,
) -> CutPrepResult:
    """Arrange ``copies`` of ``result`` on a step-and-repeat sheet with ``gap_mm`` spacing."""
    if not isinstance(copies, int) or copies < 1 or copies > 100:
        raise ValueError(f"copies must be an integer between 1 and 100, got {copies!r}")
    if gap_mm < 0.0 or gap_mm > 50.0 or not math.isfinite(gap_mm):
        raise ValueError(f"gap_mm must be between 0 and 50 mm, got {gap_mm!r}")
    if sheet_width_mm is not None and (sheet_width_mm <= 0.0 or not math.isfinite(sheet_width_mm)):
        raise ValueError(f"sheet_width_mm must be positive, got {sheet_width_mm!r}")

    if copies == 1:
        return result

    minx, miny, maxx, maxy = _artwork_bounds_mm(result)
    cell_w = max(maxx - minx, 1e-6)
    cell_h = max(maxy - miny, 1e-6)

    if sheet_width_mm is not None:
        cols = max(1, min(copies, int((sheet_width_mm + gap_mm) // max(cell_w + gap_mm, 1e-6))))
    else:
        cols = math.ceil(math.sqrt(copies))
    cols = min(cols, copies)
    rows = math.ceil(copies / cols)

    offsets = [
        ((idx % cols) * (cell_w + gap_mm) - minx, (idx // cols) * (cell_h + gap_mm) - miny)
        for idx in range(copies)
    ]

    tiled_layers: list[CutLayer] = []
    for layer in result.layers:
        new_polys: list[Polygon] = []
        for dx, dy in offsets:
            for poly in layer.polygons:
                new_polys.append(affinity.translate(poly, xoff=dx, yoff=dy))
        bs = [p.bounds for p in new_polys] if new_polys else []
        bbox = (
            (float(min(b[0] for b in bs)), float(min(b[1] for b in bs)), float(max(b[2] for b in bs)), float(max(b[3] for b in bs)))
            if bs
            else None
        )
        tiled_layers.append(
            CutLayer(
                id=layer.id,
                name=layer.name,
                color_hex=layer.color_hex,
                polygons=new_polys,
                area_mm2=float(sum(p.area for p in new_polys)),
                node_count=int(layer.node_count * copies),
                bbox_mm=bbox,
                is_backing=layer.is_backing,
            )
        )

    tiled_scores: list[ScorePath] = []
    for c_idx, (dx, dy) in enumerate(offsets, start=1):
        for sp in result.score_paths:
            tiled_scores.append(
                ScorePath(
                    id=f"{sp.id}-c{c_idx}",
                    color_hex=sp.color_hex,
                    points=[(float(px + dx), float(py + dy)) for px, py in sp.points],
                    closed=sp.closed,
                    stroke_width_mm=sp.stroke_width_mm,
                    length_mm=sp.length_mm,
                )
            )

    actual_cols = min(copies, cols)
    sheet_w = actual_cols * cell_w + (actual_cols - 1) * gap_mm
    sheet_h = rows * cell_h + (rows - 1) * gap_mm
    score_paths_mm = tuple(tuple((float(x), float(y)) for x, y in sp.points) for sp in tiled_scores)

    return CutPrepResult(
        layers=tiled_layers,
        width_mm=float(sheet_w),
        height_mm=float(sheet_h),
        mode=result.mode,
        overlap_area_mm2=float(result.overlap_area_mm2 * copies),
        slivers=list(result.slivers),
        node_count=int(sum(lyr.node_count for lyr in tiled_layers)),
        registration_marks=result.registration_marks,
        weeding_box=result.weeding_box,
        text_elements_skipped=result.text_elements_skipped,
        score_paths=tiled_scores,
        raw_node_count=int(sum(lyr.node_count for lyr in tiled_layers)),
        palette_name=result.palette_name,
        palette_matches=dict(result.palette_matches),
        warnings=list(result.warnings),
        sanitize_report=result.sanitize_report,
        mirror_x=result.mirror_x,
        rotate_deg=result.rotate_deg,
        backing_layer_id=result.backing_layer_id,
        score_paths_mm=score_paths_mm,
    )


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return cleaned[:40] or "layer"


def _export_single_layer_svg(
    result: CutPrepResult,
    layer: Any,
    *,
    fit_curves: bool = True,
    tol_mm: float = 0.05,
) -> str:
    ox, oy, total_w, total_h = _canvas_extents_mm(result)
    root = etree.Element(
        f"{{{SVG_NS}}}svg",
        nsmap={None: SVG_NS},
        attrib={
            "width": f"{_fmt_mm(total_w)}mm",
            "height": f"{_fmt_mm(total_h)}mm",
            "viewBox": f"{_fmt_mm(ox)} {_fmt_mm(oy)} {_fmt_mm(total_w)} {_fmt_mm(total_h)}",
            "version": "1.1",
        },
    )
    group = etree.SubElement(root, f"{{{SVG_NS}}}g", attrib={"id": layer.id})
    for p_idx, poly in enumerate(layer.polygons):
        d, _ = _polygon_to_d(poly, fit_curves=fit_curves, tol_mm=tol_mm)
        if not d:
            continue
        etree.SubElement(
            group,
            f"{{{SVG_NS}}}path",
            attrib={
                "id": f"{layer.id}-p{p_idx}",
                "d": d,
                "fill": layer.color_hex,
                "fill-rule": "evenodd",
                "stroke": "none",
            },
        )
    return etree.tostring(root, encoding="unicode", pretty_print=True)


def export_layer_pack_zip(
    result: CutPrepResult,
    *,
    sanitize_report: SanitizeReport | None = None,
    stem: str = "design",
    fit_curves: bool = True,
    tol_mm: float = 0.05,
    emb_result: Any = None,
) -> bytes:
    """Bundle per-color SVGs, combined cut SVG, LightBurn DXF, report JSON, and optional PES/DST."""
    safe_stem = _slugify(stem)
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as td:
        dxf_path = export_lightburn_dxf(result, Path(td) / "lightburn.dxf", fit_curves=fit_curves, tol_mm=tol_mm)
        cut_svg = export_cricut_svg(result, fit_curves=fit_curves, tol_mm=tol_mm)
        report_json = json.dumps(
            preflight_report(result, sanitize_report=sanitize_report, fit_curves=fit_curves, tol_mm=tol_mm),
            indent=2,
        )

        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, layer in enumerate(result.layers, start=1):
                slug = _slugify(layer.name or layer.color_hex)
                layer_svg = _export_single_layer_svg(result, layer, fit_curves=fit_curves, tol_mm=tol_mm)
                zf.writestr(f"{idx:02d}-{slug}.svg", layer_svg)

            if result.score_paths:
                ox, oy, total_w, total_h = _canvas_extents_mm(result)
                sroot = etree.Element(
                    f"{{{SVG_NS}}}svg",
                    nsmap={None: SVG_NS},
                    attrib={
                        "width": f"{_fmt_mm(total_w)}mm",
                        "height": f"{_fmt_mm(total_h)}mm",
                        "viewBox": f"{_fmt_mm(ox)} {_fmt_mm(oy)} {_fmt_mm(total_w)} {_fmt_mm(total_h)}",
                        "version": "1.1",
                    },
                )
                sgroup = etree.SubElement(sroot, f"{{{SVG_NS}}}g", attrib={"id": "layer-score"})
                for sp in result.score_paths:
                    d = _open_polyline_to_d(sp.points, sp.closed)
                    if not d:
                        continue
                    etree.SubElement(
                        sgroup,
                        f"{{{SVG_NS}}}path",
                        attrib={
                            "id": sp.id,
                            "d": d,
                            "fill": "none",
                            "stroke": "#0095c8",
                            "stroke-width": _fmt_mm(max(sp.stroke_width_mm, 0.2)),
                        },
                    )
                zf.writestr("score.svg", etree.tostring(sroot, encoding="unicode", pretty_print=True))

            zf.writestr("cut.svg", cut_svg)
            zf.writestr("lightburn.dxf", dxf_path.read_bytes())
            zf.writestr("preflight_report.json", report_json)

            if emb_result is not None:
                from cutloom.embroidery import write_embroidery_files

                pes_p = Path(td) / f"{safe_stem}.pes"
                dst_p = Path(td) / f"{safe_stem}.dst"
                write_embroidery_files(emb_result, pes_path=pes_p, dst_path=dst_p)
                if pes_p.exists():
                    zf.writestr(f"{safe_stem}.pes", pes_p.read_bytes())
                if dst_p.exists():
                    zf.writestr(f"{safe_stem}.dst", dst_p.read_bytes())

    return buf.getvalue()
