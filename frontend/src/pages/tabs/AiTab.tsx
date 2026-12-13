/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Bot, Send, Stethoscope } from 'lucide-react';
import { api, post, Server } from '../../api';
import { go } from '../../App';
import { Badge, Card, CodeBlock, Empty, Markdown, Notice, SeverityBadge, Spinner } from '../../components/ui';
import { ago } from '../../format';

const STARTERS = [
  'Is this server behaving normally compared with last week?',
  'What is causing lock waits or timeouts?',
  'Which queries should I optimise first, and how?',
  'Are any configuration settings holding performance back?',
];

export default function AiTab({ server }: { server: Server }) {
  const [settings, setSettings] = useState<any>(null);
  useEffect(() => { api('/settings/ai').then(setSettings).catch(() => setSettings({})); }, []);
  if (!settings) return <div className="muted">Loading…</div>;
  if (!settings.enabled || !settings.has_key && !String(settings.base_url || '').startsWith('http://')) {
    return (
      <Empty icon={<Bot />} title="Turn on the AI assistant">
        <p>Add your OpenAI API key (or any OpenAI-compatible endpoint) to get a health diagnosis against this server's own history,
          plain-English answers about its workload, and AI-reviewed index suggestions.</p>
        <button className="primary" onClick={() => go('/settings/ai')}>Open AI settings</button>
      </Empty>
    );
  }
  return <div className="stack"><Diagnosis server={server} /><Chat server={server} /></div>;
}

function Diagnosis({ server }: { server: Server }) {
  const [reports, setReports] = useState<any[]>([]);
  const [error, setError] = useState('');
  const load = useCallback(() => api<any[]>(`/servers/${server.id}/ai/reports?kind=diagnosis`).then(setReports).catch((e) => setError(e.message)), [server.id]);
  useEffect(() => { load(); }, [load]);
  const running = reports[0]?.status === 'running';
  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(load, 3000);
    return () => window.clearInterval(t);
  }, [running, load]);

  async function start() {
    setError('');
    try { await post(`/servers/${server.id}/ai/diagnose`); load(); } catch (e: any) { setError(e.message); }
  }
  const latest = reports.find((r) => r.status === 'done');
  const failed = reports[0]?.status === 'error' ? reports[0] : null;
  const r = latest?.result;
  const tone = r?.status === 'critical' ? 'critical' : r?.status === 'degraded' ? 'warning' : 'good';

  return (
    <Card title={<><Stethoscope size={16} /> Health diagnosis</>}
      actions={<button className="ai-btn" onClick={start} disabled={running}>{running ? <Spinner /> : <Bot size={16} />}{running ? 'Diagnosing…' : 'Run diagnosis'}</button>}>
      <p className="muted small">AI compares the last 15 minutes and 24 hours with this server's 7-day baseline: throughput, latency, locks, deadlocks,
        connections, cache, replication, regressed queries and configuration.</p>
      {error && <Notice tone="error">{error}</Notice>}
      {failed && <Notice tone="error">Last diagnosis failed: {failed.error}</Notice>}
      {!r && !running && <div className="muted">No diagnosis yet.</div>}
      {r && (
        <div className="stack">
          <div className="diag-head"><Badge tone={tone as any}>{r.status}</Badge><b>{r.headline}</b><span className="muted small">{ago(latest.created_at)}</span></div>
          {(r.findings || []).map((f: any, i: number) => (
            <div key={i} className="finding">
              <div className="row-gap"><SeverityBadge severity={f.severity} /><b>{f.title}</b></div>
              {f.evidence && <p><span className="muted">Evidence:</span> {f.evidence}</p>}
              {f.likely_cause && <p><span className="muted">Likely cause:</span> {f.likely_cause}</p>}
              {f.recommendation && <p><span className="muted">What to do:</span> {f.recommendation}</p>}
              {f.sql && <CodeBlock code={f.sql} />}
            </div>
          ))}
          {r.config_suggestions?.length > 0 && (
            <div className="tablewrap"><table className="table">
              <thead><tr><th>Setting</th><th>Current</th><th>Suggested</th><th>Why</th></tr></thead>
              <tbody>{r.config_suggestions.map((c: any, i: number) => (
                <tr key={i}><td><code>{c.parameter}</code></td><td>{c.current}</td><td><b>{c.suggested}</b></td><td className="small">{c.reason}</td></tr>
              ))}</tbody>
            </table></div>
          )}
          {r.next_steps?.length > 0 && <><h4>Next steps</h4><ol>{r.next_steps.map((s: string, i: number) => <li key={i}>{s}</li>)}</ol></>}
          <p className="muted small">AI output can be wrong. Check suggestions before applying them, and test configuration changes outside production first.</p>
        </div>
      )}
    </Card>
  );
}

function Chat({ server }: { server: Server }) {
  const [history, setHistory] = useState<{ role: 'user' | 'assistant'; content: string; follow?: string[] }[]>([]);
  const [q, setQ] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }, [history, busy]);

  async function ask(text: string) {
    if (!text.trim() || busy) return;
    setError(''); setBusy(true); setQ('');
    const h = [...history, { role: 'user' as const, content: text }];
    setHistory(h);
    try {
      const r = await post(`/servers/${server.id}/ai/ask`, { question: text, history: history.map(({ role, content }) => ({ role, content })) });
      setHistory([...h, { role: 'assistant', content: r.answer || '(no answer)', follow: r.follow_ups || [] }]);
    } catch (e: any) { setError(e.message); setHistory(history); setQ(text); } finally { setBusy(false); }
  }

  const lastFollow = history.length && history[history.length - 1].role === 'assistant' ? history[history.length - 1].follow || [] : [];
  return (
    <Card title={<><Bot size={16} /> Ask about this server</>}>
      <div className="chat">
        {history.length === 0 && (
          <div className="chips">{STARTERS.map((s) => <button key={s} className="chip" onClick={() => ask(s)}>{s}</button>)}</div>
        )}
        {history.map((m, i) => (
          <div key={i} className={`msg msg-${m.role}`}>{m.role === 'assistant' ? <Markdown text={m.content} /> : m.content}</div>
        ))}
        {busy && <div className="msg msg-assistant"><Spinner label=" Thinking…" /></div>}
        {lastFollow.length > 0 && !busy && <div className="chips">{lastFollow.map((s) => <button key={s} className="chip" onClick={() => ask(s)}>{s}</button>)}</div>}
        <div ref={end} />
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      <form className="chat-input" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
        <input placeholder="Ask anything about this server's performance…" value={q} onChange={(e) => setQ(e.target.value)} disabled={busy} />
        <button className="primary" disabled={busy || !q.trim()}><Send size={16} /></button>
      </form>
    </Card>
  );
}
