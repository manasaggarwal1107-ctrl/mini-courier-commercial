// Planner state for the selected organization: parcels, road network, settings and latest optimisation result.
// Mounted per organization (keyed by organization id) so tenants never share cached planner data.
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { api, errorMessage } from './api';
import { useToast, type ToastTone } from './toast';
import type { AppState, Result } from './types';

interface Ctx {
  state: AppState | null;
  result: Result | null;
  loading: boolean;
  loadError: string | null;
  refresh: () => Promise<void>;
  optimise: (body?: { capacity?: number; depot?: string }) => Promise<Result | null>;
  toast: (message: string, tone?: ToastTone) => void;
  running: boolean;
}

const AppCtx = createContext<Ctx | null>(null);

export function useApp(): Ctx {
  const c = useContext(AppCtx);
  if (!c) throw new Error('useApp must be used inside AppProvider');
  return c;
}

export function AppProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AppState | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const toast = useToast();

  const refresh = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([api.get<AppState>('/api/state'), api.get<{ result: Result | null }>('/api/result')]);
      setState(s); setResult(r.result); setLoadError(null);
    } catch (e) {
      setLoadError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  const optimise = useCallback(async (body: { capacity?: number; depot?: string } = {}) => {
    setRunning(true);
    try {
      const r = await api.post<Result>('/api/optimise', body);
      await refresh();
      toast(r.status === 'optimised' ? 'Optimisation complete' : 'Optimisation finished with warnings', r.status === 'optimised' ? 'good' : 'info');
      return r;
    } catch (e) {
      toast(errorMessage(e), 'bad');
      return null;
    } finally {
      setRunning(false);
    }
  }, [refresh, toast]);

  useEffect(() => { void refresh(); }, [refresh]);

  const value = useMemo(() => ({ state, result, loading, loadError, refresh, optimise, toast, running }),
    [state, result, loading, loadError, refresh, optimise, toast, running]);

  return <AppCtx.Provider value={value}>{children}</AppCtx.Provider>;
}
