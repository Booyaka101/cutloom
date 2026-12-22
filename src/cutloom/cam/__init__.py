"""2D CAM cut-prep geometry engine and machine exporters for CutLoom."""

from cutloom.cam.curve_fit import (
    count_svg_path_nodes,
    detect_circle,
    fit_ring_to_dxf_primitives,
    fit_ring_to_svg_path,
)
from cutloom.cam.cutprep import (
    CutLayer,
    CutPrepResult,
    ScorePath,
    SliverWarning,
    prepare_cut,
)
from cutloom.cam.exporters import (
    export_cricut_svg,
    export_layer_pack_zip,
    export_lightburn_dxf,
    preflight_report,
    tile_cut_result,
    validate_exports,
)
from cutloom.cam.palettes import (
    PaletteSwatch,
    get_palette,
    list_palettes,
    snap_color_to_palette,
)

__all__ = [
    "CutLayer",
    "CutPrepResult",
    "PaletteSwatch",
    "ScorePath",
    "SliverWarning",
    "count_svg_path_nodes",
    "detect_circle",
    "export_cricut_svg",
    "export_layer_pack_zip",
    "export_lightburn_dxf",
    "fit_ring_to_dxf_primitives",
    "fit_ring_to_svg_path",
    "get_palette",
    "list_palettes",
    "preflight_report",
    "prepare_cut",
    "snap_color_to_palette",
    "tile_cut_result",
    "validate_exports",
]
