/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { GitCommitHorizontal, Plus, Trash2 } from 'lucide-react';
import { api, del, post, Server } from '../../api';
import { Badge, Card, Empty, Notice, Segmented, Spinner } from '../../components/ui';
import { ago, metricValue, ms, num, time } from '../../format';

const LABELS: Record<string, [string, string, 'up' | 'down' | null]> = {
  avg_query_ms: ['Average query time', 'ms', 'up'], throughput: ['Throughput', 'ops/s', null], active_sessions: ['Active sessions', '', 'up'],
  cache_hit_pct: ['Cache hit ratio', '%', 'down'], blocked_sessions: ['Blocked sessions', '', 'up'], deadlocks_per_min: ['Deadlocks', '/min', 'up'],
  rows_read_per_sec: ['Rows read', 'rows/s', null], tmp_disk_per_min: ['Temp tables on disk', '/min', 'up'],
};
const VERDICT: Record<string, [any, string]> = {
  worse: ['critical', 'slower after'], better: ['good', 'faster after'], neutral: ['neutral', 'no clear change'], waiting: ['accent', 'collecting data'],
};

export default function ReleasesTab({ server }: { server: Server }) {
  const [markers, setMarkers] = useState<any[] | null>(null);
  const [reg, setReg] = useState<any>(null);
  const [sel, setSel] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ title: '', version: '', at: '', all: false });

  const load = () => Promise.all([api(`/markers?server_id=${server.id}&hours=${24 * 90}`), api(`/servers/${server.id}/regressions`)])
    .then(([m, r]) => { setMarkers(m); setReg(r); if (m.length && sel === null) setSel(m[0].id); })
    .catch((e) => setError(e.message));
  useEffect(() => { load(); }, [server.id]);

  async function add(e: React.FormEvent) {
    e.preventDefault(); setError('');
    try {
      const r = await post('/markers', { title: form.title, version: form.version || null, server: form.all ? null : server.id,
        at: form.at ? new Date(form.at).toISOString() : null });
      setForm({ title: '', version: '', at: '', all: false }); setAdding(false); setSel(r.id); load();
    } catch (err: any) { setError(err.message); }
  }
  async function remove(id: number) {
    if (!window.confirm('Delete this release marker?')) return;
    try { await del(`/markers/${id}`); if (sel === id) setSel(null); load(); } catch (e: any) { setError(e.message); }
  }

  if (!markers) return error ? <Notice tone="error">{error}</Notice> : <div className="muted">Loading…</div>;
  return (
    <div className="stack">
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      <Regressions reg={reg} />
      <Card title={<><GitCommitHorizontal size={16} /> Releases</>} actions={<button className="secondary admin-only" onClick={() => setAdding(!adding)}><Plus size={15} />Add marker</button>}>
        <p className="muted small">Mark deployments, migrations and configuration rollouts. Each release is compared automatically: the hours before
          it against the hours after it. Deploy pipelines can post markers with an API token (Settings → Integrations); markers also show on the Health charts.</p>
        {adding && (
          <form className="form-grid" onSubmit={add}>
            <label>What changed<input required value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="e.g. Deploy billing-service" /></label>
            <label>Version (optional)<input value={form.version} onChange={(e) => setForm({ ...form, version: e.target.value })} placeholder="v2.14.0" /></label>
            <label>When (empty = now)<input type="datetime-local" value={form.at} onChange={(e) => setForm({ ...form, at: e.target.value })} /></label>
            <label className="check"><input type="checkbox" checked={form.all} onChange={(e) => setForm({ ...form, all: e.target.checked })} /> Applies to every server</label>
            <div className="form-actions"><button className="primary">Save marker</button></div>
          </form>
        )}
        {markers.length === 0 ? <Empty title="No releases marked yet">Add one by hand, or let your deploy pipeline post them.</Empty> : (
          <ul className="list">
            {markers.map((m) => (
              <li key={m.id} className={`list-row clickable ${sel === m.id ? 'selected' : ''}`} onClick={() => setSel(m.id)}>
                <Badge tone="accent">{m.version || 'release'}</Badge>
                <div className="grow"><b>{m.title}</b> <span className="muted small">{time(m.at, true)} · {ago(m.at)}{m.server_id ? '' : ' · all servers'}{m.source === 'api' ? ' · from API' : ''}</span></div>
                <button type="button" className="ghost icon admin-only" title="Delete" onClick={(e) => { e.stopPropagation(); remove(m.id); }}><Trash2 size={15} /></button>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {sel !== null && <Impact serverId={server.id} markerId={sel} />}
    </div>
  );
}

function Regressions({ reg }: { reg: any }) {
  if (!reg) return null;
  const regs = reg.regressions || [], changes = reg.plan_changes || [];
  return (
    <Card title="Query regressions">
      <p className="muted small">Query patterns running at least twice as slow as their 7-day average, and patterns whose execution plan changed
        (plans of the busiest queries are checked every 6 hours{reg.plans_checked_at ? `, last ${ago(reg.plans_checked_at)}` : ''}).</p>
      {regs.length === 0 && changes.length === 0 && <div className="muted">No regressions right now.</div>}
      <ul className="list">
        {regs.map((r: any) => (
          <li key={r.qkey} className="list-row">
            <Badge tone="serious">{r.ratio.toFixed(1)}× slower</Badge>
            <div className="grow">
              <span className="small">{ms(r.recent_mean_ms)} now vs {ms(r.baseline_mean_ms)} usually · {num(r.recent_calls, 0)} calls in the last hour</span>
              {r.plan_changed && <> · <Badge tone="warning">plan changed</Badge></>}
              {r.release && <> · <span className="small">after release <b>{r.release.version || r.release.title}</b> ({ago(r.release.at)})</span></>}
              <pre className="sql-inline">{r.query_text}</pre>
            </div>
          </li>
        ))}
        {changes.map((c: any) => (
          <li key={'p' + c.qkey} className="list-row">
            <Badge tone="warning">plan changed</Badge>
            <div className="grow">
              <span className="small">{ago(c.changed_at)}{c.before?.mean_ms != null && c.now?.mean_ms != null ? ` · ${ms(c.before.mean_ms)} → ${ms(c.now.mean_ms)} average` : ''}</span>
              <div className="small"><span className="muted">Before:</span> {c.before?.summary || '—'}</div>
              <div className="small"><span className="muted">Now:</span> {c.now?.summary || '—'}</div>
              <pre className="sql-inline">{c.query_text}</pre>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Impact({ serverId, markerId }: { serverId: number; markerId: number }) {
  const [hours, setHours] = useState(2);
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    setD(null); setError('');
    api(`/servers/${serverId}/markers/${markerId}/impact?hours=${hours}`).then(setD).catch((e) => setError(e.message));
  }, [serverId, markerId, hours]);
  if (error) return <Notice tone="error">{error}</Notice>;
  if (!d) return <Spinner label="Comparing before and after…" />;
  const [tone, label] = VERDICT[d.verdict] || VERDICT.neutral;
  return (
    <Card title={<>Before / after: {d.marker.version || d.marker.title} <Badge tone={tone}>{label}</Badge></>}
      actions={<Segmented options={[{ value: 1, label: '1 h' }, { value: 2, label: '2 h' }, { value: 6, label: '6 h' }, { value: 24, label: '24 h' }]} value={hours} onChange={setHours} />}>
      <p className="muted small">{time(d.window.before_from, true)} → release at {time(d.window.at, true)} → {time(d.window.after_to, true)}
        {d.window.hours_after < hours ? ` (only ${d.window.hours_after.toFixed(1)} h of data after the release so far)` : ''}.</p>
      {d.metrics.length > 0 && (
        <div className="tablewrap"><table className="table compact">
          <thead><tr><th>Metric</th><th className="num">Before</th><th className="num">After</th><th className="num">Change</th></tr></thead>
          <tbody>{d.metrics.map((m: any) => {
            const [lbl, unit, bad] = LABELS[m.key] || [m.key, '', null];
            const worse = m.change_pct != null && bad && ((bad === 'up' && m.change_pct > 10) || (bad === 'down' && m.change_pct < -10));
            return <tr key={m.key}><td>{lbl}</td><td className="num">{metricValue(m.before, unit)}</td><td className="num">{metricValue(m.after, unit)}</td>
              <td className="num">{m.change_pct == null ? '—' : <span className={worse ? 'text-bad' : ''}>{m.change_pct > 0 ? '+' : ''}{m.change_pct.toFixed(0)}%</span>}</td></tr>;
          })}</tbody>
        </table></div>
      )}
      <QueryList title="Slower after the release" items={d.slower} kind="slower" />
      <QueryList title="New query patterns after the release" items={d.new_queries} kind="new" />
      <QueryList title="Faster after the release" items={d.faster} kind="faster" />
      {!d.slower.length && !d.new_queries.length && !d.faster.length && <div className="muted small">No query pattern changed noticeably.</div>}
    </Card>
  );
}

function QueryList({ title, items, kind }: { title: string; items: any[]; kind: string }) {
  if (!items?.length) return null;
  return (
    <>
      <h4>{title}</h4>
      <ul className="list">
        {items.map((q) => (
          <li key={q.qkey} className="list-row">
            {kind === 'new' ? <Badge tone="accent">{ms(q.mean_ms)} avg</Badge>
              : <Badge tone={kind === 'slower' ? 'serious' : 'good'}>{ms(q.before_ms)} → {ms(q.after_ms)}</Badge>}
            <div className="grow"><pre className="sql-inline">{q.query_text}</pre></div>
            <span className="muted small">{num(kind === 'new' ? q.calls : q.calls_after, 0)} calls</span>
          </li>
        ))}
      </ul>
    </>
  );
}
