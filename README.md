<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/banner-light.svg">
  <img alt="CutLoom: local raster-to-vector, 2D CAM cut-prep, and embroidery studio" src=".github/assets/banner-light.svg" width="100%">
</picture>

<p align="center">
  <a href="https://cutloom.fly.dev"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-1-dark.svg"><img alt="Launch live demo" src=".github/assets/btn-1-light.svg" height="34"></picture></a>
  &nbsp;
  <a href="https://github.com/Booyaka101/cutloom/releases/latest"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-2-dark.svg"><img alt="Windows desktop release" src=".github/assets/btn-2-light.svg" height="34"></picture></a>
  &nbsp;
  <a href="#quick-start"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-3-dark.svg"><img alt="Quick start" src=".github/assets/btn-3-light.svg" height="34"></picture></a>
</p>

<p align="center">
  <a href="https://github.com/Booyaka101/cutloom/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Booyaka101/cutloom/ci.yml?branch=main&style=flat-square&labelColor=181816&color=1f6f4a"></a>
  <img alt="Status" src="https://img.shields.io/badge/beta-v0.5.0-c24d2c?style=flat-square&labelColor=181816">
  <a href="https://cutloom.fly.dev"><img alt="Live Demo" src="https://img.shields.io/badge/demo-cutloom.fly.dev-5c5a54?style=flat-square&labelColor=181816"></a>
  <a href="./LICENSE"><img alt="License" src="https://img.shields.io/badge/license-AGPL--3.0-5c5a54?style=flat-square&labelColor=181816"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> &nbsp;&middot;&nbsp;
  <a href="#three-machine-lanes">Machine Lanes</a> &nbsp;&middot;&nbsp;
  <a href="#pipeline">Pipeline</a> &nbsp;&middot;&nbsp;
  <a href="#telemetry">Telemetry</a> &nbsp;&middot;&nbsp;
  <a href="#reference-and-deep-dives">Reference</a> &nbsp;&middot;&nbsp;
  <a href="#license">License</a>
</p>

Local raster-to-vector, 2D CAM cut-prep, and machine-embroidery studio for **vinyl cutters**, **laser cutters**, and **embroidery machines**. Runs 100% locally on CPU for SVG sanitization, flat-color tracing, centerline laser tracing, CAM cut preparation, DXF/ZIP export, auto-satin and tatami digitizing, and multi-brand `.PES`/`.DST`/`.JEF`/`.VP3`/`.EXP`/`.XXX` stitch generation, with optional local GPU neural tracing via `baidu/Unlimited-SVG`.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/stitch-sim-hoop.png" alt="CutLoom Stitch Sim workbench with Auto-Satin lettering, sew-out stats, and 6-format machine file export" width="100%">
      <br><sub><b>Stitch Sim Workbench</b>: Auto-satin lettering, tatami fills, sew-out playback scrubber, and 6-format machine downloads.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/centerline-bean-stitch.png" alt="CutLoom Laser Centerline mode digitized into single-pass bean stitches" width="100%">
      <br><sub><b>Laser Centerline Mode</b>: Single-pass centerline tracing digitized into bean stitches.</sub>
    </td>
  </tr>
</table>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg">
  <img alt="" src=".github/assets/divider-light.svg" width="100%">
</picture>

## Quick Start

No command line required:

| Option | How to run | Notes |
| --- | --- | --- |
| **Browser** | Open [cutloom.fly.dev](https://cutloom.fly.dev) | Runs all CPU vinyl, laser, and embroidery lanes. Sleeps when idle, so first load takes a few seconds; files stay ephemeral. |
| **Windows Desktop** | Grab `CutLoom-windows-x64.zip` from [GitHub Releases](https://github.com/Booyaka101/cutloom/releases/latest) | Unzip and double-click `CutLoom.exe`. Keep the console window open while working. No Python required. |
| **Docker** | `docker build -t cutloom . && docker run --rm -p 7860:7860 cutloom` | Self-hosted web UI on port `7860`. |

> [!NOTE]
> Unsigned Windows builds trigger Windows SmartScreen on first launch. Click **More info** and then **Run anyway**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/demo-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/demo-light.svg">
  <img alt="CutLoom CLI conversion and round-trip verification replay" src=".github/assets/demo-light.svg" width="100%">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg">
  <img alt="" src=".github/assets/divider-light.svg" width="100%">
</picture>

## Three Machine Lanes

| Lane | Targets & Outputs | Capabilities |
| --- | --- | --- |
| **Vinyl Cutters** | Cricut, Silhouette (`SVG`, layer-pack `ZIP`) | Real geometric `<clipPath>` intersection, system-font `<text>` outlining with kerning, Illustrator `<style>` CSS inlining, `<use>` expansion, duplicate ID repair, stroke expansion to filled outlines, punch-through or layered boolean prep, HTV horizontal `mirror_x` and 90° rotation, die-cut sticker `offset_mm` contours, outer backing layer generation, layer merge/delete/recolor/reorder, step-and-repeat sheet tiling, per-sliver keep/drop, Oracal 651 / Siser HTV CIEDE2000 snapping, Cricut mat-limit warnings and mat overlays, clean mm-unit SVGs |
| **Laser Cutters** | LightBurn (`DXF` R2010 `AC1024`) | Millimeter units, distinct ACI and RGB `true_color` layers, corner-aware cubic Bezier and exact `CIRCLE` curve fitting, `kerf_mm` exterior/hole compensation, single-pass open `SCORE` fold lines, laser bed overlays, skeletonized raster centerline tracing (`--tracer centerline`) |
| **Embroidery Machines** | Brother `.PES`, Tajima `.DST`, Janome `.JEF`, Viking/Pfaff `.VP3`, Melco/Bernina `.EXP`, Singer `.XXX` | Auto-satin column digitizer (distance-transform width routing, T/X junction splitting, closed loops, center-walk/contour underlay, inner-corner short-stitch relief, staggered split-satin), per-layer stitch mode overrides (`auto`/`tatami`/`satin`/`run`/`bean`), fabric stabilization presets (`light_cotton`, `patch_twill`, `stretchy_knit`, `cap`), scanline tatami fill with edge-run/perpendicular underlay, pull compensation, micro lock stitches, nearest-neighbor routing, running/bean stitches for open score paths, jump subdivision (`<= 11.5 mm`), DMC/Madeira thread palettes or exact layer-color matching, Brother hoop overlays, interactive `Stitch Sim` playback scrubber, stitch/satin/underlay/trim/travel/runtime stats, direct `to-embroidery` export |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg">
  <img alt="" src=".github/assets/divider-light.svg" width="100%">
</picture>

## Pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/pipeline-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/pipeline-light.svg">
  <img alt="CutLoom 4-stage CAM and embroidery pipeline" src=".github/assets/pipeline-light.svg" width="100%">
</picture>

```diff
- <svg viewBox="0 0 800 400">
-   <defs><clipPath id="mask"><rect width="400" height="400"/></clipPath></defs>
-   <g transform="scale(0.5)" clip-path="url(#mask)">
-     <text class="label">LOGO</text>
-   </g>
- </svg>
+ <svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="40mm" viewBox="0 0 80 40">
+   <g id="layer-01-oracal-black">
+     <path id="cut-001" d="M 10.0 8.5 L 42.0 8.5 ... Z" fill="#161614"/>
+   </g>
+ </svg>
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg">
  <img alt="" src=".github/assets/divider-light.svg" width="100%">
</picture>

## Telemetry

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/metrics-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/metrics-light.svg">
  <img alt="CutLoom RTX 4090 benchmark and round-trip audit metrics" src=".github/assets/metrics-light.svg" width="100%">
</picture>

> [!WARNING]
> **Beta 0.5.0 validation status.** Exports are automatically checked with strict round-trip open-source readers (`xml.etree.ElementTree`, `resvg-py`, `ezdxf`, and `pyembroidery`), but have **not yet** been tested inside proprietary Cricut Design Space, Silhouette Studio, LightBurn desktop apps, or on physical embroidery machines. If an import behaves unexpectedly, please file a report with the broken-SVG issue template (`broken_svg.yml`) including the input file and machine/app version.

## Reference and Deep Dives

<details>
<summary><strong>Developer install, CLI commands, and optional GPU setup</strong></summary>

CPU-first core (offline SVG prep, classic + centerline trace, DXF/ZIP, embroidery, web UI):

```bash
py -3.12 -m pip install cutloom
# or editable from source:
py -3.12 -m pip install -e ".[dev]"
```

Optional local GPU neural inference (`baidu/Unlimited-SVG`, RTX 4090 / 14+ GB VRAM recommended):

```bash
py -3.12 -m pip install -e ".[gpu]"
```

Common CLI commands:

```bash
# Check environment
cutloom doctor

# Launch local CAD/CAM workbench UI (or double-click launch.bat on Windows)
cutloom ui --host 127.0.0.1 --port 8765

# Prepare an SVG for vinyl or laser cutting
cutloom prep-svg input.svg --out-svg cut.svg --out-dxf cut.dxf --report report.json \
  --width-mm 80 --mode punch-through --palette oracal-651 --offset-mm 3.0

# Trace a flat-color PNG on CPU (or --tracer centerline for single-pass laser lines)
cutloom convert sticker.png --tracer classic --out-svg cut.svg --out-dxf cut.dxf \
  --zip pack.zip --width-mm 100

# Convert an SVG directly to multi-brand stitch files with fabric presets and per-layer overrides
cutloom to-embroidery logo.svg --pes logo.pes --dst logo.dst --jef logo.jef \
  --vp3 logo.vp3 --exp logo.exp --xxx logo.xxx \
  --width-mm 90 --palette dmc --fabric-preset stretchy_knit \
  --layer-stitch layer-01=tatami --layer-stitch layer-02=satin

# Batch process a directory
cutloom batch ./inputs ./outputs --width-mm 100 --mode punch-through --zip pack.zip
```

</details>

<details>
<summary><strong>Automated validation checks and RTX 4090 benchmark</strong></summary>

**Round-trip format checks:**

- **SVG**: XML parse (`xml.etree.ElementTree`), explicit `mm` dimensions and `viewBox`, unique IDs, no `<text>`, `<clipPath>`, `<filter>`, `<image>`, `<use>`, empty `<g>`, cut-path `transform`, or scientific-notation/`-0.0` numeric attributes, plus `resvg-py` render-back.
- **DXF**: `ezdxf` re-open and `audit()` verifying `AC1024`, `$INSUNITS=4` (mm), distinct layers, and zero audit errors.
- **PES / DST / JEF / VP3 / EXP / XXX**: `pyembroidery.read()` re-open verifying non-empty finite stitches, positive bounds, thread tables on color-bearing formats (`.pes`, `.jef`, `.vp3`, `.xxx`), and `max_step_mm <= 12.1 mm`.

**Measured local GPU performance** (Windows 11, NVIDIA GeForce RTX 4090 24 GB VRAM, PyTorch 2.6.0+cu126, `transformers==4.46.3`, `baidu/Unlimited-SVG`, `1200x600` non-square badge):

| Metric | Result |
| --- | --- |
| Cold run (load + generate) | `67.2 s` (`20.4 s` load, `44.3 s` generate for 798 tokens) |
| Warm run | `33.0 s` |
| Peak VRAM | `12.67 GB` allocated / `13.31 GB` reserved (all 11 MoEGate layers guarded in FP32) |
| Output quality | `SSIM = 0.8203`, `overlap_area_mm2 = 0.0`, DXF `AC1024` `25/25` closed polylines, `0` audit errors |

</details>

<details>
<summary><strong>Repository layout</strong></summary>

| Path | Role |
| --- | --- |
| `src/cutloom/svg/` | XML repair, CSS/use/clipPath/filter/pattern handling, font outlining, gradient extraction |
| `src/cutloom/eval/` | `resvg-py` rendering (with physical-unit normalization), SSIM/MSE, diff heatmaps |
| `src/cutloom/cam/` | Polygon prep, offset/kerf, punch-through/layered booleans, curve fitting, palettes, SVG/DXF/ZIP export |
| `src/cutloom/embroidery.py` | Auto-satin + tatami/running digitizer, 6-format export (`.pes`/`.dst`/`.jef`/`.vp3`/`.exp`/`.xxx`), Stitch Sim preview data |
| `src/cutloom/inference/` | Classic CPU trace, skeleton centerline trace, lazy-loaded `baidu/Unlimited-SVG` wrapper |
| `src/cutloom/server.py` & `web/` | FastAPI backend and light drafting-mat React/Vite workbench (incl. Stitch Sim) |
| `demo/` | Procedural sample assets and runnable `generate_demos.py` / `run_demos.py` benchmark suite |

</details>

## License

Copyright (C) 2026 Christo Bosch (Booyaka101).

CutLoom is dual-licensed under the **GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)** and a **Commercial License** (contact Christo Bosch at `cbosch101@gmail.com`). See [LICENSE](LICENSE) for details.
