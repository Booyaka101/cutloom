interface MillimeterRulerProps {
  axis: "x" | "y";
  unit: "mm" | "in";
  dimmed?: boolean;
  lengthPx: number;
  sheetMm: number;
  sheetPx: number;
  zoom: number;
  panPx: number;
}

const MM_PER_IN = 25.4;

function chooseStep(pxPerUnit: number, unit: "mm" | "in"): { major: number; minor: number } {
  const candidates =
    unit === "in"
      ? [0.25, 0.5, 1, 2, 5, 10, 20]
      : [1, 2, 5, 10, 20, 25, 50, 100, 200, 500];
  for (const major of candidates) {
    if (major * pxPerUnit >= 48) {
      const minor =
        unit === "in"
          ? major >= 1
            ? major / 4
            : major / 2
          : major >= 20
          ? major / 4
          : major >= 10
          ? 2
          : major / 2;
      return { major, minor };
    }
  }
  return unit === "in" ? { major: 20, minor: 5 } : { major: 500, minor: 100 };
}

function fmtLabel(val: number, unit: "mm" | "in"): string {
  const rounded = Math.round(val * 100) / 100;
  if (unit === "in") {
    return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(2).replace(/0$/, "");
  }
  return String(Math.round(rounded * 10) / 10);
}

export function MillimeterRuler({
  axis,
  unit,
  dimmed = false,
  lengthPx,
  sheetMm,
  sheetPx,
  zoom,
  panPx,
}: MillimeterRulerProps) {
  const size = Math.max(lengthPx, 1);

  if (dimmed) {
    return (
      <div
        className={axis === "x" ? "ruler-x ruler-dimmed" : "ruler-y ruler-dimmed"}
        aria-hidden="true"
      />
    );
  }

  const effectiveSheetPx = Math.max(sheetPx * zoom, 1);
  const sheetUnits = unit === "in" ? sheetMm / MM_PER_IN : sheetMm;
  const pxPerUnit = sheetUnits > 0 ? effectiveSheetPx / sheetUnits : 4 * zoom;
  const originPx = (size - effectiveSheetPx) / 2 + panPx;

  const { major, minor } = chooseStep(pxPerUnit, unit);
  const startU = Math.floor(-originPx / pxPerUnit / minor) * minor - minor;
  const endU = Math.ceil((size - originPx) / pxPerUnit / minor) * minor + minor;

  const ticks: { pos: number; val: number; isMajor: boolean }[] = [];
  const maxTicks = 400;
  for (let u = startU; u <= endU + minor * 0.01 && ticks.length < maxTicks; u += minor) {
    const pos = originPx + u * pxPerUnit;
    if (pos < -10 || pos > size + 10) continue;
    const rem = Math.abs(u / major - Math.round(u / major));
    ticks.push({ pos, val: u, isMajor: rem < 1e-4 });
  }

  if (axis === "x") {
    return (
      <div className="ruler-x" aria-hidden="true">
        <svg className="ruler-svg" viewBox={`0 0 ${size} 22`} preserveAspectRatio="none">
          {ticks.map((t, idx) => (
            <g key={`${idx}-${t.pos.toFixed(1)}`}>
              <line
                x1={t.pos}
                x2={t.pos}
                y1={t.isMajor ? 6 : 15}
                y2={22}
                stroke={t.isMajor ? "var(--ink-2)" : "var(--border-strong)"}
                strokeWidth="1"
              />
              {t.isMajor && (
                <text
                  x={t.pos + 3}
                  y={12}
                  fill="var(--ink-3)"
                  fontSize="9"
                  fontFamily="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
                >
                  {fmtLabel(t.val, unit)}
                </text>
              )}
            </g>
          ))}
        </svg>
      </div>
    );
  }

  return (
    <div className="ruler-y" aria-hidden="true">
      <svg className="ruler-svg" viewBox={`0 0 22 ${size}`} preserveAspectRatio="none">
        {ticks.map((t, idx) => (
          <g key={`${idx}-${t.pos.toFixed(1)}`}>
            <line
              x1={t.isMajor ? 6 : 15}
              x2={22}
              y1={t.pos}
              y2={t.pos}
              stroke={t.isMajor ? "var(--ink-2)" : "var(--border-strong)"}
              strokeWidth="1"
            />
            {t.isMajor && (
              <text
                x={11}
                y={t.pos - 3}
                fill="var(--ink-3)"
                fontSize="9"
                fontFamily="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
                transform={`rotate(-90 11 ${t.pos - 3})`}
                textAnchor="end"
              >
                {fmtLabel(t.val, unit)}
              </text>
            )}
          </g>
        ))}
      </svg>
    </div>
  );
}
