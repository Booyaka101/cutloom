"""Generate original procedural demo assets for CutLoom."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

DEMO_DIR = Path(__file__).resolve().parent


def _star_points(cx: float, cy: float, outer_r: float, inner_r: float, n: int = 5) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(n * 2):
        angle = -math.pi / 2 + i * math.pi / n
        r = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    return pts


def write_clipped_logo_svg(path: Path) -> None:
    star_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in _star_points(0.0, 0.0, 26.0, 11.0))
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">
  <defs>
    <style>
      .cls-1 {{ fill: #1d4ed8; }}
      .cls-2 {{ fill: #f59e0b; }}
    </style>
    <linearGradient id="g1" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#dc2626"/>
      <stop offset="100%" stop-color="#991b1b"/>
    </linearGradient>
    <linearGradient id="g1" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#059669"/>
      <stop offset="100%" stop-color="#047857"/>
    </linearGradient>
    <clipPath id="halfClip">
      <rect x="0" y="0" width="100" height="200"/>
    </clipPath>
    <polygon id="starShape" points="{star_pts}"/>
  </defs>
  <rect x="14" y="14" width="172" height="172" rx="18" class="cls-1"/>
  <g clip-path="url(#halfClip)">
    <circle cx="100" cy="100" r="68" fill="url(#g1)"/>
  </g>
  <use href="#starShape" x="132" y="76" class="cls-2"/>
  <text x="100" y="156" font-family="Arial, sans-serif" font-size="38" font-weight="bold" text-anchor="middle" fill="#f8fafc">CUT</text>
  <!-- 1 stray confetti speck (0.9mm at 80mm width -> 2.25px) -->
  <rect x="26" y="28" width="2.2" height="2.2" fill="#f59e0b"/>
  <!-- 1 intentional 1.0mm i-dot (2.5px at 80mm width) -->
  <circle cx="170" cy="34" r="1.25" fill="#f8fafc"/>
</svg>
"""
    path.write_text(svg, encoding="utf-8")


def write_laser_enclosure_panel_svg(path: Path) -> None:
    svg = """<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100">
  <rect x="8" y="8" width="144" height="84" rx="10" fill="#d97706"/>
  <circle cx="20" cy="20" r="4" fill="#f6f6f3"/>
  <circle cx="140" cy="20" r="4" fill="#f6f6f3"/>
  <circle cx="20" cy="80" r="4" fill="#f6f6f3"/>
  <circle cx="140" cy="80" r="4" fill="#f6f6f3"/>
  <rect x="46" y="34" width="68" height="32" rx="4" fill="#f6f6f3"/>
  <line x1="36" y1="12" x2="36" y2="88" fill="none" stroke="#0055ff" stroke-width="1"/>
  <line x1="124" y1="12" x2="124" y2="88" fill="none" stroke="#0055ff" stroke-width="1"/>
  <text x="80" y="54" font-family="Arial, sans-serif" font-size="13" font-weight="bold" text-anchor="middle" fill="#1c1c1a">PANEL A</text>
</svg>
"""
    path.write_text(svg, encoding="utf-8")


def write_gradient_sticker_svg(path: Path) -> None:
    svg = """<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">
  <defs>
    <linearGradient id="skyGrad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#1d4ed8"/>
      <stop offset="50%" stop-color="#06b6d4"/>
      <stop offset="100%" stop-color="#10b981"/>
    </linearGradient>
    <radialGradient id="sunGrad" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#fef08a"/>
      <stop offset="60%" stop-color="#f59e0b"/>
      <stop offset="100%" stop-color="#dc2626"/>
    </radialGradient>
  </defs>
  <rect x="12" y="12" width="176" height="176" rx="34" fill="#1e293b"/>
  <rect x="22" y="22" width="156" height="156" rx="26" fill="url(#skyGrad)"/>
  <circle cx="100" cy="100" r="50" fill="url(#sunGrad)"/>
</svg>
"""
    path.write_text(svg, encoding="utf-8")


def write_flat_badge_png(path: Path) -> None:
    # Supersample 2x for crisp edges on the non-square 600x300 badge.
    w, h = 1200, 600
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Outer cobalt rounded pill.
    draw.rounded_rectangle((48, 48, w - 48, h - 48), radius=120, fill=(29, 78, 216))
    # Inner white border ring.
    draw.rounded_rectangle((78, 78, w - 78, h - 78), radius=96, outline=(248, 250, 252), width=22)
    # Amber disc on the left.
    draw.ellipse((160, 140, 480, 460), fill=(245, 158, 11))
    # White star inside the disc.
    draw.polygon(_star_points(320, 300, 110, 46, n=5), fill=(248, 250, 252))
    # Crimson ribbon bar + emerald diamond on the right.
    draw.rounded_rectangle((540, 190, 1040, 310), radius=30, fill=(220, 38, 38))
    draw.polygon([(790, 340), (920, 420), (790, 500), (660, 420)], fill=(16, 185, 129))

    out = img.resize((600, 300), Image.Resampling.NEAREST)
    out.save(path, format="PNG")


def generate_all(out_dir: Path = DEMO_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = [
        out_dir / "clipped_logo.svg",
        out_dir / "laser_enclosure_panel.svg",
        out_dir / "gradient_sticker.svg",
        out_dir / "flat_badge_600x300.png",
    ]
    write_clipped_logo_svg(files[0])
    write_laser_enclosure_panel_svg(files[1])
    write_gradient_sticker_svg(files[2])
    write_flat_badge_png(files[3])
    return files


def main() -> None:
    generated = generate_all()
    for p in generated:
        print(f"Generated {p.name} ({p.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
