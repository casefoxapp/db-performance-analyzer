/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api, post, Server } from '../api';
import { go } from '../App';
import { Badge, Notice, Tabs } from '../components/ui';
import { ago, engineLabel } from '../format';
import HealthTab from './tabs/HealthTab';
import QueriesTab from './tabs/QueriesTab';
import AdvisorTab from './tabs/AdvisorTab';
import SchemaTab from './tabs/SchemaTab';
import ActivityTab from './tabs/ActivityTab';
import AiTab from './tabs/AiTab';
import ServerSettingsTab from './tabs/ServerSettingsTab';
import ImpactTab from './tabs/ImpactTab';
import TuningTab from './tabs/TuningTab';
import StorageTab from './tabs/StorageTab';
import CompareTab from './tabs/CompareTab';
import ReleasesTab from './tabs/ReleasesTab';
import LocksTab from './tabs/LocksTab';
import AppsTab from './tabs/AppsTab';
import ReplicationTab from './tabs/ReplicationTab';
import SecurityTab from './tabs/SecurityTab';

const TABS = [
  { key: 'health', label: 'Health' },
  { key: 'queries', label: 'Queries' },
  { key: 'releases', label: 'Releases & regressions' },
  { key: 'apps', label: 'Applications' },
  { key: 'locks', label: 'Locks & deadlocks' },
  { key: 'advisor', label: 'Index Advisor' },
  { key: 'impact', label: 'Index impact' },
  { key: 'tuning', label: 'Tuning' },
  { key: 'compare', label: 'Compare' },
  { key: 'storage', label: 'Storage & changes' },
  { key: 'replication', label: 'Replication' },
  { key: 'security', label: 'Security' },
  { key: 'ai', label: 'AI Assistant' },
  { key: 'activity', label: 'Live activity' },
  { key: 'schema', label: 'Schema' },
  { key: 'settings', label: 'Settings' },
];

export default function ServerPage({ id, tab, onChanged }: { id: number; tab: string; onChanged: () => void }) {
  const [server, setServer] = useState<Server | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');

  const load = useCallback(() => api<Server>(`/servers/${id}`).then(setServer).catch((e) => setError(e.message)), [id]);
  useEffect(() => { load(); const t = window.setInterval(load, 30000); return () => window.clearInterval(t); }, [load]);

  async function collect() {
    setBusy(true); setMsg('');
    try { const r = await post(`/servers/${id}/collect`); setMsg(`Collected ${r.collected_patterns} query patterns.`); load(); onChanged(); }
    catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }

  if (!server) return <div className="page">{error ? <Notice tone="error">{error}</Notice> : <div className="muted">Loading…</div>}</div>;
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{server.name}</h1>
          <p className="muted">
            {engineLabel(server.db_type)} {server.server_version || ''} · {server.host}:{server.port}{server.database_name ? ` / ${server.database_name}` : ''}
            {' '}· <Badge>{server.environment}</Badge> · <span title={server.enabled ? `Collected on the server every ${server.collect_interval_sec || 60} s, even when no one has this page open.` : 'Collection is paused for this server (Settings tab).'}>collected {ago(server.last_collected_at)}{server.enabled ? ` · every ${server.collect_interval_sec || 60} s in the background` : ''}</span>
            {!server.enabled && <> · <Badge tone="warning">paused</Badge></>}
          </p>
        </div>
        <button className="secondary admin-only" onClick={collect} disabled={busy}><RefreshCw size={16} className={busy ? 'spin' : ''} />Collect now</button>
      </div>
      {server.last_error && <Notice tone="error">Last collection failed: {server.last_error}. <a href={`#/servers/${id}/settings`}>Check the connection</a></Notice>}
      {error && <Notice tone="error" onClose={() => setError('')}>{error}</Notice>}
      {msg && <Notice tone="success" onClose={() => setMsg('')}>{msg}</Notice>}
      <Tabs tabs={TABS} value={tab} onChange={(k) => go(`/servers/${id}/${k}`)} />
      <div className="tab-body">
        {tab === 'health' && <HealthTab server={server} />}
        {tab === 'queries' && <QueriesTab server={server} />}
        {tab === 'advisor' && <AdvisorTab server={server} />}
        {tab === 'impact' && <ImpactTab server={server} />}
        {tab === 'tuning' && <TuningTab server={server} />}
        {tab === 'compare' && <CompareTab server={server} />}
        {tab === 'releases' && <ReleasesTab server={server} />}
        {tab === 'apps' && <AppsTab server={server} />}
        {tab === 'locks' && <LocksTab server={server} />}
        {tab === 'replication' && <ReplicationTab server={server} />}
        {tab === 'security' && <SecurityTab server={server} />}
        {tab === 'storage' && <StorageTab server={server} />}
        {tab === 'ai' && <AiTab server={server} />}
        {tab === 'activity' && <ActivityTab server={server} />}
        {tab === 'schema' && <SchemaTab server={server} />}
        {tab === 'settings' && <ServerSettingsTab server={server} onChanged={() => { load(); onChanged(); }} />}
      </div>
    </div>
  );
}
