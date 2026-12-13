/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, Gauge, Hourglass, Minus } from 'lucide-react';
import { api, Server } from '../../api';
import { Badge, Card, CodeBlock, Empty, Notice, Stat } from '../../components/ui';
import { ago, ms, num, time } from '../../format';

const STATUS: Record<string, { tone: any; label: string; icon: any }> = {
  improved: { tone: 'good', label: 'Faster', icon: <ArrowDownRight size={13} /> },
  worse: { tone: 'critical', label: 'Slower', icon: <ArrowUpRight size={13} /> },
  no_change: { tone: 'neutral', label: 'No clear change', icon: <Minus size={13} /> },
  measuring: { tone: 'accent', label: 'Measuring', icon: <Hourglass size={13} /> },
  no_baseline: { tone: 'neutral', label: 'No earlier data', icon: <Minus size={13} /> },
};

const pct = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(0)}%`);

export default function ImpactTab({ server }: { server: Server }) {
  const [items, setItems] = useState<any[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { api(`/servers/${server.id}/impact`).then((d) => setItems(d.items)).catch((e) => setError(e.message)); }, [server.id]);

  if (error) return <Notice tone="error">{error}</Notice>;
  if (!items) return <div className="muted">Loading…</div>;
  return (
    <div className="stack">
      <div>
        <h3>Index impact</h3>
        <p className="muted small">
          When a new index appears on this server (from the Index Advisor or created by anyone), the app compares the affected queries'
          speed in the 7 days before with the time since. The schema is re-read every few hours; use <b>Schema → Refresh</b> after
          creating an index to start measuring sooner.
        </p>
      </div>
      {items.length === 0 && (
        <Card><Empty icon={<Gauge />} title="No new indexes detected yet">
          Create a suggested index from the Index Advisor, then come back here to see how much faster the queries became.
        </Empty></Card>
      )}
      {items.map((it) => {
        const s = STATUS[it.status] || STATUS.no_change;
        return (
          <Card key={it.id} title={<>
            <code>{it.schema}.{it.table}</code> · <code>{it.index}</code> ({it.columns.join(', ')})
            <Badge tone={s.tone}>{s.icon}{s.label}</Badge>
            {it.suggestion && <Badge tone="accent">from Index Advisor</Badge>}
          </>}>
            <div className="muted small">Created {it.created_between[0] ? <>between {time(it.created_between[0], true)} and </> : 'before '}{time(it.created_between[1], true)} (detected {ago(it.detected_at)}).
              {it.status === 'measuring' && ' Waiting for at least an hour and 20 executions after the change.'}</div>
            <div className="stats" style={{ marginTop: 12 }}>
              <Stat label="Mean time before" value={ms(it.before.mean_ms)} sub={`${num(it.before.calls, 0)} calls`} />
              <Stat label="Mean time after" value={ms(it.after.mean_ms)} sub={`${num(it.after.calls, 0)} calls`} />
              <Stat label="Change" value={pct(it.change_pct)} sub="per execution" />
              <Stat label="Query time per hour" value={`${ms(it.before.ms_per_hour)} → ${ms(it.after.ms_per_hour)}`} sub="all affected queries" />
            </div>
            {it.suggestion && <p className="small muted">Suggested {ago(it.suggestion.suggested_at)}, expected to affect {num(it.suggestion.workload_share_pct)}% of query time.</p>}
            {it.queries.length > 0 && (
              <details>
                <summary>{it.queries.length} affected query pattern(s)</summary>
                <div className="tablewrap">
                  <table className="table compact">
                    <thead><tr><th>Query</th><th className="num">Before</th><th className="num">After</th><th className="num">Change</th></tr></thead>
                    <tbody>{it.queries.map((q: any) => (
                      <tr key={q.qkey}><td className="sql-cell"><code>{q.text}</code></td><td className="num">{ms(q.before_mean_ms)}</td>
                        <td className="num">{ms(q.after_mean_ms)}</td><td className="num">{pct(q.change_pct)}</td></tr>
                    ))}</tbody>
                  </table>
                </div>
              </details>
            )}
            {it.suggestion?.ddl && <details><summary>Original suggestion</summary><CodeBlock code={it.suggestion.ddl} /></details>}
          </Card>
        );
      })}
    </div>
  );
}
