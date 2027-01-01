import type {
  CutOptions,
  EmbroideryOptions,
  EnvelopePreset,
  FabricPresetId,
  LayerStitchMode,
  MachinePreset,
} from "./types";

export const FABRIC_PRESETS: Record<
  Exclude<FabricPresetId, "">,
  {
    label: string;
    row_spacing_mm: number;
    pull_comp_mm: number;
    underlay: boolean;
    satin_max_width_mm: number;
    satin_split_mm: number;
  }
> = {
  light_cotton: {
    label: "Light Cotton",
    row_spacing_mm: 0.42,
    pull_comp_mm: 0.15,
    underlay: true,
    satin_max_width_mm: 6.5,
    satin_split_mm: 7.0,
  },
  patch_twill: {
    label: "Patch Twill",
    row_spacing_mm: 0.38,
    pull_comp_mm: 0.22,
    underlay: true,
    satin_max_width_mm: 7.0,
    satin_split_mm: 7.5,
  },
  stretchy_knit: {
    label: "Stretchy Knit",
    row_spacing_mm: 0.42,
    pull_comp_mm: 0.35,
    underlay: true,
    satin_max_width_mm: 6.0,
    satin_split_mm: 6.5,
  },
  cap: {
    label: "Cap",
    row_spacing_mm: 0.4,
    pull_comp_mm: 0.25,
    underlay: true,
    satin_max_width_mm: 6.5,
    satin_split_mm: 7.0,
  },
};

export const FABRIC_PRESET_OPTIONS: { value: FabricPresetId; label: string }[] = [
  { value: "", label: "Custom" },
  { value: "light_cotton", label: "Light Cotton" },
  { value: "patch_twill", label: "Patch Twill" },
  { value: "stretchy_knit", label: "Stretchy Knit" },
  { value: "cap", label: "Cap" },
];

export const LAYER_STITCH_OPTIONS: {
  value: "" | LayerStitchMode;
  label: string;
}[] = [
  { value: "", label: "Default" },
  { value: "auto", label: "Auto" },
  { value: "tatami", label: "Tatami" },
  { value: "satin", label: "Satin" },
  { value: "run", label: "Run Outline" },
  { value: "bean", label: "Bean Outline" },
];

export const DEFAULT_EMBROIDERY_OPTIONS: EmbroideryOptions = {
  fabric_preset: "",
  palette: "none",
  stitch_mode: "auto",
  layer_stitch_modes: {},
  satin_max_width_mm: 6.5,
  satin_split_mm: 7.0,
  row_spacing_mm: 0.4,
  stitch_length_mm: 3.5,
  fill_angle_deg: 45,
  trim_jump_mm: 2.0,
  include_perimeter: true,
  underlay: true,
  pull_comp_mm: 0.0,
  lock_stitches: true,
  score_stitch_type: "run",
};

export const BASE_CUT_DEFAULTS: Omit<
  CutOptions,
  "width_mm" | "mode" | "num_colors" | "min_sliver_mm" | "drop_slivers" | "registration_marks" | "weeding_box" | "strip_bg"
> = {
  drop_sliver_ids: [],
  palette: null,
  fit_curves: true,
  score_strokes: false,
  gradient_bands: 1,
  outline_text: true,
  offset_mm: 0.0,
  kerf_mm: 0.0,
  mirror_x: false,
  rotate_deg: 0,
  exclude_layer_ids: [],
  merge_layer_groups: [],
  layer_color_overrides: {},
  layer_order: [],
  add_backing_layer: false,
  backing_offset_mm: 2.0,
  backing_color_hex: "#ffffff",
  copies: 1,
  copy_gap_mm: 4.0,
  sheet_width_mm: null,
};

export const CLEAN_DEMO_DEFAULTS: CutOptions = {
  ...BASE_CUT_DEFAULTS,
  width_mm: 100,
  mode: "punch-through",
  num_colors: null,
  min_sliver_mm: 1.5,
  drop_slivers: false,
  registration_marks: false,
  weeding_box: false,
  strip_bg: false,
};

export const ENVELOPE_PRESETS: EnvelopePreset[] = [
  { id: "cricut-12x12", label: 'Cricut 12x12"', kind: "mat", width_mm: 292, height_mm: 292 },
  { id: "cricut-12x24", label: 'Cricut 12x24"', kind: "mat", width_mm: 292, height_mm: 597 },
  { id: "cricut-joy", label: "Cricut Joy", kind: "mat", width_mm: 114, height_mm: 165 },
  { id: "laser-k40", label: "Laser K40", kind: "bed", width_mm: 300, height_mm: 200 },
  { id: "laser-400", label: "Laser 400x400", kind: "bed", width_mm: 400, height_mm: 400 },
  { id: "brother-4x4", label: 'Brother 4x4"', kind: "hoop", width_mm: 100, height_mm: 100 },
  { id: "brother-5x7", label: 'Brother 5x7"', kind: "hoop", width_mm: 130, height_mm: 180 },
  { id: "brother-6x10", label: 'Brother 6x10"', kind: "hoop", width_mm: 160, height_mm: 260 },
];

export const MACHINE_PRESETS: MachinePreset[] = [
  {
    id: "cricut-vinyl",
    label: "Cricut Vinyl",
    subtitle: "Adhesive vinyl decals & signage",
    badge: "PUNCH",
    tracer: "auto",
    envelopeId: "cricut-12x12",
    defaultView: "split",
    primaryExport: "svg",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 100,
      mode: "punch-through",
      num_colors: 4,
      min_sliver_mm: 1.5,
      drop_slivers: false,
      registration_marks: true,
      weeding_box: true,
      strip_bg: true,
    },
  },
  {
    id: "silhouette-htv",
    label: "Silhouette HTV",
    subtitle: "Mirrored heat-transfer apparel vinyl",
    badge: "HTV",
    tracer: "auto",
    envelopeId: "cricut-12x12",
    defaultView: "split",
    primaryExport: "svg",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 180,
      mode: "punch-through",
      num_colors: 3,
      min_sliver_mm: 2.0,
      drop_slivers: false,
      registration_marks: true,
      weeding_box: true,
      strip_bg: true,
      palette: "siser-htv",
      mirror_x: true,
    },
  },
  {
    id: "sticker-diecut",
    label: "Sticker Die-Cut",
    subtitle: "White outer contour offset",
    badge: "OFFSET",
    tracer: "auto",
    envelopeId: "cricut-12x12",
    defaultView: "split",
    primaryExport: "svg",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 85,
      mode: "punch-through",
      num_colors: null,
      min_sliver_mm: 1.2,
      drop_slivers: false,
      registration_marks: true,
      weeding_box: false,
      strip_bg: true,
      offset_mm: 3.0,
    },
  },
  {
    id: "lightburn-laser",
    label: "LightBurn Laser",
    subtitle: "Wood, acrylic & DXF R2010 layers",
    badge: "DXF",
    tracer: "auto",
    envelopeId: "laser-400",
    defaultView: "split",
    primaryExport: "dxf",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 120,
      mode: "layered",
      num_colors: 5,
      min_sliver_mm: 0.8,
      drop_slivers: false,
      registration_marks: false,
      weeding_box: false,
      strip_bg: false,
      palette: "laser-basic",
      score_strokes: true,
      kerf_mm: 0.1,
    },
  },
  {
    id: "laser-centerline",
    label: "Laser Centerline",
    subtitle: "Single-pass skeletonized strokes",
    badge: "SCORE",
    tracer: "centerline",
    envelopeId: "laser-400",
    defaultView: "cut",
    primaryExport: "dxf",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 120,
      mode: "layered",
      num_colors: null,
      min_sliver_mm: 0.5,
      drop_slivers: false,
      registration_marks: false,
      weeding_box: false,
      strip_bg: false,
      palette: "laser-basic",
      score_strokes: true,
    },
  },
  {
    id: "brother-embroidery",
    label: "Machine Embroidery",
    subtitle: "Auto-satin + PES/DST/JEF/VP3/EXP/XXX",
    badge: "EMB",
    tracer: "auto",
    envelopeId: "brother-4x4",
    defaultView: "stitch",
    primaryExport: "pes",
    options: {
      ...BASE_CUT_DEFAULTS,
      width_mm: 95,
      mode: "punch-through",
      num_colors: 6,
      min_sliver_mm: 1.5,
      drop_slivers: false,
      registration_marks: false,
      weeding_box: false,
      strip_bg: true,
      palette: "dmc",
    },
  },
];

export const PALETTE_OPTIONS = [
  { value: "", label: "None" },
  { value: "oracal-651", label: "Oracal 651" },
  { value: "siser-htv", label: "Siser HTV" },
  { value: "laser-basic", label: "Laser Basic" },
  { value: "dmc", label: "DMC Thread" },
  { value: "madeira", label: "Madeira Thread" },
];

export const THREAD_PALETTE_OPTIONS = [
  { value: "none", label: "Match layer colors" },
  { value: "dmc", label: "DMC Thread" },
  { value: "madeira", label: "Madeira Thread" },
];

export const TRACER_OPTIONS = [
  { value: "auto", label: "Auto" },
  { value: "classic", label: "Classic CPU" },
  { value: "centerline", label: "Centerline" },
  { value: "neural", label: "Neural 4090" },
];

export const SAMPLE_DEMO_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">
  <defs>
    <clipPath id="badgeClip">
      <circle cx="100" cy="100" r="92" />
    </clipPath>
    <linearGradient id="badgeGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1d4ed8" />
      <stop offset="100%" stop-color="#0f766e" />
    </linearGradient>
    <linearGradient id="badgeGrad" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#0284c7" />
      <stop offset="100%" stop-color="#1e3a8a" />
    </linearGradient>
  </defs>
  <g clip-path="url(#badgeClip)">
    <circle cx="100" cy="100" r="82" fill="url(#badgeGrad)" />
    <circle cx="100" cy="100" r="68" fill="none" stroke="#f59e0b" stroke-width="6" />
    <polygon points="100,28 118,74 168,78 130,110 142,158 100,132 58,158 70,110 32,78 82,74" fill="#dc2626" />
    <circle cx="100" cy="100" r="22" fill="#f8fafc" />
    <rect x="172" y="102" width="2.2" height="2.2" fill="#16a34a" />
  </g>
</svg>`;
