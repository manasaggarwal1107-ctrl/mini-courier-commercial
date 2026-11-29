// Dispatch (delivery run) list, creation, and detail with resources, assignments and lifecycle.
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Meter, Modal, Notice, PageHeader, Spinner } from '../components/ui';
import { AvailabilityBadge, DispatchStatusBadge, ErrorState, KeyValue, Pagination, SelectInput, ShipmentStatusBadge, TextInput,
  fmtDateTime, isoToLocal, label, localToIso, navigate } from '../components/ops';
import type { Courier, Dispatch, DispatchSummary, Page, ShipmentSummary, Vehicle } from '../opsTypes';
import { useToast } from '../toast';
import { DispatchRouteSection } from './RoutePlanning';

const LIMIT = 25;
const DISPATCHABLE = 'created,awaiting_pickup,picked_up,at_facility,in_transit,delivery_failed';
const ACTION_LABEL: Record<string, string> = {
  planned: 'Mark planned', draft: 'Back to draft', assigned: 'Reserve courier & vehicle', ready: 'Mark ready to depart',
  in_progress: 'Depart', completed: 'Complete run', cancelled: 'Cancel dispatch',
};

export function DispatchesPage() {
  const { can } = useAuth();
  const [status, setStatus] = useState('');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Page<DispatchSummary> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const load = useCallback(async () => {
    try { setData(await api.get<Page<DispatchSummary>>(orgPath(`/dispatches${qs({ status, limit: LIMIT, offset })}`))); setError(null); }
    catch (e) { setError(errorMessage(e)); }
  }, [status, offset]);
  useEffect(() => { void load(); }, [load]);
  return (
    <>
      <PageHeader title="Dispatch" subtitle="Delivery runs: reserve a courier and vehicle, load shipments and track the run to completion."
        actions={can('dispatch.manage') && <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>New dispatch</Button>} />
      <Card pad={false}>
        <div className="grid grid-cols-1 gap-3 border-b border-line p-4 sm:grid-cols-3">
          <SelectInput label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}
            options={[{ value: '', label: 'All' }, ...['draft', 'planned', 'assigned', 'ready', 'in_progress', 'completed', 'cancelled'].map((s) => ({ value: s, label: label(s) }))]} />
        </div>
        {error ? <div className="p-4"><ErrorState message={error} onRetry={load} /></div> : !data ? <Spinner label="Loading dispatches" />
          : data.items.length === 0 ? <Empty icon="route" title="No dispatches">{can('dispatch.manage') ? 'Create a dispatch to plan a delivery run.' : 'Dispatches will appear here.'}</Empty> : (
            <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
              <thead><tr><th>Reference</th><th>Status</th><th>Planned departure</th><th>Courier</th><th>Vehicle</th><th className="num">Shipments</th></tr></thead>
              <tbody>{data.items.map((d) => (
                <tr key={d.id} className="cursor-pointer" onClick={() => navigate(`dispatches/${d.id}`)}>
                  <td><a className="font-mono text-accent hover:underline" href={`#/dispatches/${d.id}`} onClick={(e) => e.stopPropagation()}>{d.reference}</a></td>
                  <td><DispatchStatusBadge status={d.status} /></td>
                  <td>{fmtDateTime(d.planned_departure_at)}</td>
                  <td>{d.courier?.full_name ?? <span className="text-fg3">Unassigned</span>}</td>
                  <td>{d.vehicle?.registration_number ?? <span className="text-fg3">Unassigned</span>}</td>
                  <td className="num">{d.shipment_count}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        {data && <Pagination total={data.pagination.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      </Card>
      {creating && <DispatchFormModal onClose={() => setCreating(false)} onSaved={(d) => { setCreating(false); navigate(`dispatches/${d.id}`); }} />}
    </>
  );
}

function useResources() {
  const [couriers, setCouriers] = useState<Courier[]>([]);
  const [vehicles, setVehicles] = useState<Vehicle[]>([]);
  useEffect(() => {
    api.get<Page<Courier>>(orgPath('/couriers?employment_status=active&limit=200')).then((r) => setCouriers(r.items)).catch(() => setCouriers([]));
    api.get<Page<Vehicle>>(orgPath('/vehicles?status=active&limit=200')).then((r) => setVehicles(r.items)).catch(() => setVehicles([]));
  }, []);
  return { couriers, vehicles };
}

function DispatchFormModal({ dispatch, onClose, onSaved }: { dispatch?: Dispatch; onClose: () => void; onSaved: (d: Dispatch) => void }) {
  const toast = useToast();
  const { couriers, vehicles } = useResources();
  const [form, setForm] = useState({ planned_departure_at: isoToLocal(dispatch?.planned_departure_at), courier_id: dispatch?.courier?.id ?? '',
    vehicle_id: dispatch?.vehicle?.id ?? '', notes: dispatch?.notes ?? '' });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <Modal title={dispatch ? `Edit ${dispatch.reference}` : 'New dispatch'} onClose={onClose}>
      <form className="space-y-3" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body = { planned_departure_at: localToIso(form.planned_departure_at), courier_id: form.courier_id || null,
          vehicle_id: form.vehicle_id || null, notes: form.notes || null };
        try {
          const d = dispatch ? await api.patch<Dispatch>(orgPath(`/dispatches/${dispatch.id}`), { ...body, version: dispatch.version })
            : await api.post<Dispatch>(orgPath('/dispatches'), body);
          toast(dispatch ? 'Dispatch updated' : `Dispatch ${d.reference} created`, 'good'); onSaved(d);
        } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <Notice tone="bad">{error}</Notice>}
        <TextInput label="Planned departure" type="datetime-local" value={form.planned_departure_at} onChange={set('planned_departure_at')}
          hint={dispatch ? undefined : 'With a departure time the dispatch starts as planned; otherwise as a draft.'} />
        <SelectInput label="Courier" value={form.courier_id} onChange={set('courier_id')}
          options={[{ value: '', label: 'Not yet assigned' }, ...couriers.map((c) => ({ value: c.id, label: `${c.full_name} (${label(c.availability).toLowerCase()})` }))]} />
        <SelectInput label="Vehicle" value={form.vehicle_id} onChange={set('vehicle_id')}
          options={[{ value: '', label: 'Not yet assigned' }, ...vehicles.map((v) => ({ value: v.id, label: `${v.registration_number} · ${label(v.vehicle_type)} · ${v.capacity_value} ${v.capacity_unit} (${label(v.availability).toLowerCase()})` }))]} />
        <TextInput label="Notes" value={form.notes} onChange={set('notes')} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

export function DispatchDetailPage({ id }: { id: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const [d, setD] = useState<Dispatch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  const load = useCallback(async () => {
    try { setD(await api.get<Dispatch>(orgPath(`/dispatches/${id}`))); setError(null); } catch (e) { setError(errorMessage(e)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  if (error) return <><a href="#/dispatches" className="mb-4 inline-block text-[13px] text-fg2 hover:underline">← Dispatch</a><ErrorState message={error} onRetry={load} /></>;
  if (!d) return <Spinner label="Loading dispatch" />;
  const manage = can('dispatch.manage');

  const move = async (status: string) => {
    if (status === 'cancelled' && !window.confirm('Cancel this dispatch? Assigned shipments will be released.')) return;
    setBusy(status);
    try { setD(await api.post<Dispatch>(orgPath(`/dispatches/${id}/transitions`), { status })); toast(`Dispatch ${label(status).toLowerCase()}`, 'good'); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(null); }
  };
  const remove = async (shipmentId: string) => {
    try { setD(await api.del<Dispatch>(orgPath(`/dispatches/${id}/assignments/${shipmentId}`), { reason: 'Removed by dispatcher' })); toast('Shipment removed from dispatch', 'good'); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const active = d.assignments.filter((a) => a.status === 'active');
  const history = d.assignments.filter((a) => a.status !== 'active');
  const cap = d.capacity;

  return (
    <>
      <a href="#/dispatches" className="mb-3 inline-block text-[13px] text-fg2 hover:underline">← Dispatch</a>
      <PageHeader title={d.reference} subtitle={<span className="flex items-center gap-2"><DispatchStatusBadge status={d.status} />Planned {fmtDateTime(d.planned_departure_at)}</span>}
        actions={manage && d.editable && <Button icon="edit" onClick={() => setEditing(true)}>Edit</Button>} />
      {manage && d.allowed_transitions.length > 0 && (
        <Card title="Next steps" className="mb-4">
          <div className="flex flex-wrap gap-2">
            {d.allowed_transitions.map((t) => <Button key={t} variant={t === 'cancelled' ? 'danger' : t === 'in_progress' || t === 'completed' ? 'primary' : 'secondary'}
              busy={busy === t} onClick={() => void move(t)}>{ACTION_LABEL[t] ?? label(t)}</Button>)}
          </div>
          {d.status === 'planned' && (!d.courier || !d.vehicle) && <p className="mt-2 text-xs text-fg3">Choose a courier and vehicle (Edit) before reserving them.</p>}
        </Card>
      )}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <Card title="Shipments on this run" subtitle={`${active.length} active assignment(s)`} pad={false}
            actions={manage && d.editable && <Button icon="plus" onClick={() => setAdding(true)}>Add shipments</Button>}>
            {active.length === 0 ? <Empty icon="package" title="No shipments assigned">{manage && d.editable ? 'Add shipments that are ready to move.' : undefined}</Empty> : (
              <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
                <thead><tr><th>#</th><th>Tracking number</th><th>Status</th><th>Recipient</th><th className="num">Weight (kg)</th>{manage && d.editable && <th />}</tr></thead>
                <tbody>{active.map((a) => (
                  <tr key={a.id}>
                    <td>{a.sequence}</td>
                    <td><a className="font-mono text-accent hover:underline" href={`#/shipments/${a.shipment.id}`}>{a.shipment.tracking_number}</a></td>
                    <td><ShipmentStatusBadge status={a.shipment.status} /></td>
                    <td>{a.shipment.recipient.contact_name}, {a.shipment.recipient.city}</td>
                    <td className="num">{a.shipment.total_weight_kg}</td>
                    {manage && d.editable && <td className="text-right"><Button variant="ghost" icon="x" aria-label={`Remove ${a.shipment.tracking_number}`} onClick={() => void remove(a.shipment.id)} /></td>}
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </Card>
          {history.length > 0 && (
            <Card title="Assignment history" pad={false}>
              <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
                <thead><tr><th>Tracking number</th><th>Outcome</th><th>When</th><th>Reason</th></tr></thead>
                <tbody>{history.map((a) => (
                  <tr key={a.id}><td className="font-mono">{a.shipment.tracking_number}</td><td><Badge tone={a.status === 'completed' ? 'good' : 'neutral'}>{label(a.status)}</Badge></td>
                    <td>{fmtDateTime(a.removed_at ?? a.assigned_at)}</td><td>{a.removal_reason ?? '-'}</td></tr>
                ))}</tbody>
              </table></div>
            </Card>
          )}
        </div>
        <div className="space-y-4">
          <Card title="Resources">
            <KeyValue items={[
              ['Courier', d.courier ? <span className="flex items-center gap-2">{d.courier.full_name}<AvailabilityBadge value={d.courier.availability} /></span> : 'Not assigned'],
              ['Vehicle', d.vehicle ? <span className="flex items-center gap-2">{d.vehicle.registration_number}<AvailabilityBadge value={d.vehicle.availability} /></span> : 'Not assigned'],
              ['Departed', fmtDateTime(d.actual_departure_at)], ['Completed', fmtDateTime(d.completed_at)],
              ['Notes', d.notes ?? '-'],
            ]} />
          </Card>
          <Card title="Load" subtitle="Computed from parcels on active assignments.">
            <KeyValue items={[['Parcels', d.load.parcels], ['Weight', `${d.load.weight_kg} kg`], ['Volume', `${d.load.volume_m3} m³`]]} />
            {cap.capacity != null && cap.used != null && (
              <div className="mt-4">
                <div className="mb-1 flex justify-between text-xs text-fg3"><span>Vehicle capacity ({cap.unit})</span><span>{cap.used} / {cap.capacity}</span></div>
                <Meter percent={cap.utilisation_pct ?? 0} tone={(cap.utilisation_pct ?? 0) > 90 ? 'warn' : 'accent'} />
              </div>
            )}
            {cap.unit === 'm3' && d.load.parcels_without_dimensions > 0 && <div className="mt-3"><Notice tone="warn">{d.load.parcels_without_dimensions} parcel(s) have no dimensions, so volume capacity cannot be fully verified.</Notice></div>}
          </Card>
        </div>
      </div>
      <DispatchRouteSection key={`${d.id}-${d.version}`} dispatchId={d.id} editable={d.editable} />
      {editing && <DispatchFormModal dispatch={d} onClose={() => setEditing(false)} onSaved={(nd) => { setEditing(false); setD(nd); }} />}
      {adding && <AddShipmentsModal dispatchId={d.id} onClose={() => setAdding(false)} onSaved={(nd) => { setAdding(false); setD(nd); }} />}
    </>
  );
}

function AddShipmentsModal({ dispatchId, onClose, onSaved }: { dispatchId: string; onClose: () => void; onSaved: (d: Dispatch) => void }) {
  const toast = useToast();
  const [q, setQ] = useState('');
  const [items, setItems] = useState<ShipmentSummary[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const t = window.setTimeout(() => {
      api.get<Page<ShipmentSummary>>(orgPath(`/shipments${qs({ status: DISPATCHABLE, unassigned: 'true', q, limit: 100 })}`))
        .then((r) => setItems(r.items)).catch((e) => setError(errorMessage(e)));
    }, 250);
    return () => window.clearTimeout(t);
  }, [q]);
  const toggle = (id: string) => { const next = new Set(selected); if (next.has(id)) next.delete(id); else next.add(id); setSelected(next); };
  return (
    <Modal title="Add shipments" onClose={onClose} width="max-w-2xl">
      {error && <div className="mb-3"><Notice tone="bad">{error}</Notice></div>}
      <TextInput label="Search unassigned, dispatchable shipments" value={q} onChange={(e) => setQ(e.target.value)} />
      <div className="mt-3 max-h-[50vh] overflow-y-auto rounded-lg border border-line">
        {!items ? <Spinner /> : items.length === 0 ? <Empty icon="package" title="No eligible shipments">Only submitted, undelivered shipments that are not on another active dispatch can be added.</Empty> : (
          <table className="tbl"><tbody>{items.map((s) => (
            <tr key={s.id} className="cursor-pointer" onClick={() => toggle(s.id)}>
              <td className="w-8"><input type="checkbox" aria-label={`Select ${s.tracking_number}`} checked={selected.has(s.id)} onChange={() => toggle(s.id)} onClick={(e) => e.stopPropagation()} /></td>
              <td className="font-mono">{s.tracking_number}</td><td><ShipmentStatusBadge status={s.status} /></td>
              <td>{s.recipient.contact_name}, {s.recipient.city}</td><td className="num">{s.total_weight_kg} kg</td>
            </tr>
          ))}</tbody></table>
        )}
      </div>
      <div className="mt-4 flex items-center justify-end gap-2">
        <span className="mr-auto text-xs text-fg3">{selected.size} selected</span>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" busy={busy} disabled={!selected.size} onClick={async () => {
          setBusy(true); setError(null);
          try { const d = await api.post<Dispatch>(orgPath(`/dispatches/${dispatchId}/assignments`), { shipment_ids: [...selected] }); toast(`${selected.size} shipment(s) added`, 'good'); onSaved(d); }
          catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
        }}>Add to dispatch</Button>
      </div>
    </Modal>
  );
}
