import type {
  CutOptions,
  DemoEntry,
  EmbroideryOptions,
  EmbroideryPreview,
  HealthResponse,
  PaletteCatalogEntry,
  PrepResponse,
  TracerMode,
} from "./types";

export class ApiError extends Error {
  status: number;
  installCommand?: string;

  constructor(message: string, status: number, installCommand?: string) {
    super(message);
    this.status = status;
    this.installCommand = installCommand;
  }
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch("/api/health");
  if (!res.ok) {
    throw new ApiError("Health check failed", res.status);
  }
  return res.json() as Promise<HealthResponse>;
}

export async function fetchDemos(): Promise<DemoEntry[]> {
  const res = await fetch("/api/demos");
  if (!res.ok) {
    return [];
  }
  return res.json() as Promise<DemoEntry[]>;
}

export async function fetchPalettes(): Promise<Record<string, PaletteCatalogEntry>> {
  const res = await fetch("/api/palettes");
  if (!res.ok) {
    return {};
  }
  const body = (await res.json()) as {
    palettes?: Record<string, PaletteCatalogEntry>;
  };
  return body.palettes ?? {};
}

export async function runDemo(
  demoId: string,
  options?: Partial<CutOptions> & { tracer?: TracerMode },
  signal?: AbortSignal
): Promise<PrepResponse> {
  const res = await fetch(`/api/demos/${encodeURIComponent(demoId)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(options ?? {}),
    signal,
  });
  if (!res.ok) {
    const body = await safeJson(res);
    throw new ApiError(
      body?.detail ?? `Demo failed (HTTP ${res.status})`,
      res.status,
      body?.install_command
    );
  }
  return res.json() as Promise<PrepResponse>;
}

export async function generateEmbroidery(
  jobId: string,
  opts?: Partial<EmbroideryOptions>,
  signal?: AbortSignal
): Promise<EmbroideryPreview> {
  const payload: Record<string, unknown> = { job_id: jobId, ...(opts ?? {}) };
  if (payload.fabric_preset === "") {
    payload.fabric_preset = null;
  }
  const res = await fetch("/api/embroidery", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok) {
    const body = await safeJson(res);
    throw new ApiError(
      body?.detail ?? `Embroidery generation failed (HTTP ${res.status})`,
      res.status
    );
  }
  return res.json() as Promise<EmbroideryPreview>;
}

function appendOptions(form: FormData, options: CutOptions): void {
  form.set("width_mm", String(options.width_mm));
  form.set("mode", options.mode);
  if (options.num_colors !== null && Number.isFinite(options.num_colors)) {
    form.set("num_colors", String(options.num_colors));
  }
  form.set("min_sliver_mm", String(options.min_sliver_mm));
  form.set("drop_slivers", String(options.drop_slivers));
  if (options.drop_sliver_ids.length > 0) {
    form.set("drop_sliver_ids", JSON.stringify(options.drop_sliver_ids));
  }
  form.set("registration_marks", String(options.registration_marks));
  form.set("weeding_box", String(options.weeding_box));
  form.set("strip_bg", String(options.strip_bg));
  if (options.palette) {
    form.set("palette", options.palette);
  }
  form.set("fit_curves", String(options.fit_curves));
  form.set("score_strokes", String(options.score_strokes));
  form.set("gradient_bands", String(options.gradient_bands));
  form.set("outline_text", String(options.outline_text));
  form.set("offset_mm", String(options.offset_mm));
  form.set("kerf_mm", String(options.kerf_mm));
  // v0.3 transforms, layer edits & tiling
  form.set("mirror_x", String(options.mirror_x));
  form.set("rotate_deg", String(options.rotate_deg));
  if (options.exclude_layer_ids.length > 0) {
    form.set("exclude_layer_ids", JSON.stringify(options.exclude_layer_ids));
  }
  if (options.merge_layer_groups.length > 0) {
    form.set("merge_layer_groups", JSON.stringify(options.merge_layer_groups));
  }
  if (Object.keys(options.layer_color_overrides).length > 0) {
    form.set(
      "layer_color_overrides",
      JSON.stringify(options.layer_color_overrides)
    );
  }
  if (options.layer_order.length > 0) {
    form.set("layer_order", JSON.stringify(options.layer_order));
  }
  form.set("add_backing_layer", String(options.add_backing_layer));
  form.set("backing_offset_mm", String(options.backing_offset_mm));
  form.set("backing_color_hex", options.backing_color_hex);
  form.set("copies", String(options.copies));
  form.set("copy_gap_mm", String(options.copy_gap_mm));
  if (options.sheet_width_mm !== null && Number.isFinite(options.sheet_width_mm)) {
    form.set("sheet_width_mm", String(options.sheet_width_mm));
  }
}

export async function prepSvgFile(
  file: File,
  options: CutOptions,
  referenceImage?: File | null,
  signal?: AbortSignal
): Promise<PrepResponse> {
  const form = new FormData();
  form.set("file", file);
  if (referenceImage) {
    form.set("reference_image", referenceImage);
  }
  appendOptions(form, options);

  const res = await fetch("/api/prep-svg", { method: "POST", body: form, signal });
  if (!res.ok) {
    const body = await safeJson(res);
    throw new ApiError(
      body?.detail ?? `SVG prep failed (HTTP ${res.status})`,
      res.status,
      body?.install_command
    );
  }
  return res.json() as Promise<PrepResponse>;
}

export async function prepSvgText(
  svgText: string,
  options: CutOptions,
  filename?: string,
  referenceImage?: File | null,
  signal?: AbortSignal
): Promise<PrepResponse> {
  if (referenceImage) {
    const svgFile = new File([svgText], filename || "input.svg", {
      type: "image/svg+xml",
    });
    return prepSvgFile(svgFile, options, referenceImage, signal);
  }

  const res = await fetch("/api/prep-svg", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ svg_text: svgText, filename, ...options }),
    signal,
  });
  if (!res.ok) {
    const body = await safeJson(res);
    throw new ApiError(
      body?.detail ?? `SVG prep failed (HTTP ${res.status})`,
      res.status,
      body?.install_command
    );
  }
  return res.json() as Promise<PrepResponse>;
}

export async function convertRasterFile(
  file: File,
  options: CutOptions,
  candidates = 1,
  tracer: TracerMode = "auto",
  onProgress?: (stage: string, message: string) => void,
  signal?: AbortSignal
): Promise<PrepResponse> {
  const form = new FormData();
  form.set("file", file);
  form.set("candidates", String(candidates));
  form.set("tracer", tracer);
  appendOptions(form, options);
  if (onProgress) {
    form.set("stream", "true");
  }

  const res = await fetch("/api/convert", {
    method: "POST",
    body: form,
    headers: onProgress ? { Accept: "text/event-stream" } : undefined,
    signal,
  });

  if (!res.ok) {
    const body = await safeJson(res);
    throw new ApiError(
      body?.detail ?? `Raster conversion failed (HTTP ${res.status})`,
      res.status,
      body?.install_command
    );
  }

  const contentType = (res.headers.get("content-type") ?? "").toLowerCase();
  if (onProgress && contentType.includes("text/event-stream") && res.body) {
    return parseSseResult(res.body, onProgress);
  }
  return res.json() as Promise<PrepResponse>;
}

async function parseSseResult(
  stream: ReadableStream<Uint8Array>,
  onProgress: (stage: string, message: string) => void
): Promise<PrepResponse> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalResult: PrepResponse | null = null;

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() ?? "";

    for (const chunk of chunks) {
      let eventName = "message";
      let dataStr = "";
      for (const line of chunk.split("\n")) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataStr += line.slice(5).trim();
        }
      }
      if (!dataStr) continue;
      const payload = JSON.parse(dataStr) as Record<string, unknown>;
      if (eventName === "progress") {
        onProgress(
          String(payload.stage ?? "working"),
          String(payload.message ?? "Processing")
        );
      } else if (eventName === "result") {
        finalResult = payload as unknown as PrepResponse;
      } else if (eventName === "error") {
        throw new ApiError(
          String(payload.detail ?? "Conversion stream failed."),
          Number(payload.status ?? 500)
        );
      }
    }
  }

  if (!finalResult) {
    throw new ApiError("Conversion stream ended without a result.", 500);
  }
  return finalResult;
}

async function safeJson(
  res: Response
): Promise<{ detail?: string; install_command?: string } | null> {
  try {
    return (await res.json()) as { detail?: string; install_command?: string };
  } catch {
    return null;
  }
}
