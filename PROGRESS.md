# CutLoom Progress

## Current State: v0.5.0 (Verified)

CutLoom v0.5.0 adds per-layer stitch mode overrides (`auto`, `tatami`, `satin`, `run`, `bean`), one-click fabric stabilization presets (`light_cotton`, `patch_twill`, `stretchy_knit`, `cap`), and fixes four cross-layer CLI/server/web parity bugs from v0.4.0 while keeping full backwards compatibility with existing auto-satin, tatami, running, and CAM workflows.

## Verified Working

- **Shared defaults & fabric presets (`src/cutloom/embroidery.py`)**:
  - Canonical `EMBROIDERY_DEFAULTS` (`0.4 / 3.5 / 45.0 / 2.0 / True / True / 0.0 / True / run / auto / 6.5 / 7.0`) reused across `layers_to_embroidery()`, `svg_to_embroidery()`, `cli.py`, `server.py`, and `web/src/presets.ts`.
  - `FABRIC_PRESETS` (`light_cotton`, `patch_twill`, `stretchy_knit`, `cap`), `FABRIC_PRESET_LABELS`, `list_fabric_presets()`, and `resolve_embroidery_preset()` with explicit caller overrides winning over preset defaults.
- **Per-layer stitch mode overrides (`src/cutloom/embroidery.py`)**:
  - `layer_stitch_modes` and `normalize_layer_stitch_modes()` validate and apply `auto`, `tatami`, `satin`, `run`, and `bean` per `layer.id`.
  - `run` and `bean` digitize polygon exterior and interior hole rings via `_emit_ring_running()` with lock ties, trims between separated rings, and `<= 11.5 mm` subdivision.
  - `StitchBlockPreview.stitch_mode` and `embroidery_preview_dict()` report effective per-block mode (`satin`, `tatami`, `run`, `bean`, or `mixed`).
- **CLI, FastAPI server, and Web UI parity**:
  - Shared `_embroidery_tuning_options` gives `prep-svg`, `convert`, `batch`, and `to-embroidery` identical `--stitch-mode`, `--satin-max-width`, `--satin-split`, `--fabric-preset`, and repeatable `--layer-stitch LAYER_ID=MODE` flags.
  - ZIP embroidery failures emit stderr `[WARN]` output and append a preflight report warning instead of failing silently; invalid parameters fail fast with non-zero exit codes.
  - `GET /api/palettes` exposes `fabric_presets`, and `POST /api/embroidery` validates unknown JSON keys symmetrically for both `job_id` and `svg_text` payloads while supporting `fabric_preset` and `layer_stitch_modes`.
  - React/Vite workbench adds the `Fabric preset` selector, `Layer Overrides` dropdowns, and Sew-out Stats mode pills; verified live via headless Playwright with zero console/network errors and clean layout.
- **Test suite**: 154 tests passing (`150` existing + `4` new tests across `tests/test_embroidery_satin.py` and `tests/test_server.py`).

## Concrete Next Steps (Future Roadmap)

1. **Physical sew-out calibration**: test exported `.pes`, `.dst`, `.jef`, `.vp3`, `.exp`, and `.xxx` files on real Brother, Janome, Viking, and Tajima hardware to tune pull compensation and split-satin density for each fabric preset.
2. **Satin angle / stitch-direction hints and auto-feathering**: add optional user-drawn stitch direction guides and variable-width tapered satin column endings for serif tips and narrow leaf points.
3. **Commercial brand thread charts and multi-brand hoop overlays**: add Janome/Robison-Anton/Isacord thread palettes and Janome/Viking/Tajima hoop presets alongside the Brother 4x4/5x7/6x10 hoops.
