import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  convertRasterFile,
  fetchDemos,
  fetchHealth,
  fetchPalettes,
  generateEmbroidery,
  prepSvgFile,
  prepSvgText,
  runDemo,
} from "./api";
import { ExportMenu } from "./components/ExportMenu";
import {
  BrandMark,
  CheckIcon,
  ChevronDownIcon,
  CloseIcon,
  FlipXIcon,
  MoonIcon,
  RedoIcon,
  RotateCwIcon,
  SunIcon,
  UndoIcon,
} from "./components/Icons";
import { InspectorPanel, type NumericDrafts } from "./components/InspectorPanel";
import { ViewportPanel } from "./components/ViewportPanel";
import {
  CLEAN_DEMO_DEFAULTS,
  DEFAULT_EMBROIDERY_OPTIONS,
  ENVELOPE_PRESETS,
  FABRIC_PRESETS,
  MACHINE_PRESETS,
  SAMPLE_DEMO_SVG,
} from "./presets";
import type {
  CanvasView,
  CutOptions,
  DemoEntry,
  EmbroideryOptions,
  EmbroideryPreview,
  HealthResponse,
  InspectorTab,
  PaletteCatalogEntry,
  PrepResponse,
  SliverWarning,
  TracerMode,
  UnitMode,
} from "./types";

const LS_KEY = "cutloom_prefs_v1";

interface SavedPrefs {
  unit?: UnitMode;
  autoPreview?: boolean;
  activePresetId?: string;
  envelopeId?: string;
  showEnvelope?: boolean;
}

function loadPrefs(): SavedPrefs {
  try {
    const raw = localStorage.getItem(LS_KEY);
    return raw ? (JSON.parse(raw) as SavedPrefs) : {};
  } catch {
    return {};
  }
}

function savePrefs(prefs: SavedPrefs): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(prefs));
  } catch {
    // ignore storage quota / privacy mode errors
  }
}

function isSvgFile(file: File): boolean {
  return (
    file.type === "image/svg+xml" || file.name.toLowerCase().endsWith(".svg")
  );
}

function serializeRunSignature(
  options: CutOptions,
  candidates: number,
  tracer: TracerMode
): string {
  return JSON.stringify({ ...options, candidates, tracer });
}

function draftsFromOptions(
  options: CutOptions,
  candidates: number,
  aspectRatio: number
): NumericDrafts {
  const h = options.width_mm / Math.max(aspectRatio, 0.05);
  return {
    width_mm: String(Math.round(options.width_mm * 10) / 10),
    height_mm: String(Math.round(h * 10) / 10),
    num_colors: options.num_colors === null ? "" : String(options.num_colors),
    min_sliver_mm: String(options.min_sliver_mm),
    candidates: String(candidates),
    gradient_bands: String(options.gradient_bands),
    offset_mm: String(options.offset_mm),
    kerf_mm: String(options.kerf_mm),
    backing_offset_mm: String(options.backing_offset_mm),
    copies: String(options.copies),
    copy_gap_mm: String(options.copy_gap_mm),
    sheet_width_mm: options.sheet_width_mm === null ? "" : String(options.sheet_width_mm),
  };
}

const MM_PER_IN = 25.4;

function fmtUnit(mm: number, unit: UnitMode): string {
  return unit === "in" ? (mm / MM_PER_IN).toFixed(2) : mm.toFixed(1);
}

const VIEW_TABS: { id: CanvasView; label: string; key: string }[] = [
  { id: "original", label: "Original", key: "1" },
  { id: "cut", label: "Cut SVG", key: "2" },
  { id: "split", label: "Split", key: "3" },
  { id: "diff", label: "Diff", key: "4" },
  { id: "layers", label: "Layers", key: "5" },
  { id: "stitch", label: "Stitch Sim", key: "6" },
];

type ThemeMode = "light" | "dark";

const THEME_LS_KEY = "booyaka:theme";

function readInitialTheme(): ThemeMode {
  try {
    const saved = window.localStorage.getItem(THEME_LS_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // ignore storage errors
  }
  const attr = document.documentElement.dataset.theme;
  if (attr === "dark" || attr === "light") return attr;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

interface HistorySnapshot {
  options: CutOptions;
  tracer: TracerMode;
  activePresetId: string;
}

export default function App() {
  const initialPrefs = useMemo(() => loadPrefs(), []);
  const initialPreset =
    MACHINE_PRESETS.find((p) => p.id === initialPrefs.activePresetId) ??
    MACHINE_PRESETS[0];

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const sampleWrapRef = useRef<HTMLDivElement | null>(null);
  const sampleBtnRef = useRef<HTMLButtonElement | null>(null);
  const sampleMenuRef = useRef<HTMLDivElement | null>(null);
  const layerFilterRef = useRef<HTMLInputElement | null>(null);
  const objectUrlRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const inFlightKeyRef = useRef<string | null>(null);
  const embInFlightKeyRef = useRef<string | null>(null);
  const zoomSeqRef = useRef(0);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [demos, setDemos] = useState<DemoEntry[]>([]);
  const [palettes, setPalettes] = useState<Record<string, PaletteCatalogEntry>>({});
  const [sampleOpen, setSampleOpen] = useState(false);
  const [samplePos, setSamplePos] = useState({ top: 38, left: 0 });
  const [theme, setTheme] = useState<ThemeMode>(() => readInitialTheme());
  const [envOpen, setEnvOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const [activePresetId, setActivePresetId] = useState<string>(initialPreset.id);
  const [options, setOptions] = useState<CutOptions>({ ...initialPreset.options });
  const [tracer, setTracer] = useState<TracerMode>(initialPreset.tracer ?? "auto");
  const [candidates, setCandidates] = useState(1);
  const [aspectRatio, setAspectRatio] = useState(1.0);
  const [drafts, setDrafts] = useState<NumericDrafts>(() =>
    draftsFromOptions(initialPreset.options, 1, 1.0)
  );
  const [lastRunSig, setLastRunSig] = useState<string | null>(null);

  // Undo / Redo history
  const [past, setPast] = useState<HistorySnapshot[]>([]);
  const [future, setFuture] = useState<HistorySnapshot[]>([]);

  // Persisted UI prefs
  const [unit, setUnit] = useState<UnitMode>(initialPrefs.unit === "in" ? "in" : "mm");
  const [autoPreview, setAutoPreview] = useState<boolean>(
    initialPrefs.autoPreview ?? true
  );
  const [envelopeId, setEnvelopeId] = useState<string>(
    initialPrefs.envelopeId ?? initialPreset.envelopeId ?? "cricut-12x12"
  );
  const [showEnvelope, setShowEnvelope] = useState<boolean>(
    initialPrefs.showEnvelope ?? false
  );
  const [measureActive, setMeasureActive] = useState(false);

  const [activeDemoId, setActiveDemoId] = useState<string | null>(null);
  const [sourceFile, setSourceFile] = useState<File | null>(null);
  const [sourceSvgText, setSourceSvgText] = useState<string | null>(null);
  const [sourceLabel, setSourceLabel] = useState("");
  const [sourceKind, setSourceKind] = useState<"svg" | "raster" | null>(null);
  const [originalUrl, setOriginalUrl] = useState<string | null>(null);
  const [refImageFile, setRefImageFile] = useState<File | null>(null);

  const [view, setView] = useState<CanvasView>("split");
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("layers");
  const [selectedLayerId, setSelectedLayerId] = useState<string | null>(null);
  const [soloLayerId, setSoloLayerId] = useState<string | null>(null);
  const [hiddenLayerIds, setHiddenLayerIds] = useState<Set<string>>(new Set());
  const [hoveredSliver, setHoveredSliver] = useState<SliverWarning | null>(null);
  const [cursorMm, setCursorMm] = useState<{ x: number; y: number } | null>(null);
  const [zoomCommand, setZoomCommand] = useState<{
    seq: number;
    kind: "fit" | "in" | "out";
  } | null>(null);

  const [result, setResult] = useState<PrepResponse | null>(null);
  const [embOptions, setEmbOptions] = useState<EmbroideryOptions>({
    ...DEFAULT_EMBROIDERY_OPTIONS,
  });
  const [embroidery, setEmbroidery] = useState<EmbroideryPreview | null>(null);
  const [embSigLoaded, setEmbSigLoaded] = useState<string | null>(null);
  const [embroideryBusy, setEmbroideryBusy] = useState(false);
  const [embroideryError, setEmbroideryError] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progressText, setProgressText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [installCommand, setInstallCommand] = useState<string | null>(null);

  useEffect(() => {
    savePrefs({ unit, autoPreview, activePresetId, envelopeId, showEnvelope });
  }, [unit, autoPreview, activePresetId, envelopeId, showEnvelope]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      const frames = document.querySelectorAll("iframe");
      frames.forEach((frame) => {
        frame.contentWindow?.postMessage(
          { type: "booyaka:theme", theme },
          window.location.origin
        );
      });
    } catch {
      // ignore cross-frame errors
    }
  }, [theme]);

  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("embed") === "1") {
      document.documentElement.dataset.embed = "1";
    }
    const onMessage = (ev: MessageEvent) => {
      if (ev.origin !== window.location.origin) return;
      const data = ev.data as { type?: string; theme?: string } | null;
      if (data?.type === "booyaka:theme" && (data.theme === "dark" || data.theme === "light")) {
        setTheme(data.theme);
      }
    };
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    const onMedia = (ev: MediaQueryListEvent) => {
      try {
        const saved = window.localStorage.getItem(THEME_LS_KEY);
        if (saved === "dark" || saved === "light") return;
      } catch {
        // ignore storage errors
      }
      setTheme(ev.matches ? "dark" : "light");
    };
    window.addEventListener("message", onMessage);
    mq?.addEventListener("change", onMedia);
    return () => {
      window.removeEventListener("message", onMessage);
      mq?.removeEventListener("change", onMedia);
    };
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next: ThemeMode = prev === "dark" ? "light" : "dark";
      try {
        window.localStorage.setItem(THEME_LS_KEY, next);
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);

  useEffect(() => {
    fetchHealth().then(setHealth).catch(() => setHealth(null));
    fetchDemos().then(setDemos).catch(() => setDemos([]));
    fetchPalettes().then(setPalettes).catch(() => setPalettes({}));
    return () => {
      abortRef.current?.abort();
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
    };
  }, []);

  useEffect(() => {
    if (!sampleOpen) return;
    const onDocClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        sampleWrapRef.current?.contains(target) ||
        sampleMenuRef.current?.contains(target)
      ) {
        return;
      }
      setSampleOpen(false);
    };
    const onResize = () => setSampleOpen(false);
    document.addEventListener("mousedown", onDocClick);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onResize, true);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onResize, true);
    };
  }, [sampleOpen]);

  const currentSig = useMemo(
    () =>
      serializeRunSignature(
        options,
        sourceKind === "raster" ? candidates : 1,
        tracer
      ),
    [options, candidates, sourceKind, tracer]
  );
  const isDirty = Boolean(
    result && lastRunSig !== null && currentSig !== lastRunSig
  );
  const hasSource = Boolean(sourceFile || sourceSvgText || activeDemoId);
  const activeEnvelope = useMemo(
    () => ENVELOPE_PRESETS.find((e) => e.id === envelopeId) ?? null,
    [envelopeId]
  );
  const activePreset = MACHINE_PRESETS.find((p) => p.id === activePresetId);
  const primaryExport =
    view === "stitch"
      ? "pes"
      : activePreset?.primaryExport ?? "svg";

  const pushHistory = useCallback(() => {
    setPast((prev) => [
      ...prev.slice(-24),
      { options, tracer, activePresetId },
    ]);
    setFuture([]);
  }, [options, tracer, activePresetId]);

  const replaceObjectUrl = (url: string | null) => {
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
    objectUrlRef.current = url?.startsWith("blob:") ? url : null;
    setOriginalUrl(url);
  };

  const issueZoom = useCallback((kind: "fit" | "in" | "out") => {
    zoomSeqRef.current += 1;
    setZoomCommand({ seq: zoomSeqRef.current, kind });
  }, []);

  const runPipeline = useCallback(
    async (
      nextOptions: CutOptions,
      override?: {
        demoId?: string | null;
        file?: File | null;
        svgText?: string | null;
        kind?: "svg" | "raster" | null;
        label?: string;
        candidates?: number;
        tracer?: TracerMode;
        refFile?: File | null;
      }
    ) => {
      const demoId =
        override?.demoId !== undefined ? override.demoId : activeDemoId;
      const file = override?.file !== undefined ? override.file : sourceFile;
      const svgText =
        override?.svgText !== undefined ? override.svgText : sourceSvgText;
      const kind = override?.kind !== undefined ? override.kind : sourceKind;
      const label = override?.label !== undefined ? override.label : sourceLabel;
      const runCandidates = override?.candidates ?? candidates;
      const runTracer = override?.tracer ?? tracer;
      const refImg =
        override?.refFile !== undefined ? override.refFile : refImageFile;

      if (!demoId && !file && !svgText) return;

      const reqKey = JSON.stringify({
        demoId,
        kind,
        label,
        hasFile: Boolean(file),
        refName: refImg?.name ?? null,
        refSize: refImg?.size ?? 0,
        sig: serializeRunSignature(
          nextOptions,
          kind === "raster" ? runCandidates : 1,
          runTracer
        ),
      });
      if (inFlightKeyRef.current === reqKey) return;

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      inFlightKeyRef.current = reqKey;

      setBusy(true);
      setProgressText(
        kind === "raster"
          ? runTracer === "classic"
            ? "Tracing raster on CPU..."
            : runTracer === "centerline"
            ? "Tracing centerlines on CPU..."
            : "Converting raster..."
          : "Preparing cut paths..."
      );
      setError(null);
      setInstallCommand(null);
      try {
        let data: PrepResponse;
        if (demoId) {
          data = await runDemo(
            demoId,
            { ...nextOptions, tracer: runTracer },
            controller.signal
          );
          if (data.source_data_url) replaceObjectUrl(data.source_data_url);
          if (data.source_kind) setSourceKind(data.source_kind);
          if (data.source_filename) setSourceLabel(data.source_filename);
        } else if (kind === "raster" && file) {
          data = await convertRasterFile(
            file,
            nextOptions,
            runCandidates,
            runTracer,
            (_stage, message) => setProgressText(message),
            controller.signal
          );
        } else if (file) {
          data = await prepSvgFile(file, nextOptions, refImg, controller.signal);
        } else {
          data = await prepSvgText(
            svgText!,
            nextOptions,
            label || "demo-badge.svg",
            refImg,
            controller.signal
          );
        }
        if (abortRef.current !== controller) return;
        setResult(data);
        const newAspect = data.width_mm / Math.max(data.height_mm, 1e-3);
        setAspectRatio(newAspect);
        setDrafts((prev) => ({
          ...prev,
          width_mm: String(Math.round(data.width_mm * 10) / 10),
          height_mm: String(Math.round(data.height_mm * 10) / 10),
        }));
        setEmbroidery(null);
        setEmbSigLoaded(null);
        setEmbroideryError(null);
        setSessionExpired(false);
        setLastRunSig(
          serializeRunSignature(
            nextOptions,
            kind === "raster" ? runCandidates : 1,
            runTracer
          )
        );
        setSelectedLayerId(null);
        setSoloLayerId(null);
        setHiddenLayerIds(new Set());
        setHoveredSliver(null);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (abortRef.current !== controller) return;
        if (err instanceof ApiError) {
          setError(err.message);
          setInstallCommand(err.installCommand ?? null);
        } else {
          setError(err instanceof Error ? err.message : "Unexpected error.");
        }
      } finally {
        if (abortRef.current === controller) {
          inFlightKeyRef.current = null;
          setBusy(false);
          setProgressText(null);
        }
      }
    },
    [
      activeDemoId,
      sourceFile,
      sourceSvgText,
      sourceKind,
      sourceLabel,
      candidates,
      tracer,
      refImageFile,
    ]
  );

  // Debounced Auto Live-Preview for fast CPU edits (disabled for neural tracer)
  useEffect(() => {
    if (!autoPreview || !isDirty || busy || !hasSource || sessionExpired) return;
    if (sourceKind === "raster" && tracer === "neural") return;
    const timer = setTimeout(() => {
      void runPipeline(options);
    }, 450);
    return () => clearTimeout(timer);
  }, [autoPreview, isDirty, busy, hasSource, sessionExpired, sourceKind, tracer, options, runPipeline]);

  // Debounced live Embroidery v2 digitization when Stitch Sim or Embroidery tab is active
  const embSig = useMemo(() => JSON.stringify(embOptions), [embOptions]);
  const defaultEmbSig = useMemo(() => JSON.stringify(DEFAULT_EMBROIDERY_OPTIONS), []);

  useEffect(() => {
    const jobId = result?.job_id;
    const activeEmbUI = view === "stitch" || inspectorTab === "embroidery";
    if (!activeEmbUI || !jobId || sessionExpired) return;
    const fullKey = `${jobId}:${embSig}`;
    if (embroidery && embSigLoaded === embSig) return;
    if (embInFlightKeyRef.current === fullKey) return;

    const timer = setTimeout(() => {
      embInFlightKeyRef.current = fullKey;
      setEmbroideryBusy(true);
      setEmbroideryError(null);
      generateEmbroidery(jobId, embOptions)
        .then((prev) => {
          if (embInFlightKeyRef.current === fullKey) {
            setEmbroidery(prev);
            setEmbSigLoaded(embSig);
          }
        })
        .catch((err) => {
          if (embInFlightKeyRef.current === fullKey) {
            if (err instanceof ApiError && err.status === 404) {
              setSessionExpired(true);
              setEmbroideryError("Session expired. Click Rebuild to regenerate.");
            } else {
              setEmbroideryError(
                err instanceof Error ? err.message : "Embroidery failed."
              );
            }
          }
        })
        .finally(() => {
          if (embInFlightKeyRef.current === fullKey) {
            embInFlightKeyRef.current = null;
            setEmbroideryBusy(false);
          }
        });
    }, 250);
    return () => clearTimeout(timer);
  }, [view, inspectorTab, result?.job_id, embroidery, embSig, embSigLoaded, embOptions, sessionExpired]);

  const handleUndo = useCallback(() => {
    if (past.length === 0) return;
    const prev = past[past.length - 1];
    setPast((p) => p.slice(0, -1));
    setFuture((f) => [{ options, tracer, activePresetId }, ...f.slice(0, 24)]);
    setOptions(prev.options);
    setTracer(prev.tracer);
    setActivePresetId(prev.activePresetId);
    setDrafts(draftsFromOptions(prev.options, candidates, aspectRatio));
  }, [past, options, tracer, activePresetId, candidates, aspectRatio]);

  const handleRedo = useCallback(() => {
    if (future.length === 0) return;
    const next = future[0];
    setFuture((f) => f.slice(1));
    setPast((p) => [...p.slice(-24), { options, tracer, activePresetId }]);
    setOptions(next.options);
    setTracer(next.tracer);
    setActivePresetId(next.activePresetId);
    setDrafts(draftsFromOptions(next.options, candidates, aspectRatio));
  }, [future, options, tracer, activePresetId, candidates, aspectRatio]);

  const stateRef = useRef({
    hasSource,
    busy,
    options,
    runPipeline,
    issueZoom,
    handleUndo,
    handleRedo,
  });
  stateRef.current = {
    hasSource,
    busy,
    options,
    runPipeline,
    issueZoom,
    handleUndo,
    handleRedo,
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const s = stateRef.current;
      const target = e.target as HTMLElement | null;
      const typing =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable);

      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        if (s.hasSource && !s.busy) {
          e.preventDefault();
          void s.runPipeline(s.options);
        }
        return;
      }
      if (!typing && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) s.handleRedo();
        else s.handleUndo();
        return;
      }

      if (e.key === "Escape") {
        setSampleOpen(false);
        setEnvOpen(false);
        setShortcutsOpen(false);
        setSelectedLayerId(null);
        setSoloLayerId(null);
        setHoveredSliver(null);
        setMeasureActive(false);
        return;
      }
      if (typing || e.ctrlKey || e.metaKey || e.altKey) return;

      const k = e.key;
      const c = e.code;
      if (k === "/") {
        e.preventDefault();
        setInspectorTab("layers");
        requestAnimationFrame(() => {
          layerFilterRef.current?.focus();
          layerFilterRef.current?.select();
        });
      } else if (k === "?") {
        e.preventDefault();
        setShortcutsOpen((v) => !v);
      } else if (k === "1" || c === "Digit1") setView("original");
      else if (k === "2" || c === "Digit2") setView("cut");
      else if (k === "3" || c === "Digit3") setView("split");
      else if (k === "4" || c === "Digit4") setView("diff");
      else if (k === "5" || c === "Digit5") setView("layers");
      else if (k === "6" || c === "Digit6") setView("stitch");
      else if (k === "m" || k === "M" || c === "KeyM") {
        setMeasureActive((v) => !v);
      } else if (k === "f" || k === "F" || c === "KeyF") {
        e.preventDefault();
        s.issueZoom("fit");
      } else if (k === "+" || k === "=" || c === "NumpadAdd") {
        e.preventDefault();
        s.issueZoom("in");
      } else if (k === "-" || k === "_" || c === "NumpadSubtract") {
        e.preventDefault();
        s.issueZoom("out");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const handleSafeDownload = async (fmt: string, url: string, fallbackName: string) => {
    try {
      let targetUrl = url;
      const embFormats = new Set(["pes", "dst", "jef", "vp3", "exp", "xxx"]);
      const needsEmbSync =
        Boolean(result) &&
        (embFormats.has(fmt) ||
          (fmt === "zip" && embSig !== defaultEmbSig));
      if (needsEmbSync && result && embSigLoaded !== embSig) {
        setEmbroideryBusy(true);
        setEmbroideryError(null);
        try {
          const prev = await generateEmbroidery(result.job_id, embOptions);
          setEmbroidery(prev);
          setEmbSigLoaded(embSig);
          const dlMap = prev.downloads as Record<string, string | undefined>;
          if (embFormats.has(fmt) && dlMap[fmt]) targetUrl = dlMap[fmt]!;
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) {
            setSessionExpired(true);
            setError("Session expired. Click Rebuild to regenerate.");
            return;
          }
          setError(
            err instanceof Error ? err.message : "Embroidery export preparation failed."
          );
          return;
        } finally {
          setEmbroideryBusy(false);
        }
      }
      const res = await fetch(targetUrl);
      if (!res.ok) {
        if (res.status === 404) {
          setSessionExpired(true);
          setError("Session expired. Click Rebuild to regenerate.");
          return;
        }
        let detail = `Download failed (HTTP ${res.status})`;
        try {
          const j = (await res.json()) as { detail?: string };
          if (j?.detail) detail = j.detail;
        } catch {
          // keep default
        }
        setError(detail);
        return;
      }
      const cd = res.headers.get("content-disposition") ?? "";
      const utfMatch = /filename\*=UTF-8''([^;]+)/i.exec(cd);
      const asciiMatch = /filename="([^"]+)"/i.exec(cd);
      const filename = utfMatch
        ? decodeURIComponent(utfMatch[1])
        : asciiMatch
        ? asciiMatch[1]
        : fallbackName;
      const blob = await res.blob();
      const dlUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = dlUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(dlUrl), 1000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Download failed.");
    }
  };

  const handleFileSelected = (file: File) => {
    const kind: "svg" | "raster" = isSvgFile(file) ? "svg" : "raster";
    setActiveDemoId(null);
    setSourceFile(file);
    setSourceSvgText(null);
    setSourceLabel(file.name);
    setSourceKind(kind);
    setRefImageFile(null);
    replaceObjectUrl(URL.createObjectURL(file));
    const freshOpts: CutOptions = {
      ...options,
      drop_sliver_ids: [],
      exclude_layer_ids: [],
      merge_layer_groups: [],
      layer_color_overrides: {},
      layer_order: [],
    };
    setOptions(freshOpts);
    setEmbOptions((prev) => ({ ...prev, layer_stitch_modes: {} }));
    void runPipeline(freshOpts, {
      demoId: null,
      file,
      svgText: null,
      kind,
      label: file.name,
      refFile: null,
    });
  };

  const handleLoadBuiltInSample = () => {
    setSampleOpen(false);
    setActiveDemoId(null);
    setSourceFile(null);
    setSourceSvgText(SAMPLE_DEMO_SVG);
    setSourceLabel("demo-badge.svg");
    setSourceKind("svg");
    setRefImageFile(null);
    const next: CutOptions = {
      ...CLEAN_DEMO_DEFAULTS,
      width_mm: 100,
    };
    setOptions(next);
    setEmbOptions((prev) => ({ ...prev, layer_stitch_modes: {} }));
    setDrafts(draftsFromOptions(next, candidates, 1.0));
    replaceObjectUrl(
      `data:image/svg+xml;charset=utf-8,${encodeURIComponent(SAMPLE_DEMO_SVG)}`
    );
    void runPipeline(next, {
      demoId: null,
      file: null,
      svgText: SAMPLE_DEMO_SVG,
      kind: "svg",
      label: "demo-badge.svg",
      refFile: null,
    });
  };

  const handleSelectDemo = (demo: DemoEntry) => {
    setSampleOpen(false);
    setActiveDemoId(demo.id);
    setSourceFile(null);
    setSourceSvgText(null);
    setSourceLabel(demo.filename);
    setSourceKind(demo.kind);
    setRefImageFile(null);
    setActivePresetId("custom");
    const next: CutOptions = {
      ...CLEAN_DEMO_DEFAULTS,
      ...(demo.default_options ?? {}),
    };
    const nextTracer: TracerMode =
      (demo.default_options?.tracer as TracerMode | undefined) ?? "auto";
    setOptions(next);
    setTracer(nextTracer);
    setDrafts(draftsFromOptions(next, candidates, aspectRatio));
    // Default embroidery thread palette follows explicit dmc/madeira else "none"
    setEmbOptions((prev) => ({
      ...prev,
      layer_stitch_modes: {},
      palette:
        next.palette === "dmc" || next.palette === "madeira"
          ? next.palette
          : "none",
    }));
    void runPipeline(next, {
      demoId: demo.id,
      file: null,
      svgText: null,
      kind: demo.kind,
      label: demo.filename,
      tracer: nextTracer,
      refFile: null,
    });
  };

  const applyPreset = (presetId: string) => {
    const preset = MACHINE_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    pushHistory();
    setActivePresetId(preset.id);
    const next = { ...preset.options };
    setOptions(next);
    setTracer(preset.tracer ?? "auto");
    if (preset.envelopeId) setEnvelopeId(preset.envelopeId);
    if (preset.defaultView && hasSource) setView(preset.defaultView);
    if (preset.defaultView === "stitch") setInspectorTab("embroidery");
    setEmbOptions((prev) => ({
      ...prev,
      layer_stitch_modes: {},
      palette:
        next.palette === "dmc" || next.palette === "madeira"
          ? next.palette
          : "none",
    }));
    setDrafts(draftsFromOptions(next, candidates, aspectRatio));
  };

  const handleStartWorkflow = (presetId: string) => {
    const preset = MACHINE_PRESETS.find((p) => p.id === presetId);
    applyPreset(presetId);
    if (presetId === "lightburn-laser" && demos.some((d) => d.id === "laser_enclosure_panel")) {
      handleSelectDemo(demos.find((d) => d.id === "laser_enclosure_panel")!);
    } else if (presetId === "brother-embroidery" && demos.some((d) => d.id === "clipped_logo")) {
      const demo = demos.find((d) => d.id === "clipped_logo")!;
      setView("stitch");
      setInspectorTab("embroidery");
      setEnvelopeId("brother-4x4");
      handleSelectDemo({ ...demo, default_options: { ...demo.default_options, palette: "dmc", width_mm: 95 } });
    } else {
      const next: CutOptions = preset
        ? { ...preset.options }
        : { ...CLEAN_DEMO_DEFAULTS, width_mm: 100 };
      setSampleOpen(false);
      setActiveDemoId(null);
      setSourceFile(null);
      setSourceSvgText(SAMPLE_DEMO_SVG);
      setSourceLabel("demo-badge.svg");
      setSourceKind("svg");
      setRefImageFile(null);
      setOptions(next);
      setEmbOptions((prev) => ({ ...prev, layer_stitch_modes: {} }));
      setDrafts(draftsFromOptions(next, candidates, 1.0));
      replaceObjectUrl(
        `data:image/svg+xml;charset=utf-8,${encodeURIComponent(SAMPLE_DEMO_SVG)}`
      );
      void runPipeline(next, {
        demoId: null,
        file: null,
        svgText: SAMPLE_DEMO_SVG,
        kind: "svg",
        label: "demo-badge.svg",
        refFile: null,
      });
    }
  };

  const updateOption = <K extends keyof CutOptions>(
    key: K,
    value: CutOptions[K]
  ) => {
    pushHistory();
    setActivePresetId("custom");
    setOptions((prev) => ({ ...prev, [key]: value }));
    if (key === "palette" && (value === "dmc" || value === "madeira" || value === null)) {
      setEmbOptions((prev) => ({
        ...prev,
        palette: value === "dmc" || value === "madeira" ? value : "none",
      }));
    }
  };

  const handleEmbOptionChange = <K extends keyof EmbroideryOptions>(
    key: K,
    value: EmbroideryOptions[K]
  ) => {
    setEmbOptions((prev) => {
      if (key === "fabric_preset") {
        const presetId = value as EmbroideryOptions["fabric_preset"];
        if (presetId && presetId in FABRIC_PRESETS) {
          const p = FABRIC_PRESETS[presetId];
          return {
            ...prev,
            fabric_preset: presetId,
            row_spacing_mm: p.row_spacing_mm,
            pull_comp_mm: p.pull_comp_mm,
            underlay: p.underlay,
            satin_max_width_mm: p.satin_max_width_mm,
            satin_split_mm: p.satin_split_mm,
          };
        }
        return { ...prev, fabric_preset: "" };
      }
      const presetDrivenKeys = new Set<keyof EmbroideryOptions>([
        "row_spacing_mm",
        "pull_comp_mm",
        "underlay",
        "satin_max_width_mm",
        "satin_split_mm",
      ]);
      if (presetDrivenKeys.has(key) && prev.fabric_preset !== "") {
        return { ...prev, fabric_preset: "", [key]: value };
      }
      return { ...prev, [key]: value };
    });
  };

  const handleDraftChange = (field: keyof NumericDrafts, raw: string) => {
    setDrafts((prev) => ({ ...prev, [field]: raw }));
    const trimmed = raw.trim();

    if (field === "num_colors") {
      if (trimmed === "") {
        setOptions((prev) => ({ ...prev, num_colors: null }));
        return;
      }
      const parsed = Number(trimmed);
      if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 32) {
        setOptions((prev) => ({ ...prev, num_colors: Math.round(parsed) }));
      }
      return;
    }
    if (field === "sheet_width_mm") {
      if (trimmed === "") {
        setOptions((prev) => ({ ...prev, sheet_width_mm: null }));
        return;
      }
      const parsed = Number(trimmed);
      if (Number.isFinite(parsed) && parsed >= 10 && parsed <= 2000) {
        setOptions((prev) => ({ ...prev, sheet_width_mm: parsed }));
      }
      return;
    }

    if (trimmed === "") return;
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) return;

    if (field === "width_mm" && parsed >= 1) {
      setActivePresetId("custom");
      const newH = Math.round((parsed / Math.max(aspectRatio, 0.05)) * 10) / 10;
      setOptions((prev) => ({ ...prev, width_mm: parsed }));
      setDrafts((prev) => ({ ...prev, height_mm: String(newH) }));
    } else if (field === "height_mm" && parsed >= 1) {
      setActivePresetId("custom");
      const newW = Math.round(parsed * Math.max(aspectRatio, 0.05) * 10) / 10;
      setOptions((prev) => ({ ...prev, width_mm: Math.max(1, newW) }));
      setDrafts((prev) => ({ ...prev, width_mm: String(Math.max(1, newW)) }));
    } else if (field === "min_sliver_mm" && parsed >= 0) {
      setOptions((prev) => ({ ...prev, min_sliver_mm: parsed }));
    } else if (field === "offset_mm" && parsed >= 0) {
      setOptions((prev) => ({ ...prev, offset_mm: parsed }));
    } else if (field === "kerf_mm" && parsed >= 0) {
      setOptions((prev) => ({ ...prev, kerf_mm: parsed }));
    } else if (field === "backing_offset_mm" && parsed >= 0) {
      setOptions((prev) => ({ ...prev, backing_offset_mm: parsed }));
    } else if (field === "gradient_bands" && parsed >= 1 && parsed <= 16) {
      setOptions((prev) => ({ ...prev, gradient_bands: Math.round(parsed) }));
    } else if (field === "copies" && parsed >= 1 && parsed <= 100) {
      setOptions((prev) => ({ ...prev, copies: Math.round(parsed) }));
    } else if (field === "copy_gap_mm" && parsed >= 0 && parsed <= 50) {
      setOptions((prev) => ({ ...prev, copy_gap_mm: parsed }));
    } else if (field === "candidates" && parsed >= 1 && parsed <= 8) {
      setCandidates(Math.round(parsed));
    }
  };

  const handleDraftCommit = (field: keyof NumericDrafts) => {
    const trimmed = drafts[field].trim();
    if (field === "num_colors") {
      const parsed = Number(trimmed);
      const next =
        trimmed === ""
          ? null
          : Number.isFinite(parsed)
          ? Math.max(1, Math.min(32, Math.round(parsed)))
          : options.num_colors;
      updateOption("num_colors", next);
      setDrafts((prev) => ({ ...prev, num_colors: next === null ? "" : String(next) }));
      return;
    }
    if (field === "sheet_width_mm") {
      const parsed = Number(trimmed);
      const next =
        trimmed === ""
          ? null
          : Number.isFinite(parsed)
          ? Math.max(10, Math.min(2000, parsed))
          : options.sheet_width_mm;
      updateOption("sheet_width_mm", next);
      setDrafts((prev) => ({ ...prev, sheet_width_mm: next === null ? "" : String(next) }));
      return;
    }
    const parsed = Number(trimmed);
    const clamp = (val: number, min: number, max: number, fallback: number) =>
      Number.isFinite(val) && trimmed !== "" ? Math.max(min, Math.min(max, val)) : fallback;

    if (field === "width_mm" || field === "height_mm") {
      const w =
        field === "width_mm"
          ? clamp(parsed, 1, 2000, options.width_mm)
          : clamp(parsed * Math.max(aspectRatio, 0.05), 1, 2000, options.width_mm);
      const rW = Math.round(w * 10) / 10;
      const rH = Math.round((rW / Math.max(aspectRatio, 0.05)) * 10) / 10;
      updateOption("width_mm", rW);
      setDrafts((prev) => ({ ...prev, width_mm: String(rW), height_mm: String(rH) }));
    } else if (field === "min_sliver_mm") {
      const next = clamp(parsed, 0, 20, options.min_sliver_mm);
      updateOption("min_sliver_mm", next);
      setDrafts((prev) => ({ ...prev, min_sliver_mm: String(next) }));
    } else if (field === "offset_mm") {
      const next = clamp(parsed, 0, 50, options.offset_mm);
      updateOption("offset_mm", next);
      setDrafts((prev) => ({ ...prev, offset_mm: String(next) }));
    } else if (field === "kerf_mm") {
      const next = clamp(parsed, 0, 10, options.kerf_mm);
      updateOption("kerf_mm", next);
      setDrafts((prev) => ({ ...prev, kerf_mm: String(next) }));
    } else if (field === "backing_offset_mm") {
      const next = clamp(parsed, 0, 30, options.backing_offset_mm);
      updateOption("backing_offset_mm", next);
      setDrafts((prev) => ({ ...prev, backing_offset_mm: String(next) }));
    } else if (field === "gradient_bands") {
      const next = Math.round(clamp(parsed, 1, 16, options.gradient_bands));
      updateOption("gradient_bands", next);
      setDrafts((prev) => ({ ...prev, gradient_bands: String(next) }));
    } else if (field === "copies") {
      const next = Math.round(clamp(parsed, 1, 100, options.copies));
      updateOption("copies", next);
      setDrafts((prev) => ({ ...prev, copies: String(next) }));
    } else if (field === "copy_gap_mm") {
      const next = clamp(parsed, 0, 50, options.copy_gap_mm);
      updateOption("copy_gap_mm", next);
      setDrafts((prev) => ({ ...prev, copy_gap_mm: String(next) }));
    } else if (field === "candidates") {
      const next = Math.round(clamp(parsed, 1, 8, candidates));
      setCandidates(next);
      setDrafts((prev) => ({ ...prev, candidates: String(next) }));
    }
  };

  const handleFitToEnvelope = () => {
    if (!activeEnvelope || !result) return;
    const pad = Math.min(4, activeEnvelope.width_mm * 0.04);
    const maxW = Math.max(10, activeEnvelope.width_mm - pad * 2);
    const maxH = Math.max(10, activeEnvelope.height_mm - pad * 2);
    const a = result.width_mm / Math.max(result.height_mm, 1e-3);
    const fitW = a >= maxW / maxH ? maxW : maxH * a;
    const nextW = Math.max(1, Math.round(fitW * 10) / 10);
    const next: CutOptions = { ...options, width_mm: nextW };
    pushHistory();
    setOptions(next);
    setDrafts(draftsFromOptions(next, candidates, a));
    void runPipeline(next);
  };

  const handleMergeLayers = (layerIds: string[]) => {
    if (layerIds.length < 2) return;
    pushHistory();
    const next: CutOptions = {
      ...options,
      merge_layer_groups: [...options.merge_layer_groups, layerIds],
    };
    setOptions(next);
    void runPipeline(next);
  };

  const handleExcludeLayer = (layerId: string) => {
    pushHistory();
    const next: CutOptions = {
      ...options,
      exclude_layer_ids: Array.from(new Set([...options.exclude_layer_ids, layerId])),
    };
    setOptions(next);
    void runPipeline(next);
  };

  const handleOverrideLayerColor = (layerId: string, hex: string) => {
    pushHistory();
    const next: CutOptions = {
      ...options,
      layer_color_overrides: { ...options.layer_color_overrides, [layerId]: hex },
    };
    setOptions(next);
    void runPipeline(next);
  };

  const handleMoveLayerOrder = (layerId: string, delta: -1 | 1) => {
    const currentOrder = (result?.layers ?? []).map((l) => l.id);
    const idx = currentOrder.indexOf(layerId);
    const targetIdx = idx + delta;
    if (idx < 0 || targetIdx < 0 || targetIdx >= currentOrder.length) return;
    const swapped = [...currentOrder];
    [swapped[idx], swapped[targetIdx]] = [swapped[targetIdx], swapped[idx]];
    pushHistory();
    const next: CutOptions = { ...options, layer_order: swapped };
    setOptions(next);
    void runPipeline(next);
  };

  const handleResetLayerEdits = () => {
    pushHistory();
    const next: CutOptions = {
      ...options,
      exclude_layer_ids: [],
      merge_layer_groups: [],
      layer_color_overrides: {},
      layer_order: [],
      add_backing_layer: false,
    };
    setOptions(next);
    void runPipeline(next);
  };

  const handleToggleLayerVisible = (layerId: string) => {
    if (soloLayerId) {
      setSoloLayerId(null);
      return;
    }
    setHiddenLayerIds((prev) => {
      const next = new Set(prev);
      if (next.has(layerId)) next.delete(layerId);
      else next.add(layerId);
      return next;
    });
  };

  const handleSoloLayer = (layerId: string) => {
    setSoloLayerId((prev) => (prev === layerId ? null : layerId));
    setSelectedLayerId(layerId);
  };

  const handleDropSingleSliver = (sliverId: string) => {
    pushHistory();
    const next: CutOptions = {
      ...options,
      drop_sliver_ids: Array.from(new Set([...options.drop_sliver_ids, sliverId])),
    };
    setOptions(next);
    void runPipeline(next);
  };

  const handleDropSlivers = () => {
    pushHistory();
    const next: CutOptions = { ...options, drop_slivers: true };
    setOptions(next);
    void runPipeline(next);
  };

  const handleRotate90 = () => {
    pushHistory();
    const nextDeg = (((options.rotate_deg + 90) % 360) as 0 | 90 | 180 | 270);
    setOptions((prev) => ({ ...prev, rotate_deg: nextDeg }));
  };

  const toggleSampleMenu = () => {
    if (sampleOpen) {
      setSampleOpen(false);
      return;
    }
    const rect = sampleBtnRef.current?.getBoundingClientRect();
    if (rect) {
      setSamplePos({
        top: Math.round(rect.bottom + 3),
        left: Math.round(Math.min(rect.left, Math.max(8, window.innerWidth - 270))),
      });
    }
    setSampleOpen(true);
  };

  const nodeLabel = result
    ? result.raw_node_count &&
      result.exported_node_count &&
      result.raw_node_count !== result.exported_node_count
      ? `${result.raw_node_count.toLocaleString()} -> ${result.exported_node_count.toLocaleString()} nodes`
      : `${result.node_count.toLocaleString()} nodes`
    : "";

  const overlapLabel = result
    ? unit === "in"
      ? `${(result.overlap_area_mm2 / 645.16).toFixed(4)} in² overlap`
      : `${result.overlap_area_mm2.toFixed(3)} mm² overlap`
    : "";

  const statusText = result
    ? `${fmtUnit(result.width_mm, unit)} × ${fmtUnit(result.height_mm, unit)} ${unit}  ·  ${result.layers.length} layer${result.layers.length === 1 ? "" : "s"}  ·  ${nodeLabel}  ·  ${overlapLabel}  ·  ${result.sliver_count} sliver${result.sliver_count === 1 ? "" : "s"}${result.score_path_count ? `  ·  ${result.score_path_count} score` : ""}${result.copies && result.copies > 1 ? `  ·  ${result.copies} copies` : ""}`
    : "No file loaded  ·  Drop SVG or raster onto cutting mat";

  const exportDisabled = !result || isDirty || sessionExpired;
  const exportDisabledReason = sessionExpired
    ? "Session expired, click Rebuild first"
    : isDirty
    ? "Apply pending changes before exporting"
    : "Load a file to export";

  const runtimeLabel =
    health?.status === "ok"
      ? health.cuda_available
        ? "CUDA READY"
        : result?.tracer === "centerline"
        ? "CPU CENTERLINE"
        : result?.tracer === "classic"
        ? "CPU TRACE"
        : "CPU READY"
      : "OFFLINE";

  const runtimeTone = health?.status === "ok" ? "telem-ok" : "telem-err";

  return (
    <div className="app-frame">
      <header className="topbar cl-topbar" data-hide-embed>
        <div className="topbar-left">
          <BrandMark />
          <span className="brand-name">cutloom</span>
          <span className="brand-sep" aria-hidden="true">/</span>
          <span className="brand-sub">STUDIO</span>
          <span className="brand-ver">v0.5.0</span>
        </div>

        <nav className="topbar-tabs" role="tablist" aria-label="Canvas views">
          {VIEW_TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={view === tab.id}
              title={`${tab.label} (${tab.key})`}
              className={`mode-tab ${view === tab.id ? "active" : ""}`}
              onClick={() => {
                setView(tab.id);
                if (tab.id === "stitch") setInspectorTab("embroidery");
              }}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="topbar-right">
          <button
            type="button"
            className="telemetry-btn"
            aria-expanded={envOpen}
            title="Open environment diagnostics"
            onClick={() => setEnvOpen(true)}
          >
            <span className={`telem-seg ${runtimeTone}`}>
              <span className="telem-dot" />
              {runtimeLabel}
            </span>
            <span className="telem-seg cl-telem-local">LOCAL</span>
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="Keyboard shortcuts"
            aria-expanded={shortcutsOpen}
            title="Keyboard shortcuts (?)"
            onClick={() => setShortcutsOpen((v) => !v)}
          >
            ?
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label={theme === "dark" ? "Switch to Pure Paper light theme" : "Switch to Crisp Obsidian dark theme"}
            title={theme === "dark" ? "Switch to Pure Paper (light)" : "Switch to Crisp Obsidian (dark)"}
            onClick={toggleTheme}
          >
            {theme === "dark" ? <SunIcon size={14} /> : <MoonIcon size={14} />}
          </button>
        </div>
      </header>

      <div className="cl-commandbar" role="toolbar" aria-label="Project and transform controls">
        <div className="tb-group">
          <input
            ref={fileInputRef}
            className="hidden-input"
            type="file"
            accept=".svg,.png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,image/svg+xml,image/png,image/jpeg,image/webp,image/bmp,image/tiff"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) handleFileSelected(file);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            className="bar-btn cl-btn-compact"
            onClick={() => fileInputRef.current?.click()}
          >
            Open
          </button>

          <div ref={sampleWrapRef} className="sample-menu-wrap">
            <button
              ref={sampleBtnRef}
              type="button"
              className="bar-btn cl-btn-compact"
              aria-haspopup="menu"
              aria-expanded={sampleOpen}
              onClick={toggleSampleMenu}
            >
              <span>Sample</span>
              <ChevronDownIcon className="btn-chevron" size={11} />
            </button>
          </div>

          <div className="select-wrap cl-preset-wrap">
            <select
              className="custom-select cl-select cl-preset-select"
              aria-label="Machine preset"
              value={activePresetId}
              onChange={(e) => applyPreset(e.target.value)}
            >
              {MACHINE_PRESETS.map((preset) => (
                <option key={preset.id} value={preset.id}>
                  {preset.label}
                </option>
              ))}
              {activePresetId === "custom" && <option value="custom">Custom</option>}
            </select>
            <ChevronDownIcon />
          </div>

          <div className="tb-sep" />
          <button
            type="button"
            className="icon-btn cl-icon-sm"
            disabled={past.length === 0}
            title="Undo (Ctrl+Z)"
            aria-label="Undo"
            onClick={handleUndo}
          >
            <UndoIcon size={13} />
          </button>
          <button
            type="button"
            className="icon-btn cl-icon-sm"
            disabled={future.length === 0}
            title="Redo (Ctrl+Shift+Z)"
            aria-label="Redo"
            onClick={handleRedo}
          >
            <RedoIcon size={13} />
          </button>
          {sourceLabel && (
            <span className="cl-source-chip mono" title={sourceLabel}>
              {sourceLabel}
            </span>
          )}
        </div>

        <div className="tb-group">
          <label
            className="tb-field"
            htmlFor="tb-width"
            title={
              unit === "in"
                ? `Artwork width (saves in mm; ${fmtUnit(options.width_mm, "in")} in, aspect locked)`
                : "Artwork width (mm, aspect locked)"
            }
          >
            <span className="tb-field-label">W</span>
            <input
              id="tb-width"
              type="number"
              min={1}
              max={2000}
              step={1}
              value={drafts.width_mm}
              onChange={(e) => handleDraftChange("width_mm", e.target.value)}
              onBlur={() => handleDraftCommit("width_mm")}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  handleDraftCommit("width_mm");
                  if (hasSource) void runPipeline(options);
                }
              }}
            />
          </label>
          <span className="tb-x">x</span>
          <label
            className="tb-field"
            htmlFor="tb-height"
            title={
              unit === "in"
                ? `Artwork height (saves in mm; ${fmtUnit(options.width_mm / Math.max(aspectRatio, 0.05), "in")} in, aspect locked)`
                : "Artwork height (mm, aspect locked)"
            }
          >
            <span className="tb-field-label">H</span>
            <input
              id="tb-height"
              type="number"
              min={1}
              max={2000}
              step={1}
              value={drafts.height_mm}
              onChange={(e) => handleDraftChange("height_mm", e.target.value)}
              onBlur={() => handleDraftCommit("height_mm")}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  handleDraftCommit("height_mm");
                  if (hasSource) void runPipeline(options);
                }
              }}
            />
            <span className="tb-field-unit">{unit === "in" ? "mm*" : "mm"}</span>
          </label>

          <button
            type="button"
            className={`bar-btn cl-btn-compact ${
              options.mirror_x ? "is-active" : ""
            }`}
            title="Mirror horizontally (HTV iron-on vinyl)"
            aria-label="Mirror horizontally"
            aria-pressed={options.mirror_x}
            onClick={() => updateOption("mirror_x", !options.mirror_x)}
          >
            <FlipXIcon size={13} />
          </button>
          <button
            type="button"
            className={`bar-btn cl-btn-compact mono ${
              options.rotate_deg !== 0 ? "is-active" : ""
            }`}
            title={`Rotate 90 degrees clockwise (currently ${options.rotate_deg} deg)`}
            onClick={handleRotate90}
          >
            <RotateCwIcon size={12} />
            <span>{options.rotate_deg === 0 ? "90°" : `${options.rotate_deg}°`}</span>
          </button>

          <label
            className="cl-auto-switch"
            title="Automatically re-run fast CPU edits after 450ms (disabled for Neural mode)"
          >
            <span className="sw-control sw-compact">
              <input
                type="checkbox"
                className="sw-input"
                checked={autoPreview}
                onChange={(e) => setAutoPreview(e.target.checked)}
              />
              <span className="sw-track" aria-hidden="true">
                <span className="sw-thumb" />
              </span>
            </span>
            <span>Auto</span>
          </label>

          <button
            type="button"
            className={`bar-btn cl-btn-compact ${
              isDirty || sessionExpired ? "bar-btn-primary" : ""
            }`}
            disabled={!hasSource || busy}
            title="Apply cut setup (Ctrl+Enter)"
            onClick={() => void runPipeline(options)}
          >
            {busy ? "Running..." : sessionExpired ? "Rebuild" : "Apply"}
          </button>

          <div className="tb-sep" />
          <ExportMenu
            result={result}
            embroidery={embroidery}
            primaryFormat={primaryExport}
            disabled={exportDisabled}
            disabledReason={exportDisabledReason}
            onExport={handleSafeDownload}
          />
        </div>
      </div>

      <main className="workspace">
        <ViewportPanel
          view={view}
          unit={unit}
          onToggleUnit={() => setUnit((u) => (u === "mm" ? "in" : "mm"))}
          originalUrl={originalUrl}
          originalLabel={sourceLabel}
          sourceKind={sourceKind}
          result={result}
          embroidery={embroidery}
          embroideryBusy={embroideryBusy}
          embroideryError={embroideryError}
          selectedLayerId={selectedLayerId}
          soloLayerId={soloLayerId}
          hiddenLayerIds={hiddenLayerIds}
          hoveredSliver={hoveredSliver}
          zoomCommand={zoomCommand}
          refImageName={refImageFile?.name ?? null}
          envelope={activeEnvelope}
          showEnvelope={showEnvelope && Boolean(activeEnvelope)}
          onToggleEnvelope={() => setShowEnvelope((v) => !v)}
          measureActive={measureActive}
          onToggleMeasure={() => setMeasureActive((v) => !v)}
          onFitToEnvelope={handleFitToEnvelope}
          showUnderlay={embOptions.underlay}
          onToggleUnderlay={() => handleEmbOptionChange("underlay", !embOptions.underlay)}
          demos={demos}
          onSelectDemo={(item) => {
            const match = demos.find((d) => d.id === item.id);
            if (match) handleSelectDemo(match);
          }}
          onStartWorkflow={handleStartWorkflow}
          onSelectLayer={setSelectedLayerId}
          onSoloLayer={handleSoloLayer}
          onFileDropped={handleFileSelected}
          onReferenceImageSelected={(f) => {
            setRefImageFile(f);
            void runPipeline(options, { refFile: f });
          }}
          onOpenPicker={() => fileInputRef.current?.click()}
          onLoadSample={handleLoadBuiltInSample}
          onCursorMmChange={setCursorMm}
          busy={busy}
          progressText={progressText}
          error={error}
          installCommand={installCommand}
          onDismissError={() => {
            setError(null);
            setInstallCommand(null);
          }}
        />

        <InspectorPanel
          activeTab={inspectorTab}
          onTabChange={setInspectorTab}
          result={result}
          embroidery={embroidery}
          embroideryBusy={embroideryBusy}
          embroideryError={embroideryError}
          embOptions={embOptions}
          onEmbOptionChange={handleEmbOptionChange}
          unit={unit}
          options={options}
          tracer={tracer}
          envelopeId={envelopeId}
          showEnvelope={showEnvelope}
          onEnvelopeChange={(id) => {
            setEnvelopeId(id);
            if (id) setShowEnvelope(true);
          }}
          onToggleEnvelope={() => setShowEnvelope((v) => !v)}
          onFitToEnvelope={handleFitToEnvelope}
          palettes={palettes}
          drafts={drafts}
          candidatesDisabled={sourceKind === "svg"}
          busy={busy}
          selectedLayerId={selectedLayerId}
          soloLayerId={soloLayerId}
          hiddenLayerIds={hiddenLayerIds}
          hoveredSliver={hoveredSliver}
          onSelectLayer={setSelectedLayerId}
          onSoloLayer={handleSoloLayer}
          onToggleLayerVisible={handleToggleLayerVisible}
          onShowAllLayers={() => {
            setHiddenLayerIds(new Set());
            setSelectedLayerId(null);
            setSoloLayerId(null);
          }}
          onHoverSliver={setHoveredSliver}
          onDropSingleSliver={handleDropSingleSliver}
          onDropSlivers={handleDropSlivers}
          onOptionChange={updateOption}
          onTracerChange={(m) => {
            pushHistory();
            setActivePresetId("custom");
            setTracer(m);
          }}
          onDraftChange={handleDraftChange}
          onDraftCommit={handleDraftCommit}
          onMergeLayers={handleMergeLayers}
          onExcludeLayer={handleExcludeLayer}
          onOverrideLayerColor={handleOverrideLayerColor}
          onMoveLayerOrder={handleMoveLayerOrder}
          onResetLayerEdits={handleResetLayerEdits}
          onExportEmbroidery={handleSafeDownload}
          layerFilterRef={layerFilterRef}
        />
      </main>

      <footer className="statusbar">
        <div className="status-left">
          {result ? (
            <div className="cl-ledger">
              <span className="cl-ledger-seg">
                <span className="cl-ledger-k">DIM</span>
                <span className="cl-ledger-v">
                  {fmtUnit(result.width_mm, unit)}×{fmtUnit(result.height_mm, unit)} {unit}
                </span>
              </span>
              <span className="cl-ledger-seg">
                <span className="cl-ledger-k">LAYERS</span>
                <span className="cl-ledger-v">{result.layers.length}</span>
              </span>
              <span className="cl-ledger-seg">
                <span className="cl-ledger-k">NODES</span>
                <span className="cl-ledger-v">{nodeLabel.replace(" nodes", "")}</span>
              </span>
              <span className="cl-ledger-seg">
                <span className="cl-ledger-k">OVERLAP</span>
                <span className={`cl-ledger-v ${result.overlap_area_mm2 > 0 ? "metric-ochre" : "metric-ok"}`}>
                  {unit === "in"
                    ? `${(result.overlap_area_mm2 / 645.16).toFixed(4)} in²`
                    : `${result.overlap_area_mm2.toFixed(3)} mm²`}
                </span>
              </span>
              <span className="cl-ledger-seg">
                <span className="cl-ledger-k">SLIVERS</span>
                <span className={`cl-ledger-v ${result.sliver_count > 0 ? "metric-warn" : "metric-ok"}`}>
                  {result.sliver_count}
                </span>
              </span>
              {result.score_path_count ? (
                <span className="cl-ledger-seg">
                  <span className="cl-ledger-k">SCORE</span>
                  <span className="cl-ledger-v metric-info">{result.score_path_count}</span>
                </span>
              ) : null}
              {result.copies && result.copies > 1 ? (
                <span className="cl-ledger-seg">
                  <span className="cl-ledger-k">COPIES</span>
                  <span className="cl-ledger-v">{result.copies}</span>
                </span>
              ) : null}
            </div>
          ) : (
            <span>{statusText}</span>
          )}
          {busy && progressText ? (
            <span className="cl-status-state">  ·  {progressText}</span>
          ) : error ? (
            <span className="status-err cl-status-state">  ·  Error</span>
          ) : sessionExpired ? (
            <span className="status-err cl-status-state">  ·  Session expired</span>
          ) : isDirty ? (
            <span className="status-stale cl-status-state">  ·  Unapplied changes</span>
          ) : result ? (
            <span className="cl-status-state metric-ok">  ·  Ready</span>
          ) : null}
        </div>
        <div className="status-right">
          {cursorMm && (
            <span className="status-coords">
              X {fmtUnit(cursorMm.x, unit)} · Y {fmtUnit(cursorMm.y, unit)} {unit}
            </span>
          )}
          <span>Booyaka101 · 100% local</span>
        </div>
      </footer>

      {envOpen && (
        <div
          className="drawer-scrim"
          onClick={() => setEnvOpen(false)}
          aria-hidden="true"
        />
      )}
      <aside
        className={`slide-drawer ${envOpen ? "open" : ""}`}
        role="dialog"
        aria-modal={envOpen || undefined}
        aria-label="Environment diagnostics"
        aria-hidden={!envOpen}
      >
        <div className="drawer-head">
          <h2>Environment diagnostics</h2>
          <div className="drawer-actions">
            <button
              type="button"
              className="icon-btn"
              aria-label="Close environment drawer"
              tabIndex={envOpen ? 0 : -1}
              onClick={() => setEnvOpen(false)}
            >
              <CloseIcon size={12} />
            </button>
          </div>
        </div>
        <div className="drawer-summary">
          <div className="drawer-stat">
            <span className="drawer-stat-k">Backend</span>
            <span className="drawer-stat-v">{runtimeLabel}</span>
          </div>
          <div className="drawer-stat">
            <span className="drawer-stat-k">Network</span>
            <span className="drawer-stat-v">127.0.0.1 local</span>
          </div>
        </div>
        <div className="drawer-body">
          <pre className="code-pre">{`CutLoom v0.5.0 (Booyaka v3 Workbench)
Author: Christo Bosch / Booyaka101
Status: ${health?.status ?? "offline"}
CUDA available: ${health?.cuda_available ? "yes" : "no"}
Classic CPU trace: ${health?.classic_tracer ? "yes" : "no"}
Centerline trace: ${health?.centerline_tracer ? "yes" : "no"}
Embroidery engine: ${health?.embroidery ? "yes" : "no"}
Active source: ${sourceLabel || "none"}
Active preset: ${activePreset?.label ?? "Custom"}
Theme key: localStorage["booyaka:theme"] (${theme})`}</pre>
        </div>
      </aside>

      {shortcutsOpen && (
        <div className="shortcuts-popover" role="dialog" aria-label="Keyboard shortcuts">
          <h2>
            <span>Shortcuts</span>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close shortcuts"
              onClick={() => setShortcutsOpen(false)}
            >
              <CloseIcon size={11} />
            </button>
          </h2>
          <div className="shortcut-row"><span>Apply cut setup</span><kbd>Ctrl+Enter</kbd></div>
          <div className="shortcut-row"><span>Filter layers</span><kbd>/</kbd></div>
          <div className="shortcut-row"><span>Switch canvas view</span><kbd>1 - 6</kbd></div>
          <div className="shortcut-row"><span>Toggle measure caliper</span><kbd>M</kbd></div>
          <div className="shortcut-row"><span>Fit canvas to viewport</span><kbd>F</kbd></div>
          <div className="shortcut-row"><span>Zoom in / out</span><kbd>+ / -</kbd></div>
          <div className="shortcut-row"><span>Undo / Redo</span><kbd>Ctrl+Z</kbd></div>
          <div className="shortcut-row"><span>Toggle shortcuts</span><kbd>?</kbd></div>
          <div className="shortcut-row"><span>Close drawers &amp; menus</span><kbd>Esc</kbd></div>
        </div>
      )}

      {sampleOpen && (
        <div
          ref={sampleMenuRef}
          className="sample-menu"
          role="menu"
          style={{ top: `${samplePos.top}px`, left: `${samplePos.left}px` }}
        >
          {(() => {
            const builtInActive = !activeDemoId && sourceSvgText === SAMPLE_DEMO_SVG;
            return (
              <button
                type="button"
                role="menuitem"
                className={`sample-menu-item ${builtInActive ? "active" : ""}`}
                onClick={handleLoadBuiltInSample}
              >
                <span className="sample-menu-thumb sample-menu-thumb-fallback">SVG</span>
                <span className="sample-menu-item-text">
                  <span className="sample-menu-title">Demo Badge</span>
                  <span className="sample-menu-sub">Built-in SVG (dup grad + sliver)</span>
                </span>
                {builtInActive && (
                  <span className="sample-menu-check" aria-hidden="true">
                    <CheckIcon size={12} />
                  </span>
                )}
              </button>
            );
          })()}
          {demos.map((demo) => {
            const isActive = activeDemoId === demo.id;
            return (
              <button
                key={demo.id}
                type="button"
                role="menuitem"
                className={`sample-menu-item ${isActive ? "active" : ""}`}
                onClick={() => handleSelectDemo(demo)}
              >
                {demo.thumbnail_data_url ? (
                  <img
                    className="sample-menu-thumb"
                    src={demo.thumbnail_data_url}
                    alt=""
                  />
                ) : (
                  <span className="sample-menu-thumb sample-menu-thumb-fallback">
                    {demo.kind === "raster" ? "PNG" : "SVG"}
                  </span>
                )}
                <span className="sample-menu-item-text">
                  <span className="sample-menu-title">{demo.title}</span>
                  <span className="sample-menu-sub">{demo.filename}</span>
                </span>
                {isActive && (
                  <span className="sample-menu-check" aria-hidden="true">
                    <CheckIcon size={12} />
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
