"""Unit and integration tests for classical CPU tracing, new CLI flags, and demos."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from unittest.mock import patch

import ezdxf
import pytest
from click.testing import CliRunner
from PIL import Image, ImageDraw

from cutloom.cli import main
from cutloom.inference.classic_trace import (
    choose_tracer,
    is_flat_color_artwork,
    trace_raster_classic,
)
from cutloom.inference.engine import GenerationResult


def _make_flat_sticker_png(path: Path, size: tuple[int, int] = (600, 300), mode: str = "RGB") -> Path:
    w, h = size
    bg = (255, 255, 255, 0) if mode == "RGBA" else (255, 255, 255)
    img = Image.new(mode, (w, h), bg)
    draw = ImageDraw.Draw(img)
    fill_blue = (29, 78, 216, 255) if mode == "RGBA" else (29, 78, 216)
    fill_amber = (245, 158, 11, 255) if mode == "RGBA" else (245, 158, 11)
    fill_red = (220, 38, 38, 255) if mode == "RGBA" else (220, 38, 38)
    fill_white = (248, 250, 252, 255) if mode == "RGBA" else (248, 250, 252)

    draw.rounded_rectangle((30, 30, w - 30, h - 30), radius=48, fill=fill_blue)
    draw.ellipse((80, 70, 240, 230), fill=fill_amber)
    # Interior white hole inside amber disc tests hole preservation.
    draw.ellipse((125, 115, 195, 185), fill=fill_white)
    draw.rectangle((290, 95, 520, 205), fill=fill_red)

    img.save(path, format="PNG")
    return path


class TestClassicTracer:
    def test_flat_badge_traces_fast_high_ssim_with_holes(self, tmp_path: Path) -> None:
        img_path = _make_flat_sticker_png(tmp_path / "flat_badge.png", (600, 300))

        t0 = time.perf_counter()
        res = trace_raster_classic(img_path)
        elapsed = time.perf_counter() - t0

        assert isinstance(res, GenerationResult)
        assert elapsed < 2.0, f"trace took too long: {elapsed:.2f}s"
        assert res.attempts == 1
        assert res.loop_aborted is False
        assert res.best_ssim >= 0.85, f"SSIM too low: {res.best_ssim:.4f}"
        assert 'width="600" height="300"' in res.svg_text
        assert 'viewBox="0 0 600 300"' in res.svg_text
        # Expect multiple distinct color paths and evenodd hole rule.
        assert res.svg_text.count("<path ") >= 3
        assert 'fill-rule="evenodd"' in res.svg_text
        assert res.crop_box.orig_w == 600
        assert res.crop_box.orig_h == 300

    def test_transparent_rgba_preserves_alpha_background(self, tmp_path: Path) -> None:
        img_path = _make_flat_sticker_png(tmp_path / "rgba_badge.png", (400, 200), mode="RGBA")
        res = trace_raster_classic(img_path, alpha_trim=True)

        assert res.svg_text.count("<path ") >= 3
        assert 'viewBox="0 0 400 200"' in res.svg_text
        assert res.best_ssim >= 0.80

    def test_num_colors_and_unicode_path(self, tmp_path: Path) -> None:
        uni_dir = tmp_path / "テスト_café"
        uni_dir.mkdir()
        img_path = _make_flat_sticker_png(uni_dir / "バッジ.png", (300, 150))

        res = trace_raster_classic(img_path, num_colors=3)
        assert res.svg_text.count("<path ") == 3
        assert res.best_ssim >= 0.80

    def test_choose_tracer_auto_selects_classic_on_flat_art(self, tmp_path: Path) -> None:
        img_path = _make_flat_sticker_png(tmp_path / "flat.png", (200, 100))
        with Image.open(img_path) as img:
            assert is_flat_color_artwork(img) is True
            assert choose_tracer(img, "auto") == "classic"
            assert choose_tracer(img, "classic") == "classic"
            assert choose_tracer(img, "neural") == "neural"


class TestCliNewFlags:
    def test_convert_classic_tracer_end_to_end(self, tmp_path: Path) -> None:
        img_path = _make_flat_sticker_png(tmp_path / "sticker.png", (600, 300))
        out_svg = tmp_path / "sticker_cut.svg"
        out_dxf = tmp_path / "sticker_cut.dxf"
        out_report = tmp_path / "sticker_report.json"

        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "convert",
                str(img_path),
                "--tracer",
                "classic",
                "--palette",
                "oracal-651",
                "--fit-curves",
                "--width-mm",
                "100",
                "--out-svg",
                str(out_svg),
                "--out-dxf",
                str(out_dxf),
                "--report",
                str(out_report),
            ],
        )
        assert res.exit_code == 0, res.output
        assert out_svg.exists()
        assert out_dxf.exists()
        assert out_report.exists()

        report = json.loads(out_report.read_text(encoding="utf-8"))
        assert report["generation"]["tracer"] == "classic"
        assert report["generation"]["best_ssim"] >= 0.85
        assert report["overlap_area_mm2"] == pytest.approx(0.0, abs=1e-5)

        doc = ezdxf.readfile(str(out_dxf))
        assert doc.dxfversion == "AC1024"
        assert len(doc.audit().errors) == 0

    def test_convert_auto_uses_classic_without_gpu(self, tmp_path: Path) -> None:
        img_path = _make_flat_sticker_png(tmp_path / "auto_flat.png", (300, 150))
        out_report = tmp_path / "auto_report.json"

        runner = CliRunner()
        with patch("cutloom.inference.engine.generate_svg", side_effect=AssertionError("should not call neural")):
            res = runner.invoke(
                main,
                ["convert", str(img_path), "--tracer", "auto", "--report", str(out_report)],
            )
        assert res.exit_code == 0, res.output
        report = json.loads(out_report.read_text(encoding="utf-8"))
        assert report["generation"]["tracer"] == "classic"

    def test_prep_svg_accepts_new_flags(self, tmp_path: Path) -> None:
        svg_path = tmp_path / "panel.svg"
        svg_path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80">'
            '<rect x="10" y="10" width="100" height="60" fill="#1d4ed8"/>'
            '<line x1="30" y1="10" x2="30" y2="70" fill="none" stroke="#0000ff" stroke-width="1"/>'
            "</svg>",
            encoding="utf-8",
        )
        out_svg = tmp_path / "panel_cut.svg"
        out_dxf = tmp_path / "panel_cut.dxf"
        out_report = tmp_path / "panel_report.json"

        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "prep-svg",
                str(svg_path),
                "--out-svg",
                str(out_svg),
                "--out-dxf",
                str(out_dxf),
                "--report",
                str(out_report),
                "--palette",
                "laser-basic",
                "--no-fit-curves",
                "--score-strokes",
                "--gradient-bands",
                "2",
                "--no-outline-text",
            ],
        )
        assert res.exit_code == 0, res.output
        assert out_svg.exists()
        assert out_dxf.exists()
        assert out_report.exists()

    def test_batch_classic_tracer_mixed_dir(self, tmp_path: Path) -> None:
        in_dir = tmp_path / "in"
        out_dir = tmp_path / "out"
        in_dir.mkdir()
        _make_flat_sticker_png(in_dir / "badge.png", (240, 120))
        (in_dir / "box.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
            '<rect x="10" y="10" width="80" height="80" fill="#dc2626"/>'
            "</svg>",
            encoding="utf-8",
        )

        runner = CliRunner()
        res = runner.invoke(
            main,
            ["batch", str(in_dir), str(out_dir), "--tracer", "classic", "--dxf", "--report"],
        )
        assert res.exit_code == 0, res.output
        assert (out_dir / "badge_cut.svg").exists()
        assert (out_dir / "badge_cut.dxf").exists()
        assert (out_dir / "box_cut.svg").exists()
        assert (out_dir / "box_cut.dxf").exists()


class TestDemoSuite:
    def test_demo_scripts_exist_and_outputs_valid(self) -> None:
        demo_dir = Path(__file__).resolve().parents[1] / "demo"
        assert (demo_dir / "generate_demos.py").is_file()
        assert (demo_dir / "run_demos.py").is_file()
        summary_path = demo_dir / "out" / "summary.json"
        if not summary_path.is_file():
            pytest.skip("demo/out/summary.json not generated yet")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        ids = {d["id"] for d in summary["demos"]}
        assert ids == {
            "clipped_logo",
            "laser_enclosure_panel",
            "gradient_sticker",
            "flat_badge_600x300",
        }
        raster_row = next(d for d in summary["demos"] if d["id"] == "flat_badge_600x300")
        assert raster_row["ssim"] >= 0.93
        assert raster_row["dxf_audit_errors"] == 0

    def test_flat_badge_default_simplify_preserves_rounded_corners(self) -> None:
        demo_png = Path(__file__).resolve().parents[1] / "demo" / "flat_badge_600x300.png"
        if not demo_png.is_file():
            pytest.skip("demo/flat_badge_600x300.png not generated yet")

        res = trace_raster_classic(demo_png)
        assert res.best_ssim >= 0.93
        # Smooth contour fidelity (simplify_tol=0.35) should emit far more than the old chamfered ~150 vertices.
        assert res.svg_text.count(" L ") >= 400

    def test_corrupt_png_cli_error_is_clean(self, tmp_path: Path) -> None:
        bad_png = tmp_path / "bad.png"
        bad_png.write_bytes(b"not a real png at all")

        runner = CliRunner()
        res = runner.invoke(main, ["convert", str(bad_png), "--tracer", "classic"])
        assert res.exit_code != 0
        assert res.exception is None or isinstance(res.exception, SystemExit)
        assert "Failed to convert bad.png" in res.output

    def test_tiff_extensions_supported_in_batch(self) -> None:
        from cutloom.cli import RASTER_EXTENSIONS

        assert ".tif" in RASTER_EXTENSIONS
        assert ".tiff" in RASTER_EXTENSIONS

    def test_noisy_gradient_emits_flat_art_warning(self, tmp_path: Path) -> None:
        import warnings
        import numpy as np

        rng = np.random.default_rng(42)
        arr = rng.integers(0, 256, size=(80, 80, 3), dtype=np.uint8)
        noisy = tmp_path / "noisy.png"
        Image.fromarray(arr).save(noisy)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            trace_raster_classic(noisy)

        assert any("flat-color graphics" in str(w.message) for w in caught)

    def test_prep_svg_strip_bg_with_score_strokes_forwards_strip_bg(self, tmp_path: Path) -> None:
        svg_path = tmp_path / "bg_score.svg"
        svg_path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
            '<rect x="0" y="0" width="100" height="100" fill="#ffffff"/>'
            '<rect x="20" y="20" width="60" height="60" fill="#ff0000"/>'
            '<line x1="10" y1="50" x2="90" y2="50" fill="none" stroke="#0000ff" stroke-width="1"/>'
            "</svg>",
            encoding="utf-8",
        )
        out_report = tmp_path / "bg_score_report.json"
        runner = CliRunner()
        res = runner.invoke(
            main,
            [
                "prep-svg",
                str(svg_path),
                "--strip-bg",
                "--score-strokes",
                "--report",
                str(out_report),
            ],
        )
        assert res.exit_code == 0, res.output
        report = json.loads(out_report.read_text(encoding="utf-8"))
        layer_colors = [layer["color_hex"] for layer in report["layers"]]
        assert layer_colors == ["#ff0000"]
        assert report["score_path_count"] == 1
