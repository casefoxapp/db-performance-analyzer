/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
export type Json = any;

let token = localStorage.getItem('dpa_token') || '';
let onUnauthorized: () => void = () => {};

export function setToken(t: string) {
  token = t;
  if (t) localStorage.setItem('dpa_token', t);
  else localStorage.removeItem('dpa_token');
}
export function getToken() { return token; }

/* Signed-in user's role; viewers get a read-only interface (the server enforces it too). */
let role = 'admin';
export function setRole(r: string) {
  role = r || 'admin';
  document.body.classList.toggle('viewer', role !== 'admin');
}
export const isAdmin = () => role === 'admin';
export function setUnauthorizedHandler(fn: () => void) { onUnauthorized = fn; }

export async function api<T = Json>(path: string, opts: RequestInit = {}): Promise<T> {
  const isForm = opts.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(isForm ? {} : { 'Content-Type': 'application/json' }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const r = await fetch('/api' + path, { ...opts, headers });
  const d = await r.json().catch(() => ({}));
  if (r.status === 401 && token) { setToken(''); onUnauthorized(); }
  if (!r.ok) {
    const detail = Array.isArray(d.detail) ? d.detail.map((x: any) => x.msg).join('; ') : d.detail;
    throw new Error(detail || `Request failed (${r.status})`);
  }
  return d as T;
}

export const post = <T = Json>(path: string, body?: unknown) =>
  api<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });
export const put = <T = Json>(path: string, body: unknown) => api<T>(path, { method: 'PUT', body: JSON.stringify(body) });
export const del = <T = Json>(path: string) => api<T>(path, { method: 'DELETE' });

export interface Server {
  id: number; name: string; db_type: 'mysql' | 'postgresql' | 'sqlserver'; host: string; port: number; database_name: string | null;
  username: string; enabled: number; collect_interval_sec: number; ssl_mode: string; last_collected_at: string | null;
  last_error: string | null; server_version: string | null; environment: string; metrics?: Record<string, number>;
  open_anomalies?: Record<string, number>;
}

export interface MetricDef { key: string; label: string; unit: string; bad: 'up' | 'down' | null; engines: string[] | null }
