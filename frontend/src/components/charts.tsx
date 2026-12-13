/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { metricValue, time } from '../format';

export interface Pt { t: string; v: number | null | undefined }

function niceStep(raw: number) {
  if (raw <= 0 || !isFinite(raw)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [w, setW] = useState(600);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver((e) => setW(Math.max(200, e[0].contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

/** Single-series time chart: 2px line, 10% area wash, hairline grid, crosshair + tooltip.
 *  Gaps in collection (server down, app stopped) break the line instead of bridging it. */
export interface ChartMarker { at: string; title: string; version?: string | null }

export function LineChart({ points, unit, height = 150, label, refValue, refLabel, markers }: {
  points: Pt[]; unit: string; height?: number; label?: string; refValue?: number | null; refLabel?: string; markers?: ChartMarker[];
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const data = useMemo(() => points.filter((p) => p.v !== null && p.v !== undefined && isFinite(p.v as number))
    .map((p) => ({ t: p.t, x: new Date(p.t).getTime(), v: p.v as number })), [points]);

  if (data.length < 2) return <div ref={ref} className="chart-empty" style={{ height }}>Collecting data…</div>;

  const pad = { l: 56, r: 14, t: 10, b: 24 };
  const iw = w - pad.l - pad.r, ih = height - pad.t - pad.b;
  const x0 = data[0].x, x1 = data[data.length - 1].x;
  const vals = data.map((d) => d.v).concat(refValue != null ? [refValue] : []);
  const vmin = Math.min(...vals), vmax = Math.max(...vals);
  const lo = vmin >= 0 ? 0 : -niceStep(-vmin / 3) * 3;
  const step = niceStep((vmax - lo) / 4 || 1);
  const hi = lo + step * Math.max(1, Math.ceil((vmax - lo) / step));
  const sx = (x: number) => pad.l + ((x - x0) / Math.max(x1 - x0, 1)) * iw;
  const sy = (v: number) => pad.t + ih - ((v - lo) / (hi - lo || 1)) * ih;

  const gaps = data.slice(1).map((d, i) => d.x - data[i].x).sort((a, b) => a - b);
  const median = gaps[Math.floor(gaps.length / 2)] || 60000;
  let line = '', area = '', segStart = 0;
  data.forEach((d, i) => {
    const broken = i > 0 && d.x - data[i - 1].x > median * 4;
    if (i === 0 || broken) {
      if (i > 0) area += `L${sx(data[i - 1].x)},${sy(lo)}L${sx(data[segStart].x)},${sy(lo)}Z`;
      line += `M${sx(d.x)},${sy(d.v)}`;
      area += `M${sx(d.x)},${sy(d.v)}`;
      segStart = i;
    } else {
      line += `L${sx(d.x)},${sy(d.v)}`;
      area += `L${sx(d.x)},${sy(d.v)}`;
    }
  });
  area += `L${sx(data[data.length - 1].x)},${sy(lo)}L${sx(data[segStart].x)},${sy(lo)}Z`;

  const yTicks: number[] = [];
  for (let v = lo; v <= hi + step / 2; v += step) yTicks.push(v);
  const span = x1 - x0;
  const fracs = w < 560 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1];
  const xTicks = fracs.map((f) => x0 + f * span);
  const withDate = span > 20 * 3600 * 1000;
  const dateOnly = span > 3 * 24 * 3600 * 1000;
  const tickLabel = (x: number) => dateOnly
    ? new Date(x).toLocaleDateString([], { month: 'short', day: 'numeric' })
    : time(new Date(x).toISOString(), withDate);

  const onMove = (e: React.MouseEvent<SVGRectElement>) => {
    const rect = (e.target as SVGRectElement).getBoundingClientRect();
    const x = x0 + ((e.clientX - rect.left) / rect.width) * span;
    let best = 0;
    for (let i = 1; i < data.length; i++) if (Math.abs(data[i].x - x) < Math.abs(data[best].x - x)) best = i;
    setHover(best);
  };
  const h = hover !== null ? data[hover] : null;

  return (
    <div ref={ref} className="chart" style={{ height }}>
      <svg width={w} height={height} role="img" aria-label={label}>
        {yTicks.map((v) => (
          <g key={v}>
            <line x1={pad.l} x2={w - pad.r} y1={sy(v)} y2={sy(v)} className="grid" />
            <text x={pad.l - 8} y={sy(v)} className="tick" textAnchor="end" dominantBaseline="middle">{metricValue(v, unit)}</text>
          </g>
        ))}
        {xTicks.map((x, i) => (
          <text key={i} x={sx(x)} y={height - 6} className="tick" textAnchor={i === 0 ? 'start' : i === xTicks.length - 1 ? 'end' : 'middle'}>
            {tickLabel(x)}
          </text>
        ))}
        <path d={area} className="area" />
        <path d={line} className="line" />
        {(markers || []).map((m, i) => {
          const x = new Date(m.at).getTime();
          if (x < x0 || x > x1) return null;
          return (
            <g key={i} className="marker">
              <line x1={sx(x)} x2={sx(x)} y1={pad.t} y2={pad.t + ih} />
              <path d={`M${sx(x) - 4},${pad.t}L${sx(x) + 4},${pad.t}L${sx(x)},${pad.t + 6}Z`} />
              <title>{`Release ${m.version || ''} ${m.title}`.trim()} · {time(m.at, true)}</title>
            </g>
          );
        })}
        {refValue != null && (
          <g>
            <line x1={pad.l} x2={w - pad.r} y1={sy(refValue)} y2={sy(refValue)} className="refline" />
            <text x={w - pad.r} y={sy(refValue) - 4} className="tick" textAnchor="end">{refLabel} {metricValue(refValue, unit)}</text>
          </g>
        )}
        {h && (
          <g>
            <line x1={sx(h.x)} x2={sx(h.x)} y1={pad.t} y2={pad.t + ih} className="crosshair" />
            <circle cx={sx(h.x)} cy={sy(h.v)} r={4.5} className="dot" />
          </g>
        )}
        <rect x={pad.l} y={pad.t} width={iw} height={ih} fill="transparent" onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      </svg>
      {h && (
        <div className="tooltip" style={{ left: Math.min(sx(h.x) + 10, w - 150), top: 4 }}>
          <div className="tt-time">{time(h.t, true)}</div>
          <div className="tt-value">{metricValue(h.v, unit)}</div>
        </div>
      )}
    </div>
  );
}

export function Sparkline({ values, width = 120, height = 32 }: { values: (number | null | undefined)[]; width?: number; height?: number }) {
  const v = values.filter((x): x is number => x !== null && x !== undefined && isFinite(x));
  if (v.length < 2) return <svg width={width} height={height} />;
  const min = Math.min(...v), max = Math.max(...v);
  const sx = (i: number) => (i / (v.length - 1)) * (width - 6) + 3;
  const sy = (x: number) => height - 4 - ((x - min) / (max - min || 1)) * (height - 8);
  const d = v.map((x, i) => `${i ? 'L' : 'M'}${sx(i)},${sy(x)}`).join('');
  return (
    <svg width={width} height={height} className="spark" aria-hidden>
      <path d={d} className="spark-line" />
      <circle cx={sx(v.length - 1)} cy={sy(v[v.length - 1])} r={3} className="spark-dot" />
    </svg>
  );
}

/** Thin horizontal meter for a share of a whole (0-100). */
export function ShareBar({ pct }: { pct: number }) {
  return <div className="sharebar" title={`${pct.toFixed(1)}%`}><div style={{ width: `${Math.min(100, Math.max(pct, 0.5))}%` }} /></div>;
}
