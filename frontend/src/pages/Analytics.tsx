// Business intelligence: operations, finance, customers, fleet and exports. Every number comes from /analytics/*.
import { useState } from 'react';
import { major, money, orgPath, qs } from '../api';
import { useAuth } from '../auth';
import { BarChart } from '../components/charts';
import { Card, DownloadButton, Empty, Notice, PageHeader, Tabs } from '../components/ui';
import { SelectInput, TextInput, label } from '../components/ops';
import { Delta, Loadable, num, pct, useResource, type Change } from '../components/wave2';

interface PeriodInfo { preset: string; timezone: string; local_start: string; local_end: string; complete: boolean; comparison_basis: string; previous: { start: string; end: string } }
const PRESETS = ['today', 'yesterday', 'last_7_days', 'last_30_days', 'this_month', 'previous_month', 'custom'];

function PeriodLine({ p }: { p: PeriodInfo }) {
  return <p className="mb-3 text-xs text-fg3">{p.local_start === p.local_end ? p.local_start : `${p.local_start} → ${p.local_end}`} ({p.timezone}){!p.complete && ' · period in progress'} · compared with {p.comparison_basis}</p>;
}

function Tile({ title, value, c, goodWhenUp = true, hint }: { title: string; value: string; c: Change; goodWhenUp?: boolean; hint?: string }) {
  return (
    <div className="card p-4" title={hint}>
      <div className="text-[11.5px] font-medium uppercase tracking-wider text-fg3">{title}</div>
      <div className="mt-2 text-[24px] font-semibold leading-none tabular-nums">{value}</div>
      <div className="mt-2"><Delta c={c} goodWhenUp={goodWhenUp} /></div>
    </div>
  );
}

const shortDay = (d: string) => d.slice(5);

export function AnalyticsPage() {
  const { can } = useAuth();
  const [tab, setTab] = useState<'operations' | 'finance' | 'customers' | 'fleet' | 'exports'>('operations');
  const [period, setPeriod] = useState('last_30_days');
  const [range, setRange] = useState({ start_date: '', end_date: '' });
  const params = qs({ period, ...(period === 'custom' ? range : {}) });
  const ready = period !== 'custom' || (range.start_date && range.end_date);
  const tabs = [{ id: 'operations' as const, label: 'Operations' }, ...(can('billing.view') ? [{ id: 'finance' as const, label: 'Finance' }] : []),
    { id: 'customers' as const, label: 'Customers' }, { id: 'fleet' as const, label: 'Couriers & fleet' }, { id: 'exports' as const, label: 'Reports & exports' }];
  return (
    <>
      <PageHeader title="Analytics" subtitle="Tenant-scoped metrics computed from operational and financial records. Definitions: docs/architecture/ANALYTICS_DEFINITIONS.md." />
      <div className="mb-4 flex flex-wrap items-end gap-3">
        <div className="w-48"><SelectInput label="Period" value={period} onChange={(e) => setPeriod(e.target.value)} options={PRESETS.map((p) => ({ value: p, label: label(p) }))} /></div>
        {period === 'custom' && <>
          <TextInput label="From" type="date" value={range.start_date} onChange={(e) => setRange({ ...range, start_date: e.target.value })} />
          <TextInput label="To" type="date" value={range.end_date} onChange={(e) => setRange({ ...range, end_date: e.target.value })} /></>}
      </div>
      <div className="mb-4"><Tabs tabs={tabs} value={tab} onChange={setTab} /></div>
      {!ready ? <Notice tone="info">Choose a start and end date.</Notice>
        : tab === 'operations' ? <Operations params={params} />
        : tab === 'finance' ? <Finance params={params} />
        : tab === 'customers' ? <Customers params={params} />
        : tab === 'fleet' ? <Fleet params={params} /> : <Exports params={params} />}
    </>
  );
}

interface OpsData { period: PeriodInfo; kpis: Record<string, Change>; snapshot: Record<string, number>; status_breakdown: { status: string; count: number }[]; trend: { date: string; created: number; delivered: number; failed: number }[] }

function Operations({ params }: { params: string }) {
  const d = useResource<OpsData>(orgPath(`/analytics/operations${params}`));
  return (
    <Loadable state={d} label="Computing operational metrics">{(x) => {
      const k = x.kpis;
      return (
        <>
          <PeriodLine p={x.period} />
          <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Tile title="Shipments" value={num(k.total_shipments.current)} c={k.total_shipments} />
            <Tile title="Delivered" value={num(k.delivered_shipments.current)} c={k.delivered_shipments} />
            <Tile title="Delivery success" value={pct(k.delivery_success_rate.current)} c={k.delivery_success_rate} hint="delivered / (delivered + failed attempts) in the period" />
            <Tile title="On time" value={pct(k.on_time_delivery_rate.current)} c={k.on_time_delivery_rate} hint={`delivered by the expected time, of ${k.on_time_sample.current ?? 0} deliveries with a promised time`} />
            <Tile title="Avg order → delivery" value={num(k.avg_delivery_time_hours.current, ' h')} c={k.avg_delivery_time_hours} goodWhenUp={false} />
            <Tile title="Avg dispatch duration" value={num(k.avg_dispatch_duration_minutes.current, ' min')} c={k.avg_dispatch_duration_minutes} goodWhenUp={false} />
            <Tile title="Avg route distance" value={num(k.avg_route_distance_km.current, ' km')} c={k.avg_route_distance_km} goodWhenUp={false} hint="planned (estimated) distance of accepted routes" />
            <Tile title="Avg stop service" value={num(k.avg_stop_service_minutes.current, ' min')} c={k.avg_stop_service_minutes} goodWhenUp={false} />
            <Tile title="Dispatch completion" value={pct(k.dispatch_completion_rate.current)} c={k.dispatch_completion_rate} />
            <Tile title="Courier utilization" value={pct(k.courier_utilization.current)} c={k.courier_utilization} hint="active couriers who departed on ≥1 dispatch" />
            <Tile title="Vehicle utilization" value={pct(k.vehicle_utilization.current)} c={k.vehicle_utilization} />
            <Tile title="Failed delivery rate" value={pct(k.failed_delivery_rate.current)} c={k.failed_delivery_rate} goodWhenUp={false} />
          </div>
          <div className="mb-4 grid gap-3 sm:grid-cols-3">
            <div className="card p-4"><div className="text-xs uppercase text-fg3">Unassigned now</div><div className="mt-1 text-2xl font-semibold">{x.snapshot.unassigned_shipments}</div></div>
            <div className="card p-4"><div className="text-xs uppercase text-fg3">Past expected delivery now</div><div className="mt-1 text-2xl font-semibold">{x.snapshot.delayed_shipments}</div></div>
            <div className="card p-4"><div className="text-xs uppercase text-fg3">Customer requests awaiting approval</div><div className="mt-1 text-2xl font-semibold">{x.snapshot.pending_requests}</div></div>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Shipments created per day" subtitle="count, organization local days"><BarChart data={x.trend.map((t) => ({ label: shortDay(t.date), value: t.created, note: t.date }))} /></Card>
            <Card title="Deliveries per day" subtitle="successful deliveries (count)"><BarChart color="var(--color-s3)" data={x.trend.map((t) => ({ label: shortDay(t.date), value: t.delivered, note: t.date }))} /></Card>
            <Card title="Status of shipments created in the period" pad={false}>
              {x.status_breakdown.length === 0 ? <Empty icon="package" title="No shipments in this period" /> : <>
                <div className="p-4"><BarChart data={x.status_breakdown.map((s) => ({ label: label(s.status), value: s.count }))} /></div>
                <table className="tbl"><tbody>{x.status_breakdown.map((s) => <tr key={s.status}><td>{label(s.status)}</td><td className="num">{s.count}</td></tr>)}</tbody></table></>}
            </Card>
            <Card title="Daily table" pad={false}><div className="max-h-80 overflow-y-auto" role="region" aria-label="Daily operations table" tabIndex={0}><table className="tbl"><thead><tr><th>Date</th><th className="num">Created</th><th className="num">Delivered</th><th className="num">Failed</th></tr></thead>
              <tbody>{x.trend.slice().reverse().map((t) => <tr key={t.date}><td>{t.date}</td><td className="num">{t.created}</td><td className="num">{t.delivered}</td><td className="num">{t.failed}</td></tr>)}</tbody></table></div></Card>
          </div>
        </>);
    }}</Loadable>
  );
}

interface FinRow { currency: string; billed_minor: Change; billed_net_minor: Change; credited_minor: Change; collected_minor: Change; received_minor: Change; refunded_minor: Change; recognized_revenue_minor: Change; outstanding_minor: number; overdue_minor: number; open_invoices: number; overdue_invoices: number; avg_shipment_revenue_minor: number | null }
interface FinData { period: PeriodInfo; as_of_date: string; definitions: Record<string, string>; summary: FinRow[]; trend: { date: string; billed: Record<string, number>; collected: Record<string, number> }[]; by_service: { service_type: string; currency: string; billed_net_minor: number }[]; by_customer: { customer_name: string | null; currency: string; billed_minor: number; collected_minor: number; outstanding_minor: number }[] }

function Finance({ params }: { params: string }) {
  const d = useResource<FinData>(orgPath(`/analytics/finance${params}`));
  return (
    <Loadable state={d} label="Computing financial metrics">{(x) => (
      <>
        <PeriodLine p={x.period} />
        {x.summary.length === 0 ? <Empty icon="file" title="No financial activity">Invoices, payments and delivered priced shipments appear here.</Empty> : x.summary.map((r) => (
          <div key={r.currency} className="mb-4">
            {x.summary.length > 1 && <h3 className="mb-2 text-sm font-semibold">{r.currency} (currencies are never converted or added together)</h3>}
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <Tile title="Billed (invoiced)" value={money(r.billed_minor.current, r.currency)} c={r.billed_minor} hint={x.definitions.billed} />
              <Tile title="Collected (cash)" value={money(r.collected_minor.current, r.currency)} c={r.collected_minor} hint={x.definitions.collected} />
              <Tile title="Recognized revenue" value={money(r.recognized_revenue_minor.current, r.currency)} c={r.recognized_revenue_minor} hint={x.definitions.recognized_revenue} />
              <Tile title="Credited" value={money(r.credited_minor.current, r.currency)} c={r.credited_minor} goodWhenUp={false} />
              <div className="card p-4" title={x.definitions.outstanding}><div className="text-[11.5px] font-medium uppercase tracking-wider text-fg3">Outstanding receivables</div><div className="mt-2 text-[24px] font-semibold tabular-nums">{money(r.outstanding_minor, r.currency)}</div><div className="mt-2 text-xs text-fg3">{r.open_invoices} open invoice(s), as of {x.as_of_date}</div></div>
              <div className="card p-4"><div className="text-[11.5px] font-medium uppercase tracking-wider text-fg3">Overdue</div><div className="mt-2 text-[24px] font-semibold tabular-nums">{money(r.overdue_minor, r.currency)}</div><div className="mt-2 text-xs text-fg3">{r.overdue_invoices} invoice(s)</div></div>
              <div className="card p-4"><div className="text-[11.5px] font-medium uppercase tracking-wider text-fg3">Avg revenue per delivered shipment</div><div className="mt-2 text-[24px] font-semibold tabular-nums">{r.avg_shipment_revenue_minor === null ? 'No data' : money(r.avg_shipment_revenue_minor, r.currency)}</div><div className="mt-2 text-xs text-fg3">pre-tax</div></div>
            </div>
            <div className="mt-4 grid gap-4 lg:grid-cols-2">
              <Card title={`Billed per day (${r.currency})`} subtitle="gross invoice totals by issue date"><BarChart data={x.trend.map((t) => ({ label: shortDay(t.date), value: major(t.billed[r.currency] ?? 0, r.currency), note: t.date }))} formatValue={(v) => v.toLocaleString()} /></Card>
              <Card title={`Received per day (${r.currency})`} subtitle="payments by receipt date (before refunds)"><BarChart color="var(--color-s3)" data={x.trend.map((t) => ({ label: shortDay(t.date), value: major(t.collected[r.currency] ?? 0, r.currency), note: t.date }))} formatValue={(v) => v.toLocaleString()} /></Card>
            </div>
          </div>))}
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Revenue by service" subtitle="net of tax, invoices issued in the period" pad={false}>{x.by_service.length === 0 ? <Empty icon="scale" title="No invoiced revenue" /> :
            <table className="tbl"><tbody>{x.by_service.map((s) => <tr key={s.service_type + s.currency}><td>{label(s.service_type)}</td><td className="num">{money(s.billed_net_minor, s.currency)}</td></tr>)}</tbody></table>}</Card>
          <Card title="Top customers" pad={false}>{x.by_customer.length === 0 ? <Empty icon="users" title="No customer billing" /> :
            <table className="tbl"><thead><tr><th>Customer</th><th className="num">Billed</th><th className="num">Collected</th><th className="num">Outstanding</th></tr></thead>
              <tbody>{x.by_customer.map((c, i) => <tr key={i}><td>{c.customer_name}</td><td className="num">{money(c.billed_minor, c.currency)}</td><td className="num">{money(c.collected_minor, c.currency)}</td><td className="num">{money(c.outstanding_minor, c.currency)}</td></tr>)}</tbody></table>}</Card>
        </div>
      </>)}</Loadable>
  );
}

function Customers({ params }: { params: string }) {
  const d = useResource<{ period: PeriodInfo; kpis: Record<string, Change>; top_by_volume: { customer_name: string | null; shipments: number; delivery_success_rate: number | null }[]; billing?: { customer_name: string | null; currency: string; billed_minor: number; outstanding_minor: number }[] }>(orgPath(`/analytics/customers${params}`));
  return (
    <Loadable state={d} label="Computing customer metrics">{(x) => (
      <>
        <PeriodLine p={x.period} />
        <div className="mb-4 grid gap-3 sm:grid-cols-3">
          <Tile title="Active customers" value={num(x.kpis.active_customers.current)} c={x.kpis.active_customers} hint="customers with ≥1 shipment created in the period" />
          <Tile title="New customers" value={num(x.kpis.new_customers.current)} c={x.kpis.new_customers} />
          <Tile title="Returning customers" value={num(x.kpis.returning_customers.current)} c={x.kpis.returning_customers} hint="active in the period and had shipments before it" />
        </div>
        <Card title="Shipment volume by customer" pad={false}>{x.top_by_volume.length === 0 ? <Empty icon="users" title="No customer shipments in this period" /> : <>
          <div className="p-4"><BarChart data={x.top_by_volume.map((c) => ({ label: (c.customer_name ?? '?').slice(0, 12), value: c.shipments, note: c.customer_name ?? '' }))} /></div>
          <table className="tbl"><thead><tr><th>Customer</th><th className="num">Shipments</th><th className="num">Delivery success</th></tr></thead>
            <tbody>{x.top_by_volume.map((c, i) => <tr key={i}><td>{c.customer_name}</td><td className="num">{c.shipments}</td><td className="num">{pct(c.delivery_success_rate)}</td></tr>)}</tbody></table></>}</Card>
      </>)}</Loadable>
  );
}

function Fleet({ params }: { params: string }) {
  const d = useResource<{ period: PeriodInfo; distance_basis: string; couriers: FleetRow[]; vehicles: FleetRow[]; active_couriers: number; active_vehicles: number }>(orgPath(`/analytics/fleet${params}`));
  return (
    <Loadable state={d} label="Computing fleet metrics">{(x) => (
      <>
        <PeriodLine p={x.period} />
        <p className="mb-3 text-xs text-fg3">Distance basis: {x.distance_basis}.</p>
        <div className="grid gap-4"><FleetTable title={`Couriers (${x.couriers.length} of ${x.active_couriers} active had runs)`} rows={x.couriers} />
          <FleetTable title={`Vehicles (${x.vehicles.length} of ${x.active_vehicles} in service had runs)`} rows={x.vehicles} /></div>
      </>)}</Loadable>
  );
}

interface FleetRow { id: string; name: string | null; dispatches: number; completed_dispatches: number; deliveries_completed: number; failed_attempts: number; delivery_success_rate: number | null; planned_distance_km: number; avg_peak_capacity_utilization_pct: number | null; exceptions: number }
function FleetTable({ title, rows }: { title: string; rows: FleetRow[] }) {
  return (
    <Card title={title} pad={false}>{rows.length === 0 ? <Empty icon="truck" title="No departures in this period" /> : (
      <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl"><thead><tr><th>Name</th><th className="num">Dispatches</th><th className="num">Completed</th><th className="num">Delivered</th><th className="num">Failed</th><th className="num">Success</th><th className="num">Planned km</th><th className="num">Peak capacity</th><th className="num">Exceptions</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.id}><td>{r.name}</td><td className="num">{r.dispatches}</td><td className="num">{r.completed_dispatches}</td><td className="num">{r.deliveries_completed}</td><td className="num">{r.failed_attempts}</td>
          <td className="num">{pct(r.delivery_success_rate)}</td><td className="num">{r.planned_distance_km}</td><td className="num">{r.avg_peak_capacity_utilization_pct === null ? '-' : `${r.avg_peak_capacity_utilization_pct}%`}</td><td className="num">{r.exceptions}</td></tr>)}</tbody></table></div>)}
    </Card>
  );
}

function Exports({ params }: { params: string }) {
  const { can } = useAuth();
  const reports = [
    { id: 'shipments', title: 'Shipments', desc: 'Shipments created in the period', ok: true },
    { id: 'deliveries', title: 'Delivery performance', desc: 'Delivered and failed attempts with device/receipt times', ok: true },
    { id: 'dispatches', title: 'Dispatches', desc: 'Runs created in the period with planned distance', ok: true },
    { id: 'customers', title: 'Customers', desc: 'Customers with shipment counts in the period', ok: can('customers.view') },
    { id: 'invoices', title: 'Invoices', desc: 'Issued invoices by issue date', ok: can('billing.view') },
    { id: 'payments', title: 'Payments', desc: 'Manual payments by receipt date', ok: can('billing.view') },
  ];
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{reports.filter((r) => r.ok).map((r) => (
      <Card key={r.id} title={r.title} subtitle={r.desc}><DownloadButton path={orgPath(`/exports/${r.id}${params}`)} filename={`${r.id}.csv`}>Download CSV</DownloadButton></Card>))}
      <p className="text-xs text-fg3 sm:col-span-2 lg:col-span-3">Exports apply the same organization scope and permissions as the screens, are capped at 50,000 rows and are audit-logged. Cells that could be read as spreadsheet formulas are escaped.</p>
    </div>
  );
}
