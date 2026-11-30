// Staff-side customer management and customer-portal invitations.
import { useState } from 'react';
import { api, errorMessage, inviteDeliveryMessage, money, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Modal, Notice, PageHeader } from '../components/ui';
import { KeyValue, Pagination, SelectInput, TextInput, fmtDateTime, label, navigate } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

export interface CustomerRec {
  id: string; customer_code: string; name: string; customer_type: string; email: string | null; phone: string | null; tax_id: string | null;
  billing_line1: string | null; billing_city: string | null; billing_postal_code: string | null; billing_country_code: string | null;
  currency: string; payment_terms_days: number; status: string; version: number; created_at: string;
}

export function CustomersPage() {
  const { can } = useAuth();
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const list = useResource<{ items: CustomerRec[]; pagination: { total: number } }>(orgPath(`/customers${qs({ q, limit: 25, offset })}`));
  return (
    <>
      <PageHeader title="Customers" subtitle="Billing accounts and customer-portal access."
        actions={can('customers.manage') && <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>New customer</Button>} />
      <Card pad={false}>
        <div className="grid gap-3 border-b border-line p-4 sm:grid-cols-3"><TextInput label="Search" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} /></div>
        <Loadable state={list} label="Loading customers">{(d) => d.items.length === 0 ? <Empty icon="users" title="No customers">Create a customer to bill shipments and invite portal users.</Empty> : (
          <table className="tbl"><thead><tr><th>Code</th><th>Name</th><th>Status</th><th>Currency</th><th>Terms</th><th>Contact</th></tr></thead>
            <tbody>{d.items.map((c) => <tr key={c.id} className="cursor-pointer" onClick={() => navigate(`customers/${c.id}`)}>
              <td className="font-mono">{c.customer_code}</td><td>{c.name}</td><td><Badge tone={c.status === 'active' ? 'good' : 'warn'}>{label(c.status)}</Badge></td>
              <td>{c.currency}</td><td>{c.payment_terms_days} days</td><td className="text-xs">{c.email ?? c.phone ?? '-'}</td></tr>)}</tbody></table>)}
        </Loadable>
        {list.data && <Pagination total={list.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}
      </Card>
      {creating && <CustomerForm onClose={() => setCreating(false)} onSaved={(c) => navigate(`customers/${c.id}`)} />}
    </>
  );
}

function CustomerForm({ onClose, onSaved }: { onClose: () => void; onSaved: (c: CustomerRec) => void }) {
  const toast = useToast();
  const [f, setF] = useState({ name: '', email: '', phone: '', tax_id: '', billing_line1: '', billing_city: '', billing_postal_code: '', billing_country_code: 'IN', currency: 'INR', payment_terms_days: '15' });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const save = async () => {
    setBusy(true); setError(null);
    const body: Record<string, unknown> = { ...f, payment_terms_days: Number(f.payment_terms_days) };
    for (const k of Object.keys(body)) if (body[k] === '') body[k] = null;
    try { const c = await api.post<CustomerRec>(orgPath('/customers'), body); toast(`Customer ${c.customer_code} created`, 'good'); onSaved(c); }
    catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  return (
    <Modal title="New customer" onClose={onClose} width="max-w-2xl">
      {error && <div className="mb-3"><Notice tone="bad">{error}</Notice></div>}
      <div className="grid gap-3 sm:grid-cols-2">
        <TextInput label="Name" value={f.name} onChange={set('name')} /><TextInput label="Billing email" value={f.email} onChange={set('email')} />
        <TextInput label="Phone" value={f.phone} onChange={set('phone')} /><TextInput label="Tax ID (e.g. GSTIN)" value={f.tax_id} onChange={set('tax_id')} />
        <TextInput label="Billing address" value={f.billing_line1} onChange={set('billing_line1')} /><TextInput label="City" value={f.billing_city} onChange={set('billing_city')} />
        <TextInput label="Postal code" value={f.billing_postal_code} onChange={set('billing_postal_code')} /><TextInput label="Country" maxLength={2} value={f.billing_country_code} onChange={set('billing_country_code')} />
        <TextInput label="Billing currency" maxLength={3} value={f.currency} onChange={(e) => setF({ ...f, currency: e.target.value.toUpperCase() })} hint="No currency conversion is performed" />
        <TextInput label="Payment terms (days)" type="number" min={0} value={f.payment_terms_days} onChange={set('payment_terms_days')} />
      </div>
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} disabled={!f.name} onClick={() => void save()}>Create</Button></div>
    </Modal>
  );
}

export function CustomerDetailPage({ id }: { id: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const c = useResource<CustomerRec & { portal_accounts: { id: string; email: string; full_name: string; role: string; status: string }[]; pending_invitations: { id: string; email: string; role: string; expires_at: string }[] }>(orgPath(`/customers/${id}`));
  const invoices = useResource<{ items: { id: string; number: string | null; status: string; currency: string; total_minor: number; balance_minor: number; issue_date: string | null }[] }>(can('billing.view') ? orgPath(`/invoices${qs({ customer_id: id, limit: 10 })}`) : null);
  const [invite, setInvite] = useState({ email: '', role: 'customer_user' });
  const [link, setLink] = useState<string | null>(null);
  const sendInvite = async () => {
    try {
      const r = await api.post<{ accept_path?: string; email_delivery: string }>(orgPath(`/customers/${id}/invitations`), invite);
      setLink(r.accept_path ? `${window.location.origin}${r.accept_path}` : null);
      toast(inviteDeliveryMessage(r.email_delivery), r.email_delivery === 'failed' ? 'bad' : 'info');
      setInvite({ ...invite, email: '' }); await c.reload();
    } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const revoke = async (accountId: string) => {
    try { await api.del(orgPath(`/customers/${id}/accounts/${accountId}`)); toast('Portal access revoked', 'good'); await c.reload(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const setStatus = async (status: string, version: number) => {
    try { await api.patch(orgPath(`/customers/${id}`), { status, version }); await c.reload(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <Loadable state={c} label="Loading customer">{(d) => (
      <>
        <PageHeader title={d.name} subtitle={`${d.customer_code} · ${label(d.customer_type)} · ${d.currency}`}
          actions={<div className="flex gap-2"><Button icon="prev" onClick={() => navigate('customers')}>Customers</Button>
            {can('customers.manage') && (d.status === 'active'
              ? <Button onClick={() => void setStatus('suspended', d.version)}>Suspend</Button> : <Button onClick={() => void setStatus('active', d.version)}>Reactivate</Button>)}
            <a className="btn btn-secondary" href={`#/shipments?customer_id=${d.id}`}>Shipments</a></div>} />
        <div className="grid gap-4 lg:grid-cols-3">
          <Card title="Billing details"><KeyValue items={[['Status', label(d.status)], ['Email', d.email ?? '-'], ['Phone', d.phone ?? '-'], ['Tax ID', d.tax_id ?? '-'],
            ['Address', [d.billing_line1, d.billing_city, d.billing_postal_code, d.billing_country_code].filter(Boolean).join(', ') || '-'], ['Terms', `${d.payment_terms_days} days`], ['Since', fmtDateTime(d.created_at)]]} /></Card>
          <Card title="Portal access" className="lg:col-span-2">
            {d.portal_accounts.length === 0 ? <p className="text-sm text-fg3">No portal users yet.</p> : (
              <table className="tbl"><thead><tr><th>User</th><th>Role</th><th>Status</th><th /></tr></thead>
                <tbody>{d.portal_accounts.map((a) => <tr key={a.id}><td>{a.full_name}<div className="text-xs text-fg3">{a.email}</div></td><td>{label(a.role)}</td>
                  <td><Badge tone={a.status === 'active' ? 'good' : 'neutral'}>{label(a.status)}</Badge></td>
                  <td>{can('customers.manage') && a.status === 'active' && <Button variant="ghost" onClick={() => void revoke(a.id)}>Revoke</Button>}</td></tr>)}</tbody></table>)}
            {d.pending_invitations.length > 0 && <p className="mt-2 text-xs text-fg3">Pending: {d.pending_invitations.map((i) => i.email).join(', ')}</p>}
            {can('customers.manage') && d.status === 'active' && (
              <div className="mt-4 grid items-end gap-2 sm:grid-cols-[1fr_auto_auto]">
                <TextInput label="Invite by email" value={invite.email} onChange={(e) => setInvite({ ...invite, email: e.target.value })} />
                <SelectInput label="Role" value={invite.role} onChange={(e) => setInvite({ ...invite, role: e.target.value })} options={[{ value: 'customer_user', label: 'Customer user' }, { value: 'customer_admin', label: 'Customer admin' }]} />
                <Button variant="primary" icon="send" disabled={!invite.email} onClick={() => void sendInvite()}>Invite</Button>
              </div>)}
            {link && <div className="mt-3"><Notice tone="info" title="One-time invitation link">Shown once; share it securely: <code className="break-all">{link}</code></Notice></div>}
          </Card>
          {invoices.data && <Card title="Recent invoices" className="lg:col-span-3" pad={false}>
            {invoices.data.items.length === 0 ? <p className="p-4 text-sm text-fg3">No invoices.</p> : <table className="tbl"><thead><tr><th>Invoice</th><th>Status</th><th>Issued</th><th className="num">Total</th><th className="num">Balance</th></tr></thead>
              <tbody>{invoices.data.items.map((i) => <tr key={i.id} className="cursor-pointer" onClick={() => navigate(`invoices/${i.id}`)}><td className="font-mono">{i.number ?? 'Draft'}</td><td>{label(i.status)}</td><td>{i.issue_date ?? '-'}</td><td className="num">{money(i.total_minor, i.currency)}</td><td className="num">{money(i.balance_minor, i.currency)}</td></tr>)}</tbody></table>}
          </Card>}
        </div>
      </>)}</Loadable>
  );
}
