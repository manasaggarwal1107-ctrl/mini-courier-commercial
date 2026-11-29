import { createRoot } from 'react-dom/client';
import { App } from './App';
import { AuthProvider } from './auth';
import { ToastProvider } from './toast';

createRoot(document.getElementById('root')!).render(<ToastProvider><AuthProvider><App /></AuthProvider></ToastProvider>);

// PWA shell caching (Phase 14). Only on secure origins (https or localhost); API data is never cached.
if ('serviceWorker' in navigator && window.isSecureContext && !navigator.webdriver) {
  window.addEventListener('load', () => { void navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => undefined); });
}
