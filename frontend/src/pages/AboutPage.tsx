import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowLeft,
  BookOpen,
  Clock,
  ExternalLink,
  FileCheck2,
  Lock,
  Scale,
  Server,
  ShieldCheck,
} from 'lucide-react';
import { getServerConfig } from '../api/client';
import Brand from '../components/Brand';
import ThemeToggle from '../components/ThemeToggle';
import PageHeader from '../components/ui/PageHeader';
import { Card, CardBody } from '../components/ui/Card';
import { useAuth } from '../context/AuthContext';

const DOCS_BASE = 'https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main';

export default function AboutPage() {
  const { isAuthenticated } = useAuth();
  const { data: cfg } = useQuery({
    queryKey: ['server-config'],
    queryFn: getServerConfig,
  });

  const nciEnabled = Boolean(cfg?.nci_evs_enabled);
  const llmEnabled = Boolean(cfg?.llm_enabled);
  const allLocal = !nciEnabled && !llmEnabled;

  const content = (
    <div className="mx-auto max-w-5xl space-y-6">
      <PageHeader
        title="About, privacy & data handling"
        description="How MetaHarmonizer processes study metadata on this server, what leaves the host, and how long uploads are retained."
        icon={<ShieldCheck className="h-6 w-6" />}
      />

      {/* Live local-processing banner */}
      <Card className={allLocal ? 'border-emerald-200/80 bg-emerald-50/40 dark:border-emerald-500/25 dark:bg-emerald-500/10' : ''}>
        <CardBody className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <span className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300">
              <Lock className="h-4 w-4" />
            </span>
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                {allLocal
                  ? '100% local processing on this server'
                  : 'External terminology or LLM assistance is enabled on this server'}
              </h2>
              <p className="mt-1 max-w-2xl text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                {allLocal
                  ? 'Schema mapping, semantic embeddings (all-MiniLM-L6-v2), and ontology resolution (offline FAISS/SQLite knowledge base with SapBERT) all execute locally on this host. Uploaded metadata values are never sent to external AI or terminology APIs.'
                  : 'Core schema and ontology mapping run locally. Optional external lookups listed below are enabled by the server operator.'}
              </p>
            </div>
          </div>
          <span className="shrink-0 rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-slate-900 dark:text-emerald-300 dark:ring-emerald-500/30">
            {allLocal ? 'No external API calls' : 'Hybrid mode'}
          </span>
        </CardBody>
      </Card>

      <div className="grid gap-5 md:grid-cols-2">
        {/* Data handling & retention */}
        <Card>
          <CardBody className="space-y-4">
            <div className="flex items-center gap-2 text-slate-900 dark:text-slate-100">
              <Clock className="h-4 w-4 text-primary-600 dark:text-primary-400" />
              <h2 className="text-sm font-semibold">Data handling &amp; retention</h2>
            </div>
            <ul className="space-y-2.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              <li>
                <strong className="text-slate-900 dark:text-slate-100">De-identified metadata only:</strong>{' '}
                Never upload protected health information (PHI), patient names, medical record numbers, or directly identifiable clinical records.
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Guest workspaces:</strong>{' '}
                Each anonymous session is strictly isolated to its own studies, capped at{' '}
                {cfg?.anonymous_max_upload_mb ?? 5} MB / {(cfg?.anonymous_max_upload_rows ?? 500).toLocaleString()} rows per file,
                and automatically deleted after{' '}
                <strong>{cfg?.anonymous_session_ttl_hours ?? 24} hours</strong>.
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Registered accounts:</strong>{' '}
                Studies are private to their owner. Incomplete studies auto-expire after{' '}
                <strong>{cfg?.retention_idle_study_days ?? 7} days</strong>; completed studies and remembered curation rules remain until removed.
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">No third-party tracking:</strong>{' '}
                Authentication uses an httpOnly session cookie and in-memory tokens (never localStorage).
              </li>
            </ul>
          </CardBody>
        </Card>

        {/* External services status */}
        <Card>
          <CardBody className="space-y-4">
            <div className="flex items-center gap-2 text-slate-900 dark:text-slate-100">
              <Server className="h-4 w-4 text-primary-600 dark:text-primary-400" />
              <h2 className="text-sm font-semibold">External services on this instance</h2>
            </div>
            <dl className="divide-y divide-slate-100 text-xs dark:divide-slate-800">
              <div className="flex items-start justify-between gap-4 py-2.5 first:pt-0">
                <div>
                  <dt className="font-semibold text-slate-900 dark:text-slate-100">Ontology knowledge base</dt>
                  <dd className="mt-0.5 text-slate-500 dark:text-slate-400">
                    NCIt, UBERON, MONDO, EFO &amp; per-field dictionaries indexed locally via FAISS/SQLite.
                  </dd>
                </div>
                <span className="shrink-0 rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
                  Offline local
                </span>
              </div>
              <div className="flex items-start justify-between gap-4 py-2.5">
                <div>
                  <dt className="font-semibold text-slate-900 dark:text-slate-100">NCI EVS REST API</dt>
                  <dd className="mt-0.5 text-slate-500 dark:text-slate-400">
                    Optional external terminology lookup during Stage-2 column value matching (off by default in the engine).
                  </dd>
                </div>
                <span
                  className={`shrink-0 rounded-full px-2 py-0.5 font-medium ${
                    nciEnabled
                      ? 'bg-amber-50 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300'
                      : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                  }`}
                >
                  {nciEnabled ? 'Enabled (opt-out available)' : 'Disabled'}
                </span>
              </div>
              <div className="flex items-start justify-between gap-4 py-2.5 last:pb-0">
                <div>
                  <dt className="font-semibold text-slate-900 dark:text-slate-100">On-demand LLM re-match</dt>
                  <dd className="mt-0.5 text-slate-500 dark:text-slate-400">
                    Optional Gemini column-suggestion assistant triggered only when a registered curator clicks rematch.
                  </dd>
                </div>
                <span
                  className={`shrink-0 rounded-full px-2 py-0.5 font-medium ${
                    llmEnabled
                      ? 'bg-amber-50 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300'
                      : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                  }`}
                >
                  {llmEnabled ? 'On-demand only' : 'Disabled'}
                </span>
              </div>
            </dl>
          </CardBody>
        </Card>

        {/* Harmonization methodology */}
        <Card>
          <CardBody className="space-y-3">
            <div className="flex items-center gap-2 text-slate-900 dark:text-slate-100">
              <FileCheck2 className="h-4 w-4 text-primary-600 dark:text-primary-400" />
              <h2 className="text-sm font-semibold">Harmonization workflow</h2>
            </div>
            <ol className="list-decimal space-y-2 pl-4 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Multi-stage column mapping:</strong>{' '}
                Combines exact/alias dictionary matching, cell-value overlap, and semantic similarity (<code className="font-mono">all-MiniLM-L6-v2</code>)
                {llmEnabled ? ', with optional on-demand LLM suggestions.' : '.'}
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Value-to-ontology resolution:</strong>{' '}
                Maps categorical values to canonical NCIt, UBERON, MONDO, and EFO terms with CURIE identifiers using an offline SapBERT + FAISS knowledge base.
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Curator-in-the-loop review:</strong>{' '}
                Rank-stable grouped review queue for batch triage, plus schema-scoped personal and shared curation memory.
              </li>
              <li>
                <strong className="text-slate-900 dark:text-slate-100">Reproducible exports:</strong>{' '}
                Export harmonized CSVs, cBioPortal-valid study ZIPs, SSSOM 1.0 TSV mapping tables, provenance-annotated labeled datasets, and JSON audit reports.
              </li>
            </ol>
          </CardBody>
        </Card>

        {/* Documentation & license */}
        <Card>
          <CardBody className="space-y-3">
            <div className="flex items-center gap-2 text-slate-900 dark:text-slate-100">
              <Scale className="h-4 w-4 text-primary-600 dark:text-primary-400" />
              <h2 className="text-sm font-semibold">Documentation &amp; open-source license</h2>
            </div>
            <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              MetaHarmonizerApp is developed by the Sehyun Oh Lab and released under the{' '}
              <strong>{cfg?.license ?? 'MIT'} License</strong>. Source code, reproducible benchmarks, and self-hosting instructions are openly available on GitHub.
            </p>
            <div className="grid gap-2 pt-1 text-xs">
              {[
                { label: 'Curator guide & interpreting results', href: `${DOCS_BASE}/docs/curator-guide.md`, icon: BookOpen },
                { label: 'Administrator & self-hosting guide', href: `${DOCS_BASE}/docs/admin-guide.md`, icon: Server },
                { label: `${cfg?.license ?? 'MIT'} License`, href: cfg?.license_url ?? `${DOCS_BASE}/LICENSE`, icon: Scale },
              ].map(({ label, href, icon: Icon }) => (
                <a
                  key={href}
                  href={href}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center justify-between rounded-xl border border-slate-200 px-3 py-2 font-medium text-slate-700 transition hover:border-primary-300 hover:bg-primary-50/40 hover:text-primary-700 dark:border-slate-800 dark:text-slate-200 dark:hover:border-primary-500/40 dark:hover:bg-primary-500/10 dark:hover:text-primary-300"
                >
                  <span className="inline-flex items-center gap-2">
                    <Icon className="h-3.5 w-3.5 text-slate-400" />
                    {label}
                  </span>
                  <ExternalLink className="h-3.5 w-3.5 text-slate-400" />
                </a>
              ))}
            </div>
          </CardBody>
        </Card>
      </div>
    </div>
  );

  if (isAuthenticated) {
    return content;
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50 dark:bg-slate-950">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/80 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/80">
        <div className="mx-auto flex h-16 max-w-5xl items-center justify-between gap-4 px-4 sm:px-6">
          <Brand />
          <div className="flex items-center gap-2">
            <ThemeToggle />
            <Link
              to="/login"
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 transition hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Back to sign in
            </Link>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-8 sm:px-6">
        {content}
      </main>
    </div>
  );
}
