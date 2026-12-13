/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { RefreshCw, Share2 } from 'lucide-react';
import { api, Server } from '../../api';
import { Badge, Card, Empty, Notice } from '../../components/ui';
import { ago, bytes, duration } from '../../format';

const ok = (v: any) => ['yes', 'on', 'true', 'streaming', 'healthy', 'synchronized', 'synchronizing', 'connected'].includes(String(v ?? '').toLowerCase());

export default function ReplicationTab({ server }: { server: Server }) {
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = (live = false) => { setBusy(live); return api(`/servers/${server.id}/replication${live ? '?live=true' : ''}`).then((x) => { setD(x); setError(''); })
    .catch((e) => setError(e.message)).finally(() => setBusy(false)); };
  useEffect(() => { load(); }, [server.id]);
  if (!d) return error ? <Notice tone="error">{error}</Notice> : <div className="muted">Loading…</div>;
  const role = d.role;
  return (
    <div className="stack">
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      <div className="toolbar">
        <h3>Replication {role && <Badge tone={role === 'standalone' ? 'neutral' : 'accent'}>{role === 'source' ? 'primary / source' : role}</Badge>}</h3>
        <div className="row-gap"><span className="muted small">checked {ago(d.checked_at)}</span>
          <button className="secondary" onClick={() => load(true)} disabled={busy}><RefreshCw size={15} className={busy ? 'spin' : ''} />Check now</button></div>
      </div>
      {!role || (role === 'standalone' && !d.channels?.length && !d.replicas?.length) ? (
        <Empty icon={<Share2 />} title={role ? 'No replication on this server' : 'Not checked yet'}>
          {server.db_type === 'mysql' ? 'Replicas need REPLICATION CLIENT to be read.' : server.db_type === 'sqlserver' ? 'Always On availability groups are shown here.' : 'Standbys and replication slots are shown here.'}
          {' '}Alerts are sent when replication stops or a replica disconnects; lag has its own chart and alerts on the Health tab.
        </Empty>
      ) : null}
      {(d.channels || []).map((c: any, i: number) => {
        const good = ok(c.io_running) && ok(c.sql_running);
        return (
          <Card key={i} title={<>Receiving from {c.source} {c.channel && <span className="muted">channel {c.channel}</span>} <Badge tone={good ? 'good' : 'critical'}>{good ? 'running' : 'stopped'}</Badge></>}>
            <div className="stats">
              <div className="stat"><div className="stat-label">Receiving</div><div className="stat-value">{c.io_running ?? '—'}</div></div>
              <div className="stat"><div className="stat-label">Applying</div><div className="stat-value">{c.sql_running ?? '—'}</div></div>
              <div className="stat"><div className="stat-label">Lag</div><div className="stat-value">{c.lag_sec == null ? (good ? 'caught up' : '—') : duration(c.lag_sec)}</div></div>
            </div>
            {c.state && <p className="small"><span className="muted">State:</span> {c.state}</p>}
            {c.last_io_error && <Notice tone="error">{c.last_io_error}</Notice>}
            {c.last_sql_error && <Notice tone="error">{c.last_sql_error}</Notice>}
            {c.executed_gtid && <p className="small muted">Executed GTIDs: <code>{c.executed_gtid}</code></p>}
          </Card>
        );
      })}
      {(d.replicas || []).length > 0 && (
        <Card title={`Connected replicas (${d.replicas.length})`}>
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>Replica</th><th>State</th><th>Sync</th><th className="num">Lag</th><th className="num">Behind</th></tr></thead>
            <tbody>{d.replicas.map((r: any, i: number) => (
              <tr key={i}><td>{r.name && r.name !== r.client ? `${r.name} (${r.client})` : r.client}</td><td>{r.state || '—'}</td><td>{r.sync_state || r.health || '—'}</td>
                <td className="num">{r.lag_sec == null ? '—' : duration(r.lag_sec)}</td><td className="num">{r.lag_bytes == null ? '—' : bytes(r.lag_bytes)}</td></tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}
      {(d.slots || []).length > 0 && (
        <Card title="Replication slots">
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>Slot</th><th>Type</th><th>Active</th><th className="num">WAL held</th></tr></thead>
            <tbody>{d.slots.map((s: any) => (
              <tr key={s.name}><td>{s.name}</td><td>{s.type}</td><td>{s.active ? <Badge tone="good">yes</Badge> : <Badge tone="warning">no</Badge>}</td>
                <td className="num">{bytes(s.retained_bytes)}</td></tr>
            ))}</tbody>
          </table></div>
          <p className="muted small">An inactive slot keeps WAL on disk until it's used again or dropped; an alert is sent above 5 GB.</p>
        </Card>
      )}
    </div>
  );
}
