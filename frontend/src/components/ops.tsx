// Building blocks shared by the operations screens (shipments, fleet, dispatch, organization).
import { useEffect, useState, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from 'react';
import { Badge, Button, Field, Notice } from './ui';
import type { Address } from '../opsTypes';

type Tone = 'neutral' | 'good' | 'warn' | 'bad' | 'info';

export const label = (s: string | null | undefined) => (s ? s.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : '-');

const SHIPMENT_TONES: Record<string, Tone> = {
  draft: 'neutral', created: 'info', awaiting_pickup: 'info', picked_up: 'info', at_facility: 'info', in_transit: 'info',
  out_for_delivery: 'warn', delivered: 'good', delivery_failed: 'bad', returned: 'neutral', cancelled: 'neutral',
};
const DISPATCH_TONES: Record<string, Tone> = {
  draft: 'neutral', planned: 'info', assigned: 'info', ready: 'warn', in_progress: 'warn', completed: 'good', cancelled: 'neutral',
};
const AVAILABILITY_TONES: Record<string, Tone> = {
  available: 'good', assigned: 'info', on_duty: 'warn', in_use: 'warn', off_duty: 'neutral', unavailable: 'bad',
};

export const ShipmentStatusBadge = ({ status }: { status: string }) => <Badge tone={SHIPMENT_TONES[status] ?? 'neutral'}>{label(status)}</Badge>;
export const DispatchStatusBadge = ({ status }: { status: string }) => <Badge tone={DISPATCH_TONES[status] ?? 'neutral'}>{label(status)}</Badge>;
export const AvailabilityBadge = ({ value }: { value: string }) => <Badge tone={AVAILABILITY_TONES[value] ?? 'neutral'}>{label(value)}</Badge>;

export const fmtDateTime = (iso: string | null | undefined): string => {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
};

export const fmtMoney = (minor: number | null | undefined, currency: string): string => {
  if (minor === null || minor === undefined) return '-';
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(minor / 100); } catch { return `${(minor / 100).toFixed(2)} ${currency}`; }
};

/** Parse a major-unit amount typed by a user into integer minor units without floating-point drift. */
export function toMinor(value: string): number | null {
  const v = value.trim();
  if (!v) return null;
  if (!/^\d+(\.\d{1,2})?$/.test(v)) return NaN;
  const [whole, frac = ''] = v.split('.');
  return Number(whole) * 100 + Number((frac + '00').slice(0, 2));
}

/** `datetime-local` value -> ISO string with the browser's offset (server stores UTC). */
export const localToIso = (v: string): string | null => (v ? new Date(v).toISOString() : null);
export const isoToLocal = (iso: string | null | undefined): string => {
  if (!iso) return '';
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

export function TextInput({ label: text, error, hint, ...rest }: InputHTMLAttributes<HTMLInputElement> & { label: string; error?: string; hint?: string }) {
  return <Field label={text} error={error} hint={hint}>{(id, invalid) => <input id={id} className="input" aria-invalid={invalid} {...rest} />}</Field>;
}

export function SelectInput({ label: text, error, options, ...rest }: SelectHTMLAttributes<HTMLSelectElement> & { label: string; error?: string; options: (string | { value: string; label: string })[] }) {
  return (
    <Field label={text} error={error}>{(id, invalid) => (
      <select id={id} className="input" aria-invalid={invalid} {...rest}>
        {options.map((o) => typeof o === 'string' ? <option key={o} value={o}>{label(o)}</option> : <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    )}</Field>
  );
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit) return total ? <div className="px-4 py-3 text-xs text-fg3">{total} result{total === 1 ? '' : 's'}</div> : null;
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.ceil(total / limit);
  return (
    <nav className="flex items-center justify-between gap-3 px-4 py-3 text-xs text-fg3" aria-label="Pagination">
      <span>{offset + 1}-{Math.min(offset + limit, total)} of {total}</span>
      <div className="flex items-center gap-2">
        <Button variant="ghost" icon="prev" disabled={page <= 1} onClick={() => onChange(Math.max(0, offset - limit))}>Previous</Button>
        <span>Page {page} / {pages}</span>
        <Button variant="ghost" icon="next" disabled={page >= pages} onClick={() => onChange(offset + limit)}>Next</Button>
      </div>
    </nav>
  );
}

export function DateInput(props: InputHTMLAttributes<HTMLInputElement> & { label: string; error?: string; hint?: string }) {
  return <TextInput type="date" {...props} />;
}

export function ErrorState({ message, onRetry, title = 'Could not load this data' }: { message: string; onRetry?: () => void; title?: string }) {
  return (
    <div className="max-w-xl">
      <Notice tone="bad" title={title}>{message}</Notice>
      {onRetry && <div className="mt-3"><Button icon="refresh" onClick={onRetry}>Try again</Button></div>}
    </div>
  );
}

export const emptyAddress = (): Address => ({ contact_name: '', company: '', phone: '', email: '', line1: '', line2: '', city: '', region: '', postal_code: '', country_code: 'IN', latitude: null, longitude: null });

/** Strip empty optional strings so the API receives null/absent instead of "" for optional fields. */
export function cleanAddress(a: Address): Address {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(a)) out[k] = v === '' ? null : v;
  return out as unknown as Address;
}

export function AddressFields({ title, value, onChange, errors, prefix }: { title: string; value: Address; onChange: (a: Address) => void; errors: Record<string, string>; prefix: string }) {
  const set = (k: keyof Address) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  const err = (k: string) => errors[`${prefix}.${k}`];
  const [coords, setCoords] = useState(value.latitude != null ? `${value.latitude}, ${value.longitude}` : '');
  useEffect(() => { setCoords(value.latitude != null ? `${value.latitude}, ${value.longitude}` : ''); }, [value.latitude, value.longitude]);
  return (
    <fieldset className="rounded-xl border border-line p-4">
      <legend className="px-1 text-[13px] font-semibold">{title}</legend>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <TextInput label="Contact name" required value={value.contact_name} onChange={set('contact_name')} error={err('contact_name')} />
        <TextInput label="Company (optional)" value={value.company ?? ''} onChange={set('company')} />
        <TextInput label="Phone" type="tel" value={value.phone ?? ''} onChange={set('phone')} error={err('phone')} />
        <TextInput label="Email (optional)" type="email" value={value.email ?? ''} onChange={set('email')} error={err('email')} />
        <div className="sm:col-span-2"><TextInput label="Address line 1" required value={value.line1} onChange={set('line1')} error={err('line1')} /></div>
        <div className="sm:col-span-2"><TextInput label="Address line 2 (optional)" value={value.line2 ?? ''} onChange={set('line2')} /></div>
        <TextInput label="City" required value={value.city} onChange={set('city')} error={err('city')} />
        <TextInput label="State / region" value={value.region ?? ''} onChange={set('region')} />
        <TextInput label="Postal code" value={value.postal_code ?? ''} onChange={set('postal_code')} error={err('postal_code')} />
        <TextInput label="Country (ISO code)" required maxLength={2} value={value.country_code} onChange={(e) => onChange({ ...value, country_code: e.target.value.toUpperCase() })} error={err('country_code')} />
        <div className="sm:col-span-2">
          <TextInput label="Coordinates (optional, lat, lng)" placeholder="28.4595, 77.0266" value={coords}
            hint="Only enter verified coordinates; nothing is geocoded automatically."
            error={err('latitude') ?? err('longitude') ?? errors[prefix]}
            onChange={(e) => {
              setCoords(e.target.value);
              const parts = e.target.value.split(',').map((p) => p.trim());
              const [lat, lng] = parts.map(Number);
              if (!e.target.value.trim()) onChange({ ...value, latitude: null, longitude: null });
              else if (parts.length === 2 && parts.every((p) => p !== '') && Number.isFinite(lat) && Number.isFinite(lng)) onChange({ ...value, latitude: lat, longitude: lng });
            }} />
        </div>
      </div>
    </fieldset>
  );
}

export function KeyValue({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
      {items.map(([k, v]) => (
        <div key={k} className="min-w-0"><dt className="text-[11px] uppercase tracking-wider text-fg3">{k}</dt><dd className="mt-0.5 break-words text-[13.5px]">{v ?? '-'}</dd></div>
      ))}
    </dl>
  );
}

/** Hash routing: "#/shipments/<id>?x=y" -> { segments: ['shipments', '<id>'], params }. */
export function parseHash(hash: string): { segments: string[]; params: URLSearchParams } {
  const raw = hash.replace(/^#\/?/, '');
  const [path, query = ''] = raw.split('?');
  return { segments: path.split('/').filter(Boolean), params: new URLSearchParams(query) };
}

export function useHashRoute() {
  const [route, setRoute] = useState(() => parseHash(window.location.hash));
  useEffect(() => {
    const on = () => { setRoute(parseHash(window.location.hash)); window.scrollTo(0, 0); };
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}

export const navigate = (path: string) => { window.location.hash = `#/${path.replace(/^\//, '')}`; };
