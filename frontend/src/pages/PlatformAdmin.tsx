// Platform administration (Phase 15): organization metadata and aggregates only.
// Business content requires an owner-issued, audited support-access grant.
import { api, errorMessage } from '../api';
import { Badge, Button, Card, DataTable, PageHeader } from '../components/ui';
import { fmtDateTime, label } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

interface OrgRow { id: string; name: string; status: string; created_at: string; active_members: number; plan: string | null;
  subscription_status: string | null; usage_this_month: Record<string, number>; active_api_keys: number; active_webhooks: number }

export function PlatformAdminPage() {
  const toast = useToast();
  const orgs = useResource<{ items: OrgRow[] }>('/api/v1/platform/overview?limit=200');
  const events = useResource<{ items: { id: string; action: string; organization_id: string | null; created_at: string }[] }>('/api/v1/platform/security-events?limit=50');
  const metrics = useResource<{ http: { requests: Record<string, number>; uptime_s: number }; queue: Record<string, number> }>('/api/v1/platform/metrics');
  const setStatus = async (id: string, status: string) => {
    try { await api.patch(`/api/v1/platform/organizations/${id}/subscription`, { status }); toast('Subscription updated', 'good'); orgs.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <main className="mx-auto max-w-[1400px] px-4 py-6 lg:px-8" id="main-content">
      <PageHeader title="Platform administration" subtitle="Metadata and aggregates only. Customer business data needs an organization's support-access grant." actions={<a className="btn btn-secondary" href="#/">Back to workspace</a>} />
      <div className="space-y-4">
        <Loadable state={metrics} label="Loading metrics">{(m) => (
          <Card title="Service health"><div className="flex flex-wrap gap-2 text-[13px]">
            {Object.entries(m.http.requests).map(([k, v]) => <Badge key={k} tone={k === '5xx' && v > 0 ? 'bad' : 'neutral'}>{k}: {v}</Badge>)}
            {Object.entries(m.queue ?? {}).map(([k, v]) => <Badge key={k} tone={(k === 'dead_letter' || k === 'stale_running') && v > 0 ? 'warn' : 'neutral'}>{label(k)}: {v}</Badge>)}
          </div></Card>)}
        </Loadable>
        <Loadable state={orgs} label="Loading organizations">{(o) => (
          <Card title="Organizations" pad={false}>
            <DataTable caption="Organizations" captionHidden rows={o.items} rowKey={(r) => r.id} columns={[
              { key: 'n', header: 'Organization', render: (r) => <b>{r.name}</b> },
              { key: 'p', header: 'Plan', render: (r) => r.plan ?? 'Legacy' },
              { key: 's', header: 'Subscription', render: (r) => <Badge tone={r.subscription_status === 'active' || r.subscription_status === 'trialing' ? 'good' : 'warn'}>{label(r.subscription_status ?? 'none')}</Badge> },
              { key: 'm', header: 'Members', numeric: true, render: (r) => r.active_members },
              { key: 'u', header: 'Shipments (month)', numeric: true, render: (r) => r.usage_this_month.shipments },
              { key: 'c', header: 'Created', render: (r) => fmtDateTime(r.created_at) },
              { key: 'a', header: '', render: (r) => r.subscription_status === 'suspended'
                ? <Button variant="ghost" onClick={() => void setStatus(r.id, 'active')}>Reactivate</Button>
                : <Button variant="ghost" onClick={() => { if (window.confirm(`Suspend ${r.name}? Their data stays readable.`)) void setStatus(r.id, 'suspended'); }}>Suspend</Button> },
            ]} />
          </Card>)}
        </Loadable>
        <Loadable state={events} label="Loading security events">{(e) => (
          <Card title="Security & abuse review" pad={false}>
            <DataTable caption="Security events" captionHidden rows={e.items} rowKey={(r) => r.id} columns={[
              { key: 'w', header: 'When', render: (r) => fmtDateTime(r.created_at) },
              { key: 'a', header: 'Event', render: (r) => r.action },
              { key: 'o', header: 'Organization', render: (r) => <span className="font-mono text-xs">{r.organization_id ?? '-'}</span> },
            ]} />
          </Card>)}
        </Loadable>
      </div>
    </main>
  );
}
