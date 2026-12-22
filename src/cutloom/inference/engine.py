"""Lazy-loaded local inference wrapper for baidu/Unlimited-SVG."""

from __future__ import annotations

import contextlib
import functools
import inspect
import io
import logging
import re
import tempfile
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageOps

if TYPE_CHECKING:
    from cutloom.svg.sanitize import CropBox

logger = logging.getLogger(__name__)

DEFAULT_MODEL_ID = "baidu/Unlimited-SVG"
DEFAULT_PROMPT = "<image> SVG:"
DEFAULT_ATTN_IMPLEMENTATION = "eager"
DEFAULT_PAD_SIZE = 2048
DEFAULT_SVG_SIZE = 1024
PAD_COLOR_RGB = (127, 127, 127)
ADAPTIVE_TEMPERATURES: tuple[float, ...] = (0.0, 0.3, 0.6)
LOW_VRAM_THRESHOLD_GB = 14.0

_SVG_TAG_RE = re.compile(r"<svg\b[^>]*>.*</svg>", re.IGNORECASE | re.DOTALL)
_SVG_OPEN_RE = re.compile(r"<svg\b", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:svg|xml)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_TOKEN_RE = re.compile(r"\S+")
_GUARD_ATTR = "_cutloom_fp32_guarded"
_MODEL_CACHE: dict[tuple[str, str, str], tuple[Any, Any]] = {}


@dataclass
class GenerationResult:
    """Result from local Unlimited-SVG generation."""

    svg_text: str
    crop_box: CropBox
    attempts: int
    best_ssim: float
    temperatures_tried: list[float]
    loop_aborted: bool
    sanitize_report: Any = None


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    """Flatten images with alpha or palette transparency onto solid white RGB."""
    has_alpha = image.mode in {"RGBA", "LA"} or (
        image.mode == "P" and "transparency" in image.info
    )
    if has_alpha:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def load_image_utf8(image_path: Path | str) -> Image.Image:
    """Load an image via raw bytes so non-ASCII Windows paths always work."""
    path = Path(image_path)
    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as img:
        img.load()
        return img.copy()


def _image_to_png_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def pad_image_for_inference(
    image: Image.Image, size: int = DEFAULT_PAD_SIZE
) -> tuple[Image.Image, CropBox]:
    """Prepare a raster image for square Unlimited-SVG inference.

    Applies EXIF orientation transpose, flattens RGBA/transparency onto white,
    pads to ``size x size`` with bicubic resampling and gray ``(127, 127, 127)``
    letterbox bars, and computes the exact inverse ``CropBox`` in 1024-px SVG space.
    """
    if size <= 0:
        raise ValueError(f"size must be positive, got {size}")

    oriented = ImageOps.exif_transpose(image)
    rgb = _flatten_to_rgb(oriented)
    orig_w, orig_h = rgb.size
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError(f"Invalid image dimensions: {orig_w}x{orig_h}")

    padded = ImageOps.pad(
        rgb,
        (size, size),
        method=Image.Resampling.BICUBIC,
        color=PAD_COLOR_RGB,
        centering=(0.5, 0.5),
    )
    from cutloom.svg.sanitize import compute_inverse_crop

    crop_box = compute_inverse_crop(
        orig_w, orig_h, pad_size=size, svg_size=DEFAULT_SVG_SIZE
    )
    return padded, crop_box


def _has_trailing_period(seq: list[str] | str, period: int, repeats: int) -> bool:
    span = period * repeats
    if len(seq) < span:
        return False
    tail = seq[-span:]
    unit = tail[-period:]
    if isinstance(unit, str) and not unit.strip():
        return False
    return all(tail[i : i + period] == unit for i in range(0, span, period))


def detect_repetition_loop(text: str, window: int = 64) -> bool:
    """Detect greedy token stalls and short repeated chunk loops in streaming SVG text.

    Catches patterns like ``'1 1 1 1 1 ...'`` as well as repeated coordinate chunks
    while avoiding false positives on normal short SVG markup.
    """
    if not text or window <= 0:
        return False

    min_len = max(16, window // 2)
    if len(text) < min_len:
        return False

    tail = text[-max(window * 4, 256) :]

    # 1. Token-level periodic stall check (catches '1 1 1 1...' and 'L 10 10 L 10 10...').
    tokens = _TOKEN_RE.findall(tail)
    if len(tokens) >= 8:
        if _has_trailing_period(tokens, 1, 10):
            return True
        if _has_trailing_period(tokens, 2, 6):
            return True
        for period in range(3, 9):
            if _has_trailing_period(tokens, period, 4):
                return True

    # 2. Character-level periodic stall check (catches unbroken chunks like '11111...' or 'M0,0M0,0...').
    char_tail = tail[-max(window * 2, 128) :]
    single_char_repeats = max(24, window // 2)
    if _has_trailing_period(char_tail, 1, single_char_repeats):
        return True

    max_period = max(2, window // 2)
    min_total_span = max(window, 24)
    for period in range(2, max_period + 1):
        repeats = max(4, (min_total_span + period - 1) // period)
        if _has_trailing_period(char_tail, period, repeats):
            return True

    return False


def is_moe_gate_module(name: str, module: Any) -> bool:
    """Return True if ``module`` appears to be an MoE routing gate layer."""
    cls_name = type(module).__name__.lower()
    if "moegate" in cls_name or "moerouter" in cls_name or cls_name.endswith("router"):
        return True

    leaf = name.rsplit(".", 1)[-1].lower() if name else ""
    if leaf in {"gate", "router"} and "gate_proj" not in name.lower():
        return True
    return False


def _cast_floating_tensors(value: Any, dtype: Any, torch_module: Any) -> Any:
    """Recursively cast floating-point tensors to ``dtype``."""
    tensor_cls = getattr(torch_module, "Tensor", None)
    if tensor_cls is not None and isinstance(value, tensor_cls):
        if getattr(value, "is_floating_point", lambda: False)():
            return value.to(dtype=dtype)
        return value
    if isinstance(value, tuple):
        return tuple(_cast_floating_tensors(v, dtype, torch_module) for v in value)
    if isinstance(value, list):
        return [_cast_floating_tensors(v, dtype, torch_module) for v in value]
    if isinstance(value, dict):
        return {k: _cast_floating_tensors(v, dtype, torch_module) for k, v in value.items()}
    return value


def _first_floating_dtype(args: tuple[Any, ...], kwargs: dict[str, Any], torch_module: Any) -> Any:
    tensor_cls = getattr(torch_module, "Tensor", None)
    if tensor_cls is None:
        return None
    for item in (*args, *kwargs.values()):
        if isinstance(item, tensor_cls) and getattr(item, "is_floating_point", lambda: False)():
            return item.dtype
    return None


def _autocast_disabled_ctx(torch_module: Any, device_type: str) -> Any:
    amp = getattr(torch_module, "amp", None)
    if amp is not None and hasattr(amp, "autocast"):
        return amp.autocast(device_type=device_type, enabled=False)
    cuda = getattr(torch_module, "cuda", None)
    cuda_amp = getattr(cuda, "amp", None) if cuda is not None else None
    if cuda_amp is not None and hasattr(cuda_amp, "autocast") and device_type == "cuda":
        return cuda_amp.autocast(enabled=False)
    return contextlib.nullcontext()


def apply_moegate_fp32_guard(model: Any, torch_module: Any | None = None) -> int:
    """Wrap MoE gate linear/router layers to execute in FP32 with autocast disabled.

    Mitigates bfloat16 routing instability (Unlimited-SVG Issue #21) without modifying
    non-gate layers. Idempotent: already-guarded modules are skipped.
    """
    if torch_module is None:
        torch_module = _import_torch()

    float32 = getattr(torch_module, "float32", None)
    named_modules = getattr(model, "named_modules", None)
    if named_modules is None:
        return 0

    guarded = 0
    for name, module in named_modules():
        if getattr(module, _GUARD_ATTR, False):
            continue
        if not is_moe_gate_module(name, module):
            continue
        if not hasattr(module, "forward") or not callable(module.forward):
            continue

        orig_forward = module.forward

        # Promote gate parameters to FP32 so matmuls remain strictly FP32 under disabled autocast.
        to_fn = getattr(module, "to", None)
        if float32 is not None and callable(to_fn):
            try:
                to_fn(dtype=float32)
            except TypeError:
                pass

        @functools.wraps(orig_forward)
        def _fp32_forward(
            *args: Any,
            _orig: Callable[..., Any] = orig_forward,
            _mod: Any = module,
            **kwargs: Any,
        ) -> Any:
            input_dtype = _first_floating_dtype(args, kwargs, torch_module)
            device_type = "cpu"
            tensor_cls = getattr(torch_module, "Tensor", None)
            if tensor_cls is not None:
                for item in (*args, *kwargs.values()):
                    if isinstance(item, tensor_cls) and hasattr(item, "device"):
                        device_type = getattr(item.device, "type", "cpu")
                        break

            with _autocast_disabled_ctx(torch_module, device_type):
                fp32_args = (
                    _cast_floating_tensors(args, float32, torch_module)
                    if float32 is not None
                    else args
                )
                fp32_kwargs = (
                    _cast_floating_tensors(kwargs, float32, torch_module)
                    if float32 is not None
                    else kwargs
                )
                out = _orig(*fp32_args, **fp32_kwargs)

            if input_dtype is not None and float32 is not None and input_dtype != float32:
                return _cast_floating_tensors(out, input_dtype, torch_module)
            return out

        module.forward = _fp32_forward
        setattr(module, _GUARD_ATTR, True)
        guarded += 1

    return guarded


def _import_torch() -> Any:
    try:
        import torch  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Local Unlimited-SVG inference requires optional GPU dependencies. "
            'Install them with: pip install "cutloom[gpu]"'
        ) from exc
    return torch


def _import_gpu_deps() -> tuple[Any, Any, Any]:
    torch = _import_torch()
    try:
        import huggingface_hub  # type: ignore[import-not-found]
        import transformers  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Local Unlimited-SVG inference requires transformers and huggingface_hub. "
            'Install them with: pip install "cutloom[gpu]"'
        ) from exc
    return torch, transformers, huggingface_hub


def _check_vram_warning(torch: Any) -> str:
    """Detect compute device and emit a warning when CUDA VRAM is below 12 GB."""
    if not torch.cuda.is_available():
        msg = (
            "CUDA GPU not detected. Running Unlimited-SVG on CPU will be very slow "
            "(consider passing an existing SVG to `cutloom prep-svg`)."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)
        return "cpu"

    props = torch.cuda.get_device_properties(0)
    vram_gb = props.total_memory / (1024**3)
    if vram_gb < LOW_VRAM_THRESHOLD_GB:
        msg = (
            f"Detected GPU '{props.name}' with {vram_gb:.1f} GB VRAM "
            f"(< {LOW_VRAM_THRESHOLD_GB:.0f} GB recommended for Unlimited-SVG). "
            "Generation may be slow or encounter out-of-memory errors."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)
    return "cuda"


def _extract_svg_block(text: str) -> str:
    """Extract SVG markup from raw model text, preserving truncated SVGs for repair."""
    cleaned = text.strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    full_match = _SVG_TAG_RE.search(cleaned)
    if full_match:
        return full_match.group(0).strip()

    open_match = _SVG_OPEN_RE.search(cleaned)
    if open_match:
        return cleaned[open_match.start() :].strip()

    return cleaned


def _emit_progress(
    progress_cb: Callable[..., Any] | None,
    stage: str,
    progress: float,
    message: str,
) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(stage, progress, message)
    except TypeError:
        try:
            progress_cb(message)
        except Exception:  # pragma: no cover - defensive around user callbacks
            logger.debug("Ignoring progress callback error", exc_info=True)


def _resolve_model_path(model_id: str) -> str:
    """Resolve a Hugging Face repo id to a local snapshot path when possible."""
    if Path(model_id).is_dir():
        return model_id
    try:
        import huggingface_hub  # type: ignore[import-not-found]
    except ImportError:
        return model_id
    snapshot_download = getattr(huggingface_hub, "snapshot_download", None)
    if callable(snapshot_download):
        try:
            return str(snapshot_download(model_id))
        except Exception as exc:
            logger.debug("snapshot_download failed for %s: %s", model_id, exc)
    return model_id


def _load_state_dict_if_metadata_missing(model_path: str) -> dict[str, Any] | None:
    """Work around safetensors files whose ``__metadata__`` is None (baidu/Unlimited-SVG).

    Transformers ``load_state_dict`` crashes with ``AttributeError: 'NoneType' object
    has no attribute 'get'`` when ``low_cpu_mem_usage=True`` on such files.
    """
    weights = sorted(Path(model_path).glob("*.safetensors"))
    if len(weights) != 1:
        return None
    try:
        from safetensors import safe_open  # type: ignore[import-not-found]
        from safetensors.torch import load_file  # type: ignore[import-not-found]
    except ImportError:
        return None
    weight_file = str(weights[0])
    with safe_open(weight_file, framework="pt", device="cpu") as f:
        metadata = f.metadata()
    if metadata is None:
        logger.info(
            "Safetensors file %s has no __metadata__; loading state_dict directly "
            "with low_cpu_mem_usage=False.",
            weights[0].name,
        )
        return load_file(weight_file)
    return None


def _load_model_and_processor(
    model_id: str,
    torch: Any,
    transformers: Any,
    device: str,
    attn_implementation: str = DEFAULT_ATTN_IMPLEMENTATION,
) -> tuple[Any, Any]:
    """Load ``baidu/Unlimited-SVG`` using the repo's real AutoModel + AutoTokenizer contract."""
    cache_key = (model_id, attn_implementation, device)
    if cache_key in _MODEL_CACHE:
        return _MODEL_CACHE[cache_key]

    tokenizer_cls = getattr(transformers, "AutoTokenizer", None)
    model_cls = getattr(transformers, "AutoModel", None)
    if tokenizer_cls is None:
        raise RuntimeError("transformers.AutoTokenizer is unavailable.")
    if model_cls is None:
        raise RuntimeError("transformers.AutoModel is unavailable.")

    model_path = _resolve_model_path(model_id)
    tokenizer = tokenizer_cls.from_pretrained(model_path, trust_remote_code=True)

    load_kwargs: dict[str, Any] = {
        "trust_remote_code": True,
        "use_safetensors": True,
        "torch_dtype": torch.bfloat16,
        "attn_implementation": attn_implementation,
    }
    state_dict = _load_state_dict_if_metadata_missing(model_path)
    if state_dict is not None:
        load_kwargs["low_cpu_mem_usage"] = False
        load_kwargs["state_dict"] = state_dict
    else:
        load_kwargs["low_cpu_mem_usage"] = True

    model = model_cls.from_pretrained(model_path, **load_kwargs)
    model = model.eval()
    if device == "cuda":
        model = model.cuda()
    else:
        model = model.to(device)

    guarded = apply_moegate_fp32_guard(model, torch)
    if guarded:
        logger.info("Applied FP32 autocast guard to %d MoEGate module(s).", guarded)

    _MODEL_CACHE[cache_key] = (model, tokenizer)
    return model, tokenizer


def clear_model_cache() -> None:
    """Release cached model/tokenizer references."""
    _MODEL_CACHE.clear()


def _infer_capabilities(model: Any) -> tuple[bool, bool, bool]:
    """Return ``(has_infer, supports_temperature, supports_stopping_criteria)``."""
    infer_fn = getattr(model, "infer", None)
    has_generate = callable(getattr(model, "generate", None))
    if callable(infer_fn):
        try:
            params = inspect.signature(infer_fn).parameters
        except (TypeError, ValueError):
            return True, has_generate, has_generate
        return (
            True,
            ("temperature" in params) or has_generate,
            ("stopping_criteria" in params) or has_generate,
        )
    if has_generate:
        return False, True, True
    return False, False, False


def _read_infer_output_dir(out_dir: Path) -> str:
    """Read generated text written by ``model.infer`` when it returns None/empty."""
    for name in ("result.mmd", "output.svg", "result.svg", "result.txt"):
        candidate = out_dir / name
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8", errors="replace")
    for pattern in ("*.svg", "*.mmd", "*.txt"):
        matches = sorted(out_dir.glob(pattern))
        if matches:
            return matches[0].read_text(encoding="utf-8", errors="replace")
    return ""


def _make_repetition_stopping_criteria(
    base_cls: type,
    tokenizer: Any,
    prompt_len: int,
    check_every: int = 8,
    window: int = 64,
) -> Any:
    class _RepetitionStoppingCriteria(base_cls):  # type: ignore[valid-type, misc]
        def __init__(self) -> None:
            self.aborted = False
            self.prompt_len = prompt_len
            self._steps = 0

        def __call__(self, input_ids: Any, scores: Any, **kwargs: Any) -> bool:
            self._steps += 1
            if self._steps % check_every != 0:
                return False
            seq = input_ids[0]
            if seq.shape[0] <= self.prompt_len:
                return False
            generated_ids = seq[self.prompt_len :]
            decoded = tokenizer.decode(generated_ids, skip_special_tokens=True)
            if detect_repetition_loop(decoded, window=window):
                self.aborted = True
                return True
            return False

    return _RepetitionStoppingCriteria()


@contextlib.contextmanager
def _patched_model_generate(
    model: Any,
    *,
    temperature: float,
    max_new_tokens: int,
    rep_criteria: Any | None,
    stopping_criteria: Any | None,
) -> Any:
    """Temporarily wrap ``model.generate`` so ``model.infer`` honors our controls.

    Overrides ``baidu/Unlimited-SVG``'s hardcoded ``no_repeat_ngram_size=35`` and
    ``temperature=0.0`` inside ``modeling_unlimitedsvg.py``, attaches mid-stream
    repetition stopping criteria with dynamic ``prompt_len``, and avoids emitting
    ``do_sample=False`` with ``temperature=0.0`` warnings.
    """
    had_instance_attr = "generate" in getattr(model, "__dict__", {})
    orig_generate = model.generate

    def _wrapped_generate(*args: Any, **kwargs: Any) -> Any:
        input_ids = kwargs.get("input_ids")
        if input_ids is None and args:
            input_ids = args[0]
        if rep_criteria is not None and input_ids is not None and hasattr(input_ids, "shape"):
            rep_criteria.prompt_len = int(input_ids.shape[-1])

        kwargs["no_repeat_ngram_size"] = 0
        kwargs["repetition_penalty"] = 1
        kwargs["max_new_tokens"] = max_new_tokens
        if stopping_criteria is not None:
            kwargs["stopping_criteria"] = stopping_criteria

        if temperature <= 0.0:
            kwargs["do_sample"] = False
            kwargs.pop("temperature", None)
        else:
            kwargs["do_sample"] = True
            kwargs["temperature"] = temperature
            kwargs["top_p"] = 0.9

        return orig_generate(*args, **kwargs)

    model.generate = _wrapped_generate
    try:
        yield
    finally:
        if had_instance_attr:
            model.generate = orig_generate
        else:
            with contextlib.suppress(AttributeError):
                delattr(model, "generate")


def _build_temperature_plan(candidates: int) -> list[float]:
    if candidates <= 1:
        return [ADAPTIVE_TEMPERATURES[0]]
    return [
        ADAPTIVE_TEMPERATURES[i % len(ADAPTIVE_TEMPERATURES)]
        for i in range(candidates)
    ]


def _run_via_model_infer(
    model: Any,
    tokenizer: Any,
    transformers: Any,
    padded_image: Image.Image,
    temperature: float,
    max_new_tokens: int,
    *,
    warn_missing_hooks: bool = True,
) -> tuple[str, bool]:
    """Run ``baidu/Unlimited-SVG``'s native ``model.infer(...)`` entrypoint."""
    infer_fn = model.infer
    try:
        params = inspect.signature(infer_fn).parameters
    except (TypeError, ValueError):
        params = {}

    has_generate = callable(getattr(model, "generate", None))
    param_temp = "temperature" in params
    param_stopping = "stopping_criteria" in params
    supports_temp = param_temp or has_generate
    supports_stopping = param_stopping or has_generate

    if warn_missing_hooks and (not supports_temp or not supports_stopping):
        missing = []
        if not supports_temp:
            missing.append("temperature")
        if not supports_stopping:
            missing.append("stopping_criteria")
        msg = (
            f"model.infer() does not expose {', '.join(missing)}; "
            "adaptive temperature steering and/or mid-stream loop abort are disabled "
            "and repetition checks run post-hoc on the returned SVG."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    stopping_base = getattr(transformers, "StoppingCriteria", object)
    criteria_list_cls = getattr(transformers, "StoppingCriteriaList", list)
    rep_criteria = None
    stopping_list = None
    if supports_stopping:
        rep_criteria = _make_repetition_stopping_criteria(
            stopping_base, tokenizer, prompt_len=0
        )
        stopping_list = criteria_list_cls([rep_criteria])

    with tempfile.TemporaryDirectory(prefix="cutloom_infer_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        prepared_path = tmp_path / "input_2048.png"
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        prepared_path.write_bytes(_image_to_png_bytes(padded_image))

        infer_kwargs: dict[str, Any] = {
            "prompt": DEFAULT_PROMPT,
            "image_file": str(prepared_path),
            "output_path": str(out_dir),
            "base_size": DEFAULT_PAD_SIZE,
            "image_size": DEFAULT_PAD_SIZE,
            "crop_mode": False,
            "eval_mode": True,
        }
        if "max_new_tokens" in params:
            infer_kwargs["max_new_tokens"] = max_new_tokens
        if param_temp:
            infer_kwargs["temperature"] = temperature
            if "do_sample" in params:
                infer_kwargs["do_sample"] = temperature > 0.0
            if temperature > 0.0 and "top_p" in params:
                infer_kwargs["top_p"] = 0.9
        if param_stopping and stopping_list is not None:
            infer_kwargs["stopping_criteria"] = stopping_list

        patch_ctx = (
            _patched_model_generate(
                model,
                temperature=temperature,
                max_new_tokens=max_new_tokens,
                rep_criteria=rep_criteria,
                stopping_criteria=stopping_list,
            )
            if has_generate
            else contextlib.nullcontext()
        )
        with patch_ctx:
            raw = infer_fn(tokenizer, **infer_kwargs)

        if isinstance(raw, str) and raw.strip():
            decoded = raw
        elif isinstance(raw, (list, tuple)) and raw:
            decoded = str(raw[0])
        else:
            decoded = _read_infer_output_dir(out_dir)

    aborted = bool(rep_criteria.aborted) if rep_criteria is not None else False
    if not aborted and detect_repetition_loop(decoded):
        aborted = True
    return _extract_svg_block(decoded), aborted


def _run_single_attempt(
    model: Any,
    tokenizer: Any,
    transformers: Any,
    torch: Any,
    padded_image: Image.Image,
    device: str,
    temperature: float,
    max_new_tokens: int,
    *,
    warn_missing_hooks: bool = True,
) -> tuple[str, bool]:
    """Run one inference attempt via native ``model.infer`` (or explicit ``generate`` fallback)."""
    if callable(getattr(model, "infer", None)):
        return _run_via_model_infer(
            model,
            tokenizer,
            transformers,
            padded_image,
            temperature,
            max_new_tokens,
            warn_missing_hooks=warn_missing_hooks,
        )

    if not callable(getattr(model, "generate", None)):
        raise RuntimeError(
            "Loaded model exposes neither `infer()` (baidu/Unlimited-SVG) nor `generate()`."
        )

    tok = getattr(tokenizer, "tokenizer", tokenizer)
    if callable(tokenizer):
        try:
            inputs = tokenizer(text=DEFAULT_PROMPT, images=padded_image, return_tensors="pt")
        except TypeError:
            inputs = tokenizer(DEFAULT_PROMPT, return_tensors="pt")
    else:
        inputs = tok(DEFAULT_PROMPT, return_tensors="pt")

    if hasattr(inputs, "to"):
        inputs = inputs.to(device)
    else:
        inputs = {
            k: v.to(device) if hasattr(v, "to") else v
            for k, v in inputs.items()
        }

    input_ids = inputs["input_ids"]
    prompt_len = int(input_ids.shape[-1])

    stopping_base = getattr(transformers, "StoppingCriteria", object)
    criteria_list_cls = getattr(transformers, "StoppingCriteriaList", list)
    rep_criteria = _make_repetition_stopping_criteria(stopping_base, tok, prompt_len)

    gen_kwargs: dict[str, Any] = {
        **inputs,
        "max_new_tokens": max_new_tokens,
        "stopping_criteria": criteria_list_cls([rep_criteria]),
    }
    if temperature <= 0.0:
        gen_kwargs["do_sample"] = False
    else:
        gen_kwargs["do_sample"] = True
        gen_kwargs["temperature"] = temperature
        gen_kwargs["top_p"] = 0.9

    with torch.inference_mode():
        output_ids = model.generate(**gen_kwargs)

    generated_ids = output_ids[0][prompt_len:]
    decoded = tok.decode(generated_ids, skip_special_tokens=True)
    aborted = bool(rep_criteria.aborted) or detect_repetition_loop(decoded)
    return _extract_svg_block(decoded), aborted


def _score_candidate(orig_png: bytes, svg_text: str) -> float:
    if not svg_text or "<svg" not in svg_text.lower():
        return -1.0
    try:
        from cutloom.eval.diff import compare_raster_to_svg

        return float(compare_raster_to_svg(orig_png, svg_text).ssim)
    except Exception:
        logger.debug("Candidate SSIM scoring failed", exc_info=True)
        return -1.0


def generate_svg(
    image_path: Path | str,
    *,
    model_id: str = DEFAULT_MODEL_ID,
    candidates: int = 1,
    strip_bg: bool = False,
    progress_cb: Callable[..., Any] | None = None,
    max_new_tokens: int = 8192,
    attn_implementation: str = DEFAULT_ATTN_IMPLEMENTATION,
) -> GenerationResult:
    """Generate a sanitized SVG from a local raster image using Unlimited-SVG.

    All heavy GPU imports (``torch``, ``transformers``, ``huggingface_hub``) happen
    lazily inside this function so offline CLI commands and tests stay lightweight.
    Uses ``baidu/Unlimited-SVG``'s native ``model.infer(...)`` API when available,
    defaulting to ``attn_implementation="eager"`` and prompt ``"<image> SVG:"``.
    When the backend exposes temperature control, greedy repetition loops trigger
    adaptive retries ``[0.0, 0.3, 0.6]`` and ``candidates > 1`` ranks Best-of-N
    samples by raster-to-SVG SSIM. When ``model.infer`` lacks those hooks, emits
    an explicit warning instead of pretending retries steered sampling.
    ``loop_aborted`` reflects whether the winning returned candidate hit a loop.
    """
    if candidates < 1:
        raise ValueError(f"candidates must be >= 1, got {candidates}")

    from cutloom.svg.sanitize import sanitize_svg

    torch, transformers, _hf_hub = _import_gpu_deps()
    device = _check_vram_warning(torch)

    _emit_progress(progress_cb, "preprocess", 0.05, "Loading and padding image")
    orig_image = load_image_utf8(image_path)
    orig_rgb = _flatten_to_rgb(ImageOps.exif_transpose(orig_image))
    orig_png = _image_to_png_bytes(orig_rgb)
    padded_image, crop_box = pad_image_for_inference(orig_image, size=DEFAULT_PAD_SIZE)

    _emit_progress(progress_cb, "load_model", 0.15, f"Loading {model_id}")
    model, tokenizer = _load_model_and_processor(
        model_id, torch, transformers, device, attn_implementation=attn_implementation
    )

    _has_infer, supports_temp, supports_stopping = _infer_capabilities(model)
    if not supports_temp and (candidates > 1):
        msg = (
            f"model.infer() does not accept `temperature`; running 1 call instead of "
            f"{candidates} identical candidates."
        )
        logger.warning(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    temperatures_tried: list[float] = []
    attempts = 0
    best_svg = ""
    best_ssim = -1.0
    best_aborted = False
    best_sanitize_report: Any = None

    if candidates == 1 or not supports_temp:
        schedule = list(ADAPTIVE_TEMPERATURES) if supports_temp else [ADAPTIVE_TEMPERATURES[0]]
        for idx, temp in enumerate(schedule):
            attempts += 1
            temperatures_tried.append(temp)
            _emit_progress(
                progress_cb,
                "generate",
                0.25 + 0.6 * (idx / max(len(schedule), 1)),
                f"Generating SVG (attempt {attempts}, temp={temp})",
            )
            raw_svg, aborted = _run_single_attempt(
                model,
                tokenizer,
                transformers,
                torch,
                padded_image,
                device,
                temp,
                max_new_tokens,
                warn_missing_hooks=(idx == 0),
            )
            sanitized, san_report = sanitize_svg(
                raw_svg, crop_box=crop_box, strip_bg=strip_bg
            )
            ssim = _score_candidate(orig_png, sanitized)

            if ssim > best_ssim or (best_svg == "" and sanitized):
                best_svg = sanitized
                best_ssim = ssim
                best_aborted = aborted
                best_sanitize_report = san_report

            if not aborted and "<svg" in sanitized.lower():
                break
    else:
        plan = _build_temperature_plan(candidates)
        max_attempts = max(candidates, len(ADAPTIVE_TEMPERATURES))
        for idx, temp in enumerate(plan):
            if attempts >= max_attempts:
                break
            attempts += 1
            temperatures_tried.append(temp)
            _emit_progress(
                progress_cb,
                "generate",
                0.25 + 0.65 * (idx / len(plan)),
                f"Generating candidate {idx + 1}/{len(plan)} (temp={temp})",
            )
            raw_svg, aborted = _run_single_attempt(
                model,
                tokenizer,
                transformers,
                torch,
                padded_image,
                device,
                temp,
                max_new_tokens,
                warn_missing_hooks=(idx == 0),
            )
            sanitized, san_report = sanitize_svg(
                raw_svg, crop_box=crop_box, strip_bg=strip_bg
            )
            ssim = _score_candidate(orig_png, sanitized)
            if ssim > best_ssim or (best_svg == "" and sanitized):
                best_svg = sanitized
                best_ssim = ssim
                best_aborted = aborted
                best_sanitize_report = san_report

            # If a greedy candidate looped and we have budget, try the next higher temperature.
            if aborted and attempts < max_attempts and temp == 0.0:
                retry_temp = ADAPTIVE_TEMPERATURES[1]
                attempts += 1
                temperatures_tried.append(retry_temp)
                raw_retry, retry_aborted = _run_single_attempt(
                    model,
                    tokenizer,
                    transformers,
                    torch,
                    padded_image,
                    device,
                    retry_temp,
                    max_new_tokens,
                    warn_missing_hooks=False,
                )
                sanitized_retry, retry_report = sanitize_svg(
                    raw_retry, crop_box=crop_box, strip_bg=strip_bg
                )
                retry_ssim = _score_candidate(orig_png, sanitized_retry)
                if retry_ssim > best_ssim:
                    best_svg = sanitized_retry
                    best_ssim = retry_ssim
                    best_aborted = retry_aborted
                    best_sanitize_report = retry_report

    _emit_progress(progress_cb, "done", 1.0, "SVG generation complete")
    return GenerationResult(
        svg_text=best_svg,
        crop_box=crop_box,
        attempts=attempts,
        best_ssim=max(best_ssim, 0.0) if best_ssim >= 0.0 else 0.0,
        temperatures_tried=temperatures_tried,
        loop_aborted=best_aborted,
        sanitize_report=best_sanitize_report,
    )
