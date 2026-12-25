import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Clock,
  Cookie,
  Cpu,
  Database,
  ExternalLink,
  Globe,
  HardDrive,
  Laptop,
  Lock,
  Scale,
  Server,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  UserCheck,
} from 'lucide-react';
import { getServerConfig } from '../api/client';
import { getReadiness } from '../api/health';
import Brand from '../components/Brand';
import ThemeToggle from '../components/ThemeToggle';
import PageHeader from '../components/ui/PageHeader';
import { Card, CardBody } from '../components/ui/Card';
import { useAuth } from '../context/AuthContext';
import { knowledgeBaseStatus, type ServiceTone } from '../lib/serviceStatus';

const DOCS_BASE = 'https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main';

const KB_ICON_TONE: Record<ServiceTone, string> = {
  ok: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
  off: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
  error: 'bg-rose-50 text-rose-600 dark:bg-rose-500/15 dark:text-rose-300',
  unknown: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
};

const KB_BADGE_TONE: Record<ServiceTone, string> = {
  ok: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300',
  off: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
  error: 'bg-rose-50 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300',
  unknown: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
};

export default function AboutPage() {
  const { isAuthenticated } = useAuth();
  const { data: cfg } = useQuery({
    queryKey: ['server-config'],
    queryFn: getServerConfig,
  });
  const readiness = useQuery({
    queryKey: ['readiness'],
    queryFn: getReadiness,
    staleTime: 60_000,
    retry: false,
  });
  const kb = knowledgeBaseStatus(readiness.data?.checks.ontology_kb, readiness.isLoading);

  const nciEnabled = Boolean(cfg?.nci_evs_enabled);
  const llmEnabled = Boolean(cfg?.llm_enabled);
  const allLocal = !nciEnabled && !llmEnabled;
  const guestMb = cfg?.anonymous_max_upload_mb ?? 5;
  const guestRows = (cfg?.anonymous_max_upload_rows ?? 500).toLocaleString();
  const guestTtl = cfg?.anonymous_session_ttl_hours ?? 24;
  const idleDays = cfg?.retention_idle_study_days ?? 7;
  const auditDays = cfg?.retention_audit_days;
  const auditKept =
    auditDays === undefined
      ? 'for a set number of days'
      : auditDays > 0
        ? `for ${auditDays} days`
        : 'indefinitely';

  const kpis = [
    {
      icon: Cpu,
      tone: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
      label: 'Execution mode',
      value: allLocal ? '100% Local' : 'Local + Optional API',
      hint: allLocal ? 'No metadata sent off-host' : 'Core mappers run locally',
    },
    {
      icon: Clock,
      tone: 'bg-sky-50 text-sky-600 dark:bg-sky-500/15 dark:text-sky-300',
      label: 'Auto-retention',
      value: `${guestTtl}h / ${idleDays}d`,
      hint: 'Guest sessions / idle studies',
    },
    {
      icon: HardDrive,
      tone: 'bg-violet-50 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300',
      label: 'Upload limits',
      value: `${guestMb} MB · 50 MB`,
      hint: `Guest (${guestRows} rows) · Account`,
    },
    {
      icon: Scale,
      tone: 'bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300',
      label: 'Open source',
      value: `${cfg?.license ?? 'MIT'} License`,
      hint: 'Sehyun Oh Lab · Self-hostable',
    },
  ];

  const guarantees = [
    {
      icon: ShieldAlert,
      tone: 'bg-rose-50 text-rose-600 dark:bg-rose-500/15 dark:text-rose-300',
      title: 'De-identified metadata only',
      desc: 'Never upload PHI, names, medical record numbers, or directly identifiable patient records.',
    },
    {
      icon: UserCheck,
      tone: 'bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300',
      title: 'Strict workspace isolation',
      desc: 'Every guest session and user account is isolated to its own studies and cannot read other users’ files.',
    },
    {
      icon: Cookie,
      tone: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
      title: 'HttpOnly auth · Zero tracking',
      desc: 'Session cookies are HttpOnly and access tokens stay in memory — never localStorage or third-party trackers.',
    },
    {
      icon: Trash2,
      tone: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
      title: 'Automatic purge',
      desc: `Guest workspaces are deleted after ${guestTtl} hours or when you leave guest mode; studies left incomplete, after ${idleDays} days. The activity log keeps who changed what, including column names, values, notes and sign-in IP addresses, ${auditKept}, even after a study is deleted; guest sessions are never logged.`,
    },
  ];

  const services = [
    {
      icon: Database,
      tone: KB_ICON_TONE[kb.tone],
      name: 'Offline Ontology Knowledge Base',
      desc: 'NCIt, UBERON, MONDO & EFO corpora indexed locally with SapBERT + FAISS.',
      badge: kb.label,
      badgeClass: KB_BADGE_TONE[kb.tone],
    },
    {
      icon: Globe,
      tone: nciEnabled
        ? 'bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300'
        : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
      name: 'NCI EVS REST API (Stage-2 lookup)',
      desc: 'Optional external terminology query during column-value matching; disabled by default upstream.',
      badge: nciEnabled ? 'Enabled (opt-out)' : 'Disabled',
      badgeClass: nciEnabled
        ? 'bg-amber-50 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300'
        : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
    },
    {
      icon: Sparkles,
      tone: llmEnabled
        ? 'bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300'
        : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
      name: 'On-Demand LLM Column Rematch',
      desc: 'Optional Gemini assistant triggered only when a registered curator explicitly clicks rematch.',
      badge: llmEnabled ? 'On-demand only' : 'Disabled',
      badgeClass: llmEnabled
        ? 'bg-amber-50 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300'
        : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
    },
  ];

  const content = (
    <div className="mx-auto max-w-6xl space-y-3.5">
      <PageHeader
        title="Privacy & data handling"
        description="Live transparency on where your metadata is processed, how long it is kept, and which services are active on this host."
        icon={<ShieldCheck className="h-6 w-6" />}
        actions={
          <Link
            to="/guide"
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 shadow-2xs transition hover:border-primary-300 hover:text-primary-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:border-primary-500/40 dark:hover:text-primary-300"
          >
            <BookOpen className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
            How to use guide
          </Link>
        }
      />

      {/* Live status hero strip */}
      <Card className={allLocal ? 'border-emerald-200/80 bg-emerald-50/40 dark:border-emerald-500/25 dark:bg-emerald-500/10' : ''}>
        <CardBody className="flex flex-wrap items-center justify-between gap-3 p-3.5">
          <div className="flex items-center gap-3.5">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300">
              <Lock className="h-5 w-5" />
            </span>
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                {allLocal
                  ? '100% local processing active on this server'
                  : 'Hybrid mode — local mappers with optional external lookups'}
              </h2>
              <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-300">
                {allLocal
                  ? 'All ML embeddings (MiniLM & SapBERT) and ontology corpora execute strictly on this host. Zero cell values leave the server.'
                  : 'Schema and ontology mapping run locally; optional external APIs are listed below.'}
              </p>
            </div>
          </div>
          <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-white px-3 py-1 text-xs font-semibold text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-slate-900 dark:text-emerald-300 dark:ring-emerald-500/30">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
            {allLocal ? 'Zero external calls' : 'Hybrid mode'}
          </span>
        </CardBody>
      </Card>

      {/* 4 visual KPI summary tiles */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {kpis.map(({ icon: Icon, tone, label, value, hint }) => (
          <Card key={label}>
            <CardBody className="flex items-start gap-3 p-3.5">
              <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl ${tone}`}>
                <Icon className="h-4 w-4" />
              </span>
              <div className="min-w-0">
                <p className="text-[11px] font-medium text-slate-500 dark:text-slate-400">{label}</p>
                <p className="mt-0.5 truncate text-base font-bold text-slate-900 dark:text-slate-100">{value}</p>
                <p className="mt-0.5 truncate text-[11px] text-slate-500 dark:text-slate-400">{hint}</p>
              </div>
            </CardBody>
          </Card>
        ))}
      </div>

      {/* Visual data lifecycle strip */}
      <Card>
        <CardBody className="p-3.5">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
            Where your data goes
          </p>
          <div className="grid gap-2.5 md:grid-cols-3">
            {[
              {
                icon: Laptop,
                step: '1. Upload in browser',
                detail: 'De-identified CSV/TSV previewed locally before upload over HTTPS.',
              },
              {
                icon: Server,
                step: '2. Harmonized on this host',
                detail: 'Local MiniLM + SapBERT + FAISS KB map columns and ontology terms.',
              },
              {
                icon: Trash2,
                step: '3. Export & auto-purge',
                detail: `Download CSV/cBioPortal/SSSOM; guests purge in ${guestTtl}h, drafts in ${idleDays}d.`,
              },
            ].map(({ icon: Icon, step, detail }, idx) => (
              <div
                key={step}
                className="relative flex items-start gap-2.5 rounded-xl border border-slate-200/80 bg-slate-50/70 p-2.5 dark:border-slate-800 dark:bg-slate-800/40"
              >
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
                  <Icon className="h-4 w-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">{step}</p>
                  <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">{detail}</p>
                </div>
                {idx < 2 && (
                  <ArrowRight className="hidden h-4 w-4 shrink-0 self-center text-slate-300 md:block dark:text-slate-600" />
                )}
              </div>
            ))}
          </div>
        </CardBody>
      </Card>

      {/* Main 2-column visual breakdown: Privacy guarantees + Live service status */}
      <div className="grid gap-3.5 lg:grid-cols-12">
        <div className="grid gap-3 sm:grid-cols-2 lg:col-span-7">
          {guarantees.map(({ icon: Icon, tone, title, desc }) => (
            <Card key={title}>
              <CardBody className="flex h-full flex-col gap-2 p-3.5">
                <span className={`grid h-8 w-8 place-items-center rounded-xl ${tone}`}>
                  <Icon className="h-4 w-4" />
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
                  <p className="mt-0.5 text-xs leading-relaxed text-slate-500 dark:text-slate-400">{desc}</p>
                </div>
              </CardBody>
            </Card>
          ))}
        </div>

        <Card className="lg:col-span-5">
          <CardBody className="flex h-full flex-col justify-between gap-3 p-3.5">
            <div>
              <div className="flex items-center gap-2 text-slate-900 dark:text-slate-100">
                <Server className="h-4 w-4 text-primary-600 dark:text-primary-400" />
                <h2 className="text-sm font-semibold">Live service status</h2>
              </div>
              <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                Read from this server&apos;s configuration and readiness check.
              </p>
              <div className="mt-2 divide-y divide-slate-100 dark:divide-slate-800">
                {services.map(({ icon: Icon, tone, name, desc, badge, badgeClass }) => (
                  <div key={name} className="flex items-start gap-2.5 py-2.5 first:pt-1 last:pb-0">
                    <span className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg ${tone}`}>
                      <Icon className="h-3.5 w-3.5" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">{name}</p>
                        <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${badgeClass}`}>
                          {badge}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] leading-snug text-slate-500 dark:text-slate-400">{desc}</p>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </CardBody>
        </Card>
      </div>

      {/* Resource & license links strip */}
      <div className="grid gap-3 sm:grid-cols-3">
        <Link
          to="/guide"
          className="card flex items-center justify-between gap-3 p-3 transition hover:border-primary-300 hover:bg-primary-50/30 dark:hover:border-primary-500/40 dark:hover:bg-primary-500/10"
        >
          <div className="flex items-center gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
              <BookOpen className="h-4 w-4" />
            </span>
            <div>
              <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">How to use</p>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">Visual walkthrough &amp; badges</p>
            </div>
          </div>
          <ArrowRight className="h-4 w-4 text-slate-400" />
        </Link>

        <a
          href={`${DOCS_BASE}/docs/admin-guide.md`}
          target="_blank"
          rel="noreferrer"
          className="card flex items-center justify-between gap-3 p-3 transition hover:border-primary-300 hover:bg-primary-50/30 dark:hover:border-primary-500/40 dark:hover:bg-primary-500/10"
        >
          <div className="flex items-center gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
              <Server className="h-4 w-4" />
            </span>
            <div>
              <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">Self-hosting guide</p>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">Docker &amp; offline KB setup</p>
            </div>
          </div>
          <ExternalLink className="h-4 w-4 text-slate-400" />
        </a>

        <a
          href={cfg?.license_url ?? `${DOCS_BASE}/LICENSE`}
          target="_blank"
          rel="noreferrer"
          className="card flex items-center justify-between gap-3 p-3 transition hover:border-primary-300 hover:bg-primary-50/30 dark:hover:border-primary-500/40 dark:hover:bg-primary-500/10"
        >
          <div className="flex items-center gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300">
              <Scale className="h-4 w-4" />
            </span>
            <div>
              <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">{cfg?.license ?? 'MIT'} License</p>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">Open-source repository</p>
            </div>
          </div>
          <ExternalLink className="h-4 w-4 text-slate-400" />
        </a>
      </div>
    </div>
  );

  if (isAuthenticated) {
    return content;
  }

  return (
    <div className="flex min-h-screen flex-col overflow-x-clip bg-slate-50 dark:bg-slate-950">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/80 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/80">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between gap-2 px-3 sm:h-16 sm:gap-4 sm:px-6">
          <Brand />
          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <Link
              to="/guide"
              className="hidden items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-sm font-medium text-slate-600 transition hover:bg-slate-100 hover:text-slate-900 sm:inline-flex dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100"
            >
              <BookOpen className="h-3.5 w-3.5" />
              Guide
            </Link>
            <ThemeToggle />
            <Link
              to="/login"
              className="inline-flex items-center gap-1 whitespace-nowrap rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 sm:px-3 sm:text-sm dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Sign in
            </Link>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-5 sm:px-6">
        {content}
      </main>
      <footer className="sticky bottom-0 z-30 border-t border-slate-200/80 bg-white/90 backdrop-blur-md dark:border-slate-800/80 dark:bg-slate-900/90">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-2 text-xs text-slate-500 sm:px-6 dark:text-slate-400">
          <span className="truncate">MetaHarmonizer · De-identified metadata only · Local server processing</span>
          <nav className="flex shrink-0 items-center gap-x-4">
            <Link to="/guide" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              How to use
            </Link>
            <Link to="/about" className="font-medium transition hover:text-slate-900 dark:hover:text-slate-100">
              About &amp; Privacy
            </Link>
          </nav>
        </div>
      </footer>
    </div>
  );
}
