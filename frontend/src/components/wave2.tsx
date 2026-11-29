// Shared helpers for Wave 2 screens: data loading, formatting, comparison deltas and a coordinate plot.
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage } from '../api';
import { Badge, Spinner } from './ui';
import { ErrorState } from './ops';

/** GET a JSON resource; `reload` refetches. Optional polling interval (ms) for live screens. */
export function useResource<T>(path: string | null, pollMs?: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const live = useRef(true);
  const reload = useCallback(async () => {
    if (!path) return;
    setLoading(true);
    try { const d = await api.get<T>(path); if (live.current) { setData(d); setError(null); } }
    catch (e) { if (live.current) setError(errorMessage(e)); }
    finally { if (live.current) setLoading(false); }
  }, [path]);
  useEffect(() => { live.current = true; void reload(); return () => { live.current = false; }; }, [reload]);
  useEffect(() => {
    if (!pollMs) return;
    const t = window.setInterval(() => { if (document.visibilityState === 'visible') void reload(); }, pollMs);
    return () => window.clearInterval(t);
  }, [pollMs, reload]);
  return { data, error, loading, reload, setData };
}

/** Standard loading / error wrapper. */
export function Loadable<T>({ state, label, children }: { state: { data: T | null; error: string | null; reload: () => void }; label: string; children: (d: T) => ReactNode }) {
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <Spinner label={label} />;
  return <>{children(state.data)}</>;
}

export const km = (m: number | null | undefined) => (m === null || m === undefined ? '-' : `${(m / 1000).toFixed(1)} km`);
export function duration(s: number | null | undefined): string {
  if (s === null || s === undefined) return '-';
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}
export const pct = (v: number | null | undefined, digits = 1) => (v === null || v === undefined ? 'No data' : `${(v * 100).toFixed(digits)}%`);
export const num = (v: number | null | undefined, unit = '') => (v === null || v === undefined ? 'No data' : `${v.toLocaleString()}${unit}`);

export interface Change { current: number | null; previous: number | null; delta: number | null; change_pct: number | null }

/** Previous-period comparison. `goodWhenUp` decides the tone; null data shows nothing misleading. */
export function Delta({ c, goodWhenUp = true }: { c: Change; goodWhenUp?: boolean }) {
  if (c.change_pct === null || c.delta === null) {
    return <span className="text-xs text-fg3">{c.previous === null ? 'no prior data' : 'no comparison'}</span>;
  }
  const up = c.delta > 0;
  const tone = c.delta === 0 ? 'neutral' : up === goodWhenUp ? 'good' : 'bad';
  return <Badge tone={tone}>{up ? '▲' : c.delta < 0 ? '▼' : '■'} {Math.abs(c.change_pct).toFixed(1)}% vs previous</Badge>;
}

export interface PlotPoint { lat: number; lon: number; label: string; kind: 'depot' | 'pickup' | 'delivery' }
export interface PlotRoute { name: string; color: string; points: PlotPoint[] }

/**
 * Schematic plot of the recorded coordinates (equirectangular projection), with straight
 * segments in stop order. It is NOT a road map: no map provider is configured.
 */
export function RoutePlot({ depot, routes, height = 320 }: { depot: { lat: number; lon: number }; routes: PlotRoute[]; height?: number }) {
  const [hover, setHover] = useState<string | null>(null);
  const all = [depot, ...routes.flatMap((r) => r.points)];
  const lats = all.map((p) => p.lat), lons = all.map((p) => p.lon);
  const pad = 0.002;
  const minLat = Math.min(...lats) - pad, maxLat = Math.max(...lats) + pad;
  const minLon = Math.min(...lons) - pad, maxLon = Math.max(...lons) + pad;
  const W = 640, H = height, m = 18;
  const k = Math.cos(((minLat + maxLat) / 2) * Math.PI / 180);
  const sx = (W - 2 * m) / Math.max(1e-6, (maxLon - minLon) * k), sy = (H - 2 * m) / Math.max(1e-6, maxLat - minLat);
  const s = Math.min(sx, sy);
  const x = (lon: number) => m + (lon - minLon) * k * s, y = (lat: number) => H - m - (lat - minLat) * s;
  return (
    <figure>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full rounded-lg border border-line bg-ink-900/40" role="img"
        aria-label="Schematic plot of stop coordinates by route">
        {routes.map((r) => {
          const pts = [depot, ...r.points, depot];
          return <polyline key={r.name} fill="none" stroke={r.color} strokeWidth={2} strokeLinejoin="round"
            opacity={hover && hover !== r.name ? 0.25 : 0.9} points={pts.map((p) => `${x(p.lon)},${y(p.lat)}`).join(' ')} />;
        })}
        {routes.map((r) => r.points.map((p, i) => (
          <g key={`${r.name}-${i}`} onMouseEnter={() => setHover(r.name)} onMouseLeave={() => setHover(null)}>
            <circle cx={x(p.lon)} cy={y(p.lat)} r={10} fill="transparent" />
            {p.kind === 'pickup'
              ? <rect x={x(p.lon) - 4.5} y={y(p.lat) - 4.5} width={9} height={9} fill={r.color} stroke="var(--color-ink-950, #0b1220)" strokeWidth={2} />
              : <circle cx={x(p.lon)} cy={y(p.lat)} r={5} fill={r.color} stroke="var(--color-ink-950, #0b1220)" strokeWidth={2} />}
            <title>{`${r.name} · stop ${i + 1} · ${p.kind} · ${p.label}`}</title>
          </g>
        )))}
        <g><rect x={x(depot.lon) - 7} y={y(depot.lat) - 7} width={14} height={14} rx={3} fill="#e5e7eb" stroke="#111827" strokeWidth={2} /><title>Depot</title></g>
      </svg>
      <figcaption className="mt-2 flex flex-wrap items-center gap-3 text-xs text-fg3">
        {routes.map((r) => <span key={r.name} className="inline-flex items-center gap-1.5"><span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: r.color }} />{r.name}</span>)}
        <span>● delivery · ■ pickup · white square = depot</span>
        <span className="ml-auto">Schematic of recorded coordinates — straight lines, not roads.</span>
      </figcaption>
    </figure>
  );
}

// Fixed categorical order (never cycled past 8; extra routes fold to gray).
export const SERIES = ['var(--color-s1)', 'var(--color-s2)', 'var(--color-s3)', 'var(--color-s4)', 'var(--color-s5)',
  'var(--color-s6)', 'var(--color-s7)', 'var(--color-s8)'];
export const seriesColor = (i: number) => SERIES[i] ?? '#94a3b8';
