// Shipment list (filters, search, pagination) and the shipment creation form.
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api, errorMessage, fieldErrors, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { Button, Card, Empty, Modal, Notice, PageHeader, Spinner } from '../components/ui';
import { AddressFields, ErrorState, Pagination, SelectInput, ShipmentStatusBadge, TextInput, cleanAddress, emptyAddress,
  fmtDateTime, label, localToIso, navigate, toMinor } from '../components/ops';
import type { Address, Page, ShipmentStatus, ShipmentSummary, Shipment } from '../opsTypes';
import { useToast } from '../toast';

export const SHIPMENT_STATUSES: ShipmentStatus[] = ['draft', 'created', 'awaiting_pickup', 'picked_up', 'at_facility', 'in_transit',
  'out_for_delivery', 'delivered', 'delivery_failed', 'returned', 'cancelled'];
export const SERVICE_TYPES = ['standard', 'express', 'same_day', 'economy'];
export const PRIORITIES = ['low', 'normal', 'high', 'urgent'];
export const PACKAGE_TYPES = ['box', 'envelope', 'pallet', 'tube', 'bag', 'other'];
const LIMIT = 25;

export function ShipmentsPage() {
  const { can } = useAuth();
  const [filters, setFilters] = useState({ q: '', status: '', created_from: '', created_to: '' });
  const [applied, setApplied] = useState(filters);
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Page<ShipmentSummary> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await api.get<Page<ShipmentSummary>>(orgPath(`/shipments${qs({ ...applied, limit: LIMIT, offset })}`)));
      setError(null);
    } catch (e) { setError(errorMessage(e)); } finally { setLoading(false); }
  }, [applied, offset]);
  useEffect(() => { void load(); }, [load]);

  const apply = (e?: FormEvent) => { e?.preventDefault(); setOffset(0); setApplied(filters); };
  const filtered = Object.values(applied).some(Boolean);

  return (
    <>
      <PageHeader title="Shipments" subtitle="Every shipment your organization is handling, from draft to delivery."
        actions={can('shipments.create') && <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>New shipment</Button>} />
      <Card pad={false}>
        <form className="grid grid-cols-1 gap-3 border-b border-line p-4 sm:grid-cols-2 lg:grid-cols-5" onSubmit={apply} role="search">
          <div className="lg:col-span-2"><TextInput label="Search" placeholder="Tracking number, reference, recipient, city or postcode" value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} /></div>
          <SelectInput label="Status" value={filters.status} onChange={(e) => { const next = { ...filters, status: e.target.value }; setFilters(next); setOffset(0); setApplied(next); }}
            options={[{ value: '', label: 'All statuses' }, ...SHIPMENT_STATUSES.map((s) => ({ value: s, label: label(s) }))]} />
          <TextInput label="Created from" type="date" value={filters.created_from} onChange={(e) => setFilters({ ...filters, created_from: e.target.value })} />
          <TextInput label="Created to" type="date" value={filters.created_to} onChange={(e) => setFilters({ ...filters, created_to: e.target.value })} />
          <div className="flex gap-2 sm:col-span-2 lg:col-span-5">
            <Button type="submit" icon="search">Apply</Button>
            {filtered && <Button variant="ghost" onClick={() => { const blank = { q: '', status: '', created_from: '', created_to: '' }; setFilters(blank); setApplied(blank); setOffset(0); }}>Clear filters</Button>}
          </div>
        </form>
        {error ? <div className="p-4"><ErrorState message={error} onRetry={load} /></div>
          : !data ? <Spinner label="Loading shipments" />
          : data.items.length === 0 ? (
            <Empty icon="package" title={filtered ? 'No shipments match these filters' : 'No shipments yet'}>
              {filtered ? 'Try a different search or clear the filters.' : can('shipments.create') ? 'Create your first shipment to start tracking it.' : 'Shipments created by your team will appear here.'}
            </Empty>
          ) : (
            <div className={`overflow-x-auto ${loading ? 'opacity-60' : ''}`}>
              <table className="tbl">
                <thead><tr><th>Tracking number</th><th>Status</th><th>Recipient</th><th>Destination</th><th>Service</th><th className="num">Parcels</th><th className="num">Weight (kg)</th><th>Created</th></tr></thead>
                <tbody>
                  {data.items.map((s) => (
                    <tr key={s.id} className="cursor-pointer" onClick={() => navigate(`shipments/${s.id}`)}>
                      <td><a className="font-mono text-accent hover:underline" href={`#/shipments/${s.id}`} onClick={(e) => e.stopPropagation()}>{s.tracking_number}</a>
                        {s.reference && <div className="text-[11px] text-fg3">{s.reference}</div>}</td>
                      <td><ShipmentStatusBadge status={s.status} /></td>
                      <td>{s.recipient.contact_name}</td>
                      <td>{s.recipient.city}, {s.recipient.country_code}</td>
                      <td>{label(s.service_type)}{s.priority !== 'normal' && <span className="ml-1 text-[11px] text-fg3">({s.priority})</span>}</td>
                      <td className="num">{s.parcel_count}</td>
                      <td className="num">{s.total_weight_kg}</td>
                      <td>{fmtDateTime(s.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {data && <Pagination total={data.pagination.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      </Card>
      {creating && <CreateShipmentModal onClose={() => setCreating(false)} onCreated={(s) => { setCreating(false); navigate(`shipments/${s.id}`); }} />}
    </>
  );
}

interface ParcelDraft { package_type: string; weight_kg: string; length_cm: string; width_cm: string; height_cm: string; fragile: boolean; description: string }
const emptyParcel = (): ParcelDraft => ({ package_type: 'box', weight_kg: '', length_cm: '', width_cm: '', height_cm: '', fragile: false, description: '' });

export function parcelBody(p: ParcelDraft) {
  const dims = p.length_cm || p.width_cm || p.height_cm;
  return { package_type: p.package_type, weight_kg: p.weight_kg, fragile: p.fragile, description: p.description || null,
    ...(dims ? { length_cm: p.length_cm || null, width_cm: p.width_cm || null, height_cm: p.height_cm || null } : {}) };
}

function CreateShipmentModal({ onClose, onCreated }: { onClose: () => void; onCreated: (s: Shipment) => void }) {
  const toast = useToast();
  const [sender, setSender] = useState<Address>(emptyAddress());
  const [recipient, setRecipient] = useState<Address>(emptyAddress());
  const [parcels, setParcels] = useState<ParcelDraft[]>([emptyParcel()]);
  const { can: canDo } = useAuth();
  const [customers, setCustomers] = useState<{ id: string; name: string }[]>([]);
  const [customerId, setCustomerId] = useState('');
  useEffect(() => {
    if (canDo('customers.view')) api.get<Page<{ id: string; name: string }>>(orgPath('/customers?status=active&limit=100')).then((r) => setCustomers(r.items)).catch(() => setCustomers([]));
  }, [canDo]);
  const [meta, setMeta] = useState({ reference: '', service_type: 'standard', priority: 'normal', declared_value: '', delivery_instructions: '', expected_pickup_at: '', expected_delivery_at: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (submitNow: boolean) => {
    const local: Record<string, string> = {};
    const minor = toMinor(meta.declared_value);
    if (Number.isNaN(minor)) local.declared_value_minor = 'Enter an amount like 1250 or 1250.50';
    parcels.forEach((p, i) => { if (!(Number(p.weight_kg) > 0)) local[`parcels.${i}.weight_kg`] = 'Enter a weight above 0'; });
    setErrors(local);
    if (Object.keys(local).length) return;
    setBusy(true); setError(null);
    try {
      const s = await api.post<Shipment>(orgPath('/shipments'), {
        reference: meta.reference || null, service_type: meta.service_type, priority: meta.priority,
        declared_value_minor: minor, delivery_instructions: meta.delivery_instructions || null,
        expected_pickup_at: localToIso(meta.expected_pickup_at), expected_delivery_at: localToIso(meta.expected_delivery_at),
        sender: cleanAddress(sender), recipient: cleanAddress(recipient), parcels: parcels.map(parcelBody), submit: submitNow,
        customer_id: customerId || null,
      });
      toast(`Shipment ${s.tracking_number} ${submitNow ? 'created' : 'saved as draft'}`, 'good');
      onCreated(s);
    } catch (e) { setErrors(fieldErrors(e)); setError(errorMessage(e)); } finally { setBusy(false); }
  };

  const setParcel = (i: number, patch: Partial<ParcelDraft>) => setParcels(parcels.map((p, j) => (j === i ? { ...p, ...patch } : p)));

  return (
    <Modal title="New shipment" onClose={onClose} width="max-w-3xl">
      <form className="space-y-4" noValidate onSubmit={(e) => { e.preventDefault(); void submit(true); }}>
        {error && <Notice tone="bad">{error}</Notice>}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <TextInput label="Customer reference" value={meta.reference} onChange={(e) => setMeta({ ...meta, reference: e.target.value })} error={errors.reference} />
          <SelectInput label="Service" value={meta.service_type} options={SERVICE_TYPES} onChange={(e) => setMeta({ ...meta, service_type: e.target.value })} />
          {customers.length > 0 && <SelectInput label="Bill to customer (optional)" value={customerId} onChange={(e) => setCustomerId(e.target.value)}
            options={[{ value: '', label: 'No customer' }, ...customers.map((c) => ({ value: c.id, label: c.name }))]} />}
          <SelectInput label="Priority" value={meta.priority} options={PRIORITIES} onChange={(e) => setMeta({ ...meta, priority: e.target.value })} />
          <TextInput label="Expected pickup" type="datetime-local" value={meta.expected_pickup_at} onChange={(e) => setMeta({ ...meta, expected_pickup_at: e.target.value })} error={errors.expected_pickup_at} />
          <TextInput label="Expected delivery" type="datetime-local" value={meta.expected_delivery_at} onChange={(e) => setMeta({ ...meta, expected_delivery_at: e.target.value })} error={errors.expected_delivery_at ?? errors.body} />
          <TextInput label="Declared value" inputMode="decimal" placeholder="0.00" value={meta.declared_value} onChange={(e) => setMeta({ ...meta, declared_value: e.target.value })} error={errors.declared_value_minor} />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <AddressFields title="Sender" prefix="sender" value={sender} onChange={setSender} errors={errors} />
          <AddressFields title="Recipient" prefix="recipient" value={recipient} onChange={setRecipient} errors={errors} />
        </div>
        <TextInput label="Delivery instructions" value={meta.delivery_instructions} onChange={(e) => setMeta({ ...meta, delivery_instructions: e.target.value })} />
        <fieldset className="rounded-xl border border-line p-4">
          <legend className="px-1 text-[13px] font-semibold">Parcels</legend>
          <div className="space-y-3">
            {parcels.map((p, i) => (
              <div key={i} className="grid grid-cols-2 gap-3 border-b border-line/60 pb-3 sm:grid-cols-7">
                <SelectInput label={`#${i + 1} type`} value={p.package_type} options={PACKAGE_TYPES} onChange={(e) => setParcel(i, { package_type: e.target.value })} />
                <TextInput label="Weight (kg)" inputMode="decimal" required value={p.weight_kg} onChange={(e) => setParcel(i, { weight_kg: e.target.value })} error={errors[`parcels.${i}.weight_kg`] ?? errors[`parcels.${i}`]} />
                <TextInput label="L (cm)" inputMode="decimal" value={p.length_cm} onChange={(e) => setParcel(i, { length_cm: e.target.value })} />
                <TextInput label="W (cm)" inputMode="decimal" value={p.width_cm} onChange={(e) => setParcel(i, { width_cm: e.target.value })} />
                <TextInput label="H (cm)" inputMode="decimal" value={p.height_cm} onChange={(e) => setParcel(i, { height_cm: e.target.value })} />
                <TextInput label="Contents" value={p.description} onChange={(e) => setParcel(i, { description: e.target.value })} />
                <div className="flex items-end gap-2 pb-1">
                  <label className="flex items-center gap-1.5 text-xs text-fg2"><input type="checkbox" checked={p.fragile} onChange={(e) => setParcel(i, { fragile: e.target.checked })} />Fragile</label>
                  {parcels.length > 1 && <button type="button" className="btn btn-ghost !p-1.5" aria-label={`Remove parcel ${i + 1}`} onClick={() => setParcels(parcels.filter((_, j) => j !== i))}>✕</button>}
                </div>
              </div>
            ))}
          </div>
          <Button className="mt-3" icon="plus" onClick={() => setParcels([...parcels, emptyParcel()])}>Add parcel</Button>
        </fieldset>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button busy={busy} onClick={() => void submit(false)}>Save as draft</Button>
          <Button variant="primary" type="submit" busy={busy}>Create shipment</Button>
        </div>
      </form>
    </Modal>
  );
}
