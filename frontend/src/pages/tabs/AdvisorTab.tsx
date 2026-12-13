/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, Bot, CheckCircle2, CircleSlash, FlaskConical, Lightbulb, Play, Trash2 } from 'lucide-react';
import { api, post, Server } from '../../api';
import { ShareBar } from '../../components/charts';
import { Badge, Card, CodeBlock, Empty, Notice, Segmented, SeverityBadge, Spinner, Stat } from '../../components/ui';
import { ago, bytes, ms, num } from '../../format';
import { go } from '../../App';

type Filter = 'all' | 'high' | 'validated';

export default function AdvisorTab({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<Filter>('all');

  const load = useCallback(() => api(`/servers/${server.id}/index-advice`).then((d) => { setData(d); setError(''); }).catch((e) => setError(e.message)), [server.id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!data?.running) return;
    const t = window.setInterval(load, 3000);
    return () => window.clearInterval(t);
  }, [data?.running, load]);

  async function run(useAi: boolean) {
    try { await post(`/servers/${server.id}/advisor/run`, { use_ai: useAi }); load(); } catch (e: any) { setError(e.message); }
  }

  const res = data?.result;
  const recs: any[] = (res?.recommendations || []).filter((r: any) =>
    filter === 'all' || (filter === 'high' && r.impact === 'high') || (filter === 'validated' && ['improved', 'evidence'].includes(r.validation?.status)));

  return (
    <div className="stack">
      <div className="toolbar">
        <div>
          <h3>Index Advisor</h3>
          <div className="muted small">
            {data?.running ? 'Analysis running…' : res ? `Last analysis ${ago(data.created_at)} over the last ${res.window_days} days of workload` : 'No analysis yet'}
          </div>
        </div>
        <div className="row-gap">
          <button className="secondary" onClick={() => run(false)} disabled={data?.running}>{data?.running ? <Spinner /> : <Play size={16} />}Analyze</button>
          <button className="ai-btn" onClick={() => data?.ai_available ? run(true) : go('/settings/ai')} disabled={data?.running}
            title={data?.ai_available ? 'Analyze, then have AI review and extend the suggestions' : 'Add an AI key in Settings first'}>
            <Bot size={16} />Analyze with AI
          </button>
        </div>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {data?.last_error && <Notice tone="error">Last run failed: {data.last_error}</Notice>}

      {!res && !data?.running && (
        <Empty icon={<Lightbulb />} title="Find missing indexes">
          The advisor reads the workload collected from this server, works out which columns each query filters, joins and sorts on,
          and suggests the indexes that would cover the most query time. Analysis also runs automatically once a day.
        </Empty>
      )}

      {res && (
        <>
          <div className="stats">
            <Stat label="Index suggestions" value={res.recommendations.length} sub={`${res.recommendations.filter((r: any) => r.impact === 'high').length} high impact`} />
            <Stat label="Indexes to review" value={res.index_cleanup.length} sub="unused or redundant" />
            <Stat label="Query patterns analysed" value={`${res.workload.parsed} / ${res.workload.patterns}`} sub={`${ms(res.workload.total_ms)} of query time`} />
            <Stat label="Validation" value={res.capabilities.hypopg ? 'hypopg what-if' : res.capabilities.explain ? 'EXPLAIN' : 'not available'}
              sub={res.capabilities.explain_error ? 'connection failed' : server.db_type === 'postgresql' && !res.capabilities.hypopg ? 'install hypopg for cost estimates' : undefined} />
          </div>

          {res.ai?.used && (
            <div className="ai-panel">
              <div className="ai-title"><Bot size={16} /> AI review</div>
              <p>{res.ai.summary}</p>
              {res.ai.warnings?.length > 0 && <ul>{res.ai.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>}
              {res.ai.discarded?.length > 0 && (
                <details>
                  <summary className="small">{res.ai.discarded.length} AI suggestion{res.ai.discarded.length === 1 ? '' : 's'} discarded: failed the check against the queries</summary>
                  <ul className="small">
                    {res.ai.discarded.map((d: any, i: number) => (
                      <li key={i}><b>{d.table}</b> ({(d.columns || []).join(', ')}): {d.reason}</li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          )}
          {res.ai?.error && <Notice tone="error">AI review failed: {res.ai.error}</Notice>}

          <div className="toolbar">
            <h3>Suggested indexes</h3>
            <Segmented options={[{ value: 'all' as Filter, label: 'All' }, { value: 'high' as Filter, label: 'High impact' }, { value: 'validated' as Filter, label: 'Planner-backed' }]}
              value={filter} onChange={setFilter} />
          </div>
          {recs.length === 0 && <div className="muted">No index suggestions{filter !== 'all' ? ' in this filter' : ''}. Existing indexes already cover the analysed workload.</div>}
          {recs.map((r) => <Recommendation key={r.id} r={r} engine={server.db_type} />)}

          {res.index_cleanup.length > 0 && (
            <Card title={<><Trash2 size={16} /> Existing indexes to review</>}>
              <p className="muted small">Every index slows writes and takes space. Test before dropping: {server.db_type === 'mysql'
                ? 'make the index INVISIBLE first; if nothing slows down for a full business cycle, drop it.'
                : 'statistics are per server, so check replicas and infrequent jobs (month-end, reports) first.'}</p>
              <div className="stack">
                {res.index_cleanup.map((c: any) => (
                  <details key={`${c.table}.${c.index}`} className="cleanup">
                    <summary>
                      <Badge tone={c.type === 'drop_redundant' ? 'serious' : 'warning'}>{c.type === 'drop_redundant' ? 'redundant' : 'unused'}</Badge>
                      <b>{c.index}</b> <span className="muted">on {c.schema}.{c.table} ({c.columns.join(', ')})</span>
                      {c.size_bytes ? <span className="muted small"> · {bytes(c.size_bytes)}</span> : null}
                      <Badge>{c.confidence} confidence</Badge>
                    </summary>
                    <p>{c.detail}</p>
                    {c.ai_comment && <p className="ai-note"><Bot size={14} /> {c.ai_comment}</p>}
                    {c.test_sql && <CodeBlock code={c.test_sql} label="1. Test first (reversible)" />}
                    <CodeBlock code={c.ddl} label={c.test_sql ? '2. Drop' : 'Drop'} />
                    {c.rollback_ddl && <CodeBlock code={c.rollback_ddl} label="Rollback (recreate)" />}
                  </details>
                ))}
              </div>
            </Card>
          )}

          {res.insights.length > 0 && (
            <Card title="Other findings">
              <ul className="list">
                {res.insights.map((i: any, k: number) => (
                  <li key={k} className="list-row">
                    {i.source === 'ai' ? <Badge tone="ai"><Bot size={12} />AI</Badge> : <SeverityBadge severity={i.severity} />}
                    <div className="grow"><b>{i.title}</b><div className="muted small">{i.detail}</div></div>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {Object.keys(res.workload.skipped || {}).length > 0 && (
            <p className="muted small">Not analysed: {Object.entries(res.workload.skipped).map(([k, v]) => `${v} ${k}`).join(', ')}.
              {res.workload.skipped.truncated ? ' MySQL truncates long digests: raise performance_schema_max_digest_length to analyse them.' : ''}</p>
          )}
        </>
      )}
    </div>
  );
}

function ValidationBadge({ v }: { v: any }) {
  if (!v) return null;
  const map: Record<string, [any, any, string]> = {
    improved: ['good', <CheckCircle2 size={13} />, 'planner: faster'],
    evidence: ['accent', <FlaskConical size={13} />, 'plan shows full scan'],
    marginal: ['neutral', <FlaskConical size={13} />, 'planner: small gain'],
    not_used: ['warning', <CircleSlash size={13} />, 'planner would not use it'],
    no_evidence: ['neutral', <FlaskConical size={13} />, 'no scan seen'],
    skipped: ['neutral', null, 'not validated'],
    error: ['warning', <AlertTriangle size={13} />, 'validation failed'],
  };
  const [tone, icon, label] = map[v.status] || map.skipped;
  return <Badge tone={tone} title={v.summary}>{icon}{label}</Badge>;
}

function Recommendation({ r, engine }: { r: any; engine: string }) {
  const sourceLabel = r.source === 'ai' ? 'AI' : r.source === 'heuristic+ai' ? 'Rules + AI' : 'Rules';
  return (
    <Card className="rec">
      <div className="rec-head">
        <div className="grow">
          <div className="rec-title">
            {r.type === 'replace' ? 'Widen index' : 'Add index'} on <b>{r.schema}.{r.table}</b>
            <span className="rec-cols">({r.columns.map((c: string) => c + (r.desc_columns?.includes(c) ? ' DESC' : '')).join(', ')})</span>
            {r.include?.length > 0 && engine !== 'mysql' && <span className="muted"> INCLUDE ({r.include.join(', ')})</span>}
          </div>
          <div className="row-gap small">
            <Badge tone={r.impact === 'high' ? 'critical' : r.impact === 'medium' ? 'warning' : 'neutral'}>{r.impact} impact</Badge>
            <Badge tone={r.source === 'heuristic' ? 'neutral' : 'ai'}>{r.source !== 'heuristic' && <Bot size={12} />}{sourceLabel}</Badge>
            <ValidationBadge v={r.validation} />
            {r.ai_verdict === 'reject' && <Badge tone="warning"><Bot size={12} />AI disagrees</Badge>}
            <span className="muted">{num(r.table_rows, 0)} rows · {r.table_indexes} existing indexes</span>
          </div>
        </div>
        <div className="rec-share">
          <div className="muted small">Share of query time</div>
          <ShareBar pct={r.workload_share_pct} />
          <b>{r.workload_share_pct.toFixed(1)}%</b>
        </div>
      </div>
      {r.validation?.summary && r.validation.status !== 'skipped' && <p className="small">{r.validation.summary}</p>}
      <CodeBlock code={r.ddl} label="Create" />
      <ul className="reasons">{r.reasons.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul>
      {r.warnings?.length > 0 && <ul className="warnings">{r.warnings.map((x: string, i: number) => <li key={i}><AlertTriangle size={13} /> {x}</li>)}</ul>}
      {r.ai_comment && <p className="ai-note"><Bot size={14} /> {r.ai_comment}</p>}
      {r.ai_alternative && <CodeBlock code={r.ai_alternative} label="AI's alternative column order" />}
      <details>
        <summary>{r.queries?.length || 0} supporting quer{r.queries?.length === 1 ? 'y' : 'ies'} · rollback</summary>
        <CodeBlock code={r.rollback_ddl} label="Rollback" />
        {(r.queries || []).map((q: any) => (
          <div key={q.qkey} className="support-q">
            <div className="small muted">{num(q.calls, 0)} calls · {ms(q.total_ms)} total · {ms(q.mean_ms)} mean {q.how && `· ${q.how}`}{q.source === 'log_import' && ' · from imported log'}</div>
            <pre className="sql-inline">{q.text}</pre>
          </div>
        ))}
        {r.validation?.details?.length > 0 && (
          <div className="small muted">
            {r.validation.details.map((d: any, i: number) => (
              <div key={i}>Plan check: {d.plan_before || d.message}{d.cost_before != null && ` · cost ${num(d.cost_before)}`}{d.cost_after != null && ` → ${num(d.cost_after)}`}{d.improvement_pct != null && ` (${d.improvement_pct}% lower)`}</div>
            ))}
          </div>
        )}
      </details>
    </Card>
  );
}
