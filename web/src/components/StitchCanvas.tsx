import { useEffect, useMemo, useRef, useState } from "react";
import type { EmbroideryPreview } from "../types";

type StitchPoint =
  | readonly [number, number, string]
  | readonly [number, number, string, string?];

interface StitchCanvasProps {
  preview: EmbroideryPreview;
  widthPx: number;
  heightPx: number;
  darkMat: boolean;
  showJumps: boolean;
  showUnderlay?: boolean;
  selectedLayerId: string | null;
  soloLayerId: string | null;
  hiddenLayerIds: Set<string>;
}

const SPEED_OPTIONS = [1, 4, 16] as const;
const BASE_CMDS_PER_SEC = 120;

export function StitchCanvas({
  preview,
  widthPx,
  heightPx,
  darkMat,
  showJumps,
  showUnderlay = true,
  selectedLayerId,
  soloLayerId,
  hiddenLayerIds,
}: StitchCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const rafRef = useRef<number | null>(null);
  const lastTsRef = useRef<number | null>(null);
  const floatStepRef = useRef<number>(0);

  // Filter visible blocks once per selection change.
  const visibleBlocks = useMemo(() => {
    return preview.blocks.filter((block) => {
      if (soloLayerId && block.layer_id !== soloLayerId) return false;
      if (!soloLayerId && hiddenLayerIds.has(block.layer_id)) return false;
      return block.points && block.points.length > 0;
    });
  }, [preview.blocks, soloLayerId, hiddenLayerIds]);

  const totalCommands = useMemo(
    () => visibleBlocks.reduce((acc, b) => acc + b.points.length, 0),
    [visibleBlocks]
  );

  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<(typeof SPEED_OPTIONS)[number]>(4);
  const [stepLimit, setStepLimit] = useState(totalCommands);

  // Reset playback cursor to full preview when artwork or visible blocks change.
  useEffect(() => {
    setPlaying(false);
    setStepLimit(totalCommands);
    floatStepRef.current = totalCommands;
  }, [preview, totalCommands]);

  // Smooth rAF playback loop with capped per-frame step batches.
  useEffect(() => {
    if (!playing || totalCommands <= 0) {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      lastTsRef.current = null;
      return;
    }

    const tick = (ts: number) => {
      if (lastTsRef.current === null) {
        lastTsRef.current = ts;
      }
      const dtSec = Math.min((ts - lastTsRef.current) / 1000, 0.1);
      lastTsRef.current = ts;

      const delta = dtSec * BASE_CMDS_PER_SEC * speed;
      const nextFloat = Math.min(totalCommands, floatStepRef.current + delta);
      floatStepRef.current = nextFloat;
      const nextInt = Math.floor(nextFloat);
      setStepLimit(nextInt);

      if (nextInt >= totalCommands) {
        setPlaying(false);
        rafRef.current = null;
        lastTsRef.current = null;
        return;
      }
      rafRef.current = requestAnimationFrame(tick);
    };

    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      lastTsRef.current = null;
    };
  }, [playing, speed, totalCommands]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.max(window.devicePixelRatio || 1, 1);
    const w = Math.max(Math.round(widthPx), 1);
    const h = Math.max(Math.round(heightPx), 1);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // Subtle neutral fabric weave background (Obsidian dark / pure white light).
    ctx.fillStyle = darkMat ? "#161618" : "#fafafa";
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = darkMat ? "rgba(255,255,255,0.045)" : "rgba(15,15,20,0.04)";
    ctx.lineWidth = 1;
    const weaveStep = 6;
    ctx.beginPath();
    for (let x = 0; x <= w; x += weaveStep) {
      ctx.moveTo(x + 0.5, 0);
      ctx.lineTo(x + 0.5, h);
    }
    for (let y = 0; y <= h; y += weaveStep) {
      ctx.moveTo(0, y + 0.5);
      ctx.lineTo(w, y + 0.5);
    }
    ctx.stroke();

    const patW = Math.max(preview.stats.width_mm, 1e-3);
    const patH = Math.max(preview.stats.height_mm, 1e-3);
    const pad = 10;
    const scale = Math.min((w - pad * 2) / patW, (h - pad * 2) / patH);
    const offX = (w - patW * scale) / 2;
    const offY = (h - patH * scale) / 2;

    const toPx = (xmm: number, ymm: number): [number, number] => [
      offX + xmm * scale,
      offY + ymm * scale,
    ];

    let remaining = Math.max(0, Math.min(stepLimit, totalCommands));
    let needlePos: { x: number; y: number; color: string } | null = null;

    for (const block of visibleBlocks) {
      if (remaining <= 0) break;
      const pts = block.points as readonly StitchPoint[];
      const drawCount = Math.min(pts.length, remaining);
      remaining -= drawCount;
      if (drawCount <= 0) continue;

      const dimmed =
        !soloLayerId &&
        Boolean(selectedLayerId && block.layer_id !== selectedLayerId);

      ctx.save();
      ctx.globalAlpha = dimmed ? 0.18 : 0.94;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      // Draw dashed jump lines behind stitches.
      if (showJumps) {
        ctx.strokeStyle = darkMat
          ? "rgba(255, 255, 255, 0.35)"
          : "rgba(180, 83, 9, 0.45)";
        ctx.lineWidth = 0.85;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        for (let i = 1; i < drawCount; i++) {
          const kind = String(pts[i][2] || "stitch").toLowerCase();
          const role = String(pts[i][3] || "").toLowerCase();
          if (!showUnderlay && role === "underlay") continue;
          if (kind === "jump" || kind === "trim") {
            const [x0, y0] = toPx(pts[i - 1][0], pts[i - 1][1]);
            const [x1, y1] = toPx(pts[i][0], pts[i][1]);
            ctx.moveTo(x0, y0);
            ctx.lineTo(x1, y1);
          }
        }
        ctx.stroke();
        ctx.setLineDash([]);
      }

      const hex = (block.color_hex || "#111113").replace("#", "").trim();
      const isWhiteThread =
        hex.length === 6 &&
        (parseInt(hex.slice(0, 2), 16) * 0.299 +
          parseInt(hex.slice(2, 4), 16) * 0.587 +
          parseInt(hex.slice(4, 6), 16) * 0.114) /
          255 >
          0.9;
      const baseWidth = Math.max(0.9, Math.min(2.2, scale * 0.36));

      const traceStitchPath = (mode: "underlay" | "satin" | "cover") => {
        ctx.beginPath();
        let penDown = false;
        for (let i = 0; i < drawCount; i++) {
          const [xmm, ymm, rawKind, rawRole] = pts[i];
          const kind = String(rawKind || "stitch").toLowerCase();
          const role = String(rawRole || "fill").toLowerCase();
          const isUnderlay = role === "underlay";
          const isSatin = role === "satin";
          if (mode === "underlay" && !isUnderlay) {
            penDown = false;
            continue;
          }
          if (mode === "satin" && !isSatin) {
            penDown = false;
            continue;
          }
          if (mode === "cover" && (isUnderlay || isSatin)) {
            penDown = false;
            continue;
          }
          if (!showUnderlay && isUnderlay) {
            penDown = false;
            continue;
          }
          const [px, py] = toPx(xmm, ymm);
          if (i === 0 || kind === "jump" || kind === "trim" || kind === "color_change") {
            ctx.moveTo(px, py);
            penDown = false;
          } else {
            if (!penDown) {
              const [ppx, ppy] = toPx(pts[i - 1][0], pts[i - 1][1]);
              ctx.moveTo(ppx, ppy);
            }
            ctx.lineTo(px, py);
            penDown = true;
          }
        }
      };

      // Draw underlay slightly thinner and softer beneath top cover stitches.
      if (showUnderlay) {
        ctx.save();
        ctx.globalAlpha = dimmed ? 0.1 : 0.42;
        ctx.strokeStyle =
          !darkMat && isWhiteThread ? "#8b8b95" : block.color_hex || "#111113";
        ctx.lineWidth = Math.max(0.7, baseWidth * 0.72);
        traceStitchPath("underlay");
        ctx.stroke();
        ctx.restore();
      }

      if (!darkMat && isWhiteThread) {
        ctx.strokeStyle = "#8b8b95";
        ctx.lineWidth = baseWidth + 1.0;
        traceStitchPath("cover");
        ctx.stroke();
        ctx.lineWidth = baseWidth * 1.2 + 1.0;
        traceStitchPath("satin");
        ctx.stroke();
      }

      ctx.strokeStyle = block.color_hex || "#111113";
      ctx.lineWidth = baseWidth;
      traceStitchPath("cover");
      ctx.stroke();

      // Satin columns render slightly fuller to reflect dense parallel sheen.
      ctx.lineWidth = baseWidth * 1.2;
      traceStitchPath("satin");
      ctx.stroke();
      ctx.restore();

      const last = pts[drawCount - 1];
      const [nx, ny] = toPx(last[0], last[1]);
      needlePos = { x: nx, y: ny, color: block.color_hex || "#d94e2a" };
    }

    // Active needle crosshair while scrubbing or playing back.
    if (needlePos && stepLimit > 0 && stepLimit < totalCommands) {
      ctx.save();
      ctx.strokeStyle = "#dc2626";
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.arc(needlePos.x, needlePos.y, 6, 0, Math.PI * 2);
      ctx.moveTo(needlePos.x - 10, needlePos.y);
      ctx.lineTo(needlePos.x - 4, needlePos.y);
      ctx.moveTo(needlePos.x + 4, needlePos.y);
      ctx.lineTo(needlePos.x + 10, needlePos.y);
      ctx.moveTo(needlePos.x, needlePos.y - 10);
      ctx.lineTo(needlePos.x, needlePos.y - 4);
      ctx.moveTo(needlePos.x, needlePos.y + 4);
      ctx.lineTo(needlePos.x, needlePos.y + 10);
      ctx.stroke();

      ctx.fillStyle = needlePos.color;
      ctx.beginPath();
      ctx.arc(needlePos.x, needlePos.y, 2.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }, [
    preview,
    visibleBlocks,
    totalCommands,
    stepLimit,
    widthPx,
    heightPx,
    darkMat,
    showJumps,
    showUnderlay,
    selectedLayerId,
    soloLayerId,
    hiddenLayerIds,
  ]);

  const handleTogglePlay = () => {
    if (totalCommands <= 0) return;
    if (playing) {
      setPlaying(false);
      return;
    }
    if (stepLimit >= totalCommands) {
      floatStepRef.current = 0;
      setStepLimit(0);
    } else {
      floatStepRef.current = stepLimit;
    }
    setPlaying(true);
  };

  const handleScrub = (val: number) => {
    setPlaying(false);
    floatStepRef.current = val;
    setStepLimit(val);
  };

  const handleReset = () => {
    setPlaying(false);
    floatStepRef.current = 0;
    setStepLimit(0);
  };

  return (
    <div className="stitch-canvas-wrap">
      <canvas
        ref={canvasRef}
        className="stitch-canvas"
        aria-label="Embroidery stitch simulation"
      />
      {totalCommands > 0 && (
        <div
          className="stitch-player"
          role="group"
          aria-label="Sew-out playback controls"
          onPointerDown={(e) => e.stopPropagation()}
        >
          <button
            type="button"
            className={`stitch-player-btn ${playing ? "active" : ""}`}
            onClick={handleTogglePlay}
            title={playing ? "Pause sew-out" : "Play sew-out"}
          >
            {playing ? "Pause" : "Play"}
          </button>
          <button
            type="button"
            className="stitch-player-btn"
            onClick={handleReset}
            title="Reset needle to start"
          >
            Reset
          </button>
          <input
            type="range"
            className="stitch-scrubber"
            aria-label="Stitch playback position"
            min={0}
            max={totalCommands}
            value={Math.min(stepLimit, totalCommands)}
            onChange={(e) => handleScrub(Number(e.target.value))}
          />
          <span className="stitch-step-readout">
            {Math.min(stepLimit, totalCommands).toLocaleString()} /{" "}
            {totalCommands.toLocaleString()}
          </span>
          <select
            className="stitch-speed-select"
            aria-label="Playback speed"
            value={speed}
            onChange={(e) =>
              setSpeed(Number(e.target.value) as (typeof SPEED_OPTIONS)[number])
            }
          >
            {SPEED_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {opt}x
              </option>
            ))}
          </select>
        </div>
      )}
    </div>
  );
}
