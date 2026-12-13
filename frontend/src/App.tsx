import { Routes, Route, NavLink, Link, Navigate, useLocation } from 'react-router-dom';
import { Upload, Table2, BarChart3, Download, Shield, Activity, BookOpen } from 'lucide-react';
import { lazy, Suspense, useEffect, useState, type ComponentType, type ReactNode } from 'react';
import Brand from './components/Brand';
import UserMenu from './components/UserMenu';
import NotificationBell from './components/NotificationBell';
import ThemeToggle from './components/ThemeToggle';
import ProtectedRoute from './components/ProtectedRoute';
import OntologyIcon from './components/icons/OntologyIcon';
import SquaresBackdrop from './components/SquaresBackdrop';
import type { GuestExitTarget } from './components/GuestExitDialog';
import { LoadingBlock } from './components/ui/Feedback';
import { useAuth } from './context/AuthContext';
import { useGuestLifetime } from './hooks/queries';
import { routeTitle } from './lib/routeTitle';
import type { Role } from './api/types';

// Eager: login entry page. Lazy: secondary auth & feature routes (code-split).
import LoginPage from './pages/LoginPage';
const loadRegisterPage = () => import('./pages/RegisterPage');
const loadVerifyEmailPage = () => import('./pages/VerifyEmailPage');
const loadForgotPasswordPage = () => import('./pages/ForgotPasswordPage');
const loadResetPasswordPage = () => import('./pages/ResetPasswordPage');
const loadUploadPage = () => import('./pages/UploadPage');
const loadMappingReview = () => import('./pages/MappingReview');
const loadOntologyReview = () => import('./pages/OntologyReview');
const loadQualityDashboard = () => import('./pages/QualityDashboard');
const loadExportPage = () => import('./pages/ExportPage');
const loadProfilePage = () => import('./pages/ProfilePage');
const loadAdminPage = () => import('./pages/AdminPage');
const loadActivityPage = () => import('./pages/ActivityPage');
const loadAboutPage = () => import('./pages/AboutPage');
const loadGuidePage = () => import('./pages/GuidePage');

const RegisterPage = lazy(loadRegisterPage);
const VerifyEmailPage = lazy(loadVerifyEmailPage);
const ForgotPasswordPage = lazy(loadForgotPasswordPage);
const ResetPasswordPage = lazy(loadResetPasswordPage);
const UploadPage = lazy(loadUploadPage);
const MappingReview = lazy(loadMappingReview);
const OntologyReview = lazy(loadOntologyReview);
const QualityDashboard = lazy(loadQualityDashboard);
const ExportPage = lazy(loadExportPage);
const ProfilePage = lazy(loadProfilePage);
const AdminPage = lazy(loadAdminPage);
const ActivityPage = lazy(loadActivityPage);
const AboutPage = lazy(loadAboutPage);
const GuidePage = lazy(loadGuidePage);
const GuestExitDialog = lazy(() => import('./components/GuestExitDialog'));

const ROUTE_PREFETCH: Record<string, () => Promise<unknown>> = {
  '/upload': loadUploadPage,
  '/review': loadMappingReview,
  '/ontology': loadOntologyReview,
  '/quality': loadQualityDashboard,
  '/export': loadExportPage,
  '/admin': loadAdminPage,
  '/activity': loadActivityPage,
  '/guide': loadGuidePage,
  '/about': loadAboutPage,
};

function prefetchRoute(path: string) {
  ROUTE_PREFETCH[path]?.();
}

const ADMIN_ROUTES = new Set(['/admin', '/activity']);

/** Load the code of every tab this user can open once the browser is idle, so
 *  the first click on a tab doesn't wait for the network (after a release most
 *  chunk names change, so returning visitors start cold too). One tab at a time,
 *  in nav order, so on a slow link the next tab doesn't share bandwidth with all
 *  the others. Skipped on Save-Data or a 2G connection, as Chrome Labs'
 *  quicklink does; hover and focus still prefetch then. */
function prefetchRoutesWhenIdle(isAdmin: boolean) {
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } })
    .connection;
  if (connection?.saveData || connection?.effectiveType?.includes('2g')) return;
  const run = async () => {
    for (const path of Object.keys(ROUTE_PREFETCH)) {
      if (isAdmin || !ADMIN_ROUTES.has(path)) await ROUTE_PREFETCH[path]().catch(() => undefined);
    }
  };
  if ('requestIdleCallback' in window) window.requestIdleCallback(() => void run(), { timeout: 3000 });
  else setTimeout(() => void run(), 1500);
}

const NAV_ITEMS: {
  to: string;
  icon: ComponentType<{ className?: string }>;
  label: string;
  end: boolean;
  minRole?: Role;
}[] = [
  { to: '/upload', icon: Upload, label: 'Upload', end: false, minRole: 'curator' },
  { to: '/review', icon: Table2, label: 'Schema', end: false },
  { to: '/ontology', icon: OntologyIcon, label: 'Ontology', end: false },
  { to: '/quality', icon: BarChart3, label: 'Quality', end: false },
  { to: '/export', icon: Download, label: 'Export', end: false },
];

function TopNav({ onLeaveGuest }: { onLeaveGuest: (target: GuestExitTarget) => void }) {
  const { hasRole, isGuest } = useAuth();
  const visibleNav = NAV_ITEMS.filter((i) => hasRole(i.minRole ?? 'curator'));
  const isAdmin = hasRole('admin');
  return (
    <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/85 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/85">
      <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-2 px-3 sm:h-16 sm:px-4 lg:gap-3 lg:px-5 xl:px-8">
        <Brand />

        <nav
          aria-label="Primary"
          className="hidden min-w-0 items-center gap-0.5 lg:flex xl:gap-1"
        >
          {visibleNav.map(({ to, icon: Icon, label, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              onMouseEnter={() => prefetchRoute(to)}
              onFocus={() => prefetchRoute(to)}
              className={({ isActive }) =>
                `relative flex items-center gap-1 whitespace-nowrap rounded-xl px-2 py-1.5 text-[13px] font-medium transition xl:gap-1.5 xl:px-3 xl:py-2 xl:text-sm ${
                  isActive
                    ? 'text-primary-700 dark:text-primary-300'
                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100'
                }`
              }
            >
              {({ isActive }) => (
                <>
                  {isActive && (
                    <span className="absolute inset-0 rounded-xl bg-primary-50 dark:bg-primary-500/15" />
                  )}
                  <Icon className="relative h-4 w-4 shrink-0" />
                  <span className="relative">{label}</span>
                </>
              )}
            </NavLink>
          ))}
          {isAdmin && (
            <>
              <span aria-hidden className="mx-0.5 h-5 w-px bg-slate-200 dark:bg-slate-800" />
              <NavLink
                to="/admin"
                onMouseEnter={() => prefetchRoute('/admin')}
                onFocus={() => prefetchRoute('/admin')}
                className={({ isActive }) =>
                  `flex items-center gap-1 whitespace-nowrap rounded-xl px-2 py-1.5 text-[13px] font-medium transition xl:gap-1.5 xl:px-3 xl:py-2 xl:text-sm ${
                    isActive
                      ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300'
                      : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100'
                  }`
                }
              >
                <Shield className="h-4 w-4 shrink-0" />
                Admin
              </NavLink>
              <NavLink
                to="/activity"
                onMouseEnter={() => prefetchRoute('/activity')}
                onFocus={() => prefetchRoute('/activity')}
                className={({ isActive }) =>
                  `flex items-center gap-1 whitespace-nowrap rounded-xl px-2 py-1.5 text-[13px] font-medium transition xl:gap-1.5 xl:px-3 xl:py-2 xl:text-sm ${
                    isActive
                      ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300'
                      : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100'
                  }`
                }
              >
                <Activity className="h-4 w-4 shrink-0" />
                Activity
              </NavLink>
            </>
          )}
        </nav>

        <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
          <NavLink
            to="/guide"
            aria-label="How to use guide"
            title="How to use"
            onMouseEnter={() => prefetchRoute('/guide')}
            onFocus={() => prefetchRoute('/guide')}
            className={({ isActive }) =>
              `grid h-9 w-9 shrink-0 place-items-center rounded-xl border transition ${
                isActive
                  ? 'border-primary-200 bg-primary-50 text-primary-700 dark:border-primary-500/40 dark:bg-primary-500/15 dark:text-primary-300'
                  : 'border-slate-200 bg-white text-slate-600 shadow-2xs hover:bg-slate-50 hover:text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100'
              }`
            }
          >
            <BookOpen className="h-4 w-4" />
          </NavLink>
          <ThemeToggle />
          {isGuest ? (
            <>
              <button
                type="button"
                onClick={() => onLeaveGuest('/login')}
                className="whitespace-nowrap rounded-xl px-2 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-slate-100 hover:text-slate-900 sm:px-3 sm:py-2 sm:text-sm dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100"
              >
                Sign in
              </button>
              <button
                type="button"
                onClick={() => onLeaveGuest('/register')}
                className="hidden whitespace-nowrap rounded-xl bg-primary-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-primary-700 sm:inline-block sm:px-3.5 sm:py-2 sm:text-sm"
              >
                Create account
              </button>
            </>
          ) : (
            <>
              <NotificationBell />
              <UserMenu />
            </>
          )}
        </div>
      </div>

      {/* Tablet / mobile secondary tab strip (includes Admin & Activity when applicable).
          The sticky end fade shows that more tabs scroll in from the right. */}
      <nav
        aria-label="Mobile navigation"
        className="flex items-center gap-1 overflow-x-auto border-t border-slate-100 px-3 py-1.5 after:pointer-events-none after:sticky after:right-0 after:w-8 after:shrink-0 after:self-stretch after:bg-linear-to-l after:from-white lg:hidden dark:border-slate-800 dark:after:from-slate-900"
      >
        {visibleNav.map(({ to, icon: Icon, label, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              `flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                isActive ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300' : 'text-slate-600 dark:text-slate-300'
              }`
            }
          >
            <Icon className="h-3.5 w-3.5 shrink-0" />
            {label}
          </NavLink>
        ))}
        {isAdmin && (
          <>
            <NavLink
              to="/admin"
              className={({ isActive }) =>
                `flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                  isActive ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300' : 'text-slate-600 dark:text-slate-300'
                }`
              }
            >
              <Shield className="h-3.5 w-3.5 shrink-0" />
              Admin
            </NavLink>
            <NavLink
              to="/activity"
              className={({ isActive }) =>
                `flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                  isActive ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300' : 'text-slate-600 dark:text-slate-300'
                }`
              }
            >
              <Activity className="h-3.5 w-3.5 shrink-0" />
              Activity
            </NavLink>
          </>
        )}
      </nav>
    </header>
  );
}

function AppLayout({ children }: { children: ReactNode }) {
  const { isGuest, hasRole } = useAuth();
  const isAdmin = hasRole('admin');
  const guestLifetime = useGuestLifetime();
  const [guestExit, setGuestExit] = useState<GuestExitTarget | null>(null);
  useEffect(() => prefetchRoutesWhenIdle(isAdmin), [isAdmin]);
  return (
    <div className="relative flex min-h-screen flex-col overflow-x-clip">
      {/* Layered ambient background */}
      <div className="pointer-events-none fixed inset-0 -z-10 bg-slate-50 dark:bg-slate-950" />
      <div className="pointer-events-none fixed inset-0 -z-10 bg-mesh-primary" />
      <SquaresBackdrop className="fixed inset-0 -z-10" />

      <a
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById('main')?.focus();
        }}
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-lg focus:bg-white focus:px-3 focus:py-2 focus:text-sm focus:font-semibold focus:text-primary-700 focus:shadow-pop dark:focus:bg-slate-900 dark:focus:text-primary-300"
      >
        Skip to main content
      </a>
      <TopNav onLeaveGuest={setGuestExit} />
      {isGuest && (
        <div className="border-b border-slate-200/80 bg-slate-100/80 px-4 py-1 text-center text-xs text-slate-600 backdrop-blur-sm dark:border-slate-800 dark:bg-slate-900/80 dark:text-slate-300">
          {`Guest workspace: your studies are deleted ${guestLifetime} or when you leave guest mode. Download your exports first. To save future work, `}
          <button
            type="button"
            onClick={() => setGuestExit('/register')}
            className="font-semibold text-primary-600 hover:underline dark:text-primary-400"
          >
            create an account
          </button>
          {' or '}
          <button
            type="button"
            onClick={() => setGuestExit('/login')}
            className="font-semibold text-primary-600 hover:underline dark:text-primary-400"
          >
            sign in
          </button>
          .
        </div>
      )}
      {guestExit && (
        <Suspense fallback={null}>
          <GuestExitDialog target={guestExit} onStay={() => setGuestExit(null)} />
        </Suspense>
      )}
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-7xl flex-1 px-4 py-4 focus-visible:ring-0 focus-visible:ring-offset-0 sm:px-6 sm:py-5 lg:px-8">
        <Suspense fallback={<LoadingBlock />}>
          {children}
        </Suspense>
      </main>
      <footer className="z-30 border-t border-slate-200/80 bg-white/90 backdrop-blur-md sm:sticky sm:bottom-0 dark:border-slate-800/80 dark:bg-slate-900/90">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-2 text-xs text-slate-500 sm:px-6 lg:px-8 dark:text-slate-400">
          <span className="truncate">MetaHarmonizer · De-identified metadata only · Local server processing</span>
          <nav className="flex shrink-0 items-center gap-x-4">
            <Link to="/guide" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              How to use
            </Link>
            <Link to="/about" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              About &amp; Privacy
            </Link>
            <a
              href="https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main/LICENSE"
              target="_blank"
              rel="noreferrer"
              className="hidden transition hover:text-slate-900 sm:inline dark:hover:text-slate-100"
            >
              MIT License
            </a>
          </nav>
        </div>
      </footer>
    </div>
  );
}

/** Render a public page inside the app shell when signed in, or standalone when logged out. */
function MaybeShell({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth();
  if (isAuthenticated) {
    return <AppLayout>{children}</AppLayout>;
  }
  return <Suspense fallback={<LoadingBlock />}>{children}</Suspense>;
}

/** Wrap an authenticated, shell-rendered page. */
function Shell({ children, role }: { children: ReactNode; role?: 'admin' | 'curator' }) {
  return (
    <ProtectedRoute role={role}>
      <AppLayout>{children}</AppLayout>
    </ProtectedRoute>
  );
}

/** Redirect authenticated users away from login/register. */
function PublicOnly({ children }: { children: ReactNode }) {
  const { isAuthenticated, initializing } = useAuth();
  const location = useLocation();
  if (initializing) return null;
  if (isAuthenticated) {
    const from = (location.state as { from?: string } | null)?.from ?? '/';
    return <Navigate to={from} replace />;
  }
  return <>{children}</>;
}

export default function App() {
  const { pathname } = useLocation();
  useEffect(() => {
    document.title = routeTitle(pathname);
  }, [pathname]);

  return (
    <Routes>
      <Route path="/login" element={<PublicOnly><LoginPage /></PublicOnly>} />
      <Route path="/register" element={<PublicOnly><Suspense fallback={<LoadingBlock />}><RegisterPage /></Suspense></PublicOnly>} />
      <Route path="/verify" element={<Suspense fallback={<LoadingBlock />}><VerifyEmailPage /></Suspense>} />
      <Route path="/forgot" element={<PublicOnly><Suspense fallback={<LoadingBlock />}><ForgotPasswordPage /></Suspense></PublicOnly>} />
      <Route path="/reset" element={<Suspense fallback={<LoadingBlock />}><ResetPasswordPage /></Suspense>} />
      <Route path="/about" element={<MaybeShell><AboutPage /></MaybeShell>} />
      <Route path="/privacy" element={<Navigate to="/about" replace />} />
      <Route path="/guide" element={<MaybeShell><GuidePage /></MaybeShell>} />
      <Route path="/help" element={<Navigate to="/guide" replace />} />

      <Route path="/" element={<Navigate to="/upload" replace />} />
      <Route path="/upload" element={<Shell role="curator"><UploadPage /></Shell>} />
      <Route path="/review" element={<Shell><MappingReview /></Shell>} />
      <Route path="/review/:studyId" element={<Shell><MappingReview /></Shell>} />
      <Route path="/ontology" element={<Shell><OntologyReview /></Shell>} />
      <Route path="/ontology/:studyId" element={<Shell><OntologyReview /></Shell>} />
      <Route path="/quality" element={<Shell><QualityDashboard /></Shell>} />
      <Route path="/quality/:studyId" element={<Shell><QualityDashboard /></Shell>} />
      <Route path="/export" element={<Shell><ExportPage /></Shell>} />
      <Route path="/export/:studyId" element={<Shell><ExportPage /></Shell>} />
      <Route path="/profile" element={<Shell><ProfilePage /></Shell>} />
      <Route path="/admin" element={<Shell role="admin"><AdminPage /></Shell>} />
      <Route path="/activity" element={<Shell role="admin"><ActivityPage /></Shell>} />

      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
