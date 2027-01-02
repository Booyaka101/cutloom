import {
  useEffect,
  useRef,
  useState,
  type PointerEvent,
  type WheelEvent,
} from "react";
import type { EmbroideryPreview, PrepResponse, SliverWarning } from "../types";
import { LaserIcon, StitchIcon, VinylIcon } from "./Icons";
import { MillimeterRuler } from "./RulerCanvas";
import { StitchCanvas } from "./StitchCanvas";

export type CanvasView = "original" | "cut" | "split" | "diff" | "layers" | "stitch";

export interface MachineEnvelope {
  id: string;
  label: string;
  kind: "mat" | "bed" | "hoop";
  width_mm: number;
  height_mm: number;
}

export interface ViewportDemoItem {
  id: string;
  title: string;
  filename: string;
  kind: "svg" | "raster";
  description?: string;
  thumbnail_data_url?: string | null;
}

interface MeasureSegment {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

interface ViewportPanelProps {
  view: CanvasView;
  unit: "mm" | "in";
  onToggleUnit: () => void;
  originalUrl: string | null;
  originalLabel: string;
  sourceKind: "svg" | "raster" | null;
  result: PrepResponse | null;
  embroidery: EmbroideryPreview | null;
  embroideryBusy: boolean;
  embroideryError: string | null;
  selectedLayerId: string | null;
  soloLayerId: string | null;
  hiddenLayerIds: Set<string>;
  hoveredSliver: SliverWarning | null;
  zoomCommand: { seq: number; kind: "fit" | "in" | "out" } | null;
  refImageName: string | null;
  onSelectLayer: (layerId: string | null) => void;
  onSoloLayer: (layerId: string) => void;
  onFileDropped: (file: File) => void;
  onReferenceImageSelected: (file: File) => void;
  onOpenPicker: () => void;
  onLoadSample: () => void;
  onCursorMmChange: (coords: { x: number; y: number } | null) => void;
  busy: boolean;
  progressText: string | null;
  error: string | null;
  installCommand: string | null;
  onDismissError: () => void;
  // Optional v0.3 props (backward-compatible)
  envelope?: MachineEnvelope | null;
  showEnvelope?: boolean;
  onToggleEnvelope?: () => void;
  measureActive?: boolean;
  onToggleMeasure?: () => void;
  onFitToEnvelope?: () => void;
  showUnderlay?: boolean;
  onToggleUnderlay?: () => void;
  demos?: ViewportDemoItem[];
  onSelectDemo?: (demo: ViewportDemoItem) => void;
  onStartWorkflow?: (presetId: string) => void;
}

const MM_PER_IN = 25.4;

function fmtDim(mm: number, unit: "mm" | "in"): string {
  return unit === "in" ? (mm / MM_PER_IN).toFixed(2) : mm.toFixed(1);
}

function svgToDataUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

function addPreviewSeamBleed(svg: string): string {
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(svg, "image/svg+xml");
    const root = doc.documentElement;
    if (!root || root.nodeName.toLowerCase() !== "svg") return svg;

    const vbAttr = root.getAttribute("viewBox");
    let span = 100;
    if (vbAttr) {
      const nums = vbAttr
        .trim()
        .split(/[\s,]+/)
        .map(Number);
      if (nums.length === 4 && nums.every(Number.isFinite)) {
        span = Math.max(nums[2], nums[3], 1);
      }
    }
    const bleed = (span * 0.0022).toFixed(4);
    const skipIds = new Set(["layer-score", "weeding-box", "registration-marks"]);

    const isInsideSkipped = (el: Element): boolean => {
      let cur: Element | null = el;
      while (cur) {
        const id = cur.getAttribute("id") || "";
        if (skipIds.has(id)) return true;
        cur = cur.parentElement;
      }
      return false;
    };

    doc.querySelectorAll("path, polygon, rect, circle, ellipse").forEach((el) => {
      if (isInsideSkipped(el)) return;
      const fill = el.getAttribute("fill");
      if (!fill || fill === "none" || fill.startsWith("url(")) return;
      const stroke = el.getAttribute("stroke");
      if (stroke && stroke !== "none") return;
      el.setAttribute("stroke", fill);
      el.setAttribute("stroke-width", bleed);
      el.setAttribute("stroke-linejoin", "round");
    });

    return new XMLSerializer().serializeToString(doc);
  } catch {
    return svg;
  }
}

function extractOverlaySvg(
  cricutSvg: string | null | undefined,
  ids: string[]
): string | null {
  if (!cricutSvg) return null;
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(cricutSvg, "image/svg+xml");
    const root = doc.documentElement;
    if (!root || root.nodeName.toLowerCase() !== "svg") return null;

    const wanted = new Set(ids);
    const found: Element[] = [];
    for (const child of Array.from(root.children)) {
      if (wanted.has(child.getAttribute("id") || "")) {
        found.push(child.cloneNode(true) as Element);
      }
    }
    if (found.length === 0) return null;

    const out = doc.implementation.createDocument(
      "http://www.w3.org/2000/svg",
      "svg",
      null
    );
    const outRoot = out.documentElement;
    for (const attr of ["width", "height", "viewBox"]) {
      const val = root.getAttribute(attr);
      if (val) outRoot.setAttribute(attr, val);
    }
    for (const node of found) {
      outRoot.appendChild(out.importNode(node, true));
    }
    return new XMLSerializer().serializeToString(out);
  } catch {
    return null;
  }
}

function parseSvgViewBox(
  svg: string | null | undefined,
  fallbackW: number,
  fallbackH: number
): { minX: number; minY: number; width: number; height: number } {
  if (svg) {
    const m = /viewBox\s*=\s*["']([^"']+)["']/i.exec(svg);
    if (m) {
      const nums = m[1]
        .trim()
        .split(/[\s,]+/)
        .map(Number);
      if (
        nums.length === 4 &&
        nums.every(Number.isFinite) &&
        nums[2] > 0 &&
        nums[3] > 0
      ) {
        return { minX: nums[0], minY: nums[1], width: nums[2], height: nums[3] };
      }
    }
  }
  return {
    minX: 0,
    minY: 0,
    width: Math.max(fallbackW, 1),
    height: Math.max(fallbackH, 1),
  };
}

function isNearWhite(hex: string): boolean {
  const clean = hex.replace("#", "").trim();
  if (clean.length !== 6) return false;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  if ([r, g, b].some(Number.isNaN)) return false;
  return (r * 0.299 + g * 0.587 + b * 0.114) / 255 > 0.88;
}

const MIN_ZOOM = 0.25;
const MAX_ZOOM = 8.0;

interface DisplayLayer {
  id: string;
  label: string;
  color_hex: string;
  sliver_count: number;
  metaRight: string;
  svg: string;
  isScore?: boolean;
}

export function ViewportPanel({
  view,
  unit,
  onToggleUnit,
  originalUrl,
  originalLabel,
  sourceKind,
  result,
  embroidery,
  embroideryBusy,
  embroideryError,
  selectedLayerId,
  soloLayerId,
  hiddenLayerIds,
  hoveredSliver,
  zoomCommand,
  refImageName,
  onSelectLayer,
  onSoloLayer,
  onFileDropped,
  onReferenceImageSelected,
  onOpenPicker,
  onLoadSample,
  onCursorMmChange,
  busy,
  progressText,
  error,
  installCommand,
  onDismissError,
  envelope = null,
  showEnvelope = true,
  onToggleEnvelope,
  measureActive: measureActiveProp,
  onToggleMeasure,
  onFitToEnvelope,
  showUnderlay: showUnderlayProp,
  onToggleUnderlay,
  demos = [],
  onSelectDemo,
  onStartWorkflow,
}: ViewportPanelProps) {
  const vpRef = useRef<HTMLDivElement | null>(null);
  const refInputRef = useRef<HTMLInputElement | null>(null);
  const primarySheetRef = useRef<HTMLDivElement | null>(null);

  const [vpSize, setVpSize] = useState({ w: 800, h: 600 });
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [panning, setPanning] = useState(false);
  const panStartRef = useRef<{ x: number; y: number; px: number; py: number } | null>(
    null
  );

  const [draggingFile, setDraggingFile] = useState(false);
  const [draggingRef, setDraggingRef] = useState(false);
  const [showCricutSvg, setShowCricutSvg] = useState(true);
  const [showJumps, setShowJumps] = useState(true);
  const [localShowUnderlay, setLocalShowUnderlay] = useState(true);
  const [darkMat, setDarkMat] = useState(false);
  const [layersLayout, setLayersLayout] = useState<"auto" | "cascade" | "grid">(
    "auto"
  );
  const [spread, setSpread] = useState(65);

  // Split wipe state (defaults to interactive wipe overlay)
  const [splitMode, setSplitMode] = useState<"wipe" | "side">("wipe");
  const [wipePct, setWipePct] = useState(50);
  const wipeDraggingRef = useRef(false);

  // Measure caliper state (controlled or local fallback)
  const [localMeasureActive, setLocalMeasureActive] = useState(false);
  const [measureSeg, setMeasureSeg] = useState<MeasureSegment | null>(null);
  const measuringRef = useRef(false);

  const isMeasureActive = measureActiveProp ?? localMeasureActive;
  const toggleMeasure = () => {
    if (onToggleMeasure) {
      onToggleMeasure();
    } else {
      setLocalMeasureActive((v) => !v);
    }
    setMeasureSeg(null);
  };

  const isShowUnderlay = showUnderlayProp ?? localShowUnderlay;
  const toggleUnderlay = () => {
    if (onToggleUnderlay) {
      onToggleUnderlay();
    } else {
      setLocalShowUnderlay((v) => !v);
    }
  };

  // Clear caliper when leaving measure mode or changing view
  useEffect(() => {
    if (!isMeasureActive) {
      setMeasureSeg(null);
      measuringRef.current = false;
    }
  }, [isMeasureActive, view]);

  const clampZoom = (next: number) =>
    Math.round(Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, next)) * 100) / 100;

  useEffect(() => {
    const el = vpRef.current;
    if (!el) return;
    const obs = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (rect) {
        setVpSize({ w: Math.max(rect.width, 1), h: Math.max(rect.height, 1) });
      }
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    if (!zoomCommand) return;
    if (zoomCommand.kind === "fit") {
      setZoom(1);
      setPan({ x: 0, y: 0 });
    } else if (zoomCommand.kind === "in") {
      setZoom((z) => clampZoom(z * 1.25));
    } else {
      setZoom((z) => clampZoom(z / 1.25));
    }
  }, [zoomCommand]);

  const resetView = () => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  };

  const widthMm = result?.width_mm ?? 100;
  const heightMm = result?.height_mm ?? 100;
  const aspect = Math.max(0.25, Math.min(4.0, widthMm / Math.max(heightMm, 1e-3)));

  // Check if Cut SVG carries outer registration/weeding margin
  const cricutVb = parseSvgViewBox(result?.cricut_svg, widthMm, heightMm);
  const cricutHasMargin =
    Boolean(result) &&
    showCricutSvg &&
    (Math.abs(cricutVb.minX) > 0.01 ||
      Math.abs(cricutVb.minY) > 0.01 ||
      Math.abs(cricutVb.width - widthMm) > 0.01 ||
      Math.abs(cricutVb.height - heightMm) > 0.01);

  const labelOffsetPx =
    cricutHasMargin && (view === "cut" || view === "split")
      ? Math.max(0, (-cricutVb.minY / heightMm) * 280) + 19
      : 19;

  // Extra margin when registration marks / weeding box are active so bottom HUD never collides
  const extraV = cricutHasMargin ? 32 : 0;
  const isSideSplit = view === "split" && splitMode === "side";
  const maxFitW = Math.max(vpSize.w - (isSideSplit ? 144 : 120), 180);
  const maxFitH = Math.max(vpSize.h - (128 + extraV), 160);
  const fitUnitW = isSideSplit ? (maxFitW - 32) / 2 : maxFitW;
  const sheetW = aspect >= fitUnitW / maxFitH ? fitUnitW : maxFitH * aspect;
  const sheetH = sheetW / aspect;
  const pxPerMmBase = sheetW / Math.max(widthMm, 1e-3);
  const gridBgSize = `${10 * pxPerMmBase}px ${10 * pxPerMmBase}px, ${10 * pxPerMmBase}px ${10 * pxPerMmBase}px, ${pxPerMmBase}px ${pxPerMmBase}px, ${pxPerMmBase}px ${pxPerMmBase}px`;

  const clientToMm = (clientX: number, clientY: number): { x: number; y: number } | null => {
    const sheet = primarySheetRef.current;
    if (!sheet || view === "layers") return null;
    const rect = sheet.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: ((clientX - rect.left) / rect.width) * widthMm,
      y: ((clientY - rect.top) / rect.height) * heightMm,
    };
  };

  const updateCursorFromEvent = (clientX: number, clientY: number) => {
    const sheet = primarySheetRef.current;
    if (!sheet || view === "layers") {
      onCursorMmChange(null);
      return;
    }
    const rect = sheet.getBoundingClientRect();
    if (
      rect.width <= 0 ||
      rect.height <= 0 ||
      clientX < rect.left ||
      clientX > rect.right ||
      clientY < rect.top ||
      clientY > rect.bottom
    ) {
      onCursorMmChange(null);
      return;
    }
    const x = ((clientX - rect.left) / rect.width) * widthMm;
    const y = ((clientY - rect.top) / rect.height) * heightMm;
    onCursorMmChange({ x, y });
  };

  const handleWheel = (e: WheelEvent<HTMLDivElement>) => {
    if (view === "layers") return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    setZoom((z) => clampZoom(z * factor));
  };

  const handlePointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (view === "layers" || e.button !== 0) return;
    if (
      (e.target as HTMLElement).closest(
        "button,a,input,select,.diff-drop-card,.stitch-player,.wipe-handle,.onboard-card"
      )
    ) {
      return;
    }

    if (isMeasureActive) {
      const pt = clientToMm(e.clientX, e.clientY);
      if (pt) {
        measuringRef.current = true;
        setMeasureSeg({ x1: pt.x, y1: pt.y, x2: pt.x, y2: pt.y });
        e.currentTarget.setPointerCapture(e.pointerId);
        return;
      }
    }

    panStartRef.current = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y };
    setPanning(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (wipeDraggingRef.current && primarySheetRef.current) {
      const rect = primarySheetRef.current.getBoundingClientRect();
      if (rect.width > 0) {
        const pct = ((e.clientX - rect.left) / rect.width) * 100;
        setWipePct(Math.max(0, Math.min(100, pct)));
      }
      return;
    }

    if (measuringRef.current) {
      const pt = clientToMm(e.clientX, e.clientY);
      if (pt) {
        setMeasureSeg((prev) =>
          prev ? { ...prev, x2: pt.x, y2: pt.y } : null
        );
      }
      updateCursorFromEvent(e.clientX, e.clientY);
      return;
    }

    const start = panStartRef.current;
    if (start) {
      setPan({ x: start.px + (e.clientX - start.x), y: start.py + (e.clientY - start.y) });
    }
    updateCursorFromEvent(e.clientX, e.clientY);
  };

  const handlePointerUp = () => {
    wipeDraggingRef.current = false;
    measuringRef.current = false;
    panStartRef.current = null;
    setPanning(false);
  };

  const handleWipePointerDown = (e: PointerEvent<HTMLDivElement>) => {
    e.stopPropagation();
    wipeDraggingRef.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const hasContent = Boolean(originalUrl || result);
  const shouldComposeLayers =
    showCricutSvg &&
    Boolean(result) &&
    (Boolean(soloLayerId) ||
      Boolean(selectedLayerId) ||
      hiddenLayerIds.size > 0);

  const scoreOverlay = extractOverlaySvg(result?.cricut_svg, ["layer-score"]);
  const marksOverlay = extractOverlaySvg(result?.cricut_svg, [
    "weeding-box",
    "registration-marks",
  ]);

  const cutLabelTopStyle = cricutHasMargin
    ? { top: `calc(${(cricutVb.minY / heightMm) * 100}% - 19px)` }
    : undefined;

  const exceedsEnvelope = Boolean(
    envelope &&
      result &&
      (widthMm > envelope.width_mm + 0.05 || heightMm > envelope.height_mm + 0.05)
  );

  const renderEnvelopeOverlay = () => {
    if (!envelope || !showEnvelope || !result) return null;
    const leftPct = ((widthMm - envelope.width_mm) / 2 / widthMm) * 100;
    const topPct = ((heightMm - envelope.height_mm) / 2 / heightMm) * 100;
    const wPct = (envelope.width_mm / widthMm) * 100;
    const hPct = (envelope.height_mm / heightMm) * 100;

    return (
      <div
        className={`envelope-overlay kind-${envelope.kind} ${
          exceedsEnvelope ? "exceeds" : ""
        }`}
        style={{
          left: `${leftPct}%`,
          top: `${topPct}%`,
          width: `${wPct}%`,
          height: `${hPct}%`,
        }}
        aria-label={`Machine envelope: ${envelope.label}`}
      >
        {envelope.kind === "hoop" && <div className="envelope-hoop-ring" />}
        <div className={`envelope-badge ${exceedsEnvelope ? "exceeds" : ""}`}>
          <span>
            {envelope.label} ({fmtDim(envelope.width_mm, unit)}×
            {fmtDim(envelope.height_mm, unit)} {unit})
          </span>
          {exceedsEnvelope && (
            <>
              <span className="envelope-warn-text">Exceeds {envelope.kind}</span>
              {onFitToEnvelope && (
                <button
                  type="button"
                  className="envelope-fit-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    onFitToEnvelope();
                  }}
                >
                  Fit
                </button>
              )}
            </>
          )}
        </div>
      </div>
    );
  };

  const renderMeasureOverlay = () => {
    if (!measureSeg) return null;
    const { x1, y1, x2, y2 } = measureSeg;
    const dx = x2 - x1;
    const dy = y2 - y1;
    const dist = Math.hypot(dx, dy);
    if (dist < 0.05) return null;

    const strokeW = Math.max(widthMm, heightMm) * 0.005;
    const fontSize = strokeW * 5.2;
    const labelText = `L ${fmtDim(dist, unit)}${unit}  ΔX ${fmtDim(Math.abs(dx), unit)}  ΔY ${fmtDim(Math.abs(dy), unit)}`;
    const pillW = Math.max(labelText.length * fontSize * 0.58 + strokeW * 3, fontSize * 6);
    const pillH = fontSize * 1.65;
    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2;
    const pillX = Math.max(strokeW, Math.min(widthMm - pillW - strokeW, mx - pillW / 2));
    const pillY = my - pillH - strokeW * 1.6;

    return (
      <svg
        className="measure-overlay"
        viewBox={`0 0 ${Math.max(widthMm, 1)} ${Math.max(heightMm, 1)}`}
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <line
          x1={x1}
          y1={y1}
          x2={x2}
          y2={y1}
          stroke="var(--accent)"
          strokeWidth={strokeW * 0.55}
          strokeDasharray={`${strokeW * 1.5} ${strokeW * 1.2}`}
          opacity={0.65}
        />
        <line
          x1={x2}
          y1={y1}
          x2={x2}
          y2={y2}
          stroke="var(--accent)"
          strokeWidth={strokeW * 0.55}
          strokeDasharray={`${strokeW * 1.5} ${strokeW * 1.2}`}
          opacity={0.65}
        />
        <line
          x1={x1}
          y1={y1}
          x2={x2}
          y2={y2}
          stroke="var(--accent)"
          strokeWidth={strokeW * 1.1}
        />
        <circle cx={x1} cy={y1} r={strokeW * 1.5} fill="var(--accent)" />
        <circle cx={x2} cy={y2} r={strokeW * 1.5} fill="var(--accent)" />
        <rect
          x={pillX}
          y={pillY}
          width={pillW}
          height={pillH}
          rx={strokeW * 0.8}
          fill="var(--surface)"
          stroke="var(--accent)"
          strokeWidth={strokeW * 0.6}
        />
        <text
          x={pillX + pillW / 2}
          y={pillY + pillH * 0.7}
          textAnchor="middle"
          fill="var(--accent-ink)"
          fontSize={fontSize}
          fontWeight="700"
          fontFamily="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
        >
          {labelText}
        </text>
      </svg>
    );
  };

  const renderCutSheetBody = () => {
    if (!result) return null;

    // Sanitized SVG renders cleanly in its own un-padded viewBox.
    if (!showCricutSvg) {
      return (
        <img
          src={svgToDataUrl(result.sanitized_svg)}
          alt="Sanitized SVG preview"
        />
      );
    }

    const strokeW = Math.max(widthMm, heightMm) * 0.01;
    const paddedStyle = cricutHasMargin
      ? {
          left: `${(cricutVb.minX / widthMm) * 100}%`,
          top: `${(cricutVb.minY / heightMm) * 100}%`,
          width: `${(cricutVb.width / widthMm) * 100}%`,
          height: `${(cricutVb.height / heightMm) * 100}%`,
        }
      : undefined;

    const showScore =
      soloLayerId === "layer-score" ||
      (!soloLayerId && !hiddenLayerIds.has("layer-score"));

    const previewCricut = addPreviewSeamBleed(result.cricut_svg);

    return (
      <>
        {shouldComposeLayers ? (
          <>
            {result.layers.map((layer) => {
              if (soloLayerId && layer.id !== soloLayerId) return null;
              if (!soloLayerId && hiddenLayerIds.has(layer.id)) return null;
              const dimmed =
                !soloLayerId &&
                Boolean(selectedLayerId && layer.id !== selectedLayerId);
              return (
                <img
                  key={layer.id}
                  className={`mat-layer-img ${dimmed ? "dimmed" : ""}`}
                  src={svgToDataUrl(addPreviewSeamBleed(layer.svg))}
                  alt={`Layer ${layer.name}`}
                />
              );
            })}
            {scoreOverlay && showScore && (
              <img
                className={paddedStyle ? "mat-padded-svg" : "mat-layer-img"}
                style={paddedStyle}
                src={svgToDataUrl(scoreOverlay)}
                alt="Laser score fold lines"
              />
            )}
            {marksOverlay && (
              <img
                className={paddedStyle ? "mat-padded-svg" : "mat-layer-img"}
                style={{ ...paddedStyle, opacity: 0.7 }}
                src={svgToDataUrl(marksOverlay)}
                alt="Registration marks and weeding box"
              />
            )}
          </>
        ) : (
          <img
            className={paddedStyle ? "mat-padded-svg" : undefined}
            style={paddedStyle}
            src={svgToDataUrl(previewCricut)}
            alt="Prepared vector output"
          />
        )}

        {hoveredSliver && (
          <svg
            className="mat-sliver-overlay"
            viewBox={`0 0 ${Math.max(widthMm, 1)} ${Math.max(heightMm, 1)}`}
            preserveAspectRatio="xMidYMid meet"
            aria-hidden="true"
          >
            {(() => {
              const [minx, miny, maxx, maxy] = hoveredSliver.bbox_mm;
              const pad = strokeW * 1.4;
              const cx = (minx + maxx) / 2;
              const cy = (miny + maxy) / 2;
              const labelText = `${fmtDim(hoveredSliver.min_dim_mm, unit)}${unit} (${fmtDim(minx, unit)}, ${fmtDim(miny, unit)})`;
              const fontSize = strokeW * 2.9;
              const pillW = Math.max(labelText.length * fontSize * 0.6 + strokeW * 2.2, fontSize * 4);
              const pillH = fontSize * 1.55;
              const rawY = miny - pad * 1.2 - pillH;
              const pillY = rawY < strokeW * 0.5 ? maxy + pad * 1.2 : rawY;
              const pillX = Math.max(
                strokeW * 0.4,
                Math.min(widthMm - pillW - strokeW * 0.4, cx - pillW / 2)
              );
              return (
                <g>
                  <line x1={0} x2={widthMm} y1={cy} y2={cy} stroke="var(--crimson)" strokeWidth={strokeW * 0.35} strokeDasharray={`${strokeW} ${strokeW}`} opacity={0.6} />
                  <line x1={cx} x2={cx} y1={0} y2={heightMm} stroke="var(--crimson)" strokeWidth={strokeW * 0.35} strokeDasharray={`${strokeW} ${strokeW}`} opacity={0.6} />
                  <rect
                    x={minx - pad}
                    y={miny - pad}
                    width={Math.max(maxx - minx + pad * 2, strokeW * 2)}
                    height={Math.max(maxy - miny + pad * 2, strokeW * 2)}
                    fill="var(--crimson-soft)"
                    stroke="var(--crimson)"
                    strokeWidth={strokeW * 0.9}
                  />
                  <rect
                    x={pillX}
                    y={pillY}
                    width={pillW}
                    height={pillH}
                    rx={strokeW * 0.45}
                    ry={strokeW * 0.45}
                    fill="var(--surface)"
                    stroke="var(--crimson)"
                    strokeWidth={strokeW * 0.45}
                  />
                  <text
                    x={pillX + pillW / 2}
                    y={pillY + pillH * 0.7}
                    textAnchor="middle"
                    fill="var(--crimson-ink)"
                    fontSize={fontSize}
                    fontWeight="700"
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
                  >
                    {labelText}
                  </text>
                </g>
              );
            })()}
          </svg>
        )}
      </>
    );
  };

  const renderMatSheet = (
    label: string,
    body: React.ReactNode,
    useDarkMat = false,
    isPrimary = false,
    labelStyle?: React.CSSProperties,
    includeEnvelope = true
  ) => (
    <div
      ref={isPrimary ? primarySheetRef : undefined}
      className={`mat-sheet ${useDarkMat ? "dark-mat" : ""} ${
        isMeasureActive && isPrimary ? "measuring" : ""
      }`}
      style={{
        width: `${Math.round(sheetW)}px`,
        height: `${Math.round(sheetH)}px`,
        backgroundSize: gridBgSize,
      }}
    >
      <span className="mat-sheet-label" style={labelStyle}>
        {label}
      </span>
      {includeEnvelope && isPrimary && renderEnvelopeOverlay()}
      {body}
      {isPrimary && renderMeasureOverlay()}
    </div>
  );

  const renderLayersView = () => {
    const allDisplayLayers: DisplayLayer[] = (result?.layers ?? []).map((layer) => ({
      id: layer.id,
      label: layer.color_hex.toUpperCase(),
      color_hex: layer.color_hex,
      sliver_count: layer.sliver_count,
      metaRight: `${layer.area_mm2.toFixed(1)} mm2`,
      svg: layer.svg,
    }));

    if (scoreOverlay && (result?.score_path_count ?? 0) > 0) {
      allDisplayLayers.push({
        id: "layer-score",
        label: "SCORE",
        color_hex: "#00bcd4",
        sliver_count: 0,
        metaRight: `${result?.score_path_count} open`,
        svg: scoreOverlay,
        isScore: true,
      });
    }

    if (allDisplayLayers.length === 0) {
      return (
        <div className="empty-mat">
          <div className="empty-mat-title">No cut layers</div>
          <div className="empty-mat-sub">
            Open an SVG or click Sample to inspect separated vinyl/laser layers.
          </div>
        </div>
      );
    }

    const visibleLayers = soloLayerId
      ? allDisplayLayers.filter((l) => l.id === soloLayerId)
      : allDisplayLayers.filter((l) => !hiddenLayerIds.has(l.id));

    const effectiveLayout =
      layersLayout === "auto"
        ? allDisplayLayers.length > 4
          ? "grid"
          : "cascade"
        : layersLayout;

    if (effectiveLayout === "grid") {
      return (
        <div className="layers-scroll">
          <div className="layers-grid">
            {allDisplayLayers.map((layer) => {
              const isSelected = selectedLayerId === layer.id || soloLayerId === layer.id;
              const isHidden = soloLayerId
                ? layer.id !== soloLayerId
                : hiddenLayerIds.has(layer.id);
              const backingClass = darkMat
                ? "dark-backing"
                : !layer.isScore && isNearWhite(layer.color_hex)
                ? "checker-backing"
                : "light-backing";
              return (
                <div
                  key={layer.id}
                  className={`layer-sheet-card ${isSelected ? "selected" : ""} ${
                    isHidden ? "hidden-layer" : ""
                  }`}
                  onClick={() => onSelectLayer(selectedLayerId === layer.id ? null : layer.id)}
                  onDoubleClick={() => onSoloLayer(layer.id)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelectLayer(selectedLayerId === layer.id ? null : layer.id);
                    }
                  }}
                >
                  <div className="layer-sheet-head">
                    <span className="layer-sheet-title">
                      <span
                        className="swatch"
                        style={{ background: layer.color_hex }}
                      />
                      <span>{layer.label}</span>
                    </span>
                    {layer.sliver_count > 0 && (
                      <span className="sliver-inline">
                        {layer.sliver_count} slv
                      </span>
                    )}
                  </div>
                  <div
                    className={`layer-sheet-body ${backingClass}`}
                    style={{ aspectRatio: `${widthMm} / ${heightMm}` }}
                  >
                    <img
                      src={svgToDataUrl(
                        layer.isScore ? layer.svg : addPreviewSeamBleed(layer.svg)
                      )}
                      alt={`Layer ${layer.label}`}
                    />
                  </div>
                  <div className="layer-sheet-dim">
                    <span>
                      {fmtDim(widthMm, unit)} x {fmtDim(heightMm, unit)} {unit}
                    </span>
                    <span>{layer.metaRight}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      );
    }

    const cardW = aspect >= 1 ? 248 : Math.round(212 * aspect);
    const cardH = aspect >= 1 ? Math.round(248 / aspect) : 212;
    const mid = (visibleLayers.length - 1) / 2;
    const stepX = 148 * (spread / 100);
    const stepY = 48 * (spread / 100);
    const stageW = Math.max(cardW + Math.abs(mid * 2) * stepX + 160, 460);
    const stageH = Math.max(cardH + Math.abs(mid * 2) * stepY + 140, 320);

    return (
      <div className="cascade-wrap">
        <div
          className="cascade-stage"
          style={{
            width: `${stageW}px`,
            height: `${stageH}px`,
            transform: `scale(${zoom})`,
          }}
        >
          {visibleLayers.map((layer, idx) => {
            const offset = idx - mid;
            const tx = offset * stepX;
            const ty = offset * -stepY;
            const isSelected = selectedLayerId === layer.id;
            const isDimmed = Boolean(selectedLayerId && !isSelected);
            const backingClass = darkMat
              ? "dark-backing"
              : !layer.isScore && isNearWhite(layer.color_hex)
              ? "checker-backing"
              : "";
            return (
              <div
                key={layer.id}
                className={`cascade-sheet ${backingClass} ${
                  isSelected ? "selected" : ""
                } ${isDimmed ? "dimmed" : ""}`}
                style={{
                  width: `${cardW}px`,
                  height: `${cardH}px`,
                  transform: isSelected
                    ? "translate(0px, 0px) scale(1.12)"
                    : `translate(${tx}px, ${ty}px)`,
                  zIndex: isSelected ? 40 : idx + 1,
                }}
                title={`${layer.label} · ${fmtDim(widthMm, unit)}x${fmtDim(heightMm, unit)} ${unit} · ${layer.metaRight}`}
                onClick={() => onSelectLayer(isSelected ? null : layer.id)}
                onDoubleClick={() => onSoloLayer(layer.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelectLayer(isSelected ? null : layer.id);
                  }
                }}
              >
                <div className="cascade-tag">
                  <span
                    className="swatch"
                    style={{ background: layer.color_hex }}
                  />
                  <span>{layer.label}</span>
                  {layer.sliver_count > 0 && (
                    <span className="sliver-inline">{layer.sliver_count}</span>
                  )}
                </div>
                <img
                  src={svgToDataUrl(
                    layer.isScore ? layer.svg : addPreviewSeamBleed(layer.svg)
                  )}
                  alt={`Layer ${layer.label}`}
                />
                {(isSelected || idx === visibleLayers.length - 1) && (
                  <span className="cascade-dim-corner">
                    {fmtDim(widthMm, unit)}x{fmtDim(heightMm, unit)} {unit}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  const dimStr = `${fmtDim(widthMm, unit)} x ${fmtDim(heightMm, unit)} ${unit}`;

  const renderOnboarding = () => (
    <div className="onboard-card card">
      <div className="onboard-head">
        <span className="onboard-eyebrow">01 / Local CAD/CAM &amp; Embroidery Studio</span>
        <h1 className="empty-mat-title">
          Drop SVG, PNG, JPG, WebP, BMP, or TIFF onto the cutting mat
        </h1>
        <div className="empty-mat-sub">
          Sanitize vectors, prepare 2D cut paths with kerf and sliver checks, and digitize multi-brand embroidery stitches locally with zero cloud upload.
        </div>
        <div className="empty-mat-actions">
          <button
            type="button"
            className="bar-btn"
            onClick={onOpenPicker}
          >
            Open file...
          </button>
          <button
            type="button"
            className="bar-btn bar-btn-primary"
            onClick={onLoadSample}
          >
            Load sample badge
          </button>
        </div>
      </div>

      <div className="onboard-workflows">
        <button
          type="button"
          className="onboard-wf-btn"
          onClick={() =>
            onStartWorkflow ? onStartWorkflow("cricut-vinyl") : onLoadSample()
          }
        >
          <span className="onboard-wf-icon" aria-hidden="true"><VinylIcon size={15} /></span>
          <span className="onboard-wf-title">Vinyl decal / HTV</span>
          <span className="onboard-wf-sub">Cricut &amp; Silhouette · Punch-through</span>
        </button>
        <button
          type="button"
          className="onboard-wf-btn"
          onClick={() =>
            onStartWorkflow ? onStartWorkflow("lightburn-laser") : onLoadSample()
          }
        >
          <span className="onboard-wf-icon" aria-hidden="true"><LaserIcon size={15} /></span>
          <span className="onboard-wf-title">Laser cut &amp; score</span>
          <span className="onboard-wf-sub">LightBurn DXF · Kerf &amp; centerline</span>
        </button>
        <button
          type="button"
          className="onboard-wf-btn"
          onClick={() =>
            onStartWorkflow ? onStartWorkflow("brother-embroidery") : onLoadSample()
          }
        >
          <span className="onboard-wf-icon" aria-hidden="true"><StitchIcon size={15} /></span>
          <span className="onboard-wf-title">Machine embroidery</span>
          <span className="onboard-wf-sub">Auto-satin · PES/DST/JEF/VP3/EXP/XXX</span>
        </button>
      </div>

      {demos.length > 0 && (
        <div className="onboard-demos-wrap">
          <div className="sec-title">02 / Sample projects</div>
          <div className="onboard-demos">
            {demos.slice(0, 4).map((demo) => (
              <button
                key={demo.id}
                type="button"
                className="onboard-demo-card"
                onClick={() => (onSelectDemo ? onSelectDemo(demo) : onLoadSample())}
              >
                <div className="onboard-demo-thumb">
                  {demo.thumbnail_data_url ? (
                    <img src={demo.thumbnail_data_url} alt={demo.title} />
                  ) : (
                    <span className="onboard-demo-fallback">
                      {demo.kind.toUpperCase()}
                    </span>
                  )}
                </div>
                <div className="onboard-demo-meta">
                  <span className="onboard-demo-title">{demo.title}</span>
                  <span className="onboard-demo-kind">{demo.kind.toUpperCase()}</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="onboard-specs" aria-label="Workbench specifications">
        <div className="onboard-spec-cell">
          <span className="onboard-spec-k">Loopback only</span>
          <span className="onboard-spec-v">127.0.0.1 · zero upload</span>
        </div>
        <div className="onboard-spec-cell">
          <span className="onboard-spec-k">Formats</span>
          <span className="onboard-spec-v">SVG · DXF R2010 · 6 stitch</span>
        </div>
        <div className="onboard-spec-cell">
          <span className="onboard-spec-k">Attribution</span>
          <span className="onboard-spec-v">Christo Bosch / Booyaka101</span>
        </div>
      </div>
    </div>
  );

  const renderMainContent = () => {
    if (!hasContent && !busy) {
      return renderOnboarding();
    }

    if (busy && view !== "original") {
      return (
        <div className="empty-mat">
          <div className="empty-mat-title">
            {progressText || "Processing geometry..."}
          </div>
          <div className="empty-mat-sub">
            Sanitizing paths, boolean cut prep, and sliver detection.
          </div>
        </div>
      );
    }

    if (view === "layers") {
      return renderLayersView();
    }

    if (view === "stitch") {
      if (embroideryBusy) {
        return (
          <div className="empty-mat">
            <div className="empty-mat-title">Digitizing embroidery stitches...</div>
            <div className="empty-mat-sub">
              Generating auto-satin columns, tatami fills, underlay, and multi-brand machine files.
            </div>
          </div>
        );
      }
      if (embroideryError) {
        return (
          <div className="empty-mat">
            <div className="empty-mat-title">Embroidery digitization failed</div>
            <div className="empty-mat-sub">{embroideryError}</div>
          </div>
        );
      }
      if (!embroidery) {
        const noScoreOrFill = Boolean(
          result && result.layers.length === 0 && (result.score_path_count ?? 0) === 0
        );
        return (
          <div className="empty-mat">
            <div className="empty-mat-title">
              {noScoreOrFill
                ? "No cut layers or score lines to embroider"
                : "No stitch simulation yet"}
            </div>
            <div className="empty-mat-sub">
              {noScoreOrFill
                ? "Open artwork with filled shapes or open score strokes to generate embroidery stitches."
                : "Load an SVG or raster artwork to simulate satin columns, tatami fills, and export PES/DST/JEF/VP3/EXP/XXX."}
            </div>
          </div>
        );
      }
      const st = embroidery.stats;
      const totalStitches = st.total_stitches ?? st.stitch_count ?? 0;
      const satinStitches = st.satin_stitches ?? 0;
      const trims = st.trims ?? st.trim_count ?? 0;
      const estMin = st.est_minutes ?? st.estimated_minutes ?? 0;
      const satinPart =
        satinStitches > 0 ? `  ·  ${satinStitches.toLocaleString()} satin` : "";
      return (
        <div
          className="mat-stage"
          style={{
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          }}
        >
          {renderMatSheet(
            `Stitch Sim  ·  ${totalStitches.toLocaleString()} stitches${satinPart}  ·  ${st.color_blocks} blocks  ·  ${trims} trims  ·  max ${fmtDim(st.max_step_mm, unit)}${unit}  ·  ~${estMin.toFixed(1)} min`,
            <StitchCanvas
              preview={embroidery}
              widthPx={sheetW}
              heightPx={sheetH}
              darkMat={darkMat}
              showJumps={showJumps}
              showUnderlay={isShowUnderlay}
              selectedLayerId={selectedLayerId}
              soloLayerId={soloLayerId}
              hiddenLayerIds={hiddenLayerIds}
            />,
            darkMat,
            true
          )}
        </div>
      );
    }

    if (view === "diff") {
      if (result?.diff) {
        return (
          <div
            className="mat-stage"
            style={{
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            }}
          >
            {renderMatSheet(
              `Diff Heatmap${refImageName ? ` (${refImageName})` : ""}  ·  SSIM ${result.diff.ssim.toFixed(4)}  ·  MSE ${result.diff.mse.toFixed(2)}`,
              <img src={result.diff.heatmap_data_url} alt="Pixel-diff heatmap" />,
              false,
              true
            )}
          </div>
        );
      }

      if (sourceKind === "svg") {
        return (
          <div
            className={`diff-drop-card ${draggingRef ? "dragging" : ""}`}
            role="button"
            tabIndex={0}
            onClick={() => refInputRef.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                refInputRef.current?.click();
              }
            }}
            onDragOver={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setDraggingRef(true);
            }}
            onDragLeave={() => setDraggingRef(false)}
            onDrop={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setDraggingRef(false);
              const file = e.dataTransfer.files?.[0];
              if (file) onReferenceImageSelected(file);
            }}
          >
            <input
              ref={refInputRef}
              className="hidden-input"
              type="file"
              accept=".png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,image/png,image/jpeg,image/webp,image/bmp,image/tiff"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) onReferenceImageSelected(file);
                e.target.value = "";
              }}
            />
            <div className="empty-mat-title">
              {result?.diff_error
                ? "Pixel-diff heatmap failed"
                : "Drop reference PNG/JPG to compute pixel diff"}
            </div>
            <div className="empty-mat-sub">
              {result?.diff_error
                ? result.diff_error
                : "Compares the current SVG against a raster reference for SSIM / MSE without re-uploading."}
            </div>
            <span className="bar-btn">Choose reference image...</span>
          </div>
        );
      }

      return (
        <div className="empty-mat">
          <div className="empty-mat-title">
            {result?.diff_error
              ? "Pixel-diff heatmap failed"
              : "No raster reference attached"}
          </div>
          <div className="empty-mat-sub">
            {result?.diff_error
              ? result.diff_error
              : "Convert a raster image to generate the pixel-diff heatmap."}
          </div>
        </div>
      );
    }

    if (view === "original") {
      return (
        <div
          className="mat-stage"
          style={{
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          }}
        >
          {renderMatSheet(
            `${originalLabel || "Original"}  ·  ${dimStr}`,
            originalUrl ? <img src={originalUrl} alt="Original artwork" /> : null,
            darkMat,
            true
          )}
        </div>
      );
    }

    const cutLabel = !showCricutSvg
      ? `Sanitized SVG  ·  ${dimStr}`
      : soloLayerId
      ? `Solo ${soloLayerId === "layer-score" ? "SCORE" : soloLayerId}  ·  ${dimStr}`
      : `Cut SVG  ·  ${dimStr}`;

    if (view === "split") {
      if (splitMode === "wipe") {
        const wipeBody = (
          <div className="wipe-container">
            <div className="wipe-layer-cut">{renderCutSheetBody()}</div>
            <div
              className="wipe-layer-orig"
              style={{ clipPath: `inset(0 ${100 - wipePct}% 0 0)` }}
            >
              {originalUrl && <img src={originalUrl} alt="Original artwork" />}
            </div>
            <span className="wipe-tag left">Original</span>
            <span className="wipe-tag right">{showCricutSvg ? "Cut" : "Sanitized"}</span>
            <div
              className="wipe-handle"
              style={{ left: `${wipePct}%` }}
              role="slider"
              tabIndex={0}
              aria-label="Split comparison wipe position"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={Math.round(wipePct)}
              onPointerDown={handleWipePointerDown}
              onKeyDown={(e) => {
                if (e.key === "ArrowLeft") {
                  e.preventDefault();
                  setWipePct((p) => Math.max(0, p - 2));
                } else if (e.key === "ArrowRight") {
                  e.preventDefault();
                  setWipePct((p) => Math.min(100, p + 2));
                } else if (e.key === "Home") {
                  e.preventDefault();
                  setWipePct(0);
                } else if (e.key === "End") {
                  e.preventDefault();
                  setWipePct(100);
                }
              }}
            >
              <span className="wipe-knob" aria-hidden="true" />
            </div>
          </div>
        );

        return (
          <div
            className="mat-stage"
            style={{
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
              marginTop: labelOffsetPx > 24 ? `${Math.round(labelOffsetPx - 19)}px` : undefined,
            }}
          >
            {renderMatSheet(
              `Wipe: Original | ${showCricutSvg ? "Cut" : "Sanitized"}  ·  ${dimStr}`,
              wipeBody,
              darkMat,
              true,
              cutLabelTopStyle
            )}
          </div>
        );
      }

      return (
        <div
          className="mat-stage"
          style={{
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          }}
        >
          <div className="split-row">
            {renderMatSheet(
              `Original  ·  ${originalLabel || "input"}`,
              originalUrl ? <img src={originalUrl} alt="Original artwork" /> : null,
              darkMat,
              false,
              undefined,
              false
            )}
            {renderMatSheet(cutLabel, renderCutSheetBody(), darkMat, true, cutLabelTopStyle)}
          </div>
        </div>
      );
    }

    return (
      <div
        className="mat-stage"
        style={{
          transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          marginTop: labelOffsetPx > 24 ? `${Math.round(labelOffsetPx - 19)}px` : undefined,
        }}
      >
        {renderMatSheet(cutLabel, renderCutSheetBody(), darkMat, true, cutLabelTopStyle)}
      </div>
    );
  };

  const effectiveLayersLayout =
    layersLayout === "auto"
      ? (result?.layers.length ?? 0) + ((result?.score_path_count ?? 0) > 0 ? 1 : 0) > 4
        ? "grid"
        : "cascade"
      : layersLayout;

  return (
    <div className="canvas-shell">
      <button
        type="button"
        className="ruler-corner"
        onClick={onToggleUnit}
        title={`Switch ruler & cursor units (currently ${unit})`}
      >
        {unit}
      </button>

      <MillimeterRuler
        axis="x"
        unit={unit}
        dimmed={view === "layers"}
        lengthPx={vpSize.w}
        sheetMm={widthMm}
        sheetPx={sheetW}
        zoom={zoom}
        panPx={pan.x}
      />

      <MillimeterRuler
        axis="y"
        unit={unit}
        dimmed={view === "layers"}
        lengthPx={vpSize.h}
        sheetMm={heightMm}
        sheetPx={sheetH}
        zoom={zoom}
        panPx={pan.y}
      />

      <div
        ref={vpRef}
        className={`mat-viewport stage-dots ${panning ? "panning" : ""} ${
          isMeasureActive && view !== "layers" ? "measure-cursor" : ""
        } ${draggingFile ? "dragging-file" : ""}`}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={() => onCursorMmChange(null)}
        onDragOver={(e) => {
          e.preventDefault();
          setDraggingFile(true);
        }}
        onDragLeave={(e) => {
          if (e.currentTarget === e.target) {
            setDraggingFile(false);
          }
        }}
        onDrop={(e) => {
          e.preventDefault();
          setDraggingFile(false);
          const file = e.dataTransfer.files?.[0];
          if (file) onFileDropped(file);
        }}
      >
        {error && (
          <div className="mat-error" role="alert">
            <div>
              <strong>Error:</strong> {error}
              {installCommand && (
                <div>
                  Install GPU extras: <code>{installCommand}</code>
                </div>
              )}
            </div>
            <button
              type="button"
              className="insp-link-btn"
              onClick={onDismissError}
            >
              Dismiss
            </button>
          </div>
        )}

        {renderMainContent()}

        {hasContent && (
          <>
            <div className="canvas-hud-left">
              {view === "split" && result && (
                <div className="hud-bar" role="group" aria-label="Split mode">
                  <button
                    type="button"
                    className={`hud-btn ${splitMode === "wipe" ? "active" : ""}`}
                    onClick={() => setSplitMode("wipe")}
                  >
                    Wipe
                  </button>
                  <button
                    type="button"
                    className={`hud-btn ${splitMode === "side" ? "active" : ""}`}
                    onClick={() => setSplitMode("side")}
                  >
                    Side-by-side
                  </button>
                </div>
              )}

              {(view === "cut" || view === "split") && result && (
                <div className="hud-bar" role="group" aria-label="SVG mode">
                  <button
                    type="button"
                    className={`hud-btn ${showCricutSvg ? "active" : ""}`}
                    onClick={() => setShowCricutSvg(true)}
                  >
                    Cut
                  </button>
                  <button
                    type="button"
                    className={`hud-btn ${!showCricutSvg ? "active" : ""}`}
                    onClick={() => setShowCricutSvg(false)}
                  >
                    Sanitized
                  </button>
                </div>
              )}

              {view === "layers" && (
                <div className="hud-bar" role="group" aria-label="Layers layout">
                  <button
                    type="button"
                    className={`hud-btn ${
                      effectiveLayersLayout === "cascade" ? "active" : ""
                    }`}
                    onClick={() => setLayersLayout("cascade")}
                  >
                    Cascade
                  </button>
                  <button
                    type="button"
                    className={`hud-btn ${
                      effectiveLayersLayout === "grid" ? "active" : ""
                    }`}
                    onClick={() => setLayersLayout("grid")}
                  >
                    Grid
                  </button>
                  {effectiveLayersLayout === "cascade" && (
                    <span className="hud-range">
                      <input
                        type="range"
                        aria-label="Cascade spread"
                        min={0}
                        max={100}
                        value={spread}
                        onChange={(e) => setSpread(Number(e.target.value))}
                      />
                    </span>
                  )}
                </div>
              )}

              {view === "stitch" && embroidery && (
                <div className="hud-bar" role="group" aria-label="Stitch options">
                  <button
                    type="button"
                    className={`hud-btn ${showJumps ? "active" : ""}`}
                    onClick={() => setShowJumps((v) => !v)}
                  >
                    Jumps
                  </button>
                  <button
                    type="button"
                    className={`hud-btn ${isShowUnderlay ? "active" : ""}`}
                    onClick={toggleUnderlay}
                    title="Toggle underlay stitch visibility"
                  >
                    Underlay
                  </button>
                </div>
              )}

              {view !== "layers" && (
                <div className="hud-bar" role="group" aria-label="Canvas tools">
                  <button
                    type="button"
                    className={`hud-btn ${isMeasureActive ? "active" : ""}`}
                    onClick={toggleMeasure}
                    title="Drag on canvas to measure distance"
                  >
                    Measure
                  </button>
                  {envelope && onToggleEnvelope && (
                    <button
                      type="button"
                      className={`hud-btn ${showEnvelope ? "active" : ""}`}
                      onClick={onToggleEnvelope}
                      title={`Toggle ${envelope.label} boundary`}
                    >
                      {envelope.kind === "hoop"
                        ? "Hoop"
                        : envelope.kind === "bed"
                        ? "Bed"
                        : "Mat"}
                    </button>
                  )}
                </div>
              )}

              <div className="hud-bar" role="group" aria-label="Mat backing">
                <button
                  type="button"
                  className={`hud-btn ${!darkMat ? "active" : ""}`}
                  onClick={() => setDarkMat(false)}
                  title="Light cutting mat"
                >
                  Light
                </button>
                <button
                  type="button"
                  className={`hud-btn ${darkMat ? "active" : ""}`}
                  onClick={() => setDarkMat(true)}
                  title="Dark backing (highlights white vinyl)"
                >
                  Dark
                </button>
              </div>
            </div>

            <div className="canvas-hud-right">
              <div className="hud-bar" role="group" aria-label="Zoom controls">
                <button
                  type="button"
                  className="hud-btn"
                  onClick={() => setZoom((z) => clampZoom(z / 1.25))}
                  title="Zoom out (-)"
                >
                  -
                </button>
                <span className="hud-readout">{Math.round(zoom * 100)}%</span>
                <button
                  type="button"
                  className="hud-btn"
                  onClick={() => setZoom((z) => clampZoom(z * 1.25))}
                  title="Zoom in (+)"
                >
                  +
                </button>
                <button
                  type="button"
                  className="hud-btn"
                  onClick={resetView}
                  title="Fit to viewport (F)"
                >
                  Fit
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
