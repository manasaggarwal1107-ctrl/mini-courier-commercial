import { Suspense, lazy, useEffect, useRef, useState, type ComponentType, type LazyExoticComponent, type ReactElement } from 'react';
import { useAuth } from './auth';
import { Icon, type IconName } from './icons';
import { AppProvider, useApp } from './store';
import { Badge, Button, ConnectionBanner, Notice, Spinner } from './components/ui';
import { useHashRoute } from './components/ops';
import { AcceptInvitePage, CreateOrganizationPage, ForgotPasswordPage, LoginPage, RegisterPage, ResetPasswordPage,
  VerifyEmailPage } from './pages/AuthPages';

// Phase 11: route-level code splitting. Each page is its own lazily loaded chunk; the
// entry bundle keeps only the shell, authentication and shared primitives.
type AnyPage = ComponentType<any>;   // eslint-disable-line @typescript-eslint/no-explicit-any
function page(load: () => Promise<Record<string, unknown>>, name: string): LazyExoticComponent<AnyPage> {
  return lazy(() => load().then((m) => ({ default: m[name] as AnyPage })));
}
const Dashboard = page(() => import('./pages/Dashboard'), 'Dashboard');
const Parcels = page(() => import('./pages/Parcels'), 'Parcels');
const Sorting = page(() => import('./pages/Sorting'), 'Sorting');
const Knapsack = page(() => import('./pages/Knapsack'), 'Knapsack');
const Network = page(() => import('./pages/Network'), 'Network');
const RoutePage = page(() => import('./pages/Route'), 'RoutePage');
const Benchmarks = page(() => import('./pages/Benchmarks'), 'Benchmarks');
const Learn = page(() => import('./pages/Learn'), 'Learn');
const Reports = page(() => import('./pages/Reports'), 'Reports');
const ShipmentsPage = page(() => import('./pages/Shipments'), 'ShipmentsPage');
const ShipmentDetailPage = page(() => import('./pages/ShipmentDetail'), 'ShipmentDetailPage');
const CouriersPage = page(() => import('./pages/Fleet'), 'CouriersPage');
const VehiclesPage = page(() => import('./pages/Fleet'), 'VehiclesPage');
const DispatchesPage = page(() => import('./pages/Dispatches'), 'DispatchesPage');
const DispatchDetailPage = page(() => import('./pages/Dispatches'), 'DispatchDetailPage');
const OrganizationPage = page(() => import('./pages/Organization'), 'OrganizationPage');
const RoutePlanningPage = page(() => import('./pages/RoutePlanning'), 'RoutePlanningPage');
const RoutePlanDetailPage = page(() => import('./pages/RoutePlanning'), 'RoutePlanDetailPage');
const LiveOpsPage = page(() => import('./pages/LiveOps'), 'LiveOpsPage');
const CourierRunsPage = page(() => import('./pages/LiveOps'), 'CourierRunsPage');
const PortalInvitePage = page(() => import('./pages/Portal'), 'PortalInvitePage');
const PortalShell = page(() => import('./pages/Portal'), 'PortalShell');
const PublicTrackingPage = page(() => import('./pages/Portal'), 'PublicTrackingPage');
const CustomersPage = page(() => import('./pages/Customers'), 'CustomersPage');
const CustomerDetailPage = page(() => import('./pages/Customers'), 'CustomerDetailPage');
const BillingPage = page(() => import('./pages/Finance'), 'BillingPage');
const InvoiceDetailPage = page(() => import('./pages/Finance'), 'InvoiceDetailPage');
const AnalyticsPage = page(() => import('./pages/Analytics'), 'AnalyticsPage');
const InsightsPage = page(() => import('./pages/Insights'), 'InsightsPage');
const SubscriptionPage = page(() => import('./pages/Subscription'), 'SubscriptionPage');
const IntegrationsPage = page(() => import('./pages/Integrations'), 'IntegrationsPage');
const PlatformAdminPage = page(() => import('./pages/PlatformAdmin'), 'PlatformAdminPage');

const Loading = () => <div className="grid min-h-[40vh] place-items-center"><Spinner label="Loading" /></div>;

interface NavItem {
  id: string; label: string; icon: IconName; group: string; permission?: string; roles?: string[]; hidden?: boolean;
  planner?: boolean; el: (param?: string) => ReactElement;
}

const NAV: NavItem[] = [
  { id: 'my-runs', label: 'My runs', icon: 'truck', group: 'Courier', permission: 'courier.operate', roles: ['courier'],
    el: (p) => <CourierRunsPage id={p} key={p ?? 'list'} /> },
  { id: 'live', label: 'Live operations', icon: 'gauge', group: 'Operations', permission: 'dispatch.view', el: () => <LiveOpsPage /> },
  { id: 'shipments', label: 'Shipments', icon: 'package', group: 'Operations', permission: 'shipments.view',
    el: (p) => (p ? <ShipmentDetailPage id={p} key={p} /> : <ShipmentsPage />) },
  { id: 'dispatches', label: 'Dispatch', icon: 'route', group: 'Operations', permission: 'dispatch.view',
    el: (p) => (p ? <DispatchDetailPage id={p} key={p} /> : <DispatchesPage />) },
  { id: 'route-plans', label: 'Route optimisation', icon: 'zap', group: 'Operations', permission: 'dispatch.view',
    el: (p) => (p ? <RoutePlanDetailPage id={p} key={p} /> : <RoutePlanningPage />) },
  { id: 'customers', label: 'Customers', icon: 'users', group: 'Customers & billing', permission: 'customers.view',
    el: (p) => (p ? <CustomerDetailPage id={p} key={p} /> : <CustomersPage />) },
  { id: 'billing', label: 'Billing', icon: 'file', group: 'Customers & billing', permission: 'billing.view', el: () => <BillingPage /> },
  { id: 'invoices', label: 'Invoice', icon: 'file', group: 'Customers & billing', permission: 'billing.view', hidden: true,
    el: (p) => (p ? <InvoiceDetailPage id={p} key={p} /> : <BillingPage />) },
  { id: 'analytics', label: 'Analytics', icon: 'dashboard', group: 'Analysis', permission: 'analytics.view', el: () => <AnalyticsPage /> },
  { id: 'insights', label: 'AI insights', icon: 'sparkles', group: 'Analysis', permission: 'insights.view', el: () => <InsightsPage /> },
  { id: 'couriers', label: 'Couriers', icon: 'users', group: 'Fleet', permission: 'couriers.view', el: () => <CouriersPage /> },
  { id: 'vehicles', label: 'Vehicles', icon: 'truck', group: 'Fleet', permission: 'vehicles.view', el: () => <VehiclesPage /> },
  { id: 'dashboard', label: 'Planner overview', icon: 'dashboard', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <Dashboard /> },
  { id: 'parcels', label: 'Planning parcels', icon: 'box', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <Parcels /> },
  { id: 'sorting', label: 'Prioritisation', icon: 'sort', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <Sorting /> },
  { id: 'knapsack', label: 'Load planning', icon: 'scale', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <Knapsack /> },
  { id: 'network', label: 'Road network', icon: 'network', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <Network /> },
  { id: 'route', label: 'Route planner', icon: 'route', group: 'Route planning', permission: 'planning.view', planner: true, el: () => <RoutePage /> },
  { id: 'benchmarks', label: 'Benchmark lab', icon: 'gauge', group: 'Analysis', permission: 'planning.view', planner: true, el: () => <Benchmarks /> },
  { id: 'reports', label: 'Reports & export', icon: 'file', group: 'Analysis', permission: 'planning.view', planner: true, el: () => <Reports /> },
  { id: 'learn', label: 'Learning centre', icon: 'book', group: 'Analysis', el: () => <Learn /> },
  { id: 'organization', label: 'Organization', icon: 'building', group: 'Administration', el: () => <OrganizationPage /> },
  { id: 'subscription', label: 'Plan & usage', icon: 'card', group: 'Administration', permission: 'subscription.view', el: () => <SubscriptionPage /> },
  { id: 'integrations', label: 'API & webhooks', icon: 'link', group: 'Administration', permission: 'integrations.manage', el: () => <IntegrationsPage /> },
];

export function App() {
  const { status, me, membership } = useAuth();
  const { segments, params } = useHashRoute();
  const first = segments[0] ?? '';
  const token = params.get('token') ?? '';

  // Token links and public tracking work whether or not someone is signed in.
  if (first === 'track') return <Suspense fallback={<Loading />}><PublicTrackingPage initial={segments[1]} /></Suspense>;
  if (first === 'reset-password') return <ResetPasswordPage token={token} />;
  if (first === 'verify-email') return <VerifyEmailPage token={token} />;
  if (status === 'loading') return <div className="grid min-h-full place-items-center"><Spinner label="Loading" /></div>;
  if (first === 'accept-invite') return <AcceptInvitePage token={token} />;
  if (first === 'portal-invite') return <Suspense fallback={<Loading />}><PortalInvitePage token={token} /></Suspense>;
  if (status === 'anonymous') {
    if (first === 'register') return <RegisterPage />;
    if (first === 'forgot-password') return <ForgotPasswordPage />;
    return <LoginPage />;
  }
  const customerAccess = (me?.customer_accounts?.length ?? 0) > 0;
  // Customer portal: separate shell; staff memberships and customer accounts are separate grants.
  if (customerAccess && (first === 'portal' || !membership)) {
    return <Suspense fallback={<Loading />}><PortalShell onSwitchToWorkspace={membership ? () => { window.location.hash = '#/'; } : undefined} /></Suspense>;
  }
  if (first === 'platform' && me?.user.is_platform_admin) return <Suspense fallback={<Loading />}><PlatformAdminPage /></Suspense>;
  if (!me || !membership) return <CreateOrganizationPage />;
  return <Shell key={membership.organization.id} route={first} param={segments[1]} customerAccess={customerAccess} />;
}

function Shell({ route, param, customerAccess }: { route: string; param?: string; customerAccess: boolean }) {
  const { me, membership, can, selectOrganization, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState('');
  const menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { setOpen(false); }, [route, param]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); menuButton.current?.focus(); } };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);
  const allowed = NAV.filter((n) => (!n.permission || can(n.permission)) && (!n.roles || n.roles.includes(membership?.role ?? '')));
  // Role-aware landing page: couriers start on their runs, finance on billing, everyone else on live ops.
  const landing = allowed.find((n) => n.id === (membership?.role === 'finance_manager' ? 'billing' : 'live')) ?? allowed[0];
  const page = allowed.find((n) => n.id === route) ?? landing;
  const visible = allowed.filter((n) => !n.hidden && (!filter || n.label.toLowerCase().includes(filter.toLowerCase())));
  const groups = [...new Set(visible.map((n) => n.group))];
  if (!me || !membership) return null;
  const active = me.memberships.filter((m) => m.organization.status === 'active');

  const content = page.planner
    ? <AppProvider><PlannerFrame page={page} /></AppProvider>
    : <div key={`${page.id}/${param ?? ''}`} className="rise"><Suspense fallback={<Loading />}>{page.el(param)}</Suspense></div>;

  return (
    <div className="flex min-h-full">
      <a href="#main-content" className="skip-link" onClick={(e) => { e.preventDefault(); document.getElementById('main-content')?.focus(); }}>Skip to content</a>
      <aside id="app-navigation" className={`fixed inset-y-0 left-0 z-40 w-60 shrink-0 overflow-y-auto border-r border-line bg-ink-900 transition-transform lg:static lg:translate-x-0 ${open ? 'translate-x-0' : '-translate-x-full'}`}>
        <div className="flex h-16 items-center gap-2.5 px-5">
          <span className="grid h-8 w-8 place-items-center rounded-md bg-accent text-ink-950" aria-hidden="true"><Icon name="truck" size={17} /></span>
          <div className="min-w-0 leading-tight"><div className="text-[14px] font-semibold tracking-tight">Mini Courier</div>
            <div className="truncate text-[11px] text-fg3">{membership.organization.name}</div></div>
        </div>
        <div className="px-3 pb-1"><label className="sr-only" htmlFor="nav-filter">Find a page</label>
          <input id="nav-filter" className="input !min-h-0 !py-1.5 text-[13px]" placeholder="Find a page" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
        <nav className="mt-2 px-3 pb-6" aria-label="Main">
          {groups.map((g) => (
            <div key={g} className="mb-4">
              <div className="px-2 pb-1.5 text-[10.5px] font-semibold uppercase tracking-[0.12em] text-fg3">{g}</div>
              {visible.filter((n) => n.group === g).map((n) => (
                <a key={n.id} href={`#/${n.id}`} aria-current={page.id === n.id ? 'page' : undefined}
                  className={`nav-link ${page.id === n.id ? 'nav-active' : ''}`}><Icon name={n.icon} size={16} />{n.label}</a>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      {open && <div className="fixed inset-0 z-30 bg-black/50 lg:hidden" aria-hidden="true" onClick={() => setOpen(false)} />}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-line bg-ink-950 px-4 lg:px-8">
          <button ref={menuButton} className="btn btn-ghost !p-2 lg:hidden" onClick={() => setOpen(true)} aria-label="Open navigation"
            aria-expanded={open} aria-controls="app-navigation"><Icon name="menu" /></button>
          <nav aria-label="Breadcrumb" className="hidden min-w-0 items-center gap-2 text-[13px] text-fg3 sm:flex">
            <Icon name={page.icon} size={15} /><span>{page.group}</span><span aria-hidden="true">/</span>
            {param ? <a href={`#/${page.id}`} className="hover:text-fg">{page.label}</a> : <span className="text-fg" aria-current="page">{page.label}</span>}
            {param && <><span aria-hidden="true">/</span><span className="truncate text-fg" aria-current="page">Details</span></>}
          </nav>
          <div className="ml-auto flex min-w-0 items-center gap-2">
            {active.length > 1 ? (
              <select className="input !w-auto max-w-[45vw] !py-1.5 text-[13px]" aria-label="Switch organization" value={membership.organization.id}
                onChange={(e) => { selectOrganization(e.target.value); window.location.hash = '#/'; }}>
                {active.map((m) => <option key={m.organization.id} value={m.organization.id}>{m.organization.name}</option>)}
              </select>
            ) : <span className="hidden truncate text-[13px] text-fg2 md:inline">{membership.organization.name}</span>}
            {customerAccess && <a className="btn btn-ghost hidden text-[13px] md:inline-flex" href="#/portal">Customer portal</a>}
            {me.user.is_platform_admin && <a className="btn btn-ghost hidden text-[13px] md:inline-flex" href="#/platform">Platform admin</a>}
            <Badge tone="neutral">{membership.role_label}</Badge>
            <span className="hidden text-[13px] text-fg2 lg:inline" title={me.user.email}>{me.user.full_name}</span>
            <Button variant="ghost" icon="logout" aria-label="Sign out" onClick={() => void logout()}><span className="hidden sm:inline">Sign out</span></Button>
          </div>
        </header>
        {route !== 'my-runs' && <ConnectionBanner />}
        <main id="main-content" tabIndex={-1} className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-6 outline-none lg:px-8">{content}</main>
      </div>
    </div>
  );
}

/** Planner pages share the per-organization planner store, its loading state and the optimise action. */
function PlannerFrame({ page }: { page: NavItem }) {
  const { state, result, loading, loadError, refresh, optimise, running } = useApp();
  const { can } = useAuth();
  if (loading) return <Spinner label="Loading planner data" />;
  if (loadError || !state) {
    return <div className="max-w-xl"><Notice tone="bad" title="Cannot load planner data">{loadError ?? 'Unknown error'}</Notice>
      <div className="mt-3"><Button icon="refresh" onClick={() => void refresh()}>Try again</Button></div></div>;
  }
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-end gap-3">
        {result && <span className="flex items-center gap-2 text-xs text-fg3"><Icon name="clock" size={13} />Last run {result.ran_at}
          {result.stale ? <Badge tone="warn">data changed</Badge> : <Badge tone="good">up to date</Badge>}</span>}
        {can('planning.manage') && <Button variant="primary" icon="zap" busy={running} onClick={() => void optimise()}>Run optimisation</Button>}
      </div>
      <div key={page.id} className="rise"><Suspense fallback={<Loading />}>{page.el()}</Suspense></div>
    </>
  );
}
