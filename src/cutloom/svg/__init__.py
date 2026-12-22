"""SVG sanitization and normalization utilities."""

from cutloom.svg.sanitize import (
    CropBox,
    SanitizeReport,
    compute_inverse_crop,
    extract_gradient_defs,
    sanitize_svg,
)
from cutloom.svg.text_outline import outline_text_elements, resolve_font_path

__all__ = [
    "CropBox",
    "SanitizeReport",
    "compute_inverse_crop",
    "extract_gradient_defs",
    "outline_text_elements",
    "resolve_font_path",
    "sanitize_svg",
]
