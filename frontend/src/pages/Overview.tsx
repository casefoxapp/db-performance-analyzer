/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Bot, Database, Lightbulb, Plus, ServerCog, ShieldCheck } from 'lucide-react';
import { api, Server } from '../api';
import { go, serverStatus } from '../App';
import { Sparkline } from '../components/charts';
import { Badge, Card, Empty, Notice, SeverityBadge, StatusDot } from '../components/ui';
import { ago, engineLabel, metricValue } from '../format';

export default function Overview({ servers: navServers }: { servers: Server[] }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    const load = () => api('/overview').then((d) => live && (setData(d), setError(''))).catch((e) => live && setError(e.message));
    load();
    const t = window.setInterval(load, 15000);
    return () => { live = false; window.clearInterval(t); };
  }, []);

  if (!data) return <div className="page"><h1>Overview</h1>{error ? <Notice tone="error">{error}</Notice> : <div className="muted">Loading…</div>}</div>;
  const servers: any[] = data.servers;

  if (!servers.length) {
    return (
      <div className="page">
        <h1>Welcome</h1>
        <Card>
          <div className="onboard">
            <div className="onboard-step"><ServerCog /><div><b>1. Add a database server</b><p className="muted">MySQL 8 / MariaDB or PostgreSQL 12+. The app shows the exact SQL to create a read-only monitoring account.</p></div></div>
            <div className="onboard-step"><ShieldCheck /><div><b>2. Check permissions</b><p className="muted">A built-in checklist confirms Performance Schema or pg_stat_statements are on, and tells you how to fix anything missing.</p></div></div>
            <div className="onboard-step"><Lightbulb /><div><b>3. Get index suggestions</b><p className="muted">Workload is collected every minute. The Index Advisor ranks missing indexes by the query time they affect and checks them against the planner.</p></div></div>
            <div className="onboard-step"><Bot /><div><b>4. Optional: add AI</b><p className="muted">Add your OpenAI (or compatible) key in Settings for AI-reviewed suggestions, health diagnosis and plain-English answers.</p></div></div>
          </div>
          <button className="primary" onClick={() => go('/add')}><Plus size={16} />Add your first server</button>
        </Card>
      </div>
    );
  }

  const attention = servers.flatMap((s) => (s.anomalies || []).map((a: any) => ({ ...a, server: s })));
  const ok = servers.filter((s) => serverStatus(s) === 'ok').length;
  const suggestions = servers.reduce((n, s) => n + (s.advice?.count || 0), 0);

  return (
    <div className="page">
      <div className="page-head">
        <div><h1>Overview</h1><p className="muted">{servers.length} server{servers.length > 1 ? 's' : ''} · {ok} healthy · {suggestions} index suggestion{suggestions === 1 ? '' : 's'}</p></div>
        <div className="row-gap">
          {!data.ai_enabled && <button className="secondary" onClick={() => go('/settings/ai')}><Bot size={16} />Enable AI</button>}
          <button className="primary" onClick={() => go('/add')}><Plus size={16} />Add server</button>
        </div>
      </div>
      {error && <Notice tone="error">{error}</Notice>}

      {attention.length > 0 && (
        <Card title="Needs attention" className="attention">
          <ul className="list">
            {attention.slice(0, 8).map((a) => (
              <li key={`${a.server.id}-${a.id}`} className="list-row clickable" onClick={() => go(`/servers/${a.server.id}/health`)}>
                <SeverityBadge severity={a.severity} />
                <div className="grow"><b>{a.title}</b> <span className="muted">on {a.server.name}</span><div className="muted small">{a.detail}</div></div>
                <span className="muted small">{ago(a.first_seen)}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <div className="fleet">
        {servers.map((s) => {
          const st = serverStatus(s);
          const m = s.metrics || {};
          return (
            <button key={s.id} className="card fleet-card" onClick={() => go(`/servers/${s.id}/health`)}>
              <div className="fleet-head">
                <StatusDot status={st} label={st} />
                <div className="grow"><b>{s.name}</b><div className="muted small">{engineLabel(s.db_type)} {s.server_version || ''} · {s.host}</div></div>
                <Badge>{s.environment}</Badge>
              </div>
              {s.last_error ? (
                <div className="fleet-error">Can't collect: {s.last_error}</div>
              ) : !s.enabled ? (
                <div className="muted">Monitoring paused</div>
              ) : (
                <div className="fleet-kpis">
                  <Kpi label="Throughput" value={metricValue(m.throughput, 'ops/s')} spark={s.spark?.throughput} />
                  <Kpi label="Avg query" value={metricValue(m.avg_query_ms, 'ms')} spark={s.spark?.avg_query_ms} />
                  <Kpi label="Active sessions" value={metricValue(m.active_sessions, '')} spark={s.spark?.active_sessions} />
                  <Kpi label="Cache hit" value={metricValue(m.cache_hit_pct, '%')} spark={s.spark?.cache_hit_pct} />
                </div>
              )}
              <div className="fleet-foot">
                {s.advice ? (
                  <span><Lightbulb size={14} /> {s.advice.count} index suggestion{s.advice.count === 1 ? '' : 's'}{s.advice.high ? ` (${s.advice.high} high impact)` : ''}</span>
                ) : <span className="muted"><Database size={14} /> Advisor not run yet</span>}
                <span className="muted small">updated {ago(s.metrics_at || s.last_collected_at)}</span>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function Kpi({ label, value, spark }: { label: string; value: string; spark?: (number | null)[] }) {
  return (
    <div className="kpi">
      <div className="muted small">{label}</div>
      <div className="kpi-value">{value}</div>
      {spark && <Sparkline values={spark} width={110} height={26} />}
    </div>
  );
}
