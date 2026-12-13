/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Bot, GitCompare, History, PenLine, Settings2 } from 'lucide-react';
import { api, post, Server } from '../../api';
import { Badge, Card, CodeBlock, Empty, Markdown, Notice, SeverityBadge, Spinner } from '../../components/ui';
import { ago, engineLabel, ms, num, time } from '../../format';
import { go } from '../../App';

export default function TuningTab({ server }: { server: Server }) {
  return (
    <div className="stack">
      <ConfigAdvice server={server} />
      <ConfigChanges server={server} />
      <CompareSettings server={server} />
      <Rewrites server={server} />
    </div>
  );
}

function ConfigAdvice({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState('');
  const [ai, setAi] = useState<any>(null);
  const [aiBusy, setAiBusy] = useState(false);
  useEffect(() => { api(`/servers/${server.id}/config-advice`).then(setData).catch((e) => setError(e.message)); }, [server.id]);

  async function review() {
    setAiBusy(true); setError('');
    try { setAi(await post(`/servers/${server.id}/config-advice/ai`)); } catch (e: any) { setError(e.message); } finally { setAiBusy(false); }
  }
  const reviews: Record<string, any> = Object.fromEntries((ai?.reviews || []).map((r: any) => [r.key, r]));

  return (
    <Card title={<><Settings2 size={18} />Configuration advisor</>}
          actions={<button className="ai-btn admin-only" onClick={review} disabled={aiBusy || !data}>{aiBusy ? <Spinner /> : <Bot size={16} />}Review with AI</button>}>
      <p className="muted small">Settings compared with what this server did over the last 24 hours and the size of its data.
        Nothing is changed automatically; apply a change in a quiet period and watch the Health tab afterwards.</p>
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      {!data ? <div className="muted">Loading…</div> : data.findings.length === 0 ? (
        <Empty title={data.samples_last_day < 10 ? 'Not enough history yet' : 'No configuration problems found'}>
          {data.samples_last_day < 10 ? 'The advisor needs a few hours of collected data.' : 'The settings fit what the server has been doing.'}
        </Empty>
      ) : (
        <div className="stack">
          {data.findings.map((f: any) => (
            <div key={f.key + f.title} className="finding">
              <div className="row-gap"><SeverityBadge severity={f.severity} /><b>{f.title}</b><code className="muted">{f.key}</code>
                {f.restart && <Badge tone="warning">needs restart</Badge>}</div>
              <p className="small">{f.reason}</p>
              <div className="small">Current: <code>{String(f.current ?? '—')}</code>{f.recommended && <> → suggested: <code>{f.recommended}</code></>}</div>
              {reviews[f.key] && <div className="ai-note"><Bot size={14} /><span><b>AI {reviews[f.key].verdict}:</b> {reviews[f.key].comment}</span></div>}
              {f.sql && <CodeBlock label="Apply now" code={f.sql} />}
              {f.config_line && <CodeBlock label={server.db_type === 'mysql' ? 'my.cnf (keeps it after restart)' : 'postgresql.conf'} code={f.config_line} />}
            </div>
          ))}
        </div>
      )}
      {ai && (
        <div className="ai-panel" style={{ marginTop: 14 }}>
          <div className="ai-title"><Bot size={16} />AI review</div>
          <Markdown text={ai.summary || ''} />
          {(ai.additional || []).length > 0 && <>
            <h4>Also worth considering</h4>
            <ul>{ai.additional.map((a: any, i: number) => (
              <li key={i}><code>{a.setting}</code>: {a.current} → <b>{a.recommended}</b> ({a.risk} risk). {a.reason}</li>
            ))}</ul>
          </>}
        </div>
      )}
      {data && data.settings.length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary>All monitored settings ({data.settings.length})</summary>
          <table className="table compact"><tbody>{data.settings.map((s: any) => <tr key={s.name}><td><code>{s.name}</code></td><td>{s.value}</td></tr>)}</tbody></table>
        </details>
      )}
    </Card>
  );
}

function Rewrites({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState('');
  const [ai, setAi] = useState<Record<string, any>>({});
  const [busy, setBusy] = useState('');
  useEffect(() => { api(`/servers/${server.id}/rewrites`).then(setData).catch((e) => setError(e.message)); }, [server.id]);

  async function askAi(qkey: string) {
    setBusy(qkey);
    try {
      const r = await post(`/servers/${server.id}/queries/explain`, { qkey, use_ai: true });
      setAi((a) => ({ ...a, [qkey]: r.ai ? r.ai : { error: r.ai_error } }));
    } catch (e: any) { setAi((a) => ({ ...a, [qkey]: { error: e.message } })); } finally { setBusy(''); }
  }

  return (
    <Card title={<><PenLine size={18} />Query rewrite suggestions</>}>
      <p className="muted small">Statements an index alone can't fix: functions on columns, wildcard searches, deep OFFSET paging,
        ORDER BY RAND(), NOT IN subqueries, huge result sets and probable N+1 loops. Updated with every Index Advisor run
        {data?.created_at && <> (last {ago(data.created_at)})</>}.</p>
      {error && <Notice tone="error">{error}</Notice>}
      {!data ? <div className="muted">Loading…</div> : !data.has_run ? (
        <Empty title="No analysis yet">Run the <button className="link" onClick={() => go(`/servers/${server.id}/advisor`)}>Index Advisor</button> to find rewrite opportunities.</Empty>
      ) : data.rewrites === null || data.rewrites === undefined ? (
        <Empty title="Run the Index Advisor again">This analysis was made by an older version. A new run adds rewrite suggestions.</Empty>
      ) : data.rewrites.length === 0 ? (
        <Empty title="Nothing to rewrite">No problem patterns among the queries that matter.</Empty>
      ) : (
        <div className="stack">
          {data.rewrites.map((r: any, i: number) => (
            <div key={r.qkey + r.kind + i} className="finding">
              <div className="row-gap"><SeverityBadge severity={r.severity} /><b>{r.title}</b>
                <span className="muted small">{num(r.share_pct)}% of query time · {num(r.calls, 0)} calls · mean {ms(r.mean_ms)}</span></div>
              <pre className="sql-inline">{r.text}</pre>
              <p className="small">{r.detail}</p>
              <p className="small"><b>Fix:</b> {r.fix}</p>
              {r.index_ddl && <CodeBlock label="Index that supports the current query" code={r.index_ddl} />}
              <button className="ghost admin-only" onClick={() => askAi(r.qkey)} disabled={busy === r.qkey}>
                {busy === r.qkey ? <Spinner /> : <Bot size={15} />}Rewrite with AI</button>
              {ai[r.qkey] && (ai[r.qkey].error ? <Notice tone="error">{ai[r.qkey].error}</Notice> : (
                <div className="ai-panel">
                  <div className="ai-title"><Bot size={16} />AI suggestion</div>
                  <Markdown text={ai[r.qkey].summary || ''} />
                  {ai[r.qkey].rewrite && <CodeBlock label="Rewritten query" code={ai[r.qkey].rewrite} />}
                  {(ai[r.qkey].indexes || []).map((d: string, j: number) => <CodeBlock key={j} code={d} />)}
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function ConfigChanges({ server }: { server: Server }) {
  const [d, setD] = useState<any>(null);
  useEffect(() => { api(`/servers/${server.id}/config-changes`).then(setD).catch(() => setD(null)); }, [server.id]);
  if (!d) return null;
  return (
    <Card title={<><History size={18} />Settings changes</>}>
      <p className="muted small">All {d.settings_count || ''} server settings are checked every hour{d.snapshot_at ? ` (last copy kept ${ago(d.snapshot_at)})` : ''};
        every change is listed here and sent as an alert.</p>
      {d.changes.length === 0 ? <div className="muted">No changes in the last 90 days.</div> : (
        <div className="tablewrap"><table className="table compact">
          <thead><tr><th>Detected</th><th>Setting</th><th>Before</th><th>After</th></tr></thead>
          <tbody>{d.changes.map((c: any, i: number) => (
            <tr key={i}><td className="nowrap">{time(c.detected_at, true)}</td><td><code>{c.name}</code></td>
              <td><code className="clip">{c.old_value ?? '(not set)'}</code></td><td><code className="clip">{c.new_value ?? '(removed)'}</code></td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Card>
  );
}

function CompareSettings({ server }: { server: Server }) {
  const [servers, setServers] = useState<Server[]>([]);
  const [other, setOther] = useState<number | ''>('');
  const [all, setAll] = useState(false);
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  useEffect(() => { api<Server[]>('/servers').then((s) => setServers(s.filter((x) => x.id !== server.id))).catch(() => {}); }, [server.id]);
  useEffect(() => {
    if (!other) { setD(null); return; }
    api(`/config/compare?a=${server.id}&b=${other}&all=${all}`).then((x) => { setD(x); setError(''); }).catch((e) => setError(e.message));
  }, [server.id, other, all]);
  if (!servers.length) return null;
  return (
    <Card title={<><GitCompare size={18} />Compare settings with another server</>}>
      <div className="row-gap">
        <select value={other} onChange={(e) => setOther(e.target.value ? Number(e.target.value) : '')}>
          <option value="">Choose a server…</option>
          {servers.map((s) => <option key={s.id} value={s.id}>{s.name} ({engineLabel(s.db_type)}, {s.environment})</option>)}
        </select>
        <label className="check"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Show identical settings too</label>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {d && (
        <>
          <p className="muted small">{d.different} different, {d.same} identical.{!d.same_engine && ' The servers run different engines, so most settings only exist on one side.'}
            {(!d.a.captured_at || !d.b.captured_at) && ' One server has no settings copy yet (taken within an hour of collection).'}</p>
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>Setting</th><th>{d.a.name}</th><th>{d.b.name}</th></tr></thead>
            <tbody>{d.rows.map((r: any) => (
              <tr key={r.name} className={r.different ? 'row-diff' : ''}><td><code>{r.name}</code></td>
                <td><code className="clip">{r.a ?? '—'}</code></td><td><code className="clip">{r.b ?? '—'}</code></td></tr>
            ))}</tbody>
          </table></div>
        </>
      )}
    </Card>
  );
}