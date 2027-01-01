"""Tests for auto-satin column digitizing, split-satin, and 6-format machine embroidery export."""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
import zipfile

from click.testing import CliRunner
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pyembroidery
import pytest
from shapely.geometry import Polygon

from cutloom.cam.cutprep import prepare_cut
from cutloom.cam.exporters import export_layer_pack_zip
from cutloom.cli import main
from cutloom.embroidery import (
    EMBROIDERY_DEFAULTS,
    EMBROIDERY_FORMATS,
    FABRIC_PRESETS,
    HARD_MAX_STEP_MM,
    _analyze_polygon_skeleton,
    _apply_corner_short_stitch,
    _sample_branch_rungs,
    _smooth_polyline,
    embroidery_preview_dict,
    layers_to_embroidery,
    resolve_embroidery_preset,
    svg_to_embroidery,
    write_embroidery_files,
)
from cutloom.inference.classic_trace import _trace_skeleton_chains
from cutloom.server import create_app

MIXED_SATIN_BADGE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">
  <circle cx="20" cy="22" r="12" fill="none" stroke="#1d4ed8" stroke-width="3.5"/>
  <path d="M 46 8 L 49 8 L 49 32 L 72 32 L 72 35 L 46 35 Z" fill="#dc2626"/>
  <rect x="10" y="46" width="25" height="25" fill="#15803d"/>
</svg>"""


def _read_pattern_metrics(path: Path) -> tuple[pyembroidery.EmbPattern, float, float, tuple[float, float, float, float]]:
    """Read an embroidery file with pyembroidery and return (pat, max_stitch_step_mm, max_any_step_mm, bounds)."""
    pat = pyembroidery.read(str(path))
    assert pat is not None, f"pyembroidery.read returned None for {path}"
    stitches = pat.stitches
    assert len(stitches) > 0
    max_stitch_step = 0.0
    max_any_step = 0.0
    for i, (x, y, cmd) in enumerate(stitches):
        assert math.isfinite(x) and math.isfinite(y), f"Non-finite coordinate in {path.name}"
        if i == 0:
            continue
        x0, y0, cmd0 = stitches[i - 1]
        step_mm = math.hypot(x - x0, y - y0) / 10.0
        k0 = cmd0 & pyembroidery.COMMAND_MASK
        k1 = cmd & pyembroidery.COMMAND_MASK
        if k1 == pyembroidery.STITCH and k0 == pyembroidery.STITCH:
            max_stitch_step = max(max_stitch_step, step_mm)
        if k1 in (pyembroidery.STITCH, pyembroidery.JUMP):
            max_any_step = max(max_any_step, step_mm)
    bounds = tuple(float(v) for v in pat.bounds())
    return pat, max_stitch_step, max_any_step, bounds


def test_auto_satin_routes_ring_and_l_corner_to_satin_and_badge_to_tatami() -> None:
    cut_res, emb_auto = svg_to_embroidery(
        MIXED_SATIN_BADGE_SVG,
        width_mm=80.0,
        palette="none",
        stitch_mode="auto",
        row_spacing_mm=0.40,
    )
    assert cut_res.width_mm == pytest.approx(80.0)
    assert emb_auto.stats.satin_stitches > 300
    assert emb_auto.stats.underlay_stitches > 0
    assert emb_auto.stats.max_step_mm <= HARD_MAX_STEP_MM

    by_color = {blk.color_hex.lower(): blk for blk in emb_auto.blocks}
    assert set(by_color.keys()) == {"#1d4ed8", "#dc2626", "#15803d"}

    def _roles(blk) -> set[str]:
        return {role for _, _, kind, role in blk.points if kind == "STITCH"}

    # 3.5 mm 'O' ring and 3.0 mm 'L' corner -> satin columns with underlay + lock ties.
    assert "satin" in _roles(by_color["#1d4ed8"])
    assert "fill" not in _roles(by_color["#1d4ed8"])
    assert "underlay" in _roles(by_color["#1d4ed8"])

    assert "satin" in _roles(by_color["#dc2626"])
    assert "fill" not in _roles(by_color["#dc2626"])
    assert "underlay" in _roles(by_color["#dc2626"])

    # 25 mm solid badge -> tatami fill, zero satin.
    assert "fill" in _roles(by_color["#15803d"])
    assert "satin" not in _roles(by_color["#15803d"])

    # Verify short-stitch corner relief actually shortens crowded inner-corner rungs on the 3.0 mm 'L'.
    l_poly = Polygon([(46, 8), (49, 8), (49, 32), (72, 32), (72, 35), (46, 35)])
    analysis = _analyze_polygon_skeleton(l_poly)
    assert analysis is not None
    raw_chains = _trace_skeleton_chains(analysis.skel)
    assert len(raw_chains) >= 1
    pts_px, is_closed = max(raw_chains, key=lambda item: len(item[0]))
    pts_mm = [
        (
            analysis.minx + (cx - analysis.pad) * analysis.px_mm,
            analysis.miny + (ry - analysis.pad) * analysis.px_mm,
        )
        for cx, ry in pts_px
    ]
    smoothed = _smooth_polyline(pts_mm, closed=is_closed, iterations=2)
    raw_rungs = _sample_branch_rungs(
        smoothed,
        is_closed,
        l_poly,
        analysis,
        row_spacing_mm=0.40,
        pull_comp_mm=0.0,
        max_rung_mm=10.0,
    )
    adj_rungs = _apply_corner_short_stitch(raw_rungs, row_spacing_mm=0.40)
    shortened_count = sum(
        1
        for (_, l0, r0), (_, l1, r1) in zip(raw_rungs, adj_rungs)
        if math.hypot(r1[0] - l1[0], r1[1] - l1[1]) < math.hypot(r0[0] - l0[0], r0[1] - l0[1]) - 0.1
    )
    assert shortened_count >= 1, "Expected inner-corner short-stitch relief to activate on 3.0 mm 'L'"

    # Preview payload exposes satin_stitches cleanly.
    preview = embroidery_preview_dict(emb_auto)
    assert preview["stats"]["satin_stitches"] == emb_auto.stats.satin_stitches

    # Backwards-compatible stitch_mode='tatami' emits zero satin stitches.
    _, emb_tatami = svg_to_embroidery(
        MIXED_SATIN_BADGE_SVG,
        width_mm=80.0,
        palette="none",
        stitch_mode="tatami",
    )
    assert emb_tatami.stats.satin_stitches == 0
    assert emb_tatami.stats.stitch_count > 500


def test_satin_underlay_center_walk_vs_contour_and_pull_comp() -> None:
    narrow_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="50" height="20" viewBox="0 0 50 20">'
        '<rect x="5" y="9" width="40" height="2.0" fill="#1d4ed8"/>'
        "</svg>"
    )
    wide_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="50" height="20" viewBox="0 0 50 20">'
        '<rect x="5" y="7.5" width="40" height="5.0" fill="#1d4ed8"/>'
        "</svg>"
    )
    _, emb_narrow = svg_to_embroidery(narrow_svg, width_mm=50.0, palette="none", stitch_mode="auto")
    _, emb_wide = svg_to_embroidery(wide_svg, width_mm=50.0, palette="none", stitch_mode="auto")

    # Narrow 2.0 mm bar uses single-line center-walk underlay (y stays near centerline y=10).
    narrow_u_ys = [y for _, y, k, r in emb_narrow.blocks[0].points if k == "STITCH" and r == "underlay"]
    assert len(narrow_u_ys) >= 10
    assert max(narrow_u_ys) - min(narrow_u_ys) < 0.8

    # Wide 5.0 mm bar uses dual-rail contour underlay (y spans both inset rails, > 2.0 mm apart).
    wide_u_ys = [y for _, y, k, r in emb_wide.blocks[0].points if k == "STITCH" and r == "underlay"]
    assert len(wide_u_ys) >= 20
    assert max(wide_u_ys) - min(wide_u_ys) > 2.0

    # Pull compensation expands satin rail span outward.
    _, emb_pull0 = svg_to_embroidery(wide_svg, width_mm=50.0, palette="none", stitch_mode="auto", pull_comp_mm=0.0)
    _, emb_pull3 = svg_to_embroidery(wide_svg, width_mm=50.0, palette="none", stitch_mode="auto", pull_comp_mm=0.3)
    ys0 = [y for _, y, k, r in emb_pull0.blocks[0].points if k == "STITCH" and r == "satin"]
    ys3 = [y for _, y, k, r in emb_pull3.blocks[0].points if k == "STITCH" and r == "satin"]
    assert (max(ys3) - min(ys3)) > (max(ys0) - min(ys0)) + 0.4


def test_split_satin_cap_staggering_and_wide_fallback() -> None:
    wide_bar_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="30" viewBox="0 0 60 30">'
        '<rect x="5" y="10" width="50" height="10" fill="#1d4ed8"/>'
        "</svg>"
    )
    _, emb_split = svg_to_embroidery(
        wide_bar_svg,
        width_mm=60.0,
        palette="none",
        stitch_mode="satin",
        satin_split_mm=7.0,
        row_spacing_mm=0.50,
    )
    assert emb_split.stats.satin_stitches > 100
    assert emb_split.stats.max_step_mm <= HARD_MAX_STEP_MM

    pts = emb_split.blocks[0].points
    satin_steps = [
        math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
        for i in range(1, len(pts))
        if pts[i][2] == "STITCH" and pts[i][3] == "satin"
    ]
    assert satin_steps
    assert max(satin_steps) <= 7.0, f"Split-satin step exceeded cap: {max(satin_steps)}"

    # Interior split-satin y coordinates should be staggered across >= 2 distinct heights.
    interior_ys = {
        round(y, 1)
        for _, y, k, r in pts
        if k == "STITCH" and r == "satin" and 11.5 < y < 18.5
    }
    assert len(interior_ys) >= 2, f"Expected staggered split-satin midpoints, got {interior_ys}"

    # Very wide 30 mm square exceeds 2 * satin_split_mm -> falls back cleanly to tatami.
    huge_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">'
        '<rect x="5" y="5" width="30" height="30" fill="#dc2626"/>'
        "</svg>"
    )
    _, emb_fallback = svg_to_embroidery(
        huge_svg,
        width_mm=40.0,
        palette="none",
        stitch_mode="satin",
        satin_split_mm=7.0,
    )
    assert emb_fallback.stats.satin_stitches == 0
    assert emb_fallback.stats.stitch_count > 200


def test_satin_handles_t_and_x_junctions_cleanly() -> None:
    tx_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40" viewBox="0 0 80 40">
      <path d="M 5 5 L 30 5 L 30 8 L 19 8 L 19 32 L 16 32 L 16 8 L 5 8 Z" fill="#1d4ed8"/>
      <path d="M 45 17 L 56 17 L 56 6 L 59 6 L 59 17 L 70 17 L 70 20 L 59 20 L 59 31 L 56 31 L 56 20 L 45 20 Z" fill="#dc2626"/>
    </svg>"""
    _, emb = svg_to_embroidery(tx_svg, width_mm=80.0, palette="none", stitch_mode="auto")
    assert emb.stats.satin_stitches > 200
    assert emb.stats.max_step_mm <= HARD_MAX_STEP_MM
    for blk in emb.blocks:
        satin_pts = [p for p in blk.points if p[2] == "STITCH" and p[3] == "satin"]
        assert len(satin_pts) > 50


def test_all_six_embroidery_formats_roundtrip_via_pyembroidery(tmp_path: Path) -> None:
    assert EMBROIDERY_FORMATS == ("pes", "dst", "jef", "vp3", "exp", "xxx")
    _, emb = svg_to_embroidery(
        MIXED_SATIN_BADGE_SVG,
        width_mm=80.0,
        palette="dmc",
        stitch_mode="auto",
    )

    extra = {fmt: tmp_path / f"badge.{fmt}" for fmt in EMBROIDERY_FORMATS if fmt not in ("pes", "dst")}
    written = write_embroidery_files(
        emb,
        pes_path=tmp_path / "badge.pes",
        dst_path=tmp_path / "badge.dst",
        extra_paths=extra,
    )
    assert len(written) == 6

    for fmt in EMBROIDERY_FORMATS:
        out_path = tmp_path / f"badge.{fmt}"
        assert out_path.is_file() and out_path.stat().st_size > 0
        pat, max_stitch_step, max_any_step, (minx, miny, maxx, maxy) = _read_pattern_metrics(out_path)
        assert pat.count_stitches() > 500, f"{fmt} had too few stitches"
        assert (maxx - minx) > 100.0 and (maxy - miny) > 100.0, f"{fmt} bounds too small: {(minx, miny, maxx, maxy)}"
        assert max_stitch_step <= 12.1, f"{fmt} max STITCH step {max_stitch_step:.2f} mm > 12.1 mm"
        # VP3 uses single trimmed carriage moves after TRIM; all other formats keep every jump <= 12.1 mm.
        if fmt != "vp3":
            assert max_any_step <= 12.1, f"{fmt} max step {max_any_step:.2f} mm > 12.1 mm"
        # Color-table formats preserve all 3 threads (.dst and .exp are stitch-only).
        if fmt in ("pes", "jef", "vp3", "xxx"):
            assert len(pat.threadlist) == 3, f"{fmt} expected 3 threads, got {len(pat.threadlist)}"

    with pytest.raises(ValueError, match="Unsupported embroidery format"):
        write_embroidery_files(emb, extra_paths={"hus": tmp_path / "bad.hus"})


def test_cli_multiformat_and_stitch_mode_across_commands(tmp_path: Path) -> None:
    svg_path = tmp_path / "mixed.svg"
    svg_path.write_text(MIXED_SATIN_BADGE_SVG, encoding="utf-8")
    runner = CliRunner()

    # 1. to-embroidery with all 6 formats + --stitch-mode auto + --satin-max-width
    outs = {fmt: tmp_path / f"direct.{fmt}" for fmt in EMBROIDERY_FORMATS}
    res = runner.invoke(
        main,
        [
            "to-embroidery",
            str(svg_path),
            "--pes", str(outs["pes"]),
            "--dst", str(outs["dst"]),
            "--jef", str(outs["jef"]),
            "--vp3", str(outs["vp3"]),
            "--exp", str(outs["exp"]),
            "--xxx", str(outs["xxx"]),
            "--stitch-mode", "auto",
            "--satin-max-width", "6.5",
            "--width-mm", "80",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "satin" in res.output.lower()
    for fmt, p in outs.items():
        assert p.is_file() and p.stat().st_size > 0, f"Missing {fmt}"
        assert pyembroidery.read(str(p)).count_stitches() > 500

    # 2. prep-svg with --jef --vp3 --stitch-mode tatami + --report
    prep_jef = tmp_path / "prep.jef"
    prep_vp3 = tmp_path / "prep.vp3"
    prep_rep = tmp_path / "prep_report.json"
    res_prep = runner.invoke(
        main,
        [
            "prep-svg",
            str(svg_path),
            "--jef", str(prep_jef),
            "--vp3", str(prep_vp3),
            "--stitch-mode", "tatami",
            "--satin-max-width", "6.5",
            "--report", str(prep_rep),
        ],
    )
    assert res_prep.exit_code == 0, res_prep.output
    assert prep_jef.is_file() and prep_vp3.is_file()
    rep = json.loads(prep_rep.read_text(encoding="utf-8"))
    assert rep["embroidery"]["satin_stitches"] == 0

    # 3. convert with classic raster tracer + --exp --xxx --stitch-mode auto
    png_path = tmp_path / "ring.png"
    img = Image.new("RGB", (200, 200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse((30, 30, 170, 170), outline=(29, 78, 216), width=12)
    img.save(png_path)
    conv_exp = tmp_path / "conv.exp"
    conv_xxx = tmp_path / "conv.xxx"
    res_conv = runner.invoke(
        main,
        [
            "convert",
            str(png_path),
            "--tracer", "classic",
            "--strip-bg",
            "--width-mm", "80",
            "--exp", str(conv_exp),
            "--xxx", str(conv_xxx),
            "--stitch-mode", "auto",
            "--satin-max-width", "6.5",
        ],
    )
    assert res_conv.exit_code == 0, res_conv.output
    assert conv_exp.is_file() and conv_xxx.is_file()
    assert pyembroidery.read(str(conv_exp)).count_stitches() > 50
    assert pyembroidery.read(str(conv_xxx)).count_stitches() > 50


def test_server_and_zip_multiformat_and_satin_api(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    prep = client.post("/api/prep-svg", json={"svg_text": MIXED_SATIN_BADGE_SVG, "width_mm": 80.0})
    assert prep.status_code == 200, prep.text
    job_id = prep.json()["job_id"]
    for fmt in EMBROIDERY_FORMATS:
        assert fmt in prep.json()["downloads"]

    # Validation errors on bad satin params
    assert client.post("/api/embroidery", json={"job_id": job_id, "stitch_mode": "zigzag"}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "satin_max_width_mm": 0.2}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "satin_split_mm": 25.0}).status_code == 400

    # Auto-satin API call
    emb_res = client.post(
        "/api/embroidery",
        json={
            "job_id": job_id,
            "stitch_mode": "auto",
            "satin_max_width_mm": 6.5,
            "satin_split_mm": 7.0,
            "palette": "dmc",
        },
    )
    assert emb_res.status_code == 200, emb_res.text
    emb = emb_res.json()
    assert emb["stats"]["satin_stitches"] > 300
    assert emb["options"]["stitch_mode"] == "auto"

    for fmt in EMBROIDERY_FORMATS:
        dl = client.get(emb["downloads"][fmt])
        assert dl.status_code == 200, f"Download failed for {fmt}: {dl.text}"
        out = tmp_path / f"api.{fmt}"
        out.write_bytes(dl.content)
        pat, max_stitch_step, _, _ = _read_pattern_metrics(out)
        assert pat.count_stitches() > 500
        assert max_stitch_step <= 12.1

    # ZIP download includes all 6 embroidery formats.
    zip_dl = client.get(f"/api/download/{job_id}/zip")
    assert zip_dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_dl.content), "r") as zf:
        names = set(zf.namelist())
    for fmt in EMBROIDERY_FORMATS:
        assert any(n.endswith(f".{fmt}") for n in names), f"Missing .{fmt} in ZIP: {names}"

    # Lazy download on fresh job (before /api/embroidery is called) works for .jef directly.
    fresh = client.post("/api/prep-svg", json={"svg_text": MIXED_SATIN_BADGE_SVG, "width_mm": 80.0})
    fresh_id = fresh.json()["job_id"]
    lazy_jef = client.get(f"/api/download/{fresh_id}/jef")
    assert lazy_jef.status_code == 200 and len(lazy_jef.content) > 100

    # Also check direct export_layer_pack_zip includes all 6 formats.
    cut_res = prepare_cut(MIXED_SATIN_BADGE_SVG, width_mm=80.0)
    emb_obj = layers_to_embroidery(cut_res.layers, cut_res.width_mm, cut_res.height_mm, stitch_mode="auto")
    pack = export_layer_pack_zip(cut_res, stem="satin-pack", emb_result=emb_obj)
    with zipfile.ZipFile(io.BytesIO(pack), "r") as zf:
        pack_names = set(zf.namelist())
    for fmt in EMBROIDERY_FORMATS:
        assert f"satin-pack.{fmt}" in pack_names


def test_fabric_presets_defaults_and_web_parity() -> None:
    import re

    assert EMBROIDERY_DEFAULTS == {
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
    assert set(FABRIC_PRESETS) == {"light_cotton", "patch_twill", "stretchy_knit", "cap"}

    resolved_knit = resolve_embroidery_preset("stretchy_knit")
    assert resolved_knit["row_spacing_mm"] == 0.42
    assert resolved_knit["pull_comp_mm"] == 0.35
    assert resolved_knit["underlay"] is True
    assert resolved_knit["satin_max_width_mm"] == 6.0
    assert resolved_knit["satin_split_mm"] == 6.5

    overridden = resolve_embroidery_preset("stretchy_knit", {"pull_comp_mm": 0.1, "underlay": None})
    assert overridden["pull_comp_mm"] == 0.1
    assert overridden["underlay"] is True
    assert overridden["row_spacing_mm"] == 0.42

    with pytest.raises(ValueError, match="Unknown fabric_preset"):
        resolve_embroidery_preset("velvet")

    # Verify CLI, server, and web/src/presets.ts share the exact same defaults.
    from cutloom import cli, server

    assert cli._EMB_DEFAULTS == EMBROIDERY_DEFAULTS
    assert server._EMB_DEFAULTS == EMBROIDERY_DEFAULTS

    presets_ts = (Path(__file__).resolve().parents[1] / "web" / "src" / "presets.ts").read_text(encoding="utf-8")
    for key in ("row_spacing_mm", "stitch_length_mm", "fill_angle_deg", "trim_jump_mm", "pull_comp_mm", "satin_max_width_mm", "satin_split_mm"):
        m = re.search(rf"DEFAULT_EMBROIDERY_OPTIONS[\s\S]*?{key}:\s*([0-9.\-]+)", presets_ts)
        assert m is not None, f"Missing {key} in web/src/presets.ts"
        assert float(m.group(1)) == pytest.approx(float(EMBROIDERY_DEFAULTS[key]))
    for preset_name, params in FABRIC_PRESETS.items():
        block = re.search(rf"{preset_name}:\s*\{{([\s\S]*?)\}}", presets_ts)
        assert block is not None, f"Missing preset {preset_name} in web/src/presets.ts"
        for pk, pv in params.items():
            if isinstance(pv, bool):
                assert re.search(rf"{pk}:\s*{str(pv).lower()}", block.group(1))
            else:
                pm = re.search(rf"{pk}:\s*([0-9.\-]+)", block.group(1))
                assert pm is not None and float(pm.group(1)) == pytest.approx(float(pv))


def test_layer_stitch_modes_override_including_run_and_bean_outlines() -> None:
    # Green square has a centered hole so run/bean must digitize both exterior and hole rings with a trim.
    donut_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">
      <circle cx="20" cy="22" r="12" fill="none" stroke="#1d4ed8" stroke-width="3.5"/>
      <path d="M 46 8 L 49 8 L 49 32 L 72 32 L 72 35 L 46 35 Z" fill="#dc2626"/>
      <path fill="#15803d" fill-rule="evenodd" d="M 10 45 L 42 45 L 42 77 L 10 77 Z M 20 55 L 32 55 L 32 67 L 20 67 Z"/>
    </svg>"""
    cut_res = prepare_cut(donut_svg, width_mm=80.0, palette="none")
    id_by_hex = {lyr.color_hex.lower(): lyr.id for lyr in cut_res.layers}
    ring_id = id_by_hex["#1d4ed8"]
    corner_id = id_by_hex["#dc2626"]
    hole_sq_id = id_by_hex["#15803d"]

    emb_run = layers_to_embroidery(
        cut_res.layers,
        cut_res.width_mm,
        cut_res.height_mm,
        stitch_mode="auto",
        layer_stitch_modes={
            ring_id: "tatami",
            corner_id: "satin",
            hole_sq_id: "run",
        },
    )
    blk_run = {b.layer_id: b for b in emb_run.blocks}
    assert blk_run[ring_id].stitch_mode == "tatami"
    assert not any(r == "satin" for _, _, k, r in blk_run[ring_id].points if k == "STITCH")
    assert blk_run[corner_id].stitch_mode == "satin"
    assert any(r == "satin" for _, _, k, r in blk_run[corner_id].points if k == "STITCH")

    sq_run_pts = blk_run[hole_sq_id].points
    assert blk_run[hole_sq_id].stitch_mode == "run"
    sq_run_roles = {r for _, _, k, r in sq_run_pts if k == "STITCH"}
    assert "outline" in sq_run_roles
    assert "fill" not in sq_run_roles and "satin" not in sq_run_roles
    # Both exterior (x near 10 or 42) and interior hole (x in [20, 32], y in [55, 67]) must be stitched.
    assert any(x <= 11.0 or x >= 41.0 for x, _, k, r in sq_run_pts if k == "STITCH" and r == "outline")
    assert any(19.5 <= x <= 32.5 and 54.5 <= y <= 67.5 for x, y, k, r in sq_run_pts if k == "STITCH" and r == "outline")
    # Separated exterior and hole rings (> 2.0 mm trim_jump_mm) should include a jump between rings.
    assert any(k == "JUMP" for _, _, k, _ in sq_run_pts)
    assert emb_run.stats.max_step_mm <= HARD_MAX_STEP_MM

    # Bean outline yields substantially more stitches than single-pass run.
    emb_bean = layers_to_embroidery(
        cut_res.layers,
        cut_res.width_mm,
        cut_res.height_mm,
        stitch_mode="auto",
        layer_stitch_modes={hole_sq_id: "bean"},
    )
    blk_bean = {b.layer_id: b for b in emb_bean.blocks}
    assert blk_bean[hole_sq_id].stitch_mode == "bean"
    assert blk_bean[hole_sq_id].stitch_count > blk_run[hole_sq_id].stitch_count * 2
    assert emb_bean.stats.max_step_mm <= HARD_MAX_STEP_MM

    preview = embroidery_preview_dict(emb_bean)
    assert all("stitch_mode" in b for b in preview["blocks"])
    assert {b["layer_id"]: b["stitch_mode"] for b in preview["blocks"]}[hole_sq_id] == "bean"

    with pytest.raises(ValueError, match="Invalid stitch mode"):
        layers_to_embroidery(
            cut_res.layers,
            cut_res.width_mm,
            cut_res.height_mm,
            layer_stitch_modes={ring_id: "zigzag"},
        )
    with pytest.raises(ValueError, match="non-empty"):
        layers_to_embroidery(
            cut_res.layers,
            cut_res.width_mm,
            cut_res.height_mm,
            layer_stitch_modes={"": "tatami"},
        )


def test_cli_preset_parity_satin_split_and_zip_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svg_path = tmp_path / "badge.svg"
    svg_path.write_text(MIXED_SATIN_BADGE_SVG, encoding="utf-8")
    cut_res = prepare_cut(MIXED_SATIN_BADGE_SVG, width_mm=80.0, palette="none")
    id_by_hex = {lyr.color_hex.lower(): lyr.id for lyr in cut_res.layers}
    ring_id = id_by_hex["#1d4ed8"]
    badge_id = id_by_hex["#15803d"]

    runner = CliRunner()
    help_root = runner.invoke(main, ["--help"])
    assert "CutLoom (CutLoom)" not in help_root.output
    assert "CutLoom / CutLoom" not in help_root.output

    # Worked example parity between CLI to-embroidery and POST /api/embroidery.
    pes_knit = tmp_path / "knit.pes"
    res_cli = runner.invoke(
        main,
        [
            "to-embroidery",
            str(svg_path),
            "--pes", str(pes_knit),
            "--width-mm", "80",
            "--palette", "none",
            "--fabric-preset", "stretchy_knit",
            "--layer-stitch", f"{ring_id}=tatami",
            "--layer-stitch", f"{badge_id}=run",
        ],
    )
    assert res_cli.exit_code == 0, res_cli.output
    pat_knit, max_stitch, _, _ = _read_pattern_metrics(pes_knit)
    assert max_stitch <= HARD_MAX_STEP_MM

    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    api_res = client.post(
        "/api/embroidery",
        json={
            "svg_text": MIXED_SATIN_BADGE_SVG,
            "width_mm": 80.0,
            "palette": "none",
            "fabric_preset": "stretchy_knit",
            "layer_stitch_modes": {ring_id: "tatami", badge_id: "run"},
        },
    )
    assert api_res.status_code == 200, api_res.text
    api_stitches = api_res.json()["stats"]["total_stitches"]
    assert f"{api_stitches} stitches" in res_cli.output

    # Explicit --pull-comp overrides --fabric-preset stretchy_knit.
    pes_override = tmp_path / "override.pes"
    res_ov = runner.invoke(
        main,
        [
            "to-embroidery",
            str(svg_path),
            "--pes", str(pes_override),
            "--width-mm", "80",
            "--palette", "none",
            "--fabric-preset", "stretchy_knit",
            "--pull-comp", "0.1",
            "--layer-stitch", f"{ring_id}=tatami",
            "--layer-stitch", f"{badge_id}=run",
        ],
    )
    assert res_ov.exit_code == 0, res_ov.output
    api_ov = client.post(
        "/api/embroidery",
        json={
            "svg_text": MIXED_SATIN_BADGE_SVG,
            "width_mm": 80.0,
            "palette": "none",
            "fabric_preset": "stretchy_knit",
            "pull_comp_mm": 0.1,
            "layer_stitch_modes": {ring_id: "tatami", badge_id: "run"},
        },
    )
    assert api_ov.status_code == 200, api_ov.text
    assert f"{api_ov.json()['stats']['total_stitches']} stitches" in res_ov.output

    # --satin-split parity on prep-svg, convert, and batch.
    for cmd_name in ("prep-svg", "convert", "batch", "to-embroidery"):
        h = runner.invoke(main, [cmd_name, "--help"])
        assert h.exit_code == 0
        assert "--satin-split" in h.output
        assert "--fabric-preset" in h.output
        assert "--layer-stitch" in h.output

    # Verify prep-svg --zip logs warning instead of silently swallowing embroidery failure.
    import cutloom.embroidery as emb_mod

    def _boom(*_args, **_kwargs):
        raise RuntimeError("forced embroidery failure")

    monkeypatch.setattr(emb_mod, "layers_to_embroidery", _boom)
    zip_path = tmp_path / "warn_pack.zip"
    rep_path = tmp_path / "warn_report.json"
    res_warn = runner.invoke(
        main,
        [
            "prep-svg",
            str(svg_path),
            "--zip", str(zip_path),
            "--report", str(rep_path),
        ],
    )
    assert res_warn.exit_code == 0, res_warn.output
    assert "[WARN]" in res_warn.output
    assert "forced embroidery failure" in res_warn.output
    assert zip_path.is_file() and zip_path.stat().st_size > 0
    rep_data = json.loads(rep_path.read_text(encoding="utf-8"))
    assert any("forced embroidery failure" in w for w in rep_data.get("warnings", []))

    # Malformed or invalid --layer-stitch and invalid --satin-split on --zip fail cleanly.
    res_bad = runner.invoke(main, ["to-embroidery", str(svg_path), "--layer-stitch", "missing_equals"])
    assert res_bad.exit_code != 0
    res_bad_mode = runner.invoke(
        main,
        ["prep-svg", str(svg_path), "--zip", str(tmp_path / "bad.zip"), "--layer-stitch", f"{ring_id}=zigzag"],
    )
    assert res_bad_mode.exit_code != 0
    monkeypatch.undo()
    res_bad_split = runner.invoke(
        main,
        ["prep-svg", str(svg_path), "--zip", str(tmp_path / "bad2.zip"), "--satin-split", "99"],
    )
    assert res_bad_split.exit_code != 0
