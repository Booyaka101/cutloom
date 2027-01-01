export type CutMode = "punch-through" | "layered";

export type TracerMode = "auto" | "classic" | "centerline" | "neural";

export type UnitMode = "mm" | "in";

export type CanvasView = "original" | "cut" | "split" | "diff" | "layers" | "stitch";

export type InspectorTab = "layers" | "setup" | "embroidery" | "issues";

export type ThreadPaletteMode = "none" | "dmc" | "madeira";

export type ScoreStitchType = "run" | "bean";

export type StitchMode = "auto" | "tatami" | "satin";

export type LayerStitchMode = "auto" | "tatami" | "satin" | "run" | "bean";

export type FabricPresetId =
  | ""
  | "light_cotton"
  | "patch_twill"
  | "stretchy_knit"
  | "cap";

export type EmbroideryFormat = "pes" | "dst" | "jef" | "vp3" | "exp" | "xxx";

export interface CutOptions {
  width_mm: number;
  mode: CutMode;
  num_colors: number | null;
  min_sliver_mm: number;
  drop_slivers: boolean;
  drop_sliver_ids: string[];
  registration_marks: boolean;
  weeding_box: boolean;
  strip_bg: boolean;
  palette: string | null;
  fit_curves: boolean;
  score_strokes: boolean;
  gradient_bands: number;
  outline_text: boolean;
  offset_mm: number;
  kerf_mm: number;
  // v0.3 transforms & layer edits
  mirror_x: boolean;
  rotate_deg: 0 | 90 | 180 | 270;
  exclude_layer_ids: string[];
  merge_layer_groups: string[][];
  layer_color_overrides: Record<string, string>;
  layer_order: string[];
  add_backing_layer: boolean;
  backing_offset_mm: number;
  backing_color_hex: string;
  // Step-and-repeat sheet tiling
  copies: number;
  copy_gap_mm: number;
  sheet_width_mm: number | null;
}

export interface EmbroideryOptions {
  fabric_preset: FabricPresetId;
  palette: ThreadPaletteMode;
  stitch_mode: StitchMode;
  layer_stitch_modes: Record<string, LayerStitchMode>;
  satin_max_width_mm: number;
  satin_split_mm: number;
  row_spacing_mm: number;
  stitch_length_mm: number;
  fill_angle_deg: number;
  trim_jump_mm: number;
  include_perimeter: boolean;
  underlay: boolean;
  pull_comp_mm: number;
  lock_stitches: boolean;
  score_stitch_type: ScoreStitchType;
}

export interface EnvelopePreset {
  id: string;
  label: string;
  kind: "mat" | "bed" | "hoop";
  width_mm: number;
  height_mm: number;
}

export interface PaletteSwatch {
  code: string;
  name: string;
  hex: string;
}

export interface PaletteCatalogEntry {
  label?: string;
  name?: string;
  swatches: PaletteSwatch[];
}

export interface SliverWarning {
  id: string;
  layer_id: string;
  polygon_index: number;
  area_mm2: number;
  min_dim_mm: number;
  bbox_mm: [number, number, number, number];
  center_mm?: [number, number];
}

export interface ExplodedLayer {
  id: string;
  name: string;
  color_hex: string;
  swatch_name?: string | null;
  area_mm2: number;
  node_count: number;
  raw_node_count?: number;
  exported_node_count?: number;
  polygon_count: number;
  sliver_count: number;
  bbox_mm?: [number, number, number, number] | null;
  is_backing?: boolean;
  slivers: SliverWarning[];
  svg: string;
}

export interface DiffPayload {
  ssim: number;
  mse: number;
  heatmap_data_url: string;
  rendered_data_url: string;
}

export interface SanitizeSummary {
  duplicate_ids_fixed?: number;
  clip_paths_removed?: number;
  clip_paths_applied?: number;
  strokes_expanded?: number;
  primitives_converted?: number;
  text_elements_outlined?: number;
  filters_removed?: number;
  patterns_flattened?: number;
  embedded_images_found?: number;
  xml_repaired?: boolean;
  alpha_bg_dropped?: boolean;
  warnings?: string[];
}

export interface EmbroideryStats {
  stitch_count?: number;
  total_stitches?: number;
  underlay_stitches?: number;
  satin_stitches?: number;
  color_blocks: number;
  trim_count?: number;
  trims?: number;
  jump_count?: number;
  travel_distance_mm?: number;
  max_step_mm: number;
  width_mm: number;
  height_mm: number;
  estimated_minutes?: number;
  est_minutes?: number;
}

export type StitchPoint =
  | [number, number, string]
  | [number, number, string, string];

export interface StitchBlock {
  layer_id: string;
  color_hex: string;
  thread_code?: string;
  thread_name?: string;
  stitch_count: number;
  stitch_mode?: string;
  points: StitchPoint[];
}

export interface EmbroideryPreview {
  job_id?: string;
  stats: EmbroideryStats;
  blocks: StitchBlock[];
  downloads: {
    pes: string;
    dst: string;
    jef?: string;
    vp3?: string;
    exp?: string;
    xxx?: string;
    zip: string;
  };
}

export interface PrepResponse {
  job_id: string;
  download_stem?: string;
  sanitized_svg: string;
  cricut_svg: string;
  sanitize_report: SanitizeSummary;
  report: Record<string, unknown>;
  validation?: Record<string, unknown> | null;
  layers: ExplodedLayer[];
  width_mm: number;
  height_mm: number;
  mode: CutMode;
  overlap_area_mm2: number;
  node_count: number;
  raw_node_count?: number;
  exported_node_count?: number;
  score_path_count?: number;
  palette?: string | null;
  palette_matches?: Record<string, unknown> | unknown[] | null;
  sliver_count: number;
  slivers: SliverWarning[];
  text_elements_skipped?: number;
  text_elements_outlined?: number;
  clip_paths_applied?: number;
  filters_removed?: number;
  patterns_flattened?: number;
  embedded_images_found?: number;
  warnings?: string[];
  registration_marks: boolean;
  weeding_box: boolean;
  offset_mm?: number;
  kerf_mm?: number;
  mirror_x?: boolean;
  rotate_deg?: number;
  backing_layer_id?: string | null;
  copies?: number;
  sheet_cols?: number;
  sheet_rows?: number;
  sheet_width_mm?: number | null;
  sheet_height_mm?: number | null;
  downloads: {
    svg: string;
    dxf: string;
    report: string;
    zip: string;
    pes?: string;
    dst?: string;
    jef?: string;
    vp3?: string;
    exp?: string;
    xxx?: string;
  };
  diff: DiffPayload | null;
  diff_error?: string | null;
  tracer?: string | null;
  tracer_note?: string | null;
  source_data_url?: string | null;
  source_kind?: "svg" | "raster" | null;
  source_filename?: string | null;
  generation?: {
    attempts: number;
    best_ssim: number;
    temperatures_tried: number[];
    loop_aborted: boolean;
  };
}

export interface HealthResponse {
  status: string;
  cuda_available: boolean;
  classic_tracer?: boolean;
  centerline_tracer?: boolean;
  embroidery?: boolean;
}

export interface DemoEntry {
  id: string;
  title: string;
  filename: string;
  kind: "svg" | "raster";
  description: string;
  thumbnail_data_url?: string | null;
  default_options?: Partial<CutOptions> & { tracer?: TracerMode };
}

export interface MachinePreset {
  id: string;
  label: string;
  subtitle: string;
  badge: string;
  tracer?: TracerMode;
  envelopeId?: string;
  defaultView?: CanvasView;
  primaryExport?: "svg" | "dxf" | "pes" | "zip";
  options: CutOptions;
}
