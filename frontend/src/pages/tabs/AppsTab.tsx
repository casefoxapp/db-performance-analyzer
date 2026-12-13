/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { Fragment, useEffect, useState } from 'react';
import { Boxes } from 'lucide-react';
import { api, Server } from '../../api';
import { ShareBar } from '../../components/charts';
import { Badge, Card, CodeBlock, Empty, Notice, Segmented } from '../../components/ui';
import { ms, num } from '../../format';

const HOW: Record<string, string> = { comment: 'SQL comment tag', rule: 'your rule', schema: 'by schema', none: 'no tag' };

export default function AppsTab({ server }: { server: Server }) {
  const [hours, setHours] = useState(24);
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { setD(null); api(`/servers/${server.id}/applications?hours=${hours}`).then(setD).catch((e) => setError(e.message)); }, [server.id, hours]);
  if (error) return <Notice tone="error">{error}</Notice>;
  if (!d) return <div className="muted">Loading…</div>;
  return (
    <div className="stack">
      <div className="toolbar"><h3>Workload by application</h3>
        <Segmented options={[{ value: 1, label: '1 h' }, { value: 24, label: '24 h' }, { value: 168, label: '7 d' }]} value={hours} onChange={setHours} /></div>
      {d.apps.length === 0 ? <Empty icon={<Boxes />} title="No workload yet" /> : (
        <Card>
          <div className="tablewrap"><table className="table">
            <thead><tr><th>Application</th><th>Share of database time</th><th className="num">Time</th><th className="num">Calls</th><th className="num">Avg</th><th className="num">Patterns</th></tr></thead>
            <tbody>{d.apps.map((a: any) => (
              <Fragment key={a.app}>
                <tr className="clickable" onClick={() => setOpen(open === a.app ? null : a.app)}>
                  <td><b>{a.app}</b> <Badge tone={a.how === 'comment' || a.how === 'rule' ? 'accent' : 'neutral'}>{HOW[a.how]}</Badge></td>
                  <td style={{ minWidth: 160 }}><ShareBar pct={a.share_pct} /> <span className="small muted">{a.share_pct.toFixed(1)}%</span></td>
                  <td className="num">{ms(a.total_ms)}</td><td className="num">{num(a.calls, 0)}</td><td className="num">{ms(a.mean_ms)}</td><td className="num">{a.patterns}</td>
                </tr>
                {open === a.app && (
                  <tr key={a.app + '-d'}><td colSpan={6}>
                    {a.details.length > 0 && <div className="small" style={{ marginBottom: 8 }}>{a.details.map((x: any) => <span key={x.detail} className="chip">{x.detail}: {ms(x.total_ms)}</span>)}</div>}
                    <ul className="list">{a.top.map((q: any) => (
                      <li key={q.qkey} className="list-row"><span className="small nowrap">{ms(q.total_ms)} · {num(q.calls, 0)} calls</span>
                        <div className="grow"><pre className="sql-inline">{q.query_text}</pre></div></li>
                    ))}</ul>
                  </td></tr>
                )}
              </Fragment>
            ))}</tbody>
          </table></div>
          <p className="muted small">{d.source === 'totals' ? 'Totals since the server\'s statistics were reset (no collection window yet).' : `Last ${hours} h.`} Click an application for its busiest queries.</p>
        </Card>
      )}
      <Card title="Tag your application's queries">
        <p className="muted small">Add a comment to the SQL your application sends; it's read from {server.db_type === 'mysql' ? 'MySQL\'s query samples (8.0.14+)' : 'the stored query text'}.
          Frameworks with <a href="https://google.github.io/sqlcommenter/" target="_blank" rel="noopener noreferrer">sqlcommenter</a> add one automatically.
          Without tags, queries are grouped by schema, or by the rules in this server's Settings tab.</p>
        <CodeBlock code={"/* app:billing */ SELECT ...\n/* application='checkout',controller='orders',route='/api/orders' */ SELECT ..."} />
      </Card>
    </div>
  );
}
