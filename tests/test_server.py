"""Tests for the CutLoom FastAPI server."""

from __future__ import annotations

import io
from pathlib import Path

import ezdxf
from fastapi.testclient import TestClient
from PIL import Image

from cutloom.server import create_app

SAMPLE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">
  <defs>
    <clipPath id="c1"><rect x="0" y="0" width="100" height="100" /></clipPath>
    <linearGradient id="g1" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ff0000" />
      <stop offset="100%" stop-color="#aa0000" />
    </linearGradient>
    <linearGradient id="g1" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#0000ff" />
      <stop offset="100%" stop-color="#0000aa" />
    </linearGradient>
  </defs>
  <g clip-path="url(#c1)">
    <circle cx="50" cy="50" r="35" fill="#1d4ed8" />
    <circle cx="50" cy="50" r="24" fill="none" stroke="#f59e0b" stroke-width="4" />
    <polygon points="50,18 60,42 86,42 65,58 73,82 50,67 27,82 35,58 14,42 40,42" fill="#dc2626" />
    <rect x="92" y="50" width="1" height="1" fill="#16a34a" />
  </g>
</svg>"""


def _make_png_bytes(size: tuple[int, int] = (64, 64)) -> bytes:
    img = Image.new("RGB", size, (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_health_endpoint(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert isinstance(body["cuda_available"], bool)


def test_fallback_html_when_dist_missing(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.get("/")
    assert res.status_code == 200
    assert "web/dist" in res.text


def test_prep_svg_json_and_downloads(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/prep-svg",
        json={
            "svg_text": SAMPLE_SVG,
            "width_mm": 80.0,
            "mode": "punch-through",
            "min_sliver_mm": 1.5,
            "drop_slivers": False,
            "registration_marks": True,
            "weeding_box": True,
            "strip_bg": False,
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["job_id"]
    assert data["sanitized_svg"]
    assert "<clipPath" not in data["cricut_svg"]
    assert data["overlap_area_mm2"] == 0.0
    assert data["sliver_count"] >= 1
    assert isinstance(data["layers"], list) and len(data["layers"]) >= 2
    assert all(layer["svg"].startswith("<svg") for layer in data["layers"])

    # Verify SVG download
    svg_dl = client.get(data["downloads"]["svg"])
    assert svg_dl.status_code == 200
    assert "image/svg+xml" in svg_dl.headers["content-type"]
    assert "<svg" in svg_dl.text

    # Verify DXF download round-trips through ezdxf
    dxf_dl = client.get(data["downloads"]["dxf"])
    assert dxf_dl.status_code == 200
    dxf_path = tmp_path / "out.dxf"
    dxf_path.write_bytes(dxf_dl.content)
    doc = ezdxf.readfile(str(dxf_path))
    assert doc.dxfversion == "AC1024"

    # Verify report JSON download
    rep_dl = client.get(data["downloads"]["report"])
    assert rep_dl.status_code == 200
    rep = rep_dl.json()
    assert "node_count" in rep
    assert "overlap_area_mm2" in rep
    assert "slivers" in rep


def test_prep_svg_multipart_and_drop_slivers(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/prep-svg",
        files={"file": ("sample.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml")},
        data={
            "width_mm": "80",
            "mode": "punch-through",
            "min_sliver_mm": "1.5",
            "drop_slivers": "true",
            "registration_marks": "false",
            "weeding_box": "false",
            "strip_bg": "false",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["sliver_count"] == 0


def test_download_invalid_job_or_kind(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    assert client.get("/api/download/not-a-valid-id/svg").status_code == 404
    assert client.get("/api/download/00000000000000000000000000000000/svg").status_code == 404
    assert client.get("/api/download/00000000000000000000000000000000/exe").status_code == 400


def test_convert_graceful_503_without_gpu_deps(tmp_path: Path, monkeypatch) -> None:
    import cutloom.server as server_mod

    monkeypatch.setattr(server_mod, "_missing_gpu_packages", lambda: ["torch", "transformers"])
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/convert",
        files={"file": ("input.png", _make_png_bytes(), "image/png")},
        data={"width_mm": "80", "mode": "punch-through", "candidates": "1", "tracer": "neural"},
    )
    assert res.status_code == 503
    body = res.json()
    assert body["error"] == "gpu_deps_missing"
    assert "cutloom[gpu]" in body["detail"]


def test_prep_svg_with_reference_image_diff(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/prep-svg",
        files={
            "file": ("sample.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml"),
            "reference_image": ("ref.png", _make_png_bytes((64, 64)), "image/png"),
        },
        data={"width_mm": "80", "mode": "punch-through"},
    )
    assert res.status_code == 200, res.text
    diff = res.json()["diff"]
    assert diff is not None
    assert 0.0 <= diff["ssim"] <= 1.0
    assert diff["heatmap_data_url"].startswith("data:image/png;base64,")
    assert diff["rendered_data_url"].startswith("data:image/png;base64,")


def test_prep_svg_missing_content_returns_400(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.post("/api/prep-svg", json={"width_mm": 80})
    assert res.status_code == 400


def test_serves_built_web_dist() -> None:
    dist_dir = Path(__file__).resolve().parents[1] / "web" / "dist"
    assert (dist_dir / "index.html").is_file()
    app = create_app(web_dist_dir=dist_dir)
    client = TestClient(app)
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "<title>CutLoom</title>" in res.text


def test_prep_svg_rejects_nan_and_inf(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    for bad_val in ("nan", "inf", "-inf"):
        res = client.post(
            "/api/prep-svg",
            files={"file": ("logo.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml")},
            data={"width_mm": bad_val, "mode": "punch-through"},
        )
        assert res.status_code == 400, f"Expected 400 for width_mm={bad_val}, got {res.status_code}"

    res_sliver = client.post(
        "/api/prep-svg",
        files={"file": ("logo.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml")},
        data={"width_mm": "80", "min_sliver_mm": "nan"},
    )
    assert res_sliver.status_code == 400


def test_download_preserves_uploaded_filename_stem(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/prep-svg",
        files={"file": ("my-cool logo!.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml")},
        data={"width_mm": "80", "mode": "punch-through"},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["download_stem"] == "my-cool_logo"

    svg_dl = client.get(data["downloads"]["svg"])
    assert "my-cool_logo_cut.svg" in svg_dl.headers["content-disposition"]
    dxf_dl = client.get(data["downloads"]["dxf"])
    assert "my-cool_logo_cut.dxf" in dxf_dl.headers["content-disposition"]
    rep_dl = client.get(data["downloads"]["report"])
    assert "my-cool_logo_report.json" in rep_dl.headers["content-disposition"]


def test_prep_svg_surfaces_text_warning_and_diff_error(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    svg_with_text = """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">
      <rect x="10" y="10" width="80" height="80" fill="#2563eb" />
      <text x="50" y="55" font-size="16">Hello</text>
      <text x="50" y="75" font-size="12">World</text>
    </svg>"""
    res = client.post(
        "/api/prep-svg",
        files={
            "file": ("poster.svg", svg_with_text.encode("utf-8"), "image/svg+xml"),
            "reference_image": ("broken.png", b"not-a-valid-image", "image/png"),
        },
        data={"width_mm": "80", "mode": "punch-through", "outline_text": "false"},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["text_elements_skipped"] == 2
    assert data["diff"] is None
    assert data["diff_error"]

    res_outlined = client.post(
        "/api/prep-svg",
        files={"file": ("poster.svg", svg_with_text.encode("utf-8"), "image/svg+xml")},
        data={"width_mm": "80", "mode": "punch-through", "outline_text": "true"},
    )
    assert res_outlined.status_code == 200, res_outlined.text
    out_data = res_outlined.json()
    assert out_data["text_elements_outlined"] == 2
    assert out_data["text_elements_skipped"] == 0


def test_convert_sse_forwards_progress_cb(tmp_path: Path, monkeypatch) -> None:
    from dataclasses import dataclass

    import cutloom.inference.engine as engine_mod
    import cutloom.server as server_mod

    @dataclass
    class _FakeGen:
        svg_text: str
        attempts: int = 1
        best_ssim: float = 0.91
        temperatures_tried: list = None  # type: ignore[assignment]
        loop_aborted: bool = False

        def __post_init__(self) -> None:
            if self.temperatures_tried is None:
                self.temperatures_tried = [0.0]

    def _fake_generate(image_path, *, candidates=1, strip_bg=False, progress_cb=None):
        if progress_cb is not None:
            progress_cb("loading", "Loading mock model")
            progress_cb("sampling", "Drafting candidate 1/1")
        return _FakeGen(svg_text=SAMPLE_SVG)

    monkeypatch.setattr(server_mod, "_missing_gpu_packages", lambda: [])
    monkeypatch.setattr(engine_mod, "generate_svg", _fake_generate)

    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.post(
        "/api/convert",
        files={"file": ("sticker.png", _make_png_bytes((64, 64)), "image/png")},
        data={"width_mm": "80", "mode": "punch-through", "stream": "true", "tracer": "neural"},
    )
    assert res.status_code == 200
    assert "text/event-stream" in res.headers["content-type"]
    body = res.text
    assert "Loading mock model" in body
    assert "Drafting candidate 1/1" in body
    assert "event: result" in body


def test_demos_endpoint_and_missing_demo_404(tmp_path: Path) -> None:
    demo_dir = tmp_path / "demos"
    demo_dir.mkdir()
    (demo_dir / "clipped_logo.svg").write_text(SAMPLE_SVG, encoding="utf-8")

    app = create_app(web_dist_dir=tmp_path / "missing_dist", demo_dir=demo_dir)
    client = TestClient(app)

    listing = client.get("/api/demos")
    assert listing.status_code == 200
    items = listing.json()
    assert len(items) == 1
    assert items[0]["id"] == "clipped_logo"

    run_res = client.post("/api/demos/clipped_logo", json={"width_mm": 90})
    assert run_res.status_code == 200, run_res.text
    payload = run_res.json()
    assert payload["width_mm"] == 90.0
    assert payload["source_kind"] == "svg"
    assert payload["source_data_url"].startswith("data:image/svg+xml;base64,")

    assert client.post("/api/demos/does_not_exist").status_code == 404


def test_demos_empty_when_dir_missing(tmp_path: Path) -> None:
    app = create_app(
        web_dist_dir=tmp_path / "missing_dist",
        demo_dir=tmp_path / "no_demos",
    )
    client = TestClient(app)
    res = client.get("/api/demos")
    assert res.status_code == 200
    assert res.json() == []


def test_convert_explicit_neural_returns_503_without_gpu(tmp_path: Path, monkeypatch) -> None:
    import cutloom.server as server_mod

    monkeypatch.setattr(server_mod, "_missing_gpu_packages", lambda: ["torch", "transformers"])
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    res = client.post(
        "/api/convert",
        files={"file": ("input.png", _make_png_bytes(), "image/png")},
        data={"width_mm": "80", "tracer": "neural"},
    )
    assert res.status_code == 503
    assert res.json()["error"] == "gpu_deps_missing"


def test_convert_classic_tracer_works_on_cpu(tmp_path: Path) -> None:
    import importlib.util

    if importlib.util.find_spec("cutloom.inference.classic_trace") is None:
        return

    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.post(
        "/api/convert",
        files={"file": ("badge.png", _make_png_bytes((64, 32)), "image/png")},
        data={"width_mm": "80", "tracer": "classic"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["tracer"] == "classic"
    assert body["cricut_svg"]


def test_demo_defaults_do_not_leak_and_allow_null_override(tmp_path: Path) -> None:
    demo_dir = Path(__file__).resolve().parents[1] / "demo"
    if not (demo_dir / "flat_badge_600x300.png").is_file():
        return

    app = create_app(web_dist_dir=tmp_path / "missing_dist", demo_dir=demo_dir)
    client = TestClient(app)
    res = client.post("/api/demos/flat_badge_600x300", json={"palette": None})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["registration_marks"] is False
    assert body["weeding_box"] is False
    assert body["palette"] is None
    assert len(body["layers"]) == 5


def test_laser_panel_demo_preserves_score_paths_and_outlined_text(tmp_path: Path) -> None:
    demo_dir = Path(__file__).resolve().parents[1] / "demo"
    if not (demo_dir / "laser_enclosure_panel.svg").is_file():
        return

    app = create_app(web_dist_dir=tmp_path / "missing_dist", demo_dir=demo_dir)
    client = TestClient(app)
    res = client.post("/api/demos/laser_enclosure_panel", json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["score_path_count"] == 2
    assert body["text_elements_outlined"] == 1
    assert 'id="layer-score"' in body["cricut_svg"]
    assert body["validation"]["valid"] is True


def test_corrupt_raster_returns_400_and_non_svg_returns_400(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    bad_img = client.post(
        "/api/convert",
        files={"file": ("bad.png", b"not a real png at all", "image/png")},
        data={"width_mm": "80", "tracer": "classic"},
    )
    assert bad_img.status_code == 400
    assert "BytesIO" not in bad_img.text

    html_res = client.post(
        "/api/prep-svg",
        json={"svg_text": "<html><body>hi</body></html>"},
    )
    assert html_res.status_code == 400

    bad_pal = client.post(
        "/api/prep-svg",
        json={"svg_text": SAMPLE_SVG, "palette": "no-such-palette"},
    )
    assert bad_pal.status_code == 400


def test_demo_neural_override_returns_503_without_gpu(tmp_path: Path, monkeypatch) -> None:
    import cutloom.server as server_mod

    demo_dir = Path(__file__).resolve().parents[1] / "demo"
    if not (demo_dir / "flat_badge_600x300.png").is_file():
        return

    monkeypatch.setattr(server_mod, "_missing_gpu_packages", lambda: ["torch"])
    app = create_app(web_dist_dir=tmp_path / "missing_dist", demo_dir=demo_dir)
    client = TestClient(app)
    res = client.post("/api/demos/flat_badge_600x300", json={"tracer": "neural"})
    assert res.status_code == 503
    assert res.json()["error"] == "gpu_deps_missing"


def test_download_unicode_filename_rfc5987(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    res = client.post(
        "/api/prep-svg",
        files={"file": ("café_日本語.svg", SAMPLE_SVG.encode("utf-8"), "image/svg+xml")},
        data={"width_mm": "80"},
    )
    assert res.status_code == 200
    dl = client.get(res.json()["downloads"]["svg"])
    assert dl.status_code == 200
    cd = dl.headers["content-disposition"]
    assert "filename*=UTF-8''" in cd
    assert "%C3%A9" in cd


def test_prep_svg_strip_bg_with_score_strokes(tmp_path: Path) -> None:
    import inspect

    from cutloom.cam.cutprep import prepare_cut

    if "strip_bg" not in inspect.signature(prepare_cut).parameters:
        return

    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)
    svg = """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">
      <rect x="0" y="0" width="100" height="100" fill="#ffffff" />
      <rect x="20" y="20" width="60" height="60" fill="#ff0000" />
      <line x1="20" y1="50" x2="80" y2="50" fill="none" stroke="#0055ff" stroke-width="1" />
    </svg>"""
    res = client.post(
        "/api/prep-svg",
        json={"svg_text": svg, "width_mm": 80, "strip_bg": True, "score_strokes": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert [layer["color_hex"].lower() for layer in body["layers"]] == ["#ff0000"]
    assert body["score_path_count"] == 1


def test_fit_curves_false_vs_true_node_counts_on_gradient_sticker(tmp_path: Path) -> None:
    demo_dir = Path(__file__).resolve().parents[1] / "demo"
    if not (demo_dir / "gradient_sticker.svg").is_file():
        return

    app = create_app(web_dist_dir=tmp_path / "missing_dist", demo_dir=demo_dir)
    client = TestClient(app)
    res_fit = client.post("/api/demos/gradient_sticker", json={"fit_curves": True})
    res_raw = client.post("/api/demos/gradient_sticker", json={"fit_curves": False})
    assert res_fit.status_code == 200, res_fit.text
    assert res_raw.status_code == 200, res_raw.text

    fit_body = res_fit.json()
    raw_body = res_raw.json()
    assert fit_body["exported_node_count"] < raw_body["exported_node_count"]
    assert " C " not in raw_body["cricut_svg"]
    # Per-layer exported_node_count is surfaced
    assert all("exported_node_count" in layer for layer in fit_body["layers"])


def test_zip_download_and_embroidery_endpoint(tmp_path: Path) -> None:
    import importlib.util
    import io as _io
    import zipfile

    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    prep = client.post(
        "/api/prep-svg",
        json={"svg_text": SAMPLE_SVG, "width_mm": 80.0, "offset_mm": 2.0, "kerf_mm": 0.1},
    )
    assert prep.status_code == 200, prep.text
    job_id = prep.json()["job_id"]
    assert prep.json()["downloads"]["zip"].endswith("/zip")

    zip_res = client.get(prep.json()["downloads"]["zip"])
    assert zip_res.status_code == 200
    assert "application/zip" in zip_res.headers["content-type"]
    with zipfile.ZipFile(_io.BytesIO(zip_res.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith(".svg") for n in names)
        assert any(n.endswith(".dxf") for n in names)

    if importlib.util.find_spec("cutloom.embroidery") is not None:
        emb_res = client.post("/api/embroidery", json={"job_id": job_id, "palette": "dmc"})
        assert emb_res.status_code == 200, emb_res.text
        emb = emb_res.json()
        assert "stats" in emb and "blocks" in emb
        pes_dl = client.get(emb["downloads"]["pes"])
        dst_dl = client.get(emb["downloads"]["dst"])
        assert pes_dl.status_code == 200 and len(pes_dl.content) > 0
        assert dst_dl.status_code == 200 and len(dst_dl.content) > 0


def test_embroidery_empty_and_score_only_return_422_and_bounds_enforced(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    # Empty SVG -> 422 on both /api/embroidery and lazy /pes download
    empty = client.post(
        "/api/prep-svg",
        json={"svg_text": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"></svg>'},
    )
    assert empty.status_code == 200
    empty_id = empty.json()["job_id"]
    assert client.post("/api/embroidery", json={"job_id": empty_id}).status_code == 422
    assert client.get(f"/api/download/{empty_id}/pes").status_code == 422

    # Score-only SVG now digitizes into running/bean stitches (HTTP 200).
    score_only = client.post(
        "/api/prep-svg",
        json={
            "svg_text": (
                '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
                '<line x1="10" y1="50" x2="90" y2="50" fill="none" stroke="#0000ff" stroke-width="1"/>'
                "</svg>"
            ),
            "score_strokes": True,
        },
    )
    assert score_only.status_code == 200
    score_emb = client.post(
        "/api/embroidery",
        json={"job_id": score_only.json()["job_id"], "score_stitch_type": "bean"},
    )
    assert score_emb.status_code == 200, score_emb.text
    assert score_emb.json()["stats"]["total_stitches"] > 0

    # Out-of-bounds offset/kerf and unknown embroidery params -> 400
    assert client.post("/api/prep-svg", json={"svg_text": SAMPLE_SVG, "offset_mm": 1000}).status_code == 400
    assert client.post("/api/prep-svg", json={"svg_text": SAMPLE_SVG, "kerf_mm": 100}).status_code == 400

    valid_job = client.post("/api/prep-svg", json={"svg_text": SAMPLE_SVG}).json()["job_id"]
    assert client.post("/api/embroidery", json={"job_id": valid_job, "density": -5}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": valid_job, "row_spacing_mm": 99}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": valid_job, "stitch_length_mm": 50}).status_code == 400


def test_embroidery_madeira_palette_returns_madeira_threads(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    prep = client.post("/api/prep-svg", json={"svg_text": SAMPLE_SVG, "width_mm": 80.0})
    assert prep.status_code == 200
    job_id = prep.json()["job_id"]

    emb_res = client.post("/api/embroidery", json={"job_id": job_id, "palette": "madeira"})
    assert emb_res.status_code == 200, emb_res.text
    blocks = emb_res.json()["blocks"]
    assert len(blocks) > 0
    from cutloom.cam.palettes import get_palette

    madeira_codes = {s.code for s in get_palette("madeira")}
    assert all(b["thread_code"] in madeira_codes for b in blocks), blocks
    assert not any(b["thread_code"] in ("BLANC", "797") for b in blocks)


def test_palettes_and_demo_thumbnails(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    pal_res = client.get("/api/palettes")
    assert pal_res.status_code == 200
    palettes = pal_res.json()["palettes"]
    for key in ("oracal-651", "siser-htv", "laser-basic", "dmc", "madeira"):
        assert key in palettes
        assert "label" in palettes[key]
        assert len(palettes[key]["swatches"]) > 0
        sw = palettes[key]["swatches"][0]
        assert {"code", "name", "hex"} <= set(sw.keys())

    demos_res = client.get("/api/demos")
    assert demos_res.status_code == 200
    demos = demos_res.json()
    if demos:
        for d in demos:
            assert d.get("thumbnail_data_url", "").startswith("data:")


def test_prep_alias_transforms_and_tiling(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    rect_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60" viewBox="0 0 120 60">'
        '<rect x="10" y="10" width="100" height="40" fill="#1d4ed8"/>'
        "</svg>"
    )
    res = client.post(
        "/api/prep",
        json={
            "svg_text": rect_svg,
            "width_mm": 80.0,
            "mirror_x": True,
            "rotate_deg": 90,
            "copies": 4,
            "copy_gap_mm": 5.0,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mirror_x"] is True
    assert body["rotate_deg"] == 90
    assert body["height_mm"] > body["width_mm"]
    assert body["copies"] == 4
    assert body["sheet_cols"] == 2
    assert body["sheet_rows"] == 2
    assert body["sheet_width_mm"] > body["width_mm"]
    assert body["layers"][0]["bbox_mm"] is not None

    assert client.post("/api/prep", json={"svg_text": rect_svg, "rotate_deg": 45}).status_code == 400
    assert client.post("/api/prep", json={"svg_text": rect_svg, "copies": 101}).status_code == 400
    assert client.post("/api/prep", json={"svg_text": rect_svg, "sheet_width_mm": 5}).status_code == 400
    assert client.post("/api/prep", json={"svg_text": rect_svg, "backing_color_hex": "nothex"}).status_code == 400

    dl = client.get(f"/api/download/{body['job_id']}/svg?copies=2&gap_mm=3")
    assert dl.status_code == 200


def test_layer_editing_and_backing_and_embroidery_v2_validation(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    multi_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
        '<rect x="10" y="10" width="40" height="40" fill="#ff0000"/>'
        '<rect x="55" y="10" width="35" height="35" fill="#00ff00"/>'
        '<circle cx="50" cy="70" r="20" fill="#0000ff"/>'
        "</svg>"
    )
    base = client.post("/api/prep-svg", json={"svg_text": multi_svg, "width_mm": 80.0}).json()
    ids = [lyr["id"] for lyr in base["layers"]]
    assert len(ids) == 3

    edited = client.post(
        "/api/prep-svg",
        json={
            "svg_text": multi_svg,
            "width_mm": 80.0,
            "exclude_layer_ids": [ids[2]],
            "merge_layer_groups": [[ids[0], ids[1]]],
            "layer_color_overrides": {ids[0]: "#123456"},
            "layer_order": [ids[0]],
            "add_backing_layer": True,
            "backing_offset_mm": 2.5,
            "backing_color_hex": "#fefefe",
        },
    )
    assert edited.status_code == 200, edited.text
    eb = edited.json()
    assert eb["backing_layer_id"] == "layer-backing"
    backing_layers = [lyr for lyr in eb["layers"] if lyr["is_backing"]]
    assert len(backing_layers) == 1
    assert backing_layers[0]["color_hex"] == "#fefefe"
    non_backing = [lyr for lyr in eb["layers"] if not lyr["is_backing"]]
    assert len(non_backing) == 1
    assert non_backing[0]["color_hex"] == "#123456"

    job_id = eb["job_id"]
    assert client.post("/api/embroidery", json={"job_id": job_id, "pull_comp_mm": 2.5}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "trim_jump_mm": 20.0}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "row_spacing_mm": 0.05}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "score_stitch_type": "satin"}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "palette": "neon"}).status_code == 400

    # Default palette="none" preserves exact layer hexes (never forces DMC).
    emb = client.post(
        "/api/embroidery",
        json={
            "job_id": job_id,
            "palette": "none",
            "underlay": False,
            "pull_comp_mm": 0.2,
            "lock_stitches": False,
            "score_stitch_type": "bean",
        },
    )
    assert emb.status_code == 200, emb.text
    emb_body = emb.json()
    assert emb_body["palette"] == "none"
    assert emb_body["options"]["underlay"] is False
    assert emb_body["options"]["lock_stitches"] is False
    assert emb_body["options"]["score_stitch_type"] == "bean"
    colors = {b["color_hex"].lower() for b in emb_body["blocks"]}
    assert "#123456" in colors


def test_embroidery_presets_layer_modes_and_symmetric_unknown_keys(tmp_path: Path) -> None:
    app = create_app(web_dist_dir=tmp_path / "missing_dist")
    client = TestClient(app)

    # /api/palettes exposes fabric_presets catalog.
    pal_body = client.get("/api/palettes").json()
    presets = pal_body["fabric_presets"]
    assert set(presets) == {"light_cotton", "patch_twill", "stretchy_knit", "cap"}
    assert presets["stretchy_knit"]["label"] == "Stretchy Knit"
    assert presets["stretchy_knit"]["pull_comp_mm"] == 0.35

    prep = client.post("/api/prep-svg", json={"svg_text": SAMPLE_SVG, "width_mm": 80.0})
    assert prep.status_code == 200
    job_id = prep.json()["job_id"]
    first_layer_id = prep.json()["layers"][0]["id"]

    # Unified defaults match EMBROIDERY_DEFAULTS (0.4 / 3.5 / 2.0 / 6.5 / 7.0).
    base_emb = client.post("/api/embroidery", json={"job_id": job_id})
    assert base_emb.status_code == 200, base_emb.text
    base_opts = base_emb.json()["options"]
    assert base_opts["row_spacing_mm"] == 0.4
    assert base_opts["stitch_length_mm"] == 3.5
    assert base_opts["trim_jump_mm"] == 2.0
    assert base_opts["satin_max_width_mm"] == 6.5
    assert base_opts["satin_split_mm"] == 7.0

    # Symmetric unknown-key validation for both job_id and svg_text requests.
    assert client.post("/api/embroidery", json={"job_id": job_id, "bogus_key": 1}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "offset_mm": 2.0}).status_code == 400
    assert client.post("/api/embroidery", json={"svg_text": SAMPLE_SVG, "bogus_key": 1}).status_code == 400
    # Valid cut-prep keys remain allowed when svg_text is supplied.
    svg_emb = client.post(
        "/api/embroidery",
        json={
            "svg_text": SAMPLE_SVG,
            "filename": "badge.svg",
            "width_mm": 80.0,
            "mode": "punch-through",
            "fabric_preset": "stretchy_knit",
            "layer_stitch_modes": {first_layer_id: "bean"},
        },
    )
    assert svg_emb.status_code == 200, svg_emb.text
    svg_opts = svg_emb.json()["options"]
    assert svg_opts["fabric_preset"] == "stretchy_knit"
    assert svg_opts["row_spacing_mm"] == 0.42
    assert svg_opts["pull_comp_mm"] == 0.35
    assert svg_opts["satin_max_width_mm"] == 6.0
    assert svg_opts["satin_split_mm"] == 6.5
    assert svg_opts["layer_stitch_modes"] == {first_layer_id: "bean"}
    blocks_by_id = {b["layer_id"]: b for b in svg_emb.json()["blocks"]}
    assert blocks_by_id[first_layer_id]["stitch_mode"] == "bean"

    # Explicit pull_comp_mm overrides fabric_preset value.
    ov_emb = client.post(
        "/api/embroidery",
        json={
            "job_id": job_id,
            "fabric_preset": "stretchy_knit",
            "pull_comp_mm": 0.1,
        },
    )
    assert ov_emb.status_code == 200, ov_emb.text
    ov_opts = ov_emb.json()["options"]
    assert ov_opts["pull_comp_mm"] == 0.1
    assert ov_opts["row_spacing_mm"] == 0.42
    assert ov_opts["satin_max_width_mm"] == 6.0

    # Invalid fabric_preset and layer_stitch_modes return HTTP 400.
    assert client.post("/api/embroidery", json={"job_id": job_id, "fabric_preset": "denim"}).status_code == 400
    assert client.post("/api/embroidery", json={"job_id": job_id, "layer_stitch_modes": ["bad"]}).status_code == 400
    assert (
        client.post(
            "/api/embroidery",
            json={"job_id": job_id, "layer_stitch_modes": {first_layer_id: "zigzag"}},
        ).status_code
        == 400
    )











