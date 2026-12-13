/* Copyright 2026 CaseFox (https://casefox.com) | SPDX-License-Identifier: Apache-2.0 */
import { useState } from 'react';
import { post } from '../api';
import { Card, Notice } from '../components/ui';
import { emptyServer, ServerForm, toPayload } from './ServerForm';

export default function AddServer({ onSaved }: { onSaved: (id: number) => void }) {
  const [f, setF] = useState(emptyServer);
  const [checklist, setChecklist] = useState<any>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  async function test() {
    setTesting(true); setError('');
    try { setChecklist(await post('/servers/preflight', toPayload(f))); } catch (e: any) { setError(e.message); } finally { setTesting(false); }
  }
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true); setError('');
    try { const r = await post('/servers', toPayload(f)); onSaved(r.id); } catch (e: any) { setError(e.message); } finally { setSaving(false); }
  }

  return (
    <div className="page">
      <div className="page-head"><div><h1>Add a database server</h1><p className="muted">Monitoring starts as soon as you save.</p></div></div>
      <form onSubmit={save}>
        <Card>
          <ServerForm value={f} onChange={(v) => { setF(v); }} onTest={test} testing={testing} checklist={checklist} />
          {error && <Notice tone="error">{error}</Notice>}
          {checklist && !checklist.ok && <Notice tone="info">Some checks failed. You can still save; collection will start working once they are fixed.</Notice>}
          <div className="form-actions"><button className="primary" disabled={saving}>{saving ? 'Saving…' : 'Save and start monitoring'}</button></div>
        </Card>
      </form>
    </div>
  );
}
