// Shipment detail: addresses, parcels, lifecycle actions, tracking history and editing.
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage, fieldErrors, money, orgPath } from '../api';
import { useResource } from '../components/wave2';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Modal, Notice, PageHeader, Spinner } from '../components/ui';
import { AddressFields, DispatchStatusBadge, ErrorState, KeyValue, SelectInput, ShipmentStatusBadge, TextInput, cleanAddress,
  fmtDateTime, fmtMoney, isoToLocal, label, localToIso } from '../components/ops';
import type { Address, Page, Shipment, ShipmentEvent, ShipmentParcel, ShipmentStatus } from '../opsTypes';
import { useToast } from '../toast';
import { PACKAGE_TYPES, PRIORITIES, SERVICE_TYPES, parcelBody } from './Shipments';

const TRANSITION_PERMISSION = (target: string) => target === 'cancelled' ? 'shipments.cancel' : target === 'created' ? 'shipments.update' : 'shipments.track';
const EVENT_TYPES = ['note', 'scan', 'location_update', 'exception', 'delivery_attempt', 'customer_contact'];

function addressLines(a: Address) {
  return [a.company, a.line1, a.line2, [a.city, a.region, a.postal_code].filter(Boolean).join(', '), a.country_code].filter(Boolean);
}

export function ShipmentDetailPage({ id }: { id: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const [shipment, setShipment] = useState<Shipment | null>(null);
  const [events, setEvents] = useState<ShipmentEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [transition, setTransition] = useState<ShipmentStatus | null>(null);
  const [editing, setEditing] = useState(false);
  const [parcelEdit, setParcelEdit] = useState<ShipmentParcel | 'new' | null>(null);
  const [addingEvent, setAddingEvent] = useState(false);

  const load = useCallback(async () => {
    try {
      const [s, e] = await Promise.all([api.get<Shipment>(orgPath(`/shipments/${id}`)),
        api.get<Page<ShipmentEvent>>(orgPath(`/shipments/${id}/events?limit=200`))]);
      setShipment(s); setEvents(e.items); setError(null);
    } catch (e) { setError(errorMessage(e)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  if (error) return <><a href="#/shipments" className="mb-4 inline-block text-[13px] text-fg2 hover:underline">← Shipments</a><ErrorState message={error} onRetry={load} /></>;
  if (!shipment) return <Spinner label="Loading shipment" />;

  const actions = shipment.allowed_transitions.filter((t) => can(TRANSITION_PERMISSION(t)));
  const canEdit = shipment.editable && can('shipments.update');
  const removeParcel = async (p: ShipmentParcel) => {
    if (!window.confirm(`Remove parcel ${p.sequence}?`)) return;
    try { await api.del(orgPath(`/shipments/${id}/parcels/${p.id}`)); toast('Parcel removed', 'good'); await load(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };

  return (
    <>
      <a href="#/shipments" className="mb-3 inline-block text-[13px] text-fg2 hover:underline">← Shipments</a>
      <PageHeader title={shipment.tracking_number}
        subtitle={<span className="flex flex-wrap items-center gap-2"><ShipmentStatusBadge status={shipment.status} />{label(shipment.service_type)} · {label(shipment.priority)} priority{shipment.reference && <> · Ref {shipment.reference}</>}</span>}
        actions={<>
          {canEdit && <Button icon="edit" onClick={() => setEditing(true)}>Edit details</Button>}
          {can('shipments.track') && !['draft', 'cancelled'].includes(shipment.status) && <Button icon="pin" onClick={() => setAddingEvent(true)}>Add tracking event</Button>}
        </>} />

      {actions.length > 0 && (
        <Card title="Next steps" subtitle="Only transitions permitted by the shipment lifecycle and your role are shown." className="mb-4">
          <div className="flex flex-wrap gap-2">
            {actions.map((t) => <Button key={t} variant={t === 'cancelled' ? 'danger' : 'secondary'} onClick={() => setTransition(t)}>{t === 'created' ? 'Submit shipment' : `Mark ${label(t).toLowerCase()}`}</Button>)}
          </div>
        </Card>
      )}
      {shipment.status === 'cancelled' && <div className="mb-4"><Notice tone="warn" title="Cancelled">{shipment.cancellation_reason}</Notice></div>}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {(['sender', 'recipient'] as const).map((k) => (
              <Card key={k} title={label(k)}>
                <div className="text-[14px] font-medium">{shipment[k].contact_name}</div>
                {addressLines(shipment[k]).map((l, i) => <div key={i} className="text-[13px] text-fg2">{l}</div>)}
                <div className="mt-2 text-xs text-fg3">{[shipment[k].phone, shipment[k].email].filter(Boolean).join(' · ') || 'No contact details'}</div>
                {shipment[k].latitude != null && <div className="mt-1 text-xs text-fg3">{shipment[k].latitude}, {shipment[k].longitude}</div>}
              </Card>
            ))}
          </div>
          <Card title="Parcels" subtitle={`${shipment.parcel_count} parcel(s), ${shipment.total_weight_kg} kg total`}
            actions={canEdit && <Button icon="plus" onClick={() => setParcelEdit('new')}>Add parcel</Button>} pad={false}>
            {shipment.parcels.length === 0 ? <Empty icon="box" title="No parcels yet">Add at least one parcel before submitting.</Empty> : (
              <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
                <thead><tr><th>#</th><th>Type</th><th className="num">Weight (kg)</th><th>Dimensions (cm)</th><th>Contents</th><th>Handling</th>{canEdit && <th />}</tr></thead>
                <tbody>{shipment.parcels.map((p) => (
                  <tr key={p.id}>
                    <td>{p.sequence}</td><td>{label(p.package_type)}</td><td className="num">{p.weight_kg}</td>
                    <td>{p.length_cm ? `${p.length_cm} × ${p.width_cm} × ${p.height_cm}` : '-'}</td>
                    <td>{p.description ?? '-'}</td>
                    <td>{p.fragile && <Badge tone="warn">Fragile</Badge>} {p.handling_instructions}</td>
                    {canEdit && <td className="text-right"><Button variant="ghost" icon="edit" aria-label={`Edit parcel ${p.sequence}`} onClick={() => setParcelEdit(p)} />
                      <Button variant="ghost" icon="trash" aria-label={`Remove parcel ${p.sequence}`} onClick={() => void removeParcel(p)} /></td>}
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </Card>
          <Card title="Tracking history" subtitle="Append-only record of every status change and event.">
            {events.length === 0 ? <Empty icon="clock" title="No events" /> : (
              <ol className="relative space-y-4 border-l border-line pl-5">
                {events.map((e) => (
                  <li key={e.id}>
                    <span className="absolute -left-[5px] mt-1.5 h-2.5 w-2.5 rounded-full bg-accent" aria-hidden />
                    <div className="flex flex-wrap items-center gap-2 text-[13px]">
                      <span className="font-medium">{e.status_to ? `${label(e.status_from ?? 'new')} → ${label(e.status_to)}` : label(e.event_type)}</span>
                      {e.source !== 'user' && <Badge tone="neutral">{e.source}</Badge>}
                    </div>
                    <div className="text-xs text-fg3">{fmtDateTime(e.occurred_at)}{e.location_text && ` · ${e.location_text}`}</div>
                    {e.description && <div className="mt-0.5 text-[13px] text-fg2">{e.description}</div>}
                  </li>
                ))}
              </ol>
            )}
          </Card>
        </div>
        <div className="space-y-4">
          <Card title="Summary">
            <KeyValue items={[
              ['Created', fmtDateTime(shipment.created_at)], ['Expected pickup', fmtDateTime(shipment.expected_pickup_at)],
              ['Expected delivery', fmtDateTime(shipment.expected_delivery_at)], ['Picked up', fmtDateTime(shipment.picked_up_at)],
              ['Delivered', fmtDateTime(shipment.delivered_at)], ['Declared value', fmtMoney(shipment.declared_value_minor, shipment.currency)],
              ['Instructions', shipment.delivery_instructions ?? '-'],
            ]} />
          </Card>
          <Card title="Dispatch">
            {shipment.dispatch ? (
              <a className="flex items-center gap-2 text-[13px] text-accent hover:underline" href={`#/dispatches/${shipment.dispatch.dispatch_id}`}>
                {shipment.dispatch.reference} <DispatchStatusBadge status={shipment.dispatch.status} />
              </a>
            ) : <p className="text-[13px] text-fg3">Not on an active dispatch.</p>}
          </Card>
        </div>
      </div>
      <ShipmentWave2Panels shipmentId={id} status={shipment.status} version={shipment.version} />

      {transition && <TransitionModal shipment={shipment} target={transition} onClose={() => setTransition(null)} onDone={async () => { setTransition(null); await load(); }} />}
      {editing && <EditShipmentModal shipment={shipment} onClose={() => setEditing(false)} onSaved={async () => { setEditing(false); await load(); }} />}
      {parcelEdit && <ParcelModal shipmentId={id} parcel={parcelEdit === 'new' ? null : parcelEdit} onClose={() => setParcelEdit(null)} onSaved={async () => { setParcelEdit(null); await load(); }} />}
      {addingEvent && <EventModal shipmentId={id} onClose={() => setAddingEvent(false)} onSaved={async () => { setAddingEvent(false); await load(); }} />}
    </>
  );
}

function TransitionModal({ shipment, target, onClose, onDone }: { shipment: Shipment; target: ShipmentStatus; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState({ location_text: '', description: '', reason: '', occurred_at: '' });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cancelling = target === 'cancelled';
  return (
    <Modal title={cancelling ? 'Cancel shipment' : `Mark ${label(target).toLowerCase()}`} onClose={onClose}>
      <form className="space-y-3" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        try {
          await api.post(orgPath(`/shipments/${shipment.id}/transitions`), { status: target, location_text: form.location_text || null,
            description: form.description || null, reason: form.reason || null, occurred_at: localToIso(form.occurred_at) });
          toast(`Shipment ${label(target).toLowerCase()}`, 'good');
          onDone();
        } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <Notice tone="bad">{error}</Notice>}
        {cancelling ? <TextInput label="Cancellation reason" required value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} />
          : <>
            <TextInput label="Location (optional)" value={form.location_text} onChange={(e) => setForm({ ...form, location_text: e.target.value })} />
            <TextInput label="Note (optional)" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            <TextInput label="When (defaults to now)" type="datetime-local" value={form.occurred_at} onChange={(e) => setForm({ ...form, occurred_at: e.target.value })} />
          </>}
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Back</Button><Button type="submit" variant={cancelling ? 'danger' : 'primary'} busy={busy}>Confirm</Button></div>
      </form>
    </Modal>
  );
}

function EditShipmentModal({ shipment, onClose, onSaved }: { shipment: Shipment; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [sender, setSender] = useState<Address>(shipment.sender);
  const [recipient, setRecipient] = useState<Address>(shipment.recipient);
  const [meta, setMeta] = useState({ reference: shipment.reference ?? '', service_type: shipment.service_type, priority: shipment.priority,
    delivery_instructions: shipment.delivery_instructions ?? '', expected_pickup_at: isoToLocal(shipment.expected_pickup_at), expected_delivery_at: isoToLocal(shipment.expected_delivery_at) });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Modal title="Edit shipment" onClose={onClose} width="max-w-3xl">
      <form className="space-y-4" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        try {
          await api.patch(orgPath(`/shipments/${shipment.id}`), { version: shipment.version, reference: meta.reference || null,
            service_type: meta.service_type, priority: meta.priority, delivery_instructions: meta.delivery_instructions || null,
            expected_pickup_at: localToIso(meta.expected_pickup_at), expected_delivery_at: localToIso(meta.expected_delivery_at),
            sender: cleanAddress(sender), recipient: cleanAddress(recipient) });
          toast('Shipment updated', 'good'); onSaved();
        } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <Notice tone="bad">{error}</Notice>}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <TextInput label="Customer reference" value={meta.reference} onChange={(e) => setMeta({ ...meta, reference: e.target.value })} />
          <SelectInput label="Service" value={meta.service_type} options={SERVICE_TYPES} onChange={(e) => setMeta({ ...meta, service_type: e.target.value })} />
          <SelectInput label="Priority" value={meta.priority} options={PRIORITIES} onChange={(e) => setMeta({ ...meta, priority: e.target.value })} />
          <TextInput label="Expected pickup" type="datetime-local" value={meta.expected_pickup_at} onChange={(e) => setMeta({ ...meta, expected_pickup_at: e.target.value })} />
          <TextInput label="Expected delivery" type="datetime-local" value={meta.expected_delivery_at} onChange={(e) => setMeta({ ...meta, expected_delivery_at: e.target.value })} />
          <TextInput label="Delivery instructions" value={meta.delivery_instructions} onChange={(e) => setMeta({ ...meta, delivery_instructions: e.target.value })} />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <AddressFields title="Sender" prefix="sender" value={sender} onChange={setSender} errors={errors} />
          <AddressFields title="Recipient" prefix="recipient" value={recipient} onChange={setRecipient} errors={errors} />
        </div>
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Save changes</Button></div>
      </form>
    </Modal>
  );
}

function ParcelModal({ shipmentId, parcel, onClose, onSaved }: { shipmentId: string; parcel: ShipmentParcel | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [p, setP] = useState({ package_type: parcel?.package_type ?? 'box', weight_kg: parcel ? String(parcel.weight_kg) : '',
    length_cm: parcel?.length_cm ? String(parcel.length_cm) : '', width_cm: parcel?.width_cm ? String(parcel.width_cm) : '',
    height_cm: parcel?.height_cm ? String(parcel.height_cm) : '', fragile: parcel?.fragile ?? false, description: parcel?.description ?? '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Modal title={parcel ? `Edit parcel ${parcel.sequence}` : 'Add parcel'} onClose={onClose}>
      <form className="grid grid-cols-2 gap-3" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        try {
          const body = parcelBody(p);
          if (parcel) await api.patch(orgPath(`/shipments/${shipmentId}/parcels/${parcel.id}`), body);
          else await api.post(orgPath(`/shipments/${shipmentId}/parcels`), body);
          toast(parcel ? 'Parcel updated' : 'Parcel added', 'good'); onSaved();
        } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <div className="col-span-2"><Notice tone="bad">{error}</Notice></div>}
        <SelectInput label="Package type" value={p.package_type} options={PACKAGE_TYPES} onChange={(e) => setP({ ...p, package_type: e.target.value })} />
        <TextInput label="Weight (kg)" inputMode="decimal" required value={p.weight_kg} onChange={(e) => setP({ ...p, weight_kg: e.target.value })} error={errors.weight_kg} />
        <TextInput label="Length (cm)" inputMode="decimal" value={p.length_cm} onChange={(e) => setP({ ...p, length_cm: e.target.value })} error={errors.length_cm ?? errors.body} />
        <TextInput label="Width (cm)" inputMode="decimal" value={p.width_cm} onChange={(e) => setP({ ...p, width_cm: e.target.value })} error={errors.width_cm} />
        <TextInput label="Height (cm)" inputMode="decimal" value={p.height_cm} onChange={(e) => setP({ ...p, height_cm: e.target.value })} error={errors.height_cm} />
        <TextInput label="Contents" value={p.description} onChange={(e) => setP({ ...p, description: e.target.value })} />
        <label className="col-span-2 flex items-center gap-2 text-[13px]"><input type="checkbox" checked={p.fragile} onChange={(e) => setP({ ...p, fragile: e.target.checked })} />Fragile</label>
        <div className="col-span-2 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function EventModal({ shipmentId, onClose, onSaved }: { shipmentId: string; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState({ event_type: 'scan', description: '', location_text: '', occurred_at: '' });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Modal title="Add tracking event" onClose={onClose}>
      <form className="space-y-3" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        try {
          await api.post(orgPath(`/shipments/${shipmentId}/events`), { ...form, location_text: form.location_text || null, occurred_at: localToIso(form.occurred_at) });
          toast('Event recorded', 'good'); onSaved();
        } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <Notice tone="bad">{error}</Notice>}
        <SelectInput label="Event type" value={form.event_type} options={EVENT_TYPES} onChange={(e) => setForm({ ...form, event_type: e.target.value })} />
        <TextInput label="Description" required value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
        <TextInput label="Location (optional)" value={form.location_text} onChange={(e) => setForm({ ...form, location_text: e.target.value })} />
        <TextInput label="When (defaults to now)" type="datetime-local" value={form.occurred_at} onChange={(e) => setForm({ ...form, occurred_at: e.target.value })} />
        <p className="text-xs text-fg3">Tracking events are permanent and cannot be edited or deleted.</p>
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Record event</Button></div>
      </form>
    </Modal>
  );
}

interface ShipmentExtras { customer: { id: string; name: string; customer_code: string } | null; origin: string; cancellation_requested_at: string | null; cancellation_request_reason: string | null }
interface Charge { id: string; status: string; currency: string; actual_weight_g: number; volumetric_weight_g: number; chargeable_weight_g: number; lines: { label: string; amount_minor: number }[]; subtotal_minor: number; tax_minor: number; total_minor: number; tax_breakdown: { name: string; rate_bps: number; tax_minor: number }[]; priced_at: string; invoice_id: string | null }
interface Proof { recipient_name: string; recipient_relationship: string | null; delivered_at: string; recorded_at: string; latitude: number | null; longitude: number | null; notes: string | null; photo_object_id: string | null; signature_object_id: string | null }

/** Customer ownership, pricing snapshot and proof of delivery (Wave 2). */
function ShipmentWave2Panels({ shipmentId, status, version }: { shipmentId: string; status: string; version: number }) {
  const { can } = useAuth();
  const toast = useToast();
  const extras = useResource<ShipmentExtras>(orgPath(`/shipments/${shipmentId}`));
  const charges = useResource<{ items: Charge[] }>(can('billing.view') ? orgPath(`/shipments/${shipmentId}/charges`) : null);
  const proof = useResource<Proof>(status === 'delivered' ? orgPath(`/shipments/${shipmentId}/proof`) : null);
  const [photo, setPhoto] = useState<string | null>(null);
  useEffect(() => { void extras.reload(); void charges.reload(); }, [version]); // eslint-disable-line react-hooks/exhaustive-deps
  const live = charges.data?.items.find((c) => c.status !== 'void');
  const price = async () => {
    try { await api.post(orgPath(`/shipments/${shipmentId}/charges`), {}); toast('Shipment priced', 'good'); await charges.reload(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const showPhoto = async (objectId: string) => {
    try {
      const res = await fetch(orgPath(`/shipments/${shipmentId}/proof/files/${objectId}`), { credentials: 'same-origin' });
      if (!res.ok) throw new Error(`Could not load the file (${res.status})`);
      setPhoto(URL.createObjectURL(await res.blob()));
    } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-3">
      <Card title="Customer">
        {extras.data?.customer ? <KeyValue items={[['Customer', <a key="c" className="text-accent hover:underline" href={`#/customers/${extras.data.customer.id}`}>{extras.data.customer.name}</a>], ['Code', extras.data.customer.customer_code], ['Booked via', label(extras.data.origin)]]} />
          : <p className="text-[13px] text-fg3">No customer account (not billable to a customer).</p>}
        {extras.data?.cancellation_requested_at && <div className="mt-3"><Notice tone="warn" title="Customer requested cancellation">{extras.data.cancellation_request_reason}</Notice></div>}
        {status === 'requested' && <div className="mt-3"><Notice tone="info">Customer request awaiting approval: use the status action “Created” to approve or “Cancelled” to decline.</Notice></div>}
      </Card>
      {can('billing.view') && <Card title="Pricing snapshot" subtitle={live ? `Priced ${fmtDateTime(live.priced_at)} · ${label(live.status)}` : undefined}
        actions={can('billing.manage') && !live?.invoice_id && !['draft', 'requested', 'cancelled'].includes(status) && <Button icon="refresh" onClick={() => void price()}>{live ? 'Re-price' : 'Price now'}</Button>}>
        {!live ? <p className="text-[13px] text-fg3">Not priced yet. Shipments are priced automatically when confirmed if a matching rate card exists.</p> : <>
          <p className="mb-2 text-xs text-fg3">Actual {(live.actual_weight_g / 1000).toFixed(2)} kg · volumetric {(live.volumetric_weight_g / 1000).toFixed(2)} kg · chargeable {(live.chargeable_weight_g / 1000).toFixed(2)} kg</p>
          <KeyValue items={[...live.lines.map((l) => [l.label, money(l.amount_minor, live.currency)] as [string, string]), ['Subtotal', money(live.subtotal_minor, live.currency)],
            ...live.tax_breakdown.map((t) => [`${t.name} ${t.rate_bps / 100}%`, money(t.tax_minor, live.currency)] as [string, string]), ['Total', money(live.total_minor, live.currency)]]} />
          {live.invoice_id && <a className="mt-2 inline-block text-xs text-accent hover:underline" href={`#/invoices/${live.invoice_id}`}>Open invoice</a>}</>}
      </Card>}
      {status === 'delivered' && <Card title="Proof of delivery">
        {proof.error ? <p className="text-[13px] text-fg3">{proof.error}</p> : !proof.data ? <p className="text-[13px] text-fg3">Loading…</p> : <>
          <KeyValue items={[['Received by', `${proof.data.recipient_name}${proof.data.recipient_relationship ? ` (${proof.data.recipient_relationship})` : ''}`], ['Delivered', fmtDateTime(proof.data.delivered_at)],
            ['Recorded', fmtDateTime(proof.data.recorded_at)], ['Location', proof.data.latitude !== null ? `${proof.data.latitude}, ${proof.data.longitude}` : 'Not captured'], ['Notes', proof.data.notes ?? '-']]} />
          {proof.data.photo_object_id && (photo ? <img className="mt-3 max-h-64 rounded border border-line" src={photo} alt="Proof of delivery photo" /> : <div className="mt-3"><Button icon="file" onClick={() => void showPhoto(proof.data!.photo_object_id!)}>Show photo</Button></div>)}</>}
      </Card>}
    </div>
  );
}
