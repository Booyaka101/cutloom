"""Tests for CutLoom SVG sanitizer and visual diff evaluator."""

from __future__ import annotations

import io
import math

import pytest
from lxml import etree
from PIL import Image
from svgpathtools import parse_path

from cutloom.eval.diff import (
    DiffResult,
    compare_raster_to_svg,
    render_svg_png,
)
from cutloom.svg.sanitize import (
    CropBox,
    SanitizeReport,
    compute_inverse_crop,
    extract_gradient_defs,
    sanitize_svg,
)


def _local(tag: str) -> str:
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def test_compute_inverse_crop_landscape_and_portrait() -> None:
    crop = compute_inverse_crop(1200, 600, pad_size=2048, svg_size=1024)
    assert isinstance(crop, CropBox)
    assert crop.x == pytest.approx(0.0)
    assert crop.y == pytest.approx(256.0)
    assert crop.width == pytest.approx(1024.0)
    assert crop.height == pytest.approx(512.0)
    assert crop.orig_w == 1200
    assert crop.orig_h == 600

    portrait = compute_inverse_crop(600, 1200, pad_size=2048, svg_size=1024)
    assert portrait.x == pytest.approx(256.0)
    assert portrait.y == pytest.approx(0.0)
    assert portrait.width == pytest.approx(512.0)
    assert portrait.height == pytest.approx(1024.0)

    square = compute_inverse_crop(1000, 1000)
    assert (square.x, square.y, square.width, square.height) == (0.0, 0.0, 1024.0, 1024.0)

    with pytest.raises(ValueError):
        compute_inverse_crop(0, 100)


def test_repair_truncated_xml() -> None:
    broken = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<g id="layer1">'
        '<rect x="10" y="10" width="30" height="30" fill="#ff0000"/>'
        '<path d="M 0 0 L 10 10'
    )
    cleaned, report = sanitize_svg(broken)
    assert isinstance(report, SanitizeReport)
    assert report.xml_repaired is True
    root = etree.fromstring(cleaned.encode("utf-8"))
    assert _local(root.tag) == "svg"
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    assert paths[0].get("fill") == "#ff0000"


def test_duplicate_ids_and_references_rewritten() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<linearGradient id="g1"><stop offset="0" stop-color="#ff0000"/></linearGradient>'
        '<rect x="0" y="0" width="50" height="100" fill="url(#g1)"/>'
        '<linearGradient id="g1"><stop offset="0" stop-color="#0000ff"/></linearGradient>'
        '<rect x="50" y="0" width="50" height="100" fill="url(#g1)"/>'
        '<linearGradient id="g2" href="#g1"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.duplicate_ids_fixed == 1

    root = etree.fromstring(cleaned.encode("utf-8"))
    ids = [el.get("id") for el in root.iter() if el.get("id")]
    assert len(ids) == len(set(ids)), f"Duplicate IDs remain: {ids}"

    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 2
    assert paths[0].get("fill") == "url(#g1)"
    assert paths[1].get("fill") == "url(#g1_dup1)"

    g2 = [el for el in root.iter() if el.get("id") == "g2"]
    assert len(g2) == 1
    assert g2[0].get("href") == "#g1_dup1"


def test_letterbox_margin_and_strip_bg() -> None:
    crop = compute_inverse_crop(1200, 600, pad_size=2048, svg_size=1024)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">'
        '<rect x="0" y="0" width="1024" height="256" fill="#7f7f7f"/>'
        '<rect x="0" y="768" width="1024" height="256" fill="rgb(127, 127, 127)"/>'
        '<rect x="0" y="256" width="1024" height="512" fill="#ffffff"/>'
        '<circle cx="512" cy="512" r="100" fill="#ff0000"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg, crop_box=crop, strip_bg=True)
    assert report.alpha_bg_dropped is True
    root = etree.fromstring(cleaned.encode("utf-8"))
    assert root.get("viewBox") == "0 256 1024 512"
    assert root.get("width") == "1200"
    assert root.get("height") == "600"

    # Only the red circle (converted to path) should remain.
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    assert paths[0].get("fill") == "#ff0000"


def test_clip_paths_and_masks_removed() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<clipPath id="cp1"><rect x="0" y="0" width="50" height="50"/></clipPath>'
        '<mask id="m1"><circle cx="50" cy="50" r="40" fill="#fff"/></mask>'
        "</defs>"
        '<g clip-path="url(#cp1)" style="mask:url(#m1);opacity:1">'
        '<rect x="10" y="10" width="80" height="80" fill="#00ff00"/>'
        "</g>"
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.clip_paths_removed == 2
    assert "<clipPath" not in cleaned
    assert "<mask" not in cleaned
    assert "clip-path" not in cleaned
    root = etree.fromstring(cleaned.encode("utf-8"))
    assert not any(_local(el.tag).lower() in ("clippath", "mask") for el in root.iter())


def test_primitives_converted_to_path() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
        '<rect x="10" y="10" width="30" height="20" rx="5" fill="#f00"/>'
        '<circle cx="80" cy="80" r="20" fill="#0f0"/>'
        '<ellipse cx="140" cy="80" rx="25" ry="15" fill="#00f"/>'
        '<polygon points="10,150 40,120 70,150" fill="#ff0"/>'
        '<polyline points="90,150 110,120 130,150" fill="none" stroke="#000" stroke-width="2"/>'
        '<line x1="150" y1="120" x2="190" y2="160" stroke="#333" stroke-width="3"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.primitives_converted == 6
    assert report.strokes_expanded == 2

    root = etree.fromstring(cleaned.encode("utf-8"))
    forbidden = {"rect", "circle", "ellipse", "polygon", "polyline", "line"}
    assert not any(_local(el.tag) in forbidden for el in root.iter())
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 6
    for p in paths:
        assert p.get("d")
        assert p.get("stroke") in (None, "none")


def test_stroked_ring_expands_to_filled_annulus() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<circle cx="50" cy="50" r="30" fill="none" stroke="#112233" stroke-width="4"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.primitives_converted == 1
    assert report.strokes_expanded == 1

    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    ring_path = paths[0]
    assert ring_path.get("fill") == "#112233"
    assert ring_path.get("fill-rule") == "evenodd"
    assert ring_path.get("stroke") == "none"

    sp = parse_path(ring_path.get("d"))
    subpaths = sp.continuous_subpaths()
    # Annulus must have outer ring + inner hole (2 closed subpaths).
    assert len(subpaths) == 2

    # Verify visual area roughly matches pi * (32^2 - 28^2).
    rendered = render_svg_png(cleaned, 200, 200)
    with Image.open(io.BytesIO(rendered)) as im:
        rgba = im.convert("RGBA")
        opaque_px = sum(1 for _, _, _, a in rgba.getdata() if a > 128)
    expected_area_px = math.pi * (32.0**2 - 28.0**2) * (200 / 100) ** 2
    assert opaque_px == pytest.approx(expected_area_px, rel=0.06)


def test_dual_fill_and_stroke_path_splits_cleanly() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<rect id="box" x="20" y="20" width="60" height="60" fill="#ff0000" stroke="#000000" stroke-width="6"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.strokes_expanded == 1
    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 2
    assert paths[0].get("fill") == "#ff0000"
    assert paths[0].get("stroke") == "none"
    assert paths[1].get("fill") == "#000000"
    assert paths[1].get("stroke") == "none"


def test_render_and_compare_raster_to_svg() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<rect x="0" y="0" width="100" height="100" fill="#ffffff"/>'
        '<circle cx="50" cy="50" r="30" fill="#ff0000"/>'
        "</svg>"
    )
    png_bytes = render_svg_png(svg, 128, 128)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    same = compare_raster_to_svg(png_bytes, svg)
    assert isinstance(same, DiffResult)
    assert same.ssim > 0.999
    assert same.mse < 0.5
    assert same.heatmap_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert same.rendered_png.startswith(b"\x89PNG\r\n\x1a\n")

    # Different SVG should yield lower SSIM and higher MSE.
    other_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<rect x="0" y="0" width="100" height="100" fill="#0000ff"/>'
        "</svg>"
    )
    diff = compare_raster_to_svg(png_bytes, other_svg)
    assert diff.ssim < same.ssim
    assert diff.mse > 1000.0


def test_illustrator_style_css_inlined() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs><style>"
        "/* Illustrator export */"
        ".cls-1 { fill: #e11d48; }"
        ".cls-2 { fill: #2563eb; stroke: #10b981; stroke-width: 4; }"
        "</style></defs>"
        '<rect class="cls-1" x="10" y="10" width="30" height="30"/>'
        '<rect class="cls-2" x="50" y="10" width="30" height="30"/>'
        '<rect class="cls-1" style="fill:#f59e0b" x="10" y="55" width="30" height="30"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert "<style" not in cleaned
    assert report.strokes_expanded == 1

    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    # 1 fill (.cls-1) + 2 from .cls-2 (fill + expanded stroke) + 1 inline-overridden = 4 paths.
    assert len(paths) == 4
    styles = [p.get("style") or "" for p in paths]
    fills = [p.get("fill") or "" for p in paths]
    assert "fill:#e11d48" in styles[0]
    assert "fill:#2563eb" in styles[1]
    assert fills[2] == "#10b981"
    # Inline style overrides CSS rule.
    assert "fill:#f59e0b" in styles[3]


def test_repair_truncated_tag_with_gt_in_quoted_attr() -> None:
    broken = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<rect x="0" y="0" width="20" height="20" fill="#22c55e"/>'
        '<path d="M 10 10 L 50 50" data-x="a>b" fill="none" stroke="#000" stroke-wi'
    )
    cleaned, report = sanitize_svg(broken)
    assert report.xml_repaired is True
    assert report.strokes_expanded == 0
    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    # Truncated <path> must be dropped completely, leaving only the valid green rect.
    assert len(paths) == 1
    assert paths[0].get("fill") == "#22c55e"


def test_use_element_expanded_with_transform_and_cycle_guard() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 100 100">'
        "<defs>"
        '<path id="tri" d="M 0 0 L 20 0 L 10 20 Z"/>'
        '<g id="cyc"><use href="#cyc"/></g>'
        "</defs>"
        '<use href="#tri" x="10" y="15" fill="#ff0000"/>'
        '<use xlink:href="#tri" x="40" y="15" fill="#0000ff"/>'
        '<use href="#cyc"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    root = etree.fromstring(cleaned.encode("utf-8"))
    # No <use> elements may remain outside <defs>.
    assert not any(
        _local(el.tag) == "use" and not any(_local(a.tag) == "defs" for a in el.iterancestors())
        for el in root.iter()
    )
    rendered_paths = [
        el
        for el in root.iter()
        if _local(el.tag) == "path" and not any(_local(a.tag) == "defs" for a in el.iterancestors())
    ]
    assert len(rendered_paths) == 2
    fills = [el.getparent().get("fill") for el in rendered_paths]
    assert fills == ["#ff0000", "#0000ff"]


def test_scaled_stroked_circle_has_smooth_curve_sampling() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<g transform="scale(50)">'
        '<circle cx="1" cy="1" r="0.8" fill="none" stroke="#112233" stroke-width="0.1"/>'
        "</g>"
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.strokes_expanded == 1
    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    sp = parse_path(paths[0].get("d"))
    # Two rings (outer + inner); with scale(50) effective length ~125 -> high vertex count (>120 per ring).
    subpaths = sp.continuous_subpaths()
    assert len(subpaths) == 2
    assert len(subpaths[0]) >= 120


def test_render_svg_png_handles_mm_root_units() -> None:
    mm_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="136.0000mm" height="68.0000mm" '
        'viewBox="0 0 136 68">'
        '<rect x="0" y="0" width="136" height="68" fill="#105fa8"/>'
        "</svg>"
    )
    png_bytes = render_svg_png(mm_svg, 200, 100)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png_bytes)) as im:
        assert im.size == (200, 100)

    cm_no_vb = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10cm" height="5cm">'
        '<rect x="0" y="0" width="200" height="100" fill="#e11d48"/>'
        "</svg>"
    )
    png_bytes_2 = render_svg_png(cm_no_vb, 120, 60)
    assert png_bytes_2.startswith(b"\x89PNG\r\n\x1a\n")

    diff = compare_raster_to_svg(png_bytes, mm_svg)
    assert diff.ssim > 0.999


def test_geometric_clip_path_intersects_circle_half_area() -> None:
    from cutloom.svg.sanitize import _path_d_to_shapely

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<clipPath id="half"><rect x="50" y="0" width="50" height="100"/></clipPath>'
        "</defs>"
        '<circle cx="50" cy="50" r="40" fill="#e11d48" clip-path="url(#half)"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert "<clipPath" not in cleaned
    assert "clip-path" not in cleaned
    assert report.clip_paths_removed == 1
    assert report.clip_paths_applied == 1

    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    poly = _path_d_to_shapely(paths[0].get("d"), paths[0].get("fill-rule", "evenodd"))
    expected_half = 0.5 * math.pi * (40.0**2)
    assert poly.area == pytest.approx(expected_half, rel=0.02)
    assert poly.bounds[0] >= 49.9


def test_nested_clip_paths_intersect() -> None:
    from cutloom.svg.sanitize import _path_d_to_shapely

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<clipPath id="c1"><rect x="0" y="0" width="60" height="100"/></clipPath>'
        '<clipPath id="c2"><rect x="20" y="25" width="80" height="50"/></clipPath>'
        "</defs>"
        '<g clip-path="url(#c1)"><g clip-path="url(#c2)">'
        '<rect x="0" y="0" width="100" height="100" fill="#2563eb"/>'
        "</g></g></svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.clip_paths_removed == 2
    assert report.clip_paths_applied == 1
    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    poly = _path_d_to_shapely(paths[0].get("d"), "evenodd")
    # Intersection is [20..60] x [25..75] = 40 * 50 = 2000.
    assert poly.area == pytest.approx(2000.0, rel=0.01)


def test_text_outlined_to_path_and_opt_out() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
        '<text x="100" y="55" text-anchor="middle" font-family="Arial" '
        'font-size="40" font-weight="bold" fill="#112233">CUT</text>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.text_elements_outlined == 1
    assert "<text" not in cleaned
    root = etree.fromstring(cleaned.encode("utf-8"))
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    d = paths[0].get("d") or ""
    assert len(d) > 40
    assert paths[0].get("fill") == "#112233"

    # Opt-out keeps live <text>.
    kept, kept_report = sanitize_svg(svg, outline_text=False)
    assert kept_report.text_elements_outlined == 0
    assert "<text" in kept


def test_filters_patterns_and_embedded_images_warn() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<filter id="blur1"><feGaussianBlur stdDeviation="2"/></filter>'
        '<pattern id="pat1" width="10" height="10" patternUnits="userSpaceOnUse">'
        '<rect width="10" height="10" fill="#10b981"/>'
        "</pattern>"
        "</defs>"
        '<rect x="0" y="0" width="40" height="40" fill="url(#pat1)" filter="url(#blur1)"/>'
        '<image href="photo.png" x="50" y="0" width="40" height="40"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.filters_removed == 1
    assert report.patterns_flattened == 1
    assert report.embedded_images_found == 1
    assert "<filter" not in cleaned
    assert "<pattern" not in cleaned
    assert "filter=" not in cleaned
    assert "#10b981" in cleaned
    assert len(report.warnings) >= 3


def test_extract_gradient_defs_with_inheritance() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 100 100">'
        "<defs>"
        '<linearGradient id="base">'
        '<stop offset="0%" stop-color="#ff0000"/>'
        '<stop offset="100%" stop-color="#0000ff" stop-opacity="0.5"/>'
        "</linearGradient>"
        '<linearGradient id="derived" href="#base" x1="0" y1="0" x2="0" y2="1"/>'
        '<radialGradient id="rg1" cx="50%" cy="50%" r="50%">'
        '<stop offset="0" stop-color="#ffffff"/>'
        '<stop offset="1" stop-color="#000000"/>'
        "</radialGradient>"
        "</defs>"
        "</svg>"
    )
    grads = extract_gradient_defs(svg)
    assert set(grads.keys()) == {"base", "derived", "rg1"}
    assert grads["base"]["type"] == "linear"
    assert grads["base"]["stops"] == [(0.0, "#ff0000", 1.0), (1.0, "#0000ff", 0.5)]
    assert grads["derived"]["stops"] == grads["base"]["stops"]
    assert grads["derived"]["y2"] == 1.0
    assert grads["rg1"]["type"] == "radial"
    assert grads["rg1"]["cx"] == 0.5


def test_duplicate_gradient_in_defs_keeps_first_definition() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<linearGradient id="g1" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#dc2626"/>'
        '<stop offset="100%" stop-color="#991b1b"/>'
        "</linearGradient>"
        '<linearGradient id="g1" x1="0%" y1="0%" x2="0%" y2="100%">'
        '<stop offset="0%" stop-color="#059669"/>'
        '<stop offset="100%" stop-color="#047857"/>'
        "</linearGradient>"
        "</defs>"
        '<circle cx="50" cy="50" r="30" fill="url(#g1)"/>'
        "</svg>"
    )
    cleaned, report = sanitize_svg(svg)
    assert report.duplicate_ids_fixed == 1
    root = etree.fromstring(cleaned.encode("utf-8"))
    ids = [el.get("id") for el in root.iter() if el.get("id")]
    assert len(ids) == len(set(ids))
    # Circle must keep referencing the FIRST definition (red #dc2626 -> #991b1b), matching browsers/resvg.
    paths = [el for el in root.iter() if _local(el.tag) == "path"]
    assert len(paths) == 1
    assert paths[0].get("fill") == "url(#g1)"


def test_text_outline_applies_font_kerning_for_panel_a() -> None:
    import numpy as np

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100">'
        '<rect x="46" y="34" width="68" height="32" rx="4" fill="#f6f6f3"/>'
        '<text x="80" y="54" font-family="Arial, sans-serif" font-size="13" '
        'font-weight="bold" text-anchor="middle" fill="#1c1c1a">PANEL A</text>'
        "</svg>"
    )
    san, rep = sanitize_svg(svg)
    assert rep.text_elements_outlined == 1
    orig_png = render_svg_png(svg, 480, 300)
    san_png = render_svg_png(san, 480, 300)
    p_orig = np.asarray(Image.open(io.BytesIO(orig_png)).convert("RGB"))
    p_san = np.asarray(Image.open(io.BytesIO(san_png)).convert("RGB"))

    def _bbox(arr: np.ndarray) -> tuple[int, int]:
        sub = arr[100:200, 100:380]
        mask = (sub[:, :, 0] < 80) & (sub[:, :, 1] < 80) & (sub[:, :, 2] < 80)
        _, xs = np.where(mask)
        return (int(xs.min() + 100), int(xs.max() + 100))

    ox0, ox1 = _bbox(p_orig)
    sx0, sx1 = _bbox(p_san)
    assert abs(sx0 - ox0) <= 1 and abs(sx1 - ox1) <= 1
    assert compare_raster_to_svg(orig_png, san).ssim > 0.995


def test_render_svg_png_handles_all_decimal_mm_demo_exports() -> None:
    from pathlib import Path

    # Direct decimal mm test matching Cricut SVG export headers.
    for w_mm, h_mm in [("100.0000mm", "50.0000mm"), ("136.0000mm", "76.0000mm"), ("80.0000mm", "80.0000mm")]:
        vw = w_mm.replace("mm", "")
        vh = h_mm.replace("mm", "")
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w_mm}" height="{h_mm}" '
            f'viewBox="0.0000 0.0000 {vw} {vh}"><rect x="0" y="0" width="{vw}" height="{vh}" fill="#1d4ed8"/></svg>'
        )
        png = render_svg_png(svg, 200, 100)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")

    demo_out = Path(__file__).resolve().parents[1] / "demo" / "out"
    for svg_path in sorted(demo_out.glob("*_cut.svg")):
        png = render_svg_png(svg_path.read_text(encoding="utf-8"), 320, 200)
        assert png.startswith(b"\x89PNG\r\n\x1a\n"), svg_path.name






