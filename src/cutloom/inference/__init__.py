"""Local Unlimited-SVG inference wrapper and CPU tracers for CutLoom/CutLoom."""

from cutloom.inference.classic_trace import (
    choose_tracer,
    cuda_neural_available,
    is_flat_color_artwork,
    trace_raster_centerline,
    trace_raster_classic,
)
from cutloom.inference.engine import (
    ADAPTIVE_TEMPERATURES,
    DEFAULT_MODEL_ID,
    GenerationResult,
    apply_moegate_fp32_guard,
    detect_repetition_loop,
    generate_svg,
    is_moe_gate_module,
    pad_image_for_inference,
)

__all__ = [
    "ADAPTIVE_TEMPERATURES",
    "DEFAULT_MODEL_ID",
    "GenerationResult",
    "apply_moegate_fp32_guard",
    "choose_tracer",
    "cuda_neural_available",
    "detect_repetition_loop",
    "generate_svg",
    "is_flat_color_artwork",
    "is_moe_gate_module",
    "pad_image_for_inference",
    "trace_raster_centerline",
    "trace_raster_classic",
]
