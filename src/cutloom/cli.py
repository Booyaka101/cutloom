"""Command-line interface for CutLoom."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from cutloom.inference.engine import DEFAULT_MODEL_ID, LOW_VRAM_THRESHOLD_GB

try:
    from cutloom.embroidery import (
        EMBROIDERY_DEFAULTS as _EMB_DEFAULTS,
        FABRIC_PRESETS as _FABRIC_PRESETS,
    )
except ImportError:
    _EMB_DEFAULTS = {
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
    _FABRIC_PRESETS = {
        "light_cotton": {},
        "patch_twill": {},
        "stretchy_knit": {},
        "cap": {},
    }

if TYPE_CHECKING:
    from cutloom.cam.cutprep import CutPrepResult
    from cutloom.svg.sanitize import SanitizeReport

RASTER_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
SUPPORTED_BATCH_EXTENSIONS = RASTER_EXTENSIONS | {".svg"}


def _filter_kwargs(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Pass only keyword arguments supported by ``fn`` (handles forward/backward compat)."""
    import inspect

    params = inspect.signature(fn).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def _cut_options(fn: Any) -> Any:
    """Attach shared cut-prep CLI flags to a command."""
    options = [
        click.option("--width-mm", default=80.0, show_default=True, type=float, help="Target output width in millimeters."),
        click.option(
            "--mode",
            default="punch-through",
            show_default=True,
            type=click.Choice(["punch-through", "layered"], case_sensitive=False),
            help="Cut geometry mode.",
        ),
        click.option("--num-colors", default=None, type=int, help="Optional CIE-Lab color quantization count."),
        click.option(
            "--palette",
            default="none",
            show_default=True,
            type=click.Choice(
                ["none", "oracal-651", "siser-htv", "laser-basic", "dmc", "madeira"],
                case_sensitive=False,
            ),
            help="Snap layer colors to a physical vinyl, laser, or embroidery thread palette.",
        ),
        click.option("--min-sliver-mm", default=1.5, show_default=True, type=float, help="Minimum fragment dimension warning threshold (mm)."),
        click.option("--drop-slivers", is_flag=True, help="Remove fragments smaller than --min-sliver-mm."),
        click.option("--registration-marks", is_flag=True, help="Include corner registration marks."),
        click.option("--weeding-box", is_flag=True, help="Include outer weeding box."),
        click.option("--strip-bg", is_flag=True, help="Strip full-canvas background rectangle."),
        click.option("--offset-mm", default=0.0, show_default=True, type=float, help="Add die-cut outer contour offset in mm."),
        click.option("--kerf-mm", default=0.0, show_default=True, type=float, help="Laser kerf compensation width in mm."),
        click.option("--mirror-x", is_flag=True, help="Mirror design horizontally for HTV iron-on vinyl."),
        click.option(
            "--rotate",
            "rotate_deg",
            default="0",
            show_default=True,
            type=click.Choice(["0", "90", "180", "270"]),
            help="Rotate artwork clockwise in degrees.",
        ),
        click.option("--copies", default=1, show_default=True, type=int, help="Tile N copies on export sheet."),
        click.option("--fit-curves/--no-fit-curves", default=True, show_default=True, help="Fit smooth Bezier/circle curves on export."),
        click.option("--score-strokes", is_flag=True, help="Keep open stroked paths as single-line laser score paths."),
        click.option("--gradient-bands", default=1, show_default=True, type=int, help="Posterize SVG gradients into N discrete cut bands."),
        click.option("--no-outline-text", is_flag=True, help="Skip converting live <text> elements to vector path outlines."),
    ]
    for option in reversed(options):
        fn = option(fn)
    return fn


def _parse_layer_stitch_args(entries: tuple[str, ...]) -> dict[str, str] | None:
    if not entries:
        return None
    mapping: dict[str, str] = {}
    for raw in entries:
        if "=" not in raw:
            raise click.ClickException(
                f"Invalid --layer-stitch '{raw}'. Expected LAYER_ID=MODE."
            )
        layer_id, mode = raw.split("=", 1)
        layer_id = layer_id.strip()
        mode = mode.strip().lower()
        if not layer_id or not mode:
            raise click.ClickException(
                f"Invalid --layer-stitch '{raw}'. Expected non-empty LAYER_ID=MODE."
            )
        mapping[layer_id] = mode
    try:
        from cutloom.embroidery import normalize_layer_stitch_modes

        return normalize_layer_stitch_modes(mapping)
    except ImportError:
        return mapping
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _embroidery_tuning_options(fn: Any) -> Any:
    """Attach shared stitch mode, satin limits, fabric preset, and per-layer override flags."""
    preset_choices = list(_FABRIC_PRESETS.keys())
    options = [
        click.option(
            "--stitch-mode",
            default=None,
            type=click.Choice(["auto", "tatami", "satin"], case_sensitive=False),
            help=f"Polygon stitch routing mode (default: {_EMB_DEFAULTS['stitch_mode']}).",
        ),
        click.option(
            "--satin-max-width",
            "satin_max_width_mm",
            default=None,
            type=float,
            help=f"Maximum stroke width (mm) routed to satin columns in auto mode (default: {_EMB_DEFAULTS['satin_max_width_mm']}).",
        ),
        click.option(
            "--satin-split",
            "satin_split_mm",
            default=None,
            type=float,
            help=f"Split satin stitches wider than this threshold in mm (default: {_EMB_DEFAULTS['satin_split_mm']}).",
        ),
        click.option(
            "--fabric-preset",
            "fabric_preset",
            default=None,
            type=click.Choice(preset_choices, case_sensitive=False),
            help="Fabric stabilization preset adjusting density, pull comp, underlay, and satin caps.",
        ),
        click.option(
            "--layer-stitch",
            "layer_stitch",
            multiple=True,
            type=str,
            help="Override stitch mode per layer as LAYER_ID=MODE (auto|tatami|satin|run|bean). Repeatable.",
        ),
    ]
    for option in reversed(options):
        fn = option(fn)
    return fn


def _embroidery_output_options(fn: Any) -> Any:
    """Attach shared multi-format embroidery output and auto-satin flags."""
    options = [
        click.option("--pes", "out_pes", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Brother .PES embroidery path."),
        click.option("--dst", "out_dst", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Tajima .DST embroidery path."),
        click.option("--jef", "out_jef", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Janome .JEF embroidery path."),
        click.option("--vp3", "out_vp3", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Husqvarna Viking / Pfaff .VP3 embroidery path."),
        click.option("--exp", "out_exp", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Melco / Bernina .EXP embroidery path."),
        click.option("--xxx", "out_xxx", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output Singer .XXX embroidery path."),
    ]
    fn = _embroidery_tuning_options(fn)
    for option in reversed(options):
        fn = option(fn)
    return fn


def _embroidery_stats_dict(raw_stats: Any) -> dict[str, Any]:
    """Extract embroidery metrics from either a dict or EmbroideryStats dataclass/properties."""
    getter = raw_stats.get if isinstance(raw_stats, dict) else (lambda k, d=0: getattr(raw_stats, k, d))
    return {
        "total_stitches": int(getter("total_stitches", getter("stitch_count", 0))),
        "satin_stitches": int(getter("satin_stitches", 0)),
        "color_blocks": int(getter("color_blocks", 0)),
        "trims": int(getter("trims", getter("trim_count", 0))),
        "max_step_mm": float(getter("max_step_mm", 0.0)),
        "est_minutes": float(getter("est_minutes", getter("estimated_minutes", 0.0))),
    }


def _collect_emb_paths(
    *,
    out_pes: Path | None = None,
    out_dst: Path | None = None,
    out_jef: Path | None = None,
    out_vp3: Path | None = None,
    out_exp: Path | None = None,
    out_xxx: Path | None = None,
) -> dict[str, Path]:
    raw = {
        "pes": out_pes,
        "dst": out_dst,
        "jef": out_jef,
        "vp3": out_vp3,
        "exp": out_exp,
        "xxx": out_xxx,
    }
    return {fmt: path for fmt, path in raw.items() if path is not None}


def _resolve_cli_emb_kwargs(
    *,
    density_mm: float | None = None,
    underlay: bool | None = None,
    pull_comp_mm: float | None = None,
    score_stitch_type: str | None = None,
    stitch_mode: str | None = None,
    satin_max_width_mm: float | None = None,
    satin_split_mm: float | None = None,
    fabric_preset: str | None = None,
    layer_stitch_modes: dict[str, str] | None = None,
) -> dict[str, Any]:
    from cutloom.embroidery import resolve_embroidery_preset

    resolved = resolve_embroidery_preset(
        fabric_preset,
        {
            "row_spacing_mm": density_mm,
            "underlay": underlay,
            "pull_comp_mm": pull_comp_mm,
            "score_stitch_type": score_stitch_type.lower() if score_stitch_type else None,
            "stitch_mode": stitch_mode.lower() if stitch_mode else None,
            "satin_max_width_mm": satin_max_width_mm,
            "satin_split_mm": satin_split_mm,
        },
    )
    resolved["density_mm"] = resolved["row_spacing_mm"]
    if layer_stitch_modes:
        resolved["layer_stitch_modes"] = layer_stitch_modes
    return resolved


def _write_embroidery_outputs(
    cut_result: CutPrepResult,
    *,
    out_pes: Path | None = None,
    out_dst: Path | None = None,
    out_jef: Path | None = None,
    out_vp3: Path | None = None,
    out_exp: Path | None = None,
    out_xxx: Path | None = None,
    density_mm: float | None = None,
    underlay: bool | None = None,
    pull_comp_mm: float | None = None,
    score_stitch_type: str | None = None,
    stitch_mode: str | None = None,
    satin_max_width_mm: float | None = None,
    satin_split_mm: float | None = None,
    fabric_preset: str | None = None,
    layer_stitch_modes: dict[str, str] | None = None,
) -> Any | None:
    targets = _collect_emb_paths(
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
    )
    if not targets:
        return None
    try:
        from cutloom.embroidery import layers_to_embroidery, write_embroidery_files
    except ImportError as exc:
        raise click.ClickException(
            f"Embroidery export unavailable ({exc}). Install pyembroidery."
        ) from exc

    score_paths = getattr(cut_result, "score_paths_mm", None) or ()
    resolved = _resolve_cli_emb_kwargs(
        density_mm=density_mm,
        underlay=underlay,
        pull_comp_mm=pull_comp_mm,
        score_stitch_type=score_stitch_type,
        stitch_mode=stitch_mode,
        satin_max_width_mm=satin_max_width_mm,
        satin_split_mm=satin_split_mm,
        fabric_preset=fabric_preset,
        layer_stitch_modes=layer_stitch_modes,
    )
    emb_kwargs = _filter_kwargs(
        layers_to_embroidery,
        {
            "width_mm": cut_result.width_mm,
            "height_mm": cut_result.height_mm,
            "score_paths": score_paths,
            **resolved,
        },
    )
    emb_result = layers_to_embroidery(cut_result.layers, **emb_kwargs)
    extra = {fmt: path for fmt, path in targets.items() if fmt not in {"pes", "dst"}}
    write_embroidery_files(
        emb_result,
        pes_path=targets.get("pes"),
        dst_path=targets.get("dst"),
        extra_paths=extra or None,
    )
    return emb_result


def _write_outputs(
    cut_result: CutPrepResult,
    sanitize_report: SanitizeReport | None,
    *,
    out_svg: Path | None,
    out_dxf: Path | None,
    report_path: Path | None,
    out_pes: Path | None = None,
    out_dst: Path | None = None,
    out_jef: Path | None = None,
    out_vp3: Path | None = None,
    out_exp: Path | None = None,
    out_xxx: Path | None = None,
    stitch_mode: str | None = None,
    satin_max_width_mm: float | None = None,
    satin_split_mm: float | None = None,
    fabric_preset: str | None = None,
    layer_stitch_modes: dict[str, str] | None = None,
    out_zip: Path | None = None,
    stem: str = "design",
    fit_curves: bool = True,
    copies: int = 1,
    extra_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from cutloom.cam import exporters as exporters_mod
    from cutloom.cam.exporters import (
        export_cricut_svg,
        export_lightburn_dxf,
        preflight_report,
    )

    export_result = cut_result
    tile_fn = getattr(exporters_mod, "tile_cut_result", None)
    if copies > 1 and callable(tile_fn):
        export_result = tile_fn(cut_result, copies=copies)

    report = preflight_report(cut_result, sanitize_report)
    if extra_report:
        report.update(extra_report)

    if out_svg is not None:
        out_svg.parent.mkdir(parents=True, exist_ok=True)
        svg_kwargs = _filter_kwargs(export_cricut_svg, {"fit_curves": fit_curves})
        out_svg.write_text(export_cricut_svg(export_result, **svg_kwargs), encoding="utf-8")

    if out_dxf is not None:
        out_dxf.parent.mkdir(parents=True, exist_ok=True)
        dxf_kwargs = _filter_kwargs(export_lightburn_dxf, {"fit_curves": fit_curves})
        export_lightburn_dxf(export_result, out_dxf, **dxf_kwargs)

    emb_result = _write_embroidery_outputs(
        cut_result,
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
        stitch_mode=stitch_mode,
        satin_max_width_mm=satin_max_width_mm,
        satin_split_mm=satin_split_mm,
        fabric_preset=fabric_preset,
        layer_stitch_modes=layer_stitch_modes,
    )
    if emb_result is not None and hasattr(emb_result, "stats"):
        report["embroidery"] = _embroidery_stats_dict(emb_result.stats)

    if out_zip is not None:
        from cutloom.cam.exporters import export_layer_pack_zip

        if emb_result is None:
            # Optional embroidery bundle inside ZIP if pyembroidery is available.
            try:
                from cutloom.embroidery import layers_to_embroidery

                resolved = _resolve_cli_emb_kwargs(
                    stitch_mode=stitch_mode,
                    satin_max_width_mm=satin_max_width_mm,
                    satin_split_mm=satin_split_mm,
                    fabric_preset=fabric_preset,
                    layer_stitch_modes=layer_stitch_modes,
                )
                emb_kwargs = _filter_kwargs(
                    layers_to_embroidery,
                    {
                        "width_mm": cut_result.width_mm,
                        "height_mm": cut_result.height_mm,
                        "score_paths": getattr(cut_result, "score_paths_mm", None) or (),
                        **resolved,
                    },
                )
                emb_result = layers_to_embroidery(cut_result.layers, **emb_kwargs)
            except ValueError:
                raise
            except Exception as exc:
                emb_result = None
                msg = f"ZIP embroidery bundle skipped: {exc}"
                click.echo(f"[WARN] {msg}", err=True)
                warnings = report.setdefault("warnings", [])
                if isinstance(warnings, list) and msg not in warnings:
                    warnings.append(msg)
        zip_bytes = export_layer_pack_zip(
            cut_result,
            sanitize_report=sanitize_report,
            stem=stem,
            fit_curves=fit_curves,
            emb_result=emb_result,
        )
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        out_zip.write_bytes(zip_bytes)

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    return report


def _print_summary(
    label: str,
    cut_result: CutPrepResult,
    *,
    out_svg: Path | None,
    out_dxf: Path | None,
    report_path: Path | None,
    out_pes: Path | None = None,
    out_dst: Path | None = None,
    out_jef: Path | None = None,
    out_vp3: Path | None = None,
    out_exp: Path | None = None,
    out_xxx: Path | None = None,
    out_zip: Path | None = None,
) -> None:
    click.echo(
        f"[OK] {label}: {cut_result.width_mm:.2f}x{cut_result.height_mm:.2f} mm | "
        f"mode={cut_result.mode} | layers={len(cut_result.layers)} | "
        f"overlap={cut_result.overlap_area_mm2:.4f} mm2 | "
        f"slivers={len(cut_result.slivers)} | nodes={cut_result.node_count}"
    )
    if out_svg is not None:
        click.echo(f"  SVG:    {out_svg}")
    if out_dxf is not None:
        click.echo(f"  DXF:    {out_dxf}")
    for fmt, path in _collect_emb_paths(
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
    ).items():
        click.echo(f"  {fmt.upper() + ':':<7} {path}")
    if out_zip is not None:
        click.echo(f"  ZIP:    {out_zip}")
    if report_path is not None:
        click.echo(f"  Report: {report_path}")


def _run_prep_pipeline(
    svg_text: str,
    *,
    width_mm: float,
    mode: str,
    num_colors: int | None,
    min_sliver_mm: float,
    drop_slivers: bool,
    registration_marks: bool,
    weeding_box: bool,
    strip_bg: bool,
    palette: str = "none",
    offset_mm: float = 0.0,
    kerf_mm: float = 0.0,
    mirror_x: bool = False,
    rotate_deg: int = 0,
    score_strokes: bool = False,
    gradient_bands: int = 1,
    outline_text: bool = True,
    sanitize_report: SanitizeReport | None = None,
    already_sanitized: bool = False,
) -> tuple[CutPrepResult, SanitizeReport | None]:
    from cutloom.cam.cutprep import prepare_cut
    from cutloom.svg.sanitize import sanitize_svg

    if already_sanitized:
        sanitized_svg = svg_text
        report = sanitize_report
        prep_already_sanitized = True
    elif score_strokes:
        # Let prepare_cut extract open stroked paths into ScorePath before sanitize_svg expands strokes.
        sanitized_svg = svg_text
        report = sanitize_report
        prep_already_sanitized = False
    else:
        san_kwargs = _filter_kwargs(
            sanitize_svg,
            {
                "strip_bg": strip_bg,
                "outline_text": outline_text,
            },
        )
        sanitized_svg, report = sanitize_svg(svg_text, **san_kwargs)
        prep_already_sanitized = True

    palette_arg = None if (not palette or palette.lower() == "none") else palette.lower()
    prep_kwargs = _filter_kwargs(
        prepare_cut,
        {
            "width_mm": width_mm,
            "mode": mode.lower(),
            "num_colors": num_colors,
            "min_sliver_mm": min_sliver_mm,
            "drop_slivers": drop_slivers,
            "registration_marks": registration_marks,
            "weeding_box": weeding_box,
            "strip_bg": strip_bg,
            "offset_mm": offset_mm,
            "kerf_mm": kerf_mm,
            "mirror_x": mirror_x,
            "rotate_deg": int(rotate_deg),
            "already_sanitized": prep_already_sanitized,
            "palette": palette_arg,
            "score_strokes": score_strokes,
            "gradient_bands": max(1, int(gradient_bands)),
            "outline_text": outline_text,
        },
    )
    cut_result = prepare_cut(sanitized_svg, **prep_kwargs)
    if report is None:
        report = getattr(cut_result, "sanitize_report", None)
    return cut_result, report


def _trace_raster_image(
    image_path: Path,
    *,
    tracer: str,
    model_id: str,
    candidates: int,
    strip_bg: bool,
    num_colors: int | None,
    progress_cb: Any = None,
) -> tuple[Any, str, bool]:
    """Run classic, neural, or auto raster tracing.

    Returns ``(GenerationResult, tracer_used, already_sanitized)``.
    """
    from cutloom.inference.classic_trace import (
        choose_tracer,
        trace_raster_centerline,
        trace_raster_classic,
    )
    from cutloom.inference.engine import generate_svg, load_image_utf8

    resolved = tracer.lower()
    if resolved == "auto":
        img = load_image_utf8(image_path)
        resolved = choose_tracer(img, "auto")
        click.echo(f"  -> Auto tracer selected: {resolved}")

    if resolved == "centerline":
        from cutloom.inference.classic_trace import _is_multicolor_filled_artwork

        img_for_check = img if tracer.lower() == "auto" else load_image_utf8(image_path)
        if _is_multicolor_filled_artwork(img_for_check):
            click.echo(
                "[WARN] Input looks like a multi-color filled graphic; centerline tracing is "
                "for line art/sketches. Use --tracer classic for filled color logos.",
                err=True,
            )
        gen = trace_raster_centerline(image_path, progress_cb=progress_cb)
        return gen, "centerline", False

    if resolved == "classic":
        from cutloom.inference.classic_trace import is_flat_color_artwork

        img_for_check = img if tracer.lower() == "auto" else load_image_utf8(image_path)
        if not is_flat_color_artwork(img_for_check):
            click.echo(
                "[WARN] Image looks photographic or noisy; classic tracer works best on flat-color artwork. "
                "Use --tracer neural on a CUDA GPU for higher fidelity.",
                err=True,
            )
        gen = trace_raster_classic(
            image_path,
            num_colors=num_colors,
            progress_cb=progress_cb,
        )
        return gen, "classic", False

    gen = generate_svg(
        image_path,
        model_id=model_id,
        candidates=candidates,
        strip_bg=strip_bg,
        progress_cb=progress_cb,
    )
    return gen, "neural", True


def _check_module(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


@click.group(help="CutLoom: local SVG, DXF, and embroidery studio toolkit.")
def main() -> None:
    """CutLoom CLI entry point."""


@main.command("prep-svg", help="Sanitize and prepare an existing SVG for cutting or embroidery (100% offline).")
@click.argument("svg_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out-svg", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output cut-ready SVG path.")
@click.option("--out-dxf", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output LightBurn R2010 DXF path.")
@_embroidery_output_options
@click.option("--zip", "out_zip", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output per-color layer pack .ZIP path.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output preflight JSON report path.")
@_cut_options
def prep_svg_cmd(
    svg_path: Path,
    out_svg: Path | None,
    out_dxf: Path | None,
    out_pes: Path | None,
    out_dst: Path | None,
    out_jef: Path | None,
    out_vp3: Path | None,
    out_exp: Path | None,
    out_xxx: Path | None,
    stitch_mode: str | None,
    satin_max_width_mm: float | None,
    satin_split_mm: float | None,
    fabric_preset: str | None,
    layer_stitch: tuple[str, ...],
    out_zip: Path | None,
    report_path: Path | None,
    width_mm: float,
    mode: str,
    num_colors: int | None,
    palette: str,
    min_sliver_mm: float,
    drop_slivers: bool,
    registration_marks: bool,
    weeding_box: bool,
    strip_bg: bool,
    offset_mm: float,
    kerf_mm: float,
    mirror_x: bool,
    rotate_deg: str,
    copies: int,
    fit_curves: bool,
    score_strokes: bool,
    gradient_bands: int,
    no_outline_text: bool,
) -> None:
    if all(
        p is None
        for p in (out_svg, out_dxf, out_pes, out_dst, out_jef, out_vp3, out_exp, out_xxx, out_zip, report_path)
    ):
        out_svg = svg_path.with_name(f"{svg_path.stem}_cut.svg")

    layer_stitch_modes = _parse_layer_stitch_args(layer_stitch)
    raw_svg = svg_path.read_text(encoding="utf-8")
    cut_result, sanitize_report = _run_prep_pipeline(
        raw_svg,
        width_mm=width_mm,
        mode=mode,
        num_colors=num_colors,
        min_sliver_mm=min_sliver_mm,
        drop_slivers=drop_slivers,
        registration_marks=registration_marks,
        weeding_box=weeding_box,
        strip_bg=strip_bg,
        palette=palette,
        offset_mm=offset_mm,
        kerf_mm=kerf_mm,
        mirror_x=mirror_x,
        rotate_deg=int(rotate_deg),
        score_strokes=score_strokes,
        gradient_bands=gradient_bands,
        outline_text=not no_outline_text,
    )
    try:
        _write_outputs(
            cut_result,
            sanitize_report,
            out_svg=out_svg,
            out_dxf=out_dxf,
            out_pes=out_pes,
            out_dst=out_dst,
            out_jef=out_jef,
            out_vp3=out_vp3,
            out_exp=out_exp,
            out_xxx=out_xxx,
            stitch_mode=stitch_mode,
            satin_max_width_mm=satin_max_width_mm,
            satin_split_mm=satin_split_mm,
            fabric_preset=fabric_preset,
            layer_stitch_modes=layer_stitch_modes,
            out_zip=out_zip,
            stem=svg_path.stem,
            report_path=report_path,
            fit_curves=fit_curves,
            copies=copies,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    _print_summary(
        svg_path.name,
        cut_result,
        out_svg=out_svg,
        out_dxf=out_dxf,
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
        out_zip=out_zip,
        report_path=report_path,
    )


@main.command("convert", help="Vectorize a raster image locally (classic, centerline, or Unlimited-SVG) and prepare it for cutting.")
@click.argument("image_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out-svg", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output cut-ready SVG path.")
@click.option("--out-dxf", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output LightBurn R2010 DXF path.")
@_embroidery_output_options
@click.option("--zip", "out_zip", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output per-color layer pack .ZIP path.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output preflight JSON report path.")
@click.option(
    "--tracer",
    default="auto",
    show_default=True,
    type=click.Choice(["classic", "centerline", "neural", "auto"], case_sensitive=False),
    help="Raster vectorization backend (classic CPU, centerline skeleton, neural Unlimited-SVG, or auto).",
)
@click.option("--candidates", default=1, show_default=True, type=int, help="Number of Best-of-N candidates ranked by SSIM.")
@click.option("--model-id", default=DEFAULT_MODEL_ID, show_default=True, type=str, help="Hugging Face model id.")
@_cut_options
def convert_cmd(
    image_path: Path,
    out_svg: Path | None,
    out_dxf: Path | None,
    out_pes: Path | None,
    out_dst: Path | None,
    out_jef: Path | None,
    out_vp3: Path | None,
    out_exp: Path | None,
    out_xxx: Path | None,
    stitch_mode: str | None,
    satin_max_width_mm: float | None,
    satin_split_mm: float | None,
    fabric_preset: str | None,
    layer_stitch: tuple[str, ...],
    out_zip: Path | None,
    report_path: Path | None,
    tracer: str,
    candidates: int,
    model_id: str,
    width_mm: float,
    mode: str,
    num_colors: int | None,
    palette: str,
    min_sliver_mm: float,
    drop_slivers: bool,
    registration_marks: bool,
    weeding_box: bool,
    strip_bg: bool,
    offset_mm: float,
    kerf_mm: float,
    mirror_x: bool,
    rotate_deg: str,
    copies: int,
    fit_curves: bool,
    score_strokes: bool,
    gradient_bands: int,
    no_outline_text: bool,
) -> None:
    if all(
        p is None
        for p in (out_svg, out_dxf, out_pes, out_dst, out_jef, out_vp3, out_exp, out_xxx, out_zip, report_path)
    ):
        out_svg = image_path.with_name(f"{image_path.stem}_cut.svg")

    layer_stitch_modes = _parse_layer_stitch_args(layer_stitch)

    def _progress(_stage: str, _frac: float, message: str) -> None:
        click.echo(f"  -> {message}")

    from PIL import UnidentifiedImageError

    try:
        gen, tracer_used, pre_sanitized = _trace_raster_image(
            image_path,
            tracer=tracer,
            model_id=model_id,
            candidates=candidates,
            strip_bg=strip_bg,
            num_colors=num_colors,
            progress_cb=_progress,
        )
    except (RuntimeError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise click.ClickException(f"Failed to convert {image_path.name}: {exc}") from exc

    effective_score_strokes = score_strokes or (tracer_used == "centerline")
    cut_result, sanitize_report = _run_prep_pipeline(
        gen.svg_text,
        width_mm=width_mm,
        mode=mode,
        num_colors=num_colors if tracer_used == "neural" else None,
        min_sliver_mm=min_sliver_mm,
        drop_slivers=drop_slivers,
        registration_marks=registration_marks,
        weeding_box=weeding_box,
        strip_bg=False if pre_sanitized else strip_bg,
        palette=palette,
        offset_mm=offset_mm,
        kerf_mm=kerf_mm,
        mirror_x=mirror_x,
        rotate_deg=int(rotate_deg),
        score_strokes=effective_score_strokes,
        gradient_bands=gradient_bands,
        outline_text=not no_outline_text,
        sanitize_report=getattr(gen, "sanitize_report", None),
        already_sanitized=pre_sanitized,
    )
    extra_report = {
        "generation": {
            "tracer": tracer_used,
            "model_id": model_id if tracer_used == "neural" else f"{tracer_used}-cpu",
            "attempts": gen.attempts,
            "best_ssim": gen.best_ssim,
            "temperatures_tried": gen.temperatures_tried,
            "loop_aborted": gen.loop_aborted,
        }
    }
    try:
        _write_outputs(
            cut_result,
            sanitize_report,
            out_svg=out_svg,
            out_dxf=out_dxf,
            out_pes=out_pes,
            out_dst=out_dst,
            out_jef=out_jef,
            out_vp3=out_vp3,
            out_exp=out_exp,
            out_xxx=out_xxx,
            stitch_mode=stitch_mode,
            satin_max_width_mm=satin_max_width_mm,
            satin_split_mm=satin_split_mm,
            fabric_preset=fabric_preset,
            layer_stitch_modes=layer_stitch_modes,
            out_zip=out_zip,
            stem=image_path.stem,
            report_path=report_path,
            fit_curves=fit_curves,
            copies=copies,
            extra_report=extra_report,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    _print_summary(
        image_path.name,
        cut_result,
        out_svg=out_svg,
        out_dxf=out_dxf,
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
        out_zip=out_zip,
        report_path=report_path,
    )
    if gen.loop_aborted:
        click.echo(
            "[WARN] Winning candidate hit a repetition loop abort; output may be truncated.",
            err=True,
        )


@main.command("to-embroidery", help="Convert an SVG directly into .PES, .DST, .JEF, .VP3, .EXP, and/or .XXX stitch files.")
@click.argument("svg_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@_embroidery_output_options
@click.option("--width-mm", default=80.0, show_default=True, type=float, help="Target embroidery width in millimeters.")
@click.option(
    "--palette",
    default="dmc",
    show_default=True,
    type=click.Choice(["dmc", "madeira", "none"], case_sensitive=False),
    help="Thread swatch palette for color snapping.",
)
@click.option("--density", default=None, type=float, help=f"Fill/satin stitch row spacing in mm (default: {_EMB_DEFAULTS['row_spacing_mm']}).")
@click.option("--underlay/--no-underlay", default=None, help=f"Add stabilizing underlay under fills and satin columns (default: {_EMB_DEFAULTS['underlay']}).")
@click.option("--pull-comp", default=None, type=float, help=f"Fabric pull compensation in mm (default: {_EMB_DEFAULTS['pull_comp_mm']}).")
@click.option(
    "--score-stitch-type",
    default=None,
    type=click.Choice(["run", "bean"], case_sensitive=False),
    help=f"Stitch style for open score/line-art paths (default: {_EMB_DEFAULTS['score_stitch_type']}).",
)
@click.option("--mirror-x", is_flag=True, help="Mirror design horizontally.")
@click.option("--rotate", "rotate_deg", default="0", show_default=True, type=click.Choice(["0", "90", "180", "270"]))
@click.option("--num-colors", default=None, type=int, help="Optional color quantization count.")
@click.option("--strip-bg", is_flag=True, help="Strip full-canvas background rectangle.")
def to_embroidery_cmd(
    svg_path: Path,
    out_pes: Path | None,
    out_dst: Path | None,
    out_jef: Path | None,
    out_vp3: Path | None,
    out_exp: Path | None,
    out_xxx: Path | None,
    stitch_mode: str | None,
    satin_max_width_mm: float | None,
    satin_split_mm: float | None,
    fabric_preset: str | None,
    layer_stitch: tuple[str, ...],
    width_mm: float,
    palette: str,
    density: float | None,
    underlay: bool | None,
    pull_comp: float | None,
    score_stitch_type: str | None,
    mirror_x: bool,
    rotate_deg: str,
    num_colors: int | None,
    strip_bg: bool,
) -> None:
    if not _collect_emb_paths(
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
    ):
        out_pes = svg_path.with_suffix(".pes")

    layer_stitch_modes = _parse_layer_stitch_args(layer_stitch)
    try:
        raw_svg = svg_path.read_text(encoding="utf-8")
        if "<svg" not in raw_svg.lower():
            raise click.ClickException(
                f"{svg_path.name} does not look like an SVG document."
            )
        cut_result, _san_rep = _run_prep_pipeline(
            raw_svg,
            width_mm=width_mm,
            mode="punch-through",
            num_colors=num_colors,
            min_sliver_mm=1.0,
            drop_slivers=False,
            registration_marks=False,
            weeding_box=False,
            strip_bg=strip_bg,
            palette=palette,
            mirror_x=mirror_x,
            rotate_deg=int(rotate_deg),
        )
        score_paths = getattr(cut_result, "score_paths_mm", None) or ()
        if not cut_result.layers and not score_paths:
            raise click.ClickException(
                f"No filled cut layers to embroider in {svg_path.name}."
            )
        emb_result = _write_embroidery_outputs(
            cut_result,
            out_pes=out_pes,
            out_dst=out_dst,
            out_jef=out_jef,
            out_vp3=out_vp3,
            out_exp=out_exp,
            out_xxx=out_xxx,
            density_mm=density,
            underlay=underlay,
            pull_comp_mm=pull_comp,
            score_stitch_type=score_stitch_type,
            stitch_mode=stitch_mode,
            satin_max_width_mm=satin_max_width_mm,
            satin_split_mm=satin_split_mm,
            fabric_preset=fabric_preset,
            layer_stitch_modes=layer_stitch_modes,
        )
    except click.ClickException:
        raise
    except (ValueError, OSError, RuntimeError) as exc:
        raise click.ClickException(f"Failed to embroider {svg_path.name}: {exc}") from exc
    stats = _embroidery_stats_dict(emb_result.stats)
    satin_part = f" ({stats['satin_stitches']} satin)" if stats["satin_stitches"] > 0 else ""
    click.echo(
        f"[OK] {svg_path.name}: {stats['total_stitches']} stitches{satin_part} | "
        f"{stats['color_blocks']} colors | "
        f"{stats['trims']} trims | "
        f"max_step={stats['max_step_mm']:.2f} mm | "
        f"est={stats['est_minutes']:.1f} min"
    )
    for fmt, path in _collect_emb_paths(
        out_pes=out_pes,
        out_dst=out_dst,
        out_jef=out_jef,
        out_vp3=out_vp3,
        out_exp=out_exp,
        out_xxx=out_xxx,
    ).items():
        click.echo(f"  {fmt.upper()}: {path}")


@main.command("batch", help="Process all SVG and raster files in INPUT_DIR into OUT_DIR.")
@click.argument("input_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.argument("out_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--tracer",
    default="auto",
    show_default=True,
    type=click.Choice(["classic", "centerline", "neural", "auto"], case_sensitive=False),
    help="Raster vectorization backend for raster inputs.",
)
@click.option("--candidates", default=1, show_default=True, type=int, help="Best-of-N candidates for raster inputs.")
@click.option("--model-id", default=DEFAULT_MODEL_ID, show_default=True, type=str, help="Hugging Face model id for raster inputs.")
@click.option("--dxf", is_flag=True, help="Also export LightBurn DXF files.")
@click.option("--pes", is_flag=True, help="Also export Brother .PES embroidery files.")
@click.option("--dst", is_flag=True, help="Also export Tajima .DST embroidery files.")
@click.option("--jef", is_flag=True, help="Also export Janome .JEF embroidery files.")
@click.option("--vp3", is_flag=True, help="Also export Husqvarna Viking / Pfaff .VP3 embroidery files.")
@click.option("--exp", is_flag=True, help="Also export Melco / Bernina .EXP embroidery files.")
@click.option("--xxx", is_flag=True, help="Also export Singer .XXX embroidery files.")
@_embroidery_tuning_options
@click.option("--zip", "write_zip", is_flag=True, help="Also export per-color layer pack .ZIP files.")
@click.option("--report", "write_report", is_flag=True, help="Also export preflight JSON reports.")
@_cut_options
def batch_cmd(
    input_dir: Path,
    out_dir: Path,
    tracer: str,
    candidates: int,
    model_id: str,
    dxf: bool,
    pes: bool,
    dst: bool,
    jef: bool,
    vp3: bool,
    exp: bool,
    xxx: bool,
    stitch_mode: str | None,
    satin_max_width_mm: float | None,
    satin_split_mm: float | None,
    fabric_preset: str | None,
    layer_stitch: tuple[str, ...],
    write_zip: bool,
    write_report: bool,
    width_mm: float,
    mode: str,
    num_colors: int | None,
    palette: str,
    min_sliver_mm: float,
    drop_slivers: bool,
    registration_marks: bool,
    weeding_box: bool,
    strip_bg: bool,
    offset_mm: float,
    kerf_mm: float,
    mirror_x: bool,
    rotate_deg: str,
    copies: int,
    fit_curves: bool,
    score_strokes: bool,
    gradient_bands: int,
    no_outline_text: bool,
) -> None:
    layer_stitch_modes = _parse_layer_stitch_args(layer_stitch)
    files = sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_BATCH_EXTENSIONS
    )
    if not files:
        click.echo(f"[WARN] No supported SVG or raster files found in {input_dir}")
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    succeeded = 0
    failed = 0

    for src in files:
        out_svg = out_dir / f"{src.stem}_cut.svg"
        out_dxf = (out_dir / f"{src.stem}_cut.dxf") if dxf else None
        out_pes = (out_dir / f"{src.stem}.pes") if pes else None
        out_dst = (out_dir / f"{src.stem}.dst") if dst else None
        out_jef = (out_dir / f"{src.stem}.jef") if jef else None
        out_vp3 = (out_dir / f"{src.stem}.vp3") if vp3 else None
        out_exp = (out_dir / f"{src.stem}.exp") if exp else None
        out_xxx = (out_dir / f"{src.stem}.xxx") if xxx else None
        out_zip = (out_dir / f"{src.stem}_pack.zip") if write_zip else None
        out_report = (out_dir / f"{src.stem}_report.json") if write_report else None
        try:
            extra_report: dict[str, Any] | None = None
            pre_san_report: SanitizeReport | None = None
            is_pre_sanitized = False
            prep_colors = num_colors
            effective_score_strokes = score_strokes
            if src.suffix.lower() == ".svg":
                raw_svg = src.read_text(encoding="utf-8")
                apply_strip_bg = strip_bg
            else:
                gen, tracer_used, is_pre_sanitized = _trace_raster_image(
                    src,
                    tracer=tracer,
                    model_id=model_id,
                    candidates=candidates,
                    strip_bg=strip_bg,
                    num_colors=num_colors,
                )
                raw_svg = gen.svg_text
                apply_strip_bg = False if is_pre_sanitized else strip_bg
                pre_san_report = getattr(gen, "sanitize_report", None)
                if tracer_used in {"classic", "centerline"}:
                    prep_colors = None
                if tracer_used == "centerline":
                    effective_score_strokes = True
                extra_report = {
                    "generation": {
                        "tracer": tracer_used,
                        "model_id": model_id if tracer_used == "neural" else f"{tracer_used}-cpu",
                        "attempts": gen.attempts,
                        "best_ssim": gen.best_ssim,
                        "temperatures_tried": gen.temperatures_tried,
                        "loop_aborted": gen.loop_aborted,
                    }
                }

            cut_result, sanitize_report = _run_prep_pipeline(
                raw_svg,
                width_mm=width_mm,
                mode=mode,
                num_colors=prep_colors,
                min_sliver_mm=min_sliver_mm,
                drop_slivers=drop_slivers,
                registration_marks=registration_marks,
                weeding_box=weeding_box,
                strip_bg=apply_strip_bg,
                palette=palette,
                offset_mm=offset_mm,
                kerf_mm=kerf_mm,
                mirror_x=mirror_x,
                rotate_deg=int(rotate_deg),
                score_strokes=effective_score_strokes,
                gradient_bands=gradient_bands,
                outline_text=not no_outline_text,
                sanitize_report=pre_san_report,
                already_sanitized=is_pre_sanitized,
            )
            _write_outputs(
                cut_result,
                sanitize_report,
                out_svg=out_svg,
                out_dxf=out_dxf,
                out_pes=out_pes,
                out_dst=out_dst,
                out_jef=out_jef,
                out_vp3=out_vp3,
                out_exp=out_exp,
                out_xxx=out_xxx,
                stitch_mode=stitch_mode,
                satin_max_width_mm=satin_max_width_mm,
                satin_split_mm=satin_split_mm,
                fabric_preset=fabric_preset,
                layer_stitch_modes=layer_stitch_modes,
                out_zip=out_zip,
                stem=src.stem,
                report_path=out_report,
                fit_curves=fit_curves,
                copies=copies,
                extra_report=extra_report,
            )
            _print_summary(
                src.name,
                cut_result,
                out_svg=out_svg,
                out_dxf=out_dxf,
                out_pes=out_pes,
                out_dst=out_dst,
                out_jef=out_jef,
                out_vp3=out_vp3,
                out_exp=out_exp,
                out_xxx=out_xxx,
                out_zip=out_zip,
                report_path=out_report,
            )
            succeeded += 1
        except Exception as exc:
            failed += 1
            click.echo(f"[ERROR] {src.name}: {exc}", err=True)

    click.echo(f"Batch complete: {succeeded} succeeded, {failed} failed.")
    if failed > 0:
        sys.exit(1)


@main.command("ui", help="Launch the local CutLoom split-screen web workbench.")
@click.option("--host", default="127.0.0.1", show_default=True, type=str, help="Bind host address.")
@click.option("--port", default=8765, show_default=True, type=int, help="Bind port number.")
@click.option("--no-browser", is_flag=True, help="Do not open a web browser automatically.")
def ui_cmd(host: str, port: int, no_browser: bool) -> None:
    try:
        from cutloom.server import run_server
    except ImportError as exc:
        raise click.ClickException(
            f"Web workbench server unavailable: {exc}"
        ) from exc

    url = f"http://{host}:{port}"
    click.echo(f"Starting CutLoom UI at {url}")
    if not no_browser:
        timer = threading.Timer(1.0, webbrowser.open, args=(url,))
        timer.daemon = True
        timer.start()

    run_server(host=host, port=port)


@main.command("doctor", help="Check Python environment, core CAM deps, and optional GPU stack.")
def doctor_cmd() -> None:
    py_ver = sys.version_info
    py_str = f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}"
    py_ok = (py_ver.major, py_ver.minor) >= (3, 12)
    click.echo(f"CutLoom Doctor (Python {py_str})")
    click.echo(f"  [{'OK' if py_ok else 'WARN'}] Python >= 3.12 (found {py_str})")

    core_checks = [
        ("click", "click", "pip install click"),
        ("lxml", "lxml", "pip install lxml"),
        ("PIL", "Pillow", "pip install Pillow"),
        ("numpy", "numpy", "pip install numpy"),
        ("resvg_py", "resvg-py", "pip install resvg-py"),
        ("svgpathtools", "svgpathtools", "pip install svgpathtools"),
        ("shapely", "shapely", 'pip install "shapely>=2.0"'),
        ("scipy", "scipy", "pip install scipy"),
        ("skimage", "scikit-image", "pip install scikit-image"),
        ("ezdxf", "ezdxf", "pip install ezdxf"),
        ("pyembroidery", "pyembroidery", "pip install pyembroidery"),
        ("fastapi", "fastapi", "pip install fastapi"),
        ("uvicorn", "uvicorn", "pip install uvicorn"),
        ("multipart", "python-multipart", "pip install python-multipart"),
    ]

    missing_core: list[tuple[str, str]] = []
    click.echo("Core dependencies:")
    for mod, label, install_hint in core_checks:
        present = _check_module(mod)
        tag = "OK" if present else "MISSING"
        extra = "" if present else f"  -> {install_hint}"
        click.echo(f"  [{tag}] {label}{extra}")
        if not present:
            missing_core.append((label, install_hint))

    gpu_checks = [
        ("torch", "torch"),
        ("transformers", "transformers"),
        ("huggingface_hub", "huggingface_hub"),
        ("accelerate", "accelerate"),
    ]
    click.echo("Optional GPU inference dependencies (for `cutloom convert`):")
    missing_gpu = False
    for mod, label in gpu_checks:
        present = _check_module(mod)
        tag = "OK" if present else "OPT"
        click.echo(f"  [{tag}] {label}")
        if not present:
            missing_gpu = True

    if _check_module("torch"):
        try:
            import torch  # type: ignore[import-not-found]

            if torch.cuda.is_available():
                props = torch.cuda.get_device_properties(0)
                vram_gb = props.total_memory / (1024**3)
                vram_tag = "OK" if vram_gb >= LOW_VRAM_THRESHOLD_GB else "WARN"
                click.echo(
                    f"  [{vram_tag}] CUDA GPU: {props.name} ({vram_gb:.1f} GB VRAM)"
                )
                if vram_gb < LOW_VRAM_THRESHOLD_GB:
                    click.echo(
                        f"        Recommended VRAM is >= {LOW_VRAM_THRESHOLD_GB:.0f} GB for Unlimited-SVG."
                    )
            else:
                click.echo("  [WARN] CUDA available: False (CPU-only mode)")
        except Exception as exc:
            click.echo(f"  [WARN] Could not inspect torch/CUDA: {exc}")
    else:
        click.echo("  [INFO] GPU stack not installed; offline `prep-svg` works fully.")
        if missing_gpu:
            click.echo('         To enable local AI conversion: pip install "cutloom[gpu]"')

    if missing_core:
        click.echo(
            "Action: install missing core deps with: pip install -e ."
        )
        sys.exit(1)

    click.echo("Status: Ready for offline SVG prep and CAM export.")


if __name__ == "__main__":
    main()
