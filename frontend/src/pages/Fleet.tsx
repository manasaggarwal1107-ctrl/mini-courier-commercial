// Courier and vehicle management with availability controls.
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage, fieldErrors, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Modal, Notice, PageHeader, Spinner } from '../components/ui';
import { AvailabilityBadge, ErrorState, Pagination, SelectInput, TextInput, label } from '../components/ops';
import type { Courier, Member, Page, Vehicle } from '../opsTypes';
import { useToast } from '../toast';

const LIMIT = 50;

function usePaged<T>(path: string, params: Record<string, string>) {
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Page<T> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const key = JSON.stringify(params);
  const load = useCallback(async () => {
    try { setData(await api.get<Page<T>>(orgPath(`${path}${qs({ ...JSON.parse(key), limit: LIMIT, offset })}`))); setError(null); }
    catch (e) { setError(errorMessage(e)); }
  }, [path, key, offset]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { setOffset(0); }, [key]);
  return { data, error, load, offset, setOffset };
}

// ------------------------------------------------------------------ couriers
export function CouriersPage() {
  const { can } = useAuth();
  const toast = useToast();
  const [filter, setFilter] = useState({ availability: '', q: '' });
  const { data, error, load, offset, setOffset } = usePaged<Courier>('/couriers', filter);
  const [editing, setEditing] = useState<Courier | 'new' | null>(null);
  const manage = can('couriers.manage');
  const setAvailability = async (c: Courier, availability: string) => {
    try { await api.post(orgPath(`/couriers/${c.id}/availability`), { availability }); toast(`${c.full_name} is now ${label(availability).toLowerCase()}`, 'good'); await load(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <>
      <PageHeader title="Couriers" subtitle="Delivery staff and contractors. A courier record does not require a login account."
        actions={manage && <Button variant="primary" icon="plus" onClick={() => setEditing('new')}>Add courier</Button>} />
      <Card pad={false}>
        <div className="grid grid-cols-1 gap-3 border-b border-line p-4 sm:grid-cols-3">
          <TextInput label="Search" placeholder="Name, phone or email" value={filter.q} onChange={(e) => setFilter({ ...filter, q: e.target.value })} />
          <SelectInput label="Availability" value={filter.availability} onChange={(e) => setFilter({ ...filter, availability: e.target.value })}
            options={[{ value: '', label: 'Any' }, ...['available', 'assigned', 'on_duty', 'off_duty', 'unavailable'].map((v) => ({ value: v, label: label(v) }))]} />
        </div>
        {error ? <div className="p-4"><ErrorState message={error} onRetry={load} /></div> : !data ? <Spinner label="Loading couriers" />
          : data.items.length === 0 ? <Empty icon="users" title="No couriers">{manage ? 'Add couriers to start planning dispatches.' : 'No couriers match.'}</Empty> : (
            <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
              <thead><tr><th>Name</th><th>Contact</th><th>Type</th><th>Employment</th><th>Availability</th>{manage && <th />}</tr></thead>
              <tbody>{data.items.map((c) => (
                <tr key={c.id}>
                  <td className="font-medium">{c.full_name}{c.user_id && <span className="ml-2"><Badge tone="info">has login</Badge></span>}</td>
                  <td>{[c.phone, c.email].filter(Boolean).join(' · ') || '-'}</td>
                  <td>{label(c.employment_type)}</td>
                  <td>{label(c.employment_status)}</td>
                  <td><AvailabilityBadge value={c.availability} /></td>
                  {manage && <td className="text-right">
                    {['available', 'off_duty', 'unavailable'].includes(c.availability) && c.employment_status === 'active' && (
                      <select className="input !w-auto !py-1 text-xs" aria-label={`Set availability for ${c.full_name}`} value={c.availability} onChange={(e) => void setAvailability(c, e.target.value)}>
                        {['available', 'off_duty', 'unavailable'].map((v) => <option key={v} value={v}>{label(v)}</option>)}
                      </select>)}
                    <Button variant="ghost" icon="edit" aria-label={`Edit ${c.full_name}`} onClick={() => setEditing(c)} />
                  </td>}
                </tr>
              ))}</tbody>
            </table></div>
          )}
        {data && <Pagination total={data.pagination.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      </Card>
      {editing && <CourierModal courier={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={async () => { setEditing(null); await load(); }} />}
    </>
  );
}

function CourierModal({ courier, onClose, onSaved }: { courier: Courier | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const { can } = useAuth();
  const [members, setMembers] = useState<Member[]>([]);
  const [form, setForm] = useState({ full_name: courier?.full_name ?? '', phone: courier?.phone ?? '', email: courier?.email ?? '',
    employment_type: courier?.employment_type ?? 'employee', employment_status: courier?.employment_status ?? 'active',
    user_id: courier?.user_id ?? '', notes: courier?.notes ?? '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (can('members.view')) api.get<Page<Member>>(orgPath('/members?limit=200')).then((r) => setMembers(r.items)).catch(() => setMembers([]));
  }, [can]);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <Modal title={courier ? `Edit ${courier.full_name}` : 'Add courier'} onClose={onClose}>
      <form className="grid grid-cols-1 gap-3 sm:grid-cols-2" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body = { ...form, phone: form.phone || null, email: form.email || null, notes: form.notes || null, user_id: form.user_id || null };
        try {
          if (courier) await api.patch(orgPath(`/couriers/${courier.id}`), { ...body, version: courier.version });
          else await api.post(orgPath('/couriers'), body);
          toast(courier ? 'Courier updated' : 'Courier added', 'good'); onSaved();
        } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <div className="sm:col-span-2"><Notice tone="bad">{error}</Notice></div>}
        <div className="sm:col-span-2"><TextInput label="Full name" required value={form.full_name} onChange={set('full_name')} error={errors.full_name} /></div>
        <TextInput label="Phone" type="tel" value={form.phone} onChange={set('phone')} error={errors.phone} />
        <TextInput label="Email" type="email" value={form.email} onChange={set('email')} error={errors.email} />
        <SelectInput label="Employment type" value={form.employment_type} options={['employee', 'contractor', 'partner']} onChange={set('employment_type')} />
        <SelectInput label="Employment status" value={form.employment_status} options={['active', 'inactive', 'terminated']} onChange={set('employment_status')} />
        {members.length > 0 && <div className="sm:col-span-2"><SelectInput label="Linked login (optional)" value={form.user_id} onChange={set('user_id')} error={errors.user_id}
          options={[{ value: '', label: 'No login account' }, ...members.map((m) => ({ value: m.user.id, label: `${m.user.full_name} (${m.user.email})` }))]} /></div>}
        <div className="sm:col-span-2"><TextInput label="Notes" value={form.notes} onChange={set('notes')} /></div>
        <div className="flex justify-end gap-2 sm:col-span-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ vehicles
export function VehiclesPage() {
  const { can } = useAuth();
  const toast = useToast();
  const [filter, setFilter] = useState({ availability: '', status: '', q: '' });
  const { data, error, load, offset, setOffset } = usePaged<Vehicle>('/vehicles', filter);
  const [editing, setEditing] = useState<Vehicle | 'new' | null>(null);
  const manage = can('vehicles.manage');
  const setAvailability = async (v: Vehicle, availability: string) => {
    try { await api.post(orgPath(`/vehicles/${v.id}/availability`), { availability }); toast(`${v.registration_number} is now ${availability}`, 'good'); await load(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <>
      <PageHeader title="Vehicles" subtitle="Your fleet, its capacity and operational status."
        actions={manage && <Button variant="primary" icon="plus" onClick={() => setEditing('new')}>Add vehicle</Button>} />
      <Card pad={false}>
        <div className="grid grid-cols-1 gap-3 border-b border-line p-4 sm:grid-cols-3">
          <TextInput label="Search" placeholder="Registration, make or model" value={filter.q} onChange={(e) => setFilter({ ...filter, q: e.target.value })} />
          <SelectInput label="Status" value={filter.status} onChange={(e) => setFilter({ ...filter, status: e.target.value })}
            options={[{ value: '', label: 'Any' }, ...['active', 'maintenance', 'retired'].map((v) => ({ value: v, label: label(v) }))]} />
          <SelectInput label="Availability" value={filter.availability} onChange={(e) => setFilter({ ...filter, availability: e.target.value })}
            options={[{ value: '', label: 'Any' }, ...['available', 'assigned', 'in_use', 'unavailable'].map((v) => ({ value: v, label: label(v) }))]} />
        </div>
        {error ? <div className="p-4"><ErrorState message={error} onRetry={load} /></div> : !data ? <Spinner label="Loading vehicles" />
          : data.items.length === 0 ? <Empty icon="truck" title="No vehicles">{manage ? 'Add vehicles to assign them to dispatches.' : 'No vehicles match.'}</Empty> : (
            <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
              <thead><tr><th>Registration</th><th>Type</th><th>Make / model</th><th className="num">Capacity</th><th>Status</th><th>Availability</th>{manage && <th />}</tr></thead>
              <tbody>{data.items.map((v) => (
                <tr key={v.id}>
                  <td className="font-mono font-medium">{v.registration_number}</td>
                  <td>{label(v.vehicle_type)}</td>
                  <td>{[v.make, v.model].filter(Boolean).join(' ') || '-'}</td>
                  <td className="num">{v.capacity_value} {v.capacity_unit}</td>
                  <td>{v.status === 'active' ? <Badge tone="good">Active</Badge> : <Badge tone="warn">{label(v.status)}</Badge>}</td>
                  <td><AvailabilityBadge value={v.availability} /></td>
                  {manage && <td className="text-right">
                    {v.status === 'active' && ['available', 'unavailable'].includes(v.availability) && (
                      <Button variant="ghost" onClick={() => void setAvailability(v, v.availability === 'available' ? 'unavailable' : 'available')}>
                        {v.availability === 'available' ? 'Mark unavailable' : 'Mark available'}</Button>)}
                    <Button variant="ghost" icon="edit" aria-label={`Edit ${v.registration_number}`} onClick={() => setEditing(v)} />
                  </td>}
                </tr>
              ))}</tbody>
            </table></div>
          )}
        {data && <Pagination total={data.pagination.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      </Card>
      {editing && <VehicleModal vehicle={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={async () => { setEditing(null); await load(); }} />}
    </>
  );
}

function VehicleModal({ vehicle, onClose, onSaved }: { vehicle: Vehicle | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState({ registration_number: vehicle?.registration_number ?? '', vehicle_type: vehicle?.vehicle_type ?? 'van',
    capacity_value: vehicle ? String(vehicle.capacity_value) : '', capacity_unit: vehicle?.capacity_unit ?? 'kg', make: vehicle?.make ?? '',
    model: vehicle?.model ?? '', status: vehicle?.status ?? 'active', maintenance_notes: vehicle?.maintenance_notes ?? '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <Modal title={vehicle ? `Edit ${vehicle.registration_number}` : 'Add vehicle'} onClose={onClose}>
      <form className="grid grid-cols-1 gap-3 sm:grid-cols-2" noValidate onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body = { ...form, make: form.make || null, model: form.model || null, maintenance_notes: form.maintenance_notes || null };
        try {
          if (vehicle) {
            // Send only changed fields: capacity/status are locked while the vehicle is on a dispatch.
            const original: Record<string, unknown> = { ...vehicle, capacity_value: String(vehicle.capacity_value) };
            const changed = Object.fromEntries(Object.entries(body).filter(([k, v]) => (original[k] ?? null) !== v));
            await api.patch(orgPath(`/vehicles/${vehicle.id}`), { ...changed, version: vehicle.version });
          }
          else await api.post(orgPath('/vehicles'), body);
          toast(vehicle ? 'Vehicle updated' : 'Vehicle added', 'good'); onSaved();
        } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
      }}>
        {error && <div className="sm:col-span-2"><Notice tone="bad">{error}</Notice></div>}
        <TextInput label="Registration number" required value={form.registration_number} onChange={set('registration_number')} error={errors.registration_number} />
        <SelectInput label="Vehicle type" value={form.vehicle_type} options={['bicycle', 'cargo_bike', 'motorcycle', 'car', 'van', 'truck', 'other']} onChange={set('vehicle_type')} />
        <TextInput label="Capacity" inputMode="decimal" required value={form.capacity_value} onChange={set('capacity_value')} error={errors.capacity_value} />
        <SelectInput label="Capacity unit" value={form.capacity_unit} onChange={set('capacity_unit')}
          options={[{ value: 'kg', label: 'Kilograms (kg)' }, { value: 'm3', label: 'Cubic metres (m³)' }, { value: 'parcels', label: 'Parcels' }]} />
        <TextInput label="Make" value={form.make} onChange={set('make')} />
        <TextInput label="Model" value={form.model} onChange={set('model')} />
        <SelectInput label="Status" value={form.status} options={['active', 'maintenance', 'retired']} onChange={set('status')} />
        <TextInput label="Maintenance notes" value={form.maintenance_notes} onChange={set('maintenance_notes')} />
        <div className="flex justify-end gap-2 sm:col-span-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}
