"""Fast, deterministic CPU-only raster-to-SVG tracer for CutLoom."""

from __future__ import annotations

import importlib.util
import logging
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union
from shapely.validation import make_valid
from skimage.color import rgb2lab
from skimage.filters import threshold_otsu
from skimage.measure import find_contours
from skimage.morphology import skeletonize

from cutloom.inference.engine import (
    GenerationResult,
    _emit_progress,
    _flatten_to_rgb,
    _image_to_png_bytes,
    _score_candidate,
    load_image_utf8,
)

logger = logging.getLogger(__name__)


def _extract_rgba_and_fg_mask(image: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(rgb_white_u8, fg_mask_bool, alpha_u8)`` after EXIF transpose."""
    oriented = ImageOps.exif_transpose(image)
    has_alpha = oriented.mode in {"RGBA", "LA"} or (
        oriented.mode == "P" and "transparency" in oriented.info
    )
    if has_alpha:
        rgba = np.asarray(oriented.convert("RGBA"), dtype=np.uint8)
        alpha = rgba[..., 3]
        fg_mask = alpha >= 128
        rgb_white = np.asarray(_flatten_to_rgb(oriented), dtype=np.uint8)
        return rgb_white, fg_mask, alpha

    rgb = np.asarray(_flatten_to_rgb(oriented), dtype=np.uint8)
    h, w = rgb.shape[:2]
    return rgb, np.ones((h, w), dtype=bool), np.full((h, w), 255, dtype=np.uint8)


def _interior_mask(rgb: np.ndarray, fg_mask: np.ndarray) -> np.ndarray:
    """Identify flat interior foreground pixels away from anti-aliased edges."""
    if rgb.shape[0] < 3 or rgb.shape[1] < 3:
        return fg_mask

    grad = np.zeros(fg_mask.shape, dtype=np.float32)
    dx = np.abs(rgb[:, 1:, :].astype(np.float32) - rgb[:, :-1, :].astype(np.float32)).max(axis=2)
    dy = np.abs(rgb[1:, :, :].astype(np.float32) - rgb[:-1, :, :].astype(np.float32)).max(axis=2)
    grad[:, :-1] = np.maximum(grad[:, :-1], dx)
    grad[:, 1:] = np.maximum(grad[:, 1:], dx)
    grad[:-1, :] = np.maximum(grad[:-1, :], dy)
    grad[1:, :] = np.maximum(grad[1:, :], dy)

    interior = fg_mask & (grad <= 10.0)
    if int(interior.sum()) >= 64:
        return interior
    return fg_mask


def _dominant_bin_centers_rgb(
    sample_rgb: np.ndarray, *, max_colors: int = 10, min_frac: float = 0.004
) -> np.ndarray:
    """Find dominant flat-color RGB centers by coarse 8-level binning."""
    if sample_rgb.shape[0] == 0:
        return np.array([[0, 0, 0]], dtype=np.float32)

    quant = (sample_rgb // 8).astype(np.int32)
    keys = (quant[:, 0] << 10) | (quant[:, 1] << 5) | quant[:, 2]
    unique_keys, counts = np.unique(keys, return_counts=True)
    order = np.argsort(-counts)
    total = float(sample_rgb.shape[0])

    centers: list[np.ndarray] = []
    centers_lab: list[np.ndarray] = []
    for idx in order:
        if counts[idx] / total < min_frac and centers:
            break
        key = unique_keys[idx]
        bin_rgb = sample_rgb[keys == key].mean(axis=0)
        bin_lab = rgb2lab(bin_rgb.reshape(1, 1, 3) / 255.0).reshape(3)
        if any(float(np.linalg.norm(bin_lab - prev)) < 12.0 for prev in centers_lab):
            continue
        centers.append(bin_rgb)
        centers_lab.append(bin_lab)
        if len(centers) >= max_colors:
            break

    if not centers:
        return sample_rgb.mean(axis=0, keepdims=True).astype(np.float32)
    return np.stack(centers, axis=0).astype(np.float32)


def _kmeans_lab(
    sample_rgb: np.ndarray,
    k: int,
    *,
    init_rgb: np.ndarray | None = None,
    max_iter: int = 15,
) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic CIE-Lab k-means returning ``(centers_lab, centers_rgb_u8)``."""
    n = sample_rgb.shape[0]
    k = max(1, min(k, n))
    sample_lab = rgb2lab(sample_rgb.reshape(-1, 1, 3).astype(np.float32) / 255.0).reshape(n, 3)

    if init_rgb is not None and init_rgb.shape[0] == k:
        centers_lab = rgb2lab(init_rgb.reshape(-1, 1, 3).astype(np.float32) / 255.0).reshape(k, 3)
    else:
        # Deterministic farthest-point seeding for repeatable outputs.
        chosen = [0]
        first = int(np.argmax(np.sum((sample_lab - sample_lab.mean(axis=0)) ** 2, axis=1)))
        chosen[0] = first
        min_d2 = np.sum((sample_lab - sample_lab[first]) ** 2, axis=1)
        for _ in range(1, k):
            nxt = int(np.argmax(min_d2))
            chosen.append(nxt)
            d2 = np.sum((sample_lab - sample_lab[nxt]) ** 2, axis=1)
            min_d2 = np.minimum(min_d2, d2)
        centers_lab = sample_lab[chosen].copy()

    labels = np.zeros(n, dtype=np.int32)
    for _ in range(max_iter):
        diff = sample_lab[:, None, :] - centers_lab[None, :, :]
        dist2 = np.sum(diff * diff, axis=2)
        new_labels = np.argmin(dist2, axis=1).astype(np.int32)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for c in range(k):
            mask = labels == c
            if np.any(mask):
                centers_lab[c] = sample_lab[mask].mean(axis=0)

    centers_rgb = np.zeros((k, 3), dtype=np.uint8)
    for c in range(k):
        mask = labels == c
        if np.any(mask):
            centers_rgb[c] = np.clip(np.round(sample_rgb[mask].mean(axis=0)), 0, 255).astype(np.uint8)
    return centers_lab, centers_rgb


def _merge_close_centers(
    centers_lab: np.ndarray,
    centers_rgb: np.ndarray,
    *,
    min_delta_e: float = 10.0,
) -> tuple[np.ndarray, np.ndarray]:
    kept_lab: list[np.ndarray] = []
    kept_rgb: list[np.ndarray] = []
    for c_lab, c_rgb in zip(centers_lab, centers_rgb):
        if any(float(np.linalg.norm(c_lab - prev)) < min_delta_e for prev in kept_lab):
            continue
        kept_lab.append(c_lab)
        kept_rgb.append(c_rgb)
    return np.stack(kept_lab, axis=0), np.stack(kept_rgb, axis=0)


def _assign_labels_lab(rgb: np.ndarray, fg_mask: np.ndarray, centers_lab: np.ndarray) -> np.ndarray:
    """Assign each foreground pixel to the nearest CIE-Lab centroid (-1 for transparent)."""
    h, w = fg_mask.shape
    labels = np.full((h, w), -1, dtype=np.int32)
    fg_pixels = rgb[fg_mask]
    if fg_pixels.shape[0] == 0:
        return labels

    # Process in chunks to keep peak memory tiny on large images.
    flat_labels = np.empty(fg_pixels.shape[0], dtype=np.int32)
    chunk_size = 100_000
    for start in range(0, fg_pixels.shape[0], chunk_size):
        chunk = fg_pixels[start : start + chunk_size]
        chunk_lab = rgb2lab(chunk.reshape(-1, 1, 3).astype(np.float32) / 255.0).reshape(-1, 3)
        diff = chunk_lab[:, None, :] - centers_lab[None, :, :]
        flat_labels[start : start + chunk_size] = np.argmin(np.sum(diff * diff, axis=2), axis=1)

    labels[fg_mask] = flat_labels
    return labels


def _rgb_to_hex(rgb: np.ndarray) -> str:
    return f"#{int(rgb[0]):02x}{int(rgb[1]):02x}{int(rgb[2]):02x}"


def _mask_to_polygons(
    mask: np.ndarray,
    *,
    offset_x: float,
    offset_y: float,
    max_w: int,
    max_h: int,
    simplify_tol: float,
    min_area_px: float,
) -> list[Polygon]:
    """Extract hole-preserving Shapely polygons from a boolean mask using ``find_contours``."""
    padded = np.pad(mask.astype(np.float32), pad_width=1, mode="constant", constant_values=0.0)
    raw_contours = find_contours(padded, level=0.5)
    if not raw_contours:
        return []

    rings: list[Polygon] = []
    for contour in raw_contours:
        if len(contour) < 4:
            continue
        # contour is (row, col) in padded coords -> SVG (x, y) in unpadded image coords.
        xs = np.clip(contour[:, 1] - 1.0 + offset_x, 0.0, float(max_w))
        ys = np.clip(contour[:, 0] - 1.0 + offset_y, 0.0, float(max_h))
        coords = list(zip(xs.tolist(), ys.tolist()))
        if coords[0] != coords[-1]:
            coords.append(coords[0])
        if len(coords) < 4:
            continue
        poly = Polygon(coords)
        if not poly.is_valid:
            poly = make_valid(poly)
        if isinstance(poly, MultiPolygon):
            candidates = list(poly.geoms)
        elif isinstance(poly, Polygon):
            candidates = [poly]
        else:
            continue
        for cand in candidates:
            if simplify_tol > 0.0:
                cand = cand.simplify(simplify_tol, preserve_topology=True)
            if not cand.is_valid:
                cand = make_valid(cand)
            if isinstance(cand, Polygon) and cand.area >= max(1.0, min_area_px * 0.5):
                rings.append(cand)

    if not rings:
        return []

    # Exact nesting parity: even depth -> solid shell, odd depth -> hole cutout.
    rings.sort(key=lambda p: p.area, reverse=True)
    geom: Any = Polygon()
    for ring in rings:
        rep = ring.representative_point()
        depth = 0
        for prev in rings:
            if prev.area <= ring.area:
                break
            if prev.contains(rep):
                depth += 1
        if depth % 2 == 0:
            geom = geom.union(ring) if not geom.is_empty else ring
        else:
            geom = geom.difference(ring)

    geom = make_valid(geom)
    polys: list[Polygon] = []
    if isinstance(geom, Polygon):
        if geom.area >= min_area_px:
            polys.append(geom)
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:
            if isinstance(sub, Polygon) and sub.area >= min_area_px:
                polys.append(sub)
    return polys


def _ring_to_d(coords: list[tuple[float, float]]) -> str:
    if len(coords) < 4:
        return ""
    pts = coords[:-1] if coords[0] == coords[-1] else coords
    if len(pts) < 3:
        return ""
    head = f"M {pts[0][0]:.2f} {pts[0][1]:.2f}"
    body = " ".join(f"L {x:.2f} {y:.2f}" for x, y in pts[1:])
    return f"{head} {body} Z"


def _polygon_to_d(poly: Polygon) -> str:
    parts = [_ring_to_d(list(poly.exterior.coords))]
    for interior in poly.interiors:
        hole = _ring_to_d(list(interior.coords))
        if hole:
            parts.append(hole)
    return " ".join(p for p in parts if p)


def is_flat_color_artwork(image: Image.Image) -> bool:
    """Return True when an image looks like flat-color vector/logo/sticker artwork."""
    rgb, fg_mask, _alpha = _extract_rgba_and_fg_mask(image)
    h, w = rgb.shape[:2]
    max_side = max(h, w)
    if max_side > 256:
        scale = 256.0 / max_side
        small = image.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR)
        rgb, fg_mask, _alpha = _extract_rgba_and_fg_mask(small)

    interior = _interior_mask(rgb, fg_mask)
    pixels = rgb[interior]
    if pixels.shape[0] == 0:
        return True

    quant = (pixels // 16).astype(np.int32)
    keys = (quant[:, 0] << 8) | (quant[:, 1] << 4) | quant[:, 2]
    _unique, counts = np.unique(keys, return_counts=True)
    top_counts = np.sort(counts)[::-1][:10]
    coverage = float(top_counts.sum()) / float(pixels.shape[0])
    flat_ratio = float(interior.sum()) / max(float(fg_mask.sum()), 1.0)
    return coverage >= 0.80 and flat_ratio >= 0.55


def cuda_neural_available() -> bool:
    """Return True when optional GPU deps are installed and CUDA is available."""
    for mod in ("torch", "transformers", "huggingface_hub"):
        if importlib.util.find_spec(mod) is None:
            return False
    try:
        import torch  # type: ignore[import-not-found]

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def choose_tracer(image: Image.Image, tracer: str = "auto") -> str:
    """Resolve ``auto`` to ``classic`` or ``neural`` based on image + GPU availability."""
    mode = tracer.lower()
    if mode in {"classic", "centerline", "neural"}:
        return mode
    if mode != "auto":
        raise ValueError(
            f"Unknown tracer mode {tracer!r}; expected classic, centerline, neural, or auto."
        )
    if is_flat_color_artwork(image):
        return "classic"
    if cuda_neural_available():
        return "neural"
    return "classic"


def _trace_skeleton_chains(skel: np.ndarray) -> list[tuple[list[tuple[float, float]], bool]]:
    """Trace an 8-connected boolean skeleton into ``(points_xy, is_closed)`` polylines."""
    ys, xs = np.nonzero(skel)
    if len(ys) == 0:
        return []

    pixels = set(zip(ys.tolist(), xs.tolist()))
    neighbors_map: dict[tuple[int, int], list[tuple[int, int]]] = {}
    offsets = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    for r, c in pixels:
        nbs = [(r + dr, c + dc) for dr, dc in offsets if (r + dr, c + dc) in pixels]
        neighbors_map[(r, c)] = nbs

    visited_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()

    def _edge_key(a: tuple[int, int], b: tuple[int, int]) -> tuple[tuple[int, int], tuple[int, int]]:
        return (a, b) if a <= b else (b, a)

    def _walk(start: tuple[int, int], nxt: tuple[int, int]) -> tuple[list[tuple[float, float]], bool]:
        chain = [start, nxt]
        visited_edges.add(_edge_key(start, nxt))
        prev, cur = start, nxt
        closed = False
        while True:
            nbs = neighbors_map[cur]
            if len(nbs) != 2:
                break
            candidates = [nb for nb in nbs if nb != prev]
            if not candidates:
                break
            step = candidates[0]
            ek = _edge_key(cur, step)
            if ek in visited_edges:
                if step == start:
                    closed = True
                break
            visited_edges.add(ek)
            chain.append(step)
            prev, cur = cur, step
            if cur == start:
                closed = True
                break
        pts_xy = [(float(c) + 0.5, float(r) + 0.5) for r, c in chain]
        return pts_xy, closed

    chains: list[tuple[list[tuple[float, float]], bool]] = []
    # 1. Start from endpoints and junctions (degree != 2).
    for node in sorted(pixels):
        nbs = neighbors_map[node]
        if len(nbs) == 2:
            continue
        for nb in nbs:
            if _edge_key(node, nb) not in visited_edges:
                chains.append(_walk(node, nb))

    # 2. Trace any remaining closed loops where every pixel has degree == 2.
    for node in sorted(pixels):
        for nb in neighbors_map[node]:
            if _edge_key(node, nb) not in visited_edges:
                chains.append(_walk(node, nb))

    return chains


def _is_multicolor_filled_artwork(image: Image.Image) -> bool:
    """Return True when an image contains >= 3 distinct chromatic filled color regions."""
    rgb, fg_mask, _alpha = _extract_rgba_and_fg_mask(image)
    h, w = rgb.shape[:2]
    max_side = max(h, w)
    if max_side > 256:
        scale = 256.0 / max_side
        small = image.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))),
            Image.Resampling.BILINEAR,
        )
        rgb, fg_mask, _alpha = _extract_rgba_and_fg_mask(small)

    interior = _interior_mask(rgb, fg_mask)
    pixels = rgb[interior].astype(np.float32)
    if pixels.shape[0] < 64:
        return False

    spread = pixels.max(axis=1) - pixels.min(axis=1)
    chroma = pixels[spread >= 35.0]
    if chroma.shape[0] < max(32, int(0.05 * pixels.shape[0])):
        return False

    quant = chroma.astype(np.int32) // 24
    keys = (quant[:, 0] << 8) | (quant[:, 1] << 4) | quant[:, 2]
    unique_keys, counts = np.unique(keys, return_counts=True)
    order = np.argsort(-counts)
    total = float(pixels.shape[0])

    distinct_lab: list[np.ndarray] = []
    for idx in order:
        if counts[idx] / total < 0.015:
            break
        key = unique_keys[idx]
        mean_rgb = chroma[keys == key].mean(axis=0)
        lab = rgb2lab(mean_rgb.reshape(1, 1, 3) / 255.0).reshape(3)
        if any(float(np.linalg.norm(lab - prev)) < 18.0 for prev in distinct_lab):
            continue
        distinct_lab.append(lab)
        if len(distinct_lab) >= 3:
            return True
    return False


def _binary_stroke_mask(image: Image.Image) -> tuple[np.ndarray, bool]:
    """Build a foreground stroke mask for skeletonization.

    Returns ``(mask, inverted)`` where ``inverted`` is True for light-on-dark drawings.
    """
    oriented = ImageOps.exif_transpose(image)
    has_alpha = oriented.mode in {"RGBA", "LA"} or (
        oriented.mode == "P" and "transparency" in oriented.info
    )
    if has_alpha:
        rgba = np.asarray(oriented.convert("RGBA"), dtype=np.uint8)
        alpha = rgba[..., 3]
        if np.any(alpha < 128) and np.any(alpha >= 128):
            return (alpha >= 128), False

    rgb = np.asarray(_flatten_to_rgb(oriented), dtype=np.float32)
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    if float(gray.max() - gray.min()) < 1.0:
        return np.zeros(gray.shape, dtype=bool), False

    thresh = float(threshold_otsu(gray))
    dark_mask = gray <= thresh
    # Prefer the sparser mask so thin dark strokes on white OR light strokes on dark skeletonize cleanly.
    if int(dark_mask.sum()) > int(dark_mask.size // 2):
        return (~dark_mask), True
    return dark_mask, False


def _points_to_svg_path_d(pts: list[tuple[float, float]], closed: bool) -> str:
    if len(pts) < 2:
        return ""
    head = f"M {pts[0][0]:.2f} {pts[0][1]:.2f}"
    body = " ".join(f"L {x:.2f} {y:.2f}" for x, y in pts[1:])
    suffix = " Z" if closed else ""
    return f"{head} {body}{suffix}"


def trace_raster_centerline(
    image_path_or_img: Path | str | Image.Image,
    *,
    simplify_tol: float = 0.8,
    min_path_len: float = 4.0,
    stroke_width: float = 1.0,
    progress_cb: Callable[..., Any] | None = None,
) -> GenerationResult:
    """Trace thick raster strokes into single-pass open SVG centerline paths.

    Uses ``skimage.morphology.skeletonize`` so laser cutters and plotters score
    each stroke once instead of tracing doubled outer/inner outlines.
    """
    from cutloom.svg.sanitize import CropBox

    _emit_progress(progress_cb, "preprocess", 0.15, "Loading image for centerline trace")
    if isinstance(image_path_or_img, Image.Image):
        orig_image = image_path_or_img
    else:
        orig_image = load_image_utf8(image_path_or_img)

    oriented = ImageOps.exif_transpose(orig_image)
    orig_w, orig_h = oriented.size
    orig_png = _image_to_png_bytes(_flatten_to_rgb(oriented))

    if _is_multicolor_filled_artwork(oriented):
        msg = (
            "Input appears to be a multi-color filled graphic; centerline tracing is "
            "designed for single-color line art and sketches. Use Classic CPU "
            "(--tracer classic) for filled color logos."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    fg_mask, inverted = _binary_stroke_mask(oriented)
    if not np.any(fg_mask):
        empty_svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{orig_w}" height="{orig_h}" '
            f'viewBox="0 0 {orig_w} {orig_h}"></svg>'
        )
        return GenerationResult(
            svg_text=empty_svg,
            crop_box=CropBox(0.0, 0.0, float(orig_w), float(orig_h), orig_w, orig_h),
            attempts=1,
            best_ssim=0.0,
            temperatures_tried=[],
            loop_aborted=False,
            sanitize_report=None,
        )

    _emit_progress(progress_cb, "skeletonize", 0.45, "Skeletonizing strokes to 1px centerlines")
    skel = skeletonize(fg_mask)
    raw_chains = _trace_skeleton_chains(skel)

    _emit_progress(progress_cb, "trace", 0.75, "Simplifying centerline polylines")
    path_lines: list[str] = []
    idx = 0
    for pts, is_closed in raw_chains:
        if len(pts) < 2:
            continue
        line = LineString(pts)
        if line.length < min_path_len:
            continue
        if simplify_tol > 0.0 and len(pts) > 2:
            simplified = line.simplify(simplify_tol, preserve_topology=False)
            if isinstance(simplified, LineString) and len(simplified.coords) >= 2:
                pts_out = list(simplified.coords)
            else:
                pts_out = pts
        else:
            pts_out = pts
        if is_closed and len(pts_out) >= 3 and pts_out[0] == pts_out[-1]:
            pts_out = pts_out[:-1]
        d_attr = _points_to_svg_path_d(pts_out, closed=(is_closed and len(pts_out) >= 3))
        if not d_attr:
            continue
        idx += 1
        path_lines.append(
            f'  <path id="centerline-{idx:02d}" d="{d_attr}" fill="none" '
            f'stroke="#000000" stroke-width="{stroke_width:.2f}" '
            f'stroke-linecap="round" stroke-linejoin="round"/>'
        )

    if not path_lines:
        msg = (
            "Centerline skeleton produced 0 strokes on non-blank input; "
            "solid filled shapes collapse to points. Use --tracer classic for filled artwork."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    svg_text = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{orig_w}" height="{orig_h}" '
        f'viewBox="0 0 {orig_w} {orig_h}">\n'
        + "\n".join(path_lines)
        + ("\n" if path_lines else "")
        + "</svg>"
    )

    _emit_progress(progress_cb, "score", 0.9, "Scoring centerline SVG")
    score_png = orig_png
    if inverted:
        # Compare black-on-white SVG strokes against an inverted polarity copy so SSIM reflects geometry.
        inv_arr = np.where(fg_mask, 0, 255).astype(np.uint8)
        score_png = _image_to_png_bytes(Image.fromarray(inv_arr).convert("RGB"))
    ssim = _score_candidate(score_png, svg_text)
    _emit_progress(progress_cb, "done", 1.0, "Centerline trace complete")

    return GenerationResult(
        svg_text=svg_text,
        crop_box=CropBox(0.0, 0.0, float(orig_w), float(orig_h), orig_w, orig_h),
        attempts=1,
        best_ssim=max(ssim, 0.0) if ssim >= 0.0 else 0.0,
        temperatures_tried=[],
        loop_aborted=False,
        sanitize_report=None,
    )


def trace_raster_classic(
    image_path_or_img: Path | str | Image.Image,
    *,
    num_colors: int | None = None,
    simplify_tol: float = 0.35,
    alpha_trim: bool = True,
    min_area_px: float = 8.0,
    progress_cb: Callable[..., Any] | None = None,
) -> GenerationResult:
    """Deterministically vectorize flat-color raster art on CPU in <1s with zero GPU deps."""
    from cutloom.svg.sanitize import CropBox

    _emit_progress(progress_cb, "preprocess", 0.1, "Loading image for classical trace")
    if isinstance(image_path_or_img, Image.Image):
        orig_image = image_path_or_img
    else:
        orig_image = load_image_utf8(image_path_or_img)

    rgb, fg_mask, _alpha = _extract_rgba_and_fg_mask(orig_image)
    orig_h, orig_w = rgb.shape[:2]
    orig_png = _image_to_png_bytes(_flatten_to_rgb(ImageOps.exif_transpose(orig_image)))

    if not is_flat_color_artwork(orig_image):
        msg = (
            "Input appears photographic or noisy; classic CPU tracer is designed for "
            "flat-color graphics and may lose fidelity."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    if not np.any(fg_mask):
        empty_svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{orig_w}" height="{orig_h}" '
            f'viewBox="0 0 {orig_w} {orig_h}"></svg>'
        )
        return GenerationResult(
            svg_text=empty_svg,
            crop_box=CropBox(0.0, 0.0, float(orig_w), float(orig_h), orig_w, orig_h),
            attempts=1,
            best_ssim=0.0,
            temperatures_tried=[],
            loop_aborted=False,
            sanitize_report=None,
        )

    # Focus processing on opaque foreground bbox while keeping original viewBox coordinates.
    if alpha_trim:
        ys, xs = np.nonzero(fg_mask)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
    else:
        x0, y0, x1, y1 = 0, 0, orig_w, orig_h

    sub_rgb = rgb[y0:y1, x0:x1]
    sub_fg = fg_mask[y0:y1, x0:x1]
    sub_interior = _interior_mask(sub_rgb, sub_fg)

    _emit_progress(progress_cb, "quantize", 0.35, "Quantizing colors in CIE-Lab")
    sample_pixels = sub_rgb[sub_interior]
    if sample_pixels.shape[0] > 24_000:
        stride = max(1, sample_pixels.shape[0] // 24_000)
        sample_pixels = sample_pixels[::stride]

    if num_colors is None:
        init_centers = _dominant_bin_centers_rgb(sample_pixels, max_colors=10)
        k = max(1, init_centers.shape[0])
        centers_lab, centers_rgb = _kmeans_lab(sample_pixels, k, init_rgb=init_centers)
        centers_lab, centers_rgb = _merge_close_centers(centers_lab, centers_rgb, min_delta_e=10.0)
    else:
        k = max(1, int(num_colors))
        centers_lab, centers_rgb = _kmeans_lab(sample_pixels, k)

    labels = _assign_labels_lab(sub_rgb, sub_fg, centers_lab)

    _emit_progress(progress_cb, "trace", 0.65, "Extracting contours and holes")
    layer_records: list[tuple[float, str, list[Polygon]]] = []
    for c_idx in range(centers_lab.shape[0]):
        mask = labels == c_idx
        if int(mask.sum()) < max(4, int(min_area_px)):
            continue
        polys = _mask_to_polygons(
            mask,
            offset_x=float(x0),
            offset_y=float(y0),
            max_w=orig_w,
            max_h=orig_h,
            simplify_tol=simplify_tol,
            min_area_px=min_area_px,
        )
        if not polys:
            continue
        total_area = float(unary_union(polys).area)
        layer_records.append((total_area, _rgb_to_hex(centers_rgb[c_idx]), polys))

    # Largest layers first so foreground details render on top.
    layer_records.sort(key=lambda item: item[0], reverse=True)

    path_lines: list[str] = []
    for idx, (_area, color_hex, polys) in enumerate(layer_records, start=1):
        d_parts = [d for p in polys if (d := _polygon_to_d(p))]
        if not d_parts:
            continue
        d_attr = " ".join(d_parts)
        path_lines.append(
            f'  <path id="trace-{idx:02d}" d="{d_attr}" fill="{color_hex}" fill-rule="evenodd"/>'
        )

    svg_text = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{orig_w}" height="{orig_h}" '
        f'viewBox="0 0 {orig_w} {orig_h}">\n'
        + "\n".join(path_lines)
        + ("\n" if path_lines else "")
        + "</svg>"
    )

    _emit_progress(progress_cb, "score", 0.9, "Scoring traced SVG against raster")
    ssim = _score_candidate(orig_png, svg_text)
    _emit_progress(progress_cb, "done", 1.0, "Classical CPU trace complete")

    return GenerationResult(
        svg_text=svg_text,
        crop_box=CropBox(0.0, 0.0, float(orig_w), float(orig_h), orig_w, orig_h),
        attempts=1,
        best_ssim=max(ssim, 0.0) if ssim >= 0.0 else 0.0,
        temperatures_tried=[],
        loop_aborted=False,
        sanitize_report=None,
    )
