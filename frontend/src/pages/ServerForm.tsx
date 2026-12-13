/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { Checklist, CodeBlock, Spinner, Toggle } from '../components/ui';

export interface ServerFormValue {
  name: string; db_type: 'mysql' | 'postgresql' | 'sqlserver'; host: string; port: string; database_name: string; username: string;
  password: string; ssl_mode: string; collect_interval_sec: string; environment: string; enabled: boolean;
}

export const emptyServer: ServerFormValue = {
  name: '', db_type: 'mysql', host: '', port: '3306', database_name: '', username: 'dpa_monitor', password: '',
  ssl_mode: 'prefer', collect_interval_sec: '60', environment: 'production', enabled: true,
};

export function toPayload(f: ServerFormValue) {
  return { ...f, port: Number(f.port), collect_interval_sec: Number(f.collect_interval_sec), database_name: f.database_name || null };
}

export function setupSql(engine: string, user: string) {
  const u = user || 'dpa_monitor';
  if (engine === 'sqlserver') return `-- Run as an administrator (sysadmin) on the SQL Server instance\nCREATE LOGIN ${u} WITH PASSWORD = 'choose-a-strong-password';\nGRANT VIEW SERVER STATE TO ${u};  -- SQL Server 2022+: VIEW SERVER PERFORMANCE STATE\nGRANT VIEW ANY DEFINITION TO ${u};\nUSE your_app_db;\nCREATE USER ${u} FOR LOGIN ${u};\nGRANT VIEW DATABASE STATE TO ${u};\nGRANT SHOWPLAN TO ${u};  -- optional: estimated plans for index checks and plan-change tracking`;
  return engine === 'mysql'
    ? `-- Run as an administrator on the MySQL server\nCREATE USER '${u}'@'%' IDENTIFIED BY 'choose-a-strong-password';\nGRANT SELECT ON performance_schema.* TO '${u}'@'%';\nGRANT PROCESS, REPLICATION CLIENT ON *.* TO '${u}'@'%';\n-- For EXPLAIN-based validation and table statistics, per application schema:\nGRANT SELECT ON your_app_db.* TO '${u}'@'%';\n-- Optional: don't record this app's own monitoring statements (lasts until MySQL restarts)\nINSERT INTO performance_schema.setup_actors (HOST, USER, ROLE, ENABLED, HISTORY) VALUES ('%', '${u}', '%', 'NO', 'NO');`
    : `-- Run as a superuser, in the database you will monitor\n-- (postgresql.conf: shared_preload_libraries = 'pg_stat_statements', then restart)\nCREATE EXTENSION IF NOT EXISTS pg_stat_statements;\nCREATE EXTENSION IF NOT EXISTS hypopg;  -- optional: what-if index testing\nCREATE ROLE ${u} LOGIN PASSWORD 'choose-a-strong-password';\nGRANT pg_monitor TO ${u};\nGRANT pg_read_all_data TO ${u};  -- PostgreSQL 14+, lets EXPLAIN plan your queries\n-- Optional: don't record this app's own monitoring statements\nALTER ROLE ${u} SET pg_stat_statements.track = 'none';`;
}

export function ServerForm({ value, onChange, passwordOptional, onTest, testing, checklist }: {
  value: ServerFormValue; onChange: (v: ServerFormValue) => void; passwordOptional?: boolean;
  onTest: () => void; testing: boolean; checklist: any;
}) {
  const f = value;
  const set = (k: keyof ServerFormValue, v: any) => onChange({ ...f, [k]: v });
  const [showSql, setShowSql] = useState(!passwordOptional);
  return (
    <div className="form-grid">
      <div className="stack">
        <label>Display name<input required value={f.name} onChange={(e) => set('name', e.target.value)} placeholder="e.g. Orders primary" /></label>
        {!passwordOptional && (
          <label>Database engine
            <select value={f.db_type} onChange={(e) => onChange({ ...f, db_type: e.target.value as any, port: ({ mysql: '3306', postgresql: '5432', sqlserver: '1433' } as any)[e.target.value] })}>
              <option value="mysql">MySQL / MariaDB / Aurora MySQL</option><option value="postgresql">PostgreSQL / Aurora PostgreSQL</option>
              <option value="sqlserver">SQL Server / Azure SQL / RDS SQL Server</option>
            </select>
          </label>
        )}
        <div className="row2">
          <label>Host<input required value={f.host} onChange={(e) => set('host', e.target.value)} placeholder="db.internal or 10.0.0.5" /></label>
          <label>Port<input required type="number" value={f.port} onChange={(e) => set('port', e.target.value)} /></label>
        </div>
        <label>{f.db_type === 'postgresql' ? 'Database (where pg_stat_statements is installed)' : f.db_type === 'sqlserver' ? 'Application database' : 'Default schema (optional)'}
          <input value={f.database_name} onChange={(e) => set('database_name', e.target.value)} placeholder={f.db_type === 'postgresql' ? 'postgres' : f.db_type === 'sqlserver' ? 'your_app_db' : ''} /></label>
        <div className="row2">
          <label>Monitoring user<input required value={f.username} onChange={(e) => set('username', e.target.value)} autoComplete="off" /></label>
          <label>Password<input type="password" required={!passwordOptional} value={f.password} onChange={(e) => set('password', e.target.value)}
            placeholder={passwordOptional ? 'unchanged' : ''} autoComplete="new-password" /></label>
        </div>
        <div className="row2">
          <label>TLS
            <select value={f.ssl_mode} onChange={(e) => set('ssl_mode', e.target.value)}>
              <option value="disable">Off</option><option value="prefer">Prefer</option><option value="require">Require (no certificate check)</option>
              <option value="verify-ca">Verify certificate</option>{f.db_type === 'postgresql' && <option value="verify-full">Verify certificate and host</option>}
            </select>
          </label>
          <label>Collect every
            <select value={f.collect_interval_sec} onChange={(e) => set('collect_interval_sec', e.target.value)}>
              {[15, 30, 60, 120, 300, 600].map((s) => <option key={s} value={s}>{s < 60 ? `${s} seconds` : `${s / 60} minute${s > 60 ? 's' : ''}`}</option>)}
            </select>
          </label>
        </div>
        <div className="row2">
          <label>Environment
            <select value={f.environment} onChange={(e) => set('environment', e.target.value)}>
              {['production', 'staging', 'development', 'test'].map((x) => <option key={x}>{x}</option>)}
            </select>
          </label>
          <div className="toggle-cell"><Toggle checked={f.enabled} onChange={(v) => set('enabled', v)} label="Monitoring on" /></div>
        </div>
        <button type="button" className="secondary" onClick={onTest} disabled={testing || !f.host || !f.username}>
          {testing ? <Spinner /> : <ShieldCheck size={16} />}Test connection and permissions
        </button>
      </div>
      <div className="stack">
        {checklist ? <Checklist items={checklist.items} /> : (
          <div className="muted small">Test the connection to see a checklist of what's working and the exact SQL to fix anything that isn't.</div>
        )}
        <button type="button" className="link" onClick={() => setShowSql(!showSql)}>{showSql ? 'Hide' : 'Show'} the SQL to create a monitoring user</button>
        {showSql && <CodeBlock code={setupSql(f.db_type, f.username)} />}
        <p className="muted small">Use a dedicated, read-only account. The app never changes data, settings or indexes on your server.
          Inside Docker, <code>localhost</code> means the app's own container: use the database's address, or <code>host.docker.internal</code> for a database on the Docker host.</p>
      </div>
    </div>
  );
}
