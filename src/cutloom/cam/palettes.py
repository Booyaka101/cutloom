"""Built-in physical vinyl/HTV/laser material color palettes with CIE-Lab matching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from skimage.color import deltaE_ciede2000


@dataclass(frozen=True)
class PaletteSwatch:
    """Single physical material swatch."""

    code: str
    name: str
    hex: str


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Convert sRGB array of shape (N, 3) in [0, 255] to CIE-Lab (D65)."""
    c = np.clip(rgb.astype(np.float64) / 255.0, 0.0, 1.0)
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array(
        [
            [0.4124564, 0.3575761, 0.1804375],
            [0.2126729, 0.7151522, 0.0721750],
            [0.0193339, 0.1191920, 0.9503041],
        ],
        dtype=np.float64,
    )
    xyz = lin @ m.T
    ref = np.array([0.95047, 1.00000, 1.08883], dtype=np.float64)
    xyz_n = xyz / ref
    delta = 6.0 / 29.0
    f = np.where(
        xyz_n > delta**3,
        np.cbrt(xyz_n),
        xyz_n / (3.0 * delta**2) + 4.0 / 29.0,
    )
    l_star = 116.0 * f[:, 1] - 16.0
    a_star = 500.0 * (f[:, 0] - f[:, 1])
    b_star = 200.0 * (f[:, 1] - f[:, 2])
    return np.stack([l_star, a_star, b_star], axis=1)


def _hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    s = color_hex.lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


_PALETTES: dict[str, tuple[str, list[PaletteSwatch]]] = {
    "oracal-651": (
        "Oracal 651 Vinyl",
        [
            PaletteSwatch("010", "White", "#f7f7f5"),
            PaletteSwatch("070", "Black", "#161618"),
            PaletteSwatch("030", "Dark Red", "#7f131b"),
            PaletteSwatch("031", "Red", "#c51e25"),
            PaletteSwatch("032", "Light Red", "#df2626"),
            PaletteSwatch("034", "Orange", "#ee5a1b"),
            PaletteSwatch("035", "Pastel Orange", "#f47721"),
            PaletteSwatch("020", "Golden Yellow", "#f6a800"),
            PaletteSwatch("022", "Deep Yellow", "#ffb81c"),
            PaletteSwatch("021", "Yellow", "#f9d616"),
            PaletteSwatch("025", "Brimstone Yellow", "#f7e82e"),
            PaletteSwatch("064", "Yellow Green", "#7bc143"),
            PaletteSwatch("063", "Lime-Tree Green", "#77b82a"),
            PaletteSwatch("062", "Light Green", "#00b140"),
            PaletteSwatch("061", "Green", "#008744"),
            PaletteSwatch("060", "Dark Green", "#004d2c"),
            PaletteSwatch("066", "Turquoise", "#00a6a6"),
            PaletteSwatch("054", "Turquoise Blue", "#0088b0"),
            PaletteSwatch("067", "Sky Blue", "#00a3e0"),
            PaletteSwatch("053", "Light Blue", "#009fda"),
            PaletteSwatch("049", "King Blue", "#0b5da7"),
            PaletteSwatch("057", "Traffic Blue", "#0058a3"),
            PaletteSwatch("065", "Cobalt Blue", "#00468e"),
            PaletteSwatch("086", "Brilliant Blue", "#0047ba"),
            PaletteSwatch("051", "Gentian Blue", "#0d3f7a"),
            PaletteSwatch("050", "Dark Blue", "#12264d"),
            PaletteSwatch("052", "Azure Blue", "#0066b3"),
            PaletteSwatch("045", "Soft Pink", "#f29fb8"),
            PaletteSwatch("041", "Pink", "#d63b7a"),
            PaletteSwatch("043", "Lavender", "#9b7ec1"),
            PaletteSwatch("040", "Violet", "#59357e"),
            PaletteSwatch("080", "Brown", "#4f2c1d"),
            PaletteSwatch("082", "Beige", "#d8c49e"),
            PaletteSwatch("091", "Gold", "#b99748"),
            PaletteSwatch("072", "Light Grey", "#c2c5c8"),
            PaletteSwatch("090", "Silver Grey", "#a6a9ac"),
            PaletteSwatch("076", "Telegrey", "#8d9398"),
            PaletteSwatch("071", "Grey", "#8a8d8f"),
            PaletteSwatch("074", "Middle Grey", "#7a7d80"),
            PaletteSwatch("073", "Dark Grey", "#43464b"),
        ],
    ),
    "siser-htv": (
        "Siser EasyWeed HTV",
        [
            PaletteSwatch("EW-WHT", "White", "#f6f6f4"),
            PaletteSwatch("EW-BLK", "Black", "#141416"),
            PaletteSwatch("EW-RED", "Red", "#cc2027"),
            PaletteSwatch("EW-CRD", "Cardinal", "#8f1822"),
            PaletteSwatch("EW-MRN", "Maroon", "#5e1c28"),
            PaletteSwatch("EW-ORG", "Orange", "#f15a24"),
            PaletteSwatch("EW-SUN", "Sun Yellow", "#f8b818"),
            PaletteSwatch("EW-LMN", "Lemon", "#f8e03b"),
            PaletteSwatch("EW-KLY", "Kelly Green", "#009245"),
            PaletteSwatch("EW-FRT", "Forest Green", "#164e32"),
            PaletteSwatch("EW-MNT", "Mint", "#74c7b0"),
            PaletteSwatch("EW-AQA", "Aqua", "#009eb5"),
            PaletteSwatch("EW-SKY", "Sky Blue", "#5ab1e0"),
            PaletteSwatch("EW-RYL", "Royal Blue", "#1c56a3"),
            PaletteSwatch("EW-NVY", "Navy", "#1b2845"),
            PaletteSwatch("EW-PRP", "Purple", "#5b327f"),
            PaletteSwatch("EW-LIL", "Lilac", "#b29bc8"),
            PaletteSwatch("EW-LPK", "Light Pink", "#f4b4c6"),
            PaletteSwatch("EW-HPK", "Hot Pink", "#e43d7b"),
            PaletteSwatch("EW-GRY", "Gray", "#7b7f82"),
            PaletteSwatch("EW-SLV", "Silver", "#b1b4b6"),
            PaletteSwatch("EW-GLD", "Gold", "#c4a04b"),
            PaletteSwatch("EW-CHO", "Chocolate", "#4e3120"),
            PaletteSwatch("EW-CRM", "Cream", "#efe7d3"),
        ],
    ),
    "laser-basic": (
        "Laser Basic Palette",
        [
            PaletteSwatch("L01", "Black", "#000000"),
            PaletteSwatch("L02", "Blue", "#0000ff"),
            PaletteSwatch("L03", "Red", "#ff0000"),
            PaletteSwatch("L04", "Green", "#00a000"),
            PaletteSwatch("L05", "Orange", "#ff8000"),
            PaletteSwatch("L06", "Cyan", "#00a8c8"),
            PaletteSwatch("L07", "Magenta", "#d000d0"),
            PaletteSwatch("L08", "Yellow", "#e6c800"),
            PaletteSwatch("L09", "Purple", "#7828a8"),
            PaletteSwatch("L10", "Dark Gray", "#505050"),
            PaletteSwatch("L11", "Light Gray", "#b8b8b8"),
            PaletteSwatch("L12", "Brown", "#7a4424"),
            PaletteSwatch("L13", "White", "#f5f5f5"),
        ],
    ),
    "dmc": (
        "DMC Embroidery Thread",
        [
            PaletteSwatch("BLANC", "White", "#ffffff"),
            PaletteSwatch("ECRU", "Ecru", "#f0e6d2"),
            PaletteSwatch("310", "Black", "#0b0b0b"),
            PaletteSwatch("3799", "Pewter Grey Very Dark", "#424242"),
            PaletteSwatch("317", "Pewter Grey", "#6c6c6c"),
            PaletteSwatch("414", "Steel Grey Dark", "#8c8c8c"),
            PaletteSwatch("318", "Steel Grey Light", "#ababab"),
            PaletteSwatch("415", "Pearl Grey", "#d3d3d6"),
            PaletteSwatch("762", "Pearl Grey Very Light", "#ececec"),
            PaletteSwatch("666", "Bright Red", "#e31d42"),
            PaletteSwatch("321", "Red", "#c72b3b"),
            PaletteSwatch("817", "Coral Red Very Dark", "#bb051f"),
            PaletteSwatch("498", "Red Dark", "#a7132b"),
            PaletteSwatch("814", "Garnet Dark", "#7b0d25"),
            PaletteSwatch("606", "Bright Orange-Red", "#fa3203"),
            PaletteSwatch("947", "Burnt Orange", "#ff4a00"),
            PaletteSwatch("740", "Tangerine", "#ff8b00"),
            PaletteSwatch("741", "Tangerine Medium", "#ffa32b"),
            PaletteSwatch("742", "Tangerine Light", "#ffbf57"),
            PaletteSwatch("973", "Bright Canary", "#ffe300"),
            PaletteSwatch("444", "Lemon Dark", "#ffd600"),
            PaletteSwatch("307", "Lemon", "#fded54"),
            PaletteSwatch("445", "Lemon Light", "#fffb8b"),
            PaletteSwatch("3820", "Straw Dark", "#dfb65f"),
            PaletteSwatch("728", "Topaz", "#e4b468"),
            PaletteSwatch("704", "Chartreuse Bright", "#9ecf34"),
            PaletteSwatch("702", "Kelly Green", "#47a72f"),
            PaletteSwatch("700", "Christmas Green Bright", "#07731b"),
            PaletteSwatch("699", "Christmas Green", "#056517"),
            PaletteSwatch("909", "Emerald Green Very Dark", "#156f49"),
            PaletteSwatch("910", "Emerald Green Dark", "#187e56"),
            PaletteSwatch("912", "Emerald Green Light", "#1b9d6b"),
            PaletteSwatch("3846", "Turquoise Bright Light", "#06e3e6"),
            PaletteSwatch("3844", "Turquoise Bright Dark", "#12aeba"),
            PaletteSwatch("995", "Electric Blue Dark", "#2696b6"),
            PaletteSwatch("996", "Electric Blue Medium", "#30c2ec"),
            PaletteSwatch("3843", "Electric Blue", "#14aad0"),
            PaletteSwatch("799", "Delft Blue Medium", "#748eb6"),
            PaletteSwatch("798", "Delft Blue Dark", "#466a8e"),
            PaletteSwatch("797", "Royal Blue", "#13477d"),
            PaletteSwatch("796", "Royal Blue Dark", "#11416d"),
            PaletteSwatch("820", "Royal Blue Very Dark", "#0e365c"),
            PaletteSwatch("823", "Navy Blue Dark", "#213063"),
            PaletteSwatch("939", "Navy Blue Very Dark", "#1b2853"),
            PaletteSwatch("333", "Blue Violet Very Dark", "#5c5478"),
            PaletteSwatch("550", "Violet Very Dark", "#5c184e"),
            PaletteSwatch("552", "Violet Medium", "#803a6b"),
            PaletteSwatch("553", "Violet", "#a3638b"),
            PaletteSwatch("554", "Violet Light", "#dbb3cb"),
            PaletteSwatch("600", "Cranberry Very Dark", "#cd2f63"),
            PaletteSwatch("602", "Cranberry Medium", "#e24874"),
            PaletteSwatch("604", "Cranberry Light", "#f09cb0"),
            PaletteSwatch("818", "Baby Pink", "#ffdfd9"),
            PaletteSwatch("945", "Tawny", "#fbd5bb"),
            PaletteSwatch("3856", "Mahogany Ultra Very Light", "#ffd3b5"),
            PaletteSwatch("436", "Tan", "#cb9051"),
            PaletteSwatch("434", "Brown Light", "#985e33"),
            PaletteSwatch("801", "Coffee Brown Dark", "#653919"),
            PaletteSwatch("898", "Coffee Brown Very Dark", "#492a13"),
            PaletteSwatch("3371", "Black Brown", "#1e1108"),
        ],
    ),
    "madeira": (
        "Madeira Thread",
        [
            PaletteSwatch("1801", "White", "#ffffff"),
            PaletteSwatch("1800", "Black", "#0e0e0e"),
            PaletteSwatch("1838", "Red", "#d41a2c"),
            PaletteSwatch("1839", "Bright Red", "#ec2232"),
            PaletteSwatch("1981", "Burgundy", "#761828"),
            PaletteSwatch("1978", "Blaze Orange", "#ff5e14"),
            PaletteSwatch("1824", "Sunflower Yellow", "#ffd400"),
            PaletteSwatch("1921", "Gold", "#d7a436"),
            PaletteSwatch("1851", "Emerald", "#00874b"),
            PaletteSwatch("1948", "Lime Green", "#6ec038"),
            PaletteSwatch("1842", "Royal Blue", "#124ca0"),
            PaletteSwatch("1843", "Navy", "#1a2552"),
            PaletteSwatch("1876", "Sky Blue", "#32a8e0"),
            PaletteSwatch("1933", "Violet", "#6a2b8e"),
            PaletteSwatch("1821", "Pink", "#ee72a8"),
            PaletteSwatch("1859", "Chocolate", "#53311c"),
            PaletteSwatch("1840", "Silver Grey", "#b4b9bc"),
            PaletteSwatch("1841", "Charcoal", "#4c5054"),
        ],
    ),
}

_PALETTE_LAB_CACHE: dict[str, np.ndarray] = {}


def _palette_lab(palette_name: str) -> np.ndarray:
    if palette_name not in _PALETTE_LAB_CACHE:
        swatches = _PALETTES[palette_name][1]
        rgb = np.array([_hex_to_rgb(sw.hex) for sw in swatches], dtype=np.float64)
        _PALETTE_LAB_CACHE[palette_name] = srgb_to_lab(rgb)
    return _PALETTE_LAB_CACHE[palette_name]


def list_palettes() -> list[dict[str, Any]]:
    """Return metadata for all built-in material palettes."""
    return [
        {
            "id": pid,
            "name": display_name,
            "swatch_count": len(swatches),
            "swatches": [{"code": s.code, "name": s.name, "hex": s.hex} for s in swatches],
        }
        for pid, (display_name, swatches) in _PALETTES.items()
    ]


_PALETTE_ALIASES = {"oracal651": "oracal-651"}


def _normalize_key(name: str) -> str:
    key = name.strip().lower()
    return _PALETTE_ALIASES.get(key, key)


def get_palette(name: str) -> list[PaletteSwatch]:
    """Return swatches for a named palette."""
    key = _normalize_key(name)
    if key not in _PALETTES:
        raise ValueError(f"Unknown palette {name!r}; expected one of {sorted(_PALETTES)}")
    return list(_PALETTES[key][1])


def snap_color_to_palette(color_hex: str, palette_name: str) -> dict[str, Any]:
    """Snap a hex color to the nearest swatch in ``palette_name`` using CIEDE2000 delta-E."""
    key = _normalize_key(palette_name)
    if key not in _PALETTES:
        raise ValueError(f"Unknown palette {palette_name!r}; expected one of {sorted(_PALETTES)}")
    swatches = _PALETTES[key][1]
    lab_palette = _palette_lab(key)
    target_lab = srgb_to_lab(np.array([_hex_to_rgb(color_hex)], dtype=np.float64))
    target_tiled = np.repeat(target_lab, len(swatches), axis=0)
    dists = deltaE_ciede2000(lab_palette, target_tiled)
    best_idx = int(np.argmin(dists))
    best = swatches[best_idx]
    return {
        "code": best.code,
        "name": best.name,
        "hex": best.hex,
        "palette": key,
        "palette_name": _PALETTES[key][0],
        "source_hex": color_hex.lower(),
        "delta_e": round(float(dists[best_idx]), 2),
    }
