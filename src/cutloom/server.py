"""Local FastAPI server and static asset host for the CutLoom workbench."""

from __future__ import annotations

import atexit
import base64
import importlib.util
import inspect
import io
import json
import logging
import math
import queue
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from collections import OrderedDict
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from lxml import etree
from PIL import Image, UnidentifiedImageError

from cutloom import __version__
from cutloom.cam import exporters as exporters_mod
from cutloom.cam.cutprep import CutLayer, CutPrepResult, SliverWarning, prepare_cut
from cutloom.cam.exporters import export_cricut_svg, export_lightburn_dxf, preflight_report
from cutloom.eval.diff import compare_raster_to_svg
from cutloom.svg.sanitize import SanitizeReport, sanitize_svg

logger = logging.getLogger(__name__)

_PKG_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _PKG_DIR.parents[1]
_DEFAULT_WEB_DIST = (
    _PKG_DIR / "web_dist"
    if (_PKG_DIR / "web_dist" / "index.html").is_file()
    else _REPO_ROOT / "web" / "dist"
)
_DEFAULT_DEMO_DIR = (
    _PKG_DIR / "demo_assets"
    if (_PKG_DIR / "demo_assets").is_dir()
    else _REPO_ROOT / "demo"
)
_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SVG_LIKE_RE = re.compile(
    r"<\s*(?:[A-Za-z0-9_-]+:)?(?:svg|path|rect|circle|ellipse|polygon|polyline|line|g|text|use|defs)\b",
    flags=re.IGNORECASE,
)
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_MAX_JOBS = 64
_GPU_PACKAGES = ("torch", "transformers", "huggingface_hub")
_GPU_INSTALL_CMD = 'pip install "cutloom[gpu]"'
_ALLOWED_MODES = ("punch-through", "layered")
_ALLOWED_TRACERS = ("auto", "classic", "centerline", "neural")
_ALLOWED_ROTATIONS = (0, 90, 180, 270)
_ALLOWED_SCORE_STITCH_TYPES = ("run", "bean")
_ALLOWED_STITCH_MODES = ("auto", "tatami", "satin")
_ALLOWED_EMB_PALETTES = ("none", "dmc", "madeira")
_EMB_DOWNLOAD_KINDS = ("pes", "dst", "jef", "vp3", "exp", "xxx")
_CUT_OPTION_KEYS = (
    "width_mm",
    "mode",
    "num_colors",
    "min_sliver_mm",
    "drop_slivers",
    "drop_sliver_ids",
    "registration_marks",
    "weeding_box",
    "strip_bg",
    "palette",
    "fit_curves",
    "score_strokes",
    "gradient_bands",
    "outline_text",
    "offset_mm",
    "kerf_mm",
    "mirror_x",
    "rotate_deg",
    "exclude_layer_ids",
    "merge_layer_groups",
    "layer_color_overrides",
    "layer_order",
    "add_backing_layer",
    "backing_offset_mm",
    "backing_color_hex",
    "copies",
    "copy_gap_mm",
    "sheet_width_mm",
)
_EMB_BODY_KEYS = frozenset(
    {
        "job_id",
        "fabric_preset",
        "layer_stitch_modes",
        "row_spacing_mm",
        "stitch_length_mm",
        "fill_angle_deg",
        "trim_jump_mm",
        "include_perimeter",
        "underlay",
        "pull_comp_mm",
        "lock_stitches",
        "score_stitch_type",
        "stitch_mode",
        "satin_max_width_mm",
        "satin_split_mm",
        "palette",
    }
)
try:
    from cutloom.embroidery import EMBROIDERY_DEFAULTS as _EMB_DEFAULTS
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
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_THUMBNAIL_CACHE: dict[str, str] = {}
_ALLOWED_DOWNLOAD_KINDS = {
    "svg": ("cricut.svg", "image/svg+xml", "_cut.svg"),
    "dxf": ("output.dxf", "application/dxf", "_cut.dxf"),
    "report": ("report.json", "application/json", "_report.json"),
    "zip": ("pack.zip", "application/zip", "_pack.zip"),
    "pes": ("embroidery.pes", "application/octet-stream", ".pes"),
    "dst": ("embroidery.dst", "application/octet-stream", ".dst"),
    "jef": ("embroidery.jef", "application/octet-stream", ".jef"),
    "vp3": ("embroidery.vp3", "application/octet-stream", ".vp3"),
    "exp": ("embroidery.exp", "application/octet-stream", ".exp"),
    "xxx": ("embroidery.xxx", "application/octet-stream", ".xxx"),
}
_DEMO_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "clipped_logo",
        "title": "Clipped Logo + Text",
        "filename": "clipped_logo.svg",
        "kind": "svg",
        "description": "Half-rect clipPath, Illustrator CSS, <use> star, dup gradient, live text, confetti speck + i-dot.",
        "default_options": {
            "width_mm": 100.0,
            "mode": "punch-through",
            "num_colors": None,
            "palette": None,
            "min_sliver_mm": 1.5,
            "offset_mm": 0.0,
            "kerf_mm": 0.0,
            "registration_marks": False,
            "weeding_box": False,
            "strip_bg": False,
            "outline_text": True,
            "fit_curves": True,
            "score_strokes": False,
            "gradient_bands": 1,
        },
    },
    {
        "id": "laser_enclosure_panel",
        "title": "Laser Panel",
        "filename": "laser_enclosure_panel.svg",
        "kind": "svg",
        "description": "Rounded enclosure panel with mounting holes, single-line score fold lines, and text label.",
        "default_options": {
            "width_mm": 120.0,
            "mode": "layered",
            "num_colors": None,
            "palette": None,
            "min_sliver_mm": 0.8,
            "offset_mm": 0.0,
            "kerf_mm": 0.0,
            "registration_marks": False,
            "weeding_box": False,
            "strip_bg": False,
            "outline_text": True,
            "fit_curves": True,
            "score_strokes": True,
            "gradient_bands": 1,
        },
    },
    {
        "id": "gradient_sticker",
        "title": "Gradient Sticker",
        "filename": "gradient_sticker.svg",
        "kind": "svg",
        "description": "Multi-stop linear and radial gradient badge posterized into cuttable vinyl bands.",
        "default_options": {
            "width_mm": 90.0,
            "mode": "punch-through",
            "num_colors": None,
            "palette": None,
            "min_sliver_mm": 1.2,
            "offset_mm": 0.0,
            "kerf_mm": 0.0,
            "registration_marks": False,
            "weeding_box": False,
            "strip_bg": False,
            "outline_text": True,
            "fit_curves": True,
            "score_strokes": False,
            "gradient_bands": 4,
        },
    },
    {
        "id": "flat_badge_600x300",
        "title": "Flat PNG Trace",
        "filename": "flat_badge_600x300.png",
        "kind": "raster",
        "description": "Non-square flat-color PNG sticker traced instantaneously on CPU via the classic tracer.",
        "default_options": {
            "width_mm": 120.0,
            "mode": "punch-through",
            "num_colors": None,
            "palette": None,
            "min_sliver_mm": 1.5,
            "offset_mm": 0.0,
            "kerf_mm": 0.0,
            "registration_marks": False,
            "weeding_box": False,
            "strip_bg": False,
            "tracer": "classic",
            "fit_curves": True,
            "score_strokes": False,
            "gradient_bands": 1,
        },
    },
)
_DEMO_BY_ID = {d["id"]: d for d in _DEMO_CATALOG}


@dataclass(frozen=True)
class CutOptions:
    width_mm: float = 80.0
    mode: str = "punch-through"
    num_colors: int | None = None
    min_sliver_mm: float = 1.5
    drop_slivers: bool = False
    drop_sliver_ids: tuple[str, ...] = ()
    registration_marks: bool = False
    weeding_box: bool = False
    strip_bg: bool = False
    palette: str | None = None
    fit_curves: bool = True
    score_strokes: bool = False
    gradient_bands: int = 1
    outline_text: bool = True
    offset_mm: float = 0.0
    kerf_mm: float = 0.0
    mirror_x: bool = False
    rotate_deg: int = 0
    exclude_layer_ids: tuple[str, ...] = ()
    merge_layer_groups: tuple[tuple[str, ...], ...] = ()
    layer_color_overrides: tuple[tuple[str, str], ...] = ()
    layer_order: tuple[str, ...] = ()
    add_backing_layer: bool = False
    backing_offset_mm: float = 2.0
    backing_color_hex: str = "#ffffff"
    copies: int = 1
    copy_gap_mm: float = 4.0
    sheet_width_mm: float | None = None


@dataclass
class _JobEntry:
    job_dir: Path
    ascii_stem: str
    unicode_stem: str
    cut_result: CutPrepResult | None = None
    sanitize_report: SanitizeReport | None = None
    fit_curves: bool = True
    palette: str | None = None
    copies: int = 1
    copy_gap_mm: float = 4.0
    sheet_width_mm: float | None = None
    score_paths_mm: tuple[tuple[tuple[float, float], ...], ...] = ()
    emb_options: dict[str, Any] | None = None
    emb_result: Any = None


class _JobStore:
    """Bounded temporary directory store keyed by opaque hex job IDs."""

    def __init__(self, max_jobs: int = _MAX_JOBS) -> None:
        self._max_jobs = max_jobs
        self._lock = threading.Lock()
        self._root = Path(tempfile.mkdtemp(prefix="cutloom_jobs_"))
        self._jobs: OrderedDict[str, _JobEntry] = OrderedDict()
        atexit.register(self.cleanup)

    def create(self, source_stem: str | None = None) -> tuple[str, Path, str, str]:
        job_id = uuid.uuid4().hex
        fallback = f"cutloom-{job_id[:8]}"
        ascii_stem = _sanitize_download_stem(source_stem, fallback=fallback)
        unicode_stem = _sanitize_unicode_stem(source_stem, fallback=ascii_stem)
        job_dir = self._root / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._jobs[job_id] = _JobEntry(job_dir, ascii_stem, unicode_stem)
            self._jobs.move_to_end(job_id)
            while len(self._jobs) > self._max_jobs:
                old = self._jobs.popitem(last=False)[1]
                shutil.rmtree(old.job_dir, ignore_errors=True)
        return job_id, job_dir, ascii_stem, unicode_stem

    def get_entry(self, job_id: str) -> _JobEntry | None:
        if not _JOB_ID_RE.match(job_id):
            return None
        with self._lock:
            entry = self._jobs.get(job_id)
            if entry is not None:
                self._jobs.move_to_end(job_id)
            return entry

    def get_file(self, job_id: str, filename: str) -> tuple[Path, str, str] | None:
        entry = self.get_entry(job_id)
        if entry is None:
            return None
        candidate = (entry.job_dir / filename).resolve()
        try:
            candidate.relative_to(entry.job_dir.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return candidate, entry.ascii_stem, entry.unicode_stem

    def cleanup(self) -> None:
        with self._lock:
            self._jobs.clear()
        shutil.rmtree(self._root, ignore_errors=True)


def _sanitize_download_stem(raw_name: str | None, *, fallback: str) -> str:
    if not raw_name:
        return fallback
    name = Path(raw_name.replace("\\", "/")).stem
    cleaned = _SAFE_STEM_RE.sub("_", name).strip("._- ")
    return cleaned[:64] if cleaned else fallback


def _sanitize_unicode_stem(raw_name: str | None, *, fallback: str) -> str:
    if not raw_name:
        return fallback
    name = Path(raw_name.replace("\\", "/")).stem
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip("._- ")
    return cleaned[:64] if cleaned else fallback


def _validate_raster_bytes(image_bytes: bytes) -> None:
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, ValueError, OSError) as exc:
        raise HTTPException(
            status_code=400, detail="Invalid or corrupted image file."
        ) from exc


def _looks_like_svg(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped and _SVG_LIKE_RE.search(stripped))


def _check_cuda_available() -> bool:
    if importlib.util.find_spec("torch") is None:
        return False
    try:
        import torch  # type: ignore[import-not-found]

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _classic_tracer_available() -> bool:
    return importlib.util.find_spec("cutloom.inference.classic_trace") is not None


def _centerline_tracer_available() -> bool:
    if not _classic_tracer_available():
        return False
    try:
        from cutloom.inference import classic_trace

        return callable(getattr(classic_trace, "trace_raster_centerline", None))
    except Exception:
        return False


def _embroidery_available() -> bool:
    return (
        importlib.util.find_spec("cutloom.embroidery") is not None
        and importlib.util.find_spec("pyembroidery") is not None
    )


def _missing_gpu_packages() -> list[str]:
    return [pkg for pkg in _GPU_PACKAGES if importlib.util.find_spec(pkg) is None]


def _gpu_unavailable_response(detail: str | None = None) -> JSONResponse:
    missing = _missing_gpu_packages()
    if detail is None:
        if missing:
            detail = (
                f"GPU inference dependencies are missing ({', '.join(missing)}). "
                f"Install optional GPU extras with: {_GPU_INSTALL_CMD}. "
                "Use tracer=classic, centerline, or auto for instant CPU tracing."
            )
        else:
            detail = (
                f"GPU inference is unavailable. Install optional GPU extras with: {_GPU_INSTALL_CMD}."
            )
    return JSONResponse(
        status_code=503,
        content={
            "detail": detail,
            "error": "gpu_deps_missing",
            "missing_packages": missing,
            "install_command": _GPU_INSTALL_CMD,
        },
    )


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off", ""):
        return False
    return default


def _parse_float(
    value: Any,
    default: float,
    *,
    name: str,
    minimum: float = 0.0,
    maximum: float | None = None,
) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid numeric value for '{name}'.") from exc
    if not math.isfinite(parsed):
        raise HTTPException(status_code=400, detail=f"'{name}' must be a finite number.")
    if parsed < minimum:
        raise HTTPException(status_code=400, detail=f"'{name}' must be >= {minimum}.")
    if maximum is not None and parsed > maximum:
        raise HTTPException(status_code=400, detail=f"'{name}' must be <= {maximum}.")
    return parsed


def _parse_optional_int(value: Any, *, name: str, minimum: int = 1, maximum: int = 64) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.lower() in ("null", "none", "auto"):
        return None
    try:
        as_float = float(text)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid integer value for '{name}'.") from exc
    if not math.isfinite(as_float):
        raise HTTPException(status_code=400, detail=f"'{name}' must be a finite integer.")
    parsed = int(as_float)
    if parsed < minimum or parsed > maximum:
        raise HTTPException(
            status_code=400, detail=f"'{name}' must be between {minimum} and {maximum}."
        )
    return parsed


def _parse_mode(value: Any) -> str:
    mode = str(value or "punch-through").strip().lower()
    if mode not in _ALLOWED_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid mode '{mode}'. Expected one of: {', '.join(_ALLOWED_MODES)}.",
        )
    return mode


def _parse_tracer(value: Any) -> str:
    tracer = str(value or "auto").strip().lower()
    if tracer not in _ALLOWED_TRACERS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid tracer '{tracer}'. Expected one of: {', '.join(_ALLOWED_TRACERS)}.",
        )
    return tracer


def _parse_palette(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("", "none", "null", "auto"):
        return None
    try:
        from cutloom.cam.palettes import list_palettes

        available = {
            str(p["id"]).strip().lower() if isinstance(p, dict) else str(p).strip().lower()
            for p in list_palettes()
        }
        if available and text not in available:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown palette '{text}'. Expected one of: {', '.join(sorted(available))}, or none.",
            )
    except HTTPException:
        raise
    except (ImportError, TypeError, ValueError) as exc:
        logger.debug("Skipping palette lookup validation: %s", exc)
    return text


def _parse_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set)):
        return tuple(str(x).strip() for x in value if str(x).strip())
    text = str(value).strip()
    if not text:
        return ()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return tuple(str(x).strip() for x in parsed if str(x).strip())
        except json.JSONDecodeError as exc:
            logger.debug("Falling back to CSV parsing for list option: %s", exc)
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _parse_hex_color(value: Any, default: str, *, name: str) -> str:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower()
    if not _HEX_COLOR_RE.match(text):
        raise HTTPException(
            status_code=400, detail=f"Invalid hex color for '{name}': expected '#rrggbb'."
        )
    return text


def _parse_rotation(value: Any) -> int:
    if value is None or str(value).strip() == "":
        return 0
    parsed = _parse_optional_int(value, name="rotate_deg", minimum=0, maximum=270)
    deg = 0 if parsed is None else parsed
    if deg not in _ALLOWED_ROTATIONS:
        raise HTTPException(
            status_code=400,
            detail="Invalid 'rotate_deg'. Expected one of: 0, 90, 180, 270.",
        )
    return deg


def _parse_merge_groups(value: Any) -> tuple[tuple[str, ...], ...]:
    if value is None or value == "" or value == []:
        return ()
    raw = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid JSON for 'merge_layer_groups'."
            ) from exc
    if not isinstance(raw, (list, tuple)):
        raise HTTPException(
            status_code=400, detail="'merge_layer_groups' must be a list of string lists."
        )
    groups: list[tuple[str, ...]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)):
            raise HTTPException(
                status_code=400, detail="Each entry in 'merge_layer_groups' must be a list of layer IDs."
            )
        cleaned = tuple(str(x).strip() for x in item if str(x).strip())
        if len(cleaned) >= 2:
            groups.append(cleaned)
    return tuple(groups)


def _parse_color_overrides(value: Any) -> tuple[tuple[str, str], ...]:
    if value is None or value == "" or value == {}:
        return ()
    raw = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid JSON for 'layer_color_overrides'."
            ) from exc
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=400, detail="'layer_color_overrides' must be an object mapping layer ID to '#rrggbb'."
        )
    pairs: list[tuple[str, str]] = []
    for k, v in raw.items():
        lid = str(k).strip()
        if not lid:
            continue
        hex_val = _parse_hex_color(v, "", name=f"layer_color_overrides.{lid}")
        pairs.append((lid, hex_val))
    return tuple(pairs)


def _parse_options(data: dict[str, Any]) -> CutOptions:
    grad_bands = _parse_optional_int(
        data.get("gradient_bands"), name="gradient_bands", minimum=1, maximum=16
    )
    copies_val = _parse_optional_int(data.get("copies"), name="copies", minimum=1, maximum=100)
    sheet_w_raw = data.get("sheet_width_mm")
    sheet_width_mm: float | None = None
    if sheet_w_raw is not None and str(sheet_w_raw).strip().lower() not in ("", "null", "none"):
        sheet_width_mm = _parse_float(
            sheet_w_raw, 10.0, name="sheet_width_mm", minimum=10.0, maximum=2000.0
        )
    return CutOptions(
        width_mm=_parse_float(data.get("width_mm"), 80.0, name="width_mm", minimum=1.0),
        mode=_parse_mode(data.get("mode")),
        num_colors=_parse_optional_int(data.get("num_colors"), name="num_colors", minimum=1, maximum=32),
        min_sliver_mm=_parse_float(
            data.get("min_sliver_mm"), 1.5, name="min_sliver_mm", minimum=0.0
        ),
        drop_slivers=_parse_bool(data.get("drop_slivers"), False),
        drop_sliver_ids=_parse_str_tuple(data.get("drop_sliver_ids")),
        registration_marks=_parse_bool(data.get("registration_marks"), False),
        weeding_box=_parse_bool(data.get("weeding_box"), False),
        strip_bg=_parse_bool(data.get("strip_bg"), False),
        palette=_parse_palette(data.get("palette")),
        fit_curves=_parse_bool(data.get("fit_curves"), True),
        score_strokes=_parse_bool(data.get("score_strokes"), False),
        gradient_bands=grad_bands if grad_bands is not None else 1,
        outline_text=_parse_bool(data.get("outline_text"), True),
        offset_mm=_parse_float(
            data.get("offset_mm"), 0.0, name="offset_mm", minimum=0.0, maximum=50.0
        ),
        kerf_mm=_parse_float(
            data.get("kerf_mm"), 0.0, name="kerf_mm", minimum=0.0, maximum=10.0
        ),
        mirror_x=_parse_bool(data.get("mirror_x"), False),
        rotate_deg=_parse_rotation(data.get("rotate_deg")),
        exclude_layer_ids=_parse_str_tuple(data.get("exclude_layer_ids")),
        merge_layer_groups=_parse_merge_groups(data.get("merge_layer_groups")),
        layer_color_overrides=_parse_color_overrides(data.get("layer_color_overrides")),
        layer_order=_parse_str_tuple(data.get("layer_order")),
        add_backing_layer=_parse_bool(data.get("add_backing_layer"), False),
        backing_offset_mm=_parse_float(
            data.get("backing_offset_mm"), 2.0, name="backing_offset_mm", minimum=0.0, maximum=30.0
        ),
        backing_color_hex=_parse_hex_color(
            data.get("backing_color_hex"), "#ffffff", name="backing_color_hex"
        ),
        copies=copies_val if copies_val is not None else 1,
        copy_gap_mm=_parse_float(
            data.get("copy_gap_mm"), 4.0, name="copy_gap_mm", minimum=0.0, maximum=50.0
        ),
        sheet_width_mm=sheet_width_mm,
    )


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _fmt_coord(value: float) -> str:
    v = 0.0 if abs(value) < 1e-9 else value
    return f"{v:.3f}"


def _ring_to_path_d(coords: Any) -> str:
    pts = list(coords)
    if len(pts) < 3:
        return ""
    head = f"M {_fmt_coord(pts[0][0])} {_fmt_coord(pts[0][1])}"
    tail = " ".join(f"L {_fmt_coord(x)} {_fmt_coord(y)}" for x, y in pts[1:])
    return f"{head} {tail} Z"


def _iter_polygons(geom: Any) -> list[Any]:
    if geom is None or getattr(geom, "is_empty", True):
        return []
    geom_type = getattr(geom, "geom_type", "")
    if geom_type == "Polygon":
        return [geom]
    if hasattr(geom, "geoms"):
        polys: list[Any] = []
        for sub in geom.geoms:
            polys.extend(_iter_polygons(sub))
        return polys
    return []


def _count_text_elements(svg_text: str) -> int:
    try:
        parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
        root = etree.fromstring(svg_text.encode("utf-8", errors="replace"), parser=parser)
        if root is None:
            return 0
        return sum(
            1
            for elem in root.iter()
            if isinstance(elem.tag, str) and elem.tag.rsplit("}", 1)[-1].lower() == "text"
        )
    except Exception:
        return len(re.findall(r"<\s*(?:[A-Za-z0-9_-]+:)?text\b", svg_text, flags=re.IGNORECASE))


def _sliver_to_dict(sliver: SliverWarning) -> dict[str, Any]:
    data = asdict(sliver)
    if not data.get("id"):
        data["id"] = f"{sliver.layer_id}:{sliver.polygon_index}"
    if not data.get("center_mm"):
        minx, miny, maxx, maxy = sliver.bbox_mm
        data["center_mm"] = [round((minx + maxx) / 2.0, 4), round((miny + maxy) / 2.0, 4)]
    return data


def _layer_to_svg(
    layer: CutLayer,
    width_mm: float,
    height_mm: float,
    layer_slivers: list[SliverWarning],
) -> str:
    w = max(width_mm, 1e-3)
    h = max(height_mm, 1e-3)
    paths: list[str] = []
    for geom in layer.polygons:
        for poly in _iter_polygons(geom):
            parts = [_ring_to_path_d(poly.exterior.coords)]
            for interior in poly.interiors:
                ring_d = _ring_to_path_d(interior.coords)
                if ring_d:
                    parts.append(ring_d)
            d = " ".join(p for p in parts if p)
            if d:
                paths.append(
                    f'    <path d="{d}" fill="{_xml_escape(layer.color_hex)}" '
                    f'fill-rule="evenodd" stroke="none" />'
                )

    sliver_rects: list[str] = []
    stroke_w = max(w, h) * 0.008
    pad = stroke_w * 0.8
    for s in layer_slivers:
        minx, miny, maxx, maxy = s.bbox_mm
        rw = max((maxx - minx) + pad * 2, stroke_w * 2)
        rh = max((maxy - miny) + pad * 2, stroke_w * 2)
        sliver_rects.append(
            f'    <rect x="{_fmt_coord(minx - pad)}" y="{_fmt_coord(miny - pad)}" '
            f'width="{_fmt_coord(rw)}" height="{_fmt_coord(rh)}" fill="none" stroke="#ef4444" '
            f'stroke-width="{_fmt_coord(stroke_w)}" '
            f'stroke-dasharray="{_fmt_coord(stroke_w * 2)} {_fmt_coord(stroke_w)}" />'
        )

    sliver_group = (
        '\n  <g id="sliver-highlights">\n' + "\n".join(sliver_rects) + "\n  </g>"
        if sliver_rects
        else ""
    )
    body = "\n".join(paths)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_fmt_coord(w)}mm" height="{_fmt_coord(h)}mm" '
        f'viewBox="0 0 {_fmt_coord(w)} {_fmt_coord(h)}">\n'
        f'  <g id="{_xml_escape(layer.id)}">\n{body}\n  </g>{sliver_group}\n'
        f"</svg>"
    )


def _serialize_layers(
    result: CutPrepResult,
    palette_matches: dict[str, Any] | list[Any] | None = None,
    report_layers: list[Any] | None = None,
) -> list[dict[str, Any]]:
    slivers_by_layer: dict[str, list[SliverWarning]] = {}
    for sliver in result.slivers:
        slivers_by_layer.setdefault(sliver.layer_id, []).append(sliver)

    swatch_by_layer: dict[str, str] = {}
    if isinstance(palette_matches, dict):
        for k, v in palette_matches.items():
            swatch_by_layer[str(k)] = (
                str(v.get("name") or v.get("swatch_name") or "") if isinstance(v, dict) else str(v)
            )
    elif isinstance(palette_matches, list):
        for item in palette_matches:
            if isinstance(item, dict):
                key = str(item.get("layer_id") or item.get("id") or "")
                swatch = str(item.get("name") or item.get("swatch_name") or "")
                if key and swatch:
                    swatch_by_layer[key] = swatch

    exp_nodes_by_layer: dict[str, int] = {}
    raw_nodes_by_layer: dict[str, int] = {}
    if isinstance(report_layers, list):
        for item in report_layers:
            if isinstance(item, dict) and item.get("id"):
                lid = str(item["id"])
                if item.get("exported_node_count") is not None:
                    exp_nodes_by_layer[lid] = int(item["exported_node_count"])
                if item.get("raw_node_count") is not None:
                    raw_nodes_by_layer[lid] = int(item["raw_node_count"])

    payload: list[dict[str, Any]] = []
    for layer in result.layers:
        layer_slivers = slivers_by_layer.get(layer.id, [])
        swatch_name = swatch_by_layer.get(layer.id) or getattr(layer, "swatch_name", None)
        layer_raw_nodes = raw_nodes_by_layer.get(layer.id, int(layer.node_count))
        layer_exp_nodes = exp_nodes_by_layer.get(
            layer.id,
            int(getattr(layer, "exported_node_count", layer.node_count) or layer.node_count),
        )
        raw_bbox = getattr(layer, "bbox_mm", None)
        if raw_bbox is None and layer.polygons:
            minx = min(p.bounds[0] for p in layer.polygons)
            miny = min(p.bounds[1] for p in layer.polygons)
            maxx = max(p.bounds[2] for p in layer.polygons)
            maxy = max(p.bounds[3] for p in layer.polygons)
            bbox_out: list[float] | None = [
                round(float(minx), 4),
                round(float(miny), 4),
                round(float(maxx), 4),
                round(float(maxy), 4),
            ]
        elif raw_bbox is not None:
            bbox_out = [round(float(v), 4) for v in raw_bbox]
        else:
            bbox_out = None
        payload.append(
            {
                "id": layer.id,
                "name": layer.name,
                "color_hex": layer.color_hex,
                "swatch_name": swatch_name,
                "area_mm2": round(float(layer.area_mm2), 4),
                "node_count": int(layer.node_count),
                "raw_node_count": layer_raw_nodes,
                "exported_node_count": layer_exp_nodes,
                "polygon_count": len(layer.polygons),
                "bbox_mm": bbox_out,
                "is_backing": bool(getattr(layer, "is_backing", False)),
                "sliver_count": len(layer_slivers),
                "slivers": [_sliver_to_dict(s) for s in layer_slivers],
                "svg": _layer_to_svg(layer, result.width_mm, result.height_mm, layer_slivers),
            }
        )
    return payload


def _encode_data_url(raw: bytes, media_type: str) -> str:
    return f"data:{media_type};base64," + base64.b64encode(raw).decode("ascii")


def _build_diff_payload(reference_bytes: bytes | None, svg_text: str) -> dict[str, Any] | None:
    if not reference_bytes:
        return None
    diff_result = compare_raster_to_svg(reference_bytes, svg_text)
    return {
        "ssim": round(float(diff_result.ssim), 6),
        "mse": round(float(diff_result.mse), 6),
        "heatmap_data_url": _encode_data_url(diff_result.heatmap_png, "image/png"),
        "rendered_data_url": _encode_data_url(diff_result.rendered_png, "image/png"),
    }


def _to_json_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    if isinstance(obj, dict):
        return obj
    return dict(obj)


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    params = inspect.signature(fn).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


def _call_sanitize_svg(raw_svg: str, options: CutOptions) -> tuple[str, SanitizeReport]:
    return _call_with_supported_kwargs(
        sanitize_svg,
        raw_svg,
        strip_bg=options.strip_bg,
        outline_text=options.outline_text,
    )


def _call_prepare_cut(
    svg_text: str, options: CutOptions, *, already_sanitized: bool = True
) -> CutPrepResult:
    kwargs: dict[str, Any] = {
        "width_mm": options.width_mm,
        "mode": options.mode,
        "num_colors": options.num_colors,
        "min_sliver_mm": options.min_sliver_mm,
        "drop_slivers": options.drop_slivers,
        "drop_sliver_ids": list(options.drop_sliver_ids) if options.drop_sliver_ids else None,
        "registration_marks": options.registration_marks,
        "weeding_box": options.weeding_box,
        "strip_bg": options.strip_bg,
        "already_sanitized": already_sanitized,
        "palette": options.palette,
        "fit_curves": options.fit_curves,
        "score_strokes": options.score_strokes,
        "gradient_bands": options.gradient_bands,
        "outline_text": options.outline_text,
        "offset_mm": options.offset_mm,
        "kerf_mm": options.kerf_mm,
        "mirror_x": options.mirror_x,
        "rotate_deg": options.rotate_deg,
        "exclude_layer_ids": list(options.exclude_layer_ids) if options.exclude_layer_ids else None,
        "merge_layer_groups": [list(g) for g in options.merge_layer_groups] if options.merge_layer_groups else None,
        "layer_color_overrides": dict(options.layer_color_overrides) if options.layer_color_overrides else None,
        "layer_order": list(options.layer_order) if options.layer_order else None,
        "add_backing_layer": options.add_backing_layer,
        "backing_offset_mm": options.backing_offset_mm,
        "backing_color_hex": options.backing_color_hex,
    }
    return _call_with_supported_kwargs(prepare_cut, svg_text, **kwargs)


def _extract_score_paths_mm(cut_result: CutPrepResult) -> tuple[tuple[tuple[float, float], ...], ...]:
    direct = getattr(cut_result, "score_paths_mm", None)
    if direct:
        return tuple(
            tuple((float(x), float(y)) for x, y in path)
            for path in direct
            if len(path) >= 2
        )
    score_objs = getattr(cut_result, "score_paths", ()) or ()
    extracted: list[tuple[tuple[float, float], ...]] = []
    for sp in score_objs:
        pts = getattr(sp, "points", None) or getattr(sp, "coords", None)
        if not pts and hasattr(sp, "linestring"):
            pts = list(sp.linestring.coords)
        if pts and len(pts) >= 2:
            extracted.append(tuple((float(p[0]), float(p[1])) for p in pts))
    return tuple(extracted)


def _compute_sheet_layout(
    width_mm: float,
    height_mm: float,
    *,
    copies: int,
    gap_mm: float,
    sheet_width_mm: float | None,
) -> tuple[int, int, float, float]:
    if copies <= 1:
        return 1, 1, round(width_mm, 4), round(height_mm, 4)
    if sheet_width_mm is not None and sheet_width_mm > 0:
        cols = max(1, int((sheet_width_mm + gap_mm) // max(width_mm + gap_mm, 1e-3)))
        cols = min(cols, copies)
    else:
        cols = max(1, math.ceil(math.sqrt(copies)))
    rows = math.ceil(copies / cols)
    total_w = cols * width_mm + max(0, cols - 1) * gap_mm
    total_h = rows * height_mm + max(0, rows - 1) * gap_mm
    return cols, rows, round(total_w, 4), round(total_h, 4)


def _apply_tiling(
    cut_result: CutPrepResult,
    *,
    copies: int,
    gap_mm: float,
    sheet_width_mm: float | None,
) -> CutPrepResult:
    if copies <= 1:
        return cut_result
    tile_fn = getattr(exporters_mod, "tile_cut_result", None)
    if callable(tile_fn):
        return _call_with_supported_kwargs(
            tile_fn,
            cut_result,
            copies=copies,
            gap_mm=gap_mm,
            sheet_width_mm=sheet_width_mm,
        )
    return cut_result


def _generate_embroidery_for_entry(
    entry: _JobEntry,
    *,
    job_id: str,
    row_spacing_mm: float = _EMB_DEFAULTS["row_spacing_mm"],
    stitch_length_mm: float = _EMB_DEFAULTS["stitch_length_mm"],
    fill_angle_deg: float = _EMB_DEFAULTS["fill_angle_deg"],
    trim_jump_mm: float = _EMB_DEFAULTS["trim_jump_mm"],
    include_perimeter: bool = _EMB_DEFAULTS["include_perimeter"],
    underlay: bool = _EMB_DEFAULTS["underlay"],
    pull_comp_mm: float = _EMB_DEFAULTS["pull_comp_mm"],
    lock_stitches: bool = _EMB_DEFAULTS["lock_stitches"],
    score_stitch_type: str = _EMB_DEFAULTS["score_stitch_type"],
    stitch_mode: str = _EMB_DEFAULTS["stitch_mode"],
    satin_max_width_mm: float = _EMB_DEFAULTS["satin_max_width_mm"],
    satin_split_mm: float = _EMB_DEFAULTS["satin_split_mm"],
    palette: str | None = None,
    fabric_preset: str | None = None,
    layer_stitch_modes: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not _embroidery_available():
        raise HTTPException(
            status_code=503,
            detail="Embroidery module (pyembroidery) is not installed.",
        )
    if entry.cut_result is None:
        raise HTTPException(status_code=404, detail="Job geometry not found or expired.")
    score_paths = entry.score_paths_mm or _extract_score_paths_mm(entry.cut_result)
    if not entry.cut_result.layers and not score_paths:
        raise HTTPException(
            status_code=422, detail="No filled cut layers or score paths to embroider."
        )

    from cutloom.embroidery import (
        embroidery_preview_dict,
        layers_to_embroidery,
        write_embroidery_files,
    )

    eff_palette: str | None = None
    if palette and palette.lower() in ("dmc", "madeira"):
        eff_palette = palette.lower()

    norm_layer_modes = dict(layer_stitch_modes) if layer_stitch_modes else {}
    entry.emb_options = {
        "row_spacing_mm": row_spacing_mm,
        "stitch_length_mm": stitch_length_mm,
        "fill_angle_deg": fill_angle_deg,
        "trim_jump_mm": trim_jump_mm,
        "include_perimeter": include_perimeter,
        "underlay": underlay,
        "pull_comp_mm": pull_comp_mm,
        "lock_stitches": lock_stitches,
        "score_stitch_type": score_stitch_type,
        "stitch_mode": stitch_mode,
        "satin_max_width_mm": satin_max_width_mm,
        "satin_split_mm": satin_split_mm,
        "palette": eff_palette or "none",
        "fabric_preset": fabric_preset,
        "layer_stitch_modes": norm_layer_modes,
    }

    try:
        emb_result = _call_with_supported_kwargs(
            layers_to_embroidery,
            entry.cut_result.layers,
            width_mm=entry.cut_result.width_mm,
            height_mm=entry.cut_result.height_mm,
            row_spacing_mm=row_spacing_mm,
            stitch_length_mm=stitch_length_mm,
            fill_angle_deg=fill_angle_deg,
            trim_jump_mm=trim_jump_mm,
            include_perimeter=include_perimeter,
            underlay=underlay,
            pull_comp_mm=pull_comp_mm,
            lock_stitches=lock_stitches,
            score_paths=score_paths,
            score_stitch_type=score_stitch_type,
            stitch_mode=stitch_mode,
            satin_max_width_mm=satin_max_width_mm,
            satin_split_mm=satin_split_mm,
            thread_palette=eff_palette,
            layer_stitch_modes=norm_layer_modes or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    write_embroidery_files(
        emb_result,
        pes_path=entry.job_dir / "embroidery.pes",
        dst_path=entry.job_dir / "embroidery.dst",
        extra_paths={
            fmt: entry.job_dir / f"embroidery.{fmt}"
            for fmt in _EMB_DOWNLOAD_KINDS
            if fmt not in ("pes", "dst")
        },
    )
    entry.emb_result = emb_result
    preview = embroidery_preview_dict(emb_result)
    preview["palette"] = eff_palette or "none"
    preview["options"] = dict(entry.emb_options)
    preview["downloads"] = {
        **{fmt: f"/api/download/{job_id}/{fmt}" for fmt in _EMB_DOWNLOAD_KINDS},
        "zip": f"/api/download/{job_id}/zip",
    }
    return preview


def _build_zip_bytes(
    entry: _JobEntry,
    *,
    copies: int | None = None,
    gap_mm: float | None = None,
    sheet_width_mm: float | None = None,
) -> bytes:
    eff_copies = entry.copies if copies is None else copies
    eff_gap = entry.copy_gap_mm if gap_mm is None else gap_mm
    eff_sheet_w = entry.sheet_width_mm if sheet_width_mm is None else sheet_width_mm
    zip_fn = getattr(exporters_mod, "export_layer_pack_zip", None)
    if callable(zip_fn) and entry.cut_result is not None:
        tiled = _apply_tiling(
            entry.cut_result,
            copies=eff_copies,
            gap_mm=eff_gap,
            sheet_width_mm=eff_sheet_w,
        )
        return _call_with_supported_kwargs(
            zip_fn,
            tiled,
            sanitize_report=entry.sanitize_report,
            stem=entry.ascii_stem,
            fit_curves=entry.fit_curves,
            emb_result=entry.emb_result,
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, arcname in (
            ("cricut.svg", f"{entry.ascii_stem}_cut.svg"),
            ("output.dxf", f"{entry.ascii_stem}_cut.dxf"),
            ("report.json", "preflight_report.json"),
            *((f"embroidery.{fmt}", f"{entry.ascii_stem}.{fmt}") for fmt in _EMB_DOWNLOAD_KINDS),
        ):
            p = entry.job_dir / fname
            if p.is_file():
                zf.write(p, arcname=arcname)
    return buf.getvalue()


def _run_cut_pipeline(
    raw_svg: str,
    options: CutOptions,
    store: _JobStore,
    *,
    source_name: str | None = None,
    reference_bytes: bytes | None = None,
    generation_meta: dict[str, Any] | None = None,
    tracer_used: str | None = None,
    tracer_note: str | None = None,
    source_data_url: str | None = None,
    source_kind: str | None = None,
    sanitize_report_override: SanitizeReport | None = None,
    already_sanitized_input: bool = False,
) -> dict[str, Any]:
    if already_sanitized_input and sanitize_report_override is not None:
        sanitized_svg = raw_svg
        sanitize_rep: SanitizeReport | None = sanitize_report_override
        pre_sanitized = True
    elif options.score_strokes:
        sanitized_svg = raw_svg
        sanitize_rep = None
        pre_sanitized = False
    else:
        sanitized_svg, sanitize_rep = _call_sanitize_svg(raw_svg, options)
        pre_sanitized = True

    cut_result: CutPrepResult = _call_prepare_cut(
        sanitized_svg, options, already_sanitized=pre_sanitized
    )
    attached_san = getattr(cut_result, "sanitize_report", None)
    if attached_san is not None and (
        sanitize_rep is None
        or int(getattr(attached_san, "text_elements_outlined", 0) or 0)
        > int(getattr(sanitize_rep, "text_elements_outlined", 0) or 0)
        or int(getattr(attached_san, "clip_paths_applied", 0) or 0)
        > int(getattr(sanitize_rep, "clip_paths_applied", 0) or 0)
    ):
        sanitize_rep = attached_san

    cricut_svg = _call_with_supported_kwargs(
        export_cricut_svg, cut_result, fit_curves=options.fit_curves
    )

    job_id, job_dir, safe_stem, _unicode_stem = store.create(source_stem=source_name)
    entry = store.get_entry(job_id)
    score_paths_mm = _extract_score_paths_mm(cut_result)
    if entry is not None:
        entry.cut_result = cut_result
        entry.sanitize_report = sanitize_rep
        entry.fit_curves = options.fit_curves
        entry.palette = options.palette
        entry.copies = options.copies
        entry.copy_gap_mm = options.copy_gap_mm
        entry.sheet_width_mm = options.sheet_width_mm
        entry.score_paths_mm = score_paths_mm

    tiled_result = _apply_tiling(
        cut_result,
        copies=options.copies,
        gap_mm=options.copy_gap_mm,
        sheet_width_mm=options.sheet_width_mm,
    )
    sheet_cols, sheet_rows, sheet_w, sheet_h = _compute_sheet_layout(
        float(cut_result.width_mm),
        float(cut_result.height_mm),
        copies=options.copies,
        gap_mm=options.copy_gap_mm,
        sheet_width_mm=options.sheet_width_mm,
    )

    dxf_path = job_dir / "output.dxf"
    (job_dir / "cricut.svg").write_text(
        _call_with_supported_kwargs(
            export_cricut_svg, tiled_result, fit_curves=options.fit_curves
        ),
        encoding="utf-8",
    )
    _call_with_supported_kwargs(
        export_lightburn_dxf, tiled_result, dxf_path, fit_curves=options.fit_curves
    )

    report = _call_with_supported_kwargs(
        preflight_report,
        cut_result,
        sanitize_rep,
        fit_curves=options.fit_curves,
    )
    validation: dict[str, Any] | None = None
    validate_fn = getattr(exporters_mod, "validate_exports", None)
    if callable(validate_fn):
        try:
            validation = validate_fn(cricut_svg, dxf_path)
            report.setdefault("validation", validation)
        except Exception as exc:
            logger.warning("Export validation failed: %s", exc)
            validation = {"valid": False, "errors": [str(exc)]}

    text_outlined = int(getattr(sanitize_rep, "text_elements_outlined", 0) or 0)
    clip_applied = int(getattr(sanitize_rep, "clip_paths_applied", 0) or 0)
    filters_removed = int(getattr(sanitize_rep, "filters_removed", 0) or 0)
    patterns_flattened = int(getattr(sanitize_rep, "patterns_flattened", 0) or 0)
    embedded_images = int(getattr(sanitize_rep, "embedded_images_found", 0) or 0)

    text_skipped = max(
        int(getattr(cut_result, "text_elements_skipped", 0) or 0),
        int(report.get("text_elements_skipped", 0) or 0),
    )
    if text_outlined == 0 and text_skipped == 0:
        text_skipped = _count_text_elements(sanitized_svg)
    if text_skipped > 0:
        report.setdefault("text_elements_skipped", text_skipped)

    raw_warnings: list[str] = []
    for src in (getattr(sanitize_rep, "warnings", ()), report.get("warnings", ())):
        if isinstance(src, (list, tuple)):
            for w in src:
                text = str(w).strip()
                if text and text not in raw_warnings:
                    raw_warnings.append(text)

    (job_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    diff_payload: dict[str, Any] | None = None
    diff_error: str | None = None
    if reference_bytes:
        try:
            diff_payload = _build_diff_payload(reference_bytes, sanitized_svg)
        except Exception as exc:
            logger.warning("Failed to compute pixel-diff heatmap: %s", exc)
            diff_error = str(exc)

    score_paths_raw = getattr(cut_result, "score_paths", ()) or ()
    score_path_count = int(report.get("score_path_count", len(score_paths_raw)) or 0)
    raw_node_count = int(report.get("raw_node_count", cut_result.node_count) or cut_result.node_count)
    exported_node_count = int(
        report.get("exported_node_count", cut_result.node_count) or cut_result.node_count
    )
    palette_name = report.get("palette_name") or options.palette
    palette_matches = report.get("palette_matches")

    response: dict[str, Any] = {
        "job_id": job_id,
        "download_stem": safe_stem,
        "sanitized_svg": sanitized_svg,
        "cricut_svg": cricut_svg,
        "sanitize_report": _to_json_dict(sanitize_rep),
        "report": report,
        "validation": validation,
        "layers": _serialize_layers(
            cut_result,
            palette_matches=palette_matches,
            report_layers=report.get("layers") if isinstance(report.get("layers"), list) else None,
        ),
        "width_mm": round(float(cut_result.width_mm), 4),
        "height_mm": round(float(cut_result.height_mm), 4),
        "mode": cut_result.mode,
        "overlap_area_mm2": round(float(cut_result.overlap_area_mm2), 6),
        "node_count": int(cut_result.node_count),
        "raw_node_count": raw_node_count,
        "exported_node_count": exported_node_count,
        "score_path_count": score_path_count,
        "palette": palette_name,
        "palette_matches": palette_matches,
        "sliver_count": len(cut_result.slivers),
        "slivers": [_sliver_to_dict(s) for s in cut_result.slivers],
        "text_elements_skipped": text_skipped,
        "text_elements_outlined": text_outlined,
        "clip_paths_applied": clip_applied,
        "filters_removed": filters_removed,
        "patterns_flattened": patterns_flattened,
        "embedded_images_found": embedded_images,
        "warnings": raw_warnings,
        "registration_marks": bool(cut_result.registration_marks),
        "weeding_box": bool(cut_result.weeding_box),
        "offset_mm": options.offset_mm,
        "kerf_mm": options.kerf_mm,
        "mirror_x": bool(getattr(cut_result, "mirror_x", options.mirror_x)),
        "rotate_deg": int(getattr(cut_result, "rotate_deg", options.rotate_deg)),
        "backing_layer_id": getattr(cut_result, "backing_layer_id", None),
        "copies": options.copies,
        "copy_gap_mm": options.copy_gap_mm,
        "sheet_cols": sheet_cols,
        "sheet_rows": sheet_rows,
        "sheet_width_mm": sheet_w,
        "sheet_height_mm": sheet_h,
        "downloads": {
            "svg": f"/api/download/{job_id}/svg",
            "dxf": f"/api/download/{job_id}/dxf",
            "report": f"/api/download/{job_id}/report",
            "zip": f"/api/download/{job_id}/zip",
            **{fmt: f"/api/download/{job_id}/{fmt}" for fmt in _EMB_DOWNLOAD_KINDS},
        },
        "diff": diff_payload,
        "diff_error": diff_error,
    }
    if generation_meta is not None:
        response["generation"] = generation_meta
    if tracer_used is not None:
        response["tracer"] = tracer_used
    if tracer_note is not None:
        response["tracer_note"] = tracer_note
    if source_data_url is not None:
        response["source_data_url"] = source_data_url
    if source_kind is not None:
        response["source_kind"] = source_kind
    if source_name is not None:
        response["source_filename"] = source_name
    return response


def _decode_b64_bytes(b64_value: str | None) -> bytes | None:
    if not b64_value:
        return None
    raw = b64_value.strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 reference image.") from exc


async def _read_upload_limited(upload: Any) -> bytes:
    data = await upload.read(_MAX_UPLOAD_BYTES + 1)
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
        )
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    return data


def _fallback_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CutLoom</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f8f8f9;
      --surface: #ffffff;
      --surface-subtle: #f1f1f3;
      --border: rgba(15, 15, 20, 0.08);
      --border-strong: rgba(15, 15, 20, 0.16);
      --ink: #111113;
      --ink-2: #52525b;
      --accent: #d94e2a;
      --shadow-sm: 0 1px 2px rgba(15, 15, 20, 0.05);
    }
    @media (prefers-color-scheme: dark) {
      :root {
        color-scheme: dark;
        --bg: #0c0c0d;
        --surface: #131315;
        --surface-subtle: #1f1f23;
        --border: rgba(255, 255, 255, 0.08);
        --border-strong: rgba(255, 255, 255, 0.15);
        --ink: #f4f4f6;
        --ink-2: #a1a1aa;
        --accent: #f06a43;
        --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.35), 0 1px 0 rgba(255, 255, 255, 0.04) inset;
      }
    }
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: var(--bg);
      color: var(--ink);
      font: 13.5px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    }
    main {
      max-width: 520px;
      padding: 28px;
      border: 1px solid var(--border-strong);
      border-radius: 10px;
      background: var(--surface);
      box-shadow: var(--shadow-sm);
    }
    h1 { margin: 0 0 8px; font-size: 1.25rem; letter-spacing: -0.02em; }
    p { margin: 8px 0; color: var(--ink-2); }
    code {
      display: inline-block;
      padding: 1px 6px;
      background: var(--surface-subtle);
      border: 1px solid var(--border);
      border-radius: 6px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      color: var(--ink);
    }
    a { color: var(--accent); text-decoration: none; font-weight: 600; }
    a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <main>
    <h1>CutLoom API online</h1>
    <p>The frontend bundle (<code>web/dist</code>) has not been built yet.</p>
    <p>Build it with: <code>cd web && npm install && npm run build</code></p>
    <p>API health check: <a href="/api/health">/api/health</a></p>
  </main>
</body>
</html>
"""


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _generation_meta_from_result(gen: Any) -> dict[str, Any]:
    return {
        "attempts": int(getattr(gen, "attempts", 1)),
        "best_ssim": round(float(getattr(gen, "best_ssim", 0.0)), 6),
        "temperatures_tried": [float(t) for t in getattr(gen, "temperatures_tried", [])],
        "loop_aborted": bool(getattr(gen, "loop_aborted", False)),
    }


def _normalize_progress_event(*args: Any, **kwargs: Any) -> dict[str, Any]:
    if kwargs:
        return dict(kwargs)
    if len(args) == 1 and isinstance(args[0], dict):
        return dict(args[0])
    if len(args) == 1:
        return {"stage": "inference", "message": str(args[0])}
    if len(args) >= 2:
        return {"stage": str(args[0]), "message": str(args[1])}
    return {"stage": "inference", "message": "Working"}


def _collect_raw_options(mapping: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in _CUT_OPTION_KEYS:
        if hasattr(mapping, "getlist") and k in ("drop_sliver_ids", "exclude_layer_ids", "layer_order"):
            items = mapping.getlist(k)
            if len(items) > 1:
                out[k] = items
                continue
        out[k] = mapping.get(k)
    return out


def _demo_thumbnail_data_url(demo_file: Path, kind: str) -> str | None:
    cache_key = str(demo_file.resolve())
    cached = _THUMBNAIL_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        if kind == "svg":
            url = _encode_data_url(demo_file.read_bytes(), "image/svg+xml")
        else:
            with Image.open(io.BytesIO(demo_file.read_bytes())) as img:
                img.thumbnail((160, 120), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.convert("RGBA" if "A" in img.mode else "RGB").save(buf, format="PNG")
                url = _encode_data_url(buf.getvalue(), "image/png")
        _THUMBNAIL_CACHE[cache_key] = url
        return url
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        logger.debug("Could not build thumbnail for %s: %s", demo_file.name, exc)
        return None


def _choose_tracer(requested: str) -> tuple[str, str | None]:
    if requested in ("classic", "centerline", "neural"):
        return requested, None
    if not _missing_gpu_packages() and _check_cuda_available():
        return "neural", None
    if _classic_tracer_available():
        return "classic", "Auto selected classic CPU tracer (CUDA unavailable)."
    return "neural", None


def _run_cpu_trace(
    kind: str, img_path: Path, options: CutOptions
) -> tuple[Any, float]:
    from cutloom.inference import classic_trace

    if kind == "centerline":
        fn = classic_trace.trace_raster_centerline
        kwargs: dict[str, Any] = {"width_mm": options.width_mm}
    else:
        fn = classic_trace.trace_raster_classic
        kwargs = {"num_colors": options.num_colors}
    t0 = time.perf_counter()
    gen = _call_with_supported_kwargs(fn, img_path, **kwargs)
    return gen, (time.perf_counter() - t0) * 1000.0


def _content_disposition_headers(ascii_name: str, unicode_name: str) -> dict[str, str] | None:
    if unicode_name == ascii_name:
        return None
    encoded = urllib.parse.quote(unicode_name, safe="")
    return {
        "Content-Disposition": (
            f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'
        )
    }


def create_app(
    web_dist_dir: Path | None = None,
    demo_dir: Path | None = None,
) -> FastAPI:
    """Create and configure the CutLoom FastAPI application."""
    dist_dir = (web_dist_dir or _DEFAULT_WEB_DIST).resolve()
    demos_path = (demo_dir or _DEFAULT_DEMO_DIR).resolve()
    store = _JobStore()
    application = FastAPI(title="CutLoom API", version=__version__)
    application.state.job_store = store

    @application.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "cuda_available": _check_cuda_available(),
            "classic_tracer": _classic_tracer_available(),
            "centerline_tracer": _centerline_tracer_available(),
            "embroidery": _embroidery_available(),
            "embroidery_formats": list(_EMB_DOWNLOAD_KINDS),
        }

    @application.get("/api/palettes")
    def get_palettes() -> dict[str, Any]:
        from cutloom.cam.palettes import list_palettes

        palettes_map = {
            p["id"]: {
                "label": p["name"],
                "swatches": p["swatches"],
            }
            for p in list_palettes()
        }
        fabric_presets: dict[str, dict[str, Any]] = {}
        try:
            from cutloom.embroidery import list_fabric_presets

            fabric_presets = list_fabric_presets()
        except ImportError:
            fabric_presets = {}
        return {"palettes": palettes_map, "fabric_presets": fabric_presets}

    @application.get("/api/demos")
    def list_demos() -> list[dict[str, Any]]:
        if not demos_path.is_dir():
            return []
        result: list[dict[str, Any]] = []
        for entry in _DEMO_CATALOG:
            demo_file = demos_path / entry["filename"]
            if demo_file.is_file():
                item = dict(entry)
                thumb = _demo_thumbnail_data_url(demo_file, entry["kind"])
                if thumb is not None:
                    item["thumbnail_data_url"] = thumb
                result.append(item)
        return result

    @application.post("/api/demos/{demo_id}")
    async def run_demo(demo_id: str, request: Request) -> JSONResponse:
        entry = _DEMO_BY_ID.get(demo_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Unknown demo '{demo_id}'.")
        demo_file = (demos_path / entry["filename"]).resolve()
        try:
            demo_file.relative_to(demos_path)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Invalid demo path.") from exc
        if not demo_file.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Demo asset '{entry['filename']}' not found. Run demo/generate_demos.py.",
            )

        override: dict[str, Any] = {}
        try:
            body = await request.json()
            if isinstance(body, dict):
                override = body
        except Exception:
            override = {}

        merged = {**entry.get("default_options", {}), **override}
        options = _parse_options(merged)

        if entry["kind"] == "svg":
            raw_svg = demo_file.read_text(encoding="utf-8")
            src_url = _encode_data_url(raw_svg.encode("utf-8"), "image/svg+xml")
            payload = _run_cut_pipeline(
                raw_svg,
                options,
                store,
                source_name=entry["filename"],
                source_data_url=src_url,
                source_kind="svg",
            )
            return JSONResponse(content=payload)

        requested_tracer = _parse_tracer(merged.get("tracer"))
        effective_tracer, tracer_note = _choose_tracer(requested_tracer)
        if effective_tracer == "neural" and _missing_gpu_packages():
            return _gpu_unavailable_response()

        image_bytes = demo_file.read_bytes()
        suffix = demo_file.suffix.lower()
        media = "image/png" if suffix == ".png" else "image/jpeg"
        src_url = _encode_data_url(image_bytes, media)

        if effective_tracer == "centerline":
            if not _centerline_tracer_available():
                return JSONResponse(
                    status_code=503,
                    content={"detail": "Centerline tracer module is unavailable."},
                )
            gen, elapsed_ms = _run_cpu_trace("centerline", demo_file, options)
            center_opts = CutOptions(**{**asdict(options), "score_strokes": True})
            payload = _run_cut_pipeline(
                gen.svg_text,
                center_opts,
                store,
                source_name=entry["filename"],
                reference_bytes=image_bytes,
                generation_meta=_generation_meta_from_result(gen),
                tracer_used="centerline",
                tracer_note=f"Centerline CPU trace in {elapsed_ms / 1000.0:.2f}s",
                source_data_url=src_url,
                source_kind="raster",
            )
            return JSONResponse(content=payload)

        if effective_tracer == "neural":
            try:
                from cutloom.inference.engine import generate_svg
            except (ImportError, ModuleNotFoundError) as exc:
                return _gpu_unavailable_response(
                    f"Failed to load inference engine ({exc}). Install with: {_GPU_INSTALL_CMD}."
                )
            gen = generate_svg(demo_file, candidates=1, strip_bg=options.strip_bg)
            gen_san = getattr(gen, "sanitize_report", None)
            payload = _run_cut_pipeline(
                gen.svg_text,
                options,
                store,
                source_name=entry["filename"],
                reference_bytes=image_bytes,
                generation_meta=_generation_meta_from_result(gen),
                tracer_used="neural",
                source_data_url=src_url,
                source_kind="raster",
                sanitize_report_override=gen_san,
                already_sanitized_input=gen_san is not None,
            )
            return JSONResponse(content=payload)

        if not _classic_tracer_available():
            return _gpu_unavailable_response("Classic CPU raster tracer is not installed yet.")
        gen, elapsed_ms = _run_cpu_trace("classic", demo_file, options)
        note = (
            f"{tracer_note} ({elapsed_ms / 1000.0:.2f}s)"
            if tracer_note
            else f"Classic CPU trace in {elapsed_ms / 1000.0:.2f}s"
        )
        payload = _run_cut_pipeline(
            gen.svg_text,
            options,
            store,
            source_name=entry["filename"],
            reference_bytes=image_bytes,
            generation_meta=_generation_meta_from_result(gen),
            tracer_used="classic",
            tracer_note=note,
            source_data_url=src_url,
            source_kind="raster",
        )
        return JSONResponse(content=payload)

    @application.post("/api/embroidery")
    async def embroidery_endpoint(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Expected JSON body.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object.")

        job_id = str(body.get("job_id") or "").strip()
        has_svg_text = bool(body.get("svg_text"))
        if job_id:
            allowed_keys = _EMB_BODY_KEYS
        elif has_svg_text:
            allowed_keys = _EMB_BODY_KEYS | set(_CUT_OPTION_KEYS) | {"svg_text", "filename"}
        else:
            raise HTTPException(status_code=400, detail="Provide 'job_id' or 'svg_text'.")

        unknown = sorted(set(body.keys()) - allowed_keys)
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown parameter(s) for /api/embroidery: {', '.join(unknown)}.",
            )

        preset_raw = body.get("fabric_preset")
        fabric_preset: str | None = None
        if preset_raw is not None and str(preset_raw).strip().lower() not in ("", "none", "null"):
            fabric_preset = str(preset_raw).strip().lower()

        raw_layer_modes = body.get("layer_stitch_modes")
        layer_stitch_modes: dict[str, str] | None = None
        if raw_layer_modes is not None and raw_layer_modes != "" and raw_layer_modes != {}:
            if not isinstance(raw_layer_modes, dict):
                raise HTTPException(
                    status_code=400,
                    detail="'layer_stitch_modes' must be an object mapping layer ID to stitch mode.",
                )
            try:
                from cutloom.embroidery import normalize_layer_stitch_modes

                layer_stitch_modes = normalize_layer_stitch_modes(raw_layer_modes)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            from cutloom.embroidery import resolve_embroidery_preset

            resolved_defaults = resolve_embroidery_preset(fabric_preset)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        row_spacing_mm = _parse_float(
            body.get("row_spacing_mm"),
            float(resolved_defaults["row_spacing_mm"]),
            name="row_spacing_mm",
            minimum=0.15,
            maximum=2.0,
        )
        stitch_length_mm = _parse_float(
            body.get("stitch_length_mm"),
            float(resolved_defaults["stitch_length_mm"]),
            name="stitch_length_mm",
            minimum=1.0,
            maximum=8.0,
        )
        fill_angle_deg = _parse_float(
            body.get("fill_angle_deg"),
            float(resolved_defaults["fill_angle_deg"]),
            name="fill_angle_deg",
            minimum=-180.0,
            maximum=180.0,
        )
        trim_jump_mm = _parse_float(
            body.get("trim_jump_mm"),
            float(resolved_defaults["trim_jump_mm"]),
            name="trim_jump_mm",
            minimum=0.5,
            maximum=11.5,
        )
        pull_comp_mm = _parse_float(
            body.get("pull_comp_mm"),
            float(resolved_defaults["pull_comp_mm"]),
            name="pull_comp_mm",
            minimum=0.0,
            maximum=1.0,
        )
        satin_max_width_mm = _parse_float(
            body.get("satin_max_width_mm"),
            float(resolved_defaults["satin_max_width_mm"]),
            name="satin_max_width_mm",
            minimum=1.0,
            maximum=20.0,
        )
        satin_split_mm = _parse_float(
            body.get("satin_split_mm"),
            float(resolved_defaults["satin_split_mm"]),
            name="satin_split_mm",
            minimum=2.0,
            maximum=11.5,
        )
        include_perimeter = _parse_bool(
            body.get("include_perimeter"), bool(resolved_defaults["include_perimeter"])
        )
        underlay = _parse_bool(body.get("underlay"), bool(resolved_defaults["underlay"]))
        lock_stitches = _parse_bool(
            body.get("lock_stitches"), bool(resolved_defaults["lock_stitches"])
        )
        score_stitch_type = (
            str(body.get("score_stitch_type") or resolved_defaults["score_stitch_type"])
            .strip()
            .lower()
        )
        if score_stitch_type not in _ALLOWED_SCORE_STITCH_TYPES:
            raise HTTPException(
                status_code=400,
                detail="Invalid 'score_stitch_type'. Expected 'run' or 'bean'.",
            )
        stitch_mode = (
            str(body.get("stitch_mode") or resolved_defaults["stitch_mode"]).strip().lower()
        )
        if stitch_mode not in _ALLOWED_STITCH_MODES:
            raise HTTPException(
                status_code=400,
                detail="Invalid 'stitch_mode'. Expected 'auto', 'tatami', or 'satin'.",
            )
        pal_raw = body.get("palette")
        if pal_raw is None or str(pal_raw).strip().lower() in ("", "none", "null"):
            palette: str | None = None
        else:
            pal_text = str(pal_raw).strip().lower()
            if pal_text not in ("dmc", "madeira"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid embroidery palette '{pal_text}'. Expected 'none', 'dmc', or 'madeira'.",
                )
            palette = pal_text

        if job_id:
            entry = store.get_entry(job_id)
            if entry is None:
                raise HTTPException(status_code=404, detail="Job not found or expired.")
        else:
            raw_svg = str(body["svg_text"])
            if not _looks_like_svg(raw_svg):
                raise HTTPException(status_code=400, detail="Input does not look like an SVG document.")
            options = _parse_options(body)
            prep = _run_cut_pipeline(raw_svg, options, store, source_name=body.get("filename"))
            job_id = prep["job_id"]
            entry = store.get_entry(job_id)
            assert entry is not None

        preview = _generate_embroidery_for_entry(
            entry,
            job_id=job_id,
            row_spacing_mm=row_spacing_mm,
            stitch_length_mm=stitch_length_mm,
            fill_angle_deg=fill_angle_deg,
            trim_jump_mm=trim_jump_mm,
            include_perimeter=include_perimeter,
            underlay=underlay,
            pull_comp_mm=pull_comp_mm,
            lock_stitches=lock_stitches,
            score_stitch_type=score_stitch_type,
            stitch_mode=stitch_mode,
            satin_max_width_mm=satin_max_width_mm,
            satin_split_mm=satin_split_mm,
            palette=palette,
            fabric_preset=fabric_preset,
            layer_stitch_modes=layer_stitch_modes,
        )
        preview["job_id"] = job_id
        return JSONResponse(content=preview)

    @application.post("/api/prep")
    @application.post("/api/prep-svg")
    async def prep_svg_endpoint(request: Request) -> JSONResponse:
        content_type = (request.headers.get("content-type") or "").lower()
        raw_svg: str | None = None
        source_name: str | None = None
        reference_bytes: bytes | None = None
        raw_options: dict[str, Any] = {}

        if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
            form = await request.form()
            raw_options = _collect_raw_options(form)
            upload = form.get("file")
            if upload is not None and hasattr(upload, "read"):
                raw_bytes = await _read_upload_limited(upload)
                raw_svg = raw_bytes.decode("utf-8", errors="replace")
                source_name = getattr(upload, "filename", None)
            elif form.get("svg_text"):
                raw_svg = str(form.get("svg_text"))
                source_name = str(form.get("filename") or "") or None

            ref_upload = form.get("reference_image")
            if ref_upload is not None and hasattr(ref_upload, "read"):
                reference_bytes = await _read_upload_limited(ref_upload)
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(
                    status_code=400, detail="Expected JSON body or multipart form upload."
                ) from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="JSON body must be an object.")
            raw_options = body
            if body.get("svg_text") is not None:
                raw_svg = str(body["svg_text"])
            source_name = str(body.get("filename") or "") or None
            reference_bytes = _decode_b64_bytes(body.get("reference_image_b64"))

        if not raw_svg or not raw_svg.strip():
            raise HTTPException(status_code=400, detail="Missing SVG content ('file' or 'svg_text').")
        if not _looks_like_svg(raw_svg):
            raise HTTPException(status_code=400, detail="Input does not look like an SVG document.")

        options = _parse_options(raw_options)
        try:
            payload = _run_cut_pipeline(
                raw_svg,
                options,
                store,
                source_name=source_name,
                reference_bytes=reference_bytes,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"SVG preparation failed: {exc}") from exc
        return JSONResponse(content=payload)

    @application.post("/api/convert")
    async def convert_endpoint(request: Request) -> Response:
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="Missing raster image upload ('file').")

        requested_tracer = _parse_tracer(form.get("tracer"))
        effective_tracer, tracer_note = _choose_tracer(requested_tracer)

        if effective_tracer == "neural" and _missing_gpu_packages():
            return _gpu_unavailable_response()

        if effective_tracer == "centerline" and not _centerline_tracer_available():
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Centerline CPU raster tracer is unavailable.",
                    "error": "centerline_tracer_missing",
                },
            )

        if effective_tracer == "classic" and not _classic_tracer_available():
            if requested_tracer == "classic":
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": "Classic CPU raster tracer module is unavailable.",
                        "error": "classic_tracer_missing",
                    },
                )
            return _gpu_unavailable_response()

        image_bytes = await _read_upload_limited(upload)
        filename = getattr(upload, "filename", "input.png") or "input.png"
        suffix = Path(filename).suffix.lower() or ".png"
        if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported image extension '{suffix}'. Use PNG, JPG, WebP, BMP, or TIFF.",
            )
        _validate_raster_bytes(image_bytes)

        raw_options = _collect_raw_options(form)
        options = _parse_options(raw_options)
        candidates = (
            _parse_optional_int(form.get("candidates"), name="candidates", minimum=1, maximum=8)
            or 1
        )
        want_stream = _parse_bool(form.get("stream"), False) or (
            "text/event-stream" in (request.headers.get("accept") or "").lower()
        )

        if effective_tracer in ("classic", "centerline"):
            is_center = effective_tracer == "centerline"
            run_opts = (
                CutOptions(**{**asdict(options), "score_strokes": True}) if is_center else options
            )

            def _exec_cpu_trace(img_path: Path) -> tuple[Any, str]:
                if is_center:
                    gen, ms = _run_cpu_trace("centerline", img_path, run_opts)
                    return gen, f"Centerline CPU trace in {ms / 1000.0:.2f}s"
                gen, ms = _run_cpu_trace("classic", img_path, run_opts)
                note = (
                    f"{tracer_note} ({ms / 1000.0:.2f}s)"
                    if tracer_note
                    else f"Classic CPU trace in {ms / 1000.0:.2f}s"
                )
                return gen, note

            if want_stream:
                def cpu_stream():
                    tmp_dir = Path(tempfile.mkdtemp(prefix="cutloom_img_"))
                    img_path = tmp_dir / f"upload{suffix}"
                    try:
                        img_path.write_bytes(image_bytes)
                        yield _sse_event(
                            "progress",
                            {"stage": "tracing", "message": f"Running {effective_tracer} trace on CPU..."},
                        )
                        gen, note = _exec_cpu_trace(img_path)
                        yield _sse_event(
                            "progress",
                            {"stage": "cutprep", "message": "Running CAM cut preparation"},
                        )
                        result = _run_cut_pipeline(
                            gen.svg_text,
                            run_opts,
                            store,
                            source_name=filename,
                            reference_bytes=image_bytes,
                            generation_meta=_generation_meta_from_result(gen),
                            tracer_used=effective_tracer,
                            tracer_note=note,
                        )
                        yield _sse_event("result", result)
                    except (UnidentifiedImageError, ValueError, OSError):
                        yield _sse_event(
                            "error",
                            {"status": 400, "detail": "Invalid or corrupted image file."},
                        )
                    except Exception as exc:
                        logger.exception("CPU raster trace stream failed")
                        yield _sse_event("error", {"status": 500, "detail": str(exc)})
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

                return StreamingResponse(cpu_stream(), media_type="text/event-stream")

            tmp_dir = Path(tempfile.mkdtemp(prefix="cutloom_img_"))
            img_path = tmp_dir / f"upload{suffix}"
            try:
                img_path.write_bytes(image_bytes)
                gen, note = _exec_cpu_trace(img_path)
                payload = _run_cut_pipeline(
                    gen.svg_text,
                    run_opts,
                    store,
                    source_name=filename,
                    reference_bytes=image_bytes,
                    generation_meta=_generation_meta_from_result(gen),
                    tracer_used=effective_tracer,
                    tracer_note=note,
                )
                return JSONResponse(content=payload)
            except (UnidentifiedImageError, ValueError, OSError) as exc:
                raise HTTPException(
                    status_code=400, detail="Invalid or corrupted image file."
                ) from exc
            except Exception as exc:
                raise HTTPException(
                    status_code=500, detail=f"CPU raster trace failed: {exc}"
                ) from exc
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        # Neural GPU path
        try:
            from cutloom.inference.engine import generate_svg
        except (ImportError, ModuleNotFoundError) as exc:
            return _gpu_unavailable_response(
                f"Failed to load inference engine ({exc}). Install with: {_GPU_INSTALL_CMD}."
            )

        if want_stream:
            def event_stream():
                tmp_dir = Path(tempfile.mkdtemp(prefix="cutloom_img_"))
                img_path = tmp_dir / f"upload{suffix}"
                events: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()

                def progress_cb(*args: Any, **kwargs: Any) -> None:
                    events.put(("progress", _normalize_progress_event(*args, **kwargs)))

                def worker() -> None:
                    try:
                        img_path.write_bytes(image_bytes)
                        events.put(("progress", {"stage": "starting", "message": "Preparing image"}))
                        gen = generate_svg(
                            img_path,
                            candidates=candidates,
                            strip_bg=options.strip_bg,
                            progress_cb=progress_cb,
                        )
                        events.put(
                            ("progress", {"stage": "cutprep", "message": "Running CAM cut preparation"})
                        )
                        gen_san = getattr(gen, "sanitize_report", None)
                        result = _run_cut_pipeline(
                            gen.svg_text,
                            options,
                            store,
                            source_name=filename,
                            reference_bytes=image_bytes,
                            generation_meta=_generation_meta_from_result(gen),
                            tracer_used="neural",
                            sanitize_report_override=gen_san,
                            already_sanitized_input=gen_san is not None,
                        )
                        events.put(("result", result))
                    except (ImportError, ModuleNotFoundError) as exc:
                        events.put(
                            (
                                "error",
                                {
                                    "status": 503,
                                    "error": "gpu_deps_missing",
                                    "detail": f"{exc}. Install with: {_GPU_INSTALL_CMD}.",
                                },
                            )
                        )
                    except Exception as exc:
                        logger.exception("Image conversion stream failed")
                        events.put(("error", {"status": 500, "detail": str(exc)}))
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        events.put(None)

                thread = threading.Thread(target=worker, daemon=True)
                thread.start()
                while True:
                    item = events.get()
                    if item is None:
                        break
                    ev_name, ev_payload = item
                    yield _sse_event(ev_name, ev_payload)
                thread.join(timeout=1.0)

            return StreamingResponse(event_stream(), media_type="text/event-stream")

        tmp_dir = Path(tempfile.mkdtemp(prefix="cutloom_img_"))
        img_path = tmp_dir / f"upload{suffix}"
        try:
            img_path.write_bytes(image_bytes)
            gen = generate_svg(
                img_path,
                candidates=candidates,
                strip_bg=options.strip_bg,
            )
            gen_san = getattr(gen, "sanitize_report", None)
            payload = _run_cut_pipeline(
                gen.svg_text,
                options,
                store,
                source_name=filename,
                reference_bytes=image_bytes,
                generation_meta=_generation_meta_from_result(gen),
                tracer_used="neural",
                sanitize_report_override=gen_san,
                already_sanitized_input=gen_san is not None,
            )
            return JSONResponse(content=payload)
        except (ImportError, ModuleNotFoundError) as exc:
            return _gpu_unavailable_response(
                f"Failed to load inference engine ({exc}). Install with: {_GPU_INSTALL_CMD}."
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Image conversion failed: {exc}") from exc
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @application.get("/api/download/{job_id}/{kind}")
    def download_artifact(
        job_id: str,
        kind: str,
        copies: int | None = None,
        gap_mm: float | None = None,
        sheet_width_mm: float | None = None,
    ) -> Response:
        kind_l = kind.lower()
        spec = _ALLOWED_DOWNLOAD_KINDS.get(kind_l)
        if spec is None:
            allowed_list = ", ".join(f"'{k}'" for k in _ALLOWED_DOWNLOAD_KINDS)
            raise HTTPException(
                status_code=400,
                detail=f"Invalid download kind. Use {allowed_list}.",
            )
        filename, media_type, suffix = spec
        entry = store.get_entry(job_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Job artifact not found or expired.")

        eff_copies = entry.copies if copies is None else int(copies)
        if eff_copies < 1 or eff_copies > 100:
            raise HTTPException(status_code=400, detail="'copies' must be between 1 and 100.")
        eff_gap = entry.copy_gap_mm if gap_mm is None else _parse_float(
            gap_mm, entry.copy_gap_mm, name="gap_mm", minimum=0.0, maximum=50.0
        )
        eff_sheet_w = entry.sheet_width_mm if sheet_width_mm is None else _parse_float(
            sheet_width_mm, 10.0, name="sheet_width_mm", minimum=10.0, maximum=2000.0
        )
        custom_tile = copies is not None or gap_mm is not None or sheet_width_mm is not None

        file_path = entry.job_dir / filename
        if kind_l == "zip":
            zip_bytes = _build_zip_bytes(
                entry,
                copies=eff_copies,
                gap_mm=eff_gap,
                sheet_width_mm=eff_sheet_w,
            )
            file_path.write_bytes(zip_bytes)
        elif kind_l == "svg" and custom_tile and entry.cut_result is not None:
            tiled = _apply_tiling(
                entry.cut_result,
                copies=eff_copies,
                gap_mm=eff_gap,
                sheet_width_mm=eff_sheet_w,
            )
            svg_text = _call_with_supported_kwargs(
                export_cricut_svg, tiled, fit_curves=entry.fit_curves
            )
            ascii_name = f"{entry.ascii_stem}{suffix}"
            unicode_name = f"{entry.unicode_stem}{suffix}"
            headers = _content_disposition_headers(ascii_name, unicode_name) or {
                "Content-Disposition": f'attachment; filename="{ascii_name}"'
            }
            return Response(content=svg_text.encode("utf-8"), media_type=media_type, headers=headers)
        elif kind_l == "dxf" and custom_tile and entry.cut_result is not None:
            tiled = _apply_tiling(
                entry.cut_result,
                copies=eff_copies,
                gap_mm=eff_gap,
                sheet_width_mm=eff_sheet_w,
            )
            tmp_dxf = entry.job_dir / "tiled.dxf"
            _call_with_supported_kwargs(
                export_lightburn_dxf, tiled, tmp_dxf, fit_curves=entry.fit_curves
            )
            file_path = tmp_dxf
        elif kind_l in _EMB_DOWNLOAD_KINDS and not file_path.is_file():
            saved = entry.emb_options or {}
            saved_pal = saved.get("palette")
            if saved_pal is None:
                default_pal: str | None = (
                    entry.palette if entry.palette in ("dmc", "madeira") else None
                )
            else:
                default_pal = saved_pal if saved_pal in ("dmc", "madeira") else None
            _generate_embroidery_for_entry(
                entry,
                job_id=job_id,
                row_spacing_mm=float(saved.get("row_spacing_mm", _EMB_DEFAULTS["row_spacing_mm"])),
                stitch_length_mm=float(saved.get("stitch_length_mm", _EMB_DEFAULTS["stitch_length_mm"])),
                fill_angle_deg=float(saved.get("fill_angle_deg", _EMB_DEFAULTS["fill_angle_deg"])),
                trim_jump_mm=float(saved.get("trim_jump_mm", _EMB_DEFAULTS["trim_jump_mm"])),
                include_perimeter=bool(saved.get("include_perimeter", _EMB_DEFAULTS["include_perimeter"])),
                underlay=bool(saved.get("underlay", _EMB_DEFAULTS["underlay"])),
                pull_comp_mm=float(saved.get("pull_comp_mm", _EMB_DEFAULTS["pull_comp_mm"])),
                lock_stitches=bool(saved.get("lock_stitches", _EMB_DEFAULTS["lock_stitches"])),
                score_stitch_type=str(saved.get("score_stitch_type", _EMB_DEFAULTS["score_stitch_type"])),
                stitch_mode=str(saved.get("stitch_mode", _EMB_DEFAULTS["stitch_mode"])),
                satin_max_width_mm=float(saved.get("satin_max_width_mm", _EMB_DEFAULTS["satin_max_width_mm"])),
                satin_split_mm=float(saved.get("satin_split_mm", _EMB_DEFAULTS["satin_split_mm"])),
                palette=default_pal,
                fabric_preset=saved.get("fabric_preset"),
                layer_stitch_modes=saved.get("layer_stitch_modes"),
            )

        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Job artifact not found or expired.")

        ascii_name = f"{entry.ascii_stem}{suffix}"
        unicode_name = f"{entry.unicode_stem}{suffix}"
        headers = _content_disposition_headers(ascii_name, unicode_name)
        if headers:
            return FileResponse(path=str(file_path), media_type=media_type, headers=headers)
        return FileResponse(path=str(file_path), media_type=media_type, filename=ascii_name)

    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @application.get("/{full_path:path}")
    def serve_frontend(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")
        index_file = dist_dir / "index.html"
        if not index_file.is_file():
            return HTMLResponse(content=_fallback_html(), status_code=200)
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir)
                if candidate.is_file():
                    return FileResponse(path=str(candidate))
            except ValueError:
                pass
        return FileResponse(path=str(index_file), media_type="text/html")

    return application


app = create_app()


def run_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    """Start the local CutLoom workbench server."""
    import uvicorn

    uvicorn.run(app, host=host, port=port)
