/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Boxes, Cloud, Database, Plus, Trash2, Upload } from 'lucide-react';
import { api, del, post, put, Server } from '../../api';
import { go } from '../../App';
import { Card, Notice, Spinner, Toggle } from '../../components/ui';
import { ServerForm, ServerFormValue, toPayload } from '../ServerForm';

export default function ServerSettingsTab({ server, onChanged }: { server: Server; onChanged: () => void }) {
  const [f, setF] = useState<ServerFormValue>({
    name: server.name, db_type: server.db_type, host: server.host, port: String(server.port), database_name: server.database_name || '',
    username: server.username, password: '', ssl_mode: server.ssl_mode || 'prefer', collect_interval_sec: String(server.collect_interval_sec || 60),
    environment: server.environment || 'production', enabled: !!server.enabled,
  });
  const [checklist, setChecklist] = useState<any>(null);
  const [testing, setTesting] = useState(false);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState('');

  async function save(e: React.FormEvent) {
    e.preventDefault(); setError(''); setMsg('');
    const { db_type, ...rest } = toPayload(f);
    try { await put(`/servers/${server.id}`, { ...rest, password: f.password || undefined }); setMsg('Saved.'); setF({ ...f, password: '' }); onChanged(); }
    catch (e: any) { setError(e.message); }
  }
  async function test() {
    setTesting(true); setError('');
    try {
      // Test what is in the form, so unsaved edits can be checked; without a new password, test the saved server.
      setChecklist(f.password ? await post('/servers/preflight', toPayload(f)) : await post(`/servers/${server.id}/test`));
    } catch (e: any) { setError(e.message); } finally { setTesting(false); }
  }
  async function upload() {
    if (!file) return;
    setBusy('upload'); setError(''); setMsg('');
    const fd = new FormData(); fd.append('file', file);
    try { const r = await api(`/servers/${server.id}/import`, { method: 'POST', body: fd }); setMsg(`Imported ${r.records_read} statements${r.deadlocks_found ? ` and ${r.deadlocks_found} deadlock(s) (see Locks & deadlocks)` : ''}. Run the Index Advisor to include them.`); }
    catch (e: any) { setError(e.message); } finally { setBusy(''); }
  }
  async function remove() {
    if (!window.confirm(`Delete "${server.name}" and all of its collected history? This can't be undone. The database server itself is not touched.`)) return;
    try { await del(`/servers/${server.id}`); onChanged(); go('/'); } catch (e: any) { setError(e.message); }
  }

  return (
    <div className="stack">
      {msg && <Notice tone="success" onClose={() => setMsg('')}>{msg}</Notice>}
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      <form onSubmit={save}>
        <Card title={<><Database size={16} /> Connection</>}>
          <ServerForm value={f} onChange={setF} passwordOptional onTest={test} testing={testing} checklist={checklist} />
          <div className="form-actions"><button className="primary">Save changes</button></div>
        </Card>
      </form>
      <Options server={server} />
      <Card title={<><Upload size={16} /> Import a query log</>}>
        <p className="muted small">{server.db_type === 'mysql'
          ? 'MySQL slow query log (text format). Statements are grouped by pattern and added to the Index Advisor workload.'
          : server.db_type === 'sqlserver' ? 'Any CSV or JSON export with query and duration columns (for example from Query Store or an Extended Events session).'
          : 'PostgreSQL csvlog or jsonlog with log_min_duration_statement enabled, or any CSV/JSON with query and duration columns. Deadlocks in the log are added to Locks & deadlocks.'}
          {' '}Logs contain real values: they stay in this app and are never sent to AI.</p>
        <div className="row-gap">
          <input type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} />
          <button className="secondary" disabled={!file || !!busy} onClick={upload}>{busy === 'upload' ? <Spinner /> : <Upload size={16} />}Import</button>
        </div>
      </Card>
      <Card title={<><Trash2 size={16} /> Remove server</>}>
        <p className="muted small">Deletes this server and its collected history from the app. Nothing is changed on the database server.</p>
        <button className="danger" onClick={remove}><Trash2 size={16} />Delete server</button>
      </Card>
    </div>
  );
}

const REGIONS = ['us-east-1', 'us-east-2', 'us-west-1', 'us-west-2', 'ca-central-1', 'eu-west-1', 'eu-west-2', 'eu-west-3', 'eu-central-1',
  'eu-north-1', 'eu-south-1', 'ap-south-1', 'ap-southeast-1', 'ap-southeast-2', 'ap-northeast-1', 'ap-northeast-2', 'sa-east-1', 'me-south-1', 'af-south-1'];

function Options({ server }: { server: Server }) {
  const [o, setO] = useState<any>(null);
  const [secret, setSecret] = useState('');
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState('');
  const load = () => api(`/servers/${server.id}/options`).then(setO).catch((e) => setMsg({ tone: 'error', text: e.message }));
  useEffect(() => { load(); }, [server.id]);
  if (!o) return null;
  const cw = o.cloudwatch || {};
  const setCw = (k: string, v: any) => setO({ ...o, cloudwatch: { ...cw, [k]: v } });
  const rules: any[] = o.app_rules || [];
  const setRule = (i: number, k: string, v: string) => setO({ ...o, app_rules: rules.map((r, j) => (j === i ? { ...r, [k]: v } : r)) });

  async function save(removeSecret = false) {
    setBusy('save'); setMsg(null);
    try {
      await put(`/servers/${server.id}/options`, {
        app_rules: rules.filter((r) => r.app && r.pattern), disk_size_gb: o.disk_size_gb ? Number(o.disk_size_gb) : null,
        cloudwatch: { enabled: !!cw.enabled, region: cw.region || '', instance_id: cw.instance_id || '', cluster_id: cw.cluster_id || '',
          access_key_id: cw.access_key_id || '', secret_access_key: removeSecret ? '' : secret ? secret : null },
      });
      setSecret(''); await load(); setMsg({ tone: 'success', text: 'Saved.' });
    } catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); }
  }
  async function testCw() {
    setBusy('test'); setMsg(null);
    try { await save(); const r = await post(`/servers/${server.id}/cloudwatch/test`); setMsg({ tone: 'success', text: `CloudWatch answered with ${Object.keys(r.values).length} metrics.` }); }
    catch (e: any) { setMsg({ tone: 'error', text: e.message }); } finally { setBusy(''); }
  }
  return (
    <>
      <Card title={<><Boxes size={16} /> Applications</>}>
        <p className="muted small">Queries tagged in SQL comments (<code>/* app:billing */</code>) are grouped automatically. Rules name the rest:
          the first rule whose pattern (a regular expression) matches the query text or schema wins.</p>
        {rules.map((r, i) => (
          <div key={i} className="row-gap" style={{ marginBottom: 8 }}>
            <input placeholder="Application name" value={r.app} onChange={(e) => setRule(i, 'app', e.target.value)} style={{ maxWidth: 180 }} />
            <select value={r.field || 'text'} onChange={(e) => setRule(i, 'field', e.target.value)} style={{ maxWidth: 150 }}>
              <option value="text">query text matches</option><option value="schema">schema matches</option>
            </select>
            <input placeholder="e.g. \bFROM invoices\b|billing_" value={r.pattern} onChange={(e) => setRule(i, 'pattern', e.target.value)} className="grow" />
            <button type="button" className="ghost icon" title="Remove rule" onClick={() => setO({ ...o, app_rules: rules.filter((_, j) => j !== i) })}><Trash2 size={15} /></button>
          </div>
        ))}
        <button type="button" className="link" onClick={() => setO({ ...o, app_rules: [...rules, { app: '', pattern: '', field: 'text' }] })}><Plus size={14} /> Add a rule</button>
      </Card>
      <Card title={<><Cloud size={16} /> Amazon RDS / Aurora metrics (CloudWatch)</>}>
        <p className="muted small">Adds CPU, memory, free storage, IOPS and disk latency from CloudWatch to the Health tab, and a disk-full forecast with alerts.
          Leave the keys empty to use the AWS role of the machine running this app (instance profile or ECS task role).
          The key needs <code>cloudwatch:GetMetricData</code> (and optionally <code>rds:DescribeDBInstances</code>).</p>
        <div className="form-grid">
          <div className="stack">
            <Toggle checked={!!cw.enabled} onChange={(v) => setCw('enabled', v)} label="Collect CloudWatch metrics" />
            <label>Region<select value={cw.region || ''} onChange={(e) => setCw('region', e.target.value)}>
              <option value="">Choose…</option>{REGIONS.map((r) => <option key={r}>{r}</option>)}</select></label>
            <label>DB instance identifier<input value={cw.instance_id || ''} onChange={(e) => setCw('instance_id', e.target.value)} placeholder="orders-prod-1" /></label>
            <label>Aurora cluster identifier (optional)<input value={cw.cluster_id || ''} onChange={(e) => setCw('cluster_id', e.target.value)} /></label>
          </div>
          <div className="stack">
            <label>Access key ID (optional)<input value={cw.access_key_id || ''} onChange={(e) => setCw('access_key_id', e.target.value)} autoComplete="off" /></label>
            <label>Secret access key<input type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="off"
              placeholder={cw.has_secret ? '•••••••• saved (enter a new one to replace)' : ''} /></label>
            {cw.has_secret && <button type="button" className="link" onClick={() => save(true)}>Remove saved secret</button>}
            <label>Disk size in GB (optional, for servers outside RDS)
              <input type="number" min={0} value={o.disk_size_gb ?? ''} onChange={(e) => setO({ ...o, disk_size_gb: e.target.value })} placeholder="e.g. 500" /></label>
          </div>
        </div>
        {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={testCw} disabled={!!busy || !cw.enabled}>{busy === 'test' ? <Spinner /> : null}Test CloudWatch</button>
          <button type="button" className="primary" onClick={() => save()} disabled={!!busy}>{busy === 'save' ? <Spinner /> : null}Save options</button>
        </div>
      </Card>
    </>
  );
}