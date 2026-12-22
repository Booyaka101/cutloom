"""Convert SVG ``<text>`` and ``<tspan>`` elements to vector ``<path>`` outlines."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from lxml import etree

_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")

_GENERIC_FAMILIES = frozenset(
    {"sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui", "ui-sans-serif", "ui-serif", "ui-monospace"}
)

# Fast-path filename mappings for common desktop fonts across OSes.
_KNOWN_FONT_FILES: dict[tuple[str, bool, bool], tuple[str, ...]] = {
    ("arial", False, False): ("arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf", "DejaVuSans.ttf"),
    ("arial", True, False): ("arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"),
    ("arial", False, True): ("ariali.ttf", "Arial Italic.ttf", "LiberationSans-Italic.ttf", "DejaVuSans-Oblique.ttf"),
    ("arial", True, True): ("arialbi.ttf", "Arial Bold Italic.ttf", "LiberationSans-BoldItalic.ttf", "DejaVuSans-BoldOblique.ttf"),
    ("segoe ui", False, False): ("segoeui.ttf", "arial.ttf"),
    ("segoe ui", True, False): ("segoeuib.ttf", "arialbd.ttf"),
    ("segoe ui", False, True): ("segoeuii.ttf", "ariali.ttf"),
    ("segoe ui", True, True): ("segoeuiz.ttf", "arialbi.ttf"),
    ("calibri", False, False): ("calibri.ttf", "arial.ttf"),
    ("calibri", True, False): ("calibrib.ttf", "arialbd.ttf"),
    ("calibri", False, True): ("calibrii.ttf", "ariali.ttf"),
    ("calibri", True, True): ("calibriz.ttf", "arialbi.ttf"),
    ("consolas", False, False): ("consola.ttf", "cour.ttf", "DejaVuSansMono.ttf"),
    ("consolas", True, False): ("consolab.ttf", "courbd.ttf", "DejaVuSansMono-Bold.ttf"),
    ("courier new", False, False): ("cour.ttf", "Courier New.ttf", "DejaVuSansMono.ttf"),
    ("courier new", True, False): ("courbd.ttf", "Courier New Bold.ttf", "DejaVuSansMono-Bold.ttf"),
    ("times new roman", False, False): ("times.ttf", "Times New Roman.ttf", "LiberationSerif-Regular.ttf", "DejaVuSerif.ttf"),
    ("times new roman", True, False): ("timesbd.ttf", "Times New Roman Bold.ttf", "LiberationSerif-Bold.ttf", "DejaVuSerif-Bold.ttf"),
    ("verdana", False, False): ("verdana.ttf", "Verdana.ttf", "arial.ttf"),
    ("verdana", True, False): ("verdanab.ttf", "Verdana Bold.ttf", "arialbd.ttf"),
    ("georgia", False, False): ("georgia.ttf", "Georgia.ttf", "times.ttf"),
    ("tahoma", False, False): ("tahoma.ttf", "arial.ttf"),
    ("impact", False, False): ("impact.ttf", "ariblk.ttf", "arialbd.ttf"),
    ("dejavu sans", False, False): ("DejaVuSans.ttf", "arial.ttf"),
    ("dejavu sans", True, False): ("DejaVuSans-Bold.ttf", "arialbd.ttf"),
    ("liberation sans", False, False): ("LiberationSans-Regular.ttf", "arial.ttf"),
    ("liberation sans", True, False): ("LiberationSans-Bold.ttf", "arialbd.ttf"),
    ("helvetica", False, False): ("Helvetica.ttf", "arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf", "DejaVuSans.ttf"),
    ("helvetica", True, False): ("arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"),
}

_FALLBACK_ORDER = (
    "arial.ttf",
    "segoeui.ttf",
    "calibri.ttf",
    "verdana.ttf",
    "tahoma.ttf",
    "DejaVuSans.ttf",
    "LiberationSans-Regular.ttf",
    "NotoSans-Regular.ttf",
    "Arial.ttf",
)
_FALLBACK_BOLD_ORDER = (
    "arialbd.ttf",
    "segoeuib.ttf",
    "calibrib.ttf",
    "verdanab.ttf",
    "DejaVuSans-Bold.ttf",
    "LiberationSans-Bold.ttf",
    "Arial Bold.ttf",
)


def _local_tag(el: etree._Element) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def _system_font_dirs() -> list[Path]:
    dirs: list[Path] = []
    if os.name == "nt":
        win_dir = os.environ.get("WINDIR", r"C:\Windows")
        dirs.append(Path(win_dir) / "Fonts")
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    else:
        dirs.extend(
            [
                Path("/System/Library/Fonts"),
                Path("/Library/Fonts"),
                Path.home() / "Library" / "Fonts",
                Path("/usr/share/fonts"),
                Path("/usr/local/share/fonts"),
                Path.home() / ".local" / "share" / "fonts",
                Path.home() / ".fonts",
            ]
        )
    return [d for d in dirs if d.exists()]


@lru_cache(maxsize=1)
def _index_font_files() -> dict[str, Path]:
    """Build a lowercase-filename -> Path map for installed TTF/OTF fonts."""
    index: dict[str, Path] = {}
    for root in _system_font_dirs():
        try:
            for ext in ("*.ttf", "*.otf", "*.TTF", "*.OTF"):
                for path in root.rglob(ext):
                    key = path.name.lower()
                    if key not in index:
                        index[key] = path
        except OSError:
            continue
    return index


def _is_bold(weight: str | None) -> bool:
    if not weight:
        return False
    w = weight.strip().lower()
    if w in ("bold", "bolder"):
        return True
    try:
        return float(w) >= 600.0
    except ValueError:
        return False


def _is_italic(style: str | None) -> bool:
    if not style:
        return False
    return style.strip().lower() in ("italic", "oblique")


def _parse_font_size(raw: str | None, default: float = 16.0) -> float:
    if not raw:
        return default
    m = _NUMBER_RE.search(raw.strip())
    if not m:
        return default
    val = float(m.group(0))
    unit = raw[m.end() :].strip().lower()
    if unit == "pt":
        val *= 96.0 / 72.0
    elif unit == "mm":
        val *= 96.0 / 25.4
    elif unit == "cm":
        val *= 96.0 / 2.54
    elif unit == "in":
        val *= 96.0
    return val if val > 0 else default


def _parse_first_num(raw: str | None) -> float | None:
    if not raw:
        return None
    m = _NUMBER_RE.search(raw.strip())
    return float(m.group(0)) if m else None


def resolve_font_path(
    font_family: str | None,
    font_weight: str | None = None,
    font_style: str | None = None,
) -> Path | None:
    """Resolve an installed TTF/OTF font file matching CSS font attributes."""
    index = _index_font_files()
    if not index:
        return None

    bold = _is_bold(font_weight)
    italic = _is_italic(font_style)

    families: list[str] = []
    if font_family:
        for part in font_family.split(","):
            name = part.strip().strip('"').strip("'").lower()
            if name and name not in _GENERIC_FAMILIES:
                families.append(name)

    for fam in families:
        # Exact known mapping with style fallback.
        for key in ((fam, bold, italic), (fam, bold, False), (fam, False, italic), (fam, False, False)):
            for candidate in _KNOWN_FONT_FILES.get(key, ()):
                hit = index.get(candidate.lower())
                if hit is not None:
                    return hit

        # Fuzzy filename stem match.
        compact = re.sub(r"[^a-z0-9]+", "", fam)
        if compact:
            candidates = [p for name, p in index.items() if name.startswith(compact)]
            if candidates:
                if bold and italic:
                    for p in candidates:
                        low = p.stem.lower()
                        if ("bi" in low or ("bold" in low and "ital" in low)):
                            return p
                if bold:
                    for p in candidates:
                        low = p.stem.lower()
                        if low.endswith("bd") or low.endswith("b") or "bold" in low:
                            return p
                if italic:
                    for p in candidates:
                        low = p.stem.lower()
                        if low.endswith("i") or "ital" in low or "oblique" in low:
                            return p
                return sorted(candidates, key=lambda p: len(p.name))[0]

    # OS default sans fallback.
    fallback_list = _FALLBACK_BOLD_ORDER if bold else _FALLBACK_ORDER
    for candidate in fallback_list:
        hit = index.get(candidate.lower())
        if hit is not None:
            return hit

    # Last resort: any non-symbol TTF/OTF.
    for name, path in sorted(index.items()):
        if not any(tok in name for tok in ("wingding", "webding", "symbol", "marlett", "emoji")):
            return path
    return next(iter(index.values()), None)


@lru_cache(maxsize=32)
def _load_font(path_str: str) -> TTFont:
    return TTFont(path_str, lazy=True)


def _get_kern_pairs(font: TTFont) -> dict[tuple[str, str], float]:
    """Return horizontal kerning pairs from a font's ``kern`` table (if present)."""
    cached = getattr(font, "_cutloom_kern_pairs", None)
    if cached is not None:
        return cached
    pairs: dict[tuple[str, str], float] = {}
    if "kern" in font:
        try:
            for tbl in font["kern"].kernTables:
                if getattr(tbl, "format", None) == 0 and getattr(tbl, "coverage", 1) & 1:
                    for pair, val in tbl.kernTable.items():
                        pairs[pair] = float(val)
        except Exception:
            pairs = {}
    setattr(font, "_cutloom_kern_pairs", pairs)
    return pairs


def _measure_run_width(
    text: str,
    font: TTFont,
    scale: float,
    letter_spacing: float,
) -> float:
    cmap = font.getBestCmap() or {}
    hmtx = font["hmtx"]
    kern = _get_kern_pairs(font)
    width = 0.0
    prev_gid: str | None = None
    for idx, ch in enumerate(text):
        gid = cmap.get(ord(ch))
        if gid is None:
            gid = ".notdef"
        if prev_gid is not None and kern:
            width += kern.get((prev_gid, gid), 0.0) * scale
        try:
            adv, _ = hmtx[gid]
        except KeyError:
            adv = 0
        width += adv * scale
        if idx + 1 < len(text):
            width += letter_spacing
        prev_gid = gid
    return width


def _render_run_path_d(
    text: str,
    font: TTFont,
    x: float,
    y: float,
    scale: float,
    letter_spacing: float,
) -> tuple[str, float]:
    """Render a text run into an SVG path ``d`` string, flipping font Y onto SVG Y."""
    cmap = font.getBestCmap() or {}
    glyph_set = font.getGlyphSet()
    hmtx = font["hmtx"]
    kern = _get_kern_pairs(font)
    pen = SVGPathPen(glyph_set)
    cur_x = x
    prev_gid: str | None = None

    for idx, ch in enumerate(text):
        gid = cmap.get(ord(ch))
        if gid is None:
            gid = ".notdef"
        if prev_gid is not None and kern:
            cur_x += kern.get((prev_gid, gid), 0.0) * scale
        if gid in glyph_set:
            tpen = TransformPen(pen, (scale, 0.0, 0.0, -scale, cur_x, y))
            glyph_set[gid].draw(tpen)
        try:
            adv, _ = hmtx[gid]
        except KeyError:
            adv = 0
        cur_x += adv * scale
        if idx + 1 < len(text):
            cur_x += letter_spacing
        prev_gid = gid

    return pen.getCommands(), cur_x


def _collect_text_runs(
    el: etree._Element,
    get_effective_prop: Callable[[etree._Element, str, str | None], str | None],
    cur_x: float,
    cur_y: float,
) -> tuple[list[dict], float, float]:
    """Flatten a ``<text>`` / ``<tspan>`` subtree into positioned styled runs."""
    runs: list[dict] = []

    def _emit_segment(node: etree._Element, content: str, x: float, y: float) -> tuple[float, float]:
        if not content:
            return x, y
        # Collapse XML whitespace newlines/tabs into single spaces while preserving inner spaces.
        normalized = re.sub(r"[\r\n\t]+", " ", content)
        if not normalized:
            return x, y
        family = get_effective_prop(node, "font-family", "Arial")
        weight = get_effective_prop(node, "font-weight", "normal")
        fstyle = get_effective_prop(node, "font-style", "normal")
        fsize = _parse_font_size(get_effective_prop(node, "font-size", "16"), 16.0)
        ls_raw = get_effective_prop(node, "letter-spacing", "0")
        letter_spacing = _parse_first_num(ls_raw) if ls_raw and ls_raw.strip().lower() != "normal" else 0.0
        if letter_spacing is None:
            letter_spacing = 0.0
        runs.append(
            {
                "node": node,
                "text": normalized,
                "x": x,
                "y": y,
                "family": family,
                "weight": weight,
                "style": fstyle,
                "size": fsize,
                "letter_spacing": letter_spacing,
            }
        )
        return x, y

    nx = _parse_first_num(el.get("x"))
    ny = _parse_first_num(el.get("y"))
    dx = _parse_first_num(el.get("dx")) or 0.0
    dy = _parse_first_num(el.get("dy")) or 0.0
    if nx is not None:
        cur_x = nx
    if ny is not None:
        cur_y = ny
    cur_x += dx
    cur_y += dy

    if el.text:
        _emit_segment(el, el.text, cur_x, cur_y)

    for child in el:
        if _local_tag(child).lower() == "tspan":
            sub_runs, cur_x, cur_y = _collect_text_runs(child, get_effective_prop, cur_x, cur_y)
            runs.extend(sub_runs)
            if child.tail:
                _emit_segment(el, child.tail, cur_x, cur_y)
        elif child.tail:
            _emit_segment(el, child.tail, cur_x, cur_y)

    return runs, cur_x, cur_y


def outline_text_elements(
    root: etree._Element,
    get_effective_prop: Callable[[etree._Element, str, str | None], str | None],
) -> tuple[int, list[str]]:
    """Replace SVG ``<text>`` elements with outlined vector ``<path>`` glyphs.

    Returns ``(count_outlined, warnings)``. If no usable system font exists,
    text elements are left untouched and a warning is returned.
    """
    text_els = [
        el
        for el in list(root.iter())
        if _local_tag(el).lower() == "text"
        and not any(_local_tag(anc).lower() in ("defs", "clippath", "mask", "pattern", "symbol") for anc in el.iterancestors())
    ]
    if not text_els:
        return 0, []

    outlined = 0
    warnings: list[str] = []

    for text_el in text_els:
        parent = text_el.getparent()
        if parent is None:
            continue

        raw_runs, _, _ = _collect_text_runs(text_el, get_effective_prop, 0.0, 0.0)
        # Skip whitespace-only text elements cleanly.
        if not any(r["text"].strip() for r in raw_runs):
            parent.remove(text_el)
            continue

        # Load fonts and compute advance widths so text-anchor works accurately across runs.
        prepared: list[dict] = []
        total_w = 0.0
        missing_font = False
        for run in raw_runs:
            font_path = resolve_font_path(run["family"], run["weight"], run["style"])
            if font_path is None:
                missing_font = True
                break
            try:
                font = _load_font(str(font_path))
                upm = float(font["head"].unitsPerEm)
            except Exception as exc:
                warnings.append(f"Failed to load font {font_path.name}: {exc}")
                missing_font = True
                break
            scale = run["size"] / upm
            run_w = _measure_run_width(run["text"], font, scale, run["letter_spacing"])
            prepared.append({**run, "font": font, "scale": scale, "width": run_w})
            total_w += run_w

        if missing_font or not prepared:
            warnings.append("No system font available to outline <text> element; left untouched.")
            continue

        anchor = (get_effective_prop(text_el, "text-anchor", "start") or "start").strip().lower()
        anchor_offset = 0.0
        if anchor == "middle":
            anchor_offset = -total_w / 2.0
        elif anchor == "end":
            anchor_offset = -total_w

        # Determine namespace for output elements.
        ns_prefix = ""
        if isinstance(text_el.tag, str) and text_el.tag.startswith("{"):
            ns_prefix = text_el.tag.split("}", 1)[0] + "}"

        group = etree.Element(f"{ns_prefix}g")
        text_id = text_el.get("id")
        if text_id:
            group.set("id", text_id)
        for attr in ("transform", "opacity", "clip-path", "mask"):
            val = text_el.get(attr)
            if val is not None:
                group.set(attr, val)

        cursor_x = prepared[0]["x"] + anchor_offset
        cursor_y = prepared[0]["y"]
        emitted_any = False

        for run in prepared:
            node = run["node"]
            # Respect explicit x/y jump on a tspan relative to anchor.
            if node is not text_el and _parse_first_num(node.get("x")) is not None:
                cursor_x = run["x"] + anchor_offset
            if node is not text_el and _parse_first_num(node.get("y")) is not None:
                cursor_y = run["y"]

            d, next_x = _render_run_path_d(
                run["text"],
                run["font"],
                cursor_x,
                cursor_y,
                run["scale"],
                run["letter_spacing"],
            )
            cursor_x = next_x
            if not d.strip():
                continue

            path_el = etree.Element(f"{ns_prefix}path")
            path_el.set("d", d)
            fill = get_effective_prop(node, "fill", "#000000") or "#000000"
            path_el.set("fill", fill)
            path_el.set("fill-rule", "nonzero")
            for prop in ("fill-opacity", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-opacity"):
                val = get_effective_prop(node, prop, None)
                if val is not None:
                    path_el.set(prop, val)
            if "stroke" not in path_el.attrib:
                path_el.set("stroke", "none")
            group.append(path_el)
            emitted_any = True

        if not emitted_any:
            parent.remove(text_el)
            continue

        group.tail = text_el.tail
        idx = parent.index(text_el)
        parent.remove(text_el)
        parent.insert(idx, group)
        outlined += 1

    return outlined, warnings
