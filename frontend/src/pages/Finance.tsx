// Billing: invoices (from real charges), manual payments with allocations, credit notes, pricing & tax configuration.
import { useState } from 'react';
import { api, downloadFile, errorMessage, money, newKey, orgPath, parseMinor, qs } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Modal, Notice, PageHeader, Tabs } from '../components/ui';
import { Pagination, SelectInput, TextInput, label, navigate } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { InvoiceBody, type InvoiceDetailData } from './Portal';
import type { CustomerRec } from './Customers';
import { useToast } from '../toast';

interface InvoiceRow { id: string; number: string | null; status: string; customer_id: string; customer_name: string | null; currency: string; issue_date: string | null; due_date: string | null; total_minor: number; balance_minor: number; overdue: boolean }
interface PaymentRow { id: string; customer_id: string; customer_name?: string | null; method: string; reference: string | null; received_on: string; amount_minor: number; currency: string; status: string; source: string; allocated_minor: number; refunded_minor: number; unapplied_minor: number }
const INV_TONE: Record<string, 'good' | 'warn' | 'bad' | 'info' | 'neutral'> = { draft: 'neutral', issued: 'info', partially_paid: 'warn', paid: 'good', void: 'bad' };
const InvStatus = ({ s, overdue }: { s: string; overdue?: boolean }) => <><Badge tone={INV_TONE[s] ?? 'neutral'}>{label(s)}</Badge>{overdue && <Badge tone="bad">overdue</Badge>}</>;
const today = () => new Date().toISOString().slice(0, 10);

function useCustomers() {
  return useResource<{ items: CustomerRec[] }>(orgPath('/customers?status=active&limit=100'));
}

export function BillingPage() {
  const { can } = useAuth();
  const [tab, setTab] = useState<'invoices' | 'payments' | 'pricing'>('invoices');
  return (
    <>
      <PageHeader title="Billing" subtitle="Invoices are generated only from priced shipments. Payments are recorded manually; no payment gateway is connected." />
      <div className="mb-4"><Tabs tabs={[{ id: 'invoices', label: 'Invoices' }, { id: 'payments', label: 'Payments' }, { id: 'pricing', label: 'Pricing & tax' }]} value={tab} onChange={setTab} /></div>
      {tab === 'invoices' ? <InvoicesTab manage={can('billing.manage')} /> : tab === 'payments' ? <PaymentsTab manage={can('billing.manage')} /> : <PricingTab manage={can('billing.manage')} />}
    </>
  );
}

function InvoicesTab({ manage }: { manage: boolean }) {
  const [status, setStatus] = useState('');
  const [overdue, setOverdue] = useState(false);
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const list = useResource<{ items: InvoiceRow[]; pagination: { total: number } }>(orgPath(`/invoices${qs({ status, overdue: overdue || null, limit: 25, offset })}`));
  return (
    <Card pad={false} actions={manage && <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>Create invoice</Button>} title="Invoices">
      <div className="grid items-end gap-3 border-b border-line p-4 sm:grid-cols-3">
        <SelectInput label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} options={[{ value: '', label: 'All' }, ...['draft', 'issued', 'partially_paid', 'paid', 'void'].map((s) => ({ value: s, label: label(s) }))]} />
        <label className="flex items-center gap-2 pb-2 text-sm"><input type="checkbox" checked={overdue} onChange={(e) => { setOverdue(e.target.checked); setOffset(0); }} />Overdue only</label>
      </div>
      <Loadable state={list} label="Loading invoices">{(d) => d.items.length === 0 ? <Empty icon="file" title="No invoices">Price shipments for a customer, then create an invoice from the uninvoiced charges.</Empty> : (
        <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Number</th><th>Customer</th><th>Status</th><th>Issued</th><th>Due</th><th className="num">Total</th><th className="num">Balance</th></tr></thead>
          <tbody>{d.items.map((i) => <tr key={i.id} className="cursor-pointer" onClick={() => navigate(`invoices/${i.id}`)}>
            <td className="font-mono text-accent">{i.number ?? 'Draft'}</td><td>{i.customer_name}</td><td><InvStatus s={i.status} overdue={i.overdue} /></td>
            <td>{i.issue_date ?? '-'}</td><td>{i.due_date ?? '-'}</td><td className="num">{money(i.total_minor, i.currency)}</td><td className="num">{money(i.balance_minor, i.currency)}</td></tr>)}</tbody></table></div>)}
      </Loadable>
      {list.data && <Pagination total={list.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}
      {creating && <CreateInvoiceModal onClose={() => setCreating(false)} />}
    </Card>
  );
}

function CreateInvoiceModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const customers = useCustomers();
  const [customer, setCustomer] = useState('');
  const charges = useResource<{ items: { id: string; tracking_number: string | null; currency: string; subtotal_minor: number; tax_minor: number; total_minor: number; chargeable_weight_g: number; service_type: string }[] }>(customer ? orgPath(`/billing/uninvoiced${qs({ customer_id: customer })}`) : null);
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = picked ?? new Set((charges.data?.items ?? []).map((c) => c.id));
  const create = async () => {
    setBusy(true);
    try { const inv = await api.post<{ id: string }>(orgPath('/invoices'), { customer_id: customer, charge_ids: [...chosen] }); toast('Draft invoice created', 'good'); navigate(`invoices/${inv.id}`); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <Modal title="Create invoice" onClose={onClose} width="max-w-2xl">
      <SelectInput label="Customer" value={customer} onChange={(e) => { setCustomer(e.target.value); setPicked(null); }}
        options={[{ value: '', label: 'Choose a customer' }, ...(customers.data?.items ?? []).map((c) => ({ value: c.id, label: `${c.name} (${c.currency})` }))]} />
      {customer && <div className="mt-3"><Loadable state={charges} label="Loading charges">{(d) => d.items.length === 0 ? <Notice tone="info">No uninvoiced charges for this customer.</Notice> : (
        <table className="tbl"><thead><tr><th /><th>Shipment</th><th>Service</th><th className="num">Chargeable</th><th className="num">Total</th></tr></thead>
          <tbody>{d.items.map((c) => <tr key={c.id}><td><input type="checkbox" aria-label={`Include ${c.tracking_number}`} checked={chosen.has(c.id)} onChange={() => { const n = new Set(chosen); if (n.has(c.id)) n.delete(c.id); else n.add(c.id); setPicked(n); }} /></td>
            <td className="font-mono">{c.tracking_number}</td><td>{label(c.service_type)}</td><td className="num">{(c.chargeable_weight_g / 1000).toFixed(2)} kg</td><td className="num">{money(c.total_minor, c.currency)}</td></tr>)}</tbody></table>)}</Loadable></div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} disabled={!customer || chosen.size === 0} onClick={() => void create()}>Create draft</Button></div>
    </Modal>
  );
}

export function InvoiceDetailPage({ id }: { id: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const inv = useResource<InvoiceDetailData & { number: string | null; customer_id: string }>(orgPath(`/invoices/${id}`));
  const [busy, setBusy] = useState<string | null>(null);
  const [crediting, setCrediting] = useState(false);
  const [paying, setPaying] = useState(false);
  const act = async (name: string, fn: () => Promise<unknown>) => {
    setBusy(name);
    try { await fn(); await inv.reload(); } catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(null); }
  };
  return (
    <Loadable state={inv} label="Loading invoice">{(d) => (
      <>
        <PageHeader title={d.number ? `Invoice ${d.number}` : 'Draft invoice'} subtitle={<span className="flex flex-wrap items-center gap-2"><InvStatus s={d.status} overdue={d.overdue} />{d.customer_name}{d.issue_date && ` · issued ${d.issue_date} · due ${d.due_date}`}</span>}
          actions={<div className="flex flex-wrap gap-2">
            <Button icon="prev" onClick={() => navigate('billing')}>Billing</Button>
            <Button icon="download" onClick={() => downloadFile(orgPath(`/invoices/${id}/pdf`), `${d.number ?? 'draft-invoice'}.pdf`).catch((e) => toast(errorMessage(e), 'bad'))}>PDF</Button>
            {can('billing.manage') && d.status === 'draft' && <>
              <Button variant="danger" busy={busy === 'delete'} onClick={() => void act('delete', async () => { await api.del(orgPath(`/invoices/${id}`)); navigate('billing'); })}>Delete draft</Button>
              <Button variant="primary" busy={busy === 'issue'} onClick={() => void act('issue', () => api.post(orgPath(`/invoices/${id}/issue`), {}))}>Issue invoice</Button></>}
            {can('billing.manage') && (d.status === 'issued' || d.status === 'partially_paid') && <>
              <Button onClick={() => setCrediting(true)}>Credit note</Button>
              <Button variant="primary" onClick={() => setPaying(true)}>Record payment</Button></>}
            {can('billing.manage') && d.status === 'issued' && d.amount_paid_minor === 0 && d.amount_credited_minor === 0 &&
              <Button variant="danger" busy={busy === 'void'} onClick={() => { const reason = window.prompt('Reason for voiding'); if (reason) void act('void', () => api.post(orgPath(`/invoices/${id}/void`), { reason })); }}>Void</Button>}
          </div>} />
        {d.status === 'draft' && <div className="mb-3"><Notice tone="info">Drafts reserve their charges. Issuing allocates the next invoice number and freezes the invoice.</Notice></div>}
        <InvoiceBody d={d} />
        {crediting && <CreditModal currency={d.currency} balance={d.balance_minor} onClose={() => setCrediting(false)} onSubmit={async (body) => { await act('credit', () => api.post(orgPath(`/invoices/${id}/credit-notes`), body)); setCrediting(false); }} />}
        {paying && <PaymentModal presetCustomer={d.customer_id} presetInvoice={{ id, balance: d.balance_minor, number: d.number ?? '' }} currency={d.currency} onClose={() => setPaying(false)} onSaved={() => { setPaying(false); void inv.reload(); }} />}
      </>)}</Loadable>
  );
}

function CreditModal({ currency, balance, onClose, onSubmit }: { currency: string; balance: number; onClose: () => void; onSubmit: (b: Record<string, unknown>) => Promise<void> }) {
  const [amount, setAmount] = useState('');
  const [full, setFull] = useState(false);
  const [reason, setReason] = useState('');
  const minor = parseMinor(amount, currency);
  return (
    <Modal title="Issue credit note" onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm text-fg3">Outstanding balance {money(balance, currency)}. Tax is credited proportionally.</p>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={full} onChange={(e) => setFull(e.target.checked)} />Credit the full outstanding balance</label>
        {!full && <TextInput label={`Gross amount (${currency})`} inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} error={amount && minor === null ? 'Enter an amount like 125.50' : undefined} />}
        <TextInput label="Reason" value={reason} onChange={(e) => setReason(e.target.value)} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!reason || (!full && !minor)} onClick={() => void onSubmit(full ? { full_balance: true, reason } : { amount_minor: minor, reason })}>Issue credit note</Button></div>
      </div>
    </Modal>
  );
}

function PaymentModal({ presetCustomer, presetInvoice, currency: presetCurrency, onClose, onSaved }: { presetCustomer?: string; presetInvoice?: { id: string; balance: number; number: string }; currency?: string; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const customers = useCustomers();
  const [customer, setCustomer] = useState(presetCustomer ?? '');
  const cur = presetCurrency ?? customers.data?.items.find((c) => c.id === customer)?.currency ?? 'INR';
  const open = useResource<{ items: InvoiceRow[] }>(customer ? orgPath(`/invoices${qs({ customer_id: customer, status: 'issued,partially_paid', limit: 100 })}`) : null);
  const [f, setF] = useState({ method: 'bank_transfer', reference: '', received_on: today(), amount: '', notes: '' });
  const [alloc, setAlloc] = useState<Record<string, string>>(presetInvoice ? { [presetInvoice.id]: '' } : {});
  const [key] = useState(newKey);
  const [busy, setBusy] = useState(false);
  const amount = parseMinor(f.amount, cur);
  const allocations = Object.entries(alloc).map(([invoice_id, v]) => ({ invoice_id, amount_minor: parseMinor(v, cur) })).filter((a) => a.amount_minor);
  const allocated = allocations.reduce((s, a) => s + (a.amount_minor ?? 0), 0);
  const save = async () => {
    setBusy(true);
    try {
      await api.postOnce(orgPath('/payments'), { customer_id: customer, method: f.method, reference: f.reference || null, received_on: f.received_on, amount_minor: amount,
        currency: cur, notes: f.notes || null, allocations }, key);
      toast('Payment recorded', 'good'); onSaved();
    } catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <Modal title="Record a received payment" onClose={onClose} width="max-w-2xl">
      <Notice tone="info">This records money already received (bank transfer, UPI, cash…). It does not charge anyone.</Notice>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {!presetCustomer && <SelectInput label="Customer" value={customer} onChange={(e) => setCustomer(e.target.value)} options={[{ value: '', label: 'Choose' }, ...(customers.data?.items ?? []).map((c) => ({ value: c.id, label: `${c.name} (${c.currency})` }))]} />}
        <SelectInput label="Method" value={f.method} onChange={(e) => setF({ ...f, method: e.target.value })} options={['bank_transfer', 'upi', 'cash', 'cheque', 'card_manual', 'other'].map((m) => ({ value: m, label: label(m) }))} />
        <TextInput label="Reference (UTR, cheque no.)" value={f.reference} onChange={(e) => setF({ ...f, reference: e.target.value })} />
        <TextInput label="Received on" type="date" value={f.received_on} onChange={(e) => setF({ ...f, received_on: e.target.value })} />
        <TextInput label={`Amount (${cur})`} inputMode="decimal" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} error={f.amount && amount === null ? 'Enter an amount like 125.50' : undefined} />
      </div>
      {customer && <div className="mt-4"><h4 className="mb-2 text-sm font-medium">Allocate to invoices</h4>
        <Loadable state={open} label="Loading invoices">{(d) => d.items.length === 0 ? <p className="text-sm text-fg3">No open invoices; the payment will stay unapplied.</p> :
          <table className="tbl"><thead><tr><th>Invoice</th><th className="num">Balance</th><th>Allocate</th></tr></thead>
            <tbody>{d.items.map((i) => <tr key={i.id}><td className="font-mono">{i.number}</td><td className="num">{money(i.balance_minor, i.currency)}</td>
              <td><input className="input !py-1" inputMode="decimal" aria-label={`Allocate to ${i.number}`} value={alloc[i.id] ?? ''} onChange={(e) => setAlloc({ ...alloc, [i.id]: e.target.value })} /></td></tr>)}</tbody></table>}
        </Loadable>
        <p className="mt-2 text-xs text-fg3">Allocated {money(allocated, cur)} of {money(amount ?? 0, cur)}; unapplied {money(Math.max(0, (amount ?? 0) - allocated), cur)}.</p></div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" busy={busy} disabled={!customer || !amount || allocated > (amount ?? 0)} onClick={() => void save()}>Record payment</Button></div>
    </Modal>
  );
}

function PaymentsTab({ manage }: { manage: boolean }) {
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [recording, setRecording] = useState(false);
  const list = useResource<{ items: PaymentRow[]; pagination: { total: number } }>(orgPath(`/payments${qs({ limit: 25, offset })}`));
  const refund = async (p: PaymentRow) => {
    const v = window.prompt(`Refund amount (${p.currency}), up to ${money(p.unapplied_minor, p.currency)}`);
    const minor = v ? parseMinor(v, p.currency) : null;
    if (!minor) return;
    const reason = window.prompt('Reason') ?? '';
    try { await api.post(orgPath(`/payments/${p.id}/refunds`), { amount_minor: minor, refunded_on: today(), method: p.method, reason }); toast('Refund recorded', 'good'); await list.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const voidIt = async (p: PaymentRow) => {
    const reason = window.prompt('Reason for voiding (allocations are reversed)');
    if (!reason) return;
    try { await api.post(orgPath(`/payments/${p.id}/void`), { reason }); toast('Payment voided', 'good'); await list.reload(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <Card title="Payments" pad={false} actions={manage && <Button variant="primary" icon="plus" onClick={() => setRecording(true)}>Record payment</Button>}>
      <Loadable state={list} label="Loading payments">{(d) => d.items.length === 0 ? <Empty icon="database" title="No payments recorded" /> : (
        <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Received</th><th>Customer</th><th>Method</th><th>Reference</th><th className="num">Amount</th><th className="num">Allocated</th><th className="num">Unapplied</th><th /></tr></thead>
          <tbody>{d.items.map((p) => <tr key={p.id}><td>{p.received_on}{p.status === 'void' && <Badge tone="bad">void</Badge>}<div className="text-xs text-fg3">{p.source === 'manual' ? 'manual record' : p.source}</div></td>
            <td>{p.customer_name}</td><td>{label(p.method)}</td><td>{p.reference ?? '-'}</td><td className="num">{money(p.amount_minor, p.currency)}</td>
            <td className="num">{money(p.allocated_minor, p.currency)}</td><td className="num">{money(p.unapplied_minor, p.currency)}{p.refunded_minor > 0 && <div className="text-xs text-fg3">refunded {money(p.refunded_minor, p.currency)}</div>}</td>
            <td>{manage && p.status === 'recorded' && <div className="flex gap-1">{p.unapplied_minor > 0 && <Button variant="ghost" onClick={() => void refund(p)}>Refund</Button>}{p.refunded_minor === 0 && <Button variant="ghost" onClick={() => void voidIt(p)}>Void</Button>}</div>}</td></tr>)}</tbody></table></div>)}
      </Loadable>
      {list.data && <Pagination total={list.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}
      {recording && <PaymentModal onClose={() => setRecording(false)} onSaved={() => { setRecording(false); void list.reload(); }} />}
    </Card>
  );
}

function PricingTab({ manage }: { manage: boolean }) {
  const toast = useToast();
  const taxes = useResource<{ items: { id: string; code: string; name: string; active: boolean; total_rate_bps: number; components: { name: string; rate_bps: number }[] }[] }>(orgPath('/tax-rates'));
  const cards = useResource<{ items: { id: string; name: string; service_type: string; currency: string; base_fee_minor: number; included_weight_g: number; weight_step_g: number; per_step_minor: number; per_parcel_minor: number; per_km_minor: number | null; volumetric_divisor: number; min_charge_minor: number; fragile_surcharge_minor: number; insurance_bps: number; tax_rate_id: string | null; customer_id: string | null; zone_id: string | null; active: boolean; version: number }[] }>(orgPath('/rate-cards'));
  const zones = useResource<{ items: { id: string; code: string; name: string; rules: { country_code: string; region: string | null; city: string | null; postal_prefix: string | null }[] }[] }>(orgPath('/pricing-zones'));
  const [tax, setTax] = useState({ code: '', name: '', c1: 'CGST', r1: '9', c2: 'SGST', r2: '9' });
  const [card, setCard] = useState({ name: '', service_type: 'standard', currency: 'INR', base: '50', included: '500', step: '500', per_step: '20', per_parcel: '0', min: '0', fragile: '0', divisor: '5000', tax_rate_id: '', zone_id: '' });
  const [zone, setZone] = useState({ code: '', name: '', country_code: 'IN', city: '', postal_prefix: '' });
  const post = async (path: string, body: unknown, reload: () => Promise<void>, msg: string) => {
    try { await api.post(orgPath(path), body); toast(msg, 'good'); await reload(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const bps = (pct: string) => Math.round(Number(pct) * 100);
  const m = (v: string) => parseMinor(v, card.currency) ?? 0;
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card title="Rate cards" subtitle="Pricing values are frozen: to change prices create a new card and deactivate the old one. Existing shipment charges keep their snapshot." className="xl:col-span-2" pad={false}>
        <Loadable state={cards} label="Loading rate cards">{(d) => d.items.length === 0 ? <Empty icon="scale" title="No rate cards">Without a matching rate card, confirmed shipments stay unpriced.</Empty> : (
          <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Name</th><th>Service</th><th>Scope</th><th className="num">Base</th><th className="num">Per step</th><th className="num">Min</th><th>Volumetric</th><th>Status</th></tr></thead>
            <tbody>{d.items.map((c) => <tr key={c.id}><td>{c.name}</td><td>{label(c.service_type)}</td><td className="text-xs">{c.customer_id ? 'Customer contract' : c.zone_id ? 'Zone' : 'Default'}</td>
              <td className="num">{money(c.base_fee_minor, c.currency)}</td><td className="num">{money(c.per_step_minor, c.currency)} / {c.weight_step_g} g</td><td className="num">{money(c.min_charge_minor, c.currency)}</td>
              <td className="text-xs">÷ {c.volumetric_divisor} cm³/kg</td>
              <td>{c.active ? <Badge tone="good">Active</Badge> : <Badge>Inactive</Badge>}{manage && <Button variant="ghost" onClick={async () => { try { await api.patch(orgPath(`/rate-cards/${c.id}`), { active: !c.active, version: c.version }); await cards.reload(); } catch (e) { toast(errorMessage(e), 'bad'); } }}>{c.active ? 'Deactivate' : 'Activate'}</Button>}</td></tr>)}</tbody></table></div>)}
        </Loadable>
        {manage && <div className="grid gap-2 border-t border-line p-4 sm:grid-cols-4">
          <TextInput label="Name" value={card.name} onChange={(e) => setCard({ ...card, name: e.target.value })} />
          <SelectInput label="Service" value={card.service_type} onChange={(e) => setCard({ ...card, service_type: e.target.value })} options={['economy', 'standard', 'express', 'same_day'].map((s) => ({ value: s, label: label(s) }))} />
          <TextInput label="Currency" maxLength={3} value={card.currency} onChange={(e) => setCard({ ...card, currency: e.target.value.toUpperCase() })} />
          <TextInput label="Base fee" inputMode="decimal" value={card.base} onChange={(e) => setCard({ ...card, base: e.target.value })} />
          <TextInput label="Included weight (g)" type="number" value={card.included} onChange={(e) => setCard({ ...card, included: e.target.value })} />
          <TextInput label="Weight step (g)" type="number" value={card.step} onChange={(e) => setCard({ ...card, step: e.target.value })} />
          <TextInput label="Price per step" inputMode="decimal" value={card.per_step} onChange={(e) => setCard({ ...card, per_step: e.target.value })} />
          <TextInput label="Per parcel" inputMode="decimal" value={card.per_parcel} onChange={(e) => setCard({ ...card, per_parcel: e.target.value })} />
          <TextInput label="Minimum charge" inputMode="decimal" value={card.min} onChange={(e) => setCard({ ...card, min: e.target.value })} />
          <TextInput label="Fragile surcharge" inputMode="decimal" value={card.fragile} onChange={(e) => setCard({ ...card, fragile: e.target.value })} />
          <TextInput label="Volumetric divisor (cm³/kg)" type="number" value={card.divisor} onChange={(e) => setCard({ ...card, divisor: e.target.value })} />
          <SelectInput label="Tax rate" value={card.tax_rate_id} onChange={(e) => setCard({ ...card, tax_rate_id: e.target.value })} options={[{ value: '', label: 'No tax' }, ...(taxes.data?.items ?? []).filter((t) => t.active).map((t) => ({ value: t.id, label: `${t.code} (${t.total_rate_bps / 100}%)` }))]} />
          <SelectInput label="Zone (optional)" value={card.zone_id} onChange={(e) => setCard({ ...card, zone_id: e.target.value })} options={[{ value: '', label: 'Any destination' }, ...(zones.data?.items ?? []).map((z) => ({ value: z.id, label: z.code }))]} />
          <div className="flex items-end"><Button variant="primary" icon="plus" disabled={!card.name} onClick={() => void post('/rate-cards', {
            name: card.name, service_type: card.service_type, currency: card.currency, base_fee_minor: m(card.base), included_weight_g: Number(card.included), weight_step_g: Number(card.step),
            per_step_minor: m(card.per_step), per_parcel_minor: m(card.per_parcel), min_charge_minor: m(card.min), fragile_surcharge_minor: m(card.fragile),
            volumetric_divisor: Number(card.divisor), tax_rate_id: card.tax_rate_id || null, zone_id: card.zone_id || null }, cards.reload, 'Rate card created')}>Add rate card</Button></div>
        </div>}
      </Card>
      <Card title="Tax rates" subtitle="Configuration, not legal advice. Components are stated separately on invoices (e.g. CGST + SGST)." pad={false}>
        <Loadable state={taxes} label="Loading tax rates">{(d) => d.items.length === 0 ? <Empty icon="file" title="No tax rates" /> : (
          <table className="tbl"><thead><tr><th>Code</th><th>Components</th><th>Status</th></tr></thead>
            <tbody>{d.items.map((t) => <tr key={t.id}><td>{t.code}<div className="text-xs text-fg3">{t.name}</div></td><td>{t.components.map((c) => `${c.name} ${c.rate_bps / 100}%`).join(' + ')}</td><td>{t.active ? <Badge tone="good">Active</Badge> : <Badge>Inactive</Badge>}</td></tr>)}</tbody></table>)}
        </Loadable>
        {manage && <div className="grid gap-2 border-t border-line p-4 sm:grid-cols-3">
          <TextInput label="Code" value={tax.code} onChange={(e) => setTax({ ...tax, code: e.target.value })} /><TextInput label="Name" value={tax.name} onChange={(e) => setTax({ ...tax, name: e.target.value })} /><span />
          <TextInput label="Component 1" value={tax.c1} onChange={(e) => setTax({ ...tax, c1: e.target.value })} /><TextInput label="Rate %" inputMode="decimal" value={tax.r1} onChange={(e) => setTax({ ...tax, r1: e.target.value })} /><span />
          <TextInput label="Component 2 (optional)" value={tax.c2} onChange={(e) => setTax({ ...tax, c2: e.target.value })} /><TextInput label="Rate %" inputMode="decimal" value={tax.r2} onChange={(e) => setTax({ ...tax, r2: e.target.value })} />
          <div className="flex items-end"><Button variant="primary" disabled={!tax.code || !tax.name} onClick={() => void post('/tax-rates', { code: tax.code, name: tax.name,
            components: [{ name: tax.c1, rate_bps: bps(tax.r1) }, ...(tax.c2 ? [{ name: tax.c2, rate_bps: bps(tax.r2) }] : [])] }, taxes.reload, 'Tax rate created')}>Add</Button></div>
        </div>}
      </Card>
      <Card title="Pricing zones" subtitle="Matched on the destination: postal prefix > city > region > country." pad={false}>
        <Loadable state={zones} label="Loading zones">{(d) => d.items.length === 0 ? <Empty icon="pin" title="No zones" /> : (
          <table className="tbl"><thead><tr><th>Code</th><th>Rules</th></tr></thead>
            <tbody>{d.items.map((z) => <tr key={z.id}><td>{z.code}<div className="text-xs text-fg3">{z.name}</div></td><td className="text-xs">{z.rules.map((r) => [r.country_code, r.region, r.city, r.postal_prefix && `${r.postal_prefix}*`].filter(Boolean).join(' / ')).join('; ')}</td></tr>)}</tbody></table>)}
        </Loadable>
        {manage && <div className="grid gap-2 border-t border-line p-4 sm:grid-cols-3">
          <TextInput label="Code" value={zone.code} onChange={(e) => setZone({ ...zone, code: e.target.value })} /><TextInput label="Name" value={zone.name} onChange={(e) => setZone({ ...zone, name: e.target.value })} />
          <TextInput label="Country" maxLength={2} value={zone.country_code} onChange={(e) => setZone({ ...zone, country_code: e.target.value.toUpperCase() })} />
          <TextInput label="City (optional)" value={zone.city} onChange={(e) => setZone({ ...zone, city: e.target.value })} /><TextInput label="Postal prefix (optional)" value={zone.postal_prefix} onChange={(e) => setZone({ ...zone, postal_prefix: e.target.value })} />
          <div className="flex items-end"><Button variant="primary" disabled={!zone.code || !zone.name} onClick={() => void post('/pricing-zones', { code: zone.code, name: zone.name,
            rules: [{ country_code: zone.country_code, city: zone.city || null, postal_prefix: zone.postal_prefix || null }] }, zones.reload, 'Zone created')}>Add</Button></div>
        </div>}
      </Card>
    </div>
  );
}
