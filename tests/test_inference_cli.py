"""Tests for Unlimited-SVG inference wrapper and CutLoom CLI."""

from __future__ import annotations

import contextlib
import json
import sys
import types
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from PIL import Image

from cutloom.cli import _run_prep_pipeline, main
from cutloom.inference.engine import (
    ADAPTIVE_TEMPERATURES,
    DEFAULT_PROMPT,
    GenerationResult,
    _check_vram_warning,
    _extract_svg_block,
    _load_model_and_processor,
    _run_single_attempt,
    apply_moegate_fp32_guard,
    clear_model_cache,
    detect_repetition_loop,
    generate_svg,
    is_moe_gate_module,
    load_image_utf8,
    pad_image_for_inference,
)


def _sample_complex_svg() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">'
        "<defs>"
        '<linearGradient id="g1"><stop offset="0%" stop-color="#ff0000"/><stop offset="100%" stop-color="#aa0000"/></linearGradient>'
        '<linearGradient id="g1"><stop offset="0%" stop-color="#0000ff"/><stop offset="100%" stop-color="#0000aa"/></linearGradient>'
        '<clipPath id="clip1"><rect x="0" y="0" width="200" height="200"/></clipPath>'
        "</defs>"
        '<g clip-path="url(#clip1)">'
        '<circle cx="90" cy="90" r="55" fill="url(#g1)"/>'
        '<rect x="60" y="60" width="80" height="80" fill="#ff2222"/>'
        '<circle cx="155" cy="55" r="22" fill="none" stroke="#00aa00" stroke-width="4"/>'
        '<rect x="10" y="10" width="1.5" height="1.5" fill="#111111"/>'
        "</g>"
        "</svg>"
    )


class TestPaddingAndCrop:
    def test_landscape_1200x600_inverse_crop(self) -> None:
        img = Image.new("RGB", (1200, 600), (255, 0, 0))
        padded, crop = pad_image_for_inference(img, size=2048)

        assert padded.size == (2048, 2048)
        assert padded.mode == "RGB"
        # Top and bottom bars must be neutral gray (127, 127, 127).
        assert padded.getpixel((1024, 10)) == (127, 127, 127)
        assert padded.getpixel((1024, 2038)) == (127, 127, 127)
        # Center must contain original red content.
        assert padded.getpixel((1024, 1024))[0] > 200

        assert crop.x == pytest.approx(0.0)
        assert crop.y == pytest.approx(256.0)
        assert crop.width == pytest.approx(1024.0)
        assert crop.height == pytest.approx(512.0)
        assert crop.orig_w == 1200
        assert crop.orig_h == 600

    def test_portrait_600x1200_inverse_crop(self) -> None:
        img = Image.new("RGB", (600, 1200), (0, 128, 255))
        padded, crop = pad_image_for_inference(img, size=2048)

        assert padded.size == (2048, 2048)
        assert padded.getpixel((10, 1024)) == (127, 127, 127)
        assert padded.getpixel((2038, 1024)) == (127, 127, 127)
        assert crop.x == pytest.approx(256.0)
        assert crop.y == pytest.approx(0.0)
        assert crop.width == pytest.approx(512.0)
        assert crop.height == pytest.approx(1024.0)

    def test_rgba_flattened_onto_white(self) -> None:
        img = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
        img.putpixel((200, 200), (200, 0, 0, 255))
        padded, _crop = pad_image_for_inference(img, size=1024)

        assert padded.mode == "RGB"
        # Transparent pixel must flatten to white, not black.
        assert padded.getpixel((100, 100)) == (255, 255, 255)

    def test_exif_orientation_transpose(self) -> None:
        img = Image.new("RGB", (800, 400), (20, 180, 90))
        exif = img.getexif()
        exif[274] = 6  # Rotate 90 CW -> effective size becomes 400x800.
        # Reload with EXIF bytes embedded just like a camera photo.
        import io

        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif.tobytes())
        buf.seek(0)
        loaded = Image.open(buf)
        padded, crop = pad_image_for_inference(loaded, size=2048)

        assert padded.size == (2048, 2048)
        assert crop.orig_w == 400
        assert crop.orig_h == 800
        assert crop.x == pytest.approx(256.0)
        assert crop.y == pytest.approx(0.0)
        assert crop.width == pytest.approx(512.0)
        assert crop.height == pytest.approx(1024.0)

    def test_non_ascii_windows_path_load(self, tmp_path: Path) -> None:
        unicode_dir = tmp_path / "café_デザイン"
        unicode_dir.mkdir()
        img_path = unicode_dir / "sticker_図.png"
        Image.new("RGB", (64, 32), (10, 20, 30)).save(img_path)

        loaded = load_image_utf8(img_path)
        assert loaded.size == (64, 32)
        assert loaded.getpixel((1, 1)) == (10, 20, 30)


class TestRepetitionLoopDetector:
    def test_detects_greedy_single_token_stall(self) -> None:
        assert detect_repetition_loop("<path d=\"M 0 0 " + "1 " * 20) is True

    def test_detects_repeated_chunk_stall(self) -> None:
        assert detect_repetition_loop("<path d=\"" + "L 10 10 " * 10) is True

    def test_detects_unbroken_char_stall(self) -> None:
        assert detect_repetition_loop("abc" + "9" * 40) is True
        assert detect_repetition_loop("M0,0" * 20) is True

    def test_ignores_normal_svg_and_short_text(self) -> None:
        normal_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<path d="M 10 20 L 30 40 L 50 60 L 70 80 L 90 100 Z" fill="#ff0000"/>'
            '<circle cx="40" cy="40" r="12" fill="#00ff00"/>'
            "</svg>"
        )
        assert detect_repetition_loop(normal_svg) is False
        assert detect_repetition_loop("1 1 1") is False
        assert detect_repetition_loop("") is False
        assert detect_repetition_loop(" " * 120) is False


class TestExtractSvgBlock:
    def test_strips_markdown_fence(self) -> None:
        raw = "Here you go:\n```svg\n<svg><rect width='10' height='10'/></svg>\n```\nDone."
        assert _extract_svg_block(raw) == "<svg><rect width='10' height='10'/></svg>"

    def test_salvages_truncated_svg(self) -> None:
        raw = "Output: <svg xmlns='http://www.w3.org/2000/svg'><path d='M 0 0"
        assert _extract_svg_block(raw).startswith("<svg")


class _FakeTensor:
    def __init__(self, dtype: str, device_type: str = "cuda") -> None:
        self.dtype = dtype
        self.device = types.SimpleNamespace(type=device_type)

    def is_floating_point(self) -> bool:
        return self.dtype in {"bfloat16", "float16", "float32"}

    def to(self, dtype: str) -> "_FakeTensor":
        return _FakeTensor(dtype=dtype, device_type=self.device.type)


class _FakeAmpRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    @contextlib.contextmanager
    def autocast(self, device_type: str = "cpu", enabled: bool = True):
        self.calls.append((device_type, enabled))
        yield


class _FakeMoEGate:
    def __init__(self) -> None:
        self.seen_dtypes: list[str] = []
        self.to_calls: list[str] = []

    def to(self, dtype: str) -> "_FakeMoEGate":
        self.to_calls.append(dtype)
        return self

    def forward(self, hidden_states: _FakeTensor) -> _FakeTensor:
        self.seen_dtypes.append(hidden_states.dtype)
        return hidden_states


class _FakeLinear:
    def forward(self, x: _FakeTensor) -> _FakeTensor:
        return x


class _FakeModel:
    def __init__(self) -> None:
        self.gate = _FakeMoEGate()
        self.gate_proj = _FakeLinear()
        self.proj = _FakeLinear()

    def named_modules(self):
        yield "", self
        yield "model.layers.0.mlp.gate", self.gate
        yield "model.layers.0.mlp.gate_proj", self.gate_proj
        yield "model.layers.0.self_attn.q_proj", self.proj


class TestMoEGateGuard:
    def test_module_matching(self) -> None:
        class MoEGate:
            pass

        class TopKRouter:
            pass

        assert is_moe_gate_module("layers.0.mlp.gate", _FakeLinear()) is True
        assert is_moe_gate_module("layers.0.block", MoEGate()) is True
        assert is_moe_gate_module("layers.0.block", TopKRouter()) is True
        assert is_moe_gate_module("layers.0.mlp.gate_proj", _FakeLinear()) is False
        assert is_moe_gate_module("layers.0.self_attn.q_proj", _FakeLinear()) is False

    def test_guard_disables_autocast_and_casts_fp32(self) -> None:
        amp = _FakeAmpRecorder()
        fake_torch = types.SimpleNamespace(
            Tensor=_FakeTensor,
            float32="float32",
            amp=amp,
        )
        model = _FakeModel()

        count = apply_moegate_fp32_guard(model, torch_module=fake_torch)
        assert count == 1
        assert model.gate.to_calls == ["float32"]

        # Idempotent re-application must not double-wrap.
        assert apply_moegate_fp32_guard(model, torch_module=fake_torch) == 0

        inp = _FakeTensor("bfloat16", device_type="cuda")
        out = model.gate.forward(inp)
        assert model.gate.seen_dtypes == ["float32"]
        assert amp.calls == [("cuda", False)]
        assert out.dtype == "bfloat16"


class TestGenerateSvgOrchestration:
    def test_missing_gpu_deps_raises_actionable_error(self, tmp_path: Path) -> None:
        img = tmp_path / "x.png"
        Image.new("RGB", (64, 64), (255, 0, 0)).save(img)

        with patch.dict(sys.modules, {"torch": None}):
            with pytest.raises(RuntimeError, match=r"cutloom\[gpu\]"):
                generate_svg(img)

    def test_low_vram_warning(self) -> None:
        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(
                is_available=lambda: True,
                get_device_properties=lambda _idx: types.SimpleNamespace(
                    name="Test GPU 13GB",
                    total_memory=13 * (1024**3),
                ),
            )
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            device = _check_vram_warning(fake_torch)

        assert device == "cuda"
        assert any("13.0 GB VRAM" in str(w.message) and "< 14 GB" in str(w.message) for w in caught)

    def test_load_model_uses_real_automodel_autotokenizer_eager_contract(self) -> None:
        clear_model_cache()
        captured: dict = {}

        class _FakeTokenizer:
            @classmethod
            def from_pretrained(cls, model_id, **kwargs):
                captured["tok_id"] = model_id
                captured["tok_kwargs"] = kwargs
                return object()

        class _FakeLoadedModel:
            def eval(self):
                captured["eval_called"] = True
                return self

            def cuda(self):
                captured["cuda_called"] = True
                return self

            def to(self, _device):
                captured["to_device"] = _device
                return self

            def named_modules(self):
                return iter(())

        class _FakeAutoModel:
            @classmethod
            def from_pretrained(cls, model_id, **kwargs):
                captured["model_id"] = model_id
                captured["model_kwargs"] = kwargs
                return _FakeLoadedModel()

        fake_torch = types.SimpleNamespace(bfloat16="bfloat16", float32="float32")
        fake_transformers = types.SimpleNamespace(
            AutoTokenizer=_FakeTokenizer,
            AutoModel=_FakeAutoModel,
        )

        with patch("cutloom.inference.engine._resolve_model_path", return_value="baidu/Unlimited-SVG"):
            _load_model_and_processor("baidu/Unlimited-SVG", fake_torch, fake_transformers, "cuda")
        assert captured["tok_id"] == "baidu/Unlimited-SVG"
        assert captured["tok_kwargs"] == {"trust_remote_code": True}
        assert captured["model_id"] == "baidu/Unlimited-SVG"
        assert captured["model_kwargs"] == {
            "trust_remote_code": True,
            "use_safetensors": True,
            "torch_dtype": "bfloat16",
            "attn_implementation": "eager",
            "low_cpu_mem_usage": True,
        }
        assert captured["eval_called"] is True
        assert captured["cuda_called"] is True
        clear_model_cache()

    def test_load_model_missing_safetensors_metadata_fallback(self, tmp_path: Path) -> None:
        clear_model_cache()
        (tmp_path / "model-00001-of-00001.safetensors").write_bytes(b"fake")
        captured: dict = {}

        class _FakeTokenizer:
            @classmethod
            def from_pretrained(cls, model_id, **kwargs):
                return object()

        class _FakeLoadedModel:
            def eval(self):
                return self

            def cuda(self):
                return self

            def named_modules(self):
                return iter(())

        class _FakeAutoModel:
            @classmethod
            def from_pretrained(cls, model_id, **kwargs):
                captured["model_id"] = model_id
                captured["model_kwargs"] = kwargs
                return _FakeLoadedModel()

        class _FakeSafeOpen:
            def __init__(self, path, framework=None, device=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def metadata(self):
                return None

        fake_st = types.SimpleNamespace(safe_open=_FakeSafeOpen)
        fake_st_torch = types.SimpleNamespace(load_file=lambda _p: {"dummy": 1})
        fake_torch = types.SimpleNamespace(bfloat16="bfloat16", float32="float32")
        fake_transformers = types.SimpleNamespace(
            AutoTokenizer=_FakeTokenizer,
            AutoModel=_FakeAutoModel,
        )

        with patch.dict(
            sys.modules,
            {"safetensors": fake_st, "safetensors.torch": fake_st_torch},
        ):
            _load_model_and_processor(str(tmp_path), fake_torch, fake_transformers, "cuda")

        assert captured["model_id"] == str(tmp_path)
        assert captured["model_kwargs"]["low_cpu_mem_usage"] is False
        assert captured["model_kwargs"]["state_dict"] == {"dummy": 1}
        clear_model_cache()

    def test_real_model_infer_patches_generate_and_restores(self) -> None:
        svg_out = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect width="1024" height="1024" fill="#00aa00"/></svg>'
        gen_calls: list[dict] = []

        class _FakeIds:
            shape = (1, 17)

        class _BaiduLikeModel:
            def __init__(self, should_fail: bool = False) -> None:
                self.should_fail = should_fail

            def generate(self, **kwargs):
                gen_calls.append(dict(kwargs))
                return "ok"

            def infer(
                self,
                tokenizer,
                prompt="",
                image_file="",
                output_path="",
                base_size=1024,
                image_size=640,
                crop_mode=True,
                test_compress=False,
                save_results=False,
                eval_mode=False,
            ):
                if self.should_fail:
                    raise RuntimeError("boom")
                self.generate(
                    input_ids=_FakeIds(),
                    temperature=0.0,
                    eos_token_id=1,
                    max_new_tokens=8192,
                    no_repeat_ngram_size=35,
                    use_cache=True,
                )
                return svg_out

        padded = Image.new("RGB", (2048, 2048), (127, 127, 127))
        model = _BaiduLikeModel()
        orig_gen = model.generate

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            raw0, aborted0 = _run_single_attempt(
                model,
                object(),
                object(),
                object(),
                padded,
                "cuda",
                temperature=0.0,
                max_new_tokens=2048,
            )
            raw1, aborted1 = _run_single_attempt(
                model,
                object(),
                object(),
                object(),
                padded,
                "cuda",
                temperature=0.3,
                max_new_tokens=2048,
            )

        assert caught == []
        assert raw0 == svg_out and aborted0 is False
        assert raw1 == svg_out and aborted1 is False
        assert "generate" not in model.__dict__
        assert model.generate == orig_gen

        assert gen_calls[0]["no_repeat_ngram_size"] == 0
        assert gen_calls[0]["repetition_penalty"] == 1
        assert gen_calls[0]["max_new_tokens"] == 2048
        assert gen_calls[0]["do_sample"] is False
        assert "temperature" not in gen_calls[0]
        assert gen_calls[0]["stopping_criteria"][0].prompt_len == 17

        assert gen_calls[1]["do_sample"] is True
        assert gen_calls[1]["temperature"] == 0.3
        assert gen_calls[1]["top_p"] == 0.9

        # Ensure model.generate is restored even when infer() raises.
        failing_model = _BaiduLikeModel(should_fail=True)
        with pytest.raises(RuntimeError, match="boom"):
            _run_single_attempt(
                failing_model,
                object(),
                object(),
                object(),
                padded,
                "cuda",
                temperature=0.0,
                max_new_tokens=2048,
            )
        assert "generate" not in failing_model.__dict__

    def test_real_model_infer_contract_and_warnings(self, tmp_path: Path) -> None:
        captured: dict = {}
        svg_out = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect x="0" y="0" width="1024" height="1024" fill="#ff0000"/></svg>'

        class _FakeUnlimitedSvgModel:
            def infer(
                self,
                tokenizer,
                prompt="",
                image_file="",
                output_path="",
                base_size=1024,
                image_size=640,
                crop_mode=True,
                eval_mode=False,
            ):
                captured["tokenizer"] = tokenizer
                captured["prompt"] = prompt
                captured["base_size"] = base_size
                captured["image_size"] = image_size
                captured["crop_mode"] = crop_mode
                captured["eval_mode"] = eval_mode
                img_path = Path(image_file)
                assert img_path.is_file()
                with Image.open(img_path) as im:
                    captured["img_size"] = im.size
                assert Path(output_path).is_dir()
                return svg_out

        padded = Image.new("RGB", (2048, 2048), (127, 127, 127))
        sentinel_tok = object()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            raw, aborted = _run_single_attempt(
                _FakeUnlimitedSvgModel(),
                sentinel_tok,
                object(),
                object(),
                padded,
                "cuda",
                temperature=0.0,
                max_new_tokens=4096,
            )

        assert raw == svg_out
        assert aborted is False
        assert captured["tokenizer"] is sentinel_tok
        assert captured["prompt"] == DEFAULT_PROMPT
        assert captured["base_size"] == 2048
        assert captured["image_size"] == 2048
        assert captured["crop_mode"] is False
        assert captured["eval_mode"] is True
        assert captured["img_size"] == (2048, 2048)
        assert any("temperature" in str(w.message) for w in caught)
        assert any("stopping_criteria" in str(w.message) for w in caught)

    def test_real_model_infer_output_dir_fallback_and_posthoc_loop(self) -> None:
        looping_svg = '<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 ' + "1 " * 25

        class _FakeFileWritingModel:
            def infer(
                self,
                tokenizer,
                prompt="",
                image_file="",
                output_path="",
                base_size=1024,
                image_size=640,
                crop_mode=True,
                eval_mode=False,
            ):
                (Path(output_path) / "result.mmd").write_text(looping_svg, encoding="utf-8")
                return None

        padded = Image.new("RGB", (2048, 2048), (127, 127, 127))
        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            raw, aborted = _run_single_attempt(
                _FakeFileWritingModel(),
                object(),
                object(),
                object(),
                padded,
                "cuda",
                temperature=0.0,
                max_new_tokens=4096,
            )

        assert raw.startswith("<svg")
        assert aborted is True

    def test_generate_svg_native_infer_does_not_fake_temp_retries(self, tmp_path: Path) -> None:
        img = tmp_path / "native.png"
        Image.new("RGB", (200, 100), (255, 0, 0)).save(img)
        svg_loop = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><path d="M 0 0 ' + "1 " * 25

        class _NativeInferModel:
            calls = 0

            def infer(
                self,
                tokenizer,
                prompt="",
                image_file="",
                output_path="",
                base_size=1024,
                image_size=640,
                crop_mode=True,
                eval_mode=False,
            ):
                self.calls += 1
                return svg_loop

        model = _NativeInferModel()
        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(
                is_available=lambda: True,
                get_device_properties=lambda _idx: types.SimpleNamespace(
                    name="Test GPU 24GB", total_memory=24 * (1024**3)
                ),
            )
        )
        with (
            warnings.catch_warnings(record=True) as caught,
            patch("cutloom.inference.engine._import_gpu_deps", return_value=(fake_torch, object(), object())),
            patch("cutloom.inference.engine._load_model_and_processor", return_value=(model, object())),
            patch("cutloom.inference.engine._score_candidate", return_value=0.33),
        ):
            warnings.simplefilter("always")
            res = generate_svg(img, candidates=3)

        assert model.calls == 1
        assert res.attempts == 1
        assert res.temperatures_tried == [0.0]
        assert res.loop_aborted is True
        assert any("1 call instead of 3" in str(w.message) for w in caught)

    def test_adaptive_temperature_retry_and_best_of_n(self, tmp_path: Path) -> None:
        img = tmp_path / "sample.png"
        Image.new("RGB", (200, 100), (255, 0, 0)).save(img)

        svg_ok = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect x="0" y="256" width="1024" height="512" fill="#ff0000"/></svg>'
        svg_bad = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect x="0" y="256" width="100" height="100" fill="#0000ff"/></svg>'

        class _TempCapableModel:
            def generate(self, **kwargs):
                return None

        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(
                is_available=lambda: True,
                get_device_properties=lambda _idx: types.SimpleNamespace(
                    name="Test GPU 24GB", total_memory=24 * (1024**3)
                ),
            )
        )
        attempt_outputs = [(svg_bad, True), (svg_ok, False)]
        progress_events: list[str] = []

        def _fake_attempt(*args, **kwargs):
            return attempt_outputs.pop(0)

        def _fake_score(_png, svg_text):
            return 0.94 if "#ff0000" in svg_text else 0.12

        with (
            patch("cutloom.inference.engine._import_gpu_deps", return_value=(fake_torch, object(), object())),
            patch("cutloom.inference.engine._load_model_and_processor", return_value=(_TempCapableModel(), object())),
            patch("cutloom.inference.engine._run_single_attempt", side_effect=_fake_attempt),
            patch("cutloom.inference.engine._score_candidate", side_effect=_fake_score),
        ):
            res = generate_svg(
                img,
                candidates=1,
                progress_cb=lambda stage, _p, _m: progress_events.append(stage),
            )

        assert isinstance(res, GenerationResult)
        assert res.attempts == 2
        assert res.temperatures_tried == [ADAPTIVE_TEMPERATURES[0], ADAPTIVE_TEMPERATURES[1]]
        assert res.best_ssim == pytest.approx(0.94)
        assert res.loop_aborted is False
        assert "done" in progress_events

    def test_best_of_n_picks_highest_ssim(self, tmp_path: Path) -> None:
        img = tmp_path / "bestof.png"
        Image.new("RGB", (200, 100), (0, 255, 0)).save(img)

        svg_low = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect x="0" y="256" width="50" height="50" fill="#0000ff"/></svg>'
        svg_high = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect x="0" y="256" width="1024" height="512" fill="#00ff00"/></svg>'

        class _TempCapableModel:
            def generate(self, **kwargs):
                return None

        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(
                is_available=lambda: True,
                get_device_properties=lambda _idx: types.SimpleNamespace(
                    name="Test GPU 24GB", total_memory=24 * (1024**3)
                ),
            )
        )
        attempt_outputs = [(svg_low, False), (svg_high, False)]

        def _fake_attempt(*args, **kwargs):
            return attempt_outputs.pop(0)

        def _fake_score(_png, svg_text):
            return 0.91 if "#00ff00" in svg_text else 0.25

        with (
            patch("cutloom.inference.engine._import_gpu_deps", return_value=(fake_torch, object(), object())),
            patch("cutloom.inference.engine._load_model_and_processor", return_value=(_TempCapableModel(), object())),
            patch("cutloom.inference.engine._run_single_attempt", side_effect=_fake_attempt),
            patch("cutloom.inference.engine._score_candidate", side_effect=_fake_score),
        ):
            res = generate_svg(img, candidates=2)

        assert res.attempts == 2
        assert res.temperatures_tried == [0.0, 0.3]
        assert res.best_ssim == pytest.approx(0.91)
        assert "#00ff00" in res.svg_text
        assert res.loop_aborted is False


class TestCliCommands:
    def test_prep_svg_offline_end_to_end_with_unicode_paths(self, tmp_path: Path) -> None:
        ezdxf = pytest.importorskip("ezdxf")
        pytest.importorskip("shapely")
        pytest.importorskip("svgpathtools")
        pytest.importorskip("resvg_py")

        uni_dir = tmp_path / "出力_café"
        uni_dir.mkdir()
        in_svg = uni_dir / "fixture_図.svg"
        in_svg.write_text(_sample_complex_svg(), encoding="utf-8")

        out_svg = uni_dir / "out_cut.svg"
        out_dxf = uni_dir / "out_cut.dxf"
        out_report = uni_dir / "out_report.json"

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "prep-svg",
                str(in_svg),
                "--out-svg",
                str(out_svg),
                "--out-dxf",
                str(out_dxf),
                "--report",
                str(out_report),
                "--width-mm",
                "80",
                "--mode",
                "punch-through",
                "--min-sliver-mm",
                "1.5",
                "--registration-marks",
                "--weeding-box",
            ],
        )
        assert result.exit_code == 0, result.output
        assert out_svg.exists()
        assert out_dxf.exists()
        assert out_report.exists()

        svg_text = out_svg.read_text(encoding="utf-8")
        assert "<clipPath" not in svg_text
        assert 'mm"' in svg_text

        report = json.loads(out_report.read_text(encoding="utf-8"))
        assert report["overlap_area_mm2"] == pytest.approx(0.0, abs=1e-6)
        assert report["sliver_count"] >= 1

        doc = ezdxf.readfile(str(out_dxf))
        assert doc.dxfversion == "AC1024"  # R2010
        polylines = list(doc.modelspace().query("LWPOLYLINE"))
        assert len(polylines) >= 1

        # Verify --drop-slivers removes the tiny fragment.
        out_dropped = uni_dir / "dropped_report.json"
        res_drop = runner.invoke(
            main,
            [
                "prep-svg",
                str(in_svg),
                "--report",
                str(out_dropped),
                "--width-mm",
                "80",
                "--min-sliver-mm",
                "1.5",
                "--drop-slivers",
            ],
        )
        assert res_drop.exit_code == 0, res_drop.output
        dropped_report = json.loads(out_dropped.read_text(encoding="utf-8"))
        assert dropped_report["sliver_count"] == 0

    def test_batch_offline_svg_dir(self, tmp_path: Path) -> None:
        pytest.importorskip("shapely")
        pytest.importorskip("svgpathtools")
        pytest.importorskip("ezdxf")

        in_dir = tmp_path / "in"
        out_dir = tmp_path / "out"
        in_dir.mkdir()
        (in_dir / "a.svg").write_text(_sample_complex_svg(), encoding="utf-8")

        runner = CliRunner()
        res = runner.invoke(
            main,
            ["batch", str(in_dir), str(out_dir), "--dxf", "--report"],
        )
        assert res.exit_code == 0, res.output
        assert (out_dir / "a_cut.svg").exists()
        assert (out_dir / "a_cut.dxf").exists()
        assert (out_dir / "a_report.json").exists()

    def test_convert_surfaces_missing_gpu_error_cleanly(self, tmp_path: Path) -> None:
        img = tmp_path / "in.png"
        Image.new("RGB", (64, 64), (255, 255, 255)).save(img)

        runner = CliRunner()
        with patch.dict(sys.modules, {"torch": None}):
            res = runner.invoke(main, ["convert", str(img), "--tracer", "neural"])

        assert res.exit_code != 0
        assert "cutloom[gpu]" in res.output

    def test_doctor_reports_status(self) -> None:
        runner = CliRunner()
        res = runner.invoke(main, ["doctor"])
        assert "CutLoom Doctor" in res.output
        assert "resvg-py" in res.output
        assert "shapely" in res.output
        assert "ezdxf" in res.output
        assert "torch" in res.output
        assert res.exit_code in (0, 1)

    def test_run_prep_pipeline_avoids_double_sanitize(self) -> None:
        captured: dict = {}

        def _fake_sanitize(svg_text, strip_bg=False, **kwargs):
            captured["sanitize_calls"] = captured.get("sanitize_calls", 0) + 1
            return svg_text, object()

        def _fake_prepare_cut(svg_text, **kwargs):
            captured["prepare_kwargs"] = kwargs
            return object()

        with (
            patch("cutloom.svg.sanitize.sanitize_svg", side_effect=_fake_sanitize),
            patch("cutloom.cam.cutprep.prepare_cut", side_effect=_fake_prepare_cut),
        ):
            _run_prep_pipeline(
                "<svg/>",
                width_mm=80.0,
                mode="punch-through",
                num_colors=None,
                min_sliver_mm=1.5,
                drop_slivers=False,
                registration_marks=False,
                weeding_box=False,
                strip_bg=False,
            )

        assert captured["sanitize_calls"] == 1
        assert captured["prepare_kwargs"]["already_sanitized"] is True

    def test_convert_preserves_sanitize_report_without_resanitizing(self, tmp_path: Path) -> None:
        from cutloom.svg.sanitize import CropBox, SanitizeReport

        img = tmp_path / "badge.png"
        Image.new("RGB", (64, 64), (255, 0, 0)).save(img)
        report_out = tmp_path / "report.json"

        fake_san = SanitizeReport(
            duplicate_ids_fixed=2,
            clip_paths_removed=1,
            strokes_expanded=3,
            primitives_converted=4,
            xml_repaired=True,
            alpha_bg_dropped=False,
        )
        fake_gen = GenerationResult(
            svg_text='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect x="10" y="10" width="80" height="80" fill="#ff0000"/></svg>',
            crop_box=CropBox(0.0, 0.0, 1024.0, 1024.0, 64, 64),
            attempts=1,
            best_ssim=0.95,
            temperatures_tried=[0.0],
            loop_aborted=False,
            sanitize_report=fake_san,
        )

        runner = CliRunner()
        with (
            patch("cutloom.inference.engine.generate_svg", return_value=fake_gen),
            patch("cutloom.svg.sanitize.sanitize_svg", side_effect=AssertionError("must not re-sanitize")),
        ):
            res = runner.invoke(
                main,
                ["convert", str(img), "--tracer", "neural", "--report", str(report_out)],
            )

        assert res.exit_code == 0, res.output
        data = json.loads(report_out.read_text(encoding="utf-8"))
        assert data["sanitize"]["duplicate_ids_fixed"] == 2
        assert data["sanitize"]["clip_paths_removed"] == 1
        assert data["sanitize"]["strokes_expanded"] == 3
        assert data["sanitize"]["xml_repaired"] is True
