// Customer portal (distinct shell and navigation) + public tracking + portal invitation acceptance.
import { useEffect, useState, type ReactElement } from 'react';
import { api, downloadFile, errorMessage, fieldErrors, money, newKey, portalPath, qs } from '../api';
import { useAuth } from '../auth';
import { Icon, type IconName } from '../icons';
import { Badge, Button, Card, Empty, Kpi, Notice, PageHeader } from '../components/ui';
import { AddressFields, KeyValue, Pagination, SelectInput, TextInput, cleanAddress, emptyAddress, fmtDateTime, label, navigate, useHashRoute } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import type { Address } from '../opsTypes';
import { useToast } from '../toast';

interface TrackEvent { status: string; label: string; occurred_at: string; city: string | null }
interface PublicTrack { tracking_number: string; carrier: string; status: string; status_label: string; service_type: string; origin: { city: string; country_code: string }; destination: { city: string; country_code: string }; expected_delivery_date: string | null; delivered_at: string | null; events: TrackEvent[] }

const STATUS_TONE: Record<string, 'good' | 'bad' | 'warn' | 'info' | 'neutral'> = { delivered: 'good', cancelled: 'bad', returned: 'bad', delivery_failed: 'warn', requested: 'info', out_for_delivery: 'info' };
const Status = ({ s, text }: { s: string; text?: string }) => <Badge tone={STATUS_TONE[s] ?? 'neutral'}>{text ?? label(s)}</Badge>;

function Timeline({ events }: { events: TrackEvent[] }) {
  if (!events.length) return <p className="text-sm text-fg3">No tracking events yet.</p>;
  return (
    <ol className="relative ml-2 border-l border-line">{events.map((e, i) => (
      <li key={i} className="mb-4 ml-4"><span className={`absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full ${i === 0 ? 'bg-accent' : 'bg-ink-700'}`} />
        <div className="text-sm font-medium">{e.label}{e.city ? <span className="font-normal text-fg3"> · {e.city}</span> : null}</div>
        <div className="text-xs text-fg3">{fmtDateTime(e.occurred_at)}</div></li>))}</ol>
  );
}

// ------------------------------------------------------------ public tracking
export function PublicTrackingPage({ initial }: { initial?: string }) {
  const [number, setNumber] = useState(initial ?? '');
  const [data, setData] = useState<PublicTrack | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lookup = async (n: string) => {
    if (!n.trim()) return;
    setBusy(true); setError(null); setData(null);
    try {
      const d = await api.get<PublicTrack>(`/api/v1/public/tracking/${encodeURIComponent(n.trim())}`);
      setData({ ...d, events: [...d.events].reverse() });
      window.history.replaceState(null, '', `#/track/${d.tracking_number}`);
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (initial) void lookup(initial); }, [initial]);
  return (
    <div className="mx-auto max-w-2xl px-4 py-10">
      <div className="mb-6 flex items-center gap-2"><span className="grid h-9 w-9 place-items-center rounded-lg bg-gradient-to-br from-accent to-electric text-ink-950"><Icon name="truck" /></span>
        <h1 className="text-xl font-semibold">Track a shipment</h1></div>
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void lookup(number); }}>
        <input className="input flex-1 font-mono uppercase" aria-label="Tracking number" placeholder="MC…" value={number} onChange={(e) => setNumber(e.target.value)} />
        <Button variant="primary" type="submit" busy={busy} icon="search">Track</Button>
      </form>
      {error && <div className="mt-4"><Notice tone="warn">{error}</Notice></div>}
      {data && (
        <Card className="mt-6" title={<span className="font-mono">{data.tracking_number}</span>} subtitle={`Carried by ${data.carrier} · ${label(data.service_type)}`} actions={<Status s={data.status} text={data.status_label} />}>
          <KeyValue items={[['From', `${data.origin.city}, ${data.origin.country_code}`], ['To', `${data.destination.city}, ${data.destination.country_code}`],
            ['Expected delivery', data.expected_delivery_date ?? 'Not provided'], ['Delivered', data.delivered_at ? fmtDateTime(data.delivered_at) : '-']]} />
          <div className="mt-4"><Timeline events={data.events} /></div>
          <p className="mt-2 text-xs text-fg3">Only city-level status is shown publicly. Sign in to the customer portal for full details.</p>
        </Card>)}
      <p className="mt-8 text-center text-sm"><a className="text-accent hover:underline" href="#/">Sign in</a></p>
    </div>
  );
}

// ------------------------------------------------------- portal invitation
export function PortalInvitePage({ token }: { token: string }) {
  const { status, reload } = useAuth();
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (status !== 'authenticated') {
    return <div className="mx-auto max-w-md p-8"><Notice tone="info" title="Sign in to accept">Sign in or create an account with the invited email address, then open the invitation link again.</Notice>
      <div className="mt-3 flex gap-2"><a className="btn btn-primary" href="#/">Sign in</a><a className="btn btn-secondary" href="#/register">Create account</a></div></div>;
  }
  return (
    <div className="mx-auto max-w-md p-8">
      <Card title="Customer portal invitation">
        {result ? <Notice tone="good" title="You're connected">{result}</Notice> : error ? <Notice tone="bad">{error}</Notice> : <p className="text-sm">Accept to view your shipments and invoices.</p>}
        <div className="mt-4 flex gap-2">
          {!result && <Button variant="primary" onClick={async () => {
            try { const r = await api.post<{ customer: { name: string }; organization: { name: string } }>('/api/v1/portal/invitations/accept', { token });
              setResult(`${r.customer.name} at ${r.organization.name}`); await reload(); } catch (e) { setError(errorMessage(e)); }
          }}>Accept invitation</Button>}
          {result && <Button variant="primary" onClick={() => navigate('portal')}>Open portal</Button>}
        </div>
      </Card>
    </div>
  );
}

// -------------------------------------------------------------- portal shell
interface PortalNav { id: string; label: string; icon: IconName; el: (org: string, param?: string) => ReactElement }
const PORTAL_NAV: PortalNav[] = [
  { id: 'dashboard', label: 'Overview', icon: 'dashboard', el: (o) => <PortalDashboard org={o} /> },
  { id: 'shipments', label: 'Shipments', icon: 'package', el: (o, p) => (p === 'new' ? <PortalRequest org={o} /> : p ? <PortalShipment org={o} id={p} key={p} /> : <PortalShipments org={o} />) },
  { id: 'invoices', label: 'Invoices', icon: 'file', el: (o, p) => (p ? <PortalInvoice org={o} id={p} key={p} /> : <PortalInvoices org={o} />) },
  { id: 'payments', label: 'Payments', icon: 'database', el: (o) => <PortalPayments org={o} /> },
  { id: 'account', label: 'Account', icon: 'user', el: (o) => <PortalAccount org={o} /> },
];

export function PortalShell({ onSwitchToWorkspace }: { onSwitchToWorkspace?: () => void }) {
  const { me, logout } = useAuth();
  const { segments } = useHashRoute();
  const accounts = me?.customer_accounts ?? [];
  const [org, setOrg] = useState(accounts[0]?.organization.id ?? '');
  const account = accounts.find((a) => a.organization.id === org) ?? accounts[0];
  const page = PORTAL_NAV.find((n) => n.id === segments[1]) ?? PORTAL_NAV[0];
  if (!account) return <div className="p-8"><Notice tone="info">No customer portal access is linked to this account.</Notice></div>;
  return (
    <div className="min-h-full">
      <header className="sticky top-0 z-20 border-b border-line bg-ink-950/90 backdrop-blur">
        <div className="mx-auto flex h-16 max-w-6xl items-center gap-3 px-4">
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-accent to-electric text-ink-950"><Icon name="truck" size={17} /></span>
          <div className="min-w-0 leading-tight"><div className="truncate text-sm font-semibold">{account.organization.name}</div><div className="truncate text-xs text-fg3">Customer portal · {account.customer.name}</div></div>
          <div className="ml-auto flex items-center gap-2">
            {accounts.length > 1 && <select className="input !w-auto !py-1.5 text-[13px]" aria-label="Switch courier company" value={account.organization.id} onChange={(e) => setOrg(e.target.value)}>
              {accounts.map((a) => <option key={a.organization.id} value={a.organization.id}>{a.organization.name}</option>)}</select>}
            {onSwitchToWorkspace && <Button variant="ghost" icon="building" onClick={onSwitchToWorkspace}>Staff workspace</Button>}
            <Button variant="ghost" icon="logout" onClick={() => void logout()}><span className="hidden sm:inline">Sign out</span></Button>
          </div>
        </div>
        <nav className="mx-auto flex max-w-6xl gap-1 overflow-x-auto px-4 pb-2" aria-label="Portal">
          {PORTAL_NAV.map((n) => <a key={n.id} href={`#/portal/${n.id}`} aria-current={page.id === n.id ? 'page' : undefined}
            className={`nav-link whitespace-nowrap ${page.id === n.id ? 'nav-active' : ''}`}><Icon name={n.icon} size={15} />{n.label}</a>)}
        </nav>
      </header>
      <main key={`${account.organization.id}/${page.id}/${segments[2] ?? ''}`} className="mx-auto max-w-6xl px-4 py-6 rise">{page.el(account.organization.id, segments[2])}</main>
    </div>
  );
}

interface PortalShipmentSummary { id: string; tracking_number: string; reference: string | null; status: string; status_label: string; service_type: string; recipient: { contact_name: string; city: string }; created_at: string; expected_delivery_at: string | null; delivered_at: string | null; cancellation_requested: boolean }
interface InvoiceSummary { id: string; number: string; status: string; currency: string; issue_date: string; due_date: string; total_minor: number; balance_minor: number; overdue: boolean }

function PortalDashboard({ org }: { org: string }) {
  const d = useResource<{ customer: { name: string }; counts: Record<string, number>; recent_activity: { shipment_id: string; tracking_number: string; label: string; occurred_at: string }[];
    billing: { currency: string; outstanding_invoices: number; outstanding_minor: number; overdue_invoices: number; overdue_minor: number; recent_invoices: InvoiceSummary[]; recent_payments: { received_on: string; amount_minor: number; currency: string; method: string }[] } }>(portalPath(org, '/dashboard'));
  return (
    <Loadable state={d} label="Loading overview">{(x) => (
      <>
        <PageHeader title={`Welcome, ${x.customer.name}`} actions={<Button variant="primary" icon="plus" onClick={() => navigate('portal/shipments/new')}>Request a shipment</Button>} />
        <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-5">
          <Kpi label="Active shipments" value={x.counts.active} icon="package" />
          <Kpi label="Delivered" value={x.counts.delivered} icon="check" tone="good" />
          <Kpi label="Pending requests" value={x.counts.pending_requests} icon="clock" tone="warn" />
          <Kpi label="Outstanding" value={money(x.billing.outstanding_minor, x.billing.currency)} sub={`${x.billing.outstanding_invoices} open invoice(s)`} icon="file" />
          <Kpi label="Overdue" value={money(x.billing.overdue_minor, x.billing.currency)} sub={`${x.billing.overdue_invoices} invoice(s)`} icon="alert" tone={x.billing.overdue_invoices ? 'bad' : 'good'} />
        </div>
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Recent activity" pad={false}>{x.recent_activity.length === 0 ? <Empty icon="package" title="No activity yet" /> :
            <ul className="divide-y divide-line">{x.recent_activity.map((a, i) => <li key={i} className="flex items-center justify-between p-3 text-sm">
              <a className="font-mono text-accent" href={`#/portal/shipments/${a.shipment_id}`}>{a.tracking_number}</a><span>{a.label}</span><span className="text-xs text-fg3">{fmtDateTime(a.occurred_at)}</span></li>)}</ul>}</Card>
          <Card title="Recent invoices" pad={false}>{x.billing.recent_invoices.length === 0 ? <Empty icon="file" title="No invoices yet" /> :
            <InvoiceTable items={x.billing.recent_invoices} />}</Card>
        </div>
      </>)}</Loadable>
  );
}

function PortalShipments({ org }: { org: string }) {
  const [status, setStatus] = useState('');
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const list = useResource<{ items: PortalShipmentSummary[]; pagination: { total: number } }>(portalPath(org, `/shipments${qs({ status, q, limit: 25, offset })}`));
  return (
    <>
      <PageHeader title="Your shipments" actions={<Button variant="primary" icon="plus" onClick={() => navigate('portal/shipments/new')}>Request a shipment</Button>} />
      <Card pad={false}>
        <div className="grid gap-3 border-b border-line p-4 sm:grid-cols-3">
          <TextInput label="Search" placeholder="Tracking number or reference" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} />
          <SelectInput label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}
            options={[{ value: '', label: 'All' }, ...['requested', 'created', 'picked_up', 'in_transit', 'out_for_delivery', 'delivered', 'delivery_failed', 'cancelled'].map((s) => ({ value: s, label: label(s) }))]} />
        </div>
        <Loadable state={list} label="Loading shipments">{(d) => d.items.length === 0 ? <Empty icon="package" title="No shipments found" /> : (
          <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Tracking</th><th>Status</th><th>To</th><th>Service</th><th>Created</th><th>Expected</th></tr></thead>
            <tbody>{d.items.map((s) => <tr key={s.id} className="cursor-pointer" onClick={() => navigate(`portal/shipments/${s.id}`)}>
              <td className="font-mono text-accent">{s.tracking_number}{s.reference && <div className="font-sans text-xs text-fg3">{s.reference}</div>}</td>
              <td><Status s={s.status} text={s.status_label} />{s.cancellation_requested && <Badge tone="warn">cancellation requested</Badge>}</td>
              <td>{s.recipient.contact_name}<div className="text-xs text-fg3">{s.recipient.city}</div></td><td>{label(s.service_type)}</td>
              <td>{fmtDateTime(s.created_at)}</td><td>{fmtDateTime(s.expected_delivery_at)}</td></tr>)}</tbody></table></div>)}
        </Loadable>
        {list.data && <Pagination total={list.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}
      </Card>
    </>
  );
}

function PortalRequest({ org }: { org: string }) {
  const toast = useToast();
  const [sender, setSender] = useState<Address>(emptyAddress());
  const [recipient, setRecipient] = useState<Address>(emptyAddress());
  const [parcel, setParcel] = useState({ weight_kg: '', length_cm: '', width_cm: '', height_cm: '', description: '', fragile: false });
  const [meta, setMeta] = useState({ service_type: 'standard', reference: '', delivery_instructions: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [key] = useState(newKey);
  const submit = async () => {
    setBusy(true); setErrors({}); setError(null);
    const dims = parcel.length_cm && parcel.width_cm && parcel.height_cm ? { length_cm: parcel.length_cm, width_cm: parcel.width_cm, height_cm: parcel.height_cm } : {};
    try {
      const s = await api.postOnce<{ id: string; tracking_number: string }>(portalPath(org, '/shipments'), {
        sender: cleanAddress(sender), recipient: cleanAddress(recipient), service_type: meta.service_type, reference: meta.reference || null,
        delivery_instructions: meta.delivery_instructions || null,
        parcels: [{ package_type: 'box', weight_kg: parcel.weight_kg, description: parcel.description || null, fragile: parcel.fragile, ...dims }] }, key);
      toast(`Request ${s.tracking_number} sent for approval`, 'good');
      navigate(`portal/shipments/${s.id}`);
    } catch (e) { setErrors(fieldErrors(e)); setError(errorMessage(e)); } finally { setBusy(false); }
  };
  return (
    <>
      <PageHeader title="Request a shipment" subtitle="Your request is reviewed by the courier before it is booked." />
      {error && <div className="mb-3"><Notice tone="bad">{error}</Notice></div>}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><AddressFields title="Pick up from" value={sender} onChange={setSender} errors={errors} prefix="sender" /></Card>
        <Card><AddressFields title="Deliver to" value={recipient} onChange={setRecipient} errors={errors} prefix="recipient" /></Card>
        <Card title="Parcel">
          <div className="grid gap-3 sm:grid-cols-2">
            <TextInput label="Weight (kg)" inputMode="decimal" value={parcel.weight_kg} error={errors['parcels.0.weight_kg']} onChange={(e) => setParcel({ ...parcel, weight_kg: e.target.value })} />
            <TextInput label="Description" value={parcel.description} onChange={(e) => setParcel({ ...parcel, description: e.target.value })} />
            <TextInput label="Length (cm)" inputMode="decimal" value={parcel.length_cm} onChange={(e) => setParcel({ ...parcel, length_cm: e.target.value })} />
            <TextInput label="Width (cm)" inputMode="decimal" value={parcel.width_cm} onChange={(e) => setParcel({ ...parcel, width_cm: e.target.value })} />
            <TextInput label="Height (cm)" inputMode="decimal" value={parcel.height_cm} onChange={(e) => setParcel({ ...parcel, height_cm: e.target.value })} />
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={parcel.fragile} onChange={(e) => setParcel({ ...parcel, fragile: e.target.checked })} />Fragile</label>
          </div>
        </Card>
        <Card title="Service">
          <div className="space-y-3">
            <SelectInput label="Service" value={meta.service_type} onChange={(e) => setMeta({ ...meta, service_type: e.target.value })} options={['economy', 'standard', 'express', 'same_day'].map((s) => ({ value: s, label: label(s) }))} />
            <TextInput label="Your reference (optional)" value={meta.reference} onChange={(e) => setMeta({ ...meta, reference: e.target.value })} />
            <TextInput label="Delivery instructions (optional)" value={meta.delivery_instructions} onChange={(e) => setMeta({ ...meta, delivery_instructions: e.target.value })} />
            <Button variant="primary" icon="send" busy={busy} onClick={() => void submit()}>Send request</Button>
          </div>
        </Card>
      </div>
    </>
  );
}

function PortalShipment({ org, id }: { org: string; id: string }) {
  const toast = useToast();
  const s = useResource<PortalShipmentSummary & { sender: Address; recipient: Address & { contact_name: string }; parcels: { sequence: number; weight_kg: number; description: string | null }[];
    events: TrackEvent[]; delivery_confirmation: { received_by: string; delivered_at: string } | null; can_cancel: boolean; can_request_cancellation: boolean; delivery_instructions: string | null; cancellation_reason: string | null }>(portalPath(org, `/shipments/${id}`));
  const cancel = async () => {
    const reason = window.prompt('Reason for cancelling');
    if (!reason) return;
    try { s.setData(await api.post(portalPath(org, `/shipments/${id}/cancel`), { reason })); toast('Cancellation recorded', 'good'); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <Loadable state={s} label="Loading shipment">{(d) => (
      <>
        <PageHeader title={d.tracking_number} subtitle={<span className="flex items-center gap-2"><Status s={d.status} text={d.status_label} />{label(d.service_type)}</span>}
          actions={<div className="flex gap-2"><Button icon="prev" onClick={() => navigate('portal/shipments')}>Back</Button>
            {(d.can_cancel || d.can_request_cancellation) && <Button variant="danger" onClick={() => void cancel()}>{d.can_cancel ? 'Cancel request' : 'Request cancellation'}</Button>}</div>} />
        {d.cancellation_requested && <div className="mb-3"><Notice tone="warn">Cancellation requested; the courier will confirm.</Notice></div>}
        <div className="grid gap-4 lg:grid-cols-3">
          <Card title="Tracking" className="lg:col-span-2">
            {d.delivery_confirmation && <div className="mb-3"><Notice tone="good" title="Delivered">Received by {d.delivery_confirmation.received_by} on {fmtDateTime(d.delivery_confirmation.delivered_at)}</Notice></div>}
            <Timeline events={d.events} />
          </Card>
          <Card title="Details">
            <KeyValue items={[['From', `${d.sender.contact_name}, ${d.sender.city}`], ['To', `${d.recipient.contact_name}, ${d.recipient.line1}, ${d.recipient.city}`],
              ['Parcels', d.parcels.map((p) => `${p.weight_kg} kg${p.description ? ` ${p.description}` : ''}`).join('; ')],
              ['Expected', fmtDateTime(d.expected_delivery_at)], ['Instructions', d.delivery_instructions ?? '-'], ['Reference', d.reference ?? '-']]} />
          </Card>
        </div>
      </>)}</Loadable>
  );
}

function InvoiceTable({ items, onOpen }: { items: InvoiceSummary[]; onOpen?: (id: string) => void }) {
  return (
    <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Invoice</th><th>Status</th><th>Issued</th><th>Due</th><th className="num">Total</th><th className="num">Balance</th></tr></thead>
      <tbody>{items.map((i) => <tr key={i.id} className="cursor-pointer" onClick={() => (onOpen ? onOpen(i.id) : navigate(`portal/invoices/${i.id}`))}>
        <td className="font-mono text-accent">{i.number}</td><td><Status s={i.status} />{i.overdue && <Badge tone="bad">overdue</Badge>}</td>
        <td>{i.issue_date}</td><td>{i.due_date}</td><td className="num">{money(i.total_minor, i.currency)}</td><td className="num">{money(i.balance_minor, i.currency)}</td></tr>)}</tbody></table></div>
  );
}

function PortalInvoices({ org }: { org: string }) {
  const [offset, setOffset] = useState(0);
  const list = useResource<{ items: InvoiceSummary[]; pagination: { total: number } }>(portalPath(org, `/invoices${qs({ limit: 25, offset })}`));
  return (
    <>
      <PageHeader title="Invoices" />
      <Card pad={false}><Loadable state={list} label="Loading invoices">{(d) => d.items.length === 0 ? <Empty icon="file" title="No invoices yet" /> : <InvoiceTable items={d.items} />}</Loadable>
        {list.data && <Pagination total={list.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}</Card>
    </>
  );
}

export interface InvoiceDetailData extends InvoiceSummary {
  subtotal_minor: number; tax_minor: number; amount_paid_minor: number; amount_credited_minor: number; customer_name: string | null;
  lines: { sequence: number; description: string; amount_minor: number; tax_minor: number; total_minor: number; tracking_number: string | null }[];
  tax_summary: { name: string; rate_bps: number; tax_minor: number }[];
  credit_notes: { number: string; total_minor: number; reason: string; issue_date: string }[];
  payments: { amount_minor: number; status: string; method: string; reference: string | null; received_on: string }[];
}

export function InvoiceBody({ d }: { d: InvoiceDetailData }) {
  const c = d.currency;
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Card title="Lines" className="lg:col-span-2" pad={false}>
        <table className="tbl"><thead><tr><th>#</th><th>Description</th><th className="num">Amount</th><th className="num">Tax</th><th className="num">Total</th></tr></thead>
          <tbody>{d.lines.map((l) => <tr key={l.sequence}><td>{l.sequence}</td><td>{l.description}</td><td className="num">{money(l.amount_minor, c)}</td><td className="num">{money(l.tax_minor, c)}</td><td className="num">{money(l.total_minor, c)}</td></tr>)}</tbody></table>
      </Card>
      <Card title="Totals">
        <KeyValue items={[['Subtotal', money(d.subtotal_minor, c)], ...d.tax_summary.map((t) => [`${t.name} ${(t.rate_bps / 100).toFixed(2)}%`, money(t.tax_minor, c)] as [string, string]),
          ['Total', money(d.total_minor, c)], ['Paid', money(d.amount_paid_minor, c)], ['Credited', money(d.amount_credited_minor, c)], ['Balance due', money(d.balance_minor, c)]]} />
        {d.payments.length > 0 && <><h4 className="mt-4 text-sm font-medium">Payments</h4><ul className="text-sm">{d.payments.map((p, i) => <li key={i}>{p.received_on} · {label(p.method)} · {money(p.amount_minor, c)}{p.status === 'reversed' && <Badge tone="bad">reversed</Badge>}</li>)}</ul></>}
        {d.credit_notes.length > 0 && <><h4 className="mt-4 text-sm font-medium">Credit notes</h4><ul className="text-sm">{d.credit_notes.map((n) => <li key={n.number}>{n.number} · {money(n.total_minor, c)} · {n.reason}</li>)}</ul></>}
      </Card>
    </div>
  );
}

function PortalInvoice({ org, id }: { org: string; id: string }) {
  const inv = useResource<InvoiceDetailData>(portalPath(org, `/invoices/${id}`));
  const toast = useToast();
  return (
    <Loadable state={inv} label="Loading invoice">{(d) => (
      <>
        <PageHeader title={`Invoice ${d.number}`} subtitle={<span className="flex items-center gap-2"><Status s={d.status} />Issued {d.issue_date} · due {d.due_date}{d.overdue && <Badge tone="bad">overdue</Badge>}</span>}
          actions={<div className="flex gap-2"><Button icon="prev" onClick={() => navigate('portal/invoices')}>Back</Button>
            <Button icon="download" onClick={() => downloadFile(portalPath(org, `/invoices/${id}/pdf`), `${d.number}.pdf`).catch((e) => toast(errorMessage(e), 'bad'))}>PDF</Button></div>} />
        <InvoiceBody d={d} />
      </>)}</Loadable>
  );
}

function PortalPayments({ org }: { org: string }) {
  const list = useResource<{ items: { received_on: string; amount_minor: number; currency: string; method: string; reference: string | null; status: string; unapplied_minor: number; allocations: { invoice_number: string; amount_minor: number; status: string }[] }[] }>(portalPath(org, '/payments?limit=50'));
  return (
    <>
      <PageHeader title="Payment history" subtitle="Payments recorded by the courier company." />
      <Card pad={false}><Loadable state={list} label="Loading payments">{(d) => d.items.length === 0 ? <Empty icon="database" title="No payments recorded" /> : (
        <table className="tbl"><thead><tr><th>Received</th><th>Method</th><th>Reference</th><th className="num">Amount</th><th>Applied to</th></tr></thead>
          <tbody>{d.items.map((p, i) => <tr key={i}><td>{p.received_on}{p.status === 'void' && <Badge tone="bad">void</Badge>}</td><td>{label(p.method)}</td><td>{p.reference ?? '-'}</td><td className="num">{money(p.amount_minor, p.currency)}</td>
            <td className="text-xs">{p.allocations.filter((a) => a.status === 'active').map((a) => `${a.invoice_number}: ${money(a.amount_minor, p.currency)}`).join(', ') || '-'}{p.unapplied_minor > 0 && <div>Unapplied {money(p.unapplied_minor, p.currency)}</div>}</td></tr>)}</tbody></table>)}
      </Loadable></Card>
    </>
  );
}

function PortalAccount({ org }: { org: string }) {
  const toast = useToast();
  const acc = useResource<{ role: string; notify_status_updates: boolean; can_edit_contact: boolean; customer: { name: string; customer_code: string; email: string | null; phone: string | null; tax_id: string | null; payment_terms_days: number; currency: string; billing_address: Record<string, string | null> } }>(portalPath(org, '/account'));
  const [form, setForm] = useState<{ email: string; phone: string } | null>(null);
  const save = async (body: Record<string, unknown>) => {
    try { acc.setData(await api.patch(portalPath(org, '/account'), body)); toast('Saved', 'good'); setForm(null); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <Loadable state={acc} label="Loading account">{(a) => (
      <>
        <PageHeader title="Account" subtitle={`${a.customer.name} (${a.customer.customer_code}) · ${label(a.role)}`} />
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Company contact">
            {form ? <div className="space-y-3">
              <TextInput label="Email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
              <TextInput label="Phone" value={form.phone} onChange={(e) => setForm({ ...form, phone: e.target.value })} />
              <div className="flex gap-2"><Button onClick={() => setForm(null)}>Cancel</Button><Button variant="primary" onClick={() => void save({ email: form.email || null, phone: form.phone || null })}>Save</Button></div>
            </div> : <>
              <KeyValue items={[['Email', a.customer.email ?? '-'], ['Phone', a.customer.phone ?? '-'], ['Tax ID', a.customer.tax_id ?? '-'],
                ['Billing', Object.values(a.customer.billing_address).filter(Boolean).join(', ') || '-'], ['Terms', `${a.customer.payment_terms_days} days, ${a.customer.currency}`]]} />
              {a.can_edit_contact ? <div className="mt-3"><Button icon="edit" onClick={() => setForm({ email: a.customer.email ?? '', phone: a.customer.phone ?? '' })}>Edit contact</Button></div>
                : <p className="mt-3 text-xs text-fg3">Only a customer administrator can change company details.</p>}</>}
          </Card>
          <Card title="Notifications">
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={a.notify_status_updates} onChange={(e) => void save({ notify_status_updates: e.target.checked })} />Email me when a shipment status changes</label>
            <p className="mt-2 text-xs text-fg3">Emails are sent only if the courier company has configured outbound mail.</p>
          </Card>
        </div>
      </>)}</Loadable>
  );
}

