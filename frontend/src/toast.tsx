// Application-wide toast notifications (shared by the planner and the operations screens).
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { Icon } from './icons';

export type ToastTone = 'good' | 'bad' | 'info';
interface Toast { id: number; message: string; tone: ToastTone }

const ToastCtx = createContext<((message: string, tone?: ToastTone) => void) | null>(null);

export function useToast() {
  const fn = useContext(ToastCtx);
  if (!fn) throw new Error('useToast must be used inside ToastProvider');
  return fn;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);
  const toast = useCallback((message: string, tone: ToastTone = 'info') => {
    const id = nextId.current++;
    setToasts((t) => [...t, { id, message, tone }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), tone === 'bad' ? 7000 : 3800);
  }, []);
  const value = useMemo(() => toast, [toast]);
  return (
    <ToastCtx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast rise pointer-events-auto toast-${t.tone}`}>
            <Icon name={t.tone === 'good' ? 'check' : t.tone === 'bad' ? 'alert' : 'info'} size={16} className="mt-0.5" />
            <span className="text-[13px]">{t.message}</span>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}
