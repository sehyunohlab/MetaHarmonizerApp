import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MotionConfig } from 'framer-motion';
import { Toaster } from 'sonner';
import App from './App';
import { AuthProvider } from './context/AuthContext';
import { JobsProvider } from './context/JobsContext';
import { NotificationsProvider } from './context/NotificationsContext';
import { ThemeProvider, useTheme } from './context/ThemeContext';
import { TourProvider } from './components/Walkthrough';
import AppErrorBoundary from './components/AppErrorBoundary';
import './index.css';

// Apply the saved theme before first paint. Bundled (served from 'self'),
// so it satisfies the CSP that blocks inline <script> in index.html.
try {
  const saved = localStorage.getItem('theme');
  const dark = saved === 'dark';
  document.documentElement.classList.toggle('dark', dark);
} catch {
  /* ignore */
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      gcTime: 5 * 60_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

/** Toasts are for errors and warnings (toast.error, toast.warning): successful
 *  actions already show their result on screen. Raised above the sticky footer
 *  so they never cover the header or footer actions. */
function ErrorToaster() {
  const { theme } = useTheme();
  return (
    <Toaster
      theme={theme}
      position="bottom-right"
      offset={{ bottom: '4rem' }}
      mobileOffset={{ bottom: '4rem' }}
      richColors
      closeButton
    />
  );
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AppErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <ThemeProvider>
            <AuthProvider>
              <NotificationsProvider>
                <JobsProvider>
                  <TourProvider>
                    <MotionConfig reducedMotion="user">
                      <App />
                    </MotionConfig>
                  </TourProvider>
                </JobsProvider>
              </NotificationsProvider>
            </AuthProvider>
            <ErrorToaster />
          </ThemeProvider>
        </BrowserRouter>
      </QueryClientProvider>
    </AppErrorBoundary>
  </React.StrictMode>,
);
