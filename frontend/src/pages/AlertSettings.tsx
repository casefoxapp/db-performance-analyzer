/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Bell, Gauge, History, Mail, MessageSquare, Plus, Send, Trash2 } from 'lucide-react';
import { api, post, put, Server } from '../api';
import { Badge, Card, Notice, SeverityBadge, Spinner, Toggle } from '../components/ui';
import { time } from '../format';

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const SEV = [{ v: 'info', l: 'Info and above' }, { v: 'warning', l: 'Warning and above' }, { v: 'critical', l: 'Critical only' }];
type Msg = { tone: 'success' | 'error'; text: string } | null;

export default function AlertSettings() {
  const [s, setS] = useState<any>(null);
  const [servers, setServers] = useState<Server[]>([]);
  const [pw, setPw] = useState('');
  const [smsToken, setSmsToken] = useState('');
  const [msg, setMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState('');
  const [preview, setPreview] = useState<any>(null);
  const [hist, setHist] = useState<any[]>([]);

  const load = () => Promise.all([api('/settings/alerts'), api<Server[]>('/servers'), api<any[]>('/alerts/history?limit=100')])
    .then(([a, sv, h]) => { setS(a); setServers(sv); setHist(h); }).catch((e) => setMsg({ tone: 'error', text: e.message }));
  useEffect(() => { load(); }, []);
  if (!s) return msg ? <Notice tone={msg.tone}>{msg.text}</Notice> : <div className="muted">Loading…</div>;

  const ch = s.channels;
  const setCh = (name: string, k: string, v: any) => setS({ ...s, channels: { ...ch, [name]: { ...ch[name], [k]: v } } });
  const sms = ch.sms || {};
  const smsKinds: string[] = sms.kinds || [];
  const metricDefs: any[] = s.metrics || [];

  function payload(removeSmsToken = false) {
    const c = (n: string) => ({ enabled: !!ch[n]?.enabled, url: ch[n]?.url || '', to: ch[n]?.to || '', min_severity: ch[n]?.min_severity || null, kinds: ch[n]?.kinds ?? null });
    return {
      min_severity: s.min_severity, kinds: Object.fromEntries(s.kinds.map((k: any) => [k.key, k.enabled])),
      email: c('email'), slack: c('slack'), teams: c('teams'), webhook: c('webhook'),
      sms: { enabled: !!sms.enabled, provider: sms.provider || 'twilio', account: sms.account || '', sender: sms.sender || '', to: sms.to || '',
        min_severity: sms.min_severity || 'critical', kinds: smsKinds, token: removeSmsToken ? '' : smsToken ? smsToken : null },
      rules: (s.rules || []).filter((r: any) => r.metric && r.value !== '' && r.value !== null).map((r: any) => ({ ...r, value: Number(r.value), server_id: r.server_id ? Number(r.server_id) : null })),
      public_url: s.public_url || '',
      smtp_host: s.smtp.host || '', smtp_port: Number(s.smtp.port) || 587, smtp_user: s.smtp.user || '', smtp_from: s.smtp.from || '',
      smtp_security: s.smtp.security || 'starttls', smtp_password: pw ? pw : null,
      report_enabled: !!s.report.enabled, report_day: Number(s.report.day), report_hour: Number(s.report.hour), report_to: s.report.to || '',
    };
  }
  async function save(removeSmsToken = false) {
    setBusy('save'); setMsg(null);
    try { await put('/settings/alerts', payload(removeSmsToken)); setPw(''); setSmsToken(''); await load(); setMsg({ tone: 'success', text: 'Saved.' }); return true; }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); return false; } finally { setBusy(''); }
  }
  async function test(channel: string) {
    if (!(await save())) return;
    setBusy('test-' + channel);
    try { await post('/settings/alerts/test', { channel }); setMsg({ tone: 'success', text: `Test sent via ${channel}.` }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); load(); }
  }
  async function showPreview() {
    setBusy('preview');
    try { setPreview(await api('/reports/weekly/preview')); } catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); }
  }
  async function sendReport() {
    if (!(await save())) return;
    setBusy('report');
    try { const r = await post('/reports/weekly/send'); setMsg({ tone: 'success', text: `Report sent to ${r.recipients}.` }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); load(); }
  }
  const rules: any[] = s.rules || [];
  const setRule = (i: number, k: string, v: any) => setS({ ...s, rules: rules.map((r, j) => (j === i ? { ...r, [k]: v } : r)) });
  const TestBtn = ({ name, disabled }: { name: string; disabled?: boolean }) => (
    <button type="button" className="secondary" onClick={() => test(name)} disabled={!!busy || disabled}>{busy === 'test-' + name ? <Spinner /> : <Send size={14} />}Send test</button>);

  return (
    <div className="stack">
      <Card title={<><Bell size={16} /> Where alerts go</>}>
        <p className="muted small">Each new problem is sent once to every channel that's on (and again only if it comes back after {''}6 hours). Everything is also kept in the alert history below.</p>
        <div className="channel">
          <Toggle checked={!!ch.email?.enabled} onChange={(v) => setCh('email', 'enabled', v)} label="E-mail" hint="Uses the mail server below." />
          <input value={ch.email?.to || ''} onChange={(e) => setCh('email', 'to', e.target.value)} placeholder="dba@example.com, oncall@example.com" />
          <TestBtn name="email" />
        </div>
        <div className="channel">
          <Toggle checked={!!ch.slack?.enabled} onChange={(v) => setCh('slack', 'enabled', v)} label="Slack" hint="Incoming webhook URL." />
          <input value={ch.slack?.url || ''} onChange={(e) => setCh('slack', 'url', e.target.value)} placeholder="https://hooks.slack.com/services/…" />
          <TestBtn name="slack" />
        </div>
        <div className="channel">
          <Toggle checked={!!ch.teams?.enabled} onChange={(v) => setCh('teams', 'enabled', v)} label="Microsoft Teams" hint="Workflows webhook or incoming webhook URL." />
          <input value={ch.teams?.url || ''} onChange={(e) => setCh('teams', 'url', e.target.value)} placeholder="https://…logic.azure.com/… or …webhook.office.com/…" />
          <TestBtn name="teams" />
        </div>
        <div className="channel">
          <Toggle checked={!!ch.webhook?.enabled} onChange={(v) => setCh('webhook', 'enabled', v)} label="Webhook" hint="Any endpoint that accepts JSON (PagerDuty, Opsgenie, your own)." />
          <input value={ch.webhook?.url || ''} onChange={(e) => setCh('webhook', 'url', e.target.value)} placeholder="https://…" />
          <TestBtn name="webhook" />
        </div>
      </Card>

      <Card title={<><MessageSquare size={16} /> Text messages (SMS)</>}>
        <p className="muted small">Texts are sent with your own Twilio or Plivo account, so their charges apply. Choose exactly which events deserve a text;
          the auth token is stored encrypted.</p>
        <div className="form-grid">
          <div className="stack">
            <Toggle checked={!!sms.enabled} onChange={(v) => setCh('sms', 'enabled', v)} label="Send text messages" />
            <label>Provider<select value={sms.provider || 'twilio'} onChange={(e) => setCh('sms', 'provider', e.target.value)}>
              <option value="twilio">Twilio</option><option value="plivo">Plivo</option></select></label>
            <label>{sms.provider === 'plivo' ? 'Auth ID' : 'Account SID'}<input value={sms.account || ''} onChange={(e) => setCh('sms', 'account', e.target.value)} autoComplete="off"
              placeholder={sms.provider === 'plivo' ? 'MAXXXXXXXXXXXXXXXXXX' : 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'} /></label>
            <label>Auth token<input type="password" value={smsToken} onChange={(e) => setSmsToken(e.target.value)} autoComplete="off"
              placeholder={sms.has_token ? '•••••••• saved (enter a new one to replace)' : ''} /></label>
            {sms.has_token && <button type="button" className="link" onClick={() => save(true)}>Remove saved token</button>}
            <label>Sending number<input value={sms.sender || ''} onChange={(e) => setCh('sms', 'sender', e.target.value)} placeholder="+15551234567" /></label>
            <label>Send to (comma-separated)<input value={sms.to || ''} onChange={(e) => setCh('sms', 'to', e.target.value)} placeholder="+15557654321, +447700900123" /></label>
          </div>
          <div className="stack">
            <label>Text me for<select value={sms.min_severity || 'critical'} onChange={(e) => setCh('sms', 'min_severity', e.target.value)}>
              {SEV.map((x) => <option key={x.v} value={x.v}>{x.l}</option>)}</select></label>
            <div><b className="small">These events</b>
              <div className="checks">{s.kinds.map((k: any) => (
                <label key={k.key} className="check"><input type="checkbox" checked={smsKinds.includes(k.key)}
                  onChange={(e) => setCh('sms', 'kinds', e.target.checked ? [...smsKinds, k.key] : smsKinds.filter((x) => x !== k.key))} /> {k.label}</label>
              ))}</div>
            </div>
            <p className="muted small">Your own metric limits below count as "Unusual metrics and safety limits".</p>
            <div><TestBtn name="sms" disabled={!sms.account || !sms.sender} /></div>
          </div>
        </div>
      </Card>

      <Card title="What raises an alert">
        <div className="form-grid">
          <label>Send alerts from<select value={s.min_severity} onChange={(e) => setS({ ...s, min_severity: e.target.value })}>
            {SEV.map((x) => <option key={x.v} value={x.v}>{x.l}</option>)}</select></label>
          <div className="checks">{s.kinds.map((k: any, i: number) => (
            <label key={k.key} className="check"><input type="checkbox" checked={k.enabled}
              onChange={(e) => setS({ ...s, kinds: s.kinds.map((x: any, j: number) => (j === i ? { ...x, enabled: e.target.checked } : x)) })} /> {k.label}</label>
          ))}</div>
        </div>
      </Card>

      <Card title={<><Gauge size={16} /> Your own limits</>}>
        <p className="muted small">Alert when a key metric goes past a value you choose, on top of the automatic checks against each server's own history.
          A limit is checked against the average of the last 15 minutes.</p>
        {rules.length > 0 && (
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>Metric</th><th></th><th>Value</th><th>Severity</th><th>Server</th><th>On</th><th></th></tr></thead>
            <tbody>{rules.map((r, i) => {
              const def = metricDefs.find((m) => m.key === r.metric);
              return (
                <tr key={i}>
                  <td><select value={r.metric} onChange={(e) => setRule(i, 'metric', e.target.value)}>
                    {metricDefs.filter((m) => m.key !== 'uptime_sec').map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}</select></td>
                  <td><select value={r.op} onChange={(e) => setRule(i, 'op', e.target.value)} style={{ width: 64 }}>
                    {['>', '>=', '<', '<='].map((o) => <option key={o}>{o}</option>)}</select></td>
                  <td><input type="number" value={r.value} onChange={(e) => setRule(i, 'value', e.target.value)} style={{ width: 110 }} /> <span className="muted small">{def?.unit}</span></td>
                  <td><select value={r.severity} onChange={(e) => setRule(i, 'severity', e.target.value)}>
                    <option value="warning">warning</option><option value="critical">critical</option><option value="info">info</option></select></td>
                  <td><select value={r.server_id || ''} onChange={(e) => setRule(i, 'server_id', e.target.value || null)}>
                    <option value="">All servers</option>{servers.map((sv) => <option key={sv.id} value={sv.id}>{sv.name}</option>)}</select></td>
                  <td><input type="checkbox" checked={r.enabled !== false} onChange={(e) => setRule(i, 'enabled', e.target.checked)} /></td>
                  <td><button type="button" className="ghost icon" title="Remove" onClick={() => setS({ ...s, rules: rules.filter((_, j) => j !== i) })}><Trash2 size={15} /></button></td>
                </tr>
              );
            })}</tbody>
          </table></div>
        )}
        <button type="button" className="link" onClick={() => setS({ ...s, rules: [...rules, { metric: 'avg_query_ms', op: '>', value: 500, severity: 'warning', server_id: null, enabled: true }] })}>
          <Plus size={14} /> Add a limit</button>
      </Card>

      <Card title={<><Mail size={16} /> Mail server (SMTP)</>}>
        <div className="form-grid">
          <div className="stack">
            <div className="row2">
              <label>Server<input value={s.smtp.host} onChange={(e) => setS({ ...s, smtp: { ...s.smtp, host: e.target.value } })} placeholder="smtp.example.com" /></label>
              <label>Port<input type="number" value={s.smtp.port} onChange={(e) => setS({ ...s, smtp: { ...s.smtp, port: e.target.value } })} /></label>
            </div>
            <label>Security<select value={s.smtp.security} onChange={(e) => setS({ ...s, smtp: { ...s.smtp, security: e.target.value } })}>
              <option value="starttls">STARTTLS (port 587)</option><option value="ssl">SSL/TLS (port 465)</option><option value="none">None (internal relay)</option></select></label>
            <label>From address<input value={s.smtp.from} onChange={(e) => setS({ ...s, smtp: { ...s.smtp, from: e.target.value } })} placeholder="DB Analyzer <dba-alerts@example.com>" /></label>
          </div>
          <div className="stack">
            <label>User name<input value={s.smtp.user} onChange={(e) => setS({ ...s, smtp: { ...s.smtp, user: e.target.value } })} autoComplete="off" /></label>
            <label>Password<input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="new-password"
              placeholder={s.smtp.has_password ? '•••••••• saved (enter a new one to replace)' : ''} /></label>
            <label>Address of this app (for links in alerts)<input value={s.public_url} onChange={(e) => setS({ ...s, public_url: e.target.value })} placeholder="https://dba.example.com" /></label>
          </div>
        </div>
      </Card>

      <Card title="Weekly report">
        <p className="muted small">Every server's week compared with the week before: speed, alerts, deadlocks, settings changes, security findings,
          index suggestions, growth and the queries that took the most time.</p>
        <div className="form-grid">
          <div className="stack">
            <Toggle checked={!!s.report.enabled} onChange={(v) => setS({ ...s, report: { ...s.report, enabled: v } })} label="E-mail the weekly report" />
            <div className="row2">
              <label>Day<select value={s.report.day} onChange={(e) => setS({ ...s, report: { ...s.report, day: e.target.value } })}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}</select></label>
              <label>Hour (UTC)<select value={s.report.hour} onChange={(e) => setS({ ...s, report: { ...s.report, hour: e.target.value } })}>
                {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{String(h).padStart(2, '0')}:00</option>)}</select></label>
            </div>
          </div>
          <div className="stack">
            <label>Send to<input value={s.report.to} onChange={(e) => setS({ ...s, report: { ...s.report, to: e.target.value } })} placeholder="empty = the e-mail alert recipients" /></label>
            <div className="small muted">{s.report.last_sent ? `Last sent ${time(s.report.last_sent, true)}` : 'Not sent yet'}
              {s.report.last_error && <span className="text-bad"> · last attempt failed: {s.report.last_error}</span>}</div>
            <div className="row-gap">
              <button type="button" className="secondary" onClick={showPreview} disabled={!!busy}>{busy === 'preview' ? <Spinner /> : null}Preview</button>
              <button type="button" className="secondary" onClick={sendReport} disabled={!!busy}>{busy === 'report' ? <Spinner /> : <Send size={14} />}Send now</button>
            </div>
          </div>
        </div>
        {preview && (
          <div className="report-preview">
            <div className="row-gap"><b>{preview.subject}</b><span className="muted small">to {preview.recipients || '(no recipients yet)'}</span>
              <button type="button" className="link" onClick={() => setPreview(null)}>Close</button></div>
            <iframe title="Weekly report preview" srcDoc={preview.html} sandbox="" />
          </div>
        )}
      </Card>

      {msg && <Notice tone={msg.tone} onClose={() => setMsg(null)}>{msg.text}</Notice>}
      <div className="form-actions"><button className="primary" onClick={() => save()} disabled={!!busy}>{busy === 'save' ? <Spinner /> : null}Save</button></div>

      <Card title={<><History size={16} /> Alert history</>}>
        {hist.length === 0 ? <div className="muted">No alerts yet.</div> : (
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>When</th><th>Server</th><th>Severity</th><th>Alert</th><th>Sent to</th></tr></thead>
            <tbody>{hist.map((h) => (
              <tr key={h.id}><td className="nowrap">{time(h.created_at, true)}</td><td>{h.server_name || '—'}</td><td><SeverityBadge severity={h.severity} /></td>
                <td><b>{h.title}</b><div className="muted small clip2">{h.detail}</div></td>
                <td className="small">{h.sent_to ? h.sent_to.split(',').map((c: string) => <Badge key={c} tone="good">{c}</Badge>) : <span className="muted">not sent</span>}
                  {h.send_error && <div className="text-bad small" title={h.send_error}>{h.send_error.slice(0, 80)}</div>}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  );
}
