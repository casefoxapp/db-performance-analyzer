/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Bell, Bot, Copy, Info, KeyRound, Plug, Trash2, UserPlus, Users } from 'lucide-react';
import AlertSettings from './AlertSettings';
import { api, del, post, put } from '../api';
import { go } from '../App';
import { Badge, Card, CodeBlock, Notice, Spinner, Tabs, Toggle } from '../components/ui';
import { num, time } from '../format';

const TABS = [
  { key: 'ai', label: 'AI' }, { key: 'general', label: 'Monitoring' }, { key: 'alerts', label: 'Alerts & reports' },
  { key: 'integrations', label: 'Integrations' }, { key: 'users', label: 'Users' },
  { key: 'account', label: 'My account' }, { key: 'about', label: 'About' },
];

const PROVIDERS = [
  { label: 'OpenAI', url: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
  { label: 'OpenRouter', url: 'https://openrouter.ai/api/v1', model: '' },
  { label: 'Ollama (local)', url: 'http://host.docker.internal:11434/v1', model: 'llama3.1' },
];

export default function Settings({ tab = 'ai' }: { tab?: string }) {
  return (
    <div className="page">
      <div className="page-head"><div><h1>Settings</h1></div></div>
      <Tabs tabs={TABS} value={TABS.some((t) => t.key === tab) ? tab : 'ai'} onChange={(k) => go(`/settings/${k}`)} />
      <div className="tab-body">
        {tab === 'general' ? <General /> : tab === 'alerts' ? <AlertSettings /> : tab === 'integrations' ? <Integrations /> : tab === 'users' ? <UsersTab /> : tab === 'account' ? <Account /> : tab === 'about' ? <About /> : <AiSettings />}
      </div>
    </div>
  );
}

function AiSettings() {
  const [s, setS] = useState<any>(null);
  const [key, setKey] = useState('');
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState('');
  const load = () => api('/settings/ai').then(setS).catch((e) => setMsg({ tone: 'error', text: e.message }));
  useEffect(() => { load(); }, []);
  if (!s) return <div className="muted">Loading…</div>;

  async function save(removeKey = false) {
    setBusy('save'); setMsg(null);
    try {
      await put('/settings/ai', { enabled: s.enabled || !!key, base_url: s.base_url, model: s.model, send_query_text: s.send_query_text,
        auto_review: s.auto_review, api_key: removeKey ? '' : key ? key : null });
      setKey(''); await load(); setMsg({ tone: 'success', text: removeKey ? 'API key removed.' : 'Saved.' });
    } catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); }
  }
  async function test() {
    setBusy('test'); setMsg(null);
    try { const r = await post('/settings/ai/test'); setMsg({ tone: 'success', text: `Connected. ${r.model} answered.` }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); }
  }

  return (
    <div className="stack">
      <Card title={<><Bot size={16} /> AI provider</>}>
        <p className="muted small">AI adds a second opinion on index suggestions, health diagnosis against each server's history, query explanations and a chat
          assistant. Use your own key; requests go directly from this app to the provider you choose.</p>
        <div className="form-grid">
          <div className="stack">
            <Toggle checked={!!s.enabled} onChange={(v) => setS({ ...s, enabled: v })} label="Use AI features" />
            <label>Provider preset
              <select value="" onChange={(e) => { const p = PROVIDERS[Number(e.target.value)]; if (p) setS({ ...s, base_url: p.url, model: p.model || s.model }); }}>
                <option value="">Choose to fill in the address…</option>
                {PROVIDERS.map((p, i) => <option key={p.label} value={i}>{p.label}</option>)}
              </select>
            </label>
            <label>API address (OpenAI-compatible)<input value={s.base_url} onChange={(e) => setS({ ...s, base_url: e.target.value })} /></label>
            <label>Model<input value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })} placeholder="e.g. gpt-4o-mini" /></label>
            <label>API key
              <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off"
                placeholder={s.has_key ? (s.key_from_env ? 'set by OPENAI_API_KEY (enter one to override)' : '•••••••• saved (enter a new one to replace)') : 'sk-…'} />
            </label>
            <div className="row-gap">
              {s.has_key ? <Badge tone="good"><KeyRound size={12} />key saved</Badge> : <Badge tone="warning">no key</Badge>}
              {s.has_key && !s.key_from_env && <button className="link" onClick={() => save(true)}>Remove key</button>}
            </div>
          </div>
          <div className="stack">
            <Toggle checked={!!s.send_query_text} onChange={(v) => setS({ ...s, send_query_text: v })} label="Send query text to AI"
              hint="Only normalized text, with every literal replaced by ? or $1. Needed for index review and query explanations. Imported logs and query samples are never sent." />
            <Toggle checked={!!s.auto_review} onChange={(v) => setS({ ...s, auto_review: v })} label="AI review in the daily automatic analysis"
              hint="Each scheduled Index Advisor run also asks AI to review it. Uses tokens once per server per day." />
            <p className="muted small">The key is stored encrypted in this app's database. Nothing AI returns is ever run on your servers.</p>
          </div>
        </div>
        {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
        <div className="form-actions">
          <button className="secondary" onClick={test} disabled={!!busy}>{busy === 'test' ? <Spinner /> : null}Test connection</button>
          <button className="primary" onClick={() => save()} disabled={!!busy}>{busy === 'save' ? <Spinner /> : null}Save</button>
        </div>
      </Card>
      <Card title="Usage, last 30 days">
        <div className="stats">
          <div className="stat"><div className="stat-label">Requests</div><div className="stat-value">{num(s.usage_30d?.calls || 0, 0)}</div></div>
          <div className="stat"><div className="stat-label">Input tokens</div><div className="stat-value">{num(s.usage_30d?.prompt_tokens || 0, 0)}</div></div>
          <div className="stat"><div className="stat-label">Output tokens</div><div className="stat-value">{num(s.usage_30d?.completion_tokens || 0, 0)}</div></div>
          <div className="stat"><div className="stat-label">Errors</div><div className="stat-value">{num(s.usage_30d?.errors || 0, 0)}</div></div>
        </div>
        {s.recent_calls?.length > 0 && (
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>When</th><th>Feature</th><th>Model</th><th className="num">Tokens in / out</th><th>Result</th></tr></thead>
            <tbody>{s.recent_calls.map((c: any, i: number) => (
              <tr key={i}><td>{time(c.created_at, true)}</td><td>{c.kind}</td><td>{c.model}</td>
                <td className="num">{c.prompt_tokens ?? '—'} / {c.completion_tokens ?? '—'}</td>
                <td>{c.ok ? <Badge tone="good">ok</Badge> : <span className="small" title={c.error}><Badge tone="critical">failed</Badge> {(c.error || '').slice(0, 80)}</span>}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  );
}

function General() {
  const [s, setS] = useState<any>(null);
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  useEffect(() => { api('/settings/general').then(setS).catch((e) => setMsg({ tone: 'error', text: e.message })); }, []);
  if (!s) return <div className="muted">Loading…</div>;
  async function save() {
    setMsg(null);
    try { await put('/settings/general', { ...s, retention_days: Number(s.retention_days) }); setMsg({ tone: 'success', text: 'Saved.' }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  return (
    <div className="stack">
      <Card title="Monitoring">
        <div className="form-grid">
          <label>Keep history for (days)<input type="number" min={1} max={365} value={s.retention_days} onChange={(e) => setS({ ...s, retention_days: e.target.value })} /></label>
          <Toggle checked={!!s.auto_advise} onChange={(v) => setS({ ...s, auto_advise: v })} label="Run the Index Advisor automatically once a day" />
        </div>
      </Card>
      <Card title={<><Bell size={16} /> Alerts</>}>
        <p className="muted small">Alert channels (e-mail, Slack, Teams, webhook and text messages), your own metric limits and the weekly report
          are now on the Alerts &amp; reports tab.</p>
        <div className="form-actions"><button className="secondary" onClick={() => go('/settings/alerts')}>Open Alerts &amp; reports</button></div>
      </Card>
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
      <div className="form-actions"><button className="primary" onClick={save}>Save</button></div>
    </div>
  );
}

function UsersTab() {
  const [users, setUsers] = useState<any[]>([]);
  const [me, setMe] = useState('');
  const [nu, setNu] = useState({ username: '', password: '', role: 'admin' });
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const load = () => Promise.all([api<any[]>('/users'), api('/me')]).then(([u, m]) => { setUsers(u); setMe(m.username); })
    .catch((e) => setMsg({ tone: 'error', text: e.message }));
  useEffect(() => { load(); }, []);

  async function add(e: React.FormEvent) {
    e.preventDefault(); setMsg(null);
    try { await post('/users', nu); setNu({ username: '', password: '', role: 'admin' }); load(); setMsg({ tone: 'success', text: 'User added.' }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  async function reset(u: any) {
    const pw = window.prompt(`New password for ${u.username} (at least 12 characters):`);
    if (!pw) return;
    try { await post(`/users/${u.id}/password`, { new_password: pw }); setMsg({ tone: 'success', text: `Password for ${u.username} changed.` }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  async function setRole(u: any, role: string) {
    try { await put(`/users/${u.id}/role`, { role }); load(); } catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  async function remove(u: any) {
    if (!window.confirm(`Delete user ${u.username}?`)) return;
    try { await del(`/users/${u.id}`); load(); } catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  return (
    <div className="stack">
      <Card title={<><Users size={16} /> Users</>}>
        <p className="muted small">Administrators can change everything. Viewers see every page but can't add servers, change settings, run the advisors
          or use AI; give them to developers and managers who only need to look. Use a separate account for each person.</p>
        <ul className="list">
          {users.map((u) => (
            <li key={u.id} className="list-row">
              <div className="grow"><b>{u.username}</b>{u.username === me && <span className="muted"> (you)</span>}</div>
              <select value={u.role || 'admin'} onChange={(e) => setRole(u, e.target.value)} disabled={u.username === me} style={{ maxWidth: 140 }}
                title={u.username === me ? 'You cannot change your own role' : 'Role'}>
                <option value="admin">Administrator</option><option value="viewer">Viewer (read-only)</option></select>
              <button className="secondary" onClick={() => reset(u)}><KeyRound size={15} />Set password</button>
              {u.username !== me && <button className="ghost icon" title="Delete user" onClick={() => remove(u)}><Trash2 size={16} /></button>}
            </li>
          ))}
        </ul>
      </Card>
      <form onSubmit={add}>
        <Card title={<><UserPlus size={16} /> Add a user</>}>
          <div className="form-grid">
            <label>Username<input required minLength={3} value={nu.username} onChange={(e) => setNu({ ...nu, username: e.target.value })} autoComplete="off" /></label>
            <label>Password<input required minLength={12} type="password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} autoComplete="new-password" /></label>
            <label>Role<select value={nu.role} onChange={(e) => setNu({ ...nu, role: e.target.value })}>
              <option value="admin">Administrator</option><option value="viewer">Viewer (read-only)</option></select></label>
          </div>
          <div className="form-actions"><button className="primary">Add user</button></div>
        </Card>
      </form>
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
    </div>
  );
}

function Account() {
  const [f, setF] = useState({ current_password: '', new_password: '', confirm: '' });
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setMsg(null);
    if (f.new_password !== f.confirm) { setMsg({ tone: 'error', text: 'The new passwords do not match.' }); return; }
    try {
      await post('/auth/change-password', { current_password: f.current_password, new_password: f.new_password });
      setF({ current_password: '', new_password: '', confirm: '' }); setMsg({ tone: 'success', text: 'Password changed.' });
    } catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  return (
    <form onSubmit={submit}>
      <Card title={<><KeyRound size={16} /> Change my password</>}>
        <div className="form-grid">
          <label>Current password<input type="password" required value={f.current_password} onChange={(e) => setF({ ...f, current_password: e.target.value })} autoComplete="current-password" /></label>
          <div />
          <label>New password<input type="password" required minLength={12} value={f.new_password} onChange={(e) => setF({ ...f, new_password: e.target.value })} autoComplete="new-password" /></label>
          <label>Confirm new password<input type="password" required minLength={12} value={f.confirm} onChange={(e) => setF({ ...f, confirm: e.target.value })} autoComplete="new-password" /></label>
        </div>
        {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
        <div className="form-actions"><button className="primary">Change password</button></div>
        <p className="muted small">Locked out? On the Docker host run <code>docker compose exec dpa python -m app.reset_password &lt;username&gt;</code> (in Portainer:
          open the container's console and run <code>python -m app.reset_password &lt;username&gt;</code>).</p>
      </Card>
    </form>
  );
}

function About() {
  const [v, setV] = useState('');
  useEffect(() => { api('/me').then((m) => setV(m.version)).catch(() => {}); }, []);
  return (
    <Card title={<><Info size={16} /> About</>}>
      <p><b>CaseFox DB Performance Analyzer</b> {v && <Badge>v{v}</Badge>}</p>
      <p className="muted">Workload monitoring, anomaly detection and index recommendations for MySQL, PostgreSQL and SQL Server.</p>
      <p>Developed by <b>CaseFox</b> · <a href="https://casefox.com" target="_blank" rel="noopener noreferrer">https://casefox.com</a></p>
      <p className="small">Copyright 2026 CaseFox. Licensed under the Apache License, Version 2.0; redistributions must keep the CaseFox
        attribution in the NOTICE file. Provided "as is", without warranties of any kind.
        Index and configuration suggestions are recommendations: review and test them before applying them to production.</p>
      <p className="small muted">The app connects with the accounts you configure, runs only read-only statements (statistics views, catalog queries and EXPLAIN without ANALYZE), and never creates, drops or alters anything on monitored servers.</p>
    </Card>
  );
}

function Integrations() {
  const [tokens, setTokens] = useState<any[]>([]);
  const [name, setName] = useState('');
  const [created, setCreated] = useState<any>(null);
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const load = () => api<any[]>('/settings/tokens').then(setTokens).catch((e) => setMsg({ tone: 'error', text: e.message }));
  useEffect(() => { load(); }, []);
  async function create(e: React.FormEvent) {
    e.preventDefault(); setMsg(null);
    try { setCreated(await post('/settings/tokens', { name })); setName(''); load(); } catch (err: any) { setMsg({ tone: 'error', text: err.message }); }
  }
  async function revoke(t: any) {
    if (!window.confirm(`Revoke the token "${t.name}"? Pipelines using it will stop being able to post releases.`)) return;
    try { await del(`/settings/tokens/${t.id}`); load(); } catch (e: any) { setMsg({ tone: 'error', text: e.message }); }
  }
  const base = window.location.origin;
  const tok = created?.token || 'dpa_your_token';
  return (
    <div className="stack">
      <Card title={<><Plug size={16} /> Release markers from your deploy pipeline</>}>
        <p className="muted small">Post a marker whenever you deploy, migrate or change configuration. The app compares each server before and after it,
          links slow-downs and plan changes to it, and shows it on the Health charts. API tokens can only post release markers.</p>
        <CodeBlock label="curl" code={`curl -X POST ${base}/api/markers \\\n  -H "Authorization: Bearer ${tok}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"title": "Deploy billing-service", "version": "v2.14.0", "server": "orders-prod"}'`} />
        <p className="muted small"><code>server</code> is a server's name or id; leave it out for a release that affects every server. Optional: <code>at</code> (ISO time,
          default now) and <code>url</code> (link to the build or change log).</p>
        <CodeBlock label="GitHub Actions step" code={`- name: Mark release in DB Performance Analyzer\n  run: |\n    curl -fsS -X POST ${base}/api/markers \\\n      -H "Authorization: Bearer \${{ secrets.DPA_TOKEN }}" \\\n      -H "Content-Type: application/json" \\\n      -d "{\\"title\\": \\"\${{ github.event.head_commit.message }}\\", \\"version\\": \\"\${{ github.sha }}\\"}"`} />
      </Card>
      <Card title={<><KeyRound size={16} /> API tokens</>}>
        {created && (
          <Notice tone="success" onClose={() => setCreated(null)}>
            Token "{created.name}" created. Copy it now: it won't be shown again.
            <div className="row-gap" style={{ marginTop: 6 }}><code className="token">{created.token}</code>
              <button type="button" className="ghost icon" title="Copy" onClick={() => navigator.clipboard?.writeText(created.token)}><Copy size={15} /></button></div>
          </Notice>
        )}
        {tokens.length === 0 ? <p className="muted">No tokens yet.</p> : (
          <ul className="list">{tokens.map((t) => (
            <li key={t.id} className="list-row">
              <div className="grow"><b>{t.name}</b> <code className="muted">{t.prefix}…</code>
                <div className="muted small">created {time(t.created_at, true)} by {t.created_by || '—'} · {t.last_used_at ? `last used ${time(t.last_used_at, true)}` : 'never used'}</div></div>
              <button type="button" className="ghost icon" title="Revoke" onClick={() => revoke(t)}><Trash2 size={16} /></button>
            </li>
          ))}</ul>
        )}
        <form className="row-gap" onSubmit={create}>
          <input required value={name} onChange={(e) => setName(e.target.value)} placeholder="Token name, e.g. GitHub Actions" style={{ maxWidth: 320 }} />
          <button className="primary">Create token</button>
        </form>
        {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
      </Card>
    </div>
  );
}