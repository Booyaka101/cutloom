import { useEffect, useState, type RefObject } from "react";
import {
  ENVELOPE_PRESETS,
  FABRIC_PRESET_OPTIONS,
  LAYER_STITCH_OPTIONS,
  PALETTE_OPTIONS,
  THREAD_PALETTE_OPTIONS,
  TRACER_OPTIONS,
} from "../presets";
import type {
  CutOptions,
  EmbroideryFormat,
  EmbroideryOptions,
  EmbroideryPreview,
  FabricPresetId,
  InspectorTab,
  LayerStitchMode,
  PaletteCatalogEntry,
  PrepResponse,
  ScoreStitchType,
  SliverWarning,
  StitchMode,
  ThreadPaletteMode,
  TracerMode,
  UnitMode,
} from "../types";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  ChevronDownIcon,
  CloseIcon,
  EyeIcon,
  SearchIcon,
} from "./Icons";
import { LayerSwatchPicker } from "./LayerSwatchPicker";

export interface NumericDrafts {
  width_mm: string;
  height_mm: string;
  num_colors: string;
  min_sliver_mm: string;
  candidates: string;
  gradient_bands: string;
  offset_mm: string;
  kerf_mm: string;
  backing_offset_mm: string;
  copies: string;
  copy_gap_mm: string;
  sheet_width_mm: string;
}

interface InspectorPanelProps {
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  result: PrepResponse | null;
  embroidery: EmbroideryPreview | null;
  embroideryBusy: boolean;
  embroideryError: string | null;
  embOptions: EmbroideryOptions;
  onEmbOptionChange: <K extends keyof EmbroideryOptions>(
    key: K,
    value: EmbroideryOptions[K]
  ) => void;
  unit: UnitMode;
  options: CutOptions;
  tracer: TracerMode;
  envelopeId: string;
  showEnvelope: boolean;
  onEnvelopeChange: (id: string) => void;
  onToggleEnvelope: () => void;
  onFitToEnvelope: () => void;
  palettes: Record<string, PaletteCatalogEntry>;
  drafts: NumericDrafts;
  candidatesDisabled: boolean;
  busy: boolean;
  selectedLayerId: string | null;
  soloLayerId: string | null;
  hiddenLayerIds: Set<string>;
  hoveredSliver: SliverWarning | null;
  onSelectLayer: (layerId: string | null) => void;
  onSoloLayer: (layerId: string) => void;
  onToggleLayerVisible: (layerId: string) => void;
  onShowAllLayers: () => void;
  onHoverSliver: (sliver: SliverWarning | null) => void;
  onDropSingleSliver: (sliverId: string) => void;
  onDropSlivers: () => void;
  onOptionChange: <K extends keyof CutOptions>(key: K, value: CutOptions[K]) => void;
  onTracerChange: (mode: TracerMode) => void;
  onDraftChange: (field: keyof NumericDrafts, raw: string) => void;
  onDraftCommit: (field: keyof NumericDrafts) => void;
  onMergeLayers: (layerIds: string[]) => void;
  onExcludeLayer: (layerId: string) => void;
  onOverrideLayerColor: (layerId: string, hex: string) => void;
  onMoveLayerOrder: (layerId: string, delta: -1 | 1) => void;
  onResetLayerEdits: () => void;
  onExportEmbroidery?: (fmt: EmbroideryFormat, url: string, fallbackName: string) => void;
  layerFilterRef?: RefObject<HTMLInputElement>;
}

const MM_PER_IN = 25.4;

export function InspectorPanel(props: InspectorPanelProps) {
  const {
    activeTab,
    onTabChange,
    result,
    embroidery,
    embroideryBusy,
    embroideryError,
    embOptions,
    onEmbOptionChange,
    unit,
    options,
    tracer,
    envelopeId,
    showEnvelope,
    onEnvelopeChange,
    onToggleEnvelope,
    onFitToEnvelope,
    palettes,
    drafts,
    candidatesDisabled,
    busy,
    selectedLayerId,
    soloLayerId,
    hiddenLayerIds,
    hoveredSliver,
    onSelectLayer,
    onSoloLayer,
    onToggleLayerVisible,
    onShowAllLayers,
    onHoverSliver,
    onDropSingleSliver,
    onDropSlivers,
    onOptionChange,
    onTracerChange,
    onDraftChange,
    onDraftCommit,
    onMergeLayers,
    onExcludeLayer,
    onOverrideLayerColor,
    onMoveLayerOrder,
    onResetLayerEdits,
    onExportEmbroidery,
    layerFilterRef,
  } = props;

  const [checkedIds, setCheckedIds] = useState<string[]>([]);
  const [layerQuery, setLayerQuery] = useState("");
  const [swatchAnchor, setSwatchAnchor] = useState<{
    layerId: string;
    hex: string;
    rect: DOMRect;
  } | null>(null);
  const [embDrafts, setEmbDrafts] = useState({
    row_spacing_mm: String(embOptions.row_spacing_mm),
    stitch_length_mm: String(embOptions.stitch_length_mm),
    fill_angle_deg: String(embOptions.fill_angle_deg),
    trim_jump_mm: String(embOptions.trim_jump_mm),
    pull_comp_mm: String(embOptions.pull_comp_mm),
    satin_max_width_mm: String(embOptions.satin_max_width_mm),
    satin_split_mm: String(embOptions.satin_split_mm),
  });

  useEffect(() => {
    setEmbDrafts({
      row_spacing_mm: String(embOptions.row_spacing_mm),
      stitch_length_mm: String(embOptions.stitch_length_mm),
      fill_angle_deg: String(embOptions.fill_angle_deg),
      trim_jump_mm: String(embOptions.trim_jump_mm),
      pull_comp_mm: String(embOptions.pull_comp_mm),
      satin_max_width_mm: String(embOptions.satin_max_width_mm),
      satin_split_mm: String(embOptions.satin_split_mm),
    });
  }, [
    embOptions.row_spacing_mm,
    embOptions.stitch_length_mm,
    embOptions.fill_angle_deg,
    embOptions.trim_jump_mm,
    embOptions.pull_comp_mm,
    embOptions.satin_max_width_mm,
    embOptions.satin_split_mm,
  ]);

  type EmbNumericField = keyof typeof embDrafts;
  const EMB_BOUNDS: Record<EmbNumericField, [number, number]> = {
    row_spacing_mm: [0.15, 2.0],
    stitch_length_mm: [1.0, 8.0],
    fill_angle_deg: [-180, 180],
    trim_jump_mm: [0.5, 11.5],
    pull_comp_mm: [0, 1.0],
    satin_max_width_mm: [1.0, 20.0],
    satin_split_mm: [2.0, 11.5],
  };

  const handleEmbDraftChange = (field: EmbNumericField, raw: string) => {
    setEmbDrafts((prev) => ({ ...prev, [field]: raw }));
    const trimmed = raw.trim();
    if (trimmed === "") return;
    const v = Number(trimmed);
    const [min, max] = EMB_BOUNDS[field];
    if (Number.isFinite(v) && v >= min && v <= max) {
      onEmbOptionChange(field, v);
    }
  };

  const handleEmbDraftCommit = (field: EmbNumericField) => {
    const trimmed = embDrafts[field].trim();
    const v = Number(trimmed);
    const [min, max] = EMB_BOUNDS[field];
    const next =
      trimmed !== "" && Number.isFinite(v)
        ? Math.max(min, Math.min(max, v))
        : embOptions[field];
    onEmbOptionChange(field, next);
    setEmbDrafts((prev) => ({ ...prev, [field]: String(next) }));
  };

  const mmUnit = unit === "in" ? "mm*" : "mm";

  const layers = result?.layers ?? [];
  const normalizedQuery = layerQuery.trim().toLowerCase();
  const filteredLayers = normalizedQuery
    ? layers.filter(
        (l) =>
          l.name.toLowerCase().includes(normalizedQuery) ||
          l.color_hex.toLowerCase().includes(normalizedQuery) ||
          (l.swatch_name ?? "").toLowerCase().includes(normalizedQuery)
      )
    : layers;
  const slivers = result?.slivers ?? [];
  const visibleSlivers = selectedLayerId
    ? slivers.filter((s) => s.layer_id === selectedLayerId)
    : slivers;
  const textSkipped = Number(
    result?.text_elements_skipped ??
      (result?.report?.text_elements_skipped as number | undefined) ??
      0
  );
  const warnings = result?.warnings ?? [];
  const san = result?.sanitize_report;
  const rawNodes = result?.raw_node_count ?? result?.node_count ?? 0;
  const expNodes = result?.exported_node_count ?? result?.node_count ?? 0;
  const scoreCount = result?.score_path_count ?? 0;
  const clipApplied = result?.clip_paths_applied ?? san?.clip_paths_applied ?? 0;
  const textOutlined =
    result?.text_elements_outlined ?? san?.text_elements_outlined ?? 0;
  const issueCount =
    slivers.length + textSkipped + warnings.length + (result?.diff_error ? 1 : 0);

  const fmtLen = (mm: number) =>
    unit === "in" ? `${(mm / MM_PER_IN).toFixed(2)} in` : `${mm.toFixed(2)} mm`;
  const fmtArea = (mm2: number) =>
    unit === "in" ? `${(mm2 / 645.16).toFixed(3)} in2` : `${mm2.toFixed(1)} mm2`;
  const displayMinSliver =
    unit === "in"
      ? `${(options.min_sliver_mm / MM_PER_IN).toFixed(2)} in`
      : `${options.min_sliver_mm} mm`;

  const hasLayerEdits =
    options.exclude_layer_ids.length > 0 ||
    options.merge_layer_groups.length > 0 ||
    Object.keys(options.layer_color_overrides).length > 0 ||
    options.layer_order.length > 0 ||
    options.add_backing_layer;

  const validChecked = checkedIds.filter((id) => layers.some((l) => l.id === id));

  const toggleCheck = (layerId: string) => {
    setCheckedIds((prev) =>
      prev.includes(layerId) ? prev.filter((x) => x !== layerId) : [...prev, layerId]
    );
  };

  return (
    <aside className="inspector" aria-label="Inspector">
      <div className="insp-tabs" role="tablist" aria-label="Inspector tabs">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "layers"}
          className={`insp-tab ${activeTab === "layers" ? "active" : ""}`}
          onClick={() => onTabChange("layers")}
        >
          Layers {layers.length > 0 ? <span className="insp-tab-badge">{layers.length + (scoreCount > 0 ? 1 : 0)}</span> : null}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "setup"}
          className={`insp-tab ${activeTab === "setup" ? "active" : ""}`}
          onClick={() => onTabChange("setup")}
        >
          Setup
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "embroidery"}
          className={`insp-tab ${activeTab === "embroidery" ? "active" : ""}`}
          onClick={() => onTabChange("embroidery")}
        >
          Stitch
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "issues"}
          className={`insp-tab ${activeTab === "issues" ? "active" : ""}`}
          onClick={() => onTabChange("issues")}
        >
          Issues{" "}
          {issueCount > 0 ? (
            <span className="insp-tab-badge is-warn">{issueCount}</span>
          ) : null}
        </button>
      </div>

      <div className="insp-body">
        {activeTab === "layers" && (
          <section className="insp-pane">
            <div className="insp-pane-bar">
              <div className="tb-group">
                {validChecked.length >= 2 && (
                  <button
                    type="button"
                    className="insp-link-btn"
                    disabled={busy}
                    onClick={() => {
                      onMergeLayers(validChecked);
                      setCheckedIds([]);
                    }}
                    title="Merge checked layers into the first checked layer"
                  >
                    Merge ({validChecked.length})
                  </button>
                )}
                {(hiddenLayerIds.size > 0 || selectedLayerId || soloLayerId) && (
                  <button type="button" className="insp-link-btn" onClick={onShowAllLayers}>
                    Show all
                  </button>
                )}
              </div>
              {hasLayerEdits && (
                <button
                  type="button"
                  className="insp-link-btn"
                  disabled={busy}
                  onClick={() => {
                    setCheckedIds([]);
                    onResetLayerEdits();
                  }}
                >
                  Reset edits
                </button>
              )}
            </div>

            {(layers.length > 0 || scoreCount > 0) && (
              <div className="layer-filter-wrap">
                <SearchIcon className="layer-filter-icon" size={12} />
                <input
                  ref={layerFilterRef}
                  type="search"
                  className="search-input layer-filter-input"
                  placeholder="Filter layers (/)"
                  aria-label="Filter layers"
                  value={layerQuery}
                  onChange={(e) => setLayerQuery(e.target.value)}
                />
              </div>
            )}

            {layers.length === 0 && scoreCount === 0 ? (
              <div className="insp-muted">No layers prepared yet.</div>
            ) : filteredLayers.length === 0 && !(scoreCount > 0 && "score".includes(normalizedQuery)) ? (
              <div className="insp-muted">No layers match "{layerQuery}".</div>
            ) : (
              <div className="layer-table">
                {filteredLayers.map((layer) => {
                  const idx = layers.findIndex((l) => l.id === layer.id);
                  const selected = selectedLayerId === layer.id;
                  const isSolo = soloLayerId === layer.id;
                  const hidden = soloLayerId
                    ? layer.id !== soloLayerId
                    : hiddenLayerIds.has(layer.id);
                  const checked = validChecked.includes(layer.id);
                  return (
                    <div
                      key={layer.id}
                      className={`layer-tr-v3 ${selected || isSolo ? "selected" : ""} ${
                        hidden ? "hidden-row" : ""
                      }`}
                    >
                      <input
                        type="checkbox"
                        className="layer-check"
                        checked={checked}
                        onChange={() => toggleCheck(layer.id)}
                        aria-label={`Select ${layer.name} for merge`}
                      />
                      <button
                        type="button"
                        className={`eye-btn ${hidden ? "is-off" : ""}`}
                        onClick={() => onToggleLayerVisible(layer.id)}
                        title={hidden ? "Show layer" : "Hide layer"}
                        aria-label={hidden ? `Show ${layer.name}` : `Hide ${layer.name}`}
                      >
                        <EyeIcon open={!hidden} />
                      </button>
                      <button
                        type="button"
                        className="swatch-btn"
                        style={{ background: layer.color_hex }}
                        title="Click to change layer color from palette or custom hex"
                        aria-label={`Change color of ${layer.name}`}
                        onClick={(e) => {
                          setSwatchAnchor({
                            layerId: layer.id,
                            hex: layer.color_hex,
                            rect: e.currentTarget.getBoundingClientRect(),
                          });
                        }}
                      />
                      <button
                        type="button"
                        className="layer-select-btn-v3"
                        title={
                          layer.is_backing
                            ? "Cut first (bottom backing). Click to highlight, double-click to solo"
                            : "Click to highlight, double-click to solo"
                        }
                        onClick={() => onSelectLayer(selected ? null : layer.id)}
                        onDoubleClick={() => onSoloLayer(layer.id)}
                        aria-pressed={selected || isSolo}
                      >
                        <div className="layer-hex-line">
                          <span>{layer.color_hex.toUpperCase()}</span>
                          {layer.is_backing && (
                            <span className="backing-badge" title="Cut first (bottom backing)">
                              BACK
                            </span>
                          )}
                          {isSolo && <span className="solo-badge">SOLO</span>}
                          {layer.sliver_count > 0 && (
                            <span className="sliver-inline">!{layer.sliver_count}</span>
                          )}
                        </div>
                        {layer.swatch_name && (
                          <div className="swatch-name-line" title={layer.swatch_name}>
                            {layer.swatch_name}
                          </div>
                        )}
                        <div className="layer-sub-line">
                          {layer.polygon_count}p · {layer.exported_node_count ?? layer.node_count}n ·{" "}
                          {fmtArea(layer.area_mm2)}
                        </div>
                      </button>
                      <div className="layer-row-acts">
                        <button
                          type="button"
                          className="mini-icon-btn"
                          disabled={idx === 0 || busy}
                          title="Move layer up in cut order"
                          aria-label={`Move ${layer.name} up`}
                          onClick={() => onMoveLayerOrder(layer.id, -1)}
                        >
                          <ArrowUpIcon size={11} />
                        </button>
                        <button
                          type="button"
                          className="mini-icon-btn"
                          disabled={idx === layers.length - 1 || busy}
                          title="Move layer down in cut order"
                          aria-label={`Move ${layer.name} down`}
                          onClick={() => onMoveLayerOrder(layer.id, 1)}
                        >
                          <ArrowDownIcon size={11} />
                        </button>
                        <button
                          type="button"
                          className="mini-icon-btn is-del"
                          disabled={busy}
                          title="Exclude layer from output"
                          aria-label={`Delete ${layer.name}`}
                          onClick={() => onExcludeLayer(layer.id)}
                        >
                          <CloseIcon size={11} />
                        </button>
                      </div>
                    </div>
                  );
                })}

                {scoreCount > 0 && (() => {
                  const scoreHidden = soloLayerId
                    ? soloLayerId !== "layer-score"
                    : hiddenLayerIds.has("layer-score");
                  const scoreSolo = soloLayerId === "layer-score";
                  const scoreSelected = selectedLayerId === "layer-score";
                  return (
                    <div
                      className={`layer-tr-v3 ${scoreSelected || scoreSolo ? "selected" : ""} ${
                        scoreHidden ? "hidden-row" : ""
                      }`}
                    >
                      <span />
                      <button
                        type="button"
                        className={`eye-btn ${scoreHidden ? "is-off" : ""}`}
                        onClick={() => onToggleLayerVisible("layer-score")}
                        aria-label={scoreHidden ? "Show score lines" : "Hide score lines"}
                        title={scoreHidden ? "Show score lines" : "Hide score lines"}
                      >
                        <EyeIcon open={!scoreHidden} />
                      </button>
                      <span className="swatch" style={{ background: "#00bcd4" }} />
                      <button
                        type="button"
                        className="layer-select-btn-v3"
                        title="Click to select, double-click to solo score lines"
                        onClick={() => onSelectLayer(scoreSelected ? null : "layer-score")}
                        onDoubleClick={() => onSoloLayer("layer-score")}
                      >
                        <div className="layer-hex-line">
                          <span>SCORE</span>
                          {scoreSolo && <span className="solo-badge">SOLO</span>}
                        </div>
                        <div className="layer-sub-line">
                          {scoreCount} open line{scoreCount === 1 ? "" : "s"}
                        </div>
                      </button>
                      <span />
                    </div>
                  );
                })()}
              </div>
            )}

            <div className="backing-box">
              <label className="check-row" title="Add an un-punched solid backing contour beneath all cut layers (great for decals and layered wood)">
                <input
                  type="checkbox"
                  checked={options.add_backing_layer}
                  onChange={(e) => onOptionChange("add_backing_layer", e.target.checked)}
                />
                <span>+ Backing layer</span>
              </label>
              {options.add_backing_layer && (
                <div className="backing-controls">
                  <div className="setup-input-wrap" title="Backing margin around artwork in mm">
                    <input
                      type="number"
                      min={0}
                      max={30}
                      step={0.5}
                      value={drafts.backing_offset_mm}
                      onChange={(e) => onDraftChange("backing_offset_mm", e.target.value)}
                      onBlur={() => onDraftCommit("backing_offset_mm")}
                    />
                    <span className="setup-unit">{mmUnit}</span>
                  </div>
                  <input
                    type="color"
                    className="swatch-native-color"
                    value={options.backing_color_hex}
                    onChange={(e) => onOptionChange("backing_color_hex", e.target.value)}
                    title="Backing layer color"
                  />
                </div>
              )}
              {options.add_backing_layer && unit === "in" && (
                <span className="setup-hint" style={{ display: "block", marginTop: 4 }}>
                  *Numeric inputs save in mm for cutter accuracy.
                </span>
              )}
            </div>
          </section>
        )}

        {activeTab === "setup" && (
          <section className="insp-pane">
            <div className="insp-subhead sec-title">01 / Cut &amp; Machine</div>
            <div className="setup-grid">
              <div className="setup-field full">
                <span className="setup-label" title="Punch-through cuts non-overlapping holes for vinyl; Layered keeps full shapes stacked for laser or HTV.">
                  Cut Mode
                </span>
                <div className="mode-seg">
                  <button
                    type="button"
                    className={options.mode === "punch-through" ? "active" : ""}
                    title="Subtract top layers from lower layers so vinyl never overlaps double-thick"
                    onClick={() => onOptionChange("mode", "punch-through")}
                  >
                    Punch-through
                  </button>
                  <button
                    type="button"
                    className={options.mode === "layered" ? "active" : ""}
                    title="Keep each color layer intact (stacked cut or laser power engraving)"
                    onClick={() => onOptionChange("mode", "layered")}
                  >
                    Layered
                  </button>
                </div>
              </div>

              <label className="setup-field full" htmlFor="insp-envelope">
                <span className="setup-label">
                  <span title="Show physical cutting mat, laser bed, or embroidery hoop boundary on canvas">
                    Machine Envelope
                  </span>
                  <span className="tb-group">
                    <button
                      type="button"
                      className="insp-link-btn"
                      onClick={onToggleEnvelope}
                      disabled={!envelopeId}
                    >
                      {showEnvelope && envelopeId ? "Hide" : "Show"}
                    </button>
                    <button
                      type="button"
                      className="insp-link-btn"
                      onClick={onFitToEnvelope}
                      disabled={!envelopeId || !result}
                      title="Scale artwork width/height to fit inside the selected envelope"
                    >
                      Fit
                    </button>
                  </span>
                </span>
                <div className="select-wrap">
                  <select
                    id="insp-envelope"
                    className="custom-select cl-select"
                    value={envelopeId}
                    onChange={(e) => onEnvelopeChange(e.target.value)}
                  >
                    <option value="">None</option>
                    {ENVELOPE_PRESETS.map((env) => (
                      <option key={env.id} value={env.id}>
                        {env.label} ({fmtLen(env.width_mm)} x {fmtLen(env.height_mm)})
                      </option>
                    ))}
                  </select>
                  <ChevronDownIcon />
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-palette">
                <span className="setup-label" title="Snap artwork colors to nearest physical vinyl or thread swatch using CIEDE2000">
                  Palette
                </span>
                <div className="select-wrap">
                  <select
                    id="insp-palette"
                    className="custom-select cl-select"
                    value={options.palette ?? ""}
                    onChange={(e) =>
                      onOptionChange("palette", e.target.value ? e.target.value : null)
                    }
                  >
                    {PALETTE_OPTIONS.map((p) => (
                      <option key={p.value || "none"} value={p.value}>
                        {p.label}
                      </option>
                    ))}
                  </select>
                  <ChevronDownIcon />
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-tracer">
                <span className="setup-label" title="Raster-to-vector engine: Classic CPU for flat logos, Centerline for line art, Neural for complex art on CUDA">
                  Tracer
                </span>
                <div className="select-wrap">
                  <select
                    id="insp-tracer"
                    className="custom-select cl-select"
                    value={tracer}
                    onChange={(e) => onTracerChange(e.target.value as TracerMode)}
                  >
                    {TRACER_OPTIONS.map((t) => (
                      <option key={t.value} value={t.value}>
                        {t.label}
                      </option>
                    ))}
                  </select>
                  <ChevronDownIcon />
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-colors">
                <span className="setup-label" title="Maximum color layers (leave blank for automatic)">
                  Colors
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="insp-colors"
                    type="number"
                    min={1}
                    max={32}
                    placeholder="auto"
                    value={drafts.num_colors}
                    onChange={(e) => onDraftChange("num_colors", e.target.value)}
                    onBlur={() => onDraftCommit("num_colors")}
                  />
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-sliver">
                <span className="setup-label" title="Flag tiny fragments smaller than this width that tear vinyl during weeding">
                  Min sliver
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="insp-sliver"
                    type="number"
                    min={0}
                    max={20}
                    step={0.1}
                    value={drafts.min_sliver_mm}
                    onChange={(e) => onDraftChange("min_sliver_mm", e.target.value)}
                    onBlur={() => onDraftCommit("min_sliver_mm")}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-offset">
                <span className="setup-label" title="Outer die-cut contour margin around the whole sticker silhouette">
                  Offset
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="insp-offset"
                    type="number"
                    min={0}
                    max={50}
                    step={0.5}
                    value={drafts.offset_mm}
                    onChange={(e) => onDraftChange("offset_mm", e.target.value)}
                    onBlur={() => onDraftCommit("offset_mm")}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-kerf">
                <span className="setup-label" title="Laser beam width compensation: expands outer edges and shrinks holes by half kerf">
                  Kerf
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="insp-kerf"
                    type="number"
                    min={0}
                    max={10}
                    step={0.05}
                    value={drafts.kerf_mm}
                    onChange={(e) => onDraftChange("kerf_mm", e.target.value)}
                    onBlur={() => onDraftCommit("kerf_mm")}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-grad">
                <span className="setup-label" title="Split SVG linear/radial gradients into stacked solid vinyl bands">
                  Grad bands
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="insp-grad"
                    type="number"
                    min={1}
                    max={16}
                    step={1}
                    value={drafts.gradient_bands}
                    onChange={(e) => onDraftChange("gradient_bands", e.target.value)}
                    onBlur={() => onDraftCommit("gradient_bands")}
                  />
                </div>
              </label>

              <label className="setup-field" htmlFor="insp-candidates">
                <span className="setup-label" title="Number of AI neural candidate SVGs ranked by SSIM (neural raster mode only)">
                  <span>Best-of-N</span>
                  {candidatesDisabled && <span className="setup-hint">GPU</span>}
                </span>
                <div className={`setup-input-wrap ${candidatesDisabled ? "disabled" : ""}`}>
                  <input
                    id="insp-candidates"
                    type="number"
                    min={1}
                    max={8}
                    step={1}
                    disabled={candidatesDisabled}
                    value={drafts.candidates}
                    onChange={(e) => onDraftChange("candidates", e.target.value)}
                    onBlur={() => onDraftCommit("candidates")}
                  />
                </div>
              </label>

              {options.gradient_bands > 1 && options.num_colors !== null && (
                <div className="setup-field full">
                  <span className="grad-cap-hint">
                    Clear Colors cap to keep all {options.gradient_bands} gradient bands.
                  </span>
                </div>
              )}
              {unit === "in" && (
                <div className="setup-field full">
                  <span className="setup-hint">*Numeric inputs save in mm for cutter accuracy.</span>
                </div>
              )}
            </div>

            <div className="check-list-2col">
              <label className="check-row" title="Fit smooth cubic Beziers and exact circles to cut paths">
                <input
                  type="checkbox"
                  checked={options.fit_curves}
                  onChange={(e) => onOptionChange("fit_curves", e.target.checked)}
                />
                <span>Fit curves</span>
              </label>
              <label className="check-row" title="Convert live text elements into cuttable glyph outlines">
                <input
                  type="checkbox"
                  checked={options.outline_text}
                  onChange={(e) => onOptionChange("outline_text", e.target.checked)}
                />
                <span>Outline text</span>
              </label>
              <label className="check-row" title="Keep open/stroke-only paths on a single-pass SCORE layer">
                <input
                  type="checkbox"
                  checked={options.score_strokes}
                  onChange={(e) => onOptionChange("score_strokes", e.target.checked)}
                />
                <span>Score lines</span>
              </label>
              <label className="check-row" title="Add corner alignment ticks for multi-color vinyl registration">
                <input
                  type="checkbox"
                  checked={options.registration_marks}
                  onChange={(e) => onOptionChange("registration_marks", e.target.checked)}
                />
                <span>Reg marks</span>
              </label>
              <label className="check-row" title="Add an outer cut box around the design to make peeling vinyl easier">
                <input
                  type="checkbox"
                  checked={options.weeding_box}
                  onChange={(e) => onOptionChange("weeding_box", e.target.checked)}
                />
                <span>Weeding box</span>
              </label>
              <label className="check-row" title="Remove full-canvas background rectangle automatically">
                <input
                  type="checkbox"
                  checked={options.strip_bg}
                  onChange={(e) => onOptionChange("strip_bg", e.target.checked)}
                />
                <span>Strip bg</span>
              </label>
              <label className="check-row" title="Flip horizontally for HTV iron-on vinyl transfer">
                <input
                  type="checkbox"
                  checked={options.mirror_x}
                  onChange={(e) => onOptionChange("mirror_x", e.target.checked)}
                />
                <span>Mirror X</span>
              </label>
              <label className="check-row" title="Remove all sub-threshold sliver fragments automatically">
                <input
                  type="checkbox"
                  checked={options.drop_slivers}
                  onChange={(e) => onOptionChange("drop_slivers", e.target.checked)}
                />
                <span>Auto-drop</span>
              </label>
            </div>

            <div className="sub-section">
              <div className="insp-subhead sec-title">02 / Sheet Tiling (Step &amp; Repeat)</div>
              <div className="setup-grid">
                <label className="setup-field" htmlFor="insp-copies">
                  <span className="setup-label" title="Number of tiled copies to repeat across the sheet (1 to 100)">
                    Copies
                  </span>
                  <div className="setup-input-wrap">
                    <input
                      id="insp-copies"
                      type="number"
                      min={1}
                      max={100}
                      step={1}
                      value={drafts.copies}
                      onChange={(e) => onDraftChange("copies", e.target.value)}
                      onBlur={() => onDraftCommit("copies")}
                    />
                  </div>
                </label>
                <label className="setup-field" htmlFor="insp-gap">
                  <span className="setup-label" title="Spacing between tiled copies in mm">
                    Gap
                  </span>
                  <div className="setup-input-wrap">
                    <input
                      id="insp-gap"
                      type="number"
                      min={0}
                      max={50}
                      step={0.5}
                      value={drafts.copy_gap_mm}
                      onChange={(e) => onDraftChange("copy_gap_mm", e.target.value)}
                      onBlur={() => onDraftCommit("copy_gap_mm")}
                    />
                    <span className="setup-unit">{mmUnit}</span>
                  </div>
                </label>
                <label className="setup-field full" htmlFor="insp-sheet-w">
                  <span className="setup-label" title="Wrap tiled copies to a new row when exceeding this sheet width in mm (blank for square grid)">
                    Sheet width (optional wrap)
                  </span>
                  <div className="setup-input-wrap">
                    <input
                      id="insp-sheet-w"
                      type="number"
                      min={10}
                      max={2000}
                      step={5}
                      placeholder="auto grid"
                      value={drafts.sheet_width_mm}
                      onChange={(e) => onDraftChange("sheet_width_mm", e.target.value)}
                      onBlur={() => onDraftCommit("sheet_width_mm")}
                    />
                    <span className="setup-unit">{mmUnit}</span>
                  </div>
                </label>
              </div>
              {result && (result.copies ?? 1) > 1 && (
                <div className="tile-readout">
                  {result.sheet_cols ?? 1} × {result.sheet_rows ?? 1} grid ·{" "}
                  {fmtLen(result.sheet_width_mm ?? result.width_mm)} ×{" "}
                  {fmtLen(result.sheet_height_mm ?? result.height_mm)} sheet
                </div>
              )}
            </div>
          </section>
        )}

        {activeTab === "embroidery" && (
          <section className="insp-pane">
            <div className="insp-subhead sec-title">01 / Fabric &amp; Stitch Mode</div>
            <div className="setup-grid">
              <label className="setup-field full" htmlFor="emb-fabric-preset">
                <span
                  className="setup-label"
                  title="Apply coordinated density, pull compensation, underlay, and satin limits for common fabrics"
                >
                  Fabric preset
                </span>
                <div className="select-wrap">
                  <select
                    id="emb-fabric-preset"
                    className="custom-select cl-select"
                    value={embOptions.fabric_preset}
                    onChange={(e) =>
                      onEmbOptionChange(
                        "fabric_preset",
                        e.target.value as FabricPresetId
                      )
                    }
                  >
                    {FABRIC_PRESET_OPTIONS.map((opt) => (
                      <option key={opt.value || "custom"} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  <ChevronDownIcon />
                </div>
              </label>

              <div className="setup-field full">
                <span className="setup-label" title="Auto routes narrow strokes (1.0 mm to Satin Max W) to satin columns and wide areas to tatami fill">
                  Stitch mode
                </span>
                <div className="mode-seg mode-seg-3">
                  {(
                    [
                      { id: "auto", label: "Auto", tip: "Auto-route narrow strokes to satin columns and wide regions to tatami fill" },
                      { id: "tatami", label: "Tatami", tip: "Digitize all filled regions with scanline tatami fill" },
                      { id: "satin", label: "Satin", tip: "Attempt satin columns up to 2x split limit (staggered split-satin)" },
                    ] as const
                  ).map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      className={embOptions.stitch_mode === m.id ? "active" : ""}
                      title={m.tip}
                      onClick={() => onEmbOptionChange("stitch_mode", m.id as StitchMode)}
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>

              <label className="setup-field" htmlFor="emb-satin-max">
                <span className="setup-label" title="Max characteristic stroke width routed to satin columns in Auto mode">
                  Satin max W
                </span>
                <div className={`setup-input-wrap ${embOptions.stitch_mode === "tatami" ? "disabled" : ""}`}>
                  <input
                    id="emb-satin-max"
                    type="number"
                    min={1.0}
                    max={20.0}
                    step={0.5}
                    disabled={embOptions.stitch_mode === "tatami"}
                    value={embDrafts.satin_max_width_mm}
                    onChange={(e) => handleEmbDraftChange("satin_max_width_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("satin_max_width_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("satin_max_width_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-satin-split">
                <span className="setup-label" title="Insert staggered split-satin needle drops when column width exceeds this limit">
                  Split satin
                </span>
                <div className={`setup-input-wrap ${embOptions.stitch_mode === "tatami" ? "disabled" : ""}`}>
                  <input
                    id="emb-satin-split"
                    type="number"
                    min={2.0}
                    max={11.5}
                    step={0.5}
                    disabled={embOptions.stitch_mode === "tatami"}
                    value={embDrafts.satin_split_mm}
                    onChange={(e) => handleEmbDraftChange("satin_split_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("satin_split_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("satin_split_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field full" htmlFor="emb-pal">
                <span className="setup-label" title="Keep original layer hex colors or snap to DMC / Madeira thread charts">
                  Thread palette
                </span>
                <div className="select-wrap">
                  <select
                    id="emb-pal"
                    className="custom-select cl-select"
                    value={embOptions.palette}
                    onChange={(e) =>
                      onEmbOptionChange("palette", e.target.value as ThreadPaletteMode)
                    }
                  >
                    {THREAD_PALETTE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  <ChevronDownIcon />
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-row">
                <span className="setup-label" title="Distance between tatami fill rows (lower = denser cover)">
                  Row spacing
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="emb-row"
                    type="number"
                    min={0.15}
                    max={2.0}
                    step={0.05}
                    value={embDrafts.row_spacing_mm}
                    onChange={(e) => handleEmbDraftChange("row_spacing_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("row_spacing_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("row_spacing_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-len">
                <span className="setup-label" title="Target stitch length along fill rows">
                  Stitch len
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="emb-len"
                    type="number"
                    min={1.0}
                    max={8.0}
                    step={0.1}
                    value={embDrafts.stitch_length_mm}
                    onChange={(e) => handleEmbDraftChange("stitch_length_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("stitch_length_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("stitch_length_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-angle">
                <span className="setup-label" title="Direction of tatami fill stitch rows in degrees (-180 to 180)">
                  Fill angle
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="emb-angle"
                    type="number"
                    min={-180}
                    max={180}
                    step={5}
                    value={embDrafts.fill_angle_deg}
                    onChange={(e) => handleEmbDraftChange("fill_angle_deg", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("fill_angle_deg")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("fill_angle_deg");
                    }}
                  />
                  <span className="setup-unit">°</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-trim">
                <span className="setup-label" title="Trigger thread trim when jump exceeds this distance">
                  Trim jump
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="emb-trim"
                    type="number"
                    min={0.5}
                    max={11.5}
                    step={0.5}
                    value={embDrafts.trim_jump_mm}
                    onChange={(e) => handleEmbDraftChange("trim_jump_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("trim_jump_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("trim_jump_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <label className="setup-field" htmlFor="emb-pull">
                <span className="setup-label" title="Outward pull compensation to counter fabric tension shrinkage">
                  Pull comp
                </span>
                <div className="setup-input-wrap">
                  <input
                    id="emb-pull"
                    type="number"
                    min={0}
                    max={1.0}
                    step={0.05}
                    value={embDrafts.pull_comp_mm}
                    onChange={(e) => handleEmbDraftChange("pull_comp_mm", e.target.value)}
                    onBlur={() => handleEmbDraftCommit("pull_comp_mm")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleEmbDraftCommit("pull_comp_mm");
                    }}
                  />
                  <span className="setup-unit">{mmUnit}</span>
                </div>
              </label>

              <div className="setup-field">
                <span className="setup-label" title="Stitch style for open score/line-art paths: Run (single pass) or Bean (triple-pass bold)">
                  Line-art
                </span>
                <div className="mode-seg">
                  <button
                    type="button"
                    className={embOptions.score_stitch_type === "run" ? "active" : ""}
                    title="Single-pass running stitch for fine line art"
                    onClick={() => onEmbOptionChange("score_stitch_type", "run" as ScoreStitchType)}
                  >
                    Run
                  </button>
                  <button
                    type="button"
                    className={embOptions.score_stitch_type === "bean" ? "active" : ""}
                    title="Triple-pass bean stitch for bold, raised outlines"
                    onClick={() => onEmbOptionChange("score_stitch_type", "bean" as ScoreStitchType)}
                  >
                    Bean
                  </button>
                </div>
              </div>
              {unit === "in" && (
                <div className="setup-field full">
                  <span className="setup-hint">*Numeric inputs save in mm for stitch accuracy.</span>
                </div>
              )}
            </div>

            <div className="check-list-2col">
              <label className="check-row" title="Stabilizing edge-run + perpendicular underlay before top fill">
                <input
                  type="checkbox"
                  checked={embOptions.underlay}
                  onChange={(e) => onEmbOptionChange("underlay", e.target.checked)}
                />
                <span>Underlay</span>
              </label>
              <label className="check-row" title="Running stitch border around filled shapes">
                <input
                  type="checkbox"
                  checked={embOptions.include_perimeter}
                  onChange={(e) => onEmbOptionChange("include_perimeter", e.target.checked)}
                />
                <span>Perimeter</span>
              </label>
              <label className="check-row" title="Micro tie-in and tie-off stitches around trims to prevent unraveling">
                <input
                  type="checkbox"
                  checked={embOptions.lock_stitches}
                  onChange={(e) => onEmbOptionChange("lock_stitches", e.target.checked)}
                />
                <span>Lock stitches</span>
              </label>
            </div>

            {layers.length > 0 && (
              <div className="sub-section">
                <div className="emb-subhead-bar">
                  <div className="insp-subhead sec-title" style={{ marginBottom: 0 }}>
                    02 / Layer Overrides
                  </div>
                  {Object.keys(embOptions.layer_stitch_modes).length > 0 && (
                    <button
                      type="button"
                      className="insp-link-btn"
                      onClick={() => onEmbOptionChange("layer_stitch_modes", {})}
                    >
                      Reset
                    </button>
                  )}
                </div>
                <div className="emb-layer-override-list">
                  {layers.map((layer) => {
                    const current = embOptions.layer_stitch_modes[layer.id] ?? "";
                    return (
                      <div key={layer.id} className="emb-layer-override-row">
                        <span
                          className="swatch"
                          style={{ background: layer.color_hex }}
                        />
                        <span
                          className="emb-layer-override-name"
                          title={`${layer.id} (${layer.color_hex.toUpperCase()})`}
                        >
                          {layer.swatch_name || layer.id}
                        </span>
                        <div className="select-wrap">
                          <select
                            className="custom-select cl-select emb-layer-mode-select"
                            aria-label={`Stitch mode override for ${layer.name}`}
                            value={current}
                            onChange={(e) => {
                              const val = e.target.value as "" | LayerStitchMode;
                              const next = { ...embOptions.layer_stitch_modes };
                              if (val === "") {
                                delete next[layer.id];
                              } else {
                                next[layer.id] = val;
                              }
                              onEmbOptionChange("layer_stitch_modes", next);
                            }}
                          >
                            {LAYER_STITCH_OPTIONS.map((opt) => (
                              <option key={opt.value || "default"} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                          <ChevronDownIcon />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {embroideryBusy && (
              <div className="insp-muted" style={{ marginTop: 8 }}>
                Digitizing stitches...
              </div>
            )}
            {embroideryError && (
              <div className="issue-err" style={{ marginTop: 8 }}>
                {embroideryError}
              </div>
            )}

            {embroidery && (
              <div className="sub-section">
                <div className="insp-subhead sec-title">03 / Sew-out Telemetry</div>
                <div className="emb-summary-grid">
                  <div className="emb-summary-item">
                    <span>Stitches</span>
                    <span className="emb-summary-val">
                      {(embroidery.stats.total_stitches ?? embroidery.stats.stitch_count ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Underlay</span>
                    <span className="emb-summary-val">
                      {(embroidery.stats.underlay_stitches ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Satin</span>
                    <span className="emb-summary-val">
                      {(embroidery.stats.satin_stitches ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Blocks</span>
                    <span className="emb-summary-val">{embroidery.stats.color_blocks}</span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Trims</span>
                    <span className="emb-summary-val">
                      {embroidery.stats.trims ?? embroidery.stats.trim_count ?? 0}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Jumps</span>
                    <span className="emb-summary-val">{embroidery.stats.jump_count ?? 0}</span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Travel</span>
                    <span className="emb-summary-val">
                      {fmtLen(embroidery.stats.travel_distance_mm ?? 0)}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Max step</span>
                    <span className="emb-summary-val">
                      {fmtLen(embroidery.stats.max_step_mm)}
                    </span>
                  </div>
                  <div className="emb-summary-item">
                    <span>Est. time</span>
                    <span className="emb-summary-val">
                      {(embroidery.stats.est_minutes ?? embroidery.stats.estimated_minutes ?? 0).toFixed(1)} m
                    </span>
                  </div>
                </div>
                {embroidery.blocks.length > 0 && (
                  <div className="emb-block-list">
                    {embroidery.blocks.map((b, idx) => {
                      const nameText = b.thread_name || b.color_hex;
                      const showCode =
                        Boolean(b.thread_code) &&
                        nameText.replace(/^#/, "").toUpperCase() !==
                          (b.thread_code ?? "").toUpperCase();
                      return (
                        <div key={`${b.layer_id}-${idx}`} className="emb-block-row">
                          <span className="swatch" style={{ background: b.color_hex }} />
                          <span className="emb-block-name">
                            {showCode ? `${b.thread_code} ` : ""}
                            {nameText}
                          </span>
                          <span>
                            {b.stitch_mode ? (
                              <span className="emb-mode-pill">{b.stitch_mode}</span>
                            ) : null}
                          </span>
                          <span>{b.stitch_count}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
                {onExportEmbroidery && result && (
                  <div className="emb-dl-section">
                    <div className="insp-subhead sec-title" style={{ marginTop: 10 }}>
                      04 / Machine Files
                    </div>
                    <div className="emb-dl-grid">
                      {(
                        [
                          ["pes", "Brother"],
                          ["dst", "Tajima"],
                          ["jef", "Janome"],
                          ["vp3", "Viking"],
                          ["exp", "Melco"],
                          ["xxx", "Singer"],
                        ] as const
                      ).map(([fmt, brand]) => {
                        const url = embroidery.downloads[fmt] ?? result.downloads[fmt] ?? "";
                        const stem = result.download_stem || "design";
                        return (
                          <button
                            key={fmt}
                            type="button"
                            className="emb-dl-btn"
                            disabled={!url || embroideryBusy}
                            title={`Download ${brand} .${fmt.toUpperCase()}`}
                            onClick={() => onExportEmbroidery(fmt, url, `${stem}.${fmt}`)}
                          >
                            <span className="emb-dl-ext">.{fmt.toUpperCase()}</span>
                            <span className="emb-dl-brand">{brand}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}
          </section>
        )}

        {activeTab === "issues" && (
          <section className="insp-pane">
            <div className="insp-subhead sec-title">01 / Preflight Checks</div>
            <div className="insp-pane-bar">
              <span className="insp-count">
                {selectedLayerId && slivers.length !== visibleSlivers.length
                  ? `${visibleSlivers.length}/${slivers.length} slivers`
                  : `${issueCount} issue${issueCount === 1 ? "" : "s"}`}
              </span>
              {slivers.length > 0 && (
                <button
                  type="button"
                  className="insp-link-btn danger"
                  onClick={onDropSlivers}
                  disabled={busy || visibleSlivers.length === 0}
                >
                  Drop all
                </button>
              )}
            </div>

            {result?.tracer_note && (
              <div className="tracer-note" role="status">
                {result.tracer_note}
              </div>
            )}

            {textSkipped > 0 && (
              <div className="issue-warn" role="status">
                {textSkipped} &lt;text&gt; element(s) skipped. Enable Outline text
                or convert text to paths.
              </div>
            )}

            {warnings.map((warn, idx) => (
              <div key={idx} className="issue-warn" role="status">
                {warn}
              </div>
            ))}

            {result?.diff_error && (
              <div className="issue-err" role="status">
                Diff failed: {result.diff_error}
              </div>
            )}

            {!result ? (
              <div className="insp-muted">No preflight data yet.</div>
            ) : visibleSlivers.length === 0 &&
              textSkipped === 0 &&
              warnings.length === 0 &&
              !result.diff_error ? (
              <div className="insp-muted">
                No issues below {displayMinSliver}.
              </div>
            ) : (
              visibleSlivers.length > 0 && (
                <div className="issue-list">
                  {visibleSlivers.slice(0, 24).map((s, idx) => {
                    const isHov = hoveredSliver?.id === s.id;
                    return (
                      <div key={`${s.id}-${idx}`} className="issue-item-wrap">
                        <button
                          type="button"
                          className={`issue-row ${isHov ? "hovered" : ""}`}
                          onMouseEnter={() => onHoverSliver(s)}
                          onMouseLeave={() => onHoverSliver(null)}
                          onFocus={() => onHoverSliver(s)}
                          onBlur={() => onHoverSliver(null)}
                          title="Hover to locate sliver on Cut SVG"
                        >
                          <span>
                            {s.layer_id.replace(/^layer-\d+-/, "#")} #{s.polygon_index}
                          </span>
                          <span>
                            {fmtLen(s.min_dim_mm)} · {fmtArea(s.area_mm2)}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="sliver-act-btn"
                          disabled={busy}
                          onClick={() => onDropSingleSliver(s.id)}
                          title={`Drop only sliver ${s.id}`}
                        >
                          Drop
                        </button>
                      </div>
                    );
                  })}
                  {visibleSlivers.length > 24 && (
                    <div className="issue-more-row">
                      +{visibleSlivers.length - 24} more sliver(s)
                    </div>
                  )}
                </div>
              )
            )}

            {san && (
              <div className="sub-section">
                <div className="insp-subhead sec-title">02 / Sanitizer &amp; Fit</div>
                <div className="sanitizer-line">
                  dup {san.duplicate_ids_fixed ?? 0} · clip{" "}
                  {clipApplied > 0 ? `${clipApplied} applied` : san.clip_paths_removed ?? 0} ·
                  text {textOutlined} out · stroke {san.strokes_expanded ?? 0} · score{" "}
                  {scoreCount}
                  {rawNodes > 0 && rawNodes !== expNodes
                    ? ` · ${rawNodes.toLocaleString()} -> ${expNodes.toLocaleString()}n`
                    : ""}
                  {san.xml_repaired ? " · xml repaired" : ""}
                </div>
              </div>
            )}
          </section>
        )}
      </div>

      {swatchAnchor && (
        <LayerSwatchPicker
          anchorRect={swatchAnchor.rect}
          currentHex={swatchAnchor.hex}
          palettes={palettes}
          preferredPalette={options.palette}
          onPick={(hex) => onOverrideLayerColor(swatchAnchor.layerId, hex)}
          onClose={() => setSwatchAnchor(null)}
        />
      )}
    </aside>
  );
}
