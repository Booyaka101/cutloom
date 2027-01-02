import { useEffect, useRef, useState } from "react";
import type { PaletteCatalogEntry } from "../types";
import { ChevronDownIcon } from "./Icons";

interface LayerSwatchPickerProps {
  anchorRect: DOMRect;
  currentHex: string;
  palettes: Record<string, PaletteCatalogEntry>;
  preferredPalette?: string | null;
  onPick: (hex: string) => void;
  onClose: () => void;
}

const HEX_RE = /^#[0-9a-fA-F]{6}$/;

export function LayerSwatchPicker({
  anchorRect,
  currentHex,
  palettes,
  preferredPalette,
  onPick,
  onClose,
}: LayerSwatchPickerProps) {
  const ref = useRef<HTMLDivElement | null>(null);
  const paletteIds = Object.keys(palettes);
  const defaultPal =
    preferredPalette && palettes[preferredPalette]
      ? preferredPalette
      : paletteIds[0] ?? "";
  const [selectedPal, setSelectedPal] = useState(defaultPal);
  const [customHex, setCustomHex] = useState(currentHex.toLowerCase());

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [onClose]);

  const swatches = palettes[selectedPal]?.swatches ?? [];
  const top = Math.min(anchorRect.bottom + 4, Math.max(8, window.innerHeight - 280));
  const left = Math.min(anchorRect.left, Math.max(8, window.innerWidth - 252));

  return (
    <div
      ref={ref}
      className="swatch-popover"
      style={{ top: `${Math.round(top)}px`, left: `${Math.round(left)}px` }}
      role="dialog"
      aria-label="Choose layer color"
    >
      <div className="swatch-pop-head">
        <span className="insp-title">Layer Color</span>
        <button type="button" className="insp-link-btn" onClick={onClose}>
          Close
        </button>
      </div>

      {paletteIds.length > 0 && (
        <div className="select-wrap">
          <select
            className="custom-select cl-select"
            value={selectedPal}
            onChange={(e) => setSelectedPal(e.target.value)}
          >
            {paletteIds.map((pid) => (
              <option key={pid} value={pid}>
                {palettes[pid].label ?? palettes[pid].name ?? pid}
              </option>
            ))}
          </select>
          <ChevronDownIcon />
        </div>
      )}

      <div className="swatch-grid">
        {swatches.map((s) => (
          <button
            key={`${selectedPal}-${s.code}`}
            type="button"
            className={`swatch-cell ${
              s.hex.toLowerCase() === currentHex.toLowerCase() ? "active" : ""
            }`}
            style={{ background: s.hex }}
            title={`${s.code} ${s.name} (${s.hex})`}
            aria-label={`${s.code} ${s.name}`}
            onClick={() => {
              onPick(s.hex.toLowerCase());
              onClose();
            }}
          />
        ))}
      </div>

      <form
        className="swatch-custom-row"
        onSubmit={(e) => {
          e.preventDefault();
          if (HEX_RE.test(customHex.trim())) {
            onPick(customHex.trim().toLowerCase());
            onClose();
          }
        }}
      >
        <input
          type="color"
          className="swatch-native-color"
          value={HEX_RE.test(customHex) ? customHex : "#d94e2a"}
          onChange={(e) => setCustomHex(e.target.value)}
        />
        <input
          type="text"
          className="swatch-hex-input"
          value={customHex}
          onChange={(e) => setCustomHex(e.target.value)}
          placeholder="#rrggbb"
        />
        <button
          type="submit"
          className="insp-link-btn"
          disabled={!HEX_RE.test(customHex.trim())}
        >
          Set
        </button>
      </form>
    </div>
  );
}
