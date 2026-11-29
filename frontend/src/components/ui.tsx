// Reusable interface primitives: buttons, cards, badges, form fields, modal, tabs, notices.
import { useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react';
import type React from 'react';
import { downloadFile, errorMessage } from '../api';
import { Icon, type IconName } from '../icons';

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger';

export function Button({ variant = 'secondary', icon, busy, children, className = '', ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; icon?: IconName; busy?: boolean }) {
  return (
    <button type="button" {...rest} disabled={rest.disabled || busy} className={`btn btn-${variant} ${className}`}>
      {busy ? <Icon name="refresh" className="spin" /> : icon ? <Icon name={icon} /> : null}
      {children}
    </button>
  );
}

export function Card({ title, subtitle, actions, children, className = '', pad = true }:
  { title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="flex items-start justify-between gap-3 px-5 pt-4">
          <div className="min-w-0">
            <h3 className="text-[13.5px] font-semibold text-fg">{title}</h3>
            {subtitle && <p className="mt-0.5 text-xs text-fg3">{subtitle}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={pad ? 'px-5 pb-5 pt-3' : ''}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-[22px] font-semibold tracking-tight text-fg">{title}</h1>
        {subtitle && <p className="mt-1 max-w-3xl text-[13px] text-fg2">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

type Tone = 'neutral' | 'good' | 'warn' | 'bad' | 'info';
export function Badge({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Kpi({ label, value, sub, icon, tone }: { label: string; value: ReactNode; sub?: ReactNode; icon: IconName; tone?: Tone }) {
  return (
    <div className="card p-4">
      <div className="flex items-center justify-between text-fg3">
        <span className="text-[11.5px] font-medium uppercase tracking-wider">{label}</span>
        <span className={`kpi-icon kpi-${tone ?? 'info'}`}><Icon name={icon} size={15} /></span>
      </div>
      <div className="mt-2 text-[26px] font-semibold leading-none tracking-tight text-fg tabular-nums">{value}</div>
      {sub && <div className="mt-2 text-xs text-fg3">{sub}</div>}
    </div>
  );
}

export function Meter({ percent, tone = 'accent', label }: { percent: number; tone?: 'accent' | 'warn'; label?: string }) {
  const p = Math.max(0, Math.min(100, percent));
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-ink-700" role="progressbar" aria-label={label ?? 'Progress'}
      aria-valuenow={Math.round(p)} aria-valuemin={0} aria-valuemax={100}>
      <div className={`h-full rounded-full transition-all duration-500 ${tone === 'warn' ? 'bg-warn' : 'bg-accent'}`} style={{ width: `${p}%` }} />
    </div>
  );
}

export function Field({ label, error, hint, children }: { label: string; error?: string; hint?: string; children: (id: string, invalid: boolean) => ReactNode }) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-xs font-medium text-fg2">{label}</label>
      {children(id, !!error)}
      {error ? <p className="mt-1 text-xs text-bad" role="alert">{error}</p> : hint ? <p className="mt-1 text-xs text-fg3">{hint}</p> : null}
    </div>
  );
}

export function Notice({ tone = 'info', title, children }: { tone?: 'info' | 'warn' | 'bad' | 'good'; title?: string; children?: ReactNode }) {
  const icon: IconName = tone === 'good' ? 'check' : tone === 'info' ? 'info' : 'alert';
  return (
    <div className={`notice notice-${tone}`} role={tone === 'bad' ? 'alert' : 'status'}>
      <Icon name={icon} size={16} className="mt-0.5" />
      <div className="min-w-0 text-[13px]">{title && <div className="font-semibold">{title}</div>}{children && <div className="text-fg2">{children}</div>}</div>
    </div>
  );
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Traps Tab focus inside ``ref`` while mounted, closes on Escape and restores focus to the opener. */
function useFocusTrap(ref: React.RefObject<HTMLElement | null>, onClose: () => void) {
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const node = ref.current;
    const first = node?.querySelector<HTMLElement>('[data-autofocus]') ?? node?.querySelector<HTMLElement>(FOCUSABLE);
    (first ?? node)?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
      if (e.key !== 'Tab' || !node) return;
      const items = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.offsetParent !== null);
      if (items.length === 0) { e.preventDefault(); return; }
      const [a, b] = [items[0], items[items.length - 1]];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); b.focus(); }
      else if (!e.shiftKey && document.activeElement === b) { e.preventDefault(); a.focus(); }
    };
    document.addEventListener('keydown', onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
      opener?.focus?.();
    };
  }, [ref, onClose]);
}

/** Accessible modal dialog: labelled, focus-trapped, Escape/overlay close, focus restored on close. */
export function Modal({ title, onClose, children, width = 'max-w-lg', description }:
  { title: string; onClose: () => void; children: ReactNode; width?: string; description?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descId = useId();
  useFocusTrap(ref, onClose);
  return (
    <div className="overlay flex items-start justify-center overflow-y-auto p-4 pt-[8vh]"
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} tabIndex={-1} className={`dialog rise w-full ${width}`} role="dialog" aria-modal="true"
        aria-labelledby={titleId} aria-describedby={description ? descId : undefined}>
        <header className="flex items-center justify-between border-b border-line px-5 py-3.5">
          <h2 id={titleId} className="text-[15px] font-semibold">{title}</h2>
          <button className="btn btn-ghost !p-1.5" onClick={onClose} aria-label="Close dialog"><Icon name="x" /></button>
        </header>
        {description && <p id={descId} className="px-5 pt-3 text-[13px] text-fg2">{description}</p>}
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

/** Side drawer for detail views and filters (same accessibility contract as Modal). */
export function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useFocusTrap(ref, onClose);
  return (
    <>
      <div className="overlay" onMouseDown={onClose} aria-hidden="true" />
      <div ref={ref} tabIndex={-1} className="drawer" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <header className="sticky top-0 flex items-center justify-between border-b border-line bg-ink-850 px-5 py-3.5">
          <h2 id={titleId} className="text-[15px] font-semibold">{title}</h2>
          <button className="btn btn-ghost !p-1.5" onClick={onClose} aria-label="Close panel"><Icon name="x" /></button>
        </header>
        <div className="p-5">{children}</div>
      </div>
    </>
  );
}

/** WAI-ARIA tabs: roving tabindex, Arrow/Home/End keys. Pass ``idBase`` to link panels via aria-controls. */
export function Tabs<T extends string>({ tabs, value, onChange, label = 'Sections', idBase }:
  { tabs: { id: T; label: string }[]; value: T; onChange: (v: T) => void; label?: string; idBase?: string }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const move = (index: number) => {
    const next = (index + tabs.length) % tabs.length;
    onChange(tabs[next].id);
    refs.current[next]?.focus();
  };
  return (
    <div className="inline-flex max-w-full gap-1 overflow-x-auto rounded-lg border border-line bg-ink-900 p-1" role="tablist" aria-label={label}>
      {tabs.map((t, i) => (
        <button key={t.id} ref={(el) => { refs.current[i] = el; }} role="tab" id={idBase ? `${idBase}-tab-${t.id}` : undefined}
          aria-controls={idBase ? `${idBase}-panel-${t.id}` : undefined}
          aria-selected={value === t.id} tabIndex={value === t.id ? 0 : -1} onClick={() => onChange(t.id)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowRight') { e.preventDefault(); move(i + 1); }
            else if (e.key === 'ArrowLeft') { e.preventDefault(); move(i - 1); }
            else if (e.key === 'Home') { e.preventDefault(); move(0); }
            else if (e.key === 'End') { e.preventDefault(); move(tabs.length - 1); }
          }}
          className={`rounded-md px-3 py-1.5 text-[13px] font-medium transition-colors ${value === t.id ? 'bg-ink-600 text-fg' : 'text-fg3 hover:text-fg'}`}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

/** Lightweight tooltip for icon-only controls; the text is also the accessible description. */
export function Tooltip({ text, children }: { text: string; children: ReactNode }) {
  const [shown, setShown] = useState(false);
  const id = useId();
  return (
    <span className="relative inline-flex" onMouseEnter={() => setShown(true)} onMouseLeave={() => setShown(false)}
      onFocus={() => setShown(true)} onBlur={() => setShown(false)} aria-describedby={id}>
      {children}
      <span id={id} role="tooltip" className={shown ? 'tooltip' : 'sr-only'}>{text}</span>
    </span>
  );
}

export function Skeleton({ rows = 3, label = 'Loading' }: { rows?: number; label?: string }) {
  return (
    <div role="status" aria-label={label} className="space-y-2 p-4">
      {Array.from({ length: rows }, (_, i) => <div key={i} className="skeleton h-4" style={{ width: `${90 - i * 12}%` }} />)}
      <span className="sr-only">{label}</span>
    </div>
  );
}

/** Accessible data table: caption, column headers with scope, keyboard-scrollable region, empty state. */
export function DataTable<T>({ caption, columns, rows, rowKey, empty, captionHidden = false }: {
  caption: string; rows: T[]; rowKey: (row: T) => string; empty?: ReactNode; captionHidden?: boolean;
  columns: { key: string; header: string; render: (row: T) => ReactNode; numeric?: boolean }[];
}) {
  if (rows.length === 0) return <>{empty ?? <Empty icon="info" title="Nothing to show yet" />}</>;
  return (
    <div className="table-scroll" role="region" aria-label={caption} tabIndex={0}>
      <table className="tbl">
        <caption className={captionHidden ? 'sr-only' : undefined}>{caption}</caption>
        <thead><tr>{columns.map((c) => <th key={c.key} scope="col" className={c.numeric ? 'num' : undefined}>{c.header}</th>)}</tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={rowKey(r)}>{columns.map((c) => <td key={c.key} className={c.numeric ? 'num' : undefined}>{c.render(r)}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function Breadcrumbs({ items }: { items: { label: string; href?: string }[] }) {
  return (
    <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-[13px] text-fg3">
      <ol className="flex min-w-0 items-center gap-1.5">
        {items.map((item, i) => (
          <li key={`${item.label}-${i}`} className="flex min-w-0 items-center gap-1.5">
            {i > 0 && <span aria-hidden="true">/</span>}
            {item.href && i < items.length - 1
              ? <a className="truncate hover:text-fg" href={item.href}>{item.label}</a>
              : <span className="truncate text-fg" aria-current={i === items.length - 1 ? 'page' : undefined}>{item.label}</span>}
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** Network status for screens used on unreliable mobile connections. */
export function useOnline(): boolean {
  const [online, setOnline] = useState(typeof navigator === 'undefined' ? true : navigator.onLine);
  useEffect(() => {
    const on = () => setOnline(true), off = () => setOnline(false);
    window.addEventListener('online', on); window.addEventListener('offline', off);
    return () => { window.removeEventListener('online', on); window.removeEventListener('offline', off); };
  }, []);
  return online;
}

export function ConnectionBanner({ pending = 0 }: { pending?: number }) {
  const online = useOnline();
  if (online && pending === 0) return null;
  return (
    <div className="connection-banner" role="status" aria-live="polite">
      <span className="status-dot" aria-hidden="true" />
      {online ? `Back online - ${pending} queued update${pending === 1 ? '' : 's'} waiting to sync`
        : `You are offline${pending ? ` - ${pending} update${pending === 1 ? '' : 's'} queued on this device` : ''}. Changes sync when the connection returns.`}
    </div>
  );
}

export function Empty({ icon, title, children }: { icon: IconName; title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-4 py-10 text-center">
      <span className="grid h-10 w-10 place-items-center rounded-full bg-ink-700 text-fg3"><Icon name={icon} size={18} /></span>
      <div className="text-sm font-medium text-fg">{title}</div>
      {children && <div className="max-w-sm text-xs text-fg3">{children}</div>}
    </div>
  );
}

export function Spinner({ label = 'Loading' }: { label?: string }) {
  return <div className="flex items-center gap-2 p-6 text-sm text-fg3"><Icon name="refresh" className="spin" />{label}</div>;
}

export const Stat = ({ label, value }: { label: string; value: ReactNode }) => (
  <div><div className="text-[11px] uppercase tracking-wider text-fg3">{label}</div><div className="mt-0.5 text-[15px] font-semibold tabular-nums">{value}</div></div>
);

export function PriorityBadge({ p }: { p: number }) {
  const tone: Tone = p >= 5 ? 'bad' : p === 4 ? 'warn' : p === 3 ? 'info' : 'neutral';
  return <Badge tone={tone}>P{p}</Badge>;
}

export function StatusBadge({ status }: { status: string }) {
  const tone: Tone = status === 'pending' ? 'info' : status === 'delivered' ? 'good' : 'neutral';
  return <Badge tone={tone}>{status}</Badge>;
}

/** Authenticated download (session cookie + organization header), with inline error feedback. */
export function DownloadButton({ path, filename, children, disabled }: { path: string; filename: string; children: ReactNode; disabled?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <span className="inline-flex flex-col">
      <Button icon="download" busy={busy} disabled={disabled} onClick={async () => {
        setBusy(true); setError(null);
        try { await downloadFile(path, filename); } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
      }}>{children}</Button>
      {error && <span className="mt-1 text-xs text-bad" role="alert">{error}</span>}
    </span>
  );
}
