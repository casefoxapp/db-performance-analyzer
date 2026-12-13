/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { Fragment, useEffect, useState } from 'react';
import { RefreshCw, Search, Table2 } from 'lucide-react';
import { api, post, Server } from '../../api';
import { Badge, Card, Empty, Notice } from '../../components/ui';
import { ago, bytes, num } from '../../format';

export default function SchemaTab({ server }: { server: Server }) {
  const [data, setData] = useState<any>(null);
  const [filter, setFilter] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = () => api(`/servers/${server.id}/schema`).then(setData).catch((e) => setError(e.message));
  useEffect(() => { load(); }, [server.id]);

  async function refresh() {
    setBusy(true); setError('');
    try { await post(`/servers/${server.id}/schema/refresh`); await load(); } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }

  const tables: any[] = (data?.tables || []).filter((t: any) => !filter || `${t.schema}.${t.name}`.toLowerCase().includes(filter.toLowerCase()));
  const pg = server.db_type === 'postgresql';
  return (
    <div className="stack">
      <div className="toolbar">
        <div className="search"><Search size={16} /><input placeholder="Filter tables" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
        <div className="row-gap">
          <span className="muted small">Inventory from {ago(data?.collected_at)}</span>
          <button className="secondary" onClick={refresh} disabled={busy}><RefreshCw size={16} className={busy ? 'spin' : ''} />Refresh</button>
        </div>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {!data ? <div className="muted">Loading…</div> : !tables.length ? <Empty icon={<Table2 />} title="No tables yet">The schema inventory is read on the first collection and every 6 hours.</Empty> : (
        <Card>
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>Table</th><th className="num">Rows</th><th className="num">Data</th><th className="num">Indexes</th><th className="num">Index size</th>
                {pg ? <><th className="num">Seq scans</th><th className="num">Dead rows</th></> : <th className="num">Rows read by full scans</th>}<th /></tr></thead>
              <tbody>
                {tables.map((t) => {
                  const key = `${t.schema}.${t.name}`;
                  const st = t.stats || {};
                  return (
                    <Fragment key={key}>
                      <tr className="clickable" onClick={() => setOpen(open === key ? null : key)}>
                        <td><b>{t.name}</b> <span className="muted small">{t.schema}</span></td>
                        <td className="num">{num(t.rows, 0)}</td>
                        <td className="num">{bytes(t.data_bytes)}</td>
                        <td className="num">{t.indexes.length}</td>
                        <td className="num">{bytes(t.index_bytes)}</td>
                        {pg ? <><td className="num">{num(st.seq_scan, 0)}</td><td className="num">{num(st.n_dead_tup, 0)}</td></> : <td className="num">{num(st.full_scan_rows_read, 0)}</td>}
                        <td>{!t.has_pk && <Badge tone="warning">no primary key</Badge>}</td>
                      </tr>
                      {open === key && (
                        <tr className="detail-row"><td colSpan={8}>
                          <div className="chart-grid two">
                            <div>
                              <h4>Indexes</h4>
                              <table className="table compact"><tbody>
                                {t.indexes.map((i: any) => (
                                  <tr key={i.name}><td><code>{i.name}</code></td><td>{i.columns.join(', ')}{i.include?.length ? <span className="muted"> INCLUDE {i.include.join(', ')}</span> : null}</td>
                                    <td>{i.primary ? <Badge tone="accent">primary</Badge> : i.unique ? <Badge>unique</Badge> : null}{i.partial && <Badge>partial</Badge>}{i.visible === false && <Badge tone="warning">invisible</Badge>}</td>
                                    <td className="num muted">{i.scans == null ? '' : `${num(i.scans, 0)} reads`}</td></tr>
                                ))}
                              </tbody></table>
                            </div>
                            <div>
                              <h4>Columns</h4>
                              <table className="table compact"><tbody>
                                {t.columns.map((c: any) => (
                                  <tr key={c.name}><td><code>{c.name}</code></td><td className="muted">{c.type}{c.nullable ? '' : ' not null'}</td>
                                    <td className="num muted">{c.ndv ? `~${num(c.ndv, 0)} distinct` : ''}</td></tr>
                                ))}
                              </tbody></table>
                            </div>
                          </div>
                        </td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
