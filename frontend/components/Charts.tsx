"use client";

import { useState } from "react";

// Minimal, dependency-free charts. Colors come from the .viz-root CSS variables; every chart
// has a hover tooltip and a table alternative.

export type Series = { key: string; label: string; color: string };

export function DailyBars({
  rows,
  series,
  format = (n) => String(n),
  height = 160,
}: {
  rows: Record<string, number | string>[];
  series: Series[];
  format?: (n: number) => string;
  height?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const width = 720;
  const pad = { l: 52, r: 8, t: 8, b: 22 };
  const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => Number(r[s.key]) || 0)));
  const nice = niceMax(max);
  const plotW = width - pad.l - pad.r;
  const plotH = height - pad.t - pad.b;
  const slot = plotW / Math.max(1, rows.length);
  const gap = 2;
  const barW = Math.max(1, (slot - 4) / series.length - gap);
  const y = (v: number) => pad.t + plotH - (v / nice) * plotH;
  const ticks = [0, nice / 2, nice];
  const labelEvery = Math.ceil(rows.length / 8);

  return (
    <div style={{ position: "relative" }}>
      {series.length > 1 && (
        <div className="legend">
          {series.map((s) => (
            <span key={s.key}><i style={{ background: s.color }} />{s.label}</span>
          ))}
        </div>
      )}
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" role="img" aria-label={series.map((s) => s.label).join(" and ") + " per day"}
        onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={width - pad.r} y1={y(t)} y2={y(t)} stroke="var(--grid)" strokeWidth={1} />
            <text x={pad.l - 6} y={y(t) + 4} fontSize={10} textAnchor="end" fill="var(--muted)">{format(t)}</text>
          </g>
        ))}
        {rows.map((r, i) => {
          const x0 = pad.l + i * slot + 2;
          return (
            <g key={String(r.day)} onMouseEnter={() => setHover(i)}>
              <rect x={x0 - 2} y={pad.t} width={slot} height={plotH} fill={hover === i ? "#f3f4f6" : "transparent"} />
              {series.map((s, j) => {
                const v = Number(r[s.key]) || 0;
                const h = Math.max(0, y(0) - y(v));
                return v > 0 ? (
                  <path key={s.key} d={roundedTop(x0 + j * (barW + gap), y(v), barW, h, Math.min(3, barW / 2))} fill={s.color} />
                ) : null;
              })}
              {i % labelEvery === 0 && (
                <text x={x0 + slot / 2 - 2} y={height - 6} fontSize={10} textAnchor="middle" fill="var(--muted)">
                  {String(r.day).slice(5)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      {hover !== null && rows[hover] && (
        <div className="chart-tip" style={{ left: `${((pad.l + (hover + 0.5) * slot) / width) * 100}%`, top: 24 }}>
          {String(rows[hover].day)} · {series.map((s) => `${s.label} ${format(Number(rows[hover][s.key]) || 0)}`).join(" · ")}
        </div>
      )}
      <details className="note">
        <summary>Show as table</summary>
        <table>
          <thead><tr><th>Day (UTC)</th>{series.map((s) => <th key={s.key}>{s.label}</th>)}</tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={String(r.day)}><td>{String(r.day)}</td>{series.map((s) => <td key={s.key}>{format(Number(r[s.key]) || 0)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}

export function HBars({ items, empty = "No data in this period." }: { items: { key: string; count: number; href?: string }[]; empty?: string }) {
  if (items.length === 0) return <p className="muted">{empty}</p>;
  const max = Math.max(...items.map((i) => i.count));
  return (
    <div>
      {items.map((i) => (
        <div className="hbar" key={i.key} title={`${i.key}: ${i.count}`}>
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {i.href ? <a href={i.href}>{i.key}</a> : i.key}
          </span>
          <span className="track"><span className="fill" style={{ display: "block", width: `${(i.count / max) * 100}%` }} /></span>
          <span className="n">{i.count}</span>
        </div>
      ))}
    </div>
  );
}

function niceMax(v: number) {
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

// A bar with 3px rounded top corners, square at the baseline.
function roundedTop(x: number, y: number, w: number, h: number, r: number) {
  if (h <= r) return `M${x},${y + h}V${y}H${x + w}V${y + h}Z`;
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}
