# Changelog

All notable changes to CutLoom are documented in this file.

## 0.6.0 - Booyaka v3 Design System & Workbench Polish (Beta)

### Added
- **Booyaka v3 theme system**: added `web/src/tokens.css` (Pure Paper light and Crisp Obsidian dark palettes with Signal Terracotta accent) and rebuilt `web/src/styles.css` with zero external CDN dependencies. Supports `localStorage["booyaka:theme"]`, `prefers-color-scheme` sync, and `?embed=1` mode.
- **Inline SVG icon set**: added `web/src/components/Icons.tsx` replacing Unicode glyphs across the topbar, command bar, inspector, sample menu, and onboarding cards.
- **Workbench navigation and diagnostics**: added a 46px instrument topbar, `/` layer filter input, `?` keyboard shortcuts popover, inline status metric ledger, and slide-over environment diagnostics drawer.

### Changed
- **Fallback API page and demo assets**: updated `src/cutloom/server.py` `_fallback_html()` to use matching v3 light/dark CSS variables, wired FastAPI `version` to `cutloom.__version__`, and refreshed legacy colors in `SAMPLE_DEMO_SVG`, `LayerSwatchPicker.tsx`, `RulerCanvas.tsx`, `StitchCanvas.tsx`, `ViewportPanel.tsx`, and `InspectorPanel.tsx`.

### Fixed
- **Dark-mode contrast and drawer accessibility**: switched `.sliver-act-btn:hover:not(:disabled)` text color to `var(--on-accent)` for readable contrast on dark-mode `--crimson`, removed closed `.slide-drawer` contents from tab order and pointer hit-testing, and restored `in²`/`mm²` superscripts in the status ledger.

## 0.5.0 - Per-Layer Stitch Overrides, Fabric Presets & Parity Fixes (Beta)

### Added
- **Fabric stabilization presets**: exported `FABRIC_PRESETS` (`light_cotton`, `patch_twill`, `stretchy_knit`, `cap`), `FABRIC_PRESET_LABELS`, `list_fabric_presets()`, and `resolve_embroidery_preset()` in `src/cutloom/embroidery.py` with coordinated `row_spacing_mm`, `pull_comp_mm`, `underlay`, `satin_max_width_mm`, and `satin_split_mm` values where explicit caller flags override preset defaults. Exposed `fabric_presets` on `GET /api/palettes`, `--fabric-preset` across CLI embroidery commands, and a `Fabric preset` selector in the web `Stitch` tab.
- **Per-layer stitch mode overrides**: added `layer_stitch_modes` (`auto`, `tatami`, `satin`, `run`, `bean`) and `normalize_layer_stitch_modes()` to `layers_to_embroidery()` and `svg_to_embroidery()`, matching `layer.id` and digitizing both exterior and interior rings via `_emit_ring_running()` when `run` or `bean` is selected. Exposed repeatable `--layer-stitch LAYER_ID=MODE` on CLI commands, `layer_stitch_modes` on `POST /api/embroidery`, per-layer dropdowns under `Layer Overrides` in the `Stitch` inspector, and `stitch_mode` badges on `StitchBlockPreview`, `embroidery_preview_dict()`, and Sew-out Stats.

### Fixed
- **Unified embroidery defaults**: exported canonical `EMBROIDERY_DEFAULTS` (`row_spacing_mm=0.4`, `stitch_length_mm=3.5`, `fill_angle_deg=45.0`, `trim_jump_mm=2.0`, `include_perimeter=True`, `underlay=True`, `pull_comp_mm=0.0`, `lock_stitches=True`, `score_stitch_type='run'`, `stitch_mode='auto'`, `satin_max_width_mm=6.5`, `satin_split_mm=7.0`) and reused it across `embroidery.py`, `cli.py`, `server.py`, and `web/src/presets.ts` so CLI, API, and UI produce matching stitch counts for identical inputs.
- **CLI `--satin-split` parity**: moved `--satin-split` into shared `_embroidery_tuning_options` so `prep-svg`, `convert`, `batch`, and `to-embroidery` all accept `--stitch-mode`, `--satin-max-width`, `--satin-split`, `--fabric-preset`, and `--layer-stitch`.
- **Transparent ZIP embroidery errors**: replaced the silent `except Exception: emb_result = None` swallow during `prep-svg`/`convert`/`batch` ZIP bundling with stderr `[WARN]` logging and a preflight report warning while still writing the ZIP. Parameter `ValueError`s fail fast with a non-zero exit code.
- **Symmetric `/api/embroidery` validation**: rejected unknown JSON keys on both `job_id` and `svg_text` requests (allowing cut-prep keys plus `svg_text`/`filename` only when `svg_text` is provided).
- **Docs and help text**: fixed duplicated `CutLoom` strings in `cli.py` and `inference/__init__.py`, and restored the dual-license commercial contact line (`cbosch101@gmail.com`) in `README.md`.

## 0.4.0 - Auto-Satin Digitizer & Multi-Brand Embroidery (Beta)

### Added
- **Auto-satin column digitizer**: added `stitch_mode` (`auto`, `tatami`, `satin`), `satin_max_width_mm` (default `6.5 mm`), and `satin_split_mm` (default `7.0 mm`) across `layers_to_embroidery()`, `svg_to_embroidery()`, CLI commands, FastAPI `/api/embroidery`, and the `Stitch` inspector tab. In `auto` mode, local 0.2 mm/px distance transform and skeletonization route narrow strokes (`1.0 mm` to `satin_max_width_mm`, such as outlined text and badge borders) to satin columns while keeping wide fills on scanline tatami.
- **Satin column stitch engine**: splits skeleton branches cleanly at T/X junctions and closed loops, intersects smoothed perpendicular normals against pull-compensated outlines, emits center-walk (`< 3.0 mm`) or inset contour (`>= 3.0 mm`) underlay, applies inner-corner short-stitch relief when inner rail spacing falls below `0.35 * row_spacing_mm`, inserts staggered split-satin midpoints above `satin_split_mm` (never exceeding `11.5 mm`), and wraps block entries/exits with micro lock stitches.
- **Multi-brand embroidery export**: added native Janome `.JEF`, Husqvarna Viking / Pfaff `.VP3`, Melco / Bernina `.EXP`, and Singer `.XXX` writers alongside Brother `.PES` and Tajima `.DST` (`EMBROIDERY_FORMATS`), exposed via `write_embroidery_files(..., extra_paths=...)`, CLI flags (`--jef`, `--vp3`, `--exp`, `--xxx`, `--stitch-mode`, `--satin-max-width`), `GET /api/download/{job_id}/{kind}`, per-color layer-pack ZIPs, and the web workbench `Export` menu and `Stitch` tab.
- **Satin telemetry**: added `satin_stitches` to `EmbroideryStats`, `embroidery_preview_dict()`, preflight embroidery reports, CLI summaries, and the `Stitch Sim` canvas and stats grid.

### Changed
- **Dependencies & packaging**: added `scipy>=1.11` to core `pyproject.toml` dependencies, `scipy.ndimage` to PyInstaller hidden imports, and `scipy`/`pyembroidery` checks to `cutloom doctor`.
- **Stitch Sim UI**: added a 3-way `Auto | Tatami | Satin` selector, `Satin max W` and `Split satin` controls, 1-click 6-format machine file downloads in the `Stitch` tab, and fuller satin column stroke rendering on the stitch preview canvas.

## 0.3.0 - Maker UX & Embroidery v2 (Beta)

### Added
- **Geometry transforms & sheet tiling**: `mirror_x` horizontal mirroring (enabled by default in the `Silhouette HTV` preset), `rotate_deg` (`0/90/180/270`), aspect-locked `W x H` controls, and step-and-repeat sheet tiling (`copies`, `copy_gap_mm`, `sheet_width_mm`) across CLI, API, and SVG/DXF/ZIP exports.
- **Layer editing**: multi-select layer merge, per-layer exclude/delete, cut/stitch order reordering, single-layer swatch overrides via `GET /api/palettes` or custom hex, and un-punched bottom backing/silhouette layer generation (`add_backing_layer`, `backing_offset_mm`).
- **Embroidery v2**: edge-run and perpendicular underlay (`underlay`), `pull_comp_mm` compensation, micro `lock_stitches`, nearest-neighbor polygon and bidirectional chain routing, running/bean stitch support for open `score_paths`, honest `palette="none"` hex preservation, and animated sew-out playback scrubber with underlay and jump toggles in `Stitch Sim`.
- **Workbench UI/UX**: 4-tab sticky inspector (`Layers`, `Setup`, `Stitch`, `Issues`), grouped `Export` dropdown with workflow-aware primary button, Undo/Redo (`Ctrl+Z`/`Ctrl+Shift+Z`), debounced `Auto` preview, physical Cricut/Laser/Brother mat, bed, and hoop overlays with `Fit`, draggable Split `Wipe` slider, CAD `Measure` caliper, demo thumbnails (`GET /api/demos`), empty-state workflow cards, plain-English tooltips, and `localStorage` preferences.

### Changed
- **Thread palette matching**: `Stitch Sim` and `POST /api/embroidery` default to `palette="none"` (matching layer colors) instead of silently snapping to DMC; exporting `PES`/`DST` from any tab syncs active Embroidery v2 parameters before download.
- **Units & validation**: consistent `mm`/`in` conversions (including `in²` overlap and `mm*` input markers) plus strict round-trip audit across SVG, DXF (`AC1024`), `.PES`, and `.DST` exports (including `mirror_x`, `rotate_deg=90`, backing layers, 4-up tiling, and score-only `run`/`bean` stitches).

## 0.2.0 - Unification Release (CutVector + CutLoom)

### Added
- **Embroidery export**: ported `pyembroidery` stitch generator supporting Brother `.PES` and Tajima `.DST` outputs, stitch preview data, DMC and Madeira thread palettes, and the `to-embroidery` CLI command.
- **Centerline laser tracing**: added `trace_raster_centerline` using `skimage.morphology.skeletonize` (`--tracer centerline`) to turn thick raster strokes into single-pass open SVG centerlines.
- **Die-cut sticker offset & laser kerf**: added `offset_mm` outer contour generation and `kerf_mm` cut compensation directly inside 2D CAM prep.
- **Per-color layer pack ZIP**: added `export_layer_pack_zip` bundling per-color SVGs, combined cut SVG, LightBurn DXF, preflight JSON, and optional `.PES`/`.DST` files.
- **Cricut mat limit warnings**: preflight now warns when output exceeds standard 11.5 x 11.5 in (292 x 292 mm) mats.
- **Release hygiene**: added GitHub Actions CI, broken-SVG issue template, `SECURITY.md`, and Windows `launch.bat`.

### Fixed
- **Curve fitting & palettes**: corner-aware Bezier/circle fitting, CIEDE2000 color snapping with expanded Oracal 651 blues/greens/neutrals, and per-layer exported node counts.
- **SVG sanitization**: real geometric `<clipPath>` intersection, system-font `<text>` outlining with format-0 kerning, `<style>` CSS inlining, `<use>` expansion, and `<defs>` first-definition gradient handling.
- **GPU inference**: aligned loader/runner with `baidu/Unlimited-SVG` `infer_hf.py`, added missing-metadata safetensors workaround, temporary `model.generate` control wrapper, and MoEGate FP32 autocast guard.
- **Dual licensing**: dual-licensed under AGPL-3.0-or-later and Commercial License (Christo Bosch, Booyaka101, cbosch101@gmail.com).
