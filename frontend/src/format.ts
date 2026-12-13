/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
export function num(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(1) + 'B';
  if (a >= 1e6) return (v / 1e6).toFixed(1) + 'M';
  if (a >= 1e4) return (v / 1e3).toFixed(1) + 'K';
  if (a >= 100 || digits === 0) return Math.round(v).toLocaleString();
  if (a >= 10) return v.toFixed(1);
  return v.toFixed(2);
}

export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—';
  if (v >= 3_600_000) return (v / 3_600_000).toFixed(1) + ' h';
  if (v >= 60_000) return (v / 60_000).toFixed(1) + ' min';
  if (v >= 1000) return (v / 1000).toFixed(v >= 10_000 ? 0 : 1) + ' s';
  if (v >= 1) return v.toFixed(v >= 100 ? 0 : 1) + ' ms';
  return (v * 1000).toFixed(0) + ' µs';
}

export function bytes(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, x = v;
  while (x >= 1024 && i < u.length - 1) { x /= 1024; i++; }
  return `${x.toFixed(x >= 100 || i === 0 ? 0 : 1)} ${u[i]}`;
}

export function duration(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return '—';
  if (sec < 60) return `${Math.round(sec)} s`;
  if (sec < 3600) return `${Math.round(sec / 60)} min`;
  if (sec < 86400) return `${(sec / 3600).toFixed(1)} h`;
  return `${(sec / 86400).toFixed(1)} d`;
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return 'never';
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 0) return 'just now';
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function time(iso: string, withDate = false): string {
  const d = new Date(iso);
  return withDate
    ? d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function metricValue(v: number | null | undefined, unit: string): string {
  if (v === null || v === undefined) return '—';
  if (unit === 'ms') return ms(v);
  if (unit === 'bytes') return bytes(v);
  if (unit === 's') return duration(v);
  if (unit === '%') return v.toFixed(v >= 99.5 && v < 100 ? 2 : 1) + '%';
  return num(v) + (unit ? ' ' + unit : '');
}

export const engineLabel = (t: string) => (t === 'mysql' ? 'MySQL' : t === 'sqlserver' ? 'SQL Server' : 'PostgreSQL');
export const engineShort = (t: string) => (t === 'mysql' ? 'MY' : t === 'sqlserver' ? 'MS' : 'PG');
