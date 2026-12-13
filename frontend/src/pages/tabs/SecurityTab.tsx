/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { api, post, Server } from '../../api';
import { Card, CodeBlock, Empty, Notice, SeverityBadge, Spinner } from '../../components/ui';
import { ago } from '../../format';

export default function SecurityTab({ server }: { server: Server }) {
  const [d, setD] = useState<any>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { api(`/servers/${server.id}/security`).then(setD).catch((e) => setError(e.message)); }, [server.id]);
  async function run() {
    setBusy(true); setError('');
    try { setD(await post(`/servers/${server.id}/security/run`)); } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }
  if (!d) return error ? <Notice tone="error">{error}</Notice> : <div className="muted">Loading…</div>;
  const counts = (sev: string) => d.open.filter((f: any) => f.severity === sev).length;
  return (
    <div className="stack">
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      <div className="toolbar">
        <h3>Security checks</h3>
        <div className="row-gap"><span className="muted small">{d.checked_at ? `checked ${ago(d.checked_at)} · daily` : 'not checked yet'}</span>
          <button className="secondary admin-only" onClick={run} disabled={busy}>{busy ? <Spinner /> : <ShieldCheck size={15} />}Check now</button></div>
      </div>
      {d.open.length > 0 && <p className="muted">{counts('critical')} critical, {counts('warning')} warning, {counts('info')} to consider. Every fix is a suggestion
        for your DBA to review; the app never changes anything.</p>}
      {d.open.length === 0 ? (
        <Empty icon={<ShieldCheck />} title={d.checked_at ? 'No problems found' : 'Runs with the next collection'}>
          Checks TLS, password storage and policy, accounts without passwords, anonymous and remote administrator logins, overly broad privileges
          {server.db_type === 'postgresql' ? ', pg_hba.conf rules and the public schema' : server.db_type === 'sqlserver' ? ', xp_cmdshell and other risky options' : ', file import and export'}.
        </Empty>
      ) : d.open.map((f: any) => (
        <Card key={f.id} title={<><SeverityBadge severity={f.severity} /> {f.title}</>}>
          <p>{f.detail}</p>
          {f.fix && <CodeBlock code={f.fix} label="Suggested fix" />}
          <p className="muted small">First seen {ago(f.first_seen)}</p>
        </Card>
      ))}
      {d.resolved.length > 0 && (
        <Card title="Fixed recently">
          <ul className="list">{d.resolved.map((f: any) => (
            <li key={f.id} className="list-row"><SeverityBadge severity={f.severity} /><div className="grow">{f.title}</div><span className="muted small">fixed {ago(f.resolved_at)}</span></li>
          ))}</ul>
        </Card>
      )}
    </div>
  );
}
