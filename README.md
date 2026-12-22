# CutLoom

Local raster-to-vector, 2D CAM cut-prep, and machine-embroidery studio for **vinyl cutters**, **laser cutters**, and **embroidery machines**.

CutLoom runs 100% locally on CPU for SVG sanitization, flat-color tracing, centerline laser tracing, CAM cut preparation, DXF/ZIP export, and `.PES`/`.DST` stitch generation, with optional local GPU neural tracing via `baidu/Unlimited-SVG`.

![CutLoom Stitch Sim workbench with Brother 4x4 hoop overlay, underlay toggle, and sew-out playback scrubber](docs/screenshots/stitch-sim-hoop.png)

![CutLoom Laser Centerline mode digitized into single-pass bean stitches](docs/screenshots/centerline-bean-stitch.png)

## Quick Start (No Command Line)

- **Try in your browser (no install):** [cutloom.fly.dev](https://cutloom.fly.dev) (runs all CPU vinyl, laser, and embroidery lanes; sleeps when idle so the first load may take a few seconds, and files stay ephemeral).
- **Download Windows Desktop App (no Python required):** Grab `CutLoom-windows-x64.zip` from [GitHub Releases](https://github.com/Booyaka101/cutloom/releases/latest), unzip, and double-click `CutLoom.exe`. Keep the console window open while you work. *(Unsigned builds trigger Windows SmartScreen on first launch; click More info -> Run anyway.)*
- **Run with Docker:**

```bash
docker build -t cutloom .
docker run --rm -p 7860:7860 cutloom
```

## Three Machine Lanes

1. **Vinyl Cutters (Cricut, Silhouette)**: Real geometric `<clipPath>` intersection, system-font `<text>` outlining with kerning, Illustrator `<style>` CSS inlining, `<use>` expansion, duplicate ID repair, stroke expansion to filled outlines, punch-through or layered boolean prep, HTV horizontal `mirror_x` and `90°` rotation, die-cut sticker `offset_mm` contours, outer backing layer generation, layer merge/delete/recolor/reorder, step-and-repeat sheet tiling, per-sliver keep/drop, Oracal 651 / Siser HTV CIEDE2000 snapping, Cricut mat-limit warnings and mat overlays, clean mm-unit SVGs, and per-color layer-pack ZIPs.
2. **Laser Cutters (LightBurn)**: R2010 (`AC1024`) DXF exports with mm units, distinct ACI and RGB `true_color` layers, corner-aware cubic Bezier and exact `CIRCLE` curve fitting, `kerf_mm` exterior/hole compensation, single-pass open `SCORE` fold lines, laser bed overlays, and skeletonized raster centerline tracing (`--tracer centerline`).
3. **Embroidery Machines (Brother `.PES`, Tajima `.DST`)**: Scanline tatami fill with edge-run/perpendicular underlay, pull compensation, micro lock stitches, nearest-neighbor chain/polygon routing, running/bean stitches for open score paths, jump subdivision (`<= 11.5 mm`), DMC/Madeira thread palettes or exact layer-color matching, Brother hoop overlays, interactive `Stitch Sim` playback scrubber, stitch/underlay/trim/travel/runtime stats, and direct `to-embroidery` export.

## Compatibility & Validation Status

CutLoom `0.3.0` is a **beta** release. Exports are validated automatically via strict round-trip checks with open-source readers and schema rules:

- **SVG**: XML parse (`xml.etree.ElementTree`), explicit `mm` dimensions and `viewBox`, unique IDs, no `<text>`, `<clipPath>`, `<filter>`, `<image>`, `<use>`, empty `<g>`, cut-path `transform`, or scientific-notation/`-0.0` numeric attributes, plus `resvg-py` render-back.
- **DXF**: `ezdxf` re-open and `audit()` verifying `AC1024`, `$INSUNITS=4` (mm), distinct layers, and zero audit errors.
- **PES / DST**: `pyembroidery.read()` re-open verifying non-empty finite stitches, positive bounds, and `max_step_mm <= 12.1 mm`.

Exports have **not yet** been tested inside proprietary Cricut Design Space, Silhouette Studio, LightBurn desktop apps, or on physical embroidery machines. If an import behaves unexpectedly, please file a report using the broken-SVG issue template (`broken_svg.yml`) with the offending input and machine/app version.

## For Developers, CLI & Optional GPU

CPU-first core (offline SVG prep, classic + centerline trace, DXF/ZIP, embroidery, web UI):

```bash
py -3.12 -m pip install cutloom
```

Or from source in editable mode:

```bash
py -3.12 -m pip install -e ".[dev]"
```

Optional local GPU neural inference (`baidu/Unlimited-SVG`, RTX 4090 / 14+ GB VRAM recommended):

```bash
py -3.12 -m pip install -e ".[gpu]"
```

## Quick Start

Check your environment:

```bash
cutloom doctor
```

Launch the local CAD/CAM workbench UI (or double-click `launch.bat` on Windows):

```bash
cutloom ui --host 127.0.0.1 --port 8765
```

Prepare an SVG for vinyl or laser cutting:

```bash
cutloom prep-svg input.svg --out-svg cut.svg --out-dxf cut.dxf --report report.json --width-mm 80 --mode punch-through --palette oracal-651 --offset-mm 3.0
```

Trace a flat-color PNG on CPU (or `--tracer centerline` for single-pass laser lines):

```bash
cutloom convert sticker.png --tracer classic --out-svg cut.svg --out-dxf cut.dxf --zip pack.zip --width-mm 100
```

Convert an SVG directly to Brother `.PES` and Tajima `.DST`:

```bash
cutloom to-embroidery logo.svg --out-pes logo.pes --out-dst logo.dst --width-mm 90 --palette dmc
```

Batch process a directory:

```bash
cutloom batch ./inputs ./outputs --width-mm 100 --mode punch-through --zip pack.zip
```

## Measured Local GPU Performance

Tested end-to-end on Windows 11 with an NVIDIA GeForce RTX 4090 (24 GB VRAM, PyTorch 2.6.0+cu126, `transformers==4.46.3`, `baidu/Unlimited-SVG`, `1200x600` non-square badge):

- Cold run (load + generate): `67.2 s` (`20.4 s` load, `44.3 s` generate for 798 tokens)
- Warm run: `33.0 s`
- Peak VRAM: `12.67 GB` allocated / `13.31 GB` reserved (all 11 MoEGate layers guarded in FP32)
- Output quality: `SSIM = 0.8203`, `overlap_area_mm2 = 0.0`, DXF `AC1024` `25/25` closed polylines, `0` audit errors

## Repository Layout

- `src/cutloom/svg/` - XML repair, CSS/use/clipPath/filter/pattern handling, font outlining, gradient extraction
- `src/cutloom/eval/` - `resvg-py` rendering (with physical-unit normalization), SSIM/MSE, diff heatmaps
- `src/cutloom/cam/` - polygon prep, offset/kerf, punch-through/layered booleans, curve fitting, palettes, SVG/DXF/ZIP export
- `src/cutloom/embroidery.py` - tatami/running digitizer, `.PES`/`.DST` export, Stitch Sim preview data
- `src/cutloom/inference/` - classic CPU trace, skeleton centerline trace, lazy-loaded `baidu/Unlimited-SVG` wrapper
- `src/cutloom/server.py` & `web/` - FastAPI backend and light drafting-mat React/Vite workbench (incl. Stitch Sim)
- `demo/` - procedural sample assets and runnable `generate_demos.py` / `run_demos.py` benchmark suite

## License

Copyright (C) 2026 Christo Bosch (Booyaka101).

CutLoom is dual-licensed under the **GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)**. See [LICENSE](LICENSE) for details.

**Commercial License:** For commercial licensing without AGPL-3.0-or-later copyleft obligations, contact Christo Bosch (`Booyaka101`) at cbosch101@gmail.com.
