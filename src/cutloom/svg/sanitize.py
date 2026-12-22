"""SVG sanitizer for AI-generated and raw vector assets.

Repairs truncated XML, rewrites duplicate element IDs and references, removes
letterbox padding margins, strips optional full-canvas backgrounds, removes
``<clipPath>`` / ``<mask>`` tags, converts SVG shape primitives to ``<path>``,
and expands stroked paths into filled path outlines.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass
from typing import Iterable

from lxml import etree
from shapely.affinity import affine_transform
from shapely.geometry import LineString, LinearRing, MultiPolygon, Point, Polygon
from shapely.ops import unary_union
from shapely.validation import make_valid
from svgpathtools import Arc, CubicBezier, Line, Path as SvgPath, QuadraticBezier, parse_path

from cutloom.svg.text_outline import outline_text_elements

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XLINK_HREF = f"{{{XLINK_NS}}}href"

_NSMAP = {"svg": SVG_NS}

_URL_REF_RE = re.compile(r"""url\(\s*['"]?#([^)'"\s]+)['"]?\s*\)""")
_STYLE_DECL_RE = re.compile(r"([^:;]+):([^;]*)")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_SIMPLE_SEL_RE = re.compile(r"^(?P<tag>\*|[A-Za-z_][\w\-]*)?(?P<rest>(?:[.#][\w\-]+)*)$")
_CSS_TOKEN_RE = re.compile(r"([.#])([\w\-]+)")
_TRANSFORM_FN_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_BAD_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
_CODE_FENCE_RE = re.compile(r"```(?:svg|xml)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_USE_SKIP_ATTRS = frozenset({"href", XLINK_HREF, "x", "y", "width", "height", "transform", "id"})

_PRIMITIVE_TAGS = frozenset({"rect", "circle", "ellipse", "polygon", "polyline", "line"})
_NON_RENDERED_CONTAINERS = frozenset(
    {"defs", "clippath", "mask", "pattern", "marker", "symbol", "lineargradient", "radialgradient", "filter", "style", "metadata", "title", "desc"}
)
_URL_ATTRS = ("fill", "stroke", "filter", "mask", "clip-path", "marker-start", "marker-mid", "marker-end")
_INHERITED_PROPS = frozenset(
    {
        "fill",
        "fill-rule",
        "fill-opacity",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "stroke-opacity",
        "stroke-dasharray",
        "stroke-dashoffset",
        "color",
        "opacity",
    }
)
_STROKE_ATTRS = (
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "stroke-opacity",
    "stroke-dasharray",
    "stroke-dashoffset",
)
_PRIMITIVE_GEOM_ATTRS = frozenset(
    {"x", "y", "width", "height", "rx", "ry", "cx", "cy", "r", "points", "x1", "y1", "x2", "y2"}
)

_NAMED_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "dimgray": (105, 105, 105),
    "dimgrey": (105, 105, 105),
    "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169),
    "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211),
    "silver": (192, 192, 192),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
}

_CAP_STYLE_MAP = {"butt": 2, "round": 1, "square": 3}
_JOIN_STYLE_MAP = {"round": 1, "mitre": 2, "miter": 2, "bevel": 3}


@dataclass
class CropBox:
    """Inverse letterbox crop rectangle in SVG viewBox coordinates."""

    x: float
    y: float
    width: float
    height: float
    orig_w: int
    orig_h: int


@dataclass
class SanitizeReport:
    """Summary of transformations performed by :func:`sanitize_svg`."""

    duplicate_ids_fixed: int = 0
    clip_paths_removed: int = 0
    strokes_expanded: int = 0
    primitives_converted: int = 0
    xml_repaired: bool = False
    alpha_bg_dropped: bool = False
    clip_paths_applied: int = 0
    text_elements_outlined: int = 0
    filters_removed: int = 0
    patterns_flattened: int = 0
    embedded_images_found: int = 0
    warnings: tuple[str, ...] = ()


def compute_inverse_crop(
    orig_w: int,
    orig_h: int,
    pad_size: int = 2048,
    svg_size: int = 1024,
) -> CropBox:
    """Compute the SVG ``viewBox`` crop that undoes square letterbox padding.

    Matches ``PIL.ImageOps.pad(img, (pad_size, pad_size), color=(127, 127, 127))``
    mapped onto an ``svg_size x svg_size`` SVG coordinate system. For example,
    ``1200x600`` padded to ``2048x2048`` yields ``CropBox(0, 256, 1024, 512, 1200, 600)``.
    """
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError(f"orig_w and orig_h must be positive, got ({orig_w}, {orig_h})")
    if pad_size <= 0 or svg_size <= 0:
        raise ValueError(f"pad_size and svg_size must be positive, got ({pad_size}, {svg_size})")

    scale = min(pad_size / orig_w, pad_size / orig_h)
    new_w = orig_w * scale
    new_h = orig_h * scale
    pad_x = (pad_size - new_w) / 2.0
    pad_y = (pad_size - new_h) / 2.0
    ratio = svg_size / pad_size

    return CropBox(
        x=pad_x * ratio,
        y=pad_y * ratio,
        width=new_w * ratio,
        height=new_h * ratio,
        orig_w=int(orig_w),
        orig_h=int(orig_h),
    )


def _fmt_num(val: float) -> str:
    """Format a float cleanly without trailing ``.0`` or ``-0``."""
    rounded = round(val, 4)
    if abs(rounded) < 1e-9:
        return "0"
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:.4f}".rstrip("0").rstrip(".")


def _local_tag(el: etree._Element) -> str:
    """Return element local tag name without XML namespace prefix."""
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    if tag.startswith("{"):
        return tag.split("}", 1)[1]
    return tag


def _parse_float(value: str | None, default: float = 0.0) -> float:
    """Parse a leading numeric value from an SVG attribute (handles ``px`` etc.)."""
    if value is None:
        return default
    m = _NUMBER_RE.search(value.strip())
    if not m:
        return default
    try:
        return float(m.group(0))
    except ValueError:
        return default


def _parse_numbers(value: str | None) -> list[float]:
    """Extract all numeric values from an SVG attribute string."""
    if not value:
        return []
    return [float(m.group(0)) for m in _NUMBER_RE.finditer(value)]


def _parse_style(style_str: str | None) -> dict[str, str]:
    """Parse inline CSS style declarations into an ordered dict."""
    if not style_str:
        return {}
    out: dict[str, str] = {}
    for key, val in _STYLE_DECL_RE.findall(style_str):
        k = key.strip().lower()
        v = val.strip()
        if k:
            out[k] = v
    return out


def _serialize_style(style: dict[str, str]) -> str:
    """Serialize a style dict back to an inline CSS string."""
    return ";".join(f"{k}:{v}" for k, v in style.items() if v != "")


def _set_style_prop(el: etree._Element, prop: str, value: str | None) -> None:
    """Set or remove a property from an element's inline style."""
    style = _parse_style(el.get("style"))
    key = prop.lower()
    if value is None:
        style.pop(key, None)
    else:
        style[key] = value
    if style:
        el.set("style", _serialize_style(style))
    elif "style" in el.attrib:
        del el.attrib["style"]


def _get_own_prop(el: etree._Element, prop: str) -> str | None:
    """Get a presentation property defined directly on ``el`` (style overrides attr)."""
    style = _parse_style(el.get("style"))
    key = prop.lower()
    if key in style:
        return style[key]
    return el.get(prop)


def _get_effective_prop(el: etree._Element, prop: str, default: str | None = None) -> str | None:
    """Resolve a presentation property including ancestor inheritance."""
    cur: etree._Element | None = el
    can_inherit = prop.lower() in _INHERITED_PROPS
    while cur is not None:
        val = _get_own_prop(cur, prop)
        if val is not None and val.strip().lower() != "inherit":
            return val.strip()
        if not can_inherit:
            break
        cur = cur.getparent()
    return default


def _parse_rgb_color(color_str: str | None) -> tuple[int, int, int] | None:
    """Parse common SVG solid color strings into an ``(r, g, b)`` tuple."""
    if not color_str:
        return None
    s = color_str.strip().lower()
    if s in ("none", "transparent") or s.startswith("url("):
        return None
    if s in _NAMED_COLORS_RGB:
        return _NAMED_COLORS_RGB[s]
    if s.startswith("#"):
        hex_part = s[1:]
        if len(hex_part) == 3:
            try:
                return tuple(int(c * 2, 16) for c in hex_part)  # type: ignore[return-value]
            except ValueError:
                return None
        if len(hex_part) in (6, 8):
            try:
                return (int(hex_part[0:2], 16), int(hex_part[2:4], 16), int(hex_part[4:6], 16))
            except ValueError:
                return None
        return None
    m = re.match(r"rgba?\(\s*([^)]+)\)", s)
    if m:
        parts = [p.strip() for p in re.split(r"[\s,/]+", m.group(1).strip()) if p.strip()]
        if len(parts) >= 3:
            try:
                rgb: list[int] = []
                for part in parts[:3]:
                    if part.endswith("%"):
                        rgb.append(int(round(max(0.0, min(100.0, float(part[:-1]))) * 2.55)))
                    else:
                        rgb.append(int(round(max(0.0, min(255.0, float(part))))))
                return (rgb[0], rgb[1], rgb[2])
            except ValueError:
                return None
    return None


def _is_gray_letterbox_color(color_str: str | None, tol: int = 10) -> bool:
    """Return True if color matches the ``(127, 127, 127)`` letterbox padding gray."""
    rgb = _parse_rgb_color(color_str)
    if rgb is None:
        return False
    return all(abs(c - 127) <= tol for c in rgb)


def _is_invisible_paint(paint: str | None) -> bool:
    if paint is None:
        return True
    s = paint.strip().lower()
    return s in ("", "none", "transparent")


def _in_non_rendered_container(el: etree._Element) -> bool:
    cur = el.getparent()
    while cur is not None:
        if _local_tag(cur).lower() in _NON_RENDERED_CONTAINERS:
            return True
        cur = cur.getparent()
    return False


def _find_tag_end_quote_aware(text: str, start: int) -> int:
    """Return index of the closing unquoted ``>`` starting at ``text[start] == '<'``, or ``-1``."""
    n = len(text)
    if text.startswith("<!--", start):
        end = text.find("-->", start + 4)
        return -1 if end == -1 else end + 2
    if text.startswith("<![CDATA[", start):
        end = text.find("]]>", start + 9)
        return -1 if end == -1 else end + 2
    if text.startswith("<?", start):
        end = text.find("?>", start + 2)
        return -1 if end == -1 else end + 1

    in_quote: str | None = None
    i = start + 1
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
        elif ch in ('"', "'"):
            in_quote = ch
        elif ch == ">":
            return i
        i += 1
    return -1


def _repair_svg_text(raw: str) -> str:
    """Repair truncated or malformed SVG XML text using a quote-aware scanner."""
    text = raw.strip()
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match and "<svg" in fence_match.group(1).lower():
        text = fence_match.group(1).strip()

    svg_start = text.lower().find("<svg")
    if svg_start == -1:
        sanitized = _BAD_AMP_RE.sub("&amp;", text)
        return f'<svg xmlns="{SVG_NS}" viewBox="0 0 1024 1024">{sanitized}</svg>'

    text = text[svg_start:]

    # Scan tags with quote awareness so '>' inside quoted attributes cannot truncate a tag.
    stack: list[str] = []
    cut_at: int | None = None
    i = 0
    n = len(text)
    while i < n:
        lt = text.find("<", i)
        if lt == -1:
            break
        gt = _find_tag_end_quote_aware(text, lt)
        if gt == -1:
            cut_at = lt
            break
        token = text[lt : gt + 1]
        i = gt + 1
        if token.startswith(("<!--", "<?", "<!")):
            continue
        if token.startswith("</"):
            name_m = re.match(r"</([A-Za-z_][\w:.\-]*)", token)
            if not name_m:
                continue
            close_name = name_m.group(1)
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx] == close_name:
                    del stack[idx:]
                    break
        elif token[-2:-1] == "/":
            continue
        else:
            name_m = re.match(r"<([A-Za-z_][\w:.\-]*)", token)
            if name_m:
                stack.append(name_m.group(1))

    if cut_at is not None:
        text = text[:cut_at]

    text = _BAD_AMP_RE.sub("&amp;", text)

    if stack:
        text = text + "".join(f"</{tag}>" for tag in reversed(stack))

    return text


def _parse_or_repair_svg(svg_text: str) -> tuple[etree._Element, bool]:
    """Parse SVG XML strictly; fall back to structural repair if needed."""
    cleaned = svg_text.lstrip("\ufeff").strip()
    if not cleaned:
        return etree.Element(f"{{{SVG_NS}}}svg", nsmap={None: SVG_NS}, viewBox="0 0 1024 1024"), True

    strict_parser = etree.XMLParser(resolve_entities=False, recover=False, remove_comments=False)
    try:
        root = etree.fromstring(cleaned.encode("utf-8"), parser=strict_parser)
        if _local_tag(root).lower() == "svg":
            return root, False
    except etree.XMLSyntaxError:
        pass

    repaired_text = _repair_svg_text(cleaned)
    recover_parser = etree.XMLParser(resolve_entities=False, recover=True, remove_comments=False)
    try:
        root = etree.fromstring(repaired_text.encode("utf-8"), parser=recover_parser)
    except etree.XMLSyntaxError:
        root = None

    if root is None or _local_tag(root).lower() != "svg":
        root = etree.Element(f"{{{SVG_NS}}}svg", nsmap={None: SVG_NS}, viewBox="0 0 1024 1024")
    return root, True


def _ensure_svg_namespace(root: etree._Element) -> etree._Element:
    """Ensure root ``<svg>`` carries the standard SVG namespace."""
    if root.tag == "svg" and None not in root.nsmap:
        raw = etree.tostring(root, encoding="unicode")
        # Insert xmlns right after `<svg`
        raw = re.sub(r"<svg(?=\s|>)", f'<svg xmlns="{SVG_NS}"', raw, count=1)
        parser = etree.XMLParser(resolve_entities=False, recover=True)
        root = etree.fromstring(raw.encode("utf-8"), parser=parser)
    return root


def _rewrite_id_references(el: etree._Element, id_map: dict[str, str]) -> None:
    """Rewrite ``url(#id)``, ``href="#id"``, and ``xlink:href="#id"`` references."""
    if not id_map:
        return

    def _sub_url(match: re.Match[str]) -> str:
        ref = match.group(1)
        target = id_map.get(ref)
        if target is None:
            return match.group(0)
        return f"url(#{target})"

    for attr in _URL_ATTRS:
        val = el.get(attr)
        if val and "url(" in val:
            new_val = _URL_REF_RE.sub(_sub_url, val)
            if new_val != val:
                el.set(attr, new_val)

    style_val = el.get("style")
    if style_val and "url(" in style_val:
        new_style = _URL_REF_RE.sub(_sub_url, style_val)
        if new_style != style_val:
            el.set("style", new_style)

    for href_attr in ("href", XLINK_HREF):
        val = el.get(href_attr)
        if val and val.startswith("#"):
            ref = val[1:]
            target = id_map.get(ref)
            if target is not None:
                el.set(href_attr, f"#{target}")


def _fix_duplicate_ids(root: etree._Element) -> int:
    """Make all element ``id`` attributes unique and rewrite references.

    Uses document-order mapping so interleaved duplicate definitions (such as
    two ``<linearGradient id="g1">`` elements each followed by the shape that
    references ``url(#g1)``) preserve distinct fills without resvg dropping any.
    """
    existing_ids: set[str] = set()
    for el in root.iter():
        el_id = el.get("id")
        if el_id:
            existing_ids.add(el_id)

    seen_ids: set[str] = set()
    active_map: dict[str, str] = {}
    fixed = 0
    counters: dict[str, int] = {}

    for el in root.iter():
        # First rewrite references on this element using the latest active IDs
        # defined before it in document order.
        if active_map:
            _rewrite_id_references(el, active_map)

        el_id = el.get("id")
        if not el_id:
            continue

        if el_id not in seen_ids:
            seen_ids.add(el_id)
            continue

        # Allocate a globally unique replacement ID.
        idx = counters.get(el_id, 1)
        while True:
            candidate = f"{el_id}_dup{idx}"
            idx += 1
            if candidate not in existing_ids and candidate not in seen_ids:
                break
        counters[el_id] = idx

        el.set("id", candidate)
        existing_ids.add(candidate)
        seen_ids.add(candidate)
        # Inside <defs>, SVG/browsers/resvg use first-definition-wins for url(#id).
        # Only remap subsequent references for interleaved duplicates outside <defs>.
        in_defs = any(_local_tag(anc).lower() == "defs" for anc in el.iterancestors())
        if not in_defs:
            active_map[el_id] = candidate
        fixed += 1

    return fixed


def _get_viewbox(root: etree._Element) -> tuple[float, float, float, float]:
    """Read root SVG viewBox, falling back to width/height or ``0 0 1024 1024``."""
    vb_str = root.get("viewBox")
    if vb_str:
        nums = _parse_numbers(vb_str)
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return (nums[0], nums[1], nums[2], nums[3])
    w = _parse_float(root.get("width"), 1024.0)
    h = _parse_float(root.get("height"), 1024.0)
    if w <= 0:
        w = 1024.0
    if h <= 0:
        h = 1024.0
    return (0.0, 0.0, w, h)


def _rect_element_bounds(el: etree._Element, vb: tuple[float, float, float, float]) -> tuple[float, float, float, float] | None:
    """Return ``(x, y, w, h)`` for a ``<rect>`` or axis-aligned rectangular ``<path>``."""
    tag = _local_tag(el).lower()
    vb_x, vb_y, vb_w, vb_h = vb

    if tag == "rect":
        x = _parse_float(el.get("x"), 0.0)
        y = _parse_float(el.get("y"), 0.0)
        w_attr = el.get("width")
        h_attr = el.get("height")
        w = vb_w if (w_attr and w_attr.strip().endswith("%")) else _parse_float(w_attr, 0.0)
        h = vb_h if (h_attr and h_attr.strip().endswith("%")) else _parse_float(h_attr, 0.0)
        if w_attr and w_attr.strip().endswith("%"):
            w = vb_w * (_parse_float(w_attr, 100.0) / 100.0)
        if h_attr and h_attr.strip().endswith("%"):
            h = vb_h * (_parse_float(h_attr, 100.0) / 100.0)
        if w <= 0 or h <= 0:
            return None
        return (x, y, w, h)

    if tag == "path":
        d = el.get("d")
        if not d:
            return None
        try:
            sp = parse_path(d)
        except Exception:
            return None
        if not sp:
            return None
        try:
            xmin, xmax, ymin, ymax = sp.bbox()
        except Exception:
            return None
        w = xmax - xmin
        h = ymax - ymin
        if w <= 0 or h <= 0:
            return None
        # Only treat as a rectangle if it's made exclusively of straight lines and covers ~full bbox area.
        if not all(isinstance(seg, Line) for seg in sp):
            return None
        pts = [(seg.start.real, seg.start.imag) for seg in sp]
        if len(pts) < 4:
            return None
        try:
            poly = Polygon(pts)
        except Exception:
            return None
        if not poly.is_valid or poly.area < 0.95 * (w * h):
            return None
        return (float(xmin), float(ymin), float(w), float(h))

    return None


def _box_covers(inner: tuple[float, float, float, float], target: tuple[float, float, float, float], frac: float = 0.95) -> bool:
    """Return True if rectangle ``inner`` covers at least ``frac`` of ``target``."""
    ix, iy, iw, ih = inner
    tx, ty, tw, th = target
    ox = max(0.0, min(ix + iw, tx + tw) - max(ix, tx))
    oy = max(0.0, min(iy + ih, ty + th) - max(iy, ty))
    return (ox * oy) >= frac * (tw * th)


def _box_in_letterbox_margin(rect: tuple[float, float, float, float], crop: CropBox, tol: float = 2.0) -> bool:
    """Return True if ``rect`` lies essentially outside the active ``crop`` box."""
    rx, ry, rw, rh = rect
    cx, cy, cw, ch = crop.x, crop.y, crop.width, crop.height
    ox = max(0.0, min(rx + rw, cx + cw) - max(rx, cx))
    oy = max(0.0, min(ry + rh, cy + ch) - max(ry, cy))
    overlap = ox * oy
    area = rw * rh
    if area <= 0:
        return False
    # Entirely or almost entirely outside crop box (margin strip).
    return overlap <= max(tol * max(rw, rh), 0.02 * area)


def _strip_letterbox_and_background(
    root: etree._Element,
    vb: tuple[float, float, float, float],
    crop_box: CropBox | None,
    strip_bg: bool,
) -> bool:
    """Remove gray letterbox margin rects (if ``crop_box`` given) and optional bg rect."""
    dropped = False

    if crop_box is not None:
        to_remove: list[etree._Element] = []
        for el in root.iter():
            if el is root or _in_non_rendered_container(el):
                continue
            tag = _local_tag(el).lower()
            if tag not in ("rect", "path"):
                continue
            fill = _get_effective_prop(el, "fill", "#000000")
            if not _is_gray_letterbox_color(fill):
                continue
            bounds = _rect_element_bounds(el, vb)
            if bounds is None:
                continue
            if _box_covers(bounds, vb, frac=0.90) or _box_in_letterbox_margin(bounds, crop_box):
                to_remove.append(el)
        for el in to_remove:
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
                dropped = True

    if strip_bg:
        target_vb = (crop_box.x, crop_box.y, crop_box.width, crop_box.height) if crop_box is not None else vb
        # Walk direct children (and unwrap a single leading wrapper <g> if present).
        container = root
        children = [c for c in container if _local_tag(c).lower() not in _NON_RENDERED_CONTAINERS]
        while len(children) == 1 and _local_tag(children[0]).lower() == "g":
            container = children[0]
            children = [c for c in container if _local_tag(c).lower() not in _NON_RENDERED_CONTAINERS]

        for child in children:
            tag = _local_tag(child).lower()
            if tag not in ("rect", "path"):
                break
            fill = _get_effective_prop(child, "fill", "#000000")
            if _is_invisible_paint(fill):
                continue
            bounds = _rect_element_bounds(child, vb)
            if bounds is None:
                break
            if _box_covers(bounds, vb, frac=0.95) or _box_covers(bounds, target_vb, frac=0.95):
                parent = child.getparent()
                if parent is not None:
                    parent.remove(child)
                    dropped = True
            else:
                break

    return dropped


def _apply_affine(geom, mat: tuple[float, float, float, float, float, float]):
    """Apply SVG 2D affine matrix ``(a, b, c, d, e, f)`` to a Shapely geometry."""
    a, b, c, d, e, f = mat
    if abs(a - 1.0) < 1e-12 and abs(b) < 1e-12 and abs(c) < 1e-12 and abs(d - 1.0) < 1e-12 and abs(e) < 1e-12 and abs(f) < 1e-12:
        return geom
    # Shapely expects [a, c, b, d, e, f] for x' = a*x + c*y + e, y' = b*x + d*y + f.
    return affine_transform(geom, [a, c, b, d, e, f])


def _invert_affine(mat: tuple[float, float, float, float, float, float]) -> tuple[float, float, float, float, float, float] | None:
    """Invert an SVG 2D affine matrix ``(a, b, c, d, e, f)``, or ``None`` if singular."""
    a, b, c, d, e, f = mat
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    inv_det = 1.0 / det
    ia = d * inv_det
    ib = -b * inv_det
    ic = -c * inv_det
    id_ = a * inv_det
    ie = -(ia * e + ic * f)
    if_ = -(ib * e + id_ * f)
    return (ia, ib, ic, id_, ie, if_)


def _extract_polygonal(geom):
    """Extract only valid polygonal components from a Shapely geometry."""
    if geom is None or geom.is_empty:
        return Polygon()
    g = make_valid(geom) if not geom.is_valid else geom
    polys: list[Polygon] = []
    if isinstance(g, Polygon):
        if g.area > 1e-8:
            polys.append(g)
    elif isinstance(g, MultiPolygon):
        polys.extend(p for p in g.geoms if p.area > 1e-8)
    elif hasattr(g, "geoms"):
        for sub in g.geoms:
            if isinstance(sub, Polygon) and sub.area > 1e-8:
                polys.append(sub)
            elif isinstance(sub, MultiPolygon):
                polys.extend(p for p in sub.geoms if p.area > 1e-8)
    if not polys:
        return Polygon()
    return polys[0] if len(polys) == 1 else unary_union(polys)


def _path_d_to_shapely(d: str, fill_rule: str = "nonzero", scale_factor: float = 1.0):
    """Convert an SVG path ``d`` string into a Shapely polygonal geometry with holes."""
    try:
        sp = parse_path(d)
    except Exception:
        return Polygon()
    if len(sp) == 0:
        return Polygon()

    sub_polys: list[Polygon] = []
    for sub in sp.continuous_subpaths():
        pts = _dedupe_consecutive(_sample_subpath_points(sub, scale_factor=scale_factor))
        if len(pts) < 3:
            continue
        if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-6:
            pts.append(pts[0])
        if len(pts) < 4:
            continue
        try:
            poly = make_valid(Polygon(pts))
        except Exception:
            continue
        ep = _extract_polygonal(poly)
        if not ep.is_empty:
            if isinstance(ep, MultiPolygon):
                sub_polys.extend(p for p in ep.geoms if p.area > 1e-8)
            else:
                sub_polys.append(ep)

    if not sub_polys:
        return Polygon()
    if len(sub_polys) == 1:
        return sub_polys[0]

    rule = (fill_rule or "nonzero").strip().lower()
    if rule == "evenodd":
        acc = sub_polys[0]
        for p in sub_polys[1:]:
            acc = acc.symmetric_difference(p)
        return _extract_polygonal(acc)

    # Nonzero rule: compute ring containment with signed orientation.
    # For standard shapes/fonts where outer and inner rings have opposite winding,
    # subtract inner rings whose signed area opposes their smallest enclosing outer ring.
    items: list[tuple[Polygon, float]] = []
    for sub in sp.continuous_subpaths():
        pts = _dedupe_consecutive(_sample_subpath_points(sub, scale_factor=scale_factor))
        if len(pts) < 3:
            continue
        if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-6:
            pts.append(pts[0])
        if len(pts) < 4:
            continue
        signed = 0.0
        for i in range(len(pts) - 1):
            signed += pts[i][0] * pts[i + 1][1] - pts[i + 1][0] * pts[i][1]
        signed *= 0.5
        if abs(signed) <= 1e-8:
            continue
        try:
            ep = _extract_polygonal(Polygon(pts))
        except Exception:
            continue
        if not ep.is_empty:
            items.append((ep, signed))

    if not items:
        return _extract_polygonal(unary_union(sub_polys))

    # Sort largest area first so enclosing rings precede holes.
    items.sort(key=lambda t: t[0].area, reverse=True)
    # Build winding-based fill: check point inside each ring with signed winding.
    # Simple robust handling: XOR rings of opposite sign nested inside a parent.
    acc = items[0][0]
    acc_signs = [(items[0][0], 1 if items[0][1] > 0 else -1)]
    for poly, signed in items[1:]:
        sgn = 1 if signed > 0 else -1
        # Determine total winding of poly's representative point across already processed rings.
        rep = poly.representative_point()
        enclosing_sign = sum(rs for rp, rs in acc_signs if rp.contains(rep))
        if enclosing_sign == 0:
            acc = acc.union(poly)
        elif (enclosing_sign > 0 and sgn < 0) or (enclosing_sign < 0 and sgn > 0):
            # Opposite winding inside parent -> carve hole only when net winding reaches 0.
            if abs(enclosing_sign + sgn) == 0:
                acc = acc.difference(poly)
            else:
                acc = acc.union(poly)
        else:
            acc = acc.union(poly)
        acc_signs.append((poly, sgn))
    return _extract_polygonal(acc)


def _clip_element_local_geom(el: etree._Element, id_map: dict[str, etree._Element], visited: frozenset[str]):
    """Build local Shapely geometry from a ``<clipPath>`` child element."""
    tag = _local_tag(el).lower()
    if tag == "use":
        href = (el.get("href") or el.get(XLINK_HREF) or "").strip()
        if not href.startswith("#") or href[1:] in visited:
            return Polygon()
        target = id_map.get(href[1:])
        if target is None:
            return Polygon()
        geom = _clip_element_local_geom(target, id_map, visited | {href[1:]})
        tx = _parse_float(el.get("x"), 0.0)
        ty = _parse_float(el.get("y"), 0.0)
        tf = _parse_transform_matrix(el.get("transform"))
        if abs(tx) > 1e-9 or abs(ty) > 1e-9:
            tf = _mul_affine(tf, (1.0, 0.0, 0.0, 1.0, tx, ty))
        return _extract_polygonal(_apply_affine(geom, tf))

    if tag == "g":
        parts = []
        for child in el:
            cg = _clip_element_local_geom(child, id_map, visited)
            if not cg.is_empty:
                parts.append(cg)
        if not parts:
            return Polygon()
        return _extract_polygonal(_apply_affine(unary_union(parts), _parse_transform_matrix(el.get("transform"))))

    d = el.get("d") if tag == "path" else _primitive_to_d(el)
    if not d:
        return Polygon()
    rule = _get_effective_prop(el, "clip-rule") or _get_effective_prop(el, "fill-rule", "nonzero") or "nonzero"
    tf = _parse_transform_matrix(el.get("transform"))
    scale = max(math.hypot(tf[0], tf[1]), math.hypot(tf[2], tf[3]), 1e-4)
    geom = _path_d_to_shapely(d, rule, scale_factor=scale)
    return _extract_polygonal(_apply_affine(geom, tf))


def _build_clip_geometry(
    clip_el: etree._Element,
    id_map: dict[str, etree._Element],
) -> tuple[object, str]:
    """Return ``(clip_polygon, clipPathUnits)`` for a ``<clipPath>`` element."""
    units = (clip_el.get("clipPathUnits") or "userSpaceOnUse").strip()
    parts = []
    for child in clip_el:
        g = _clip_element_local_geom(child, id_map, frozenset())
        if not g.is_empty:
            parts.append(g)
    if not parts:
        return Polygon(), units
    merged = _extract_polygonal(unary_union(parts))
    tf = _parse_transform_matrix(clip_el.get("transform"))
    return _extract_polygonal(_apply_affine(merged, tf)), units


def _extract_url_ref_id(attr_val: str | None) -> str | None:
    if not attr_val:
        return None
    m = _URL_REF_RE.search(attr_val)
    return m.group(1) if m else None


def _compute_subtree_bbox_in_local(el: etree._Element, rel_mat: tuple[float, float, float, float, float, float]):
    """Compute union bounding box of descendant paths in ``el``'s local space."""
    geoms = []
    for child in el.iter():
        if _local_tag(child).lower() != "path":
            continue
        d = child.get("d")
        if not d:
            continue
        # Compute transform relative to `el`.
        chain: list[etree._Element] = []
        cur: etree._Element | None = child
        while cur is not None and cur is not el:
            chain.append(cur)
            cur = cur.getparent()
        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        for node in reversed(chain):
            tf = node.get("transform")
            if tf:
                m = _mul_affine(m, _parse_transform_matrix(tf))
        g = _path_d_to_shapely(d, _get_effective_prop(child, "fill-rule", "nonzero") or "nonzero")
        if not g.is_empty:
            geoms.append(_apply_affine(g, m))
    if not geoms:
        return None
    u = unary_union(geoms)
    return None if u.is_empty else u.bounds


def _remove_clips_and_masks(root: etree._Element) -> tuple[int, int, list[str]]:
    """Geometrically intersect ``<clipPath>`` targets, then remove clips and masks.

    Returns ``(clips_and_masks_removed, clip_intersections_applied, warnings)``.
    """
    id_map: dict[str, etree._Element] = {}
    clip_defs: dict[str, tuple[object, str]] = {}
    for el in root.iter():
        el_id = el.get("id")
        if el_id and el_id not in id_map:
            id_map[el_id] = el
    for el in root.iter():
        if _local_tag(el).lower() == "clippath":
            cid = el.get("id")
            if cid:
                clip_defs[cid] = _build_clip_geometry(el, id_map)

    applied = 0
    warnings: list[str] = []

    def _walk(
        node: etree._Element,
        parent_mat: tuple[float, float, float, float, float, float],
        active_clip_world,
    ) -> None:
        nonlocal applied
        tag = _local_tag(node).lower()
        if tag in _NON_RENDERED_CONTAINERS:
            return

        node_mat = _mul_affine(parent_mat, _parse_transform_matrix(node.get("transform")))
        clip_world = active_clip_world

        clip_attr = _get_own_prop(node, "clip-path")
        clip_id = _extract_url_ref_id(clip_attr)
        if clip_id and clip_id in clip_defs:
            clip_local, units = clip_defs[clip_id]
            if not clip_local.is_empty:
                if units == "objectBoundingBox":
                    bbox = _compute_subtree_bbox_in_local(node, node_mat)
                    if bbox is not None:
                        minx, miny, maxx, maxy = bbox
                        bw = maxx - minx
                        bh = maxy - miny
                        if bw > 0 and bh > 0:
                            scaled_clip = _apply_affine(clip_local, (bw, 0.0, 0.0, bh, minx, miny))
                            new_clip_w = _extract_polygonal(_apply_affine(scaled_clip, node_mat))
                        else:
                            new_clip_w = Polygon()
                    else:
                        new_clip_w = Polygon()
                else:
                    new_clip_w = _extract_polygonal(_apply_affine(clip_local, node_mat))

                if clip_world is None:
                    clip_world = new_clip_w
                else:
                    clip_world = _extract_polygonal(clip_world.intersection(new_clip_w))

        if tag == "path" and clip_world is not None:
            d = node.get("d")
            if d:
                scale = max(math.hypot(node_mat[0], node_mat[1]), math.hypot(node_mat[2], node_mat[3]), 1e-4)
                fill_rule = _get_effective_prop(node, "fill-rule", "nonzero") or "nonzero"
                target_local = _path_d_to_shapely(d, fill_rule, scale_factor=scale)
                if not target_local.is_empty:
                    target_world = _extract_polygonal(_apply_affine(target_local, node_mat))
                    if clip_world.is_empty:
                        clipped_world = Polygon()
                    else:
                        clipped_world = _extract_polygonal(target_world.intersection(clip_world))
                    applied += 1
                    if clipped_world.is_empty:
                        parent = node.getparent()
                        if parent is not None:
                            parent.remove(node)
                        return
                    inv_mat = _invert_affine(node_mat)
                    if inv_mat is not None:
                        clipped_local = _extract_polygonal(_apply_affine(clipped_world, inv_mat))
                        new_d = _geometry_to_path_d(clipped_local)
                        if new_d:
                            node.set("d", new_d)
                            node.set("fill-rule", "evenodd")
                            _set_style_prop(node, "fill-rule", None)
                    else:
                        parent = node.getparent()
                        if parent is not None:
                            parent.remove(node)
                        return
            return

        for child in list(node):
            _walk(child, node_mat, clip_world)

    _walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), None)

    removed = 0
    masks_removed = 0
    to_remove: list[etree._Element] = []
    for el in root.iter():
        tag = _local_tag(el).lower()
        if tag in ("clippath", "mask"):
            to_remove.append(el)
            if tag == "mask":
                masks_removed += 1

    for el in to_remove:
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
            removed += 1

    if masks_removed > 0:
        warnings.append(f"Removed {masks_removed} <mask> element(s); raster/luminance masks are not geometrically applied.")

    # Strip clip-path / mask attributes and style declarations everywhere.
    for el in root.iter():
        for attr in ("clip-path", "mask"):
            if attr in el.attrib:
                del el.attrib[attr]
            _set_style_prop(el, attr, None)

    # Remove empty <defs> left behind.
    for el in list(root.iter()):
        if _local_tag(el).lower() == "defs" and len(el) == 0 and not (el.text and el.text.strip()):
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)

    return removed, applied, warnings


def _flatten_filters_patterns_and_check_images(
    root: etree._Element,
) -> tuple[int, int, int, list[str]]:
    """Strip ``<filter>``, flatten ``<pattern>`` to representative solid fills, and flag ``<image>``."""
    warnings: list[str] = []

    # 1. Filters.
    filters = [el for el in list(root.iter()) if _local_tag(el).lower() == "filter"]
    filters_removed = len(filters)
    for f_el in filters:
        parent = f_el.getparent()
        if parent is not None:
            parent.remove(f_el)
    for el in root.iter():
        if "filter" in el.attrib:
            del el.attrib["filter"]
        _set_style_prop(el, "filter", None)
    if filters_removed > 0:
        warnings.append(f"Removed {filters_removed} <filter> element(s); filter effects are unsupported for cutting.")

    # 2. Patterns -> replace url(#pattern_id) with first solid child color.
    pattern_colors: dict[str, str] = {}
    patterns = [el for el in list(root.iter()) if _local_tag(el).lower() == "pattern"]
    patterns_flattened = len(patterns)
    for p_el in patterns:
        pid = p_el.get("id")
        rep_color = "none"
        for child in p_el.iter():
            if child is p_el:
                continue
            cf = _get_own_prop(child, "fill")
            rgb = _parse_rgb_color(cf)
            if rgb is not None:
                rep_color = f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
                break
        if pid:
            pattern_colors[pid] = rep_color
        parent = p_el.getparent()
        if parent is not None:
            parent.remove(p_el)

    if pattern_colors:
        def _sub_pattern(m: re.Match[str]) -> str:
            ref = m.group(1)
            return pattern_colors.get(ref, m.group(0))

        for el in root.iter():
            for attr in ("fill", "stroke"):
                val = el.get(attr)
                if val and "url(" in val:
                    new_val = _URL_REF_RE.sub(_sub_pattern, val)
                    if new_val != val:
                        el.set(attr, new_val)
            style_val = el.get("style")
            if style_val and "url(" in style_val:
                new_style = _URL_REF_RE.sub(_sub_pattern, style_val)
                if new_style != style_val:
                    el.set("style", new_style)
    if patterns_flattened > 0:
        warnings.append(
            f"Flattened {patterns_flattened} <pattern> element(s) to representative solid colors."
        )

    # 3. Embedded raster <image> detection (outside <defs>/<pattern>).
    embedded_images = sum(
        1
        for el in root.iter()
        if _local_tag(el).lower() == "image" and not _in_non_rendered_container(el)
    )
    if embedded_images > 0:
        warnings.append(
            f"Found {embedded_images} embedded raster <image> element(s); vectorize them before cutting."
        )

    return filters_removed, patterns_flattened, embedded_images, warnings


def _parse_stop_offset(raw: str | None) -> float:
    if not raw:
        return 0.0
    s = raw.strip()
    if s.endswith("%"):
        return max(0.0, min(1.0, _parse_float(s[:-1], 0.0) / 100.0))
    return max(0.0, min(1.0, _parse_float(s, 0.0)))


def _parse_grad_coord(raw: str | None, default: float) -> float:
    if not raw:
        return default
    s = raw.strip()
    if s.endswith("%"):
        return _parse_float(s[:-1], default * 100.0) / 100.0
    return _parse_float(s, default)


def extract_gradient_defs(svg_text: str) -> dict[str, dict]:
    """Extract ``<linearGradient>`` and ``<radialGradient>`` definitions and stops.

    Resolves ``href`` / ``xlink:href`` inheritance chains. Returns a dict keyed
    by gradient ``id`` containing ``type``, ``units``, geometry coords, and
    sorted ``stops`` tuples ``(offset, color_hex, opacity)``.
    """
    root, _ = _parse_or_repair_svg(svg_text)
    raw_grads: dict[str, etree._Element] = {}
    for el in root.iter():
        tag = _local_tag(el).lower()
        if tag in ("lineargradient", "radialgradient"):
            gid = el.get("id")
            if gid and gid not in raw_grads:
                raw_grads[gid] = el

    def _resolve_chain(gid: str) -> list[etree._Element]:
        chain: list[etree._Element] = []
        seen: set[str] = set()
        cur_id: str | None = gid
        while cur_id and cur_id in raw_grads and cur_id not in seen:
            seen.add(cur_id)
            el = raw_grads[cur_id]
            chain.append(el)
            href = (el.get("href") or el.get(XLINK_HREF) or "").strip()
            cur_id = href[1:] if href.startswith("#") else None
        return chain

    result: dict[str, dict] = {}
    for gid, el in raw_grads.items():
        chain = _resolve_chain(gid)
        tag = _local_tag(el).lower()
        gtype = "radial" if tag == "radialgradient" else "linear"

        def _get_attr(name: str) -> str | None:
            for node in chain:
                val = node.get(name)
                if val is not None:
                    return val
            return None

        stops: list[tuple[float, str, float]] = []
        for node in chain:
            child_stops = [c for c in node if _local_tag(c).lower() == "stop"]
            if child_stops:
                for st in child_stops:
                    off = _parse_stop_offset(st.get("offset"))
                    color_raw = _get_own_prop(st, "stop-color") or "#000000"
                    rgb = _parse_rgb_color(color_raw) or (0, 0, 0)
                    op = max(0.0, min(1.0, _parse_float(_get_own_prop(st, "stop-opacity"), 1.0)))
                    stops.append((off, f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}", op))
                break

        stops.sort(key=lambda item: item[0])
        units = (_get_attr("gradientUnits") or "objectBoundingBox").strip()

        if gtype == "radial":
            info: dict = {
                "type": "radial",
                "units": units,
                "cx": _parse_grad_coord(_get_attr("cx"), 0.5),
                "cy": _parse_grad_coord(_get_attr("cy"), 0.5),
                "r": _parse_grad_coord(_get_attr("r"), 0.5),
                "stops": stops,
            }
        else:
            info = {
                "type": "linear",
                "units": units,
                "x1": _parse_grad_coord(_get_attr("x1"), 0.0),
                "y1": _parse_grad_coord(_get_attr("y1"), 0.0),
                "x2": _parse_grad_coord(_get_attr("x2"), 1.0),
                "y2": _parse_grad_coord(_get_attr("y2"), 0.0),
                "stops": stops,
            }
        tf = _get_attr("gradientTransform")
        if tf:
            info["gradientTransform"] = tf
        result[gid] = info

    return result


def _primitive_to_d(el: etree._Element) -> str | None:
    """Convert an SVG basic shape primitive into an equivalent ``d`` path string."""
    tag = _local_tag(el).lower()

    if tag == "rect":
        x = _parse_float(el.get("x"), 0.0)
        y = _parse_float(el.get("y"), 0.0)
        w = _parse_float(el.get("width"), 0.0)
        h = _parse_float(el.get("height"), 0.0)
        if w <= 0 or h <= 0:
            return None
        rx_raw = el.get("rx")
        ry_raw = el.get("ry")
        rx = _parse_float(rx_raw, 0.0) if rx_raw is not None else 0.0
        ry = _parse_float(ry_raw, 0.0) if ry_raw is not None else 0.0
        if rx_raw is not None and ry_raw is None:
            ry = rx
        elif ry_raw is not None and rx_raw is None:
            rx = ry
        rx = max(0.0, min(rx, w / 2.0))
        ry = max(0.0, min(ry, h / 2.0))
        if rx == 0.0 or ry == 0.0:
            return (
                f"M {_fmt_num(x)} {_fmt_num(y)} "
                f"L {_fmt_num(x + w)} {_fmt_num(y)} "
                f"L {_fmt_num(x + w)} {_fmt_num(y + h)} "
                f"L {_fmt_num(x)} {_fmt_num(y + h)} Z"
            )
        return (
            f"M {_fmt_num(x + rx)} {_fmt_num(y)} "
            f"L {_fmt_num(x + w - rx)} {_fmt_num(y)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 0 1 {_fmt_num(x + w)} {_fmt_num(y + ry)} "
            f"L {_fmt_num(x + w)} {_fmt_num(y + h - ry)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 0 1 {_fmt_num(x + w - rx)} {_fmt_num(y + h)} "
            f"L {_fmt_num(x + rx)} {_fmt_num(y + h)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 0 1 {_fmt_num(x)} {_fmt_num(y + h - ry)} "
            f"L {_fmt_num(x)} {_fmt_num(y + ry)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 0 1 {_fmt_num(x + rx)} {_fmt_num(y)} Z"
        )

    if tag == "circle":
        cx = _parse_float(el.get("cx"), 0.0)
        cy = _parse_float(el.get("cy"), 0.0)
        r = _parse_float(el.get("r"), 0.0)
        if r <= 0:
            return None
        return (
            f"M {_fmt_num(cx - r)} {_fmt_num(cy)} "
            f"A {_fmt_num(r)} {_fmt_num(r)} 0 1 0 {_fmt_num(cx + r)} {_fmt_num(cy)} "
            f"A {_fmt_num(r)} {_fmt_num(r)} 0 1 0 {_fmt_num(cx - r)} {_fmt_num(cy)} Z"
        )

    if tag == "ellipse":
        cx = _parse_float(el.get("cx"), 0.0)
        cy = _parse_float(el.get("cy"), 0.0)
        rx = _parse_float(el.get("rx"), 0.0)
        ry = _parse_float(el.get("ry"), 0.0)
        if rx <= 0 or ry <= 0:
            return None
        return (
            f"M {_fmt_num(cx - rx)} {_fmt_num(cy)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 1 0 {_fmt_num(cx + rx)} {_fmt_num(cy)} "
            f"A {_fmt_num(rx)} {_fmt_num(ry)} 0 1 0 {_fmt_num(cx - rx)} {_fmt_num(cy)} Z"
        )

    if tag in ("polygon", "polyline"):
        nums = _parse_numbers(el.get("points"))
        if len(nums) < 4:
            return None
        pairs = list(zip(nums[0::2], nums[1::2]))
        cmds = [f"M {_fmt_num(pairs[0][0])} {_fmt_num(pairs[0][1])}"]
        for px, py in pairs[1:]:
            cmds.append(f"L {_fmt_num(px)} {_fmt_num(py)}")
        if tag == "polygon":
            cmds.append("Z")
        return " ".join(cmds)

    if tag == "line":
        x1 = _parse_float(el.get("x1"), 0.0)
        y1 = _parse_float(el.get("y1"), 0.0)
        x2 = _parse_float(el.get("x2"), 0.0)
        y2 = _parse_float(el.get("y2"), 0.0)
        return f"M {_fmt_num(x1)} {_fmt_num(y1)} L {_fmt_num(x2)} {_fmt_num(y2)}"

    return None


def _convert_primitives_to_paths(root: etree._Element) -> int:
    """Convert ``<rect>``, ``<circle>``, ``<ellipse>``, ``<polygon>``, ``<polyline>``, ``<line>`` to ``<path>``."""
    converted = 0
    targets = [
        el
        for el in root.iter()
        if _local_tag(el).lower() in _PRIMITIVE_TAGS and not _in_non_rendered_container(el)
    ]

    for el in targets:
        parent = el.getparent()
        if parent is None:
            continue
        d = _primitive_to_d(el)
        if d is None:
            parent.remove(el)
            converted += 1
            continue

        # Preserve namespace if element is namespaced.
        if isinstance(el.tag, str) and el.tag.startswith("{"):
            ns = el.tag.split("}", 1)[0] + "}"
            new_tag = f"{ns}path"
        else:
            new_tag = "path"

        path_el = etree.Element(new_tag)
        for k, v in el.attrib.items():
            if k not in _PRIMITIVE_GEOM_ATTRS:
                path_el.set(k, v)
        if _local_tag(el).lower() == "line":
            path_el.set("fill", "none")
            _set_style_prop(path_el, "fill", None)
        path_el.set("d", d)
        path_el.tail = el.tail

        idx = parent.index(el)
        parent.remove(el)
        parent.insert(idx, path_el)
        converted += 1

    return converted


def _parse_css_rules(css_text: str) -> list[tuple[str, dict[str, str], int]]:
    """Parse simple CSS rule blocks, skipping comments and ``@`` at-rules."""
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    rules: list[tuple[str, dict[str, str], int]] = []
    order = 0
    i = 0
    n = len(cleaned)
    while i < n:
        brace = cleaned.find("{", i)
        if brace == -1:
            break
        selector_blob = cleaned[i:brace].strip()
        # Match balanced closing brace so @media / @keyframes blocks are skipped cleanly.
        depth = 1
        j = brace + 1
        while j < n and depth > 0:
            if cleaned[j] == "{":
                depth += 1
            elif cleaned[j] == "}":
                depth -= 1
            j += 1
        body = cleaned[brace + 1 : j - 1] if depth == 0 else cleaned[brace + 1 :]
        i = j

        if not selector_blob or selector_blob.startswith("@"):
            continue
        decls = _parse_style(body)
        if not decls:
            continue
        for raw_sel in selector_blob.split(","):
            sel = raw_sel.strip()
            if sel:
                rules.append((sel, decls, order))
                order += 1
    return rules


def _match_simple_selector(el: etree._Element, part: str) -> tuple[int, int, int] | None:
    """Match a single simple selector (tag, ``#id``, ``.class``) and return specificity."""
    m = _CSS_SIMPLE_SEL_RE.match(part.strip())
    if not m:
        return None
    tag_sel = m.group("tag")
    rest = m.group("rest") or ""
    if tag_sel is None and not rest:
        return None

    ids = 0
    classes = 0
    tags = 0

    if tag_sel and tag_sel != "*":
        if _local_tag(el).lower() != tag_sel.lower():
            return None
        tags = 1

    el_id = el.get("id")
    el_classes = set((el.get("class") or "").split())

    for kind, name in _CSS_TOKEN_RE.findall(rest):
        if kind == "#":
            if el_id != name:
                return None
            ids += 1
        else:
            if name not in el_classes:
                return None
            classes += 1

    return (ids, classes, tags)


def _selector_specificity(el: etree._Element, selector: str) -> tuple[int, int, int] | None:
    """Match a selector with optional descendant/child combinators against ``el``."""
    tokens = selector.replace(">", " > ").split()
    if not tokens:
        return None
    # Right-to-left matching.
    total_ids = total_classes = total_tags = 0
    idx = len(tokens) - 1
    spec = _match_simple_selector(el, tokens[idx])
    if spec is None:
        return None
    total_ids += spec[0]
    total_classes += spec[1]
    total_tags += spec[2]
    idx -= 1

    cur = el.getparent()
    while idx >= 0:
        direct_child = False
        if tokens[idx] == ">":
            direct_child = True
            idx -= 1
            if idx < 0:
                return None
        part = tokens[idx]
        idx -= 1

        if direct_child:
            if cur is None:
                return None
            spec = _match_simple_selector(cur, part)
            if spec is None:
                return None
            total_ids += spec[0]
            total_classes += spec[1]
            total_tags += spec[2]
            cur = cur.getparent()
        else:
            matched = False
            while cur is not None:
                spec = _match_simple_selector(cur, part)
                if spec is not None:
                    total_ids += spec[0]
                    total_classes += spec[1]
                    total_tags += spec[2]
                    cur = cur.getparent()
                    matched = True
                    break
                cur = cur.getparent()
            if not matched:
                return None

    return (total_ids, total_classes, total_tags)


def _inline_css_styles(root: etree._Element) -> None:
    """Inline ``<style>`` CSS rules onto matching elements and remove ``<style>`` tags."""
    style_els = [el for el in root.iter() if _local_tag(el).lower() == "style"]
    if not style_els:
        return

    rules: list[tuple[str, dict[str, str], int]] = []
    offset = 0
    for style_el in style_els:
        css = "".join(style_el.itertext())
        if css.strip():
            for sel, decls, order in _parse_css_rules(css):
                rules.append((sel, decls, offset + order))
            offset += len(rules) + 1
        parent = style_el.getparent()
        if parent is not None:
            parent.remove(style_el)

    if not rules:
        return

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        matched: list[tuple[tuple[int, int, int, int], dict[str, str]]] = []
        for sel, decls, order in rules:
            spec = _selector_specificity(el, sel)
            if spec is not None:
                matched.append(((spec[0], spec[1], spec[2], order), decls))
        if not matched:
            continue

        matched.sort(key=lambda item: item[0])
        merged: dict[str, str] = {}
        for _, decls in matched:
            merged.update(decls)

        # Inline style attribute always overrides <style> sheet rules.
        existing = _parse_style(el.get("style"))
        merged.update(existing)
        if merged:
            el.set("style", _serialize_style(merged))


def _expand_use_elements(root: etree._Element) -> None:
    """Expand rendered ``<use href="#...">`` elements into concrete cloned geometry."""
    id_map: dict[str, etree._Element] = {}
    for el in root.iter():
        el_id = el.get("id")
        if el_id and el_id not in id_map:
            id_map[el_id] = el

    if not id_map:
        return

    def _strip_ids(node: etree._Element) -> None:
        for item in node.iter():
            if "id" in item.attrib:
                del item.attrib["id"]

    def _expand_one(use_el: etree._Element, visited: frozenset[str], depth: int) -> None:
        parent = use_el.getparent()
        if parent is None:
            return
        href = (use_el.get("href") or use_el.get(XLINK_HREF) or "").strip()
        if not href.startswith("#") or depth >= 16:
            parent.remove(use_el)
            return
        ref_id = href[1:]
        if ref_id in visited:
            parent.remove(use_el)
            return
        target = id_map.get(ref_id)
        if target is None or _local_tag(target).lower() in _NON_RENDERED_CONTAINERS - {"symbol"}:
            parent.remove(use_el)
            return

        # Build wrapper <g> applying <use> transform, x/y offset, and presentation attrs.
        if isinstance(use_el.tag, str) and use_el.tag.startswith("{"):
            ns = use_el.tag.split("}", 1)[0] + "}"
            g_tag = f"{ns}g"
        else:
            g_tag = "g"
        wrapper = etree.Element(g_tag)

        transforms: list[str] = []
        base_tf = (use_el.get("transform") or "").strip()
        if base_tf:
            transforms.append(base_tf)
        ux = _parse_float(use_el.get("x"), 0.0)
        uy = _parse_float(use_el.get("y"), 0.0)
        if abs(ux) > 1e-9 or abs(uy) > 1e-9:
            transforms.append(f"translate({_fmt_num(ux)} {_fmt_num(uy)})")
        if transforms:
            wrapper.set("transform", " ".join(transforms))

        for k, v in use_el.attrib.items():
            if k not in _USE_SKIP_ATTRS:
                wrapper.set(k, v)
        use_id = use_el.get("id")
        if use_id:
            wrapper.set("id", use_id)

        cloned = copy.deepcopy(target)
        _strip_ids(cloned)
        if _local_tag(cloned).lower() == "symbol":
            sym_g = etree.Element(g_tag)
            for k, v in cloned.attrib.items():
                if k not in ("viewBox", "preserveAspectRatio", "x", "y", "width", "height"):
                    sym_g.set(k, v)
            for child in list(cloned):
                sym_g.append(child)
            cloned = sym_g
        wrapper.append(cloned)
        wrapper.tail = use_el.tail

        idx = parent.index(use_el)
        parent.remove(use_el)
        parent.insert(idx, wrapper)

        nested_uses = [el for el in wrapper.iter() if _local_tag(el).lower() == "use"]
        for nested in nested_uses:
            _expand_one(nested, visited | {ref_id}, depth + 1)

    top_uses = [
        el
        for el in root.iter()
        if _local_tag(el).lower() == "use" and not _in_non_rendered_container(el)
    ]
    for use_el in top_uses:
        if use_el.getparent() is not None:
            _expand_one(use_el, frozenset(), 0)


def _mul_affine(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _parse_transform_matrix(transform_str: str | None) -> tuple[float, float, float, float, float, float]:
    """Parse an SVG transform list into a 2D affine matrix ``(a, b, c, d, e, f)``."""
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not transform_str:
        return mat
    for fn, args_str in _TRANSFORM_FN_RE.findall(transform_str):
        nums = _parse_numbers(args_str)
        kind = fn.strip().lower()
        cur: tuple[float, float, float, float, float, float] | None = None
        if kind == "matrix" and len(nums) >= 6:
            cur = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif kind == "translate" and len(nums) >= 1:
            cur = (1.0, 0.0, 0.0, 1.0, nums[0], nums[1] if len(nums) > 1 else 0.0)
        elif kind == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            cur = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif kind == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cos_a, sin_a = math.cos(rad), math.sin(rad)
            rot = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                cur = _mul_affine(_mul_affine((1.0, 0.0, 0.0, 1.0, cx, cy), rot), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                cur = rot
        elif kind == "skewx" and len(nums) >= 1:
            cur = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif kind == "skewy" and len(nums) >= 1:
            cur = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        if cur is not None:
            mat = _mul_affine(mat, cur)
    return mat


def _effective_scale(el: etree._Element) -> float:
    """Estimate maximum linear scale factor across ``el`` and its ancestors."""
    chain: list[etree._Element] = []
    cur: etree._Element | None = el
    while cur is not None:
        chain.append(cur)
        cur = cur.getparent()
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for node in reversed(chain):
        tf = node.get("transform")
        if tf:
            mat = _mul_affine(mat, _parse_transform_matrix(tf))
    a, b, c, d, _, _ = mat
    scale = max(math.hypot(a, b), math.hypot(c, d))
    return max(scale, 1e-4)


def _sample_subpath_points(subpath: SvgPath, scale_factor: float = 1.0) -> list[tuple[float, float]]:
    """Sample an svgpathtools continuous subpath into polyline coordinates."""
    pts: list[tuple[float, float]] = []
    eff_scale = max(scale_factor, 1e-4)
    for seg in subpath:
        if isinstance(seg, Line):
            if not pts:
                pts.append((float(seg.start.real), float(seg.start.imag)))
            pts.append((float(seg.end.real), float(seg.end.imag)))
        elif isinstance(seg, (CubicBezier, QuadraticBezier, Arc)):
            try:
                seg_len = seg.length(error=1e-2)
            except Exception:
                seg_len = abs(seg.end - seg.start)
            steps = max(24, min(512, int(math.ceil((seg_len * eff_scale) / 1.5))))
            start_i = 0 if not pts else 1
            for i in range(start_i, steps + 1):
                pt = seg.point(i / steps)
                pts.append((float(pt.real), float(pt.imag)))
        else:
            if not pts:
                pts.append((float(seg.start.real), float(seg.start.imag)))
            pts.append((float(seg.end.real), float(seg.end.imag)))
    return pts


def _dedupe_consecutive(pts: list[tuple[float, float]], eps: float = 1e-6) -> list[tuple[float, float]]:
    if not pts:
        return []
    out = [pts[0]]
    for px, py in pts[1:]:
        lx, ly = out[-1]
        if math.hypot(px - lx, py - ly) > eps:
            out.append((px, py))
    return out


def _ring_to_d(coords: Iterable[tuple[float, float]]) -> str:
    pts = list(coords)
    if len(pts) < 3:
        return ""
    # Drop repeated closing vertex because Z closes it.
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) < 3:
        return ""
    cmds = [f"M {_fmt_num(pts[0][0])} {_fmt_num(pts[0][1])}"]
    for x, y in pts[1:]:
        cmds.append(f"L {_fmt_num(x)} {_fmt_num(y)}")
    cmds.append("Z")
    return " ".join(cmds)


def _geometry_to_path_d(geom) -> str:
    """Serialize a Shapely Polygon/MultiPolygon into an SVG path ``d`` string."""
    parts: list[str] = []
    if isinstance(geom, Polygon):
        polys = [geom]
    elif isinstance(geom, MultiPolygon):
        polys = list(geom.geoms)
    elif hasattr(geom, "geoms"):
        polys = [g for g in geom.geoms if isinstance(g, Polygon)]
    else:
        return ""

    for poly in polys:
        if poly.is_empty or poly.area <= 1e-8:
            continue
        ext_d = _ring_to_d(poly.exterior.coords)
        if ext_d:
            parts.append(ext_d)
        for interior in poly.interiors:
            int_d = _ring_to_d(interior.coords)
            if int_d:
                parts.append(int_d)
    return " ".join(parts)


def _expand_stroke_geometry(
    d: str,
    stroke_width: float,
    linecap: str,
    linejoin: str,
    miterlimit: float,
    scale_factor: float = 1.0,
) -> str | None:
    """Expand an SVG path stroke into a filled outline ``d`` string via Shapely."""
    try:
        sp = parse_path(d)
    except Exception:
        return None
    if len(sp) == 0:
        return None

    half_w = stroke_width / 2.0
    cap_style = _CAP_STYLE_MAP.get(linecap.strip().lower(), 2)
    join_style = _JOIN_STYLE_MAP.get(linejoin.strip().lower(), 2)

    buffered_parts = []
    for sub in sp.continuous_subpaths():
        pts = _dedupe_consecutive(_sample_subpath_points(sub, scale_factor=scale_factor))
        if len(pts) < 2:
            if len(pts) == 1 and cap_style == 1:
                buffered_parts.append(Point(pts[0]).buffer(half_w, quad_segs=16))
            continue
        is_closed = sub.isclosed() or (
            len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-3
        )
        if is_closed and len(pts) >= 4:
            geom_src = LinearRing(pts)
        else:
            geom_src = LineString(pts)
        poly = geom_src.buffer(
            half_w,
            quad_segs=16,
            cap_style=cap_style,
            join_style=join_style,
            mitre_limit=max(1.0, miterlimit),
        )
        if not poly.is_empty:
            buffered_parts.append(poly)

    if not buffered_parts:
        return None

    merged = unary_union(buffered_parts)
    if merged.is_empty:
        return None
    out_d = _geometry_to_path_d(merged)
    return out_d or None


def _strip_stroke_attrs(el: etree._Element) -> None:
    for attr in _STROKE_ATTRS:
        if attr in el.attrib:
            del el.attrib[attr]
        _set_style_prop(el, attr, None)


def _expand_stroked_paths(root: etree._Element) -> int:
    """Expand all stroked ``<path>`` elements into filled outline paths."""
    expanded = 0
    # Snapshot candidate paths before mutating tree.
    candidates = [
        el
        for el in root.iter()
        if _local_tag(el).lower() == "path" and not _in_non_rendered_container(el)
    ]

    for el in candidates:
        parent = el.getparent()
        if parent is None:
            continue

        stroke = _get_effective_prop(el, "stroke", "none")
        if _is_invisible_paint(stroke):
            continue
        stroke_opacity_raw = _get_effective_prop(el, "stroke-opacity", "1")
        stroke_opacity = _parse_float(stroke_opacity_raw, 1.0)
        if stroke_opacity <= 0.0:
            continue
        stroke_width = _parse_float(_get_effective_prop(el, "stroke-width", "1"), 1.0)
        if stroke_width <= 0.0:
            continue

        d = el.get("d")
        if not d:
            continue

        linecap = _get_effective_prop(el, "stroke-linecap", "butt") or "butt"
        linejoin = _get_effective_prop(el, "stroke-linejoin", "miter") or "miter"
        miterlimit = _parse_float(_get_effective_prop(el, "stroke-miterlimit", "4"), 4.0)

        expanded_d = _expand_stroke_geometry(
            d,
            stroke_width,
            linecap,
            linejoin,
            miterlimit,
            scale_factor=_effective_scale(el),
        )
        if not expanded_d:
            continue

        fill = _get_effective_prop(el, "fill", "#000000")
        fill_opacity = _parse_float(_get_effective_prop(el, "fill-opacity", "1"), 1.0)
        has_fill = (not _is_invisible_paint(fill)) and (fill_opacity > 0.0)

        # Build the filled stroke outline element.
        if has_fill:
            stroke_el = etree.Element(el.tag)
            stroke_el.set("d", expanded_d)
            stroke_el.set("fill", stroke or "#000000")
            stroke_el.set("fill-rule", "evenodd")
            stroke_el.set("stroke", "none")
            if stroke_opacity < 1.0:
                stroke_el.set("fill-opacity", _fmt_num(stroke_opacity))
            for attr in ("transform", "opacity", "clip-path"):
                val = el.get(attr)
                if val is not None:
                    stroke_el.set(attr, val)
            el_id = el.get("id")
            if el_id:
                stroke_el.set("id", f"{el_id}_stroke")
            stroke_el.tail = el.tail

            # Original element remains fill-only.
            _strip_stroke_attrs(el)
            el.set("stroke", "none")
            idx = parent.index(el)
            parent.insert(idx + 1, stroke_el)
        else:
            # Stroke-only path becomes the filled outline path in place.
            _strip_stroke_attrs(el)
            el.set("d", expanded_d)
            el.set("fill", stroke or "#000000")
            el.set("fill-rule", "evenodd")
            el.set("stroke", "none")
            _set_style_prop(el, "fill", None)
            _set_style_prop(el, "fill-rule", None)
            if stroke_opacity < 1.0:
                el.set("fill-opacity", _fmt_num(stroke_opacity))
                _set_style_prop(el, "fill-opacity", None)

        expanded += 1

    return expanded


def sanitize_svg(
    svg_text: str,
    *,
    crop_box: CropBox | None = None,
    strip_bg: bool = False,
    outline_text: bool = True,
) -> tuple[str, SanitizeReport]:
    """Sanitize and normalize an SVG string for rendering and CAM cut-prep.

    Operations performed:
    1. Parse strictly or repair truncated/malformed XML (quote-aware).
    2. Rewrite duplicate ``id`` attributes and update ``url(#...)``, ``href``,
       and ``xlink:href`` references in document order.
    3. Inline ``<style>`` CSS rules and expand ``<use href="#...">`` references.
    4. Strip ``<filter>``, flatten ``<pattern>`` to solid fallback colors, and
       record warnings for unsupported elements and embedded ``<image>`` tags.
    5. Optionally convert ``<text>`` / ``<tspan>`` glyphs to ``<path>`` outlines
       using installed system fonts (``outline_text=True``).
    6. Strip gray ``(127, 127, 127)`` letterbox margins when ``crop_box`` is
       provided (setting the cropped ``viewBox``), and optionally drop a
       full-canvas background rectangle when ``strip_bg=True``.
    7. Convert ``<rect>``, ``<circle>``, ``<ellipse>``, ``<polygon>``,
       ``<polyline>``, and ``<line>`` primitives to ``<path>``.
    8. Expand stroked paths into filled outline paths (e.g. a stroked ring
       becomes a filled annulus with an interior hole).
    9. Geometrically intersect ``<clipPath>`` regions against clipped elements
       using Shapely, then remove all ``<clipPath>`` and ``<mask>`` elements.
    """
    report = SanitizeReport()
    warnings: list[str] = []

    root, repaired = _parse_or_repair_svg(svg_text)
    report.xml_repaired = repaired
    root = _ensure_svg_namespace(root)

    # 1. Deduplicate IDs before removing clipPath/mask so all input duplicates are fixed.
    report.duplicate_ids_fixed = _fix_duplicate_ids(root)

    # 2. Inline <style> CSS rules onto elements so Illustrator/Inkscape fills survive.
    _inline_css_styles(root)

    # 3. Expand <use href="#..."> references before stripping/converting shapes.
    _expand_use_elements(root)

    # 4. Strip <filter>, flatten <pattern>, and flag embedded raster <image>.
    f_rem, p_flat, img_found, f_warns = _flatten_filters_patterns_and_check_images(root)
    report.filters_removed = f_rem
    report.patterns_flattened = p_flat
    report.embedded_images_found = img_found
    warnings.extend(f_warns)

    # 5. Convert live <text>/<tspan> elements to vector <path> outlines.
    if outline_text:
        outlined, t_warns = outline_text_elements(root, _get_effective_prop)
        report.text_elements_outlined = outlined
        warnings.extend(t_warns)

    # 6. Strip gray letterbox margins / optional full-canvas background rect.
    orig_vb = _get_viewbox(root)
    report.alpha_bg_dropped = _strip_letterbox_and_background(root, orig_vb, crop_box, strip_bg)

    if crop_box is not None:
        root.set(
            "viewBox",
            f"{_fmt_num(crop_box.x)} {_fmt_num(crop_box.y)} {_fmt_num(crop_box.width)} {_fmt_num(crop_box.height)}",
        )
        root.set("width", str(crop_box.orig_w))
        root.set("height", str(crop_box.orig_h))

    # 7. Convert basic shape primitives to <path>.
    report.primitives_converted = _convert_primitives_to_paths(root)

    # 8. Expand stroked paths into filled path outlines.
    report.strokes_expanded = _expand_stroked_paths(root)

    # 9. Geometrically apply <clipPath> intersections, then remove <clipPath>/<mask>.
    clips_removed, clips_applied, c_warns = _remove_clips_and_masks(root)
    report.clip_paths_removed = clips_removed
    report.clip_paths_applied = clips_applied
    warnings.extend(c_warns)

    report.warnings = tuple(warnings)
    output = etree.tostring(root, encoding="unicode", xml_declaration=False)
    return output, report
