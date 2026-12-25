# CutLoom Progress

## Current State: v0.4.0 (Verified)

CutLoom v0.4.0 adds an automatic satin-column embroidery digitizer and 6-format multi-brand machine embroidery export (`.pes`, `.dst`, `.jef`, `.vp3`, `.exp`, `.xxx`), while preserving full backwards compatibility with v0.3.0 tatami/running digitizing and all vinyl/laser CAM workflows.

## Verified Working

- **Auto-satin column digitizer (`src/cutloom/embroidery.py`)**:
  - `stitch_mode` (`auto` | `tatami` | `satin`), `satin_max_width_mm` (default `6.5 mm`), and `satin_split_mm` (default `7.0 mm`) on `layers_to_embroidery()` and `svg_to_embroidery()`.
  - Local 0.2 mm/px rasterization with `scipy.ndimage.distance_transform_edt` + `skimage.morphology.skeletonize` routes narrow strokes (`1.0 mm` to `satin_max_width_mm`) to `_satin_polygon_stitches()` and wider regions to `_tatami_polygon_stitches()`.
  - Skeleton branch extraction (reusing `classic_trace._trace_skeleton_chains`) cleanly splits T/X junctions and handles closed loops (`'O'`), smooths stair-stepping, extends free leaf endpoints to flat endcaps, and intersects bounded normals with `poly.buffer(pull_comp_mm)`.
  - Emits center-walk underlay (`< 3.0 mm`) or inset contour underlay (`>= 3.0 mm`) resampled at running-stitch length, applies inner-corner short-stitch relief below `0.35 * row_spacing_mm`, inserts staggered split-satin midpoints above `satin_split_mm` (always `<= 11.5 mm`), and wraps entries/exits with `_emit_lock_tie()`.
  - `EmbroideryStats.satin_stitches` and `embroidery_preview_dict()["stats"]["satin_stitches"]` exposed end-to-end.
- **Multi-format embroidery export**:
  - `EMBROIDERY_FORMATS = ('pes', 'dst', 'jef', 'vp3', 'exp', 'xxx')` mapped to `pyembroidery.write_*` via `write_embroidery_files(..., extra_paths=...)`.
  - Round-trip verified via `pyembroidery.read()` across all 6 formats with finite stitches, positive bounds, thread tables on `.pes`/`.jef`/`.vp3`/`.xxx`, and `max_step_mm <= 12.1 mm`.
- **CLI, FastAPI server, layer-pack ZIPs, and Web UI**:
  - `--jef`, `--vp3`, `--exp`, `--xxx`, `--stitch-mode`, `--satin-max-width` wired across `to-embroidery`, `prep-svg`, `convert`, and `batch`.
  - `POST /api/embroidery`, `GET /api/download/{job_id}/{kind}`, and layer-pack ZIPs updated for all 6 formats and satin controls.
  - React/Vite workbench updated (`Auto | Tatami | Satin` segmented control, `Satin max W`, `Split satin`, `Satin` stat cell, 6-format Machine Files grid, 6-format Export dropdown, fuller satin stroke rendering), built (`web/dist`), driven live via headless Playwright with zero console/network errors, and screenshot refreshed at `docs/screenshots/stitch-sim-hoop.png`.
- **Test suite**: 150 tests passing (`143` existing + `7` new comprehensive tests in `tests/test_embroidery_satin.py`).

## Concrete Next Steps (Future Roadmap)

1. **Physical sew-out calibration**: test exported `.pes`, `.dst`, `.jef`, `.vp3`, `.exp`, and `.xxx` files on real Brother, Janome, Viking, and Tajima hardware to tune default pull compensation (`0.15-0.25 mm`) and split-satin density per fabric preset (cotton, twill, pique knit, cap).
2. **Fabric stabilization presets**: add one-click embroidery fabric presets in `Stitch` tab (Light Cotton, Patch Twill, Stretchy Knit, Cap) that set coordinated `row_spacing_mm`, `underlay`, `pull_comp_mm`, and `satin_max_width_mm`.
3. **Interactive per-layer stitch type override**: let makers override `Auto / Tatami / Satin` per individual color layer in the inspector (for example forcing a 5 mm border to tatami or an 8 mm script header to split-satin independently).
4. **Satin angle / stitch-direction hints and auto-feathering**: add optional user-drawn stitch direction guides and variable-width tapered satin column endings for serif tips and narrow leaf points.
5. **Commercial brand thread charts and multi-brand hoop overlays**: add Janome/Robison-Anton/Isacord thread palettes and Janome/Viking/Tajima hoop presets alongside the Brother 4x4/5x7/6x10 hoops.
