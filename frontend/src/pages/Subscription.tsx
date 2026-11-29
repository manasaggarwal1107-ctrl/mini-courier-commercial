// Plan, entitlements, usage and account administration (Phase 15).
import { useState } from 'react';
import { api, downloadFile, errorMessage, orgPath } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, DataTable, Meter, Modal, Notice, PageHeader } from '../components/ui';
import { TextInput, fmtDateTime, label } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

interface Usage { limit: string; used: number; allowed: number | null; warning: boolean; exceeded: boolean }
interface SubView { plan: { code: string; name: string }; status: string; effective_status: string; writes_allowed: boolean; reason: string | null;
  trial_ends_at: string | null; features: Record<string, boolean>; usage: Usage[]; current_period_end: string | null;
  cancel_at_period_end: boolean; pending_plan: string | null; payment_note: string }
interface PlanRow { code: string; name: string; price_note: string | null; limits: Record<string, number | null>; features: Record<string, boolean>; support_level: string }

export function SubscriptionPage() {
  const { can } = useAuth();
  const toast = useToast();
  const sub = useResource<SubView>(orgPath('/subscription'));
  const plans = useResource<{ items: PlanRow[] }>('/api/v1/plans');
  const [support, setSupport] = useState(false);
  const manage = can('subscription.manage');
  const choose = async (code: string) => {
    try { const r = await api.post<{ result: string }>(orgPath('/subscription/plan'), { plan_code: code });
      toast(r.result === 'applied' ? 'Plan changed' : 'Downgrade scheduled for the end of the period', 'good'); sub.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  const request = async (request_type: string) => {
    if (request_type === 'account_closure' && !window.confirm('Request closure of this organization account? Nothing is deleted until the operator processes the request.')) return;
    try { await api.post(orgPath('/requests'), { request_type }); toast('Request recorded', 'good'); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <>
      <PageHeader title="Plan & usage" subtitle="Your subscription, what it includes and how much of it you use." />
      <Loadable state={sub} label="Loading subscription">{(s) => (
        <div className="space-y-4">
          {!s.writes_allowed && <Notice tone="bad" title="New work is paused">{s.reason} Your existing data stays available and exportable.</Notice>}
          {s.writes_allowed && s.reason && <Notice tone="warn" title="Attention">{s.reason}</Notice>}
          <Notice tone="info">{s.payment_note}</Notice>
          <div className="grid gap-4 lg:grid-cols-3">
            <Card title="Current plan">
              <div className="text-2xl font-semibold">{s.plan.name}</div>
              <div className="mt-2 flex flex-wrap gap-2"><Badge tone={s.writes_allowed ? 'good' : 'bad'}>{label(s.effective_status)}</Badge>
                {s.pending_plan && <Badge tone="warn">Changes to {s.pending_plan} at period end</Badge>}</div>
              <p className="mt-3 text-[13px] text-fg3">{s.trial_ends_at ? `Trial ends ${fmtDateTime(s.trial_ends_at)}` : s.current_period_end ? `Period ends ${fmtDateTime(s.current_period_end)}` : ''}</p>
              {manage && !s.cancel_at_period_end && s.status === 'active' && <div className="mt-3"><Button variant="ghost" onClick={async () => { await api.post(orgPath('/subscription/cancel'), {}); sub.reload(); }}>Cancel at period end</Button></div>}
            </Card>
            <Card title="Usage this period" className="lg:col-span-2">
              <ul className="space-y-3">{s.usage.map((u) => (
                <li key={u.limit}>
                  <div className="flex justify-between text-[13px]"><span>{label(u.limit)}</span>
                    <span className={u.exceeded ? 'text-bad' : u.warning ? 'text-warn' : 'text-fg2'}>{u.used.toLocaleString()} / {u.allowed === null ? 'unlimited' : u.allowed.toLocaleString()}</span></div>
                  {u.allowed ? <div className="mt-1"><Meter label={`${label(u.limit)} used`} percent={(u.used / u.allowed) * 100} tone={u.warning ? 'warn' : 'accent'} /></div> : null}
                </li>))}</ul>
            </Card>
          </div>
          <Loadable state={plans} label="Loading plans">{(p) => (
            <Card title="Plans" subtitle="Plan concepts - prices are not yet approved and nothing is charged." pad={false}>
              <DataTable caption="Available plans" captionHidden rows={p.items} rowKey={(r) => r.code} columns={[
                { key: 'n', header: 'Plan', render: (r) => <b>{r.name}</b> },
                { key: 'u', header: 'Users', numeric: true, render: (r) => r.limits.users ?? 'Unlimited' },
                { key: 's', header: 'Shipments / month', numeric: true, render: (r) => r.limits.shipments_per_month?.toLocaleString() ?? 'Unlimited' },
                { key: 'f', header: 'Includes', render: (r) => <span className="whitespace-normal text-xs text-fg2">{Object.entries(r.features).filter(([, v]) => v).map(([k]) => label(k)).join(', ')}</span> },
                { key: 'a', header: '', render: (r) => manage && r.code !== s.plan.code ? <Button onClick={() => void choose(r.code)}>Choose</Button> : r.code === s.plan.code ? <Badge tone="info">Current</Badge> : null },
              ]} />
            </Card>)}
          </Loadable>
          {manage && <Card title="Account administration">
            <div className="flex flex-wrap gap-2">
              <Button icon="download" onClick={() => void downloadFile(orgPath('/data-export'), 'organization-export.json').catch((e) => toast(errorMessage(e), 'bad'))}>Export organization data</Button>
              <Button icon="shield" onClick={() => setSupport(true)}>Grant support access</Button>
              <Button variant="ghost" onClick={() => void request('data_export')}>Request full data export</Button>
              <Button variant="danger" onClick={() => void request('account_closure')}>Request account closure</Button>
            </div>
          </Card>}
          {support && <SupportModal onClose={() => setSupport(false)} />}
        </div>)}
      </Loadable>
    </>
  );
}

function SupportModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const [reason, setReason] = useState('');
  const [hours, setHours] = useState('24');
  return (
    <Modal title="Grant support access" onClose={onClose} description="Platform support staff get time-limited, read-only access to a minimal shipment list. Every access is recorded in your audit log.">
      <div className="space-y-3">
        <TextInput label="Reason (e.g. ticket number)" value={reason} onChange={(e) => setReason(e.target.value)} data-autofocus />
        <TextInput label="Hours (1-168)" type="number" min={1} max={168} value={hours} onChange={(e) => setHours(e.target.value)} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={reason.length < 5} onClick={async () => {
            try { await api.post(orgPath('/support-access'), { reason, hours: Number(hours) }); toast('Support access granted', 'good'); onClose(); }
            catch (e) { toast(errorMessage(e), 'bad'); }
          }}>Grant access</Button></div>
      </div>
    </Modal>
  );
}
