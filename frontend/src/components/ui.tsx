/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { ReactNode, useState } from 'react';
import { AlertTriangle, Check, CheckCircle2, Copy, Info, Loader2, XCircle } from 'lucide-react';

export function Spinner({ label }: { label?: string }) {
  return <span className="spinner"><Loader2 size={16} className="spin" />{label}</span>;
}

type Tone = 'neutral' | 'good' | 'warning' | 'serious' | 'critical' | 'accent' | 'ai';
export function Badge({ tone = 'neutral', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return <span className={`badge badge-${tone}`} title={title}>{children}</span>;
}

export function SeverityBadge({ severity }: { severity: string }) {
  const map: Record<string, [Tone, ReactNode]> = {
    critical: ['critical', <XCircle size={13} />], warning: ['warning', <AlertTriangle size={13} />],
    info: ['accent', <Info size={13} />],
  };
  const [tone, icon] = map[severity] || ['neutral', null];
  return <Badge tone={tone}>{icon}{severity}</Badge>;
}

export function StatusDot({ status, label }: { status: 'ok' | 'warning' | 'critical' | 'off' | 'error'; label?: string }) {
  return <span className={`dot dot-${status}`} title={label} aria-label={label} />;
}

export function Card({ title, actions, children, className = '' }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && <div className="card-head"><h3>{title}</h3><div className="card-actions">{actions}</div></div>}
      {children}
    </section>
  );
}

export function Empty({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return <div className="empty">{icon}<h3>{title}</h3>{children && <div className="muted">{children}</div>}</div>;
}

export function CodeBlock({ code, label }: { code: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(code); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
  };
  return (
    <div className="code">
      {label && <div className="code-label">{label}</div>}
      <pre>{code}</pre>
      <button type="button" className="ghost icon copy" onClick={copy} title="Copy">{copied ? <Check size={14} /> : <Copy size={14} />}</button>
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { key: T; label: ReactNode }[]; value: T; onChange: (k: T) => void }) {
  return (
    <nav className="tabs" role="tablist">
      {tabs.map((t) => (
        <button type="button" key={t.key} role="tab" aria-selected={value === t.key} className={value === t.key ? 'tab active' : 'tab'} onClick={() => onChange(t.key)}>
          {t.label}
        </button>
      ))}
    </nav>
  );
}

export function Segmented<T extends string | number>({ options, value, onChange }: { options: { value: T; label: string }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="segmented">
      {options.map((o) => (
        <button type="button" key={String(o.value)} className={o.value === value ? 'on' : ''} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}

export function Toggle({ checked, onChange, label, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="toggle">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch" />
      <span><b>{label}</b>{hint && <small>{hint}</small>}</span>
    </label>
  );
}

export function Stat({ label, value, sub, children }: { label: string; value: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {sub && <div className="stat-sub">{sub}</div>}
      {children}
    </div>
  );
}

export function Checklist({ items }: { items: { key: string; label: string; status: string; detail?: string; fix?: string | null }[] }) {
  return (
    <ul className="checklist">
      {items.map((i) => (
        <li key={i.key} className={`check-${i.status}`}>
          {i.status === 'ok' ? <CheckCircle2 size={18} /> : i.status === 'warn' ? <AlertTriangle size={18} /> : <XCircle size={18} />}
          <div>
            <b>{i.label}</b>{i.detail && <span className="muted"> — {i.detail}</span>}
            {i.fix && <CodeBlock code={i.fix} />}
          </div>
        </li>
      ))}
    </ul>
  );
}

export function Notice({ tone = 'info', children, onClose }: { tone?: 'info' | 'error' | 'success'; children: ReactNode; onClose?: () => void }) {
  return (
    <div className={`notice notice-${tone}`} role={tone === 'error' ? 'alert' : 'status'}>
      <div>{children}</div>
      {onClose && <button type="button" className="ghost icon" onClick={onClose} aria-label="Dismiss">×</button>}
    </div>
  );
}

/** Small, safe Markdown subset for AI answers: paragraphs, headings, lists, bold, inline code, code fences. */
export function Markdown({ text }: { text: string }) {
  const parts = (text || '').split(/```(\w*)\n?([\s\S]*?)```/g);
  const out: ReactNode[] = [];
  for (let i = 0; i < parts.length; i++) {
    if (i % 3 === 1) continue;
    if (i % 3 === 2) { out.push(<CodeBlock key={i} code={parts[i].trimEnd()} />); continue; }
    const blocks = parts[i].split(/\n\s*\n/);
    blocks.forEach((b, j) => {
      const lines = b.split('\n').filter((l) => l.trim());
      if (!lines.length) return;
      if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
        const ordered = /^\s*\d+\./.test(lines[0]);
        const items = lines.map((l, k) => <li key={k}>{inline(l.replace(/^\s*([-*]|\d+\.)\s+/, ''))}</li>);
        out.push(ordered ? <ol key={`${i}-${j}`}>{items}</ol> : <ul key={`${i}-${j}`}>{items}</ul>);
      } else if (/^#{1,4}\s/.test(lines[0])) {
        out.push(<h4 key={`${i}-${j}`}>{inline(lines[0].replace(/^#+\s/, ''))}</h4>);
        if (lines.length > 1) out.push(<p key={`${i}-${j}p`}>{inline(lines.slice(1).join(' '))}</p>);
      } else {
        out.push(<p key={`${i}-${j}`}>{inline(lines.join(' '))}</p>);
      }
    });
  }
  return <div className="md">{out}</div>;
}

function inline(s: string): ReactNode[] {
  return s.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).map((p, i) =>
    p.startsWith('`') && p.endsWith('`') ? <code key={i}>{p.slice(1, -1)}</code>
      : p.startsWith('**') && p.endsWith('**') ? <b key={i}>{p.slice(2, -2)}</b> : p);
}
