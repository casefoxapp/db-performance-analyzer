/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Lock, Pause, Play } from 'lucide-react';
import { api, Server } from '../../api';
import { Card, Empty, Notice } from '../../components/ui';
import { duration } from '../../format';

export default function ActivityTab({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState('');
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (paused) return;
    let live = true;
    const load = () => api(`/servers/${server.id}/activity`).then((d) => live && (setData(d), setError(''))).catch((e) => live && setError(e.message));
    load();
    const t = window.setInterval(load, 5000);
    return () => { live = false; window.clearInterval(t); };
  }, [server.id, paused]);

  return (
    <div className="stack">
      <div className="toolbar">
        <div className="muted small">Live view straight from the server, refreshed every 5 seconds. Read only: nothing here can end a session.</div>
        <button className="secondary" onClick={() => setPaused(!paused)}>{paused ? <Play size={16} /> : <Pause size={16} />}{paused ? 'Resume' : 'Pause'}</button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {data && (
        <>
          <Card title={<><Lock size={16} /> Lock waits ({data.lock_waits.length})</>}>
            {data.lock_waits.length === 0 ? <div className="muted">No session is waiting on a lock.</div> : (
              <div className="tablewrap"><table className="table">
                <thead><tr><th>Waiting</th><th>Waiting query</th><th>Blocked by</th><th>Blocking query</th><th className="num">Waited</th></tr></thead>
                <tbody>{data.lock_waits.map((w: any, i: number) => (
                  <tr key={i}><td>{w.waiting_id}</td><td className="sql-cell"><code>{w.waiting_query}</code></td><td>{w.blocking_id}{w.blocking_state ? ` (${w.blocking_state})` : ''}</td>
                    <td className="sql-cell"><code>{w.blocking_query || '(idle in transaction)'}</code></td><td className="num">{duration(w.wait_seconds)}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </Card>
          <Card title={`Active sessions (${data.sessions.length})`}>
            {data.sessions.length === 0 ? <Empty title="Nothing running right now" /> : (
              <div className="tablewrap"><table className="table">
                <thead><tr><th>Id</th><th>User</th><th>Database</th><th>State</th><th className="num">Running</th><th>Query</th></tr></thead>
                <tbody>{data.sessions.map((s: any) => (
                  <tr key={s.id}><td>{s.id}</td><td>{s.user}<div className="muted small">{s.client}</div></td><td>{s.db}</td>
                    <td>{s.state || s.command}{s.wait_event ? <div className="muted small">waiting: {s.wait_event_type}/{s.wait_event}</div> : null}</td>
                    <td className="num">{duration(s.seconds)}</td><td className="sql-cell"><code>{s.query}</code></td></tr>
                ))}</tbody>
              </table></div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
