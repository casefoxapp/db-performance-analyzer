/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Lock } from 'lucide-react';
import { api, Server } from '../../api';
import { Badge, Card, CodeBlock, Empty, Notice, Segmented, Stat } from '../../components/ui';
import { ago, duration, time } from '../../format';

export default function LocksTab({ server }: { server: Server }) {
  const [days, setDays] = useState(7);
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<number | null>(null);
  useEffect(() => { setD(null); api(`/servers/${server.id}/locks?days=${days}`).then(setD).catch((e) => setError(e.message)); }, [server.id, days]);
  if (error) return <Notice tone="error">{error}</Notice>;
  if (!d) return <div className="muted">Loading…</div>;
  const longest = Math.max(0, ...d.blocking.map((b: any) => b.wait_sec || 0));
  const maxDay = Math.max(1, ...d.per_day.map((p: any) => p.blocking + p.deadlocks));
  return (
    <div className="stack">
      <div className="toolbar"><h3>Blocking and deadlocks</h3>
        <Segmented options={[{ value: 1, label: '24 h' }, { value: 7, label: '7 d' }, { value: 30, label: '30 d' }]} value={days} onChange={setDays} /></div>
      <div className="stats">
        <Stat label="Lock waits recorded" value={d.blocking.length} sub="sessions blocked by another session" />
        <Stat label="Longest wait" value={longest ? duration(longest) : '—'} />
        <Stat label="Deadlocks" value={d.deadlocks.length} />
      </div>
      {d.per_day.length > 1 && (
        <Card title="Per day">
          <div className="daybars">
            {d.per_day.map((p: any) => (
              <div key={p.day} className="daybar" title={`${p.day}: ${p.blocking} lock waits, ${p.deadlocks} deadlocks`}>
                <div className="daybar-stack" style={{ height: `${(100 * (p.blocking + p.deadlocks)) / maxDay}%` }}>
                  <div className="seg-dead" style={{ flex: p.deadlocks }} /><div className="seg-block" style={{ flex: p.blocking }} />
                </div>
                <small>{p.day.slice(5)}</small>
              </div>
            ))}
          </div>
          <div className="legend small"><span className="sw seg-block" /> lock waits <span className="sw seg-dead" /> deadlocks</div>
        </Card>
      )}
      <Card title="Who blocks most">
        {d.top_blockers.length === 0 ? <Empty icon={<Lock />} title="No blocking recorded">
          Lock waits are recorded at each collection while they last; a wait shorter than the collection interval may not be seen.</Empty> : (
          <ul className="list">
            {d.top_blockers.map((t: any, i: number) => (
              <li key={i} className="list-row">
                <Badge tone="warning">{t.episodes}×</Badge>
                <div className="grow"><pre className="sql-inline">{t.blocking_query}</pre>
                  <span className="muted small">longest wait {duration(t.max_wait_sec)} · last {ago(t.last_seen)}</span></div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Deadlocks">
        {d.deadlocks.length === 0 ? <div className="muted">None in this period.</div> : (
          <ul className="list">
            {d.deadlocks.map((x: any) => (
              <li key={x.id} className="list-row column">
                <div className="row-gap clickable" onClick={() => setOpen(open === x.id ? null : x.id)}>
                  <Badge tone="critical">deadlock</Badge><b>{time(x.first_seen, true)}</b>
                  {x.detail?.server_time && <span className="muted small">server time {x.detail.server_time}</span>}
                </div>
                {x.victim_query && <div className="small"><span className="muted">Rolled back:</span><pre className="sql-inline">{x.victim_query}</pre></div>}
                {x.other_query && <div className="small"><span className="muted">Other transaction:</span><pre className="sql-inline">{x.other_query}</pre></div>}
                {x.detail?.note && <div className="muted small">{x.detail.note}</div>}
                {open === x.id && x.detail?.raw && <CodeBlock code={x.detail.raw} label="Deadlock report" />}
                {x.detail?.raw && open !== x.id && <button type="button" className="link small" onClick={() => setOpen(x.id)}>Show the full report</button>}
              </li>
            ))}
          </ul>
        )}
        <p className="muted small">{server.db_type === 'mysql' ? 'From InnoDB\'s latest deadlock report (needs the PROCESS privilege).'
          : server.db_type === 'sqlserver' ? 'From the built-in system_health Extended Events session.'
            : 'PostgreSQL only counts deadlocks; upload the server log on the Queries tab to see both statements (set log_lock_waits = on).'}</p>
      </Card>
      <Card title="Lock waits">
        {d.blocking.length === 0 ? <div className="muted">None in this period.</div> : (
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>When</th><th className="num">Wait</th><th>Waiting statement</th><th>Blocking statement</th></tr></thead>
            <tbody>{d.blocking.slice(0, 100).map((b: any) => (
              <tr key={b.id}><td className="nowrap">{time(b.first_seen, true)}</td><td className="num">{duration(b.wait_sec)}</td>
                <td><code className="clip">{b.waiting_query || '—'}</code></td><td><code className="clip">{b.blocking_query || '(idle in transaction)'}</code></td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  );
}
