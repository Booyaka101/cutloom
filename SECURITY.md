# Security Policy

CutLoom runs locally on your machine with no cloud uploads or telemetry.

## Reporting a Vulnerability

Please report security issues privately rather than opening a public GitHub issue:

- Contact: Christo Bosch (`Booyaka101`)
- Email: `cbosch101@gmail.com`

Include reproduction steps, affected version, OS/Python version, and any sample SVG or raster file (do not send sensitive personal data).

## Supported Versions

Only the latest release on `main` receives security fixes.

## Security Design Notes

- SVG and XML parsing uses `lxml` in recovery mode without executing scripts or fetching external network resources.
- No shell command execution is performed on user-supplied filenames or SVG content.
- Optional neural model inference loads Hugging Face weights locally only when explicitly requested via `--tracer neural` (or `auto` on CUDA systems with GPU extras installed).
- Uploaded job files in the local web workbench are stored in an ephemeral bounded temp directory keyed by opaque hex IDs with strict path traversal checks.
