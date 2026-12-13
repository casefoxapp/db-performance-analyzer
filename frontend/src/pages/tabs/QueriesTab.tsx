/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { Fragment, useEffect, useState } from 'react';
import { Bot, ListTree, Search } from 'lucide-react';
import { api, post, Server } from '../../api';
import { LineChart, ShareBar } from '../../components/charts';
import { Badge, Card, CodeBlock, Empty, Notice, Segmented, Spinner } from '../../components/ui';
import { ms, num } from '../../format';

const RANGES = [{ value: 1, label: '1 h' }, { value: 24, label: '24 h' }, { value: 168, label: '7 d' }];

export default function QueriesTab({ server }: { server: Server }) {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<any>(null);
  const [filter, setFilter] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    setData(null);
    api(`/servers/${server.id}/queries?hours=${hours}`).then(setData).catch((e) => setError(e.message));
  }, [server.id, hours]);

  if (error) return <Notice tone="error">{error}</Notice>;
  const rows: any[] = (data?.queries || []).filter((q: any) => !filter || (q.query_text || '').toLowerCase().includes(filter.toLowerCase()));

  return (
    <div className="stack">
      <div className="toolbar">
        <div className="search"><Search size={16} /><input placeholder="Filter query text" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
        <Segmented options={RANGES} value={hours} onChange={setHours} />
      </div>
      {!data ? <div className="muted">Loading…</div> : !rows.length ? (
        <Empty icon={<ListTree />} title="No queries in this window">Query statistics appear after the second collection.</Empty>
      ) : (
        <Card>
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>Query</th><th className="num">Calls</th><th className="num">Total time</th><th className="num">Mean</th>
                <th>Share of time</th><th className="num">Rows read / call</th><th className="num">Rows out / call</th></tr></thead>
              <tbody>
                {rows.map((q) => (
                  <Fragment key={q.qkey}>
                    <tr className={`clickable ${open === q.qkey ? 'open' : ''}`} onClick={() => setOpen(open === q.qkey ? null : q.qkey)}>
                      <td className="sql-cell">
                        <code>{(q.query_text || '').slice(0, 220)}</code>
                        <div className="row-gap small">
                          {q.schema_name && <Badge>{q.schema_name}</Badge>}
                          {q.no_index_used > 0 && <Badge tone="warning" title="MySQL reported that no index was used">no index used</Badge>}
                        </div>
                      </td>
                      <td className="num">{num(q.calls, 0)}</td>
                      <td className="num">{ms(q.total_ms)}</td>
                      <td className="num">{ms(q.mean_ms)}</td>
                      <td><ShareBar pct={q.share_pct} /><span className="small muted">{q.share_pct.toFixed(1)}%</span></td>
                      <td className="num">{q.rows_examined_per_call == null ? '—' : num(q.rows_examined_per_call)}</td>
                      <td className="num">{q.rows_returned_per_call == null ? '—' : num(q.rows_returned_per_call)}</td>
                    </tr>
                    {open === q.qkey && <tr className="detail-row"><td colSpan={7}><QueryDetail server={server} q={q} hours={hours} /></td></tr>}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}

function QueryDetail({ server, q, hours }: { server: Server; q: any; hours: number }) {
  const [hist, setHist] = useState<any>(null);
  const [plan, setPlan] = useState<any>(null);
  const [busy, setBusy] = useState<'' | 'plan' | 'ai'>('');

  useEffect(() => {
    api(`/servers/${server.id}/queries/history?hours=${hours}&qkey=${encodeURIComponent(q.qkey)}`).then(setHist).catch(() => setHist({ points: [] }));
  }, [server.id, q.qkey, hours]);

  async function explain(useAi: boolean) {
    setBusy(useAi ? 'ai' : 'plan');
    try { setPlan(await post(`/servers/${server.id}/queries/explain`, { qkey: q.qkey, use_ai: useAi })); }
    catch (e: any) { setPlan({ plan_error: e.message }); } finally { setBusy(''); }
  }

  const pts = (hist?.points || []).map((p: any) => ({ t: p.collected_at, v: p.calls ? p.total_ms / p.calls : null }));
  const calls = (hist?.points || []).map((p: any) => ({ t: p.collected_at, v: p.calls }));
  return (
    <div className="query-detail">
      <CodeBlock code={q.query_text || ''} label="Normalized query" />
      <div className="chart-grid two">
        <div><div className="muted small">Mean time per call</div><LineChart unit="ms" points={pts} height={130} /></div>
        <div><div className="muted small">Calls per collection</div><LineChart unit="" points={calls} height={130} /></div>
      </div>
      <div className="row-gap">
        <button className="secondary" onClick={() => explain(false)} disabled={!!busy}>{busy === 'plan' ? <Spinner /> : <ListTree size={16} />}Show plan</button>
        <button className="ai-btn" onClick={() => explain(true)} disabled={!!busy}>{busy === 'ai' ? <Spinner /> : <Bot size={16} />}Explain with AI</button>
      </div>
      {plan && (
        <div className="stack">
          {plan.plan_error && <Notice tone="info">{plan.plan_error}</Notice>}
          {plan.ai_error && <Notice tone="error">{plan.ai_error}</Notice>}
          {plan.ai && (
            <div className="ai-panel">
              <div className="ai-title"><Bot size={16} /> AI explanation</div>
              <p>{plan.ai.summary}</p>
              {plan.ai.problems?.length > 0 && <ul>{plan.ai.problems.map((p: string, i: number) => <li key={i}>{p}</li>)}</ul>}
              {plan.ai.rewrite && <CodeBlock code={plan.ai.rewrite} label="Suggested rewrite" />}
              {plan.ai.indexes?.length > 0 && <CodeBlock code={plan.ai.indexes.join('\n')} label="Index ideas (check them in Index Advisor before using)" />}
              {plan.ai.notes?.length > 0 && <ul className="muted">{plan.ai.notes.map((p: string, i: number) => <li key={i}>{p}</li>)}</ul>}
            </div>
          )}
          {plan.plan && <details><summary>Execution plan (JSON)</summary><CodeBlock code={JSON.stringify(plan.plan, null, 2)} /></details>}
        </div>
      )}
    </div>
  );
}
