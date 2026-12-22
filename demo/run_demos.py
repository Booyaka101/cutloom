"""Run CutLoom end-to-end across all procedural demos and write metrics summary."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from cutloom.cam.cutprep import prepare_cut
from cutloom.cam.exporters import (
    export_cricut_svg,
    export_lightburn_dxf,
    preflight_report,
)
from cutloom.inference.classic_trace import trace_raster_classic
from cutloom.svg.sanitize import sanitize_svg

DEMO_DIR = Path(__file__).resolve().parent
OUT_DIR = DEMO_DIR / "out"

DEMO_SPECS: list[dict[str, Any]] = [
    {
        "id": "clipped_logo",
        "file": "clipped_logo.svg",
        "kind": "svg",
        "width_mm": 80.0,
        "mode": "punch-through",
        "palette": "oracal-651",
        "fit_curves": True,
        "score_strokes": False,
        "gradient_bands": 1,
        "outline_text": True,
    },
    {
        "id": "laser_enclosure_panel",
        "file": "laser_enclosure_panel.svg",
        "kind": "svg",
        "width_mm": 120.0,
        "mode": "punch-through",
        "palette": "laser-basic",
        "min_sliver_mm": 0.8,
        "fit_curves": True,
        "score_strokes": True,
        "gradient_bands": 1,
        "outline_text": True,
    },
    {
        "id": "gradient_sticker",
        "file": "gradient_sticker.svg",
        "kind": "svg",
        "width_mm": 80.0,
        "mode": "punch-through",
        "palette": None,
        "fit_curves": True,
        "score_strokes": False,
        "gradient_bands": 4,
        "outline_text": True,
    },
    {
        "id": "flat_badge_600x300",
        "file": "flat_badge_600x300.png",
        "kind": "raster",
        "width_mm": 100.0,
        "mode": "punch-through",
        "palette": None,
        "fit_curves": True,
        "score_strokes": False,
        "gradient_bands": 1,
        "outline_text": True,
    },
]


def _filter_kwargs(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    import inspect

    params = inspect.signature(fn).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def run_all() -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Generate missing demo inputs automatically if run standalone.
    if not all((DEMO_DIR / spec["file"]).is_file() for spec in DEMO_SPECS):
        from generate_demos import generate_all

        generate_all(DEMO_DIR)

    # Optional compliance validator from cam.exporters.
    from cutloom.cam import exporters as exporters_mod

    validate_exports = getattr(exporters_mod, "validate_exports", None)

    results: list[dict[str, Any]] = []
    for spec in DEMO_SPECS:
        src = DEMO_DIR / spec["file"]
        t0 = time.perf_counter()
        ssim: float | None = None

        if spec["kind"] == "raster":
            gen = trace_raster_classic(src)
            raw_svg = gen.svg_text
            ssim = gen.best_ssim
        else:
            raw_svg = src.read_text(encoding="utf-8")

        if spec["score_strokes"]:
            # Let prepare_cut extract open stroke score lines before sanitize_svg expands strokes.
            sanitized_svg = raw_svg
            san_report = None
            already_sanitized = False
        else:
            san_kwargs = _filter_kwargs(
                sanitize_svg,
                {"outline_text": spec["outline_text"]},
            )
            sanitized_svg, san_report = sanitize_svg(raw_svg, **san_kwargs)
            already_sanitized = True

        prep_kwargs = _filter_kwargs(
            prepare_cut,
            {
                "width_mm": spec["width_mm"],
                "mode": spec["mode"],
                "palette": spec["palette"],
                "min_sliver_mm": spec.get("min_sliver_mm", 1.5),
                "score_strokes": spec["score_strokes"],
                "gradient_bands": spec["gradient_bands"],
                "already_sanitized": already_sanitized,
                "outline_text": spec["outline_text"],
            },
        )
        cut_result = prepare_cut(sanitized_svg, **prep_kwargs)
        if san_report is None:
            san_report = getattr(cut_result, "sanitize_report", None)

        svg_kwargs = _filter_kwargs(export_cricut_svg, {"fit_curves": spec["fit_curves"]})
        cut_svg = export_cricut_svg(cut_result, **svg_kwargs)

        out_svg = OUT_DIR / f"{spec['id']}_cut.svg"
        out_dxf = OUT_DIR / f"{spec['id']}_cut.dxf"
        out_report = OUT_DIR / f"{spec['id']}_report.json"

        out_svg.write_text(cut_svg, encoding="utf-8")
        dxf_kwargs = _filter_kwargs(export_lightburn_dxf, {"fit_curves": spec["fit_curves"]})
        export_lightburn_dxf(cut_result, out_dxf, **dxf_kwargs)

        report = preflight_report(cut_result, san_report)
        if ssim is not None:
            report["ssim"] = round(ssim, 5)
        validation: dict[str, Any] | None = None
        if callable(validate_exports):
            validation = validate_exports(cut_svg, out_dxf)
            report["validation"] = validation

        out_report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        doc = ezdxf.readfile(str(out_dxf))
        audit_errors = len(doc.audit().errors)

        row = {
            "id": spec["id"],
            "file": spec["file"],
            "layers": len(cut_result.layers),
            "raw_nodes": int(report.get("raw_node_count", cut_result.node_count)),
            "exported_nodes": int(report.get("exported_node_count", cut_result.node_count)),
            "overlap_mm2": float(report.get("overlap_area_mm2", cut_result.overlap_area_mm2)),
            "slivers": int(report.get("sliver_count", len(cut_result.slivers))),
            "score_paths": int(report.get("score_path_count", len(getattr(cut_result, "score_paths", [])))),
            "clip_applied": int(
                getattr(san_report, "clip_paths_applied", 0)
                if san_report is not None
                else (report.get("sanitize") or {}).get("clip_paths_applied", 0)
            ),
            "text_outlined": int(
                getattr(san_report, "text_elements_outlined", 0)
                if san_report is not None
                else (report.get("sanitize") or {}).get("text_elements_outlined", 0)
            ),
            "text_skipped": int(report.get("text_elements_skipped", getattr(cut_result, "text_elements_skipped", 0))),
            "ssim": round(ssim, 4) if ssim is not None else None,
            "dxf_version": doc.dxfversion,
            "dxf_audit_errors": audit_errors,
            "valid": bool(validation.get("valid", audit_errors == 0)) if isinstance(validation, dict) else (audit_errors == 0),
            "elapsed_ms": round(elapsed_ms, 1),
        }
        results.append(row)

    summary = {"demos": results}
    (OUT_DIR / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary


def print_table(summary: dict[str, Any]) -> None:
    header = (
        f"{'Demo':<23} {'Layers':>6} {'Nodes(raw->fit)':>17} {'Overlap':>8} "
        f"{'Slv':>4} {'Scr':>4} {'SSIM':>7} {'DXF Err':>7} {'ms':>7}"
    )
    print(header)
    print("-" * len(header))
    for r in summary["demos"]:
        ssim_str = f"{r['ssim']:.4f}" if r["ssim"] is not None else "-"
        nodes_str = f"{r['raw_nodes']}->{r['exported_nodes']}"
        print(
            f"{r['id']:<23} {r['layers']:>6} {nodes_str:>17} {r['overlap_mm2']:>8.3f} "
            f"{r['slivers']:>4} {r['score_paths']:>4} {ssim_str:>7} "
            f"{r['dxf_audit_errors']:>7} {r['elapsed_ms']:>7.1f}"
        )


def main() -> None:
    summary = run_all()
    print_table(summary)
    print(f"\nWrote demo outputs and summary to {OUT_DIR}")


if __name__ == "__main__":
    main()
