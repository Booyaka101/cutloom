import { useEffect, useRef, useState } from "react";
import type { EmbroideryFormat, EmbroideryPreview, PrepResponse } from "../types";
import { ChevronDownIcon } from "./Icons";

export type ExportFormat = "svg" | "dxf" | EmbroideryFormat | "zip" | "report";

const EMBROIDERY_MENU_ITEMS: readonly {
  fmt: EmbroideryFormat;
  title: string;
  desc: string;
}[] = [
  { fmt: "pes", title: "Brother PES", desc: "Brother / Baby Lock, thread table" },
  { fmt: "dst", title: "Tajima DST", desc: "Industrial stitch format" },
  { fmt: "jef", title: "Janome JEF", desc: "Janome / Elna home machines" },
  { fmt: "vp3", title: "Viking / Pfaff VP3", desc: "Husqvarna Viking & Pfaff" },
  { fmt: "exp", title: "Melco / Bernina EXP", desc: "Commercial stitch-only format" },
  { fmt: "xxx", title: "Singer XXX", desc: "Singer / Compucon machines" },
];

interface ExportMenuProps {
  result: PrepResponse | null;
  embroidery: EmbroideryPreview | null;
  primaryFormat: "svg" | "dxf" | "pes" | "zip";
  disabled: boolean;
  disabledReason: string;
  onExport: (format: ExportFormat, url: string, fallbackName: string) => void;
}

const PRIMARY_LABELS: Record<"svg" | "dxf" | "pes" | "zip", string> = {
  svg: "Export SVG",
  dxf: "Export DXF",
  pes: "Export PES",
  zip: "Export ZIP",
};

export function ExportMenu({
  result,
  embroidery,
  primaryFormat,
  disabled,
  disabledReason,
  onExport,
}: ExportMenuProps) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ top: 38, right: 10 });
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent) => {
      const t = e.target as Node;
      if (wrapRef.current?.contains(t) || menuRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onResize = () => setOpen(false);
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onResize, true);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onResize, true);
    };
  }, [open]);

  const toggleMenu = () => {
    if (disabled) return;
    if (open) {
      setOpen(false);
      return;
    }
    const rect = btnRef.current?.getBoundingClientRect();
    if (rect) {
      setPos({
        top: Math.round(rect.bottom + 4),
        right: Math.max(8, Math.round(window.innerWidth - rect.right)),
      });
    }
    setOpen(true);
  };

  const urlFor = (fmt: ExportFormat): string => {
    if (!result) return "";
    if (
      fmt === "pes" ||
      fmt === "dst" ||
      fmt === "jef" ||
      fmt === "vp3" ||
      fmt === "exp" ||
      fmt === "xxx"
    ) {
      return embroidery?.downloads[fmt] ?? result.downloads[fmt] ?? "";
    }
    return result.downloads[fmt] ?? "";
  };

  const nameFor = (fmt: ExportFormat): string => {
    const stem = result?.download_stem || "design";
    if (fmt === "svg") return `${stem}_cut.svg`;
    if (fmt === "dxf") return `${stem}_cut.dxf`;
    if (fmt === "zip") return `${stem}_pack.zip`;
    if (fmt === "report") return `${stem}_report.json`;
    return `${stem}.${fmt}`;
  };

  const trigger = (fmt: ExportFormat) => {
    setOpen(false);
    const url = urlFor(fmt);
    if (!url || disabled) return;
    onExport(fmt, url, nameFor(fmt));
  };

  const hasLayers = (result?.layers.length ?? 0) > 0;
  const hasScore = (result?.score_path_count ?? 0) > 0;
  const embDisabled = disabled || (!hasLayers && !hasScore);

  return (
    <div ref={wrapRef} className="export-split">
      <button
        type="button"
        className="bar-btn bar-btn-primary export-main"
        disabled={disabled || (primaryFormat === "pes" && embDisabled)}
        title={disabled ? disabledReason : PRIMARY_LABELS[primaryFormat]}
        onClick={() => trigger(primaryFormat)}
      >
        {PRIMARY_LABELS[primaryFormat]}
      </button>
      <button
        ref={btnRef}
        type="button"
        className="bar-btn bar-btn-primary export-caret"
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="More export formats"
        title={disabled ? disabledReason : "All export formats"}
        onClick={toggleMenu}
      >
        <ChevronDownIcon className="btn-chevron" size={12} />
      </button>

      {open && (
        <div
          ref={menuRef}
          className="export-menu"
          role="menu"
          style={{ top: `${pos.top}px`, right: `${pos.right}px` }}
        >
          <div className="export-group-label">CUT / VINYL</div>
          <button
            type="button"
            role="menuitem"
            className="export-item"
            onClick={() => trigger("svg")}
          >
            <span className="export-item-title">Cricut SVG</span>
            <span className="export-item-desc">mm units, clean color layers</span>
          </button>

          <div className="export-group-label">LASER / CAD</div>
          <button
            type="button"
            role="menuitem"
            className="export-item"
            onClick={() => trigger("dxf")}
          >
            <span className="export-item-title">LightBurn DXF</span>
            <span className="export-item-desc">R2010 AC1024, ACI + true color</span>
          </button>

          <div className="export-group-label">EMBROIDERY</div>
          {EMBROIDERY_MENU_ITEMS.map((item) => (
            <button
              key={item.fmt}
              type="button"
              role="menuitem"
              className="export-item"
              disabled={embDisabled}
              onClick={() => trigger(item.fmt)}
            >
              <span className="export-item-title">{item.title}</span>
              <span className="export-item-desc">{item.desc}</span>
            </button>
          ))}

          <div className="export-group-label">BUNDLE / REPORT</div>
          <button
            type="button"
            role="menuitem"
            className="export-item"
            onClick={() => trigger("zip")}
          >
            <span className="export-item-title">Per-color ZIP pack</span>
            <span className="export-item-desc">All SVGs, DXF, report, 6 stitch formats</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="export-item"
            onClick={() => trigger("report")}
          >
            <span className="export-item-title">Preflight JSON</span>
            <span className="export-item-desc">Node counts, overlaps, slivers, warnings</span>
          </button>
        </div>
      )}
    </div>
  );
}
