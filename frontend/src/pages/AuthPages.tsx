// Sign in, registration, password recovery, email verification, invitations and organization onboarding.
import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { api, errorMessage, fieldErrors } from '../api';
import { useAuth } from '../auth';
import { Button, Notice, Spinner } from '../components/ui';
import { TextInput, navigate } from '../components/ops';
import { Icon } from '../icons';
import type { Me, Membership } from '../opsTypes';

function Shell({ title, subtitle, children }: { title: string; subtitle?: string; children: ReactNode }) {
  return (
    <main className="grid min-h-full place-items-center px-4 py-10">
      <div className="w-full max-w-md">
        <div className="mb-6 flex items-center gap-2.5">
          <span className="grid h-9 w-9 place-items-center rounded-lg bg-gradient-to-br from-accent to-electric text-ink-950"><Icon name="truck" size={18} /></span>
          <div className="leading-tight"><div className="text-[15px] font-semibold">Mini Courier</div><div className="text-[11px] text-fg3">Logistics operations platform</div></div>
        </div>
        <section className="card p-6">
          <h1 className="text-[20px] font-semibold tracking-tight">{title}</h1>
          {subtitle && <p className="mt-1 text-[13px] text-fg2">{subtitle}</p>}
          <div className="mt-5">{children}</div>
        </section>
      </div>
    </main>
  );
}

export function LoginPage() {
  const { setSession } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setError(null);
    try { setSession(await api.post<Me>('/api/v1/auth/login', { email, password })); }
    catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
  };
  return (
    <Shell title="Sign in" subtitle="Access your organization's shipments, fleet and dispatch.">
      <form className="space-y-4" onSubmit={submit} noValidate>
        {error && <Notice tone="bad">{error}</Notice>}
        <TextInput label="Email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <TextInput label="Password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <Button variant="primary" type="submit" busy={busy} className="w-full justify-center">Sign in</Button>
      </form>
      <div className="mt-5 flex flex-wrap justify-between gap-2 text-[13px]">
        <a className="text-accent hover:underline" href="#/register">Create an account</a>
        <a className="text-fg2 hover:underline" href="#/forgot-password">Forgot password?</a>
      </div>
    </Shell>
  );
}

export function RegisterPage() {
  const { setSession } = useAuth();
  const [form, setForm] = useState({ full_name: '', email: '', password: '', organization_name: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const local: Record<string, string> = {};
    if (form.password.length < 12) local.password = 'Use at least 12 characters';
    if (!form.full_name.trim()) local.full_name = 'Enter your name';
    setErrors(local);
    if (Object.keys(local).length) return;
    setBusy(true); setError(null);
    try {
      const body = { ...form, organization_name: form.organization_name.trim() || undefined };
      setSession(await api.post<Me>('/api/v1/auth/register', body));
      navigate('shipments');
    } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
  };
  return (
    <Shell title="Create your account" subtitle="Set up your courier company. You become its owner and can invite your team.">
      <form className="space-y-4" onSubmit={submit} noValidate>
        {error && <Notice tone="bad">{error}</Notice>}
        <TextInput label="Full name" autoComplete="name" required value={form.full_name} onChange={set('full_name')} error={errors.full_name} />
        <TextInput label="Work email" type="email" autoComplete="email" required value={form.email} onChange={set('email')} error={errors.email} />
        <TextInput label="Password" type="password" autoComplete="new-password" required value={form.password} onChange={set('password')} error={errors.password} hint="At least 12 characters. A passphrase works well." />
        <TextInput label="Company name" value={form.organization_name} onChange={set('organization_name')} error={errors.organization_name}
          hint="Leave blank if you are joining an existing organization by invitation." />
        <Button variant="primary" type="submit" busy={busy} className="w-full justify-center">Create account</Button>
      </form>
      <p className="mt-5 text-[13px] text-fg2">Already registered? <a className="text-accent hover:underline" href="#/login">Sign in</a></p>
    </Shell>
  );
}

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('');
  const [result, setResult] = useState<{ message: string; email_delivery: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Shell title="Reset your password" subtitle="We'll email a single-use reset link if an account exists.">
      {result ? (
        <div className="space-y-3">
          <Notice tone="good">{result.message}</Notice>
          {result.email_delivery === 'not_configured' && <Notice tone="warn" title="Email delivery is not configured">This deployment has no SMTP server configured, so reset emails cannot be sent. Ask your administrator.</Notice>}
          {result.email_delivery === 'dev_outbox' && <Notice tone="info" title="Local development outbox">This development server does not send email. If the account exists, the reset link was written to the local outbox folder.</Notice>}
          <a className="text-[13px] text-accent hover:underline" href="#/login">Back to sign in</a>
        </div>
      ) : (
        <form className="space-y-4" noValidate onSubmit={async (e) => {
          e.preventDefault(); setBusy(true); setError(null);
          try { setResult(await api.post('/api/v1/auth/password/forgot', { email })); } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
        }}>
          {error && <Notice tone="bad">{error}</Notice>}
          <TextInput label="Email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <Button variant="primary" type="submit" busy={busy} className="w-full justify-center">Send reset link</Button>
          <a className="block text-[13px] text-fg2 hover:underline" href="#/login">Back to sign in</a>
        </form>
      )}
    </Shell>
  );
}

export function ResetPasswordPage({ token }: { token: string }) {
  const [password, setPassword] = useState('');
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Shell title="Choose a new password">
      {done ? <div className="space-y-3"><Notice tone="good">Password updated. All existing sessions were signed out.</Notice><a className="text-[13px] text-accent hover:underline" href="#/login">Sign in</a></div> : (
        <form className="space-y-4" noValidate onSubmit={async (e) => {
          e.preventDefault(); setBusy(true); setError(null);
          try { await api.post('/api/v1/auth/password/reset', { token, new_password: password }); setDone(true); } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
        }}>
          {!token && <Notice tone="bad">This reset link is incomplete.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
          <TextInput label="New password" type="password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} hint="At least 12 characters." />
          <Button variant="primary" type="submit" busy={busy} disabled={!token} className="w-full justify-center">Update password</Button>
        </form>
      )}
    </Shell>
  );
}

export function VerifyEmailPage({ token }: { token: string }) {
  const { reload, status } = useAuth();
  const [state, setState] = useState<'working' | 'done' | 'error'>('working');
  const [error, setError] = useState('');
  useEffect(() => {
    api.post('/api/v1/auth/email/verify', { token }).then(() => { setState('done'); void reload(); })
      .catch((e) => { setError(errorMessage(e)); setState('error'); });
  }, [token, reload]);
  return (
    <Shell title="Email verification">
      {state === 'working' ? <Spinner label="Verifying" /> : state === 'done' ? <Notice tone="good">Your email address is verified.</Notice> : <Notice tone="bad">{error}</Notice>}
      <a className="mt-4 block text-[13px] text-accent hover:underline" href={status === 'authenticated' ? '#/shipments' : '#/login'}>Continue</a>
    </Shell>
  );
}

export function AcceptInvitePage({ token }: { token: string }) {
  const { status, me, reload, selectOrganization } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (status !== 'authenticated') {
    return (
      <Shell title="You've been invited" subtitle="Sign in or create an account with the email address the invitation was sent to, then open the invitation link again.">
        <div className="flex gap-3"><a className="btn btn-primary" href="#/login">Sign in</a><a className="btn btn-secondary" href="#/register">Create account</a></div>
      </Shell>
    );
  }
  return (
    <Shell title="Join organization" subtitle={`Accept this invitation as ${me?.user.email}.`}>
      {error && <div className="mb-4"><Notice tone="bad">{error}</Notice></div>}
      <Button variant="primary" busy={busy} onClick={async () => {
        setBusy(true); setError(null);
        try {
          const r = await api.post<{ membership: Membership }>('/api/v1/invitations/accept', { token });
          await reload();
          selectOrganization(r.membership.organization.id);
          navigate('shipments');
        } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
      }}>Accept invitation</Button>
    </Shell>
  );
}

export function CreateOrganizationPage({ embedded = false }: { embedded?: boolean }) {
  const { reload, selectOrganization, logout, me } = useAuth();
  const [form, setForm] = useState({ name: '', slug: '', timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', country_code: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const body = (
    <form className="space-y-4" noValidate onSubmit={async (e) => {
      e.preventDefault(); setBusy(true); setError(null);
      try {
        const r = await api.post<{ organization: { id: string } }>('/api/v1/organizations',
          { name: form.name, slug: form.slug || undefined, timezone: form.timezone, country_code: form.country_code || undefined });
        await reload();
        selectOrganization(r.organization.id);
        navigate('shipments');
      } catch (err) { setErrors(fieldErrors(err)); setError(errorMessage(err)); } finally { setBusy(false); }
    }}>
      {error && <Notice tone="bad">{error}</Notice>}
      <TextInput label="Organization name" required value={form.name} onChange={set('name')} error={errors.name} />
      <TextInput label="URL name (optional)" value={form.slug} onChange={set('slug')} error={errors.slug} hint="Lowercase letters, digits and hyphens. Generated from the name if left blank." />
      <div className="grid grid-cols-2 gap-3">
        <TextInput label="Time zone" value={form.timezone} onChange={set('timezone')} error={errors.timezone} />
        <TextInput label="Country (ISO code)" maxLength={2} value={form.country_code} onChange={set('country_code')} error={errors.country_code} />
      </div>
      <Button variant="primary" type="submit" busy={busy}>Create organization</Button>
    </form>
  );
  if (embedded) return body;
  return (
    <Shell title="Set up your organization" subtitle={`Signed in as ${me?.user.email}. Create your courier company, or ask an administrator to invite you to theirs.`}>
      {body}
      <button className="mt-5 text-[13px] text-fg3 hover:underline" onClick={() => void logout()}>Sign out</button>
    </Shell>
  );
}
