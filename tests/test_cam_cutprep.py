"""Tests for the 2D CAM cut-prep geometry engine and exporters."""

from __future__ import annotations

import json
from pathlib import Path

import ezdxf
from lxml import etree
import pytest

from cutloom.cam.cutprep import CutPrepResult, prepare_cut
from cutloom.cam.exporters import (
    export_cricut_svg,
    export_lightburn_dxf,
    preflight_report,
)
from cutloom.svg.sanitize import sanitize_svg


SVG_NS = "http://www.w3.org/2000/svg"


def _tag_count(svg_text: str, local_name: str) -> int:
    root = etree.fromstring(svg_text.encode("utf-8"))
    return sum(
        1
        for el in root.iter()
        if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1].lower() == local_name.lower()
    )


def test_duplicate_ids_clip_path_and_stroked_ring() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <defs>
        <linearGradient id="g1"><stop offset="0%" stop-color="#ff0000"/><stop offset="100%" stop-color="#dd0000"/></linearGradient>
        <linearGradient id="g1"><stop offset="0%" stop-color="#0000ff"/><stop offset="100%" stop-color="#0000dd"/></linearGradient>
        <clipPath id="cp1"><rect x="0" y="0" width="80" height="80"/></clipPath>
      </defs>
      <rect x="5" y="5" width="40" height="40" fill="url(#g1)" clip-path="url(#cp1)"/>
      <circle cx="65" cy="65" r="20" fill="none" stroke="#00aa00" stroke-width="4"/>
    </svg>
    """
    sanitized, report = sanitize_svg(svg)
    assert report.duplicate_ids_fixed >= 1
    assert report.clip_paths_removed >= 1

    res = prepare_cut(sanitized, width_mm=100.0, mode="punch-through")
    assert isinstance(res, CutPrepResult)
    assert res.overlap_area_mm2 == 0.0
    assert len(res.layers) >= 2

    # Stroked ring should be an annulus (polygon with an interior hole).
    green_layers = [lyr for lyr in res.layers if lyr.color_hex == "#00aa00"]
    assert green_layers, f"Expected green layer, got {[l.color_hex for l in res.layers]}"
    assert any(len(p.interiors) >= 1 for p in green_layers[0].polygons)

    out_svg = export_cricut_svg(res)
    assert _tag_count(out_svg, "clipPath") == 0
    assert 'class="' not in out_svg
    assert 'width="100.0000mm"' in out_svg
    assert 'height="100.0000mm"' in out_svg


def test_punch_through_eliminates_overlap_vs_layered() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <circle cx="40" cy="50" r="30" fill="#0000ff"/>
      <rect x="30" y="25" width="50" height="50" fill="#ff0000"/>
    </svg>
    """
    pt = prepare_cut(svg, width_mm=100.0, mode="punch-through")
    assert pt.mode == "punch-through"
    assert pt.overlap_area_mm2 == 0.0
    assert len(pt.layers) == 2

    blue = next(l for l in pt.layers if l.color_hex == "#0000ff")
    red = next(l for l in pt.layers if l.color_hex == "#ff0000")
    # Blue circle was punched out by the red square on top.
    assert red.area_mm2 == pytest.approx(2500.0, rel=0.02)
    assert blue.area_mm2 < 2827.4 * 0.65

    layered = prepare_cut(svg, width_mm=100.0, mode="layered")
    assert layered.mode == "layered"
    assert layered.overlap_area_mm2 > 500.0


def test_holes_preserved_evenodd_and_nonzero() -> None:
    # Outer square 0..80, inner square 20..60 (same winding direction -> evenodd hole).
    evenodd_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <path fill="#112233" fill-rule="evenodd"
            d="M 10 10 L 90 10 L 90 90 L 10 90 Z M 30 30 L 70 30 L 70 70 L 30 70 Z"/>
    </svg>
    """
    res_eo = prepare_cut(evenodd_svg, width_mm=100.0, mode="punch-through")
    assert len(res_eo.layers) == 1
    poly_eo = res_eo.layers[0].polygons[0]
    assert len(poly_eo.interiors) == 1
    assert res_eo.layers[0].area_mm2 == pytest.approx(80 * 80 - 40 * 40, rel=0.01)

    # Outer CW, inner CCW -> nonzero hole.
    nonzero_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <path fill="#445566" fill-rule="nonzero"
            d="M 10 10 L 90 10 L 90 90 L 10 90 Z M 30 30 L 30 70 L 70 70 L 70 30 Z"/>
    </svg>
    """
    res_nz = prepare_cut(nonzero_svg, width_mm=100.0, mode="punch-through")
    assert len(res_nz.layers) == 1
    poly_nz = res_nz.layers[0].polygons[0]
    assert len(poly_nz.interiors) == 1
    assert res_nz.layers[0].area_mm2 == pytest.approx(80 * 80 - 40 * 40, rel=0.01)


def test_sliver_flagging_and_drop() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="10" y="10" width="40" height="40" fill="#222222"/>
      <rect x="70" y="10" width="0.8" height="20" fill="#222222"/>
      <rect x="80" y="80" width="0.9" height="0.9" fill="#cc0000"/>
    </svg>
    """
    flagged = prepare_cut(svg, width_mm=100.0, min_sliver_mm=1.5, drop_slivers=False)
    assert len(flagged.slivers) == 2
    assert all(s.min_dim_mm < 1.5 for s in flagged.slivers)
    assert len(flagged.layers) == 2

    dropped = prepare_cut(svg, width_mm=100.0, min_sliver_mm=1.5, drop_slivers=True)
    assert len(dropped.slivers) == 0
    assert len(dropped.layers) == 1
    assert dropped.layers[0].area_mm2 == pytest.approx(1600.0, rel=0.01)


def test_color_quantization_cie_lab() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="0" y="0" width="30" height="30" fill="#ff0000"/>
      <rect x="30" y="0" width="15" height="15" fill="#f50a0a"/>
      <rect x="0" y="50" width="30" height="30" fill="#0000ff"/>
      <rect x="30" y="50" width="15" height="15" fill="#0808ee"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=80.0, num_colors=2)
    assert len(res.layers) == 2
    assert res.overlap_area_mm2 == 0.0


def test_transforms_and_non_square_scaling() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
      <g transform="translate(10, 10) scale(2)">
        <rect x="0" y="0" width="20" height="10" fill="#ff8800"/>
      </g>
    </svg>
    """
    res = prepare_cut(svg, width_mm=80.0)
    assert res.width_mm == pytest.approx(80.0)
    assert res.height_mm == pytest.approx(40.0)
    # Transformed rect is 40x20 in viewBox units; scale is 80/200 = 0.4 -> 16x8 mm = 128 mm2.
    assert res.layers[0].area_mm2 == pytest.approx(128.0, rel=0.01)


def test_cricut_svg_dxf_roundtrip_and_preflight_report(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">
      <path fill="#aa0000" fill-rule="evenodd"
            d="M 5 5 L 45 5 L 45 45 L 5 45 Z M 15 15 L 35 15 L 35 35 L 15 35 Z"/>
      <circle cx="75" cy="25" r="15" fill="#0055aa"/>
    </svg>
    """
    sanitized, s_report = sanitize_svg(svg)
    res = prepare_cut(
        sanitized,
        width_mm=100.0,
        registration_marks=True,
        weeding_box=True,
    )
    assert res.registration_marks is True
    assert res.weeding_box is True

    cricut_svg = export_cricut_svg(res)
    root = etree.fromstring(cricut_svg.encode("utf-8"))
    group_ids = [el.get("id") for el in root if isinstance(el.tag, str) and el.tag.endswith("}g")]
    assert any(gid and gid.startswith("layer-") for gid in group_ids)
    assert "layer-registration-marks" in group_ids
    assert "layer-weeding-box" in group_ids
    assert _tag_count(cricut_svg, "clipPath") == 0
    assert 'class="' not in cricut_svg

    dxf_path = export_lightburn_dxf(res, tmp_path / "cut_job.dxf")
    assert dxf_path.exists()
    doc = ezdxf.readfile(str(dxf_path))
    assert doc.dxfversion == "AC1024"  # R2010
    assert doc.header.get("$INSUNITS") == 4  # mm
    assert len(doc.audit().errors) == 0
    polylines = list(doc.modelspace().query("LWPOLYLINE"))
    circles = list(doc.modelspace().query("CIRCLE"))
    # Fitted default: outer + hole + weeding box = 3 closed polylines, blue circle = 1 exact CIRCLE.
    assert len(polylines) == 3
    assert len(circles) == 1
    assert all(pl.closed for pl in polylines)

    # Raw polygonized mode still produces 4 closed LWPOLYLINE entities.
    dxf_raw = export_lightburn_dxf(res, tmp_path / "cut_job_raw.dxf", fit_curves=False)
    doc_raw = ezdxf.readfile(str(dxf_raw))
    raw_pls = list(doc_raw.modelspace().query("LWPOLYLINE"))
    assert len(raw_pls) == 4
    assert all(pl.closed for pl in raw_pls)

    report = preflight_report(res, sanitize_report=s_report)
    serialized = json.dumps(report)
    parsed = json.loads(serialized)
    assert parsed["dimensions_mm"]["width"] == pytest.approx(100.0)
    assert parsed["dimensions_mm"]["height"] == pytest.approx(50.0)
    assert parsed["layer_count"] == 2
    assert parsed["overlap_area_mm2"] == 0.0
    assert parsed["node_count"] == res.node_count
    assert parsed["sanitize"] is not None
    assert "duplicate_ids_fixed" in parsed["sanitize"]


def test_self_intersecting_bowtie_repaired() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <path d="M 10 10 L 90 90 L 90 10 L 10 90 Z" fill="#008800"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0)
    assert len(res.layers) == 1
    assert len(res.layers[0].polygons) == 2
    assert all(p.is_valid for p in res.layers[0].polygons)
    assert res.layers[0].area_mm2 == pytest.approx(3200.0, rel=0.01)


def test_rgba_float_alpha_and_rgb_percent_colors() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="0" y="0" width="30" height="30" fill="rgba(255, 0, 0, 0.5)"/>
      <rect x="40" y="0" width="30" height="30" fill="rgba(0, 255, 0, 0.0)"/>
      <rect x="0" y="40" width="30" height="30" fill="rgb(10%, 50%, 100%)"/>
      <rect x="40" y="40" width="30" height="30" fill="rgb(20 120 220 / 50%)"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0)
    colors = [layer.color_hex for layer in res.layers]
    assert "#ff0000" in colors
    assert "#00ff00" not in colors
    assert any(c in {"#1a80ff", "#1a7fff"} for c in colors)
    assert "#1478dc" in colors
    assert "#000000" not in colors


def test_cricut_viewbox_has_no_negative_zero() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">
      <rect x="0" y="0" width="100" height="50" fill="#123456"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=80.0, registration_marks=False, weeding_box=False)
    out = export_cricut_svg(res)
    root = etree.fromstring(out.encode("utf-8"))
    vb = root.get("viewBox")
    assert vb == "0.0000 0.0000 80.0000 40.0000"
    assert "-0.0000" not in out


def test_already_sanitized_skips_second_sanitize_call(monkeypatch: pytest.MonkeyPatch) -> None:
    import cutloom.cam.cutprep as cutprep_mod

    calls = 0
    real_sanitize = cutprep_mod.sanitize_svg

    def counting_sanitize(svg_text: str, **kwargs):
        nonlocal calls
        calls += 1
        return real_sanitize(svg_text, **kwargs)

    monkeypatch.setattr(cutprep_mod, "sanitize_svg", counting_sanitize)

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 50"><path d="M 5 5 L 45 5 L 45 45 L 5 45 Z" fill="#aa0000"/></svg>'
    prepare_cut(svg, width_mm=50.0, already_sanitized=True)
    assert calls == 0
    prepare_cut(svg, width_mm=50.0, already_sanitized=False)
    assert calls == 1


def test_text_elements_skipped_warning() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <defs><text id="hidden-def">Ignored</text></defs>
      <text x="10" y="30" fill="#000000">Hello</text>
      <text x="10" y="60" fill="#ff0000">World</text>
      <rect x="0" y="70" width="40" height="20" fill="#0055aa"/>
    </svg>
    """
    # Opting out of text outlining preserves the skip count + preflight warning.
    res_skip = prepare_cut(svg, width_mm=100.0, outline_text=False)
    assert res_skip.text_elements_skipped == 2
    report_skip = preflight_report(res_skip)
    assert report_skip["text_elements_skipped"] == 2
    assert json.loads(json.dumps(report_skip))["text_elements_skipped"] == 2
    assert any("<text>" in w for w in report_skip["warnings"])

    # Default outline_text=True converts live text into real cuttable glyph layers.
    res_outlined = prepare_cut(svg, width_mm=100.0, outline_text=True)
    assert res_outlined.text_elements_skipped == 0
    colors = {lyr.color_hex for lyr in res_outlined.layers}
    assert {"#000000", "#ff0000", "#0055aa"}.issubset(colors)


def test_drop_slivers_does_not_punch_hole_in_lower_layer() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="10" y="10" width="80" height="80" fill="#105fa8"/>
      <rect x="45" y="45" width="1.1" height="1.1" fill="#f8fafc"/>
    </svg>
    """
    kept = prepare_cut(svg, width_mm=100.0, mode="punch-through", min_sliver_mm=1.5, drop_slivers=False)
    assert len(kept.slivers) == 1
    blue_kept = next(l for l in kept.layers if l.color_hex == "#105fa8")
    assert len(blue_kept.polygons[0].interiors) == 1

    dropped = prepare_cut(svg, width_mm=100.0, mode="punch-through", min_sliver_mm=1.5, drop_slivers=True)
    assert dropped.slivers == []
    assert dropped.overlap_area_mm2 == 0.0
    assert len(dropped.layers) == 1
    blue_dropped = dropped.layers[0]
    assert blue_dropped.color_hex == "#105fa8"
    assert len(blue_dropped.polygons) == 1
    assert len(blue_dropped.polygons[0].interiors) == 0
    assert blue_dropped.area_mm2 == pytest.approx(6400.0, rel=1e-4)


def test_dxf_layer_colors_and_cricut_svg_hygiene(tmp_path: Path) -> None:
    import re
    from ezdxf import colors as dxf_colors

    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">
      <rect x="0" y="0" width="30" height="30" fill="#aa0000"/>
      <rect x="35" y="0" width="30" height="30" fill="#0055aa"/>
      <rect x="70" y="0" width="25" height="25" fill="#000000"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, registration_marks=True, weeding_box=True)
    out_svg = export_cricut_svg(res)
    assert 'xmlns="http://www.w3.org/2000/svg"' in out_svg
    assert "-0.0" not in out_svg
    assert not re.search(r"\d[eE][+-]?\d", out_svg)
    root = etree.fromstring(out_svg.encode("utf-8"))
    groups = [el for el in root if isinstance(el.tag, str) and el.tag.endswith("}g")]
    assert groups and all(len(g) > 0 for g in groups)

    dxf_path = export_lightburn_dxf(res, tmp_path / "colors.dxf")
    doc = ezdxf.readfile(str(dxf_path))
    expected_layers = [lyr.id for lyr in res.layers] + ["weeding-box", "registration-marks"]
    seen_aci: set[int] = set()
    for name in expected_layers:
        dxf_layer = doc.layers.get(name)
        assert dxf_layer.dxf.hasattr("true_color")
        assert 1 <= dxf_layer.color <= 255
        seen_aci.add(dxf_layer.color)
    # Every exported layer has a distinct ACI index so LightBurn separates operations.
    assert len(seen_aci) == len(expected_layers)
    # Verify exact RGB true_color round-trip for cut layers.
    assert dxf_colors.int2rgb(doc.layers.get(res.layers[0].id).dxf.true_color) == (0xAA, 0x00, 0x00)
    assert dxf_colors.int2rgb(doc.layers.get(res.layers[1].id).dxf.true_color) == (0x00, 0x55, 0xAA)
    assert doc.layers.get(res.layers[2].id).color != 7
    assert doc.layers.get("weeding-box").color != doc.layers.get("registration-marks").color


def test_curve_fit_circle_and_ellipse_tolerance(tmp_path: Path) -> None:
    import math
    from cutloom.cam.curve_fit import fit_ring_to_dxf_primitives, fit_ring_to_svg_path
    from cutloom.cam.exporters import validate_exports

    circle = [(50.0 + 40.0 * math.cos(2 * math.pi * i / 128), 50.0 + 40.0 * math.sin(2 * math.pi * i / 128)) for i in range(128)]
    d_c, segs_c = fit_ring_to_svg_path(circle, tol_mm=0.05)
    assert segs_c <= 12
    assert "C " in d_c
    kind_c, pay_c, n_c = fit_ring_to_dxf_primitives(circle, 100.0, tol_mm=0.05)
    assert kind_c == "circle"
    assert n_c == 1
    assert pay_c[2] == pytest.approx(40.0, abs=0.05)

    ellipse_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <ellipse cx="50" cy="50" rx="40" ry="20" fill="#105fa8"/>
    </svg>
    """
    res = prepare_cut(ellipse_svg, width_mm=100.0)
    svg_out = export_cricut_svg(res, fit_curves=True, tol_mm=0.05)
    dxf_out = export_lightburn_dxf(res, tmp_path / "ellipse.dxf", fit_curves=True, tol_mm=0.05)
    report = preflight_report(res, fit_curves=True, tol_mm=0.05)
    assert report["exported_node_count"] < report["raw_node_count"] * 0.4
    doc = ezdxf.readfile(str(dxf_out))
    assert len(doc.audit().errors) == 0
    assert len(list(doc.modelspace().query("SPLINE"))) == 1
    check = validate_exports(svg_out, dxf_out)
    assert check["valid"] is True
    assert check["errors"] == []


def test_oracal_651_palette_snapping() -> None:
    from cutloom.cam.palettes import list_palettes, snap_color_to_palette

    ids = {p["id"] for p in list_palettes()}
    assert {"oracal-651", "siser-htv", "laser-basic"}.issubset(ids)

    snap = snap_color_to_palette("#105fa8", "oracal-651")
    assert snap["code"] == "049"
    assert "King Blue" in snap["name"]

    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="0" y="0" width="50" height="50" fill="#105fa8"/>
      <rect x="50" y="0" width="50" height="50" fill="#c72026"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, palette="oracal-651")
    assert res.palette_name == "oracal-651"
    assert len(res.palette_matches) == 2
    assert any("King Blue" in lyr.name for lyr in res.layers)
    report = preflight_report(res)
    assert report["palette_name"] == "oracal-651"
    assert len(report["palette_matches"]) == 2


def test_per_sliver_drop_sliver_ids_heals_base_layer() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="10" y="10" width="80" height="80" fill="#105fa8"/>
      <rect x="20" y="20" width="0.9" height="0.9" fill="#f8fafc"/>
      <rect x="70" y="70" width="1.0" height="1.0" fill="#f59e0b"/>
    </svg>
    """
    initial = prepare_cut(svg, width_mm=100.0, mode="punch-through", min_sliver_mm=1.5)
    assert len(initial.slivers) == 2
    assert all(s.id for s in initial.slivers)
    white_slv = next(s for s in initial.slivers if "f8fafc" in s.layer_id)
    amber_slv = next(s for s in initial.slivers if "f59e0b" in s.layer_id)

    partial = prepare_cut(
        svg,
        width_mm=100.0,
        mode="punch-through",
        min_sliver_mm=1.5,
        drop_sliver_ids=[white_slv.id],
    )
    assert partial.overlap_area_mm2 == 0.0
    assert len(partial.slivers) == 1
    assert partial.slivers[0].id == amber_slv.id
    # Only the amber i-dot punches a hole; the dropped white speck healed completely.
    blue = next(l for l in partial.layers if l.color_hex == "#105fa8")
    assert len(blue.polygons[0].interiors) == 1
    assert blue.area_mm2 == pytest.approx(6400.0 - 1.0, rel=1e-4)


def test_score_strokes_preserves_open_single_line_paths(tmp_path: Path) -> None:
    from cutloom.cam.exporters import validate_exports

    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
      <rect x="5" y="5" width="90" height="50" fill="#222222"/>
      <line x1="25" y1="5" x2="25" y2="55" stroke="#0088cc" stroke-width="1"/>
      <path d="M 75 5 L 75 55" fill="none" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, score_strokes=True)
    assert len(res.score_paths) == 2
    assert all(not sp.closed for sp in res.score_paths)
    assert len(res.layers) == 1  # Only the panel cut layer, no expanded stroke ribbon layer.

    out_svg = export_cricut_svg(res)
    root = etree.fromstring(out_svg.encode("utf-8"))
    score_groups = [el for el in root if el.get("id") == "layer-score"]
    assert len(score_groups) == 1
    assert len(score_groups[0]) == 2
    assert all(p.get("fill") == "none" and not (p.get("d") or "").endswith("Z") for p in score_groups[0])

    dxf_path = export_lightburn_dxf(res, tmp_path / "panel.dxf")
    doc = ezdxf.readfile(str(dxf_path))
    score_pls = [e for e in doc.modelspace().query("LWPOLYLINE") if e.dxf.layer == "SCORE"]
    assert len(score_pls) == 2
    assert all(not pl.closed for pl in score_pls)
    val = validate_exports(out_svg, dxf_path)
    assert val["valid"] is True
    assert preflight_report(res)["score_path_count"] == 2


def test_gradient_bands_posterizes_linear_and_radial() -> None:
    svg_lin = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <defs>
        <linearGradient id="lg" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#ff0000"/>
          <stop offset="50%" stop-color="#ffff00"/>
          <stop offset="100%" stop-color="#0000ff"/>
        </linearGradient>
      </defs>
      <rect x="0" y="0" width="100" height="60" fill="url(#lg)"/>
    </svg>
    """
    res_lin = prepare_cut(svg_lin, width_mm=100.0, gradient_bands=4)
    assert len(res_lin.layers) >= 4
    assert res_lin.overlap_area_mm2 == 0.0

    svg_rad = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <defs>
        <radialGradient id="rg" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#ffffff"/>
          <stop offset="100%" stop-color="#105fa8"/>
        </radialGradient>
      </defs>
      <circle cx="50" cy="50" r="45" fill="url(#rg)"/>
    </svg>
    """
    res_rad = prepare_cut(svg_rad, width_mm=100.0, gradient_bands=4)
    assert len(res_rad.layers) >= 4
    assert res_rad.overlap_area_mm2 == 0.0


def test_validate_exports_rejects_bad_svg(tmp_path: Path) -> None:
    from cutloom.cam.exporters import validate_exports

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 50"><rect x="0" y="0" width="40" height="40" fill="#aa0000"/></svg>'
    res = prepare_cut(svg, width_mm=50.0)
    dxf_path = export_lightburn_dxf(res, tmp_path / "ok.dxf")
    bad_svg = '<svg xmlns="http://www.w3.org/2000/svg"><clipPath id="c"/><g id="empty"></g></svg>'
    report = validate_exports(bad_svg, dxf_path)
    assert report["valid"] is False
    assert report["svg_ok"] is False
    assert report["dxf_ok"] is True
    assert any("clippath" in e.lower() for e in report["errors"])

    # Hex colors containing e+digits (e.g. #1e293b, #f59e0b) must NOT false-positive.
    hex_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">
      <rect x="0" y="0" width="40" height="40" fill="#1e293b"/>
      <rect x="50" y="0" width="40" height="40" fill="#f59e0b"/>
    </svg>
    """
    hex_res = prepare_cut(hex_svg, width_mm=100.0)
    hex_out_svg = export_cricut_svg(hex_res)
    hex_dxf = export_lightburn_dxf(hex_res, tmp_path / "hex.dxf")
    hex_check = validate_exports(hex_out_svg, hex_dxf)
    assert hex_check["valid"] is True
    assert hex_check["errors"] == []

    # Actual scientific notation in a geometry attribute IS still caught.
    sci_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M 1e-5 0 L 10 0 L 10 10 Z" fill="#1e293b"/></svg>'
    sci_check = validate_exports(sci_svg, hex_dxf)
    assert sci_check["svg_ok"] is False
    assert sci_check["svg"]["has_sci_notation"] is True


def test_curve_fit_rounded_rect_and_diamond_no_overshoot() -> None:
    import re
    from cutloom.cam.curve_fit import fit_ring_to_svg_path

    # Diamond with slight vertex noise (like a raster trace): must stay straight-sided with 0 overshoot.
    diamond = [(79.0, 49.9), (66.1, 42.0), (67.0, 41.1), (78.8, 33.9), (91.7, 41.8), (90.8, 42.7)]
    d_dia, _ = fit_ring_to_svg_path(diamond, tol_mm=0.05)
    assert "C " not in d_dia
    nums_d = [float(v) for v in re.findall(r"[-+]?\d+\.?\d*", d_dia)]
    assert min(nums_d[0::2]) >= 66.05 and max(nums_d[0::2]) <= 91.75
    assert min(nums_d[1::2]) >= 33.85 and max(nums_d[1::2]) <= 49.95

    # Sparse rounded-rectangle bar (12 verts): straight edges stay L, zero handle overshoot.
    bar = [
        (58.0, 18.9), (99.8, 18.9), (102.5, 20.1), (103.9, 22.9),
        (103.9, 26.9), (102.5, 29.7), (99.8, 30.9), (58.0, 30.9),
        (55.3, 29.7), (53.9, 26.9), (53.9, 22.9), (55.3, 20.1),
    ]
    d_bar, _ = fit_ring_to_svg_path(bar, tol_mm=0.05)
    assert "L " in d_bar
    nums_b = [float(v) for v in re.findall(r"[-+]?\d+\.?\d*", d_bar)]
    assert min(nums_b[0::2]) >= 53.8 and max(nums_b[0::2]) <= 104.0
    assert min(nums_b[1::2]) >= 18.8 and max(nums_b[1::2]) <= 31.0

    # End-to-end check on demo/flat_badge_600x300.png when present.
    demo_png = Path(__file__).resolve().parents[1] / "demo" / "flat_badge_600x300.png"
    if demo_png.exists():
        from cutloom.eval.diff import compare_raster_to_svg
        from cutloom.inference.classic_trace import trace_raster_classic

        gen = trace_raster_classic(demo_png)
        res = prepare_cut(gen.svg_text, width_mm=120.0, mode="punch-through")
        svg_fit = export_cricut_svg(res, fit_curves=True, tol_mm=0.05)
        diff = compare_raster_to_svg(demo_png, svg_fit)
        assert diff.ssim >= 0.90
        root = etree.fromstring(svg_fit.encode("utf-8"))
        for path_el in root.iter(f"{{{SVG_NS}}}path"):
            nums = [float(v) for v in re.findall(r"[-+]?\d+\.?\d*", path_el.get("d") or "")]
            if nums:
                assert min(nums[0::2]) >= -0.1 and max(nums[0::2]) <= 120.1
                assert min(nums[1::2]) >= -0.1 and max(nums[1::2]) <= 60.1

        # With fine raster trace (simplify_tol=0.35) and sub-pixel tol_mm=0.12,
        # curve_fit produces smooth cubics and cuts node count drastically.
        gen_fine = trace_raster_classic(demo_png, simplify_tol=0.35)
        res_fine = prepare_cut(gen_fine.svg_text, width_mm=120.0, mode="punch-through")
        svg_smooth = export_cricut_svg(res_fine, fit_curves=True, tol_mm=0.12)
        rep_smooth = preflight_report(res_fine, fit_curves=True, tol_mm=0.12)
        assert rep_smooth["exported_node_count"] < rep_smooth["raw_node_count"] * 0.45
        assert svg_smooth.count(" C ") >= 50
        assert compare_raster_to_svg(demo_png, svg_smooth).ssim >= 0.93


def test_ciede2000_oracal_blues_never_snap_to_violet() -> None:
    from cutloom.cam.palettes import snap_color_to_palette

    for blue_hex in ("#1d4ed8", "#0000ff", "#2563eb", "#105fa8"):
        match = snap_color_to_palette(blue_hex, "oracal-651")
        assert match["code"] != "040", f"{blue_hex} unexpectedly snapped to Violet: {match}"
        assert "Blue" in match["name"], f"{blue_hex} snapped to non-blue swatch: {match}"


def test_score_strokes_preserves_sanitize_report() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 75">
      <rect x="5" y="5" width="110" height="65" fill="#1e293b"/>
      <text x="60" y="42" text-anchor="middle" font-family="Arial" font-weight="bold" font-size="14" fill="#ffffff">PANEL</text>
      <line x1="25" y1="5" x2="25" y2="70" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=120.0, score_strokes=True, min_sliver_mm=0.8)
    assert res.sanitize_report is not None
    assert len(res.score_paths) == 1
    rep = preflight_report(res)
    assert rep["sanitize"] is not None
    assert rep["sanitize"]["text_elements_outlined"] >= 1


def test_strip_bg_with_score_strokes_drops_background_rect() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
      <rect x="0" y="0" width="100" height="60" fill="#ffffff"/>
      <rect x="20" y="10" width="60" height="40" fill="#ff0000"/>
      <line x1="50" y1="10" x2="50" y2="50" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, strip_bg=True, score_strokes=True)
    assert [lyr.color_hex for lyr in res.layers] == ["#ff0000"]
    assert len(res.score_paths) == 1
    assert res.sanitize_report is not None
    assert res.sanitize_report.alpha_bg_dropped is True


def test_fit_curves_toggle_and_per_layer_exported_node_counts() -> None:
    grad_svg = Path(__file__).resolve().parents[1] / "demo" / "gradient_sticker.svg"
    if grad_svg.exists():
        svg_text = grad_svg.read_text(encoding="utf-8")
    else:
        svg_text = """
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
          <defs>
            <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#ff0000"/>
              <stop offset="100%" stop-color="#0000ff"/>
            </linearGradient>
          </defs>
          <circle cx="50" cy="50" r="40" fill="url(#g)"/>
        </svg>
        """
    res = prepare_cut(svg_text, width_mm=80.0, gradient_bands=4)
    svg_fit = export_cricut_svg(res, fit_curves=True)
    svg_raw = export_cricut_svg(res, fit_curves=False)
    rep_fit = preflight_report(res, fit_curves=True)
    rep_raw = preflight_report(res, fit_curves=False)

    assert " C " in svg_fit
    assert " C " not in svg_raw
    assert rep_fit["exported_node_count"] < rep_fit["raw_node_count"]
    assert rep_raw["exported_node_count"] == rep_raw["raw_node_count"]
    assert sum(lyr["exported_node_count"] for lyr in rep_fit["layers"]) == rep_fit["exported_node_count"]
    assert sum(lyr["exported_node_count"] for lyr in rep_raw["layers"]) == rep_raw["exported_node_count"]










