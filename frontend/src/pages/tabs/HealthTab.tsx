/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useMemo, useState } from 'react';
import { Activity } from 'lucide-react';
import { api, MetricDef, Server } from '../../api';
import { LineChart } from '../../components/charts';
import { Badge, Card, Empty, Notice, Segmented, SeverityBadge, Stat } from '../../components/ui';
import { ago, bytes, metricValue, ms } from '../../format';

const RANGES = [{ value: 1, label: '1 h' }, { value: 6, label: '6 h' }, { value: 24, label: '24 h' }, { value: 168, label: '7 d' }];
const KPIS = ['throughput', 'avg_query_ms', 'connection_pct', 'cache_hit_pct', 'active_sessions', 'blocked_sessions'];
const CHART_ORDER = ['throughput', 'avg_query_ms', 'active_sessions', 'connections', 'cache_hit_pct', 'rows_read_per_sec',
  'rows_written_per_sec', 'lock_waits_per_min', 'avg_lock_wait_ms', 'lock_timeouts_per_min', 'deadlocks_per_min', 'blocked_sessions',
  'long_running', 'tmp_disk_per_min', 'slow_queries_per_min', 'rollback_pct', 'idle_in_txn', 'oldest_xact_sec',
  'replication_lag_sec', 'checkpoints_req_per_hour', 'page_life_expectancy', 'memory_grants_pending', 'compilations_per_sec', 'db_size_bytes'];

export default function HealthTab({ server }: { server: Server }) {
  const [hours, setHours] = useState(6);
  const [data, setData] = useState<{ points: any[]; defs: MetricDef[] } | null>(null);
  const [events, setEvents] = useState<any>(null);
  const [markers, setMarkers] = useState<any[]>([]);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    const load = () => Promise.all([api(`/servers/${server.id}/health?hours=${hours}`), api(`/servers/${server.id}/anomalies`),
      api(`/markers?server_id=${server.id}&hours=${hours}`).catch(() => [])])
      .then(([h, a, m]) => { if (live) { setData(h); setEvents(a); setMarkers(m); setError(''); } })
      .catch((e) => live && setError(e.message));
    load();
    const t = window.setInterval(load, 30000);
    return () => { live = false; window.clearInterval(t); };
  }, [server.id, hours]);

  const defs = useMemo(() => Object.fromEntries((data?.defs || []).map((d) => [d.key, d])), [data]);
  if (error) return <Notice tone="error">{error}</Notice>;
  if (!data) return <div className="muted">Loading…</div>;
  const pts = data.points;
  if (!pts.length) return server.last_collected_at ? (
    <div className="stack">
      <div className="toolbar"><h3>Metrics</h3><Segmented options={RANGES} value={hours} onChange={setHours} /></div>
      <Empty icon={<Activity />} title="No samples in this period">Nothing was collected in the last {hours} hours. Choose a longer period, or check the
        server's connection.</Empty>
    </div>
  ) : <Empty icon={<Activity />} title="No health data yet">The first sample appears within a minute of adding the server. Rates need two samples.</Empty>;

  const last = pts[pts.length - 1];
  const present = CHART_ORDER.filter((k) => defs[k] && pts.some((p) => p[k] !== undefined && p[k] !== null));
  const open = (events?.anomalies || []).filter((a: any) => !a.resolved_at);
  const past = (events?.anomalies || []).filter((a: any) => a.resolved_at);

  return (
    <div className="stack">
      <div className="stats">
        {KPIS.filter((k) => defs[k] && last[k] !== undefined).map((k) => (
          <Stat key={k} label={defs[k].label} value={metricValue(last[k], defs[k].unit)} />
        ))}
        {last.uptime_sec !== undefined && <Stat label="Uptime" value={metricValue(last.uptime_sec, 's')} />}
      </div>

      {(open.length > 0 || (events?.regressions || []).length > 0) && (
        <Card title="Current issues">
          <ul className="list">
            {open.map((a: any) => (
              <li key={a.id} className="list-row">
                <SeverityBadge severity={a.severity} />
                <div className="grow"><b>{a.title}</b><div className="muted small">{a.detail}</div></div>
                <span className="muted small">since {ago(a.first_seen)}</span>
              </li>
            ))}
            {(events?.regressions || []).map((r: any) => (
              <li key={r.qkey} className="list-row">
                <Badge tone="serious">regression</Badge>
                <div className="grow">
                  <b>Query {r.ratio.toFixed(1)}× slower than usual</b>
                  <span className="muted small"> — {ms(r.recent_mean_ms)} now vs {ms(r.baseline_mean_ms)} over 7 days, {r.recent_calls} calls in the last hour</span>
                  <pre className="sql-inline">{r.query_text}</pre>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <div className="toolbar">
        <h3>Metrics</h3>
        <Segmented options={RANGES} value={hours} onChange={setHours} />
      </div>
      <div className="chart-grid">
        {present.map((k) => (
          <Card key={k} title={<>{defs[k].label}{defs[k].unit && <span className="muted unit"> {defs[k].unit}</span>}</>}>
            <LineChart label={defs[k].label} unit={defs[k].unit} points={pts.map((p) => ({ t: p.t, v: p[k] }))} markers={markers} />
          </Card>
        ))}
      </div>

      <CloudWatchSection server={server} hours={hours} />

      {past.length > 0 && (
        <Card title="Resolved in the last 7 days">
          <ul className="list">
            {past.slice(0, 20).map((a: any) => (
              <li key={a.id} className="list-row">
                <SeverityBadge severity={a.severity} />
                <div className="grow">{a.title}<div className="muted small">{a.detail}</div></div>
                <span className="muted small">{ago(a.first_seen)} → {ago(a.resolved_at)}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

const CW_ORDER = ['cpu_pct', 'freeable_memory_bytes', 'free_storage_bytes', 'free_local_storage_bytes', 'volume_bytes_used', 'read_iops', 'write_iops',
  'read_latency_ms', 'write_latency_ms', 'disk_queue_depth', 'replica_lag_sec', 'cpu_credit_balance', 'net_in_bytes_sec', 'net_out_bytes_sec'];

function CloudWatchSection({ server, hours }: { server: Server; hours: number }) {
  const [d, setD] = useState<any>(null);
  useEffect(() => { api(`/servers/${server.id}/cloudwatch?hours=${Math.max(hours, 1)}`).then(setD).catch(() => setD(null)); }, [server.id, hours]);
  if (!d || (!d.configured && !d.forecast)) return null;
  const defs = Object.fromEntries(d.defs.map((x: any) => [x.key, x]));
  const present = CW_ORDER.filter((k) => d.points.some((p: any) => p[k] != null));
  const f = d.forecast;
  return (
    <>
      <div className="toolbar"><h3>Host metrics {d.configured && <span className="muted small">from Amazon CloudWatch, every 5 minutes</span>}</h3></div>
      {d.error && <Notice tone="error">CloudWatch: {d.error}</Notice>}
      {f && (
        <div className="stats">
          <Stat label="Free disk space" value={bytes(f.free_bytes)} sub={`from ${f.source}`} />
          <Stat label="Change per day" value={f.change_per_day == null ? '—' : `${f.change_per_day < 0 ? '−' : '+'}${bytes(Math.abs(f.change_per_day))}`} />
          <Stat label="Full in" value={f.days_left == null ? 'not shrinking' : f.days_left > 365 ? 'over a year' : `${Math.round(f.days_left)} days`} />
        </div>
      )}
      {d.configured && present.length === 0 && !d.error && <div className="muted">Waiting for the first CloudWatch values…</div>}
      <div className="chart-grid">
        {present.map((k) => (
          <Card key={k} title={<>{defs[k].label}{defs[k].unit && <span className="muted unit"> {defs[k].unit}</span>}</>}>
            <LineChart label={defs[k].label} unit={defs[k].unit} points={d.points.map((p: any) => ({ t: p.t, v: p[k] }))} />
          </Card>
        ))}
      </div>
    </>
  );
}