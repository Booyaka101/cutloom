"""Tests for embroidery digitizing, DMC/Madeira palettes, offset/kerf, mat limit, and ZIP packs."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import ezdxf
import pyembroidery
import pytest

from cutloom.cam.cutprep import prepare_cut
from cutloom.cam.exporters import export_layer_pack_zip, preflight_report
from cutloom.cam.palettes import list_palettes, snap_color_to_palette
from cutloom.embroidery import (
    embroidery_preview_dict,
    layers_to_embroidery,
    svg_to_embroidery,
    write_embroidery_files,
)


def test_dmc_and_madeira_palettes() -> None:
    ids = {p["id"]: p["swatch_count"] for p in list_palettes()}
    assert ids["dmc"] >= 50
    assert ids["madeira"] >= 15
    assert {"oracal-651", "siser-htv", "laser-basic"}.issubset(ids.keys())

    dmc_blue = snap_color_to_palette("#1d4ed8", "dmc")
    assert "Blue" in dmc_blue["name"]
    mad_blue = snap_color_to_palette("#1d4ed8", "madeira")
    assert "Blue" in mad_blue["name"]

    # Alias compatibility for CutLoom's "oracal651".
    alias = snap_color_to_palette("#105fa8", "oracal651")
    assert alias["code"] == "049"


def test_embroidery_pes_and_dst_roundtrip(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
      <rect x="10" y="10" width="35" height="40" fill="#1d4ed8"/>
      <circle cx="70" cy="30" r="18" fill="#dc2626"/>
    </svg>
    """
    cut_res, emb_res = svg_to_embroidery(
        svg,
        width_mm=60.0,
        num_colors=2,
        palette="dmc",
        row_spacing_mm=0.8,
        stitch_length_mm=3.5,
    )
    assert cut_res.width_mm == pytest.approx(60.0)
    assert emb_res.stats.total_stitches > 100
    assert emb_res.stats.color_blocks == 2
    assert emb_res.stats.max_step_mm <= 11.5
    assert emb_res.stats.est_minutes > 0

    pes_path = tmp_path / "badge.pes"
    dst_path = tmp_path / "badge.dst"
    written = write_embroidery_files(emb_res, pes_path=pes_path, dst_path=dst_path)
    assert len(written) == 2
    assert pes_path.exists() and dst_path.exists()

    read_pes = pyembroidery.read_pes(str(pes_path))
    read_dst = pyembroidery.read_dst(str(dst_path))
    assert read_pes.count_stitches() > 100
    assert read_dst.count_stitches() > 100
    assert len(read_pes.threadlist) == 2

    preview = embroidery_preview_dict(emb_res)
    parsed = json.loads(json.dumps(preview))
    assert parsed["stats"]["total_stitches"] == emb_res.stats.stitch_count
    assert len(parsed["blocks"]) == 2
    assert all(len(blk["points"]) > 10 for blk in parsed["blocks"])


def test_offset_contour_die_cut_sticker() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="30" y="30" width="40" height="40" fill="#dc2626"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, mode="punch-through", offset_mm=3.0)
    assert res.overlap_area_mm2 == 0.0
    assert res.layers[0].id == "layer-offset"
    assert res.layers[0].color_hex == "#ffffff"
    minx, miny, maxx, maxy = res.layers[0].polygons[0].bounds
    assert minx == pytest.approx(27.0, abs=0.1)
    assert miny == pytest.approx(27.0, abs=0.1)
    assert maxx == pytest.approx(73.0, abs=0.1)
    assert maxy == pytest.approx(73.0, abs=0.1)


def test_kerf_compensation_expands_exterior_and_shrinks_hole() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <path fill="#111111" fill-rule="evenodd"
            d="M 30 30 L 70 30 L 70 70 L 30 70 Z M 40 40 L 60 40 L 60 60 L 40 60 Z"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, kerf_mm=0.2)
    poly = res.layers[0].polygons[0]
    minx, miny, maxx, maxy = poly.bounds
    assert (maxx - minx) == pytest.approx(40.2, abs=0.02)
    assert (maxy - miny) == pytest.approx(40.2, abs=0.02)
    assert len(poly.interiors) == 1
    h_xs = [p[0] for p in poly.interiors[0].coords]
    assert (max(h_xs) - min(h_xs)) == pytest.approx(19.8, abs=0.02)


def test_cricut_mat_limit_warning() -> None:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><rect x="10" y="10" width="80" height="30" fill="#1d4ed8"/></svg>'
    ok_res = prepare_cut(svg, width_mm=120.0)
    assert not any("292" in w for w in preflight_report(ok_res)["warnings"])

    big_res = prepare_cut(svg, width_mm=320.0)
    rep = preflight_report(big_res)
    assert any("292" in w for w in big_res.warnings)
    assert any("292" in w for w in rep["warnings"])


def test_export_layer_pack_zip_contents(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
      <rect x="10" y="10" width="35" height="40" fill="#1d4ed8"/>
      <circle cx="70" cy="30" r="16" fill="#dc2626"/>
      <line x1="50" y1="5" x2="50" y2="55" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    cut_res = prepare_cut(svg, width_mm=80.0, score_strokes=True)
    emb_res = layers_to_embroidery(
        cut_res.layers,
        width_mm=cut_res.width_mm,
        height_mm=cut_res.height_mm,
        row_spacing_mm=1.0,
        thread_palette="dmc",
    )
    zip_bytes = export_layer_pack_zip(cut_res, stem="my-patch", emb_result=emb_res)

    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
        names = set(zf.namelist())
        assert "cut.svg" in names
        assert "lightburn.dxf" in names
        assert "preflight_report.json" in names
        assert "score.svg" in names
        assert "my-patch.pes" in names
        assert "my-patch.dst" in names
        layer_svgs = [n for n in names if n.startswith(("01-", "02-")) and n.endswith(".svg")]
        assert len(layer_svgs) == 2

        dxf_file = tmp_path / "lb.dxf"
        dxf_file.write_bytes(zf.read("lightburn.dxf"))
        doc = ezdxf.readfile(str(dxf_file))
        assert len(doc.audit().errors) == 0

        rep = json.loads(zf.read("preflight_report.json").decode("utf-8"))
        assert rep["layer_count"] == 2
        assert rep["score_path_count"] == 1


def test_offset_full_canvas_expands_svg_viewbox_and_triggers_mat_warning() -> None:
    from lxml import etree
    from cutloom.cam.exporters import export_cricut_svg

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect x="0" y="0" width="100" height="100" fill="#1d4ed8"/></svg>'
    res = prepare_cut(svg, width_mm=100.0, offset_mm=3.0)
    out_svg = export_cricut_svg(res)
    root = etree.fromstring(out_svg.encode("utf-8"))
    vb = [float(v) for v in root.get("viewBox").split()]
    assert vb[0] <= -3.0 + 0.05
    assert vb[1] <= -3.0 + 0.05
    assert vb[2] >= 106.0 - 0.05
    assert vb[3] >= 106.0 - 0.05

    # 290mm artwork + 3mm offset = 296mm actual span -> must emit Cricut mat warning!
    big_offset = prepare_cut(svg, width_mm=290.0, offset_mm=3.0)
    assert any("292" in w for w in big_offset.warnings)
    assert any("292" in w for w in preflight_report(big_offset)["warnings"])


def test_closed_fill_none_path_stays_on_score_layer() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <path d="M 15 15 L 85 15 L 85 85 L 15 85 Z" fill="none" stroke="#000000" stroke-width="2"/>
    </svg>
    """
    res = prepare_cut(svg, width_mm=100.0, score_strokes=True)
    assert res.layers == []
    assert len(res.score_paths) == 1
    assert res.score_paths[0].closed is True


def test_geometry_transforms_mirror_and_rotate() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">
      <rect x="10" y="5" width="20" height="10" fill="#ff0000"/>
      <line x1="10" y1="5" x2="30" y2="5" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    mir = prepare_cut(svg, width_mm=100.0, mirror_x=True, score_strokes=True)
    assert mir.mirror_x is True
    assert mir.rotate_deg == 0
    assert mir.layers[0].bbox_mm is not None
    # Original x=[10,30] mirrored across width 100 -> [70,90].
    assert mir.layers[0].bbox_mm[0] == pytest.approx(70.0, abs=0.05)
    assert mir.layers[0].bbox_mm[2] == pytest.approx(90.0, abs=0.05)
    assert mir.score_paths_mm[0][0][0] == pytest.approx(90.0, abs=0.05)

    rot = prepare_cut(svg, width_mm=100.0, rotate_deg=90, score_strokes=True)
    assert rot.width_mm == pytest.approx(50.0)
    assert rot.height_mm == pytest.approx(100.0)
    assert rot.rotate_deg == 90
    # 90 CW: (x, y) -> (50 - y, x) so rect [10..30]x[5..15] -> [35..45]x[10..30].
    assert rot.layers[0].bbox_mm is not None
    assert rot.layers[0].bbox_mm == pytest.approx((35.0, 10.0, 45.0, 30.0), abs=0.05)

    with pytest.raises(ValueError, match="rotate_deg"):
        prepare_cut(svg, rotate_deg=45)


def test_layer_editing_exclude_merge_color_order_and_backing() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <rect x="10" y="10" width="30" height="30" fill="#ff0000"/>
      <rect x="45" y="10" width="30" height="30" fill="#00ff00"/>
      <rect x="10" y="50" width="30" height="30" fill="#0000ff"/>
    </svg>
    """
    base = prepare_cut(svg, width_mm=100.0)
    ids = [l.id for l in base.layers]
    assert len(ids) == 3

    edited = prepare_cut(
        svg,
        width_mm=100.0,
        exclude_layer_ids=[ids[2]],
        merge_layer_groups=[[ids[0], ids[1]]],
        layer_color_overrides={ids[0]: "#123456"},
        add_backing_layer=True,
        backing_offset_mm=2.0,
        backing_color_hex="#f8fafc",
    )
    assert edited.backing_layer_id == "layer-backing"
    assert edited.layers[0].is_backing is True
    assert edited.layers[0].color_hex == "#f8fafc"
    # Backing is solid (no punched holes).
    assert len(edited.layers[0].polygons[0].interiors) == 0
    # Remaining art layer merged red + green and overridden to #123456.
    art = [l for l in edited.layers if not l.is_backing]
    assert len(art) == 1
    assert art[0].color_hex == "#123456"
    assert art[0].area_mm2 == pytest.approx(1800.0, abs=0.5)
    assert edited.overlap_area_mm2 == 0.0

    # Reorder explicitly.
    reord = prepare_cut(svg, width_mm=100.0, layer_order=[ids[2], ids[0]])
    assert [l.id for l in reord.layers] == [ids[2], ids[0], ids[1]]

    with pytest.raises(ValueError, match="Invalid hex"):
        prepare_cut(svg, layer_color_overrides={ids[0]: "not-a-color"})


def test_step_and_repeat_tile_cut_result() -> None:
    from cutloom.cam.exporters import export_cricut_svg, tile_cut_result

    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 20">
      <rect x="0" y="0" width="40" height="20" fill="#1d4ed8"/>
      <line x1="20" y1="0" x2="20" y2="20" stroke="#0088cc" stroke-width="1"/>
    </svg>
    """
    single = prepare_cut(svg, width_mm=40.0, score_strokes=True)
    assert tile_cut_result(single, copies=1) is single

    # 4 copies with gap=4, sheet_width_mm=100 -> 2 cols x 2 rows = 84 x 44 mm.
    tiled = tile_cut_result(single, copies=4, gap_mm=4.0, sheet_width_mm=100.0)
    assert tiled.width_mm == pytest.approx(84.0)
    assert tiled.height_mm == pytest.approx(44.0)
    assert len(tiled.layers[0].polygons) == 4
    assert len(tiled.score_paths) == 4
    assert len(tiled.score_paths_mm) == 4
    assert tiled.layers[0].area_mm2 == pytest.approx(single.layers[0].area_mm2 * 4, abs=0.5)
    out_svg = export_cricut_svg(tiled)
    assert 'width="84.0000mm"' in out_svg

    with pytest.raises(ValueError, match="copies"):
        tile_cut_result(single, copies=101)


def test_embroidery_v2_underlay_pull_comp_score_and_no_forced_dmc() -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
      <rect x="10" y="10" width="40" height="40" fill="#2a7f62"/>
    </svg>
    """
    cut_res = prepare_cut(svg, width_mm=60.0)

    emb_on = layers_to_embroidery(
        cut_res.layers,
        width_mm=cut_res.width_mm,
        height_mm=cut_res.height_mm,
        underlay=True,
        pull_comp_mm=0.2,
        lock_stitches=True,
        thread_palette=None,
    )
    emb_off = layers_to_embroidery(
        cut_res.layers,
        width_mm=cut_res.width_mm,
        height_mm=cut_res.height_mm,
        underlay=False,
        pull_comp_mm=0.0,
        lock_stitches=False,
        thread_palette="none",
    )
    # Exact hex preserved when thread_palette is None/"none".
    assert emb_on.blocks[0].color_hex == "#2a7f62"
    assert emb_off.blocks[0].color_hex == "#2a7f62"
    assert emb_on.stats.underlay_stitches > 0
    assert emb_off.stats.underlay_stitches == 0
    assert emb_on.stats.max_step_mm <= 11.5
    assert emb_on.stats.travel_distance_mm >= 0.0

    prev = embroidery_preview_dict(emb_on)
    assert prev["stats"]["underlay_stitches"] == emb_on.stats.underlay_stitches
    assert len(prev["blocks"][0]["points"][0]) == 4
    roles = {pt[3] for pt in prev["blocks"][0]["points"]}
    assert "underlay" in roles and "fill" in roles and "lock" in roles

    # Score-only line art digitizes cleanly with both run and triple-bean stitches!
    score_only = [[(5.0, 5.0), (55.0, 5.0), (55.0, 35.0)]]
    emb_run = layers_to_embroidery([], 60.0, 40.0, score_paths=score_only, score_stitch_type="run")
    emb_bean = layers_to_embroidery([], 60.0, 40.0, score_paths=score_only, score_stitch_type="bean")
    assert emb_run.stats.stitch_count > 10
    assert emb_bean.stats.stitch_count > emb_run.stats.stitch_count * 2
    assert emb_bean.blocks[0].layer_id == "layer-score"
    assert emb_bean.stats.max_step_mm <= 11.5

    with pytest.raises(ValueError, match="empty"):
        layers_to_embroidery([], 60.0, 40.0, score_paths=())


