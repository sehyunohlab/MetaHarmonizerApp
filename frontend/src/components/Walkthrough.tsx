/*
 * Guided feature showcase provider.
 *
 * Keeps the eager initial bundle lean by code-splitting the mock-preview slide
 * deck (`WalkthroughModal.tsx`) so it is downloaded only when opened.
 */
import {
  createContext,
  lazy,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useAuth } from '../context/AuthContext';

const WalkthroughModal = lazy(() => import('./WalkthroughModal'));

interface TourValue {
  /** Open the showcase on demand. */
  start: () => void;
}

const TourContext = createContext<TourValue | null>(null);
const SEEN_KEY = 'mh_tour_seen_v4';

export function TourProvider({ children }: { children: ReactNode }) {
  const { user, isGuest } = useAuth();
  const [open, setOpen] = useState(false);
  const [idx, setIdx] = useState(0);

  const start = useCallback(() => {
    setIdx(0);
    setOpen(true);
  }, []);

  const finish = useCallback(() => {
    setOpen(false);
    try {
      localStorage.setItem(SEEN_KEY, '1');
    } catch {
      /* ignore */
    }
  }, []);

  // Auto-open once for a newly-signed-in registered curator who hasn't seen it.
  // Ephemeral guest visitors go straight to the live Upload + Sample workspace.
  useEffect(() => {
    if (!user || isGuest) return;
    let seen = false;
    try {
      seen = localStorage.getItem(SEEN_KEY) === '1';
    } catch {
      seen = false;
    }
    if (!seen && user.role === 'curator') {
      setIdx(0);
      setOpen(true);
    }
  }, [user, isGuest]);

  const value = useMemo<TourValue>(() => ({ start }), [start]);

  return (
    <TourContext.Provider value={value}>
      {children}
      {open && (isGuest || !!user) && (
        <Suspense fallback={null}>
          <WalkthroughModal
            idx={idx}
            setIdx={setIdx}
            isGuest={isGuest}
            userRole={user?.role}
            finish={finish}
          />
        </Suspense>
      )}
    </TourContext.Provider>
  );
}

export function useTour(): TourValue {
  const ctx = useContext(TourContext);
  if (!ctx) throw new Error('useTour must be used inside <TourProvider>');
  return ctx;
}
