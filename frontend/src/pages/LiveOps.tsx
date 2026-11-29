// Live dispatch/delivery board (polls the server) and the courier's own run workflow.
import { useEffect, useMemo, useState } from 'react';
import { ApiError, api, errorMessage, getCurrentOrganization, newKey, orgPath } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, ConnectionBanner, Empty, Kpi, Meter, Modal, Notice, PageHeader, useOnline } from '../components/ui';
import { OfflineQueue, localStorageQueue, type QueueState, type QueuedAction } from '../offline/queue';
import { DispatchStatusBadge, SelectInput, TextInput, fmtDateTime, label, navigate } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

interface Board {
  generated_at: string; poll_interval_s: number;
  counters: Record<'active_dispatches' | 'in_progress_dispatches' | 'couriers_on_duty' | 'vehicles_in_use' | 'vehicles_assigned' | 'stops_pending'
    | 'stops_delayed' | 'deliveries_completed_today' | 'failed_attempts_today' | 'late_shipments' | 'open_exceptions', number>;
  dispatches: { id: string; reference: string; status: string; courier: { full_name: string; availability: string } | null; vehicle: { registration_number: string } | null;
    stops_total: number; stops_completed: number; stops_failed: number; stops_pending: number; stops_delayed: number; has_route: boolean;
    next_stop: { sequence: number; stop_type: string; planned_arrival_at: string } | null; last_event_at: string | null; planned_departure_at: string | null }[];
  exceptions: { id: string; exception_type: string; severity: string; description: string; created_at: string; tracking_number: string | null; dispatch_reference: string | null; shipment_id: string | null }[];
}

export function LiveOpsPage() {
  const { can } = useAuth();
  const toast = useToast();
  const board = useResource<Board>(orgPath('/operations/live'), 20_000);
  const resolve = async (id: string) => {
    const note = window.prompt('Resolution note');
    if (!note) return;
    try { await api.post(orgPath(`/operations/exceptions/${id}/resolve`), { note }); toast('Exception resolved', 'good'); await board.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <>
      <PageHeader title="Live operations" subtitle={board.data ? `Updated ${fmtDateTime(board.data.generated_at)} · refreshes every ${board.data.poll_interval_s} s` : 'Live dispatch and delivery status'}
        actions={<Button icon="refresh" busy={board.loading} onClick={() => void board.reload()}>Refresh</Button>} />
      <Loadable state={board} label="Loading live board">{(b) => (
        <>
          <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
            <Kpi label="Active dispatches" value={b.counters.active_dispatches} sub={`${b.counters.in_progress_dispatches} on the road`} icon="route" />
            <Kpi label="Couriers on duty" value={b.counters.couriers_on_duty} icon="users" />
            <Kpi label="Vehicles assigned" value={b.counters.vehicles_assigned} sub={`${b.counters.vehicles_in_use} in use`} icon="truck" />
            <Kpi label="Stops pending" value={b.counters.stops_pending} sub={`${b.counters.stops_delayed} delayed >15 min`} icon="pin" tone={b.counters.stops_delayed ? 'warn' : 'info'} />
            <Kpi label="Delivered today" value={b.counters.deliveries_completed_today} sub={`${b.counters.failed_attempts_today} failed attempts`} icon="check" tone="good" />
            <Kpi label="Exceptions" value={b.counters.open_exceptions} sub={`${b.counters.late_shipments} shipments past ETA`} icon="alert" tone={b.counters.open_exceptions ? 'bad' : 'good'} />
          </div>
          <div className="grid gap-4 xl:grid-cols-3">
            <Card title="Dispatches" className="xl:col-span-2" pad={false}>
              {b.dispatches.length === 0 ? <Empty icon="route" title="No active dispatches">Assigned, ready and in-progress runs appear here.</Empty> : (
                <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Dispatch</th><th>Status</th><th>Courier</th><th>Progress</th><th>Next stop</th><th>Last event</th></tr></thead>
                  <tbody>{b.dispatches.map((d) => {
                    const done = d.stops_completed + d.stops_failed;
                    return (<tr key={d.id} className="cursor-pointer" onClick={() => navigate(`dispatches/${d.id}`)}>
                      <td className="font-mono">{d.reference}<div className="font-sans text-xs text-fg3">{d.vehicle?.registration_number}</div></td>
                      <td><DispatchStatusBadge status={d.status} />{d.stops_delayed > 0 && <Badge tone="warn">{d.stops_delayed} delayed</Badge>}</td>
                      <td>{d.courier?.full_name ?? '-'}</td>
                      <td className="w-40">{d.has_route ? <><div className="mb-1 text-xs tabular-nums">{done}/{d.stops_total} stops{d.stops_failed ? ` · ${d.stops_failed} failed` : ''}</div><Meter percent={d.stops_total ? (done / d.stops_total) * 100 : 0} /></> : <span className="text-xs text-fg3">No accepted route</span>}</td>
                      <td className="text-xs">{d.next_stop ? `#${d.next_stop.sequence} ${d.next_stop.stop_type} · ${fmtDateTime(d.next_stop.planned_arrival_at)}` : '-'}</td>
                      <td className="text-xs">{fmtDateTime(d.last_event_at)}</td></tr>);
                  })}</tbody></table></div>)}
            </Card>
            <Card title="Open exceptions" pad={false}>
              {b.exceptions.length === 0 ? <Empty icon="check" title="No open exceptions" /> : (
                <ul className="divide-y divide-line">{b.exceptions.map((e) => (
                  <li key={e.id} className="p-3 text-sm">
                    <div className="flex items-center justify-between gap-2"><Badge tone={e.severity === 'high' ? 'bad' : 'warn'}>{label(e.exception_type)}</Badge><span className="text-xs text-fg3">{fmtDateTime(e.created_at)}</span></div>
                    <p className="mt-1">{e.description}</p>
                    <div className="mt-1 flex items-center justify-between text-xs text-fg3"><span>{e.dispatch_reference ?? ''} {e.tracking_number && <a className="font-mono text-accent" href={`#/shipments/${e.shipment_id}`}>{e.tracking_number}</a>}</span>
                      {can('dispatch.manage') && <Button variant="ghost" onClick={() => void resolve(e.id)}>Resolve</Button>}</div>
                  </li>))}</ul>)}
            </Card>
          </div>
        </>)}
      </Loadable>
    </>
  );
}

// ---------------------------------------------------------------- courier app
interface CourierStop {
  id: string; sequence: number; stop_type: 'pickup' | 'delivery'; status: string; planned_arrival_at: string; actual_arrival_at: string | null; actual_departure_at: string | null; failure_reason: string | null;
  shipment: { id: string; tracking_number: string; status: string; priority: string; parcel_count: number; total_weight_kg: number; delivery_instructions: string | null };
  contact: { name: string; phone: string | null; company: string | null };
  address: { line1: string; line2: string | null; city: string; postal_code: string | null; latitude: number | null; longitude: number | null };
}
interface CourierRun { id: string; reference: string; status: string; planned_departure_at: string | null; has_route: boolean; vehicle: { registration_number: string } | null; progress: { total: number; resolved: number }; stops: CourierStop[] }

// Location is attached to courier events ONLY after the courier opts in on this device
// (explicit purpose: proof of where a stop was completed). No background or continuous tracking.
const LOCATION_PREF = 'mc-courier-share-location';
export function locationOptIn(): boolean { try { return localStorage.getItem(LOCATION_PREF) === 'yes'; } catch { return false; } }

function devicePosition(): Promise<{ latitude?: string; longitude?: string }> {
  return new Promise((resolve) => {
    if (!locationOptIn() || !navigator.geolocation) { resolve({}); return; }
    navigator.geolocation.getCurrentPosition((p) => resolve({ latitude: p.coords.latitude.toFixed(6), longitude: p.coords.longitude.toFixed(6) }),
      () => resolve({}), { timeout: 4000, maximumAge: 60_000 });
  });
}

function LocationPreference() {
  const [on, setOn] = useState(locationOptIn());
  return (
    <label className="flex items-start gap-2 text-sm text-fg2">
      <input type="checkbox" className="mt-1" checked={on} onChange={(e) => {
        const next = e.target.checked;
        try { localStorage.setItem(LOCATION_PREF, next ? 'yes' : 'no'); } catch { /* storage unavailable */ }
        setOn(next);
        if (next && navigator.geolocation) navigator.geolocation.getCurrentPosition(() => undefined, () => undefined, { timeout: 4000 });
      }} />
      <span>Attach my location when I record a stop (used as delivery evidence only; never tracked in the background).</span>
    </label>
  );
}

function useCourierQueue(): [OfflineQueue, QueueState] {
  const { me } = useAuth();
  const queue = useMemo(() => new OfflineQueue(localStorageQueue(`${me?.user.id ?? 'anon'}:${getCurrentOrganization() ?? 'none'}`), {
    uploadPhoto: async (photo) => (await api.postOnce<{ object_id: string }>(orgPath('/courier/proof-files'),
      { purpose: 'photo', content_type: photo.contentType, data_base64: photo.dataBase64 }, photo.uploadKey)).object_id,
    sync: (dispatchId, actions) => api.post(orgPath(`/courier/dispatches/${dispatchId}/sync`), { actions }),
  }), [me?.user.id]);
  const [state, setState] = useState<QueueState>(queue.state());
  useEffect(() => queue.subscribe(setState), [queue]);
  return [queue, state];
}

export function CourierRunsPage({ id }: { id?: string }) {
  const list = useResource<{ items: { id: string; reference: string; status: string; planned_departure_at: string | null; has_route: boolean; progress: { total: number; resolved: number } }[] }>(id ? null : orgPath('/courier/dispatches'));
  if (id) return <CourierRunPage id={id} />;
  return (
    <>
      <PageHeader title="My runs" subtitle="Only dispatches assigned to you are shown." />
      <ConnectionBanner />
      <div className="card mb-4 p-3"><LocationPreference /></div>
      <Loadable state={list} label="Loading your runs">{(d) => d.items.length === 0 ? <Empty icon="truck" title="No runs assigned">When a dispatcher assigns you a run it appears here.</Empty> : (
        <div className="grid gap-3 sm:grid-cols-2">{d.items.map((r) => (
          <a key={r.id} href={`#/my-runs/${r.id}`} className="card block p-4 hover:border-accent">
            <div className="flex items-center justify-between"><span className="font-mono text-lg">{r.reference}</span><DispatchStatusBadge status={r.status} /></div>
            <div className="mt-2 text-sm text-fg3">Departs {fmtDateTime(r.planned_departure_at)} · {r.has_route ? `${r.progress.resolved}/${r.progress.total} stops` : 'waiting for route'}</div>
          </a>))}</div>)}
      </Loadable>
    </>
  );
}

function CourierRunPage({ id }: { id: string }) {
  const toast = useToast();
  const run = useResource<CourierRun>(orgPath(`/courier/dispatches/${id}`));
  const [busy, setBusy] = useState<string | null>(null);
  const [deliverStop, setDeliverStop] = useState<CourierStop | null>(null);
  const [failStop, setFailStop] = useState<CourierStop | null>(null);
  const online = useOnline();
  const [queue, queueState] = useCourierQueue();
  const queued = queueState.pending.filter((a) => a.dispatchId === id);
  const conflicts = queueState.conflicts.filter((c) => c.item.dispatchId === id);
  const flush = async (force = false) => {
    const r = await queue.flush(id, { force });
    if (r.dispatch) run.setData(r.dispatch as CourierRun);
    if (r.applied || r.duplicates) toast(`Synchronised ${r.applied + r.duplicates} queued update(s)`, 'good');
    if (r.rejected) toast(`${r.rejected} queued update(s) need your attention - see below`, 'bad');
  };
  // This page only renders for a signed-in user, and the queue belongs to that user: if it was
  // paused by an expired session, the person has just signed in again - resume uploading.
  useEffect(() => { if (queue.state().authRequired) queue.resumeAfterSignIn(); }, [queue]);
  useEffect(() => {
    if (!online || queued.length === 0) return undefined;
    void flush();
    const timer = window.setInterval(() => { void flush(); }, 15_000);     // flush() itself honours the backoff
    return () => window.clearInterval(timer);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [online, queued.length]);
  // Retry exactly when a backoff window ends (instead of waiting for the next periodic tick).
  useEffect(() => {
    if (!online || queued.length === 0 || !queueState.retryAt) return undefined;
    const wait = Math.max(0, new Date(queueState.retryAt).getTime() - Date.now()) + 50;
    const t = window.setTimeout(() => { void flush(); }, wait);
    return () => window.clearTimeout(t);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [online, queued.length, queueState.retryAt]);
  const enqueue = (action: string, payload: Record<string, unknown>, photo?: QueuedAction['photo'],
                   original?: { key: string; occurredAt: string }) => {
    const { stop_id, ...rest } = payload as { stop_id?: string } & Record<string, unknown>;
    queue.enqueue({ dispatchId: id, action, stopId: stop_id, payload: rest, photo, ...(original ?? {}) });
    toast(`${label(action)} saved on this device - it will sync when you are back online`, 'info');
  };
  const act = async (action: string, extra: Record<string, unknown> = {}, tag = action, photo?: QueuedAction['photo']) => {
    setBusy(tag);
    // The logical operation is fixed BEFORE the first attempt: key, device time and location.
    const key = newKey();
    const occurredAt = new Date().toISOString();
    try {
      const pos = await devicePosition();
      const payload = { ...pos, ...extra };
      if (!navigator.onLine || queued.length > 0 || queueState.authRequired) {   // never overtake queued actions
        enqueue(action, payload, photo, { key, occurredAt });
        return true;
      }
      try {
        const res = await api.postOnce<{ dispatch: CourierRun; late?: boolean }>(orgPath(`/courier/dispatches/${id}/actions`),
          { action, occurred_at: occurredAt, device_sent_at: new Date().toISOString(), ...payload }, key);
        run.setData(res.dispatch);
        toast(`${label(action)} recorded`, 'good');
        return true;
      } catch (e) {
        // Connection dropped (the server may or may not have applied it) or transient server trouble:
        // queue the SAME operation (same key and device time). If it was applied, the sync answers "duplicate".
        if (e instanceof ApiError && (e.status === 0 || e.status === 408 || e.status === 429 || e.status >= 500)) {
          enqueue(action, payload, photo, { key, occurredAt });
          return true;
        }
        throw e;
      }
    } catch (e) { toast(errorMessage(e), 'bad'); return false; } finally { setBusy(null); }
  };
  const isQueued = (stopId: string) => queued.some((a) => a.stopId === stopId);
  return (
    <Loadable state={run} label="Loading run">{(r) => {
      const open = r.stops.filter((s) => s.status === 'pending' || s.status === 'arrived');
      return (
        <>
          <PageHeader title={`Run ${r.reference}`} subtitle={<span className="flex items-center gap-2"><DispatchStatusBadge status={r.status} />{r.vehicle?.registration_number} · {r.progress.resolved}/{r.progress.total} stops</span>}
            actions={<Button icon="prev" onClick={() => navigate('my-runs')}>My runs</Button>} />
          <ConnectionBanner pending={queued.length} />
          {queueState.authRequired && queued.length > 0 && <div className="mb-3"><Notice tone="warn" title="Sign in again to upload saved updates">
            Your session expired. {queued.length} update(s) are kept safely on this device and will upload after you sign in again.</Notice></div>}
          {queued.length > 0 && online && !queueState.authRequired && <div className="mb-3"><Button icon="refresh" onClick={() => void flush(true)}>Sync {queued.length} queued update(s) now</Button></div>}
          {conflicts.length > 0 && <section aria-label="Updates that need attention" className="mb-3 space-y-2">{conflicts.map((c) => (
            <Notice key={c.item.key} tone="bad" title={`Not applied: ${label(c.item.action)}`}>
              {c.message}
              <span className="ml-2 inline-flex gap-3">
                <button className="text-accent underline" onClick={() => { queue.retryConflict(c.item.key); void flush(true); }}>Retry</button>
                <button className="text-accent underline" onClick={() => queue.dismissConflict(c.item.key)}>Dismiss</button>
              </span>
            </Notice>))}</section>}
          {!r.has_route && <Notice tone="info" title="Waiting for a route">The dispatcher has not accepted a route for this run yet.</Notice>}
          {r.has_route && (r.status === 'assigned' || r.status === 'ready') && <div className="mb-4"><Button variant="primary" icon="play" busy={busy === 'start_run'} onClick={() => void act('start_run')}>Start run</Button></div>}
          {r.status === 'in_progress' && open.length === 0 && <div className="mb-4"><Button variant="primary" icon="check" busy={busy === 'return_to_depot'} onClick={() => void act('return_to_depot')}>Return to depot & finish run</Button></div>}
          <div className="space-y-3">{r.stops.map((s) => {
            const live = r.status === 'in_progress' && (s.status === 'pending' || s.status === 'arrived') && !isQueued(s.id);
            return (
              <article key={s.id} className={`card p-4 ${live && open[0]?.id === s.id ? 'border-accent' : ''}`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2"><span className="grid h-7 w-7 place-items-center rounded-full bg-ink-800 text-sm font-semibold">{s.sequence}</span>
                    <Badge tone={s.stop_type === 'pickup' ? 'info' : 'neutral'}>{label(s.stop_type)}</Badge><span className="font-mono">{s.shipment.tracking_number}</span>
                    {s.shipment.priority === 'urgent' && <Badge tone="bad">urgent</Badge>}</div>
                  {isQueued(s.id) ? <Badge tone="warn">waiting to sync</Badge>
                    : <Badge tone={s.status === 'completed' ? 'good' : s.status === 'failed' ? 'bad' : s.status === 'arrived' ? 'info' : 'neutral'}>{label(s.status)}</Badge>}
                </div>
                <div className="mt-2 text-sm"><b>{s.contact.name}</b>{s.contact.company ? ` · ${s.contact.company}` : ''}{s.contact.phone && <> · <a className="text-accent" href={`tel:${s.contact.phone}`}>{s.contact.phone}</a></>}</div>
                <div className="text-sm text-fg2">{s.address.line1}{s.address.line2 ? `, ${s.address.line2}` : ''}, {s.address.city} {s.address.postal_code ?? ''}
                  {s.address.latitude !== null && <a className="ml-2 text-xs text-accent" target="_blank" rel="noreferrer" href={`https://www.openstreetmap.org/?mlat=${s.address.latitude}&mlon=${s.address.longitude}#map=17/${s.address.latitude}/${s.address.longitude}`}>Open map</a>}</div>
                <div className="mt-1 text-xs text-fg3">Planned {fmtDateTime(s.planned_arrival_at)} · {s.shipment.parcel_count} parcel(s), {s.shipment.total_weight_kg} kg{s.actual_arrival_at ? ` · arrived ${fmtDateTime(s.actual_arrival_at)}` : ''}</div>
                {s.shipment.delivery_instructions && <p className="mt-1 text-sm"><Badge tone="info">Instructions</Badge> {s.shipment.delivery_instructions}</p>}
                {s.failure_reason && <p className="mt-1 text-sm text-bad">{s.failure_reason}</p>}
                {live && <div className="mt-3 flex flex-wrap gap-2">
                  {s.status === 'pending' && <Button busy={busy === `arrive-${s.id}`} onClick={() => void act('arrive', { stop_id: s.id }, `arrive-${s.id}`)}>Arrived</Button>}
                  {s.stop_type === 'pickup' ? <>
                    <Button variant="primary" busy={busy === `pickup-${s.id}`} onClick={() => void act('pickup', { stop_id: s.id }, `pickup-${s.id}`)}>Picked up</Button>
                    <Button variant="ghost" onClick={() => { const notes = window.prompt('Why is this pickup skipped?'); if (notes) void act('skip_stop', { stop_id: s.id, notes }); }}>Skip</Button>
                  </> : <>
                    <Button variant="primary" onClick={() => setDeliverStop(s)}>Delivered…</Button>
                    <Button variant="danger" onClick={() => setFailStop(s)}>Failed attempt…</Button>
                  </>}
                  <Button variant="ghost" onClick={() => { const notes = window.prompt('Describe the problem'); if (notes) void act('report_exception', { stop_id: s.id, exception_type: 'other', notes }); }}>Report issue</Button>
                </div>}
              </article>);
          })}</div>
          {deliverStop && <DeliverModal stop={deliverStop} onClose={() => setDeliverStop(null)} onSubmit={async (proof, photo) => { if (await act('deliver', { stop_id: deliverStop.id, proof }, 'deliver', photo)) setDeliverStop(null); }} />}
          {failStop && <FailModal onClose={() => setFailStop(null)} onSubmit={async (reason_code, notes) => { if (await act('delivery_failed', { stop_id: failStop.id, reason_code, notes })) setFailStop(null); }} />}
        </>);
    }}</Loadable>
  );
}

async function fileToBase64(file: File): Promise<string> {
  const buf = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return btoa(bin);
}

function DeliverModal({ stop, onClose, onSubmit }: { stop: CourierStop; onClose: () => void; onSubmit: (proof: Record<string, unknown>, photo?: QueuedAction['photo']) => Promise<void> }) {
  const toast = useToast();
  const [form, setForm] = useState({ recipient_name: stop.contact.name, recipient_relationship: '', notes: '', confirmed: false });
  const [photo, setPhoto] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      let photo_object_id: string | undefined;
      let queuedPhoto: QueuedAction['photo'];
      if (photo) {
        if (photo.size > 700_000) { toast('Photo must be under 700 KB', 'bad'); return; }
        if (!['image/png', 'image/jpeg'].includes(photo.type)) { toast('Photo must be PNG or JPEG', 'bad'); return; }
        const data = await fileToBase64(photo);
        if (navigator.onLine) {
          const up = await api.postOnce<{ object_id: string }>(orgPath('/courier/proof-files'), { purpose: 'photo', content_type: photo.type, data_base64: data }, newKey());
          photo_object_id = up.object_id;
        } else {
          queuedPhoto = { contentType: photo.type, dataBase64: data, uploadKey: newKey() };
        }
      }
      await onSubmit({ ...form, recipient_relationship: form.recipient_relationship || null, notes: form.notes || null, photo_object_id }, queuedPhoto);
    } catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <Modal title={`Deliver ${stop.shipment.tracking_number}`} onClose={onClose}>
      <div className="space-y-3">
        <TextInput label="Received by" value={form.recipient_name} onChange={(e) => setForm({ ...form, recipient_name: e.target.value })} />
        <TextInput label="Relationship (optional)" placeholder="Self, neighbour, reception…" value={form.recipient_relationship} onChange={(e) => setForm({ ...form, recipient_relationship: e.target.value })} />
        <TextInput label="Notes (optional)" value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
        <label className="block text-sm">Photo (optional, PNG/JPEG ≤ 700 KB)<input className="mt-1 block text-sm" type="file" accept="image/png,image/jpeg" capture="environment" onChange={(e) => setPhoto(e.target.files?.[0] ?? null)} /></label>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.confirmed} onChange={(e) => setForm({ ...form, confirmed: e.target.checked })} />The recipient confirmed receipt</label>
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} disabled={!form.confirmed || !form.recipient_name} onClick={() => void submit()}>Confirm delivery</Button></div>
      </div>
    </Modal>
  );
}

function FailModal({ onClose, onSubmit }: { onClose: () => void; onSubmit: (reason: string, notes: string) => Promise<void> }) {
  const [reason, setReason] = useState('recipient_unavailable');
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState(false);
  return (
    <Modal title="Record failed attempt" onClose={onClose}>
      <div className="space-y-3">
        <SelectInput label="Reason" value={reason} onChange={(e) => setReason(e.target.value)}
          options={['recipient_unavailable', 'address_not_found', 'refused', 'access_denied', 'damaged', 'not_attempted', 'other'].map((r) => ({ value: r, label: label(r) }))} />
        <TextInput label="Notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="danger" busy={busy} onClick={async () => { setBusy(true); await onSubmit(reason, notes); setBusy(false); }}>Record failure</Button></div>
      </div>
    </Modal>
  );
}
