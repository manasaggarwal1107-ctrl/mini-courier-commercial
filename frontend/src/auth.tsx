// Session and organization context. The server is the authority: this only mirrors
// /api/v1/auth/me so the UI can show the right screens and hide unusable controls.
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { api, setCurrentOrganization, setUnauthenticatedHandler } from './api';
import type { Me, Membership } from './opsTypes';

const ORG_KEY = 'mc.selectedOrganization';

interface AuthCtx {
  status: 'loading' | 'anonymous' | 'authenticated';
  me: Me | null;
  membership: Membership | null;
  can: (permission: string) => boolean;
  reload: () => Promise<Me | null>;
  setSession: (me: Me) => void;
  selectOrganization: (orgId: string) => void;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthCtx | null>(null);

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error('useAuth must be used inside AuthProvider');
  return c;
}

function readStoredOrg(): string | null {
  try { return localStorage.getItem(ORG_KEY); } catch { return null; }
}

function storeOrg(id: string | null) {
  try { if (id) localStorage.setItem(ORG_KEY, id); else localStorage.removeItem(ORG_KEY); } catch { /* storage unavailable */ }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthCtx['status']>('loading');
  const [me, setMe] = useState<Me | null>(null);
  const [orgId, setOrgId] = useState<string | null>(readStoredOrg());

  const apply = useCallback((next: Me | null) => {
    setMe(next);
    setStatus(next ? 'authenticated' : 'anonymous');
    if (!next) { setCurrentOrganization(null); return; }
    setOrgId((current) => {
      // Only ever select an organization the server says we are an active member of.
      const valid = next.memberships.find((m) => m.organization.id === current && m.organization.status === 'active')
        ?? next.memberships.find((m) => m.organization.status === 'active') ?? null;
      const id = valid?.organization.id ?? null;
      setCurrentOrganization(id);
      storeOrg(id);
      return id;
    });
  }, []);

  const reload = useCallback(async () => {
    try {
      const data = await api.get<Me>('/api/v1/auth/me');
      apply(data);
      return data;
    } catch {
      apply(null);
      return null;
    }
  }, [apply]);

  useEffect(() => {
    setUnauthenticatedHandler(() => apply(null));
    void (async () => {
      const data = await reload();
      if (!data) {
        // The short-lived access cookie may have expired: try the refresh token once.
        const refreshed = await api.post('/api/v1/auth/refresh').then(() => true).catch(() => false);
        if (refreshed) await reload();
      }
    })();
    return () => setUnauthenticatedHandler(null);
  }, [reload, apply]);

  const selectOrganization = useCallback((id: string) => {
    if (!me?.memberships.some((m) => m.organization.id === id)) return;
    setCurrentOrganization(id);
    storeOrg(id);
    setOrgId(id);
  }, [me]);

  const logout = useCallback(async () => {
    try { await api.post('/api/v1/auth/logout'); } finally { apply(null); }
  }, [apply]);

  const membership = me?.memberships.find((m) => m.organization.id === orgId) ?? null;
  const can = useCallback((p: string) => !!membership?.permissions.includes(p), [membership]);

  const value = useMemo(() => ({ status, me, membership, can, reload, setSession: apply, selectOrganization, logout }),
    [status, me, membership, can, reload, apply, selectOrganization, logout]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
