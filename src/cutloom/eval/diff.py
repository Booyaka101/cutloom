"""Visual diff evaluation comparing a source raster image against rendered SVG."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import resvg_py
from PIL import Image, ImageOps
from skimage.metrics import structural_similarity


@dataclass
class DiffResult:
    """Result of comparing a raster image against an SVG render."""

    ssim: float
    mse: float
    heatmap_png: bytes
    rendered_png: bytes


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    """Apply EXIF orientation and flatten alpha onto a white RGB background."""
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    return img.convert("RGB")


def _load_image(image_path_or_bytes: str | Path | bytes | bytearray | Image.Image) -> Image.Image:
    """Load an image from path, bytes, or PIL Image and normalize to RGB."""
    if isinstance(image_path_or_bytes, Image.Image):
        return _flatten_to_rgb(image_path_or_bytes.copy())
    if isinstance(image_path_or_bytes, (bytes, bytearray)):
        with Image.open(io.BytesIO(bytes(image_path_or_bytes))) as im:
            return _flatten_to_rgb(im)
    path = Path(image_path_or_bytes)
    with Image.open(path) as im:
        return _flatten_to_rgb(im)


_SVG_OPEN_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = re.compile(r"""(\b(?:width|height|viewBox)\s*=\s*)(["'])([^"']*)(\2)""", re.IGNORECASE)
_LEN_RE = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$")
_UNIT_TO_PX: dict[str, float] = {
    "": 1.0,
    "px": 1.0,
    "mm": 96.0 / 25.4,
    "cm": 96.0 / 2.54,
    "in": 96.0,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
}


def _length_to_px(raw: str) -> float | None:
    m = _LEN_RE.match(raw)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    factor = _UNIT_TO_PX.get(unit)
    if factor is None or val <= 0:
        return None
    return val * factor


def _normalize_svg_root_size(svg_text: str) -> str:
    """Replace physical CSS units (e.g. ``mm``/``cm``) on root ``<svg>`` for ``resvg_py``.

    ``resvg_py 0.5.0`` raises ``ValueError: SVG has an invalid size`` when the root
    element carries physical units such as ``width="136.0000mm"``.
    """
    tag_m = _SVG_OPEN_TAG_RE.search(svg_text)
    if not tag_m:
        return svg_text

    open_tag = tag_m.group(0)
    vb_size: tuple[float, float] | None = None
    needs_rewrite = False
    for m in _ATTR_RE.finditer(open_tag):
        name = m.group(1).split("=", 1)[0].strip().lower()
        val = m.group(3)
        if name == "viewbox":
            parts = re.split(r"[\s,]+", val.strip())
            if len(parts) == 4:
                try:
                    vw, vh = float(parts[2]), float(parts[3])
                    if vw > 0 and vh > 0:
                        vb_size = (vw, vh)
                except ValueError:
                    pass
        elif name in ("width", "height"):
            lm = _LEN_RE.match(val)
            if not lm or lm.group(2) != "":
                needs_rewrite = True

    if not needs_rewrite:
        return svg_text

    def _replace_attr(m: re.Match[str]) -> str:
        prefix, quote, val, _ = m.groups()
        name = prefix.split("=", 1)[0].strip().lower()
        if name not in ("width", "height"):
            return m.group(0)
        lm = _LEN_RE.match(val)
        if lm and lm.group(2) == "":
            return m.group(0)
        if vb_size is not None:
            num = vb_size[0] if name == "width" else vb_size[1]
        else:
            px = _length_to_px(val)
            if px is None:
                return m.group(0)
            num = px
        formatted = f"{num:.4f}".rstrip("0").rstrip(".") or "0"
        return f"{prefix}{quote}{formatted}{quote}"

    new_open_tag = _ATTR_RE.sub(_replace_attr, open_tag)
    return svg_text[: tag_m.start()] + new_open_tag + svg_text[tag_m.end() :]


def render_svg_png(svg_text: str, width: int, height: int) -> bytes:
    """Render an SVG string to PNG bytes at the requested pixel dimensions."""
    if width <= 0 or height <= 0:
        raise ValueError(f"width and height must be positive, got ({width}, {height})")
    normalized_svg = _normalize_svg_root_size(svg_text)
    data = resvg_py.svg_to_bytes(
        svg_string=normalized_svg,
        width=int(width),
        height=int(height),
    )
    return bytes(data)


def _colorize_diff_heatmap(ref_rgb: np.ndarray, ren_rgb: np.ndarray) -> bytes:
    """Build a vivid RGB pixel-diff heatmap PNG blended with dimmed reference."""
    ref_f = ref_rgb.astype(np.float32)
    ren_f = ren_rgb.astype(np.float32)
    err = np.mean(np.abs(ref_f - ren_f), axis=2) / 255.0
    # Boost subtle differences slightly so small edge shifts remain visible.
    t = np.clip(np.power(err, 0.7), 0.0, 1.0)

    # 4-stop ramp: deep navy -> cyan -> yellow -> bright red.
    stops = np.array([0.0, 0.30, 0.65, 1.0], dtype=np.float32)
    colors = np.array(
        [
            [14.0, 20.0, 38.0],
            [20.0, 195.0, 230.0],
            [250.0, 220.0, 45.0],
            [245.0, 45.0, 45.0],
        ],
        dtype=np.float32,
    )

    heat = np.empty_like(ref_f)
    for ch in range(3):
        heat[..., ch] = np.interp(t, stops, colors[:, ch])

    # Keep faint grayscale context where error is near zero.
    gray = np.mean(ref_f, axis=2, keepdims=True)
    ctx = gray * 0.25
    alpha = np.clip(0.35 + 0.65 * t, 0.35, 1.0)[..., np.newaxis]
    blended = np.clip(ctx * (1.0 - alpha) + heat * alpha, 0.0, 255.0).astype(np.uint8)

    buf = io.BytesIO()
    Image.fromarray(blended).save(buf, format="PNG")
    return buf.getvalue()


def compare_raster_to_svg(
    image_path_or_bytes: str | Path | bytes | bytearray | Image.Image,
    svg_text: str,
) -> DiffResult:
    """Compare a raster image against an SVG rendered to the same dimensions."""
    ref_img = _load_image(image_path_or_bytes)
    width, height = ref_img.size

    rendered_png = render_svg_png(svg_text, width=width, height=height)
    with Image.open(io.BytesIO(rendered_png)) as ren_raw:
        ren_img = _flatten_to_rgb(ren_raw)
        if ren_img.size != ref_img.size:
            ren_img = ren_img.resize(ref_img.size, Image.Resampling.BILINEAR)

    ref_arr = np.asarray(ref_img, dtype=np.uint8)
    ren_arr = np.asarray(ren_img, dtype=np.uint8)

    diff = ref_arr.astype(np.float64) - ren_arr.astype(np.float64)
    mse = float(np.mean(diff * diff))

    min_dim = min(height, width)
    if min_dim < 7:
        win_size = min_dim if min_dim % 2 == 1 else max(1, min_dim - 1)
    else:
        win_size = 7

    if win_size >= 3:
        ssim_val = float(
            structural_similarity(
                ref_arr,
                ren_arr,
                channel_axis=2,
                data_range=255,
                win_size=win_size,
            )
        )
    else:
        # Degenerate 1-2px image fallback.
        ssim_val = float(max(-1.0, 1.0 - (mse / (255.0 * 255.0))))

    heatmap_png = _colorize_diff_heatmap(ref_arr, ren_arr)

    return DiffResult(
        ssim=max(-1.0, min(1.0, ssim_val)),
        mse=mse,
        heatmap_png=heatmap_png,
        rendered_png=rendered_png,
    )
