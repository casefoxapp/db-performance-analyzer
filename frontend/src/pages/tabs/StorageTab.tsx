/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useEffect, useState } from 'react';
import { Archive, GitCommitHorizontal, HardDrive } from 'lucide-react';
import { api, Server } from '../../api';
import { LineChart } from '../../components/charts';
import { Badge, Card, CodeBlock, Empty, Notice, SeverityBadge, Stat } from '../../components/ui';
import { ago, bytes, num } from '../../format';

const KIND: Record<string, [string, any]> = {
  table_added: ['Table added', 'good'], table_dropped: ['Table dropped', 'critical'],
  column_added: ['Column added', 'neutral'], column_dropped: ['Column dropped', 'warning'], column_changed: ['Column type changed', 'warning'],
  index_added: ['Index added', 'accent'], index_dropped: ['Index dropped', 'warning'], index_changed: ['Index changed', 'warning'],
};

export default function StorageTab({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [changes, setChanges] = useState<any[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    api(`/servers/${server.id}/storage`).then(setData).catch((e) => setError(e.message));
    api(`/servers/${server.id}/changes`).then((d) => setChanges(d.changes)).catch((e) => setError(e.message));
  }, [server.id]);

  if (error) return <Notice tone="error">{error}</Notice>;
  if (!data) return <div className="muted">Loading…</div>;
  const f = data.forecast;
  return (
    <div className="stack">
      <div className="stats">
        <Stat label="Size now" value={bytes(data.current_bytes)} sub={server.db_type === 'mysql' ? 'analyzed schemas, data + indexes' : 'tables + indexes'} />
        <Stat label="Growth per day" value={f ? bytes(f.per_day) : '—'} sub={f ? 'average over the history' : 'needs a few days of history'} />
        <Stat label="In 90 days" value={f ? bytes(f.in_90_days) : '—'} sub="if growth continues" />
        <Stat label="In a year" value={f ? bytes(f.in_365_days) : '—'} sub="if growth continues" />
      </div>
      <Card title={<><HardDrive size={18} />Total size</>}>
        {data.total.length < 2
          ? <Empty title="Collecting history">Sizes are recorded every few hours with the schema inventory.</Empty>
          : <LineChart points={data.total} unit="bytes" height={180} label="Size" />}
      </Card>
      <Card title="Table health">
        {data.health.length === 0 ? <Empty title="No bloat or fragmentation found" /> : (
          <div className="stack">{data.health.map((h: any, i: number) => (
            <div key={i} className="finding">
              <div className="row-gap"><SeverityBadge severity={h.severity} /><code>{h.schema}.{h.table}</code><b>{h.title}</b>
                <span className="muted small">{bytes(h.size_bytes)}</span></div>
              <p className="small">{h.detail}</p>
              <CodeBlock code={h.sql} />
            </div>
          ))}</div>
        )}
      </Card>
      <Card title="Fastest-growing tables">
        {data.tables.length === 0 ? <Empty title="No size history yet" /> : (
          <div className="tablewrap"><table className="table">
            <thead><tr><th>Table</th><th className="num">Size</th><th className="num">Rows</th><th className="num">Growth / day</th><th className="num">Rows / day</th></tr></thead>
            <tbody>{data.tables.slice(0, 30).map((t: any) => (
              <tr key={t.schema + t.table}><td><code>{t.schema}.{t.table}</code></td><td className="num">{bytes(t.size_bytes)}</td>
                <td className="num">{num(t.rows, 0)}</td><td className="num">{t.growth_bytes_per_day === null ? '—' : bytes(t.growth_bytes_per_day)}</td>
                <td className="num">{t.growth_rows_per_day === null ? '—' : num(t.growth_rows_per_day, 0)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      <Partitioning server={server} />
      <Card title={<><GitCommitHorizontal size={18} />Schema changes</>}>
        <p className="muted small">Detected by comparing schema inventories, so each change is shown with the window it happened in.
          Line these up with the Health charts when something changed speed.</p>
        {!changes ? <div className="muted">Loading…</div> : changes.length === 0 ? <Empty title="No changes detected in the last 90 days" /> : (
          <div className="tablewrap"><table className="table compact">
            <thead><tr><th>When</th><th>Change</th><th>Table</th><th>Object</th><th>Detail</th></tr></thead>
            <tbody>{changes.map((c) => {
              const [label, tone] = KIND[c.kind] || [c.kind, 'neutral'];
              return <tr key={c.id}><td title={`between ${c.previous_at} and ${c.detected_at}`}>{ago(c.detected_at)}</td>
                <td><Badge tone={tone}>{label}</Badge></td><td><code>{c.schema_name}.{c.table_name}</code></td>
                <td><code>{c.object_name}</code></td><td className="small">{c.detail}</td></tr>;
            })}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  );
}

function Partitioning({ server }: { server: Server }) {
  const [d, setD] = useState<any>(null);
  useEffect(() => { api(`/servers/${server.id}/partitioning`).then(setD).catch(() => setD(null)); }, [server.id]);
  if (!d) return null;
  return (
    <Card title={<><Archive size={18} />Partitioning and archiving</>}>
      <p className="muted small">Large tables (over {num(d.min_rows, 0)} rows or {bytes(d.min_bytes)}) with a date column. Monthly partitions help when queries filter
        on a date range and turn deleting old data into dropping a partition; otherwise moving old rows to an archive table keeps the working set small.
        Test on a copy first: these are big changes.</p>
      {(d.items || []).length === 0 ? <Empty title="No candidates">No large table with a date column needs it right now.</Empty> : (
        <div className="stack">{d.items.map((it: any) => (
          <div key={it.schema + it.table} className="finding">
            <div className="row-gap"><Badge tone={it.kind === 'partition' ? 'accent' : 'neutral'}>{it.kind === 'partition' ? 'partition by month' : 'archive old rows'}</Badge>
              <code>{it.schema}.{it.table}</code><span className="muted small">{num(it.rows, 0)} rows · {bytes(it.size_bytes)}
                {it.rows_per_day ? ` · +${num(it.rows_per_day, 0)} rows/day` : ''} · by <code>{it.column}</code></span></div>
            <p className="small">{it.reason}</p>
            {it.warnings.map((w: string, i: number) => <div key={i} className="small text-warn">⚠ {w}</div>)}
            {it.partition_sql && <CodeBlock label="Partitioning" code={it.partition_sql} />}
            {it.archive_sql && <CodeBlock label="Archive rows older than 12 months" code={it.archive_sql} />}
          </div>
        ))}</div>
      )}
    </Card>
  );
}