// Route optimisation workspace: create plans from dispatches, inspect routes, compare, accept/reject; depots.
import { useEffect, useState } from 'react';
import { api, errorMessage, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Kpi, Meter, Modal, Notice, PageHeader, Spinner, Tabs } from '../components/ui';
import { ErrorState, Pagination, SelectInput, TextInput, fmtDateTime, label, localToIso, navigate } from '../components/ops';
import { Loadable, RoutePlot, duration, km, seriesColor, useResource } from '../components/wave2';
import type { Page } from '../opsTypes';
import { useToast } from '../toast';

interface Depot { id: string; name: string; line1: string; city: string; country_code: string; latitude: number; longitude: number; active: boolean }
interface PlanSummary {
  id: string; plan_number: number; status: string; parent_plan_id: string | null; method_requested: string; method_used: string;
  distance_provider: string; feasibility: string; start_at: string; total_distance_m: number; total_duration_s: number;
  assigned_count: number; unassigned_count: number; route_count: number; vehicles: number;
  capacity_utilization_pct: Record<string, number>; execution_ms: number; created_at: string; decided_at: string | null;
  dispatches: string[]; comparison: { distance_change_pct: number | null; assigned_delta: number; note: string | null } | null;
}
interface PlanStop {
  sequence: number; stop_type: 'pickup' | 'delivery'; shipment_id: string; tracking_number: string | null; priority: string | null;
  city: string | null; latitude: number; longitude: number; planned_arrival_at: string; planned_departure_at: string; wait_s: number;
  service_s: number; distance_from_prev_m: number; travel_s: number; window_start_at: string | null; window_end_at: string | null;
  load_after: { weight_g: number; volume_cm3: number; parcels: number };
}
interface PlanRoute {
  id: string; status: string; route_index: number; dispatch: { id: string; reference: string | null; status: string | null };
  vehicle: { registration_number: string | null; vehicle_type: string | null; capacity: string | null };
  courier: { full_name: string } | null; stop_count: number; shipment_count: number; distance_m: number; duration_s: number;
  start_at: string; end_at: string; metrics: { utilization_pct?: Record<string, number>; return_distance_m?: number }; stops: PlanStop[];
}
interface PlanDetail extends PlanSummary {
  metrics: { input_shipments: number; candidates?: { method: string; total_distance_m: number; unassigned_priority_weight: number }[] };
  baseline_metrics: { assigned_shipments: number; total_distance_m: number; total_duration_s: number } | null;
  warnings: { code: string; message: string; dispatch?: string }[];
  unassigned: { shipment_id: string; tracking_number: string; reason_code: string; reason: string }[];
  routes: PlanRoute[]; input_summary: { depot: Depot }; can_accept: boolean; options: Record<string, unknown>;
}

const PLAN_TONES: Record<string, 'info' | 'good' | 'bad' | 'neutral'> = { proposed: 'info', accepted: 'good', rejected: 'bad', superseded: 'neutral' };
export const PlanStatusBadge = ({ s }: { s: string }) => <Badge tone={PLAN_TONES[s] ?? 'neutral'}>{label(s)}</Badge>;

export function RoutePlanningPage() {
  const { can } = useAuth();
  const [tab, setTab] = useState<'plans' | 'depots'>('plans');
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState('');
  const [creating, setCreating] = useState(false);
  const plans = useResource<Page<PlanSummary>>(orgPath(`/route-plans${qs({ status, limit: 25, offset })}`));
  return (
    <>
      <PageHeader title="Route optimisation" subtitle="Plan multi-vehicle routes from real dispatch assignments. Results are heuristic (no optimality guarantee) and every run is kept as a numbered version."
        actions={can('dispatch.manage') && <Button variant="primary" icon="zap" onClick={() => setCreating(true)}>New optimisation run</Button>} />
      <div className="mb-4"><Tabs tabs={[{ id: 'plans', label: 'Plans & history' }, { id: 'depots', label: 'Depots' }]} value={tab} onChange={setTab} /></div>
      {tab === 'depots' ? <DepotsPanel /> : (
        <Card pad={false}>
          <div className="grid grid-cols-1 gap-3 border-b border-line p-4 sm:grid-cols-3">
            <SelectInput label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}
              options={[{ value: '', label: 'All' }, ...['proposed', 'accepted', 'rejected', 'superseded'].map((s) => ({ value: s, label: label(s) }))]} />
          </div>
          <Loadable state={plans} label="Loading route plans">{(data) => data.items.length === 0
            ? <Empty icon="route" title="No route plans yet">Create dispatches with a courier and vehicle, add a depot, then run an optimisation.</Empty>
            : <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
              <thead><tr><th>Plan</th><th>Status</th><th>Dispatches</th><th>Method</th><th className="num">Assigned</th><th className="num">Unroutable</th><th className="num">Distance</th><th className="num">vs baseline</th><th>Created</th></tr></thead>
              <tbody>{data.items.map((p) => (
                <tr key={p.id} className="cursor-pointer" onClick={() => navigate(`route-plans/${p.id}`)}>
                  <td><a className="font-mono text-accent hover:underline" href={`#/route-plans/${p.id}`} onClick={(e) => e.stopPropagation()}>#{p.plan_number}</a>{p.parent_plan_id && <span className="ml-1 text-xs text-fg3">re-opt</span>}</td>
                  <td><PlanStatusBadge s={p.status} /></td>
                  <td className="text-xs">{p.dispatches.join(', ')}</td>
                  <td className="text-xs">{label(p.method_used)}</td>
                  <td className="num">{p.assigned_count}</td>
                  <td className="num">{p.unassigned_count ? <Badge tone="warn">{p.unassigned_count}</Badge> : 0}</td>
                  <td className="num">{km(p.total_distance_m)}</td>
                  <td className="num">{p.comparison?.distance_change_pct === null || p.comparison === null ? '-' : `${p.comparison.distance_change_pct}%`}</td>
                  <td>{fmtDateTime(p.created_at)}</td>
                </tr>))}</tbody>
            </table></div>}
          </Loadable>
          {plans.data && <Pagination total={plans.data.pagination.total} limit={25} offset={offset} onChange={setOffset} />}
        </Card>
      )}
      {creating && <CreatePlanModal onClose={() => setCreating(false)} onCreated={(p) => navigate(`route-plans/${p.id}`)} />}
    </>
  );
}

interface DispatchLite { id: string; reference: string; status: string; courier: { full_name: string } | null; vehicle: { registration_number: string } | null; planned_departure_at: string | null; shipment_count: number }
interface ShipmentLite { id: string; tracking_number: string; status: string; recipient: { city: string }; priority: string }

function CreatePlanModal({ onClose, onCreated, presetDispatch }: { onClose: () => void; onCreated: (p: PlanDetail) => void; presetDispatch?: string }) {
  const toast = useToast();
  const dispatches = useResource<Page<DispatchLite>>(orgPath('/dispatches?status=draft,planned,assigned,ready&limit=100'));
  const unassigned = useResource<Page<ShipmentLite>>(orgPath('/shipments?unassigned=true&status=created,awaiting_pickup,picked_up,at_facility,in_transit,delivery_failed&limit=100'));
  const depots = useResource<{ items: Depot[] }>(orgPath('/depots'));
  const [picked, setPicked] = useState<Set<string>>(new Set(presetDispatch ? [presetDispatch] : []));
  const [extra, setExtra] = useState<Set<string>>(new Set());
  const [form, setForm] = useState({ depot_id: '', method: 'auto', start_at: '', pickup: '5', delivery: '5', max_route: '' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { const d = depots.data?.items.find((x) => x.active); if (d && !form.depot_id) setForm((f) => ({ ...f, depot_id: d.id })); }, [depots.data, form.depot_id]);
  const toggle = (set: Set<string>, id: string, fn: (s: Set<string>) => void) => { const n = new Set(set); if (n.has(id)) n.delete(id); else n.add(id); fn(n); };
  const run = async () => {
    setBusy(true); setError(null);
    try {
      const plan = await api.post<PlanDetail>(orgPath('/route-plans'), {
        dispatch_ids: [...picked], shipment_ids: [...extra], depot_id: form.depot_id, method: form.method,
        start_at: form.start_at ? localToIso(form.start_at) : null, pickup_service_minutes: Number(form.pickup),
        delivery_service_minutes: Number(form.delivery), max_route_minutes: form.max_route ? Number(form.max_route) : null });
      toast(`Plan #${plan.plan_number} computed in ${plan.execution_ms} ms`, 'good');
      onCreated(plan);
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  return (
    <Modal title="New optimisation run" onClose={onClose} width="max-w-3xl">
      <div className="space-y-4">
        {error && <Notice tone="bad" title="Could not optimise">{error}</Notice>}
        <div className="grid gap-3 sm:grid-cols-3">
          <SelectInput label="Depot (start & end)" value={form.depot_id} onChange={(e) => setForm({ ...form, depot_id: e.target.value })}
            options={[{ value: '', label: depots.data?.items.length ? 'Choose a depot' : 'No depots — add one first' }, ...(depots.data?.items ?? []).filter((d) => d.active).map((d) => ({ value: d.id, label: `${d.name} (${d.city})` }))]} />
          <SelectInput label="Method" value={form.method} onChange={(e) => setForm({ ...form, method: e.target.value })}
            options={[{ value: 'auto', label: 'Auto (best of savings & insertion)' }, { value: 'savings', label: 'Clarke-Wright savings + local search' },
              { value: 'insertion', label: 'Regret insertion + local search' }, { value: 'nearest_neighbour', label: 'Nearest neighbour (baseline only)' }]} />
          <TextInput label="Start time (optional)" type="datetime-local" value={form.start_at} onChange={(e) => setForm({ ...form, start_at: e.target.value })} hint="Defaults to the earliest planned departure" />
          <TextInput label="Pickup service (min)" type="number" min={0} value={form.pickup} onChange={(e) => setForm({ ...form, pickup: e.target.value })} />
          <TextInput label="Delivery service (min)" type="number" min={0} value={form.delivery} onChange={(e) => setForm({ ...form, delivery: e.target.value })} />
          <TextInput label="Max route duration (min)" type="number" min={10} value={form.max_route} onChange={(e) => setForm({ ...form, max_route: e.target.value })} hint="Blank: vehicle limit, if any" />
        </div>
        <fieldset>
          <legend className="mb-2 text-sm font-medium">Dispatches (vehicles) in this run</legend>
          <Loadable state={dispatches} label="Loading dispatches">{(d) => d.items.length === 0 ? <p className="text-sm text-fg3">No editable dispatches. Create one with a courier and vehicle first.</p> :
            <div className="max-h-48 space-y-1 overflow-y-auto">{d.items.map((x) => (
              <label key={x.id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={picked.has(x.id)} onChange={() => toggle(picked, x.id, setPicked)} />
                <span className="font-mono">{x.reference}</span><span className="text-fg3">{label(x.status)} · {x.vehicle?.registration_number ?? 'no vehicle'} · {x.courier?.full_name ?? 'no courier'} · {x.shipment_count} assigned</span></label>))}</div>}
          </Loadable>
        </fieldset>
        <fieldset>
          <legend className="mb-2 text-sm font-medium">Also allocate these unassigned shipments (optional)</legend>
          <Loadable state={unassigned} label="Loading shipments">{(d) => d.items.length === 0 ? <p className="text-sm text-fg3">No unassigned shipments.</p> :
            <>
              <button type="button" className="mb-1 text-xs text-accent hover:underline" onClick={() => setExtra(new Set(d.items.map((s) => s.id)))}>Select all {d.items.length}</button>
              <div className="max-h-48 space-y-1 overflow-y-auto">{d.items.map((s) => (
                <label key={s.id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={extra.has(s.id)} onChange={() => toggle(extra, s.id, setExtra)} />
                  <span className="font-mono">{s.tracking_number}</span><span className="text-fg3">{label(s.status)} · {s.recipient.city} · {s.priority}</span></label>))}</div>
            </>}
          </Loadable>
        </fieldset>
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon="zap" busy={busy} disabled={!picked.size || !form.depot_id} onClick={() => void run()}>Optimise</Button></div>
      </div>
    </Modal>
  );
}

export function RoutePlanDetailPage({ id }: { id: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const plan = useResource<PlanDetail>(orgPath(`/route-plans/${id}`));
  const [busy, setBusy] = useState<string | null>(null);
  const [compareWith, setCompareWith] = useState('');
  const decide = async (action: 'accept' | 'reject') => {
    setBusy(action);
    try { plan.setData(await api.post<PlanDetail>(orgPath(`/route-plans/${id}/${action}`), {})); toast(`Plan ${action === 'accept' ? 'accepted: dispatch stops created' : 'rejected'}`, 'good'); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(null); }
  };
  return (
    <Loadable state={plan} label="Loading plan">{(p) => (
      <>
        <PageHeader title={`Route plan #${p.plan_number}`} subtitle={<span className="flex flex-wrap items-center gap-2"><PlanStatusBadge s={p.status} /> {label(p.method_used)} · {p.distance_provider === 'haversine_estimate' ? 'estimated distances' : p.distance_provider} · start {fmtDateTime(p.start_at)}</span>}
          actions={<div className="flex gap-2">
            <Button icon="prev" onClick={() => navigate('route-plans')}>All plans</Button>
            {can('dispatch.manage') && p.can_accept && <>
              <Button icon="x" busy={busy === 'reject'} onClick={() => void decide('reject')}>Reject</Button>
              <Button variant="primary" icon="check" busy={busy === 'accept'} onClick={() => void decide('accept')}>Accept plan</Button></>}
          </div>} />
        <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-5">
          <Kpi label="Assigned" value={`${p.assigned_count}/${p.metrics.input_shipments}`} icon="package" tone={p.unassigned_count ? 'warn' : 'good'} sub={label(p.feasibility)} />
          <Kpi label="Total distance" value={km(p.total_distance_m)} icon="route" sub="estimated" />
          <Kpi label="Total duration" value={duration(p.total_duration_s)} icon="clock" sub={`${p.route_count} route(s) of ${p.vehicles} vehicle(s)`} />
          <Kpi label="Capacity used" value={Object.entries(p.capacity_utilization_pct).map(([k, v]) => `${v}% ${k}`).join(' · ') || '-'} icon="scale" />
          <Kpi label="Computed in" value={`${p.execution_ms} ms`} icon="gauge" />
        </div>
        {p.baseline_metrics && (
          <Card title="Baseline comparison" subtitle="Same inputs routed by the greedy nearest-neighbour baseline." className="mb-4">
            <div className="grid gap-3 sm:grid-cols-3 text-sm">
              <div>Baseline: <b>{p.baseline_metrics.assigned_shipments}</b> assigned, <b>{km(p.baseline_metrics.total_distance_m)}</b></div>
              <div>This plan: <b>{p.assigned_count}</b> assigned, <b>{km(p.total_distance_m)}</b></div>
              <div>Change: <b>{p.comparison?.distance_change_pct ?? '-'}%</b> distance{p.comparison?.assigned_delta ? `, ${p.comparison.assigned_delta > 0 ? '+' : ''}${p.comparison.assigned_delta} assigned` : ''}</div>
            </div>
            {p.comparison?.note && <p className="mt-2 text-xs text-fg3">{p.comparison.note}</p>}
            {p.metrics.candidates && p.metrics.candidates.length > 1 && <p className="mt-2 text-xs text-fg3">Candidates evaluated: {p.metrics.candidates.map((c) => `${label(c.method)} ${km(c.total_distance_m)}`).join(' · ')}</p>}
          </Card>)}
        {p.warnings.filter((w) => w.code !== 'estimated_distances').map((w, i) => <div key={i} className="mb-2"><Notice tone="warn">{w.message}</Notice></div>)}
        {p.unassigned.length > 0 && (
          <Card title="Unroutable shipments" subtitle="Not silently dropped: each has a concrete reason." className="mb-4" pad={false}>
            <table className="tbl"><thead><tr><th>Shipment</th><th>Reason</th></tr></thead>
              <tbody>{p.unassigned.map((u) => <tr key={u.shipment_id}><td><a className="font-mono text-accent hover:underline" href={`#/shipments/${u.shipment_id}`}>{u.tracking_number}</a></td><td><Badge tone="warn">{label(u.reason_code)}</Badge> <span className="text-sm">{u.reason}</span></td></tr>)}</tbody></table>
          </Card>)}
        {p.routes.some((r) => r.stops.length) && (
          <Card title="Route overview" className="mb-4">
            <RoutePlot depot={{ lat: p.input_summary.depot.latitude, lon: p.input_summary.depot.longitude }}
              routes={p.routes.filter((r) => r.stops.length).map((r, i) => ({ name: r.dispatch.reference ?? `Route ${i + 1}`, color: seriesColor(i),
                points: r.stops.map((s) => ({ lat: s.latitude, lon: s.longitude, label: `${s.tracking_number} ${s.city ?? ''}`, kind: s.stop_type })) }))} />
          </Card>)}
        <div className="space-y-4">{p.routes.map((r, i) => <RouteCard key={r.id} r={r} color={seriesColor(i)} />)}</div>
        <Card title="Compare with another plan" className="mt-4">
          <ComparePicker current={p} value={compareWith} onChange={setCompareWith} />
        </Card>
      </>)}
    </Loadable>
  );
}

function RouteCard({ r, color }: { r: PlanRoute; color: string }) {
  const util = r.metrics.utilization_pct ?? {};
  return (
    <Card title={<span className="flex items-center gap-2"><span className="inline-block h-3 w-3 rounded-full" style={{ background: color }} />{r.dispatch.reference} · {r.vehicle.registration_number} ({r.vehicle.capacity})</span>}
      subtitle={`${r.courier?.full_name ?? 'No courier'} · ${r.shipment_count} shipments · ${r.stop_count} stops · ${km(r.distance_m)} · ${duration(r.duration_s)} · ${fmtDateTime(r.start_at)} → ${fmtDateTime(r.end_at)}`}
      actions={<span className="flex items-center gap-2"><Badge tone={r.status === 'accepted' ? 'good' : 'neutral'}>{label(r.status)}</Badge>{r.dispatch.id && <a className="text-xs text-accent hover:underline" href={`#/dispatches/${r.dispatch.id}`}>Open dispatch</a>}</span>} pad={false}>
      {Object.keys(util).length > 0 && <div className="flex flex-wrap gap-6 border-b border-line px-4 py-3 text-xs">{Object.entries(util).map(([k, v]) => <div key={k} className="w-48"><div className="mb-1 flex justify-between"><span>Peak {k}</span><span className="tabular-nums">{v}%</span></div><Meter percent={v} tone={v > 90 ? 'warn' : 'accent'} /></div>)}</div>}
      {r.stops.length === 0 ? <p className="p-4 text-sm text-fg3">No stops allocated to this vehicle.</p> : (
        <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
          <thead><tr><th className="num">#</th><th>Type</th><th>Shipment</th><th>City</th><th>Planned arrival</th><th>Window</th><th className="num">Leg</th><th className="num">Wait</th><th className="num">Load after</th></tr></thead>
          <tbody>{r.stops.map((s) => (
            <tr key={s.sequence}><td className="num">{s.sequence}</td><td><Badge tone={s.stop_type === 'pickup' ? 'info' : 'neutral'}>{label(s.stop_type)}</Badge></td>
              <td><a className="font-mono text-accent hover:underline" href={`#/shipments/${s.shipment_id}`}>{s.tracking_number}</a>{s.priority === 'urgent' && <Badge tone="bad">urgent</Badge>}</td>
              <td>{s.city}</td><td>{fmtDateTime(s.planned_arrival_at)}</td>
              <td className="text-xs">{s.window_start_at || s.window_end_at ? `${s.window_start_at ? fmtDateTime(s.window_start_at) : '…'} – ${s.window_end_at ? fmtDateTime(s.window_end_at) : '…'}` : '-'}</td>
              <td className="num">{km(s.distance_from_prev_m)}</td><td className="num">{s.wait_s ? duration(s.wait_s) : '-'}</td>
              <td className="num">{(s.load_after.weight_g / 1000).toFixed(1)} kg · {s.load_after.parcels} pcs</td></tr>))}</tbody>
        </table></div>)}
    </Card>
  );
}

function ComparePicker({ current, value, onChange }: { current: PlanDetail; value: string; onChange: (v: string) => void }) {
  const others = useResource<Page<PlanSummary>>(orgPath('/route-plans?limit=50'));
  const cmp = useResource<{ delta: { total_distance_m: number; total_duration_s: number; assigned_count: number; route_count: number; distance_change_pct: number | null; only_in_a: string[]; only_in_b: string[]; moved_between_dispatches: string[]; comparable: boolean } }>(
    value ? orgPath(`/route-plans/compare${qs({ a: value, b: current.id })}`) : null);
  return (
    <div className="space-y-3">
      <SelectInput label="Baseline plan" value={value} onChange={(e) => onChange(e.target.value)}
        options={[{ value: '', label: 'Choose a plan' }, ...(others.data?.items ?? []).filter((o) => o.id !== current.id).map((o) => ({ value: o.id, label: `#${o.plan_number} · ${label(o.status)} · ${o.dispatches.join(', ')} · ${km(o.total_distance_m)}` }))]} />
      {value && (cmp.error ? <ErrorState message={cmp.error} onRetry={cmp.reload} /> : !cmp.data ? <Spinner /> : (
        <div className="grid gap-2 text-sm sm:grid-cols-2">
          <div>Distance: <b>{cmp.data.delta.total_distance_m >= 0 ? '+' : ''}{km(cmp.data.delta.total_distance_m)}</b> ({cmp.data.delta.distance_change_pct ?? '-'}%)</div>
          <div>Duration: <b>{cmp.data.delta.total_duration_s >= 0 ? '+' : '-'}{duration(Math.abs(cmp.data.delta.total_duration_s))}</b></div>
          <div>Assigned: <b>{cmp.data.delta.assigned_count >= 0 ? '+' : ''}{cmp.data.delta.assigned_count}</b> · routes {cmp.data.delta.route_count >= 0 ? '+' : ''}{cmp.data.delta.route_count}</div>
          <div>Moved between dispatches: <b>{cmp.data.delta.moved_between_dispatches.length}</b></div>
          {!cmp.data.delta.comparable && <div className="sm:col-span-2"><Notice tone="warn">The plans route different shipment sets, so distances are not directly comparable.</Notice></div>}
        </div>))}
    </div>
  );
}

function DepotsPanel() {
  const { can } = useAuth();
  const toast = useToast();
  const depots = useResource<{ items: Depot[] }>(orgPath('/depots'));
  const [form, setForm] = useState({ name: '', line1: '', city: '', country_code: 'IN', latitude: '', longitude: '' });
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try { await api.post(orgPath('/depots'), { ...form, latitude: form.latitude, longitude: form.longitude }); toast('Depot added', 'good'); setForm({ ...form, name: '', line1: '' }); await depots.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Card title="Depots" className="lg:col-span-2" pad={false}>
        <Loadable state={depots} label="Loading depots">{(d) => d.items.length === 0 ? <Empty icon="pin" title="No depots">Every route starts and ends at a depot with trusted coordinates.</Empty> :
          <table className="tbl"><thead><tr><th>Name</th><th>Address</th><th>Coordinates</th><th>Status</th></tr></thead>
            <tbody>{d.items.map((x) => <tr key={x.id}><td>{x.name}</td><td>{x.line1}, {x.city} {x.country_code}</td><td className="font-mono text-xs">{x.latitude.toFixed(5)}, {x.longitude.toFixed(5)}</td><td>{x.active ? <Badge tone="good">Active</Badge> : <Badge>Inactive</Badge>}</td></tr>)}</tbody></table>}
        </Loadable>
      </Card>
      {can('vehicles.manage') && (
        <Card title="Add depot" subtitle="Coordinates must come from a trusted source (survey, map pin). The platform does not geocode.">
          <div className="space-y-3">
            <TextInput label="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            <TextInput label="Address line" value={form.line1} onChange={(e) => setForm({ ...form, line1: e.target.value })} />
            <div className="grid grid-cols-2 gap-2"><TextInput label="City" value={form.city} onChange={(e) => setForm({ ...form, city: e.target.value })} />
              <TextInput label="Country" maxLength={2} value={form.country_code} onChange={(e) => setForm({ ...form, country_code: e.target.value.toUpperCase() })} /></div>
            <div className="grid grid-cols-2 gap-2"><TextInput label="Latitude" inputMode="decimal" value={form.latitude} onChange={(e) => setForm({ ...form, latitude: e.target.value })} />
              <TextInput label="Longitude" inputMode="decimal" value={form.longitude} onChange={(e) => setForm({ ...form, longitude: e.target.value })} /></div>
            <Button variant="primary" icon="plus" busy={busy} disabled={!form.name || !form.line1 || !form.city || !form.latitude || !form.longitude} onClick={() => void save()}>Add depot</Button>
          </div>
        </Card>)}
    </div>
  );
}

/** Active route, re-optimisation and live timeline for one dispatch (embedded in the dispatch detail page). */
export function DispatchRouteSection({ dispatchId, editable }: { dispatchId: string; editable: boolean }) {
  const { can } = useAuth();
  const toast = useToast();
  const route = useResource<{ route: null | { route_plan_id: string | null; plan_number: number | null; distance_m: number | null; duration_s: number | null; completed_stops: number; total_stops: number; stops: { id: string; sequence: number; stop_type: string; status: string; planned_arrival_at: string; actual_arrival_at: string | null; actual_departure_at: string | null; failure_reason: string | null; shipment?: { tracking_number: string; city: string; status: string } }[] } }>(orgPath(`/dispatches/${dispatchId}/route`));
  const timeline = useResource<{ items: { id: string; event_type: string; occurred_at: string; recorded_at: string; source: string; details: Record<string, unknown> }[] }>(orgPath(`/dispatches/${dispatchId}/timeline`));
  const [busy, setBusy] = useState(false);
  const reopt = async () => {
    setBusy(true);
    try { const p = await api.post<PlanDetail>(orgPath(`/dispatches/${dispatchId}/reoptimize`), {}); toast(`Plan #${p.plan_number} proposed`, 'good'); navigate(`route-plans/${p.id}`); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-3">
      <Card title="Route" className="lg:col-span-2" pad={false}
        subtitle={route.data?.route ? `Plan #${route.data.route.plan_number ?? '-'} · ${km(route.data.route.distance_m)} · ${duration(route.data.route.duration_s)} · ${route.data.route.completed_stops}/${route.data.route.total_stops} stops resolved` : undefined}
        actions={can('dispatch.manage') && editable && <Button icon="zap" busy={busy} onClick={() => void reopt()}>{route.data?.route ? 'Re-optimise' : 'Optimise route'}</Button>}>
        <Loadable state={route} label="Loading route">{(d) => !d.route ? <Empty icon="route" title="No accepted route">Optimise this dispatch and accept a plan to give the courier a stop sequence.</Empty> : (
          <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th className="num">#</th><th>Type</th><th>Shipment</th><th>Status</th><th>Planned</th><th>Arrived</th><th>Departed</th></tr></thead>
            <tbody>{d.route.stops.map((s) => <tr key={s.id}><td className="num">{s.sequence}</td><td>{label(s.stop_type)}</td><td className="font-mono">{s.shipment?.tracking_number} <span className="font-sans text-xs text-fg3">{s.shipment?.city}</span></td>
              <td><Badge tone={s.status === 'completed' ? 'good' : s.status === 'failed' ? 'bad' : s.status === 'arrived' ? 'info' : 'neutral'}>{label(s.status)}</Badge>{s.failure_reason && <div className="text-xs text-fg3">{s.failure_reason}</div>}</td>
              <td>{fmtDateTime(s.planned_arrival_at)}</td><td>{fmtDateTime(s.actual_arrival_at)}</td><td>{fmtDateTime(s.actual_departure_at)}</td></tr>)}</tbody></table></div>)}
        </Loadable>
      </Card>
      <Card title="Run timeline" subtitle="Device time; server receipt shown on hover.">
        <Loadable state={timeline} label="Loading timeline">{(t) => t.items.length === 0 ? <p className="text-sm text-fg3">No courier events yet.</p> :
          <ol className="space-y-2 text-sm">{t.items.map((e) => <li key={e.id} title={`Received ${fmtDateTime(e.recorded_at)}`}><span className="text-fg3">{fmtDateTime(e.occurred_at)}</span> · {label(e.event_type)}{e.details?.late ? <Badge tone="warn">late</Badge> : null}{e.details?.skew_corrected ? <Badge tone="info">clock corrected</Badge> : null}</li>)}</ol>}
        </Loadable>
      </Card>
    </div>
  );
}

