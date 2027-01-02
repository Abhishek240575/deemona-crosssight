"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { MappingFinding, MappingLinkRow, MappingTransformation } from "@/lib/api";

const W = 170, H = 46, GAP_X = 50, GAP_Y = 18, PAD = 16;
type Box = { t: MappingTransformation; x: number; y: number };

/** Left to right: a transformation is placed one column after the last thing that feeds it. Anything in a
 * loop has no such place and goes after the rest. */
function layout(ts: MappingTransformation[], pairs: { from: string; to: string }[]) {
  const column = new Map<string, number>();
  const open = new Map(ts.map((t) => [t.name, 0]));
  const next = new Map<string, string[]>(ts.map((t) => [t.name, []]));
  pairs.forEach((p) => { if (p.from !== p.to) { next.get(p.from)!.push(p.to); open.set(p.to, open.get(p.to)! + 1); } });
  const queue = ts.filter((t) => open.get(t.name) === 0).map((t) => t.name);
  queue.forEach((n) => column.set(n, 0));
  for (let i = 0; i < queue.length; i++) {
    for (const to of next.get(queue[i])!) {
      column.set(to, Math.max(column.get(to) ?? 0, column.get(queue[i])! + 1));
      open.set(to, open.get(to)! - 1);
      if (open.get(to) === 0) queue.push(to);
    }
  }
  const placed = new Set(queue);
  const last = Math.max(0, ...queue.map((n) => column.get(n)!));
  const columns: MappingTransformation[][] = [];
  ts.forEach((t) => { const c = placed.has(t.name) ? column.get(t.name)! : last + 1; (columns[c] ??= []).push(t); });
  const boxes = new Map<string, Box>();
  columns.forEach((list, c) => {
    // Near the middle of what feeds it, so fewer lines cross.
    const pull = (t: MappingTransformation) => {
      const ys = pairs.filter((p) => p.to === t.name && boxes.has(p.from)).map((p) => boxes.get(p.from)!.y);
      return ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : 0;
    };
    const order = list.map((t) => ({ t, y: pull(t) })).sort((a, b) => a.y - b.y);
    order.forEach(({ t }, r) => boxes.set(t.name, { t, x: PAD + c * (W + GAP_X), y: PAD + r * (H + GAP_Y) }));
  });
  const all = [...boxes.values()];
  return { boxes, width: Math.max(0, ...all.map((b) => b.x + W)) + PAD, height: Math.max(0, ...all.map((b) => b.y + H)) + PAD };
}

const cut = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

export function MappingGraph({ transformations, links, findings, selected, traced, onSelect }: {
  transformations: MappingTransformation[]; links: MappingLinkRow[]; findings: MappingFinding[];
  selected: string | null; traced: Set<string> | null; onSelect: (name: string) => void;
}) {
  const shown = useMemo(() => [...new Map(transformations.map((t) => [t.name, t])).values()], [transformations]);
  const pairs = useMemo(() => {
    const known = new Set(shown.map((t) => t.name));
    const count = new Map<string, { from: string; to: string; n: number }>();
    links.forEach((l) => {
      if (!known.has(l.from_transformation) || !known.has(l.to_transformation)) return;
      const k = JSON.stringify([l.from_transformation, l.to_transformation]);
      const p = count.get(k) ?? { from: l.from_transformation, to: l.to_transformation, n: 0 };
      p.n++; count.set(k, p);
    });
    return [...count.values()];
  }, [links, shown]);
  const { boxes, width, height } = useMemo(() => layout(shown, pairs), [shown, pairs]);
  const worst = useMemo(() => {
    const m = new Map<string, string>();
    findings.forEach((f) => { if (f.transformation && f.severity !== "info" && m.get(f.transformation) !== "error") m.set(f.transformation, f.severity); });
    return m;
  }, [findings]);

  const frame = useRef<SVGSVGElement>(null);
  const drag = useRef<{ x: number; y: number } | null>(null);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const fit = () => {
    const r = frame.current?.getBoundingClientRect();
    if (r && width && height) setView({ x: 0, y: 0, k: Math.max(0.15, Math.min(1, r.width / width, r.height / height)) });
  };
  useEffect(fit, [width, height]);
  const zoom = (by: number, at?: { x: number; y: number }) => setView((v) => {
    const k = Math.min(2.5, Math.max(0.15, v.k * by));
    const r = frame.current!.getBoundingClientRect();
    const c = at ?? { x: r.width / 2, y: r.height / 2 };
    return { k, x: c.x - ((c.x - v.x) * k) / v.k, y: c.y - ((c.y - v.y) * k) / v.k };
  });
  useEffect(() => {
    const el = frame.current!;
    // Only with Ctrl or Cmd, so the page still scrolls normally over the graph.
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, { x: e.clientX - r.left, y: e.clientY - r.top });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);

  return (
    <div>
      <div className="row" style={{ gap: 6, marginBottom: 6 }}>
        <button type="button" className="secondary" aria-label="Zoom in" onClick={() => zoom(1.25)}>+</button>
        <button type="button" className="secondary" aria-label="Zoom out" onClick={() => zoom(0.8)}>−</button>
        <button type="button" className="secondary" onClick={fit}>Fit</button>
        <span className="muted" style={{ fontSize: 12 }}>Drag to move. Ctrl or Cmd and scroll to zoom. Red outline: error. Amber: warning.</span>
      </div>
      <svg
        ref={frame} role="group" aria-label="Transformation graph"
        style={{ width: "100%", height: Math.min(560, Math.max(180, height)), border: "1px solid var(--border, #e5e7eb)", borderRadius: 6, background: "#fafafa", cursor: "grab", touchAction: "none", userSelect: "none" }}
        onPointerDown={(e) => { if (e.target === e.currentTarget) { drag.current = { x: e.clientX - view.x, y: e.clientY - view.y }; e.currentTarget.setPointerCapture(e.pointerId); } }}
        onPointerMove={(e) => { const d = drag.current; if (d) setView((v) => ({ ...v, x: e.clientX - d.x, y: e.clientY - d.y })); }}
        onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}
      >
        <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
          {pairs.map((p) => {
            const a = boxes.get(p.from)!, b = boxes.get(p.to)!;
            const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, bend = Math.max(30, Math.abs(x2 - x1) / 2);
            const on = !traced || (traced.has(p.from) && traced.has(p.to));
            return (
              <path key={`${p.from}>${p.to}`} d={`M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}`} fill="none" pointerEvents="none"
                stroke={traced && on ? "#1d4ed8" : "#94a3b8"} strokeWidth={traced && on ? 2.5 : 1.5} opacity={on ? 1 : 0.25}>
                <title>{`${p.from} to ${p.to}: ${p.n} links`}</title>
              </path>
            );
          })}
          {[...boxes.values()].map(({ t, x, y }) => {
            const bad = worst.get(t.name);
            return (
              <g key={t.name} transform={`translate(${x} ${y})`} role="button" tabIndex={0} aria-pressed={selected === t.name}
                aria-label={`${t.name}, ${t.native_type}${bad ? `, has ${bad}s` : ""}`} style={{ cursor: "pointer" }}
                onClick={() => onSelect(t.name)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(t.name); } }}>
                <rect width={W} height={H} rx={6} fill={selected === t.name ? "#dbeafe" : "#fff"}
                  stroke={bad === "error" ? "#dc2626" : bad ? "#d97706" : selected === t.name ? "#1d4ed8" : "#94a3b8"} strokeWidth={bad || selected === t.name ? 2 : 1} />
                <g opacity={traced && !traced.has(t.name) ? 0.35 : 1}>
                <text x={10} y={19} fontSize={12} fontWeight={600} fill="#0f172a">{cut(t.name, 22)}</text>
                <text x={10} y={35} fontSize={11} fill="#475569">{cut(t.native_type, 25)}</text>
                </g>
                <title>{`${t.name} (${t.native_type})`}</title>
              </g>
            );
          })}
        </g>
      </svg>
    </div>
  );
}
