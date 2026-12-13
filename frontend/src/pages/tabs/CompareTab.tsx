/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { GitCompareArrows } from 'lucide-react';
import { api, MetricDef, Server } from '../../api';
import { Badge, Card, Empty, Notice, Segmented, Stat } from '../../components/ui';
import { metricValue, ms, num } from '../../format';

type Preset = 'day' | 'week' | 'custom';
const H = 3600 * 1000;
const isoAt = (d: number) => new Date(d).toISOString();
const local = (iso: string) => { const d = new Date(iso); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); };
const fromLocal = (v: string) => new Date(v).toISOString();

const KIND: Record<string, [string, any]> = {
  slower: ['Slower', 'critical'], faster: ['Faster', 'good'], new: ['New', 'accent'], gone: ['Gone', 'neutral'], similar: ['Similar', 'neutral'],
};
const KEY_METRICS = ['throughput', 'avg_query_ms', 'cache_hit_pct', 'active_sessions', 'lock_waits_per_min', 'tmp_disk_per_min', 'connections'];

export default function CompareTab({ server }: { server: Server }) {
  const now = Date.now();
  const [preset, setPreset] = useState<Preset>('day');
  const [custom, setCustom] = useState({ a_from: isoAt(now - 48 * H), a_to: isoAt(now - 24 * H), b_from: isoAt(now - 24 * H), b_to: isoAt(now) });
  const [data, setData] = useState<any>(null);
  const [defs, setDefs] = useState<MetricDef[]>([]);
  const [error, setError] = useState('');
  const [kind, setKind] = useState('all');

  const range = preset === 'day'
    ? { a_from: isoAt(now - 48 * H), a_to: isoAt(now - 24 * H), b_from: isoAt(now - 24 * H), b_to: isoAt(now) }
    : preset === 'week' ? { a_from: isoAt(now - 14 * 24 * H), a_to: isoAt(now - 7 * 24 * H), b_from: isoAt(now - 7 * 24 * H), b_to: isoAt(now) }
    : custom;

  useEffect(() => { api<MetricDef[]>('/meta/metrics').then(setDefs).catch(() => {}); }, []);
  useEffect(() => {
    const qs = new URLSearchParams(range as any).toString();
    api(`/servers/${server.id}/compare?${qs}`).then((d) => { setData(d); setError(''); }).catch((e) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [server.id, preset, custom.a_from, custom.a_to, custom.b_from, custom.b_to]);

  const rows = (data?.queries || []).filter((q: any) => kind === 'all' || q.kind === kind);
  const change = (a?: number | null, b?: number | null) => (a && b !== null && b !== undefined ? `${b >= a ? '+' : ''}${((b - a) / a * 100).toFixed(0)}%` : '—');

  return (
    <div className="stack">
      <div className="toolbar">
        <div><h3><GitCompareArrows size={18} />Compare two periods</h3>
          <div className="muted small">For example before and after a release, or this week against last week. Period A is the baseline.</div></div>
        <Segmented<Preset> value={preset} onChange={setPreset} options={[
          { value: 'day', label: 'Last 24h vs day before' }, { value: 'week', label: 'Last 7 days vs week before' }, { value: 'custom', label: 'Custom' }]} />
      </div>
      {preset === 'custom' && (
        <Card>
          <div className="row2">
            <div className="row2"><label>A from<input type="datetime-local" value={local(custom.a_from)} onChange={(e) => setCustom({ ...custom, a_from: fromLocal(e.target.value) })} /></label>
              <label>A to<input type="datetime-local" value={local(custom.a_to)} onChange={(e) => setCustom({ ...custom, a_to: fromLocal(e.target.value) })} /></label></div>
            <div className="row2"><label>B from<input type="datetime-local" value={local(custom.b_from)} onChange={(e) => setCustom({ ...custom, b_from: fromLocal(e.target.value) })} /></label>
              <label>B to<input type="datetime-local" value={local(custom.b_to)} onChange={(e) => setCustom({ ...custom, b_to: fromLocal(e.target.value) })} /></label></div>
          </div>
        </Card>
      )}
      {error && <Notice tone="error">{error}</Notice>}
      {data && (
        <>
          <div className="stats">
            <Stat label="Query time per hour" value={`${ms(data.a.ms_per_hour)} → ${ms(data.b.ms_per_hour)}`} sub={change(data.a.ms_per_hour, data.b.ms_per_hour)} />
            <Stat label="Executions per hour" value={`${num(data.a.calls_per_hour)} → ${num(data.b.calls_per_hour)}`} sub={change(data.a.calls_per_hour, data.b.calls_per_hour)} />
            <Stat label="Mean query time" value={`${ms(data.a.mean_ms)} → ${ms(data.b.mean_ms)}`} sub={change(data.a.mean_ms, data.b.mean_ms)} />
            <Stat label="Patterns" value={`${data.counts.slower} slower · ${data.counts.faster} faster`} sub={`${data.counts.new} new · ${data.counts.gone} gone`} />
          </div>
          <Card title="Server metrics (averages)">
            <div className="tablewrap"><table className="table compact">
              <thead><tr><th>Metric</th><th className="num">A</th><th className="num">B</th><th className="num">Change</th></tr></thead>
              <tbody>{KEY_METRICS.map((k) => {
                const d = defs.find((x) => x.key === k);
                const a = data.a.metrics[k], b = data.b.metrics[k];
                if (a === undefined && b === undefined) return null;
                return <tr key={k}><td>{d?.label || k}</td><td className="num">{metricValue(a, d?.unit || '')}</td>
                  <td className="num">{metricValue(b, d?.unit || '')}</td><td className="num">{change(a, b)}</td></tr>;
              })}</tbody>
            </table></div>
          </Card>
          <Card title="Query patterns, by change in load" actions={
            <Segmented value={kind} onChange={setKind} options={[{ value: 'all', label: 'All' }, { value: 'slower', label: 'Slower' },
              { value: 'faster', label: 'Faster' }, { value: 'new', label: 'New' }, { value: 'gone', label: 'Gone' }]} />}>
            {rows.length === 0 ? <Empty title="No query data in these periods" /> : (
              <div className="tablewrap"><table className="table">
                <thead><tr><th>Query</th><th></th><th className="num">Mean A</th><th className="num">Mean B</th><th className="num">Calls/h A → B</th><th className="num">Load change / h</th></tr></thead>
                <tbody>{rows.map((q: any) => {
                  const [label, tone] = KIND[q.kind];
                  return <tr key={q.qkey}><td className="sql-cell"><code>{q.text}</code></td><td><Badge tone={tone}>{label}</Badge></td>
                    <td className="num">{ms(q.a.mean_ms)}</td><td className="num">{ms(q.b.mean_ms)}</td>
                    <td className="num">{num(q.a.calls_per_hour)} → {num(q.b.calls_per_hour)}</td>
                    <td className="num">{q.load_change_ms_per_hour >= 0 ? '+' : '−'}{ms(Math.abs(q.load_change_ms_per_hour))}</td></tr>;
                })}</tbody>
              </table></div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
