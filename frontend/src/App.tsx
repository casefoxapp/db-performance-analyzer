/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useCallback, useEffect, useState } from 'react';
import { Database, LayoutDashboard, LogOut, Moon, Plus, Settings as SettingsIcon, Sun } from 'lucide-react';
import { api, getToken, isAdmin, post, Server, setRole, setToken, setUnauthorizedHandler } from './api';
import { engineShort } from './format';
import { Notice, StatusDot } from './components/ui';
import Overview from './pages/Overview';
import ServerPage from './pages/ServerPage';
import AddServer from './pages/AddServer';
import Settings from './pages/Settings';

export type Route = { page: 'overview' } | { page: 'server'; id: number; tab: string } | { page: 'add' } | { page: 'settings'; tab?: string };

function parseHash(): Route {
  const parts = window.location.hash.replace(/^#\/?/, '').split('/');
  if (parts[0] === 'servers' && parts[1]) return { page: 'server', id: Number(parts[1]), tab: parts[2] || 'health' };
  if (parts[0] === 'add') return { page: 'add' };
  if (parts[0] === 'settings') return { page: 'settings', tab: parts[1] };
  return { page: 'overview' };
}

export function go(path: string) { window.location.hash = path; }

export function serverStatus(s: Server): 'ok' | 'warning' | 'critical' | 'off' | 'error' {
  if (!s.enabled) return 'off';
  if (s.last_error) return 'error';
  const a = s.open_anomalies || {};
  if (a.critical) return 'critical';
  if (a.warning) return 'warning';
  return 'ok';
}

function useTheme() {
  const [theme, setTheme] = useState<string>(localStorage.getItem('dpa_theme') || '');
  useEffect(() => {
    if (theme) document.documentElement.dataset.theme = theme; else delete document.documentElement.dataset.theme;
    localStorage.setItem('dpa_theme', theme);
  }, [theme]);
  const dark = theme ? theme === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
  return [dark, () => setTheme(dark ? 'light' : 'dark')] as const;
}

export default function App() {
  const [authed, setAuthed] = useState(!!getToken());
  const [route, setRoute] = useState<Route>(parseHash());
  const [servers, setServers] = useState<Server[]>([]);
  const [dark, toggleTheme] = useTheme();
  const [, setRoleTick] = useState(0);

  useEffect(() => {
    setUnauthorizedHandler(() => setAuthed(false));
    const onHash = () => setRoute(parseHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const refreshServers = useCallback(async () => {
    try { setServers(await api<Server[]>('/servers')); } catch { /* shown on pages */ }
  }, []);

  useEffect(() => {
    if (!authed) return;
    api('/me').then((m) => { setRole(m.role); setRoleTick((n) => n + 1); }).catch(() => {});
    refreshServers();
    const t = window.setInterval(refreshServers, 20000);
    return () => window.clearInterval(t);
  }, [authed, refreshServers]);

  if (!authed) return <Login onDone={() => setAuthed(true)} />;

  const active = (p: string, id?: number) =>
    (route.page === p && (id === undefined || (route.page === 'server' && route.id === id))) ? 'nav-item active' : 'nav-item';

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand"><Database size={22} /><div><b>CaseFox</b><small>DB Performance Analyzer</small></div></div>
        <button className={active('overview')} onClick={() => go('/')}><LayoutDashboard size={17} />Overview</button>
        <div className="nav-label">Servers</div>
        <div className="nav-servers">
          {servers.map((s) => (
            <button key={s.id} className={active('server', s.id)} onClick={() => go(`/servers/${s.id}/health`)}>
              <StatusDot status={serverStatus(s)} label={serverStatus(s)} />
              <span className="nav-text">{s.name}</span>
              <small className="nav-engine">{engineShort(s.db_type)}</small>
            </button>
          ))}
          <button className={active('add') + ' admin-only'} onClick={() => go('/add')}><Plus size={17} />Add server</button>
        </div>
        <div className="sidebar-foot">
          <button className={active('settings')} onClick={() => go('/settings')}><SettingsIcon size={17} />Settings</button>
          <div className="row-gap">
            <button className="ghost icon" onClick={toggleTheme} title={dark ? 'Light theme' : 'Dark theme'}>{dark ? <Sun size={17} /> : <Moon size={17} />}</button>
            <button className="ghost icon" title="Sign out" onClick={() => { setToken(''); setAuthed(false); }}><LogOut size={17} /></button>
          </div>
          <a className="credit" href="https://casefox.com" target="_blank" rel="noopener noreferrer">by CaseFox · casefox.com</a>
        </div>
      </aside>
      <main className="main">
        {!isAdmin() && <div className="readonly-banner">Read-only account: you can view everything, but changes are made by an administrator.</div>}
        {route.page === 'overview' && <Overview servers={servers} />}
        {route.page === 'server' && <ServerPage key={route.id} id={route.id} tab={route.tab} onChanged={refreshServers} />}
        {route.page === 'add' && <AddServer onSaved={(id) => { refreshServers(); go(`/servers/${id}/health`); }} />}
        {route.page === 'settings' && <Settings tab={route.tab} />}
      </main>
    </div>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [setup, setSetup] = useState<boolean | null>(null);
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [code, setCode] = useState('');
  const [codeHint, setCodeHint] = useState<string | null>(null);
  const [locked, setLocked] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetch('/api/setup/status').then((r) => r.json()).then((x) => {
      setSetup(x.setup_required);
      setCodeHint(x.setup_code_required ? x.setup_code_hint : null);
      setLocked(x.entitlement_error || null);
    }).catch(() => setSetup(false));
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    if (setup && password !== confirm) { setError('The passwords do not match.'); return; }
    setBusy(true);
    try {
      const x = await post<{ token: string }>(setup ? '/setup' : '/auth/login', setup ? { username, password, setup_code: code } : { username, password });
      setToken(x.token);
      onDone();
    } catch (err: any) { setError(err.message); } finally { setBusy(false); }
  }

  if (setup === null) return <main className="center"><div className="muted">Loading…</div></main>;
  return (
    <main className="center auth-bg">
      <form className="card auth" onSubmit={submit}>
        <div className="brand big"><Database size={28} /><div><b>CaseFox DB Performance Analyzer</b><small>MySQL, PostgreSQL &amp; SQL Server</small></div></div>
        <h2>{setup ? 'Create the administrator account' : 'Sign in'}</h2>
        {locked && <Notice tone="error">{locked}</Notice>}
        {setup && <p className="muted">This is a new installation. Choose a username and a password of at least 12 characters.</p>}
        {setup && codeHint && <label>Setup code<input value={code} onChange={(e) => setCode(e.target.value)} required autoComplete="off" spellCheck={false} />
          <small className="muted" style={{ fontWeight: 400 }}>Enter {codeHint}. This stops anyone else from claiming a new server.</small></label>}
        <label>Username<input autoFocus value={username} onChange={(e) => setUsername(e.target.value)} required minLength={3} autoComplete="username" /></label>
        <label>Password<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={setup ? 12 : 1}
          autoComplete={setup ? 'new-password' : 'current-password'} /></label>
        {setup && <label>Confirm password<input type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required minLength={12} autoComplete="new-password" /></label>}
        <button className="primary" disabled={busy}>{busy ? 'Please wait…' : setup ? 'Create account' : 'Sign in'}</button>
        {error && <Notice tone="error">{error}</Notice>}
        {!setup && <p className="muted small">Forgot the password? On the server run <code>docker compose exec dpa python -m app.reset_password admin</code></p>}
      </form>
    </main>
  );
}
