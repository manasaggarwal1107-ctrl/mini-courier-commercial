// API keys and webhooks (Phase 14). Secrets are shown once and never stored in the browser.
import { useState } from 'react';
import { api, errorMessage, orgPath } from '../api';
import { Badge, Button, Card, DataTable, Empty, Modal, Notice, PageHeader } from '../components/ui';
import { TextInput, fmtDateTime, label } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

interface Key { id: string; name: string; prefix: string; scopes: string[]; created_at: string; expires_at: string | null; last_used_at: string | null; revoked_at: string | null }
interface Hook { id: string; url: string; events: string[]; active: boolean; secret_generation: number; created_at: string }

export function IntegrationsPage() {
  const keys = useResource<{ items: Key[]; scopes: string[] }>(orgPath('/api-keys'));
  const hooks = useResource<{ items: Hook[]; events: string[] }>(orgPath('/webhooks'));
  const toast = useToast();
  const [secret, setSecret] = useState<{ title: string; value: string } | null>(null);
  const [newKey, setNewKey] = useState(false);
  const [newHook, setNewHook] = useState(false);
  return (
    <>
      <PageHeader title="API & webhooks" subtitle="Connect your own systems. Full reference: docs/integrations/API_GUIDE.md." />
      {secret && <Modal title={secret.title} onClose={() => setSecret(null)} description="Copy it now. It will not be shown again in this form.">
        <code className="block break-all rounded-md bg-ink-800 p-3 font-mono text-sm" data-testid="one-time-secret">{secret.value}</code>
        <div className="mt-3 flex justify-end"><Button onClick={() => void navigator.clipboard?.writeText(secret.value)}>Copy</Button></div>
      </Modal>}
      <div className="space-y-4">
        <Loadable state={keys} label="Loading API keys">{(k) => (
          <Card title="API keys" subtitle="A key acts with its creator's current role, limited to its scopes." actions={<Button icon="plus" onClick={() => setNewKey(true)}>New key</Button>} pad={false}>
            <DataTable caption="API keys" captionHidden rows={k.items} rowKey={(r) => r.id} empty={<Empty icon="key" title="No API keys" />} columns={[
              { key: 'n', header: 'Name', render: (r) => r.name },
              { key: 'p', header: 'Key', render: (r) => <span className="font-mono">{r.prefix}…</span> },
              { key: 's', header: 'Scopes', render: (r) => <span className="text-xs">{r.scopes.join(', ')}</span> },
              { key: 'u', header: 'Last used', render: (r) => fmtDateTime(r.last_used_at) },
              { key: 'st', header: 'Status', render: (r) => r.revoked_at ? <Badge tone="neutral">Revoked</Badge> : <Badge tone="good">Active</Badge> },
              { key: 'a', header: '', render: (r) => !r.revoked_at && <Button variant="ghost" onClick={async () => { await api.del(orgPath(`/api-keys/${r.id}`)); keys.reload(); }}>Revoke</Button> },
            ]} />
            {newKey && <NewKeyModal scopes={k.scopes} onClose={() => setNewKey(false)} onCreated={(v) => { setNewKey(false); setSecret({ title: 'Your new API key', value: v }); keys.reload(); }} />}
          </Card>)}
        </Loadable>
        <Loadable state={hooks} label="Loading webhooks">{(h) => (
          <Card title="Webhooks" subtitle="Signed with HMAC-SHA256 (Courier-Signature). Deliveries retry with backoff." actions={<Button icon="plus" onClick={() => setNewHook(true)}>New endpoint</Button>} pad={false}>
            <DataTable caption="Webhook endpoints" captionHidden rows={h.items} rowKey={(r) => r.id} empty={<Empty icon="link" title="No webhook endpoints" />} columns={[
              { key: 'u', header: 'URL', render: (r) => <span className="font-mono text-xs">{r.url}</span> },
              { key: 'e', header: 'Events', render: (r) => <span className="text-xs">{r.events.join(', ')}</span> },
              { key: 's', header: 'Status', render: (r) => <Badge tone={r.active ? 'good' : 'neutral'}>{r.active ? 'Active' : 'Disabled'}</Badge> },
              { key: 'a', header: '', render: (r) => <span className="flex gap-1">
                <Button variant="ghost" onClick={async () => { try { await api.post(orgPath(`/webhooks/${r.id}/test`), {}); toast('Test event queued', 'good'); } catch (e) { toast(errorMessage(e), 'bad'); } }}>Send test</Button>
                <Button variant="ghost" onClick={async () => { const res = await api.post<{ signing_secret: string }>(orgPath(`/webhooks/${r.id}/rotate-secret`), {}); setSecret({ title: 'New signing secret', value: res.signing_secret }); }}>Rotate secret</Button>
              </span> },
            ]} />
            {newHook && <NewHookModal events={h.events} onClose={() => setNewHook(false)} onCreated={(v) => { setNewHook(false); setSecret({ title: 'Webhook signing secret', value: v }); hooks.reload(); }} />}
          </Card>)}
        </Loadable>
        <Notice tone="info" title="Sandbox only">Integrations with geocoding, SMS, payment and accounting providers exist as interfaces; no external provider is connected.</Notice>
      </div>
    </>
  );
}

function Checks({ options, value, onChange, legend }: { options: string[]; value: string[]; onChange: (v: string[]) => void; legend: string }) {
  return (
    <fieldset><legend className="mb-1 text-xs font-medium text-fg2">{legend}</legend>
      <div className="grid gap-1 sm:grid-cols-2">{options.map((o) => (
        <label key={o} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={value.includes(o)}
          onChange={(e) => onChange(e.target.checked ? [...value, o] : value.filter((v) => v !== o))} />{o}</label>))}</div>
    </fieldset>
  );
}

function NewKeyModal({ scopes, onClose, onCreated }: { scopes: string[]; onClose: () => void; onCreated: (secret: string) => void }) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState<string[]>(['shipments:read']);
  return (
    <Modal title="Create API key" onClose={onClose}>
      <div className="space-y-3">
        <TextInput label="Name" value={name} onChange={(e) => setName(e.target.value)} data-autofocus />
        <Checks legend="Scopes" options={scopes} value={chosen} onChange={setChosen} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={name.length < 2 || chosen.length === 0} onClick={async () => {
            try { const r = await api.post<{ secret: string }>(orgPath('/api-keys'), { name, scopes: chosen }); onCreated(r.secret); }
            catch (e) { toast(errorMessage(e), 'bad'); }
          }}>Create key</Button></div>
      </div>
    </Modal>
  );
}

function NewHookModal({ events, onClose, onCreated }: { events: string[]; onClose: () => void; onCreated: (secret: string) => void }) {
  const toast = useToast();
  const [url, setUrl] = useState('https://');
  const [chosen, setChosen] = useState<string[]>(['shipment.status_changed']);
  return (
    <Modal title="Add webhook endpoint" onClose={onClose}>
      <div className="space-y-3">
        <TextInput label="HTTPS URL" value={url} onChange={(e) => setUrl(e.target.value)} data-autofocus />
        <Checks legend="Events" options={events} value={chosen} onChange={setChosen} />
        <p className="text-xs text-fg3">{label('payloads')} contain identifiers and statuses only - never names, addresses or contact details.</p>
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={chosen.length === 0} onClick={async () => {
            try { const r = await api.post<{ signing_secret: string }>(orgPath('/webhooks'), { url, events: chosen }); onCreated(r.signing_secret); }
            catch (e) { toast(errorMessage(e), 'bad'); }
          }}>Add endpoint</Button></div>
      </div>
    </Modal>
  );
}
