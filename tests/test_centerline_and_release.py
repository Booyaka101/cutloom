"""Tests for centerline skeleton tracing, CutLoom CLI flags, and release files."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner
from PIL import Image, ImageDraw

from cutloom.cli import main
from cutloom.inference.classic_trace import choose_tracer, trace_raster_centerline

ROOT = Path(__file__).resolve().parents[1]


def _make_thick_cross_and_box_png(path: Path) -> Path:
    img = Image.new("RGB", (200, 200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Thick drawn cross + open border frame (simulates laser/plotter line art).
    draw.line((100, 25, 100, 175), fill=(0, 0, 0), width=12)
    draw.line((25, 100, 175, 100), fill=(0, 0, 0), width=12)
    img.save(path, format="PNG")
    return path


def _make_closed_box_png(path: Path) -> Path:
    img = Image.new("RGB", (180, 180), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((35, 35, 145, 145), outline=(0, 0, 0), width=10)
    img.save(path, format="PNG")
    return path


class TestCenterlineTracing:
    def test_cross_traces_single_pass_open_strokes(self, tmp_path: Path) -> None:
        png = _make_thick_cross_and_box_png(tmp_path / "cross.png")
        res = trace_raster_centerline(png)

        assert res.attempts == 1
        assert res.loop_aborted is False
        assert 'fill="none"' in res.svg_text
        assert 'stroke="#000000"' in res.svg_text
        assert res.svg_text.count("<path ") >= 4  # 4 arms radiating from central junction.
        assert 'viewBox="0 0 200 200"' in res.svg_text

    def test_closed_box_traces_single_closed_loop(self, tmp_path: Path) -> None:
        png = _make_closed_box_png(tmp_path / "box.png")
        res = trace_raster_centerline(png)

        assert res.svg_text.count("<path ") == 1
        assert 'fill="none"' in res.svg_text
        assert " Z\"" in res.svg_text

    def test_choose_tracer_accepts_centerline(self, tmp_path: Path) -> None:
        png = _make_closed_box_png(tmp_path / "box.png")
        with Image.open(png) as img:
            assert choose_tracer(img, "centerline") == "centerline"

    def test_convert_centerline_preserves_open_score_paths(self, tmp_path: Path) -> None:
        png = _make_thick_cross_and_box_png(tmp_path / "cross.png")
        out_svg = tmp_path / "cross_cut.svg"
        out_report = tmp_path / "cross_report.json"

        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "convert",
                str(png),
                "--tracer",
                "centerline",
                "--width-mm",
                "80",
                "--out-svg",
                str(out_svg),
                "--report",
                str(out_report),
            ],
        )
        assert res.exit_code == 0, res.output
        report = json.loads(out_report.read_text(encoding="utf-8"))
        assert report["generation"]["tracer"] == "centerline"
        assert report["score_path_count"] >= 4
        assert report["layer_count"] == 0  # Single-pass open strokes, NOT doubled filled strips!
        assert 'id="layer-score"' in out_svg.read_text(encoding="utf-8")


class TestCutLoomCliFlags:
    def test_offset_kerf_and_zip_flags_on_prep_svg(self, tmp_path: Path) -> None:
        svg = tmp_path / "sticker.svg"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
            '<circle cx="50" cy="50" r="30" fill="#dc2626"/>'
            "</svg>",
            encoding="utf-8",
        )
        out_zip = tmp_path / "sticker_pack.zip"
        out_report = tmp_path / "sticker_report.json"

        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "prep-svg",
                str(svg),
                "--width-mm",
                "80",
                "--offset-mm",
                "3.0",
                "--kerf-mm",
                "0.2",
                "--zip",
                str(out_zip),
                "--report",
                str(out_report),
            ],
        )
        assert res.exit_code == 0, res.output
        assert out_zip.is_file()
        with zipfile.ZipFile(out_zip, "r") as zf:
            names = set(zf.namelist())
        assert "cut.svg" in names
        assert "lightburn.dxf" in names
        assert "preflight_report.json" in names

    def test_to_embroidery_cli_writes_pes_and_dst(self, tmp_path: Path) -> None:
        pytest.importorskip("pyembroidery")
        svg = tmp_path / "patch.svg"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
            '<circle cx="50" cy="50" r="35" fill="#1d4ed8"/>'
            '<rect x="35" y="35" width="30" height="30" fill="#f59e0b"/>'
            "</svg>",
            encoding="utf-8",
        )
        out_pes = tmp_path / "patch.pes"
        out_dst = tmp_path / "patch.dst"

        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "to-embroidery",
                str(svg),
                "--pes",
                str(out_pes),
                "--dst",
                str(out_dst),
                "--width-mm",
                "70",
                "--palette",
                "dmc",
            ],
        )
        assert res.exit_code == 0, res.output
        assert out_pes.is_file() and out_pes.stat().st_size > 100
        assert out_dst.is_file() and out_dst.stat().st_size > 100
        assert "0 stitches" not in res.output
        assert "est=0.0 min" not in res.output
        assert "stitches" in res.output
        import re

        m = re.search(r"(\d+)\s+stitches.*est=(\d+\.\d+)\s+min", res.output)
        assert m is not None, f"Unexpected output: {res.output}"
        assert int(m.group(1)) > 0
        assert float(m.group(2)) > 0.0

    def test_to_embroidery_rejects_html_and_empty_svg_cleanly(self, tmp_path: Path) -> None:
        html_file = tmp_path / "not_svg.html"
        html_file.write_text("<html><body>not svg</body></html>", encoding="utf-8")
        empty_svg = tmp_path / "empty.svg"
        empty_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"/>', encoding="utf-8")

        runner = CliRunner()
        res_html = runner.invoke(main, ["to-embroidery", str(html_file)])
        assert res_html.exit_code != 0
        assert "does not look like an SVG" in res_html.output

        res_empty = runner.invoke(main, ["to-embroidery", str(empty_svg)])
        assert res_empty.exit_code != 0
        assert "No filled cut layers" in res_empty.output

    def test_centerline_solid_disk_warns_when_zero_strokes(self, tmp_path: Path) -> None:
        import warnings

        disk = tmp_path / "disk.png"
        img = Image.new("RGB", (120, 120), (255, 255, 255))
        ImageDraw.Draw(img).ellipse((25, 25, 95, 95), fill=(0, 0, 0))
        img.save(disk)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            res = trace_raster_centerline(disk)

        assert res.svg_text.count("<path ") == 0
        assert any("0 strokes" in str(w.message) for w in caught)

    def test_centerline_inverted_white_on_black_has_nonzero_ssim(self, tmp_path: Path) -> None:
        inv = tmp_path / "inverted.png"
        img = Image.new("RGB", (160, 160), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.line((80, 20, 80, 140), fill=(255, 255, 255), width=8)
        draw.line((20, 80, 140, 80), fill=(255, 255, 255), width=8)
        img.save(inv)

        res = trace_raster_centerline(inv)
        assert res.svg_text.count("<path ") >= 4
        assert res.best_ssim > 0.5

    def test_centerline_flat_badge_warns_multicolor_and_zero_slivers(self, tmp_path: Path) -> None:
        import warnings

        badge = ROOT / "demo" / "flat_badge_600x300.png"
        if not badge.is_file():
            pytest.skip("demo/flat_badge_600x300.png not present")

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            res = trace_raster_centerline(badge)

        assert any("Classic CPU" in str(w.message) for w in caught)

        out_report = tmp_path / "badge_cl_report.json"
        runner = CliRunner()
        cli_res = runner.invoke(
            main,
            [
                "convert",
                str(badge),
                "--tracer",
                "centerline",
                "--width-mm",
                "100",
                "--report",
                str(out_report),
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        assert "Classic CPU" in cli_res.output or "--tracer classic" in cli_res.output
        report = json.loads(out_report.read_text(encoding="utf-8"))
        assert report["layer_count"] == 0
        assert report["sliver_count"] == 0
        assert report["score_path_count"] >= 1


class TestReleaseFiles:
    def test_github_yaml_and_release_hygiene(self) -> None:
        yaml = pytest.importorskip("yaml")
        for rel in (
            ".github/workflows/ci.yml",
            ".github/ISSUE_TEMPLATE/broken_svg.yml",
        ):
            path = ROOT / rel
            assert path.is_file(), f"Missing {rel}"
            parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
            assert isinstance(parsed, dict) and parsed

        for rel in ("CHANGELOG.md", "SECURITY.md", "launch.bat"):
            path = ROOT / rel
            assert path.is_file(), f"Missing {rel}"
            text = path.read_text(encoding="utf-8")
            assert "\u2014" not in text, f"Found em dash in {rel}"
            assert "\u2013" not in text, f"Found en dash in {rel}"

        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        launcher = (ROOT / "launch.bat").read_text(encoding="utf-8")
        assert "CutLoom" in changelog and "0.2.0" in changelog
        assert "cbosch101@gmail.com" in security
        assert "cutloom.cli ui" in launcher
