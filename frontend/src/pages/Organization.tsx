// Organization settings, members, invitations, roles, audit log and the signed-in user's account.
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage, fieldErrors, inviteDeliveryMessage, orgPath } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, Empty, Modal, Notice, PageHeader, Spinner, Tabs } from '../components/ui';
import { ErrorState, SelectInput, TextInput, fmtDateTime, label } from '../components/ops';
import type { AuditEvent, Invitation, Member, Organization, Page, RoleInfo } from '../opsTypes';
import { useToast } from '../toast';
import { CreateOrganizationPage } from './AuthPages';

type Tab = 'settings' | 'members' | 'roles' | 'audit' | 'account';

export function OrganizationPage() {
  const { can } = useAuth();
  const tabs: { id: Tab; label: string }[] = [
    { id: 'settings', label: 'Settings' },
    ...(can('members.view') ? [{ id: 'members' as Tab, label: 'Members' }] : []),
    { id: 'roles', label: 'Roles' },
    ...(can('organization.manage') ? [{ id: 'audit' as Tab, label: 'Audit log' }] : []),
    { id: 'account', label: 'My account' },
  ];
  const [tab, setTab] = useState<Tab>('settings');
  return (
    <>
      <PageHeader title="Organization" subtitle="Company details, team access and your own account." />
      <div className="mb-4 overflow-x-auto"><Tabs tabs={tabs} value={tab} onChange={setTab} /></div>
      {tab === 'settings' && <SettingsTab />}
      {tab === 'members' && <MembersTab />}
      {tab === 'roles' && <RolesTab />}
      {tab === 'audit' && <AuditTab />}
      {tab === 'account' && <AccountTab />}
    </>
  );
}

function SettingsTab() {
  const { can, reload } = useAuth();
  const toast = useToast();
  const [org, setOrg] = useState<Organization | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [creating, setCreating] = useState(false);
  useEffect(() => {
    api.get<{ organization: Organization }>(orgPath()).then(({ organization: o }) => {
      setOrg(o);
      setForm({ name: o.name, slug: o.slug, contact_email: o.contact_email ?? '', contact_phone: o.contact_phone ?? '', country_code: o.country_code ?? '',
        timezone: o.timezone, default_currency: o.settings.default_currency ?? 'INR', default_service_type: o.settings.default_service_type ?? 'standard' });
    }).catch((e) => setError(errorMessage(e)));
  }, []);
  if (!org) return error ? <ErrorState message={error} /> : <Spinner />;
  const manage = can('organization.manage');
  const set = (k: string) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
      <Card title="Company details" className="xl:col-span-2">
        <form className="grid grid-cols-1 gap-3 sm:grid-cols-2" noValidate onSubmit={async (e) => {
          e.preventDefault(); setBusy(true); setError(null);
          const body = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v === '' ? null : v]));
          try { const r = await api.patch<{ organization: Organization }>(orgPath(), body); setOrg(r.organization); await reload(); toast('Organization updated', 'good'); }
          catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
        }}>
          {error && <div className="sm:col-span-2"><Notice tone="bad">{error}</Notice></div>}
          <fieldset disabled={!manage} className="contents">
            <TextInput label="Name" value={form.name} onChange={set('name')} error={errors.name} />
            <TextInput label="URL name" value={form.slug} onChange={set('slug')} error={errors.slug} />
            <TextInput label="Contact email" type="email" value={form.contact_email} onChange={set('contact_email')} error={errors.contact_email} />
            <TextInput label="Contact phone" value={form.contact_phone} onChange={set('contact_phone')} error={errors.contact_phone} />
            <TextInput label="Country (ISO code)" maxLength={2} value={form.country_code} onChange={set('country_code')} error={errors.country_code} />
            <TextInput label="Time zone" value={form.timezone} onChange={set('timezone')} error={errors.timezone} />
            <TextInput label="Default currency" maxLength={3} value={form.default_currency} onChange={set('default_currency')} error={errors.default_currency} />
            <SelectInput label="Default service" value={form.default_service_type} options={['standard', 'express', 'same_day', 'economy']} onChange={set('default_service_type')} />
          </fieldset>
          {manage ? <div className="sm:col-span-2"><Button type="submit" variant="primary" busy={busy}>Save changes</Button></div>
            : <p className="text-xs text-fg3 sm:col-span-2">Only organization owners and administrators can change these details.</p>}
        </form>
      </Card>
      <Card title="Other organizations" subtitle="You can belong to several companies and switch between them from the header.">
        <Button icon="plus" onClick={() => setCreating(true)}>Create another organization</Button>
      </Card>
      {creating && <Modal title="Create organization" onClose={() => setCreating(false)}><CreateOrganizationPage embedded /></Modal>}
    </div>
  );
}

function MembersTab() {
  const { can, me, membership } = useAuth();
  const toast = useToast();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invites, setInvites] = useState<Invitation[]>([]);
  const [roles, setRoles] = useState<RoleInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [inviting, setInviting] = useState(false);
  const manage = can('members.manage');
  const load = useCallback(async () => {
    try {
      const [m, r] = await Promise.all([api.get<Page<Member>>(orgPath('/members?limit=200')), api.get<{ roles: RoleInfo[] }>(orgPath('/roles'))]);
      setMembers(m.items); setRoles(r.roles); setError(null);
      if (manage) setInvites((await api.get<{ items: Invitation[] }>(orgPath('/invitations'))).items);
    } catch (e) { setError(errorMessage(e)); }
  }, [manage]);
  useEffect(() => { void load(); }, [load]);
  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!members) return <Spinner />;
  // The server enforces these rules; the UI only offers roles the current user may grant.
  const myPerms = new Set(membership?.permissions ?? []);
  const grantable = roles.filter((r) => r.role === 'owner' ? myPerms.has('organization.ownership') : r.permissions.every((p) => myPerms.has(p)));
  const changeRole = async (m: Member, role: string) => {
    try { await api.patch(orgPath(`/members/${m.membership_id}`), { role }); toast(`${m.user.full_name} is now ${label(role).toLowerCase()}`, 'good'); await load(); }
    catch (e) { toast(errorMessage(e), 'bad'); await load(); }
  };
  const revoke = async (m: Member) => {
    if (!window.confirm(`Remove ${m.user.full_name} from this organization? They lose access immediately.`)) return;
    try { await api.del(orgPath(`/members/${m.membership_id}`)); toast('Member removed', 'good'); await load(); } catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <div className="space-y-4">
      <Card title="Members" subtitle={`${members.length} active member(s)`} pad={false} actions={manage && <Button variant="primary" icon="send" onClick={() => setInviting(true)}>Invite member</Button>}>
        <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
          <thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Joined</th>{manage && <th />}</tr></thead>
          <tbody>{members.map((m) => {
            const self = m.user.id === me?.user.id;
            return (
              <tr key={m.membership_id}>
                <td className="font-medium">{m.user.full_name}{self && <span className="ml-2"><Badge tone="info">you</Badge></span>}</td>
                <td>{m.user.email}</td>
                <td>{manage && !self ? (
                  <select className="input !w-auto !py-1 text-xs" aria-label={`Role for ${m.user.full_name}`} value={m.role} onChange={(e) => void changeRole(m, e.target.value)}>
                    {!grantable.some((r) => r.role === m.role) && <option value={m.role}>{m.role_label}</option>}
                    {grantable.map((r) => <option key={r.role} value={r.role}>{r.label}</option>)}
                  </select>) : m.role_label}</td>
                <td>{fmtDateTime(m.joined_at)}</td>
                {manage && <td className="text-right">{!self && <Button variant="ghost" icon="trash" aria-label={`Remove ${m.user.full_name}`} onClick={() => void revoke(m)} />}</td>}
              </tr>
            );
          })}</tbody>
        </table></div>
      </Card>
      {manage && (
        <Card title="Invitations" pad={false}>
          {invites.length === 0 ? <Empty icon="send" title="No invitations sent" /> : (
            <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
              <thead><tr><th>Email</th><th>Role</th><th>State</th><th>Expires</th><th /></tr></thead>
              <tbody>{invites.map((i) => (
                <tr key={i.id}><td>{i.email}</td><td>{i.role_label}</td>
                  <td><Badge tone={i.state === 'pending' ? 'info' : i.state === 'accepted' ? 'good' : 'neutral'}>{label(i.state)}</Badge></td>
                  <td>{fmtDateTime(i.expires_at)}</td>
                  <td className="text-right">{i.state === 'pending' && <Button variant="ghost" onClick={async () => {
                    try { await api.del(orgPath(`/invitations/${i.id}`)); await load(); } catch (e) { toast(errorMessage(e), 'bad'); }
                  }}>Revoke</Button>}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      )}
      {inviting && <InviteModal roles={grantable} onClose={() => setInviting(false)} onDone={load} />}
    </div>
  );
}

function InviteModal({ roles, onClose, onDone }: { roles: RoleInfo[]; onClose: () => void; onDone: () => void }) {
  const [email, setEmail] = useState('');
  const [role, setRole] = useState(roles.find((r) => r.role === 'dispatcher')?.role ?? roles[roles.length - 1]?.role ?? 'viewer');
  const [result, setResult] = useState<{ accept_path?: string; email_delivery: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const link = result?.accept_path ? `${window.location.origin}${result.accept_path}` : '';
  return (
    <Modal title="Invite a team member" onClose={onClose}>
      {result ? (
        <div className="space-y-3">
          <Notice tone={result.email_delivery === 'failed' ? 'bad' : 'good'} title="Invitation created">{link ? 'Email delivery is not configured, so share this one-time link with the invitee yourself. It is shown only once.' : `${inviteDeliveryMessage(result.email_delivery)} (${email}).`}</Notice>
          {link && <div className="break-all rounded-lg border border-line bg-ink-900 p-3 font-mono text-xs">{link}</div>}
          <div className="flex justify-end gap-2">{link && <Button icon="file" onClick={() => void navigator.clipboard?.writeText(link)}>Copy link</Button>}<Button variant="primary" onClick={onClose}>Done</Button></div>
        </div>
      ) : (
        <form className="space-y-3" noValidate onSubmit={async (e) => {
          e.preventDefault(); setBusy(true); setError(null);
          try { setResult(await api.post(orgPath('/invitations'), { email, role })); onDone(); } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
        }}>
          {error && <Notice tone="bad">{error}</Notice>}
          <TextInput label="Email address" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <SelectInput label="Role" value={role} onChange={(e) => setRole(e.target.value)} options={roles.map((r) => ({ value: r.role, label: r.label }))} />
          <p className="text-xs text-fg3">The invitee must sign in with this email address to accept. Invitations expire after 7 days.</p>
          <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" busy={busy}>Create invitation</Button></div>
        </form>
      )}
    </Modal>
  );
}

function RolesTab() {
  const [data, setData] = useState<{ roles: RoleInfo[]; permissions: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.get<{ roles: RoleInfo[]; permissions: string[] }>(orgPath('/roles')).then(setData).catch((e) => setError(errorMessage(e))); }, []);
  if (error) return <ErrorState message={error} />;
  if (!data) return <Spinner />;
  return (
    <Card title="Role permissions" subtitle="Enforced by the server on every request. This table is read-only." pad={false}>
      <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
        <thead><tr><th>Permission</th>{data.roles.map((r) => <th key={r.role} className="text-center">{r.label}</th>)}</tr></thead>
        <tbody>{data.permissions.map((p) => (
          <tr key={p}><td className="font-mono text-xs">{p}</td>{data.roles.map((r) => (
            <td key={r.role} className="text-center">{r.permissions.includes(p) ? <span className="text-good" aria-label="allowed">✓</span> : <span className="text-fg3" aria-label="not allowed">·</span>}</td>
          ))}</tr>
        ))}</tbody>
      </table></div>
    </Card>
  );
}

function AuditTab() {
  const [data, setData] = useState<Page<AuditEvent> | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.get<Page<AuditEvent>>(orgPath('/audit-events?limit=100')).then(setData).catch((e) => setError(errorMessage(e))); }, []);
  if (error) return <ErrorState message={error} />;
  if (!data) return <Spinner />;
  return (
    <Card title="Audit log" subtitle={`Most recent ${data.items.length} of ${data.pagination.total} security-relevant events.`} pad={false}>
      {data.items.length === 0 ? <Empty icon="shield" title="No events" /> : (
        <div className="table-scroll" role="region" aria-label="Data table" tabIndex={0}><table className="tbl">
          <thead><tr><th>When</th><th>Action</th><th>Actor</th><th>Target</th></tr></thead>
          <tbody>{data.items.map((e) => (
            <tr key={e.id}><td>{fmtDateTime(e.created_at)}</td><td className="font-mono text-xs">{e.action}</td><td>{e.actor_email ?? 'system'}</td><td>{e.target_type ?? '-'}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Card>
  );
}

function AccountTab() {
  const { me, reload, logout, membership } = useAuth();
  const toast = useToast();
  const [name, setName] = useState(me?.user.full_name ?? '');
  const [pw, setPw] = useState({ current_password: '', new_password: '' });
  const [pwError, setPwError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  if (!me) return null;
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card title="Profile">
        <p className="mb-3 text-[13px] text-fg2">{me.user.email} {me.user.email_verified ? <Badge tone="good">verified</Badge> : <Badge tone="warn">not verified</Badge>}</p>
        {!me.user.email_verified && <div className="mb-3"><Button busy={busy === 'verify'} onClick={async () => {
          setBusy('verify');
          try { const r = await api.post<{ email_delivery: string }>('/api/v1/auth/email/resend'); toast(r.email_delivery === 'configured' ? 'Verification email sent' : r.email_delivery === 'dev_outbox' ? 'Verification email written to the local development outbox (not sent)' : 'Email delivery is not configured on this server', r.email_delivery === 'configured' ? 'good' : 'info'); }
          catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(null); }
        }}>Resend verification email</Button></div>}
        <form className="flex items-end gap-2" onSubmit={async (e) => {
          e.preventDefault(); setBusy('name');
          try { await api.patch('/api/v1/auth/me', { full_name: name }); await reload(); toast('Name updated', 'good'); } catch (err) { toast(errorMessage(err), 'bad'); } finally { setBusy(null); }
        }}>
          <div className="flex-1"><TextInput label="Full name" value={name} onChange={(e) => setName(e.target.value)} /></div>
          <Button type="submit" busy={busy === 'name'}>Save</Button>
        </form>
        <p className="mt-4 text-xs text-fg3">Role in this organization: {membership?.role_label}</p>
      </Card>
      <Card title="Security">
        <form className="space-y-3" noValidate onSubmit={async (e) => {
          e.preventDefault(); setBusy('pw'); setPwError(null);
          try { await api.post('/api/v1/auth/password/change', pw); setPw({ current_password: '', new_password: '' }); toast('Password changed. Other sessions were signed out.', 'good'); }
          catch (err) { setPwError(errorMessage(err)); } finally { setBusy(null); }
        }}>
          {pwError && <Notice tone="bad">{pwError}</Notice>}
          <TextInput label="Current password" type="password" autoComplete="current-password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} />
          <TextInput label="New password" type="password" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} hint="At least 12 characters." />
          <Button type="submit" busy={busy === 'pw'}>Change password</Button>
        </form>
        <div className="mt-5 border-t border-line pt-4">
          <Button variant="danger" icon="logout" busy={busy === 'all'} onClick={async () => {
            setBusy('all');
            try { await api.post('/api/v1/auth/logout-all'); } catch { /* signing out locally regardless */ } finally { await logout(); }
          }}>Sign out of all devices</Button>
        </div>
      </Card>
    </div>
  );
}
