import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import {
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  Download,
  ExternalLink,
  Keyboard,
  Play,
  ShieldCheck,
  Sparkles,
  Table2,
  Tags,
  Upload,
  X,
  ZoomIn,
} from 'lucide-react';
import Brand from '../components/Brand';
import ThemeToggle from '../components/ThemeToggle';
import PageHeader from '../components/ui/PageHeader';
import { Card, CardBody } from '../components/ui/Card';
import { useAuth } from '../context/AuthContext';
import { useTour } from '../components/Walkthrough';

interface GuideStep {
  id: string;
  number: string;
  title: string;
  subtitle: string;
  icon: typeof Upload;
  accent: string;
  image: string;
  imageAlt: string;
  caption: string;
  highlights: { label: string; detail: string }[];
  tip: string;
}

const STEPS: GuideStep[] = [
  {
    id: 'step-upload',
    number: '01',
    title: 'Upload a table or launch a public sample',
    subtitle: 'Choose a CSV, TSV, or TXT metadata table — or test the real pipeline in one click.',
    icon: Upload,
    accent: 'bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300',
    image: '/guide/step-upload.png',
    imageAlt: 'MetaHarmonizer upload workbench showing the dropzone, target schemas, and public samples',
    caption: 'Upload workspace with selectable target schemas and one-click public samples.',
    highlights: [
      { label: 'Pick a target standard', detail: 'Map into cBioPortal curated (default), cBioPortal clinical, GDC (736 fields), or curatedMetagenomicData.' },
      { label: 'Preview before running', detail: 'Inspect rows and optionally restrict ontology mapping to specific columns before submitting.' },
      { label: 'Runs 100% locally', detail: 'Schema and ontology models execute on this server; guest workspaces stay isolated and auto-purge after 24h.' },
    ],
    tip: 'Click “Run sample” on CPTAC Clinical Demo to see every step populated with real clinical data in seconds.',
  },
  {
    id: 'step-schema',
    number: '02',
    title: 'Review & confirm column mappings',
    subtitle: 'High-confidence matches (≥ 90%) auto-accept; uncertain columns queue at the top for fast triage.',
    icon: Table2,
    accent: 'bg-sky-50 text-sky-600 dark:bg-sky-500/15 dark:text-sky-300',
    image: '/guide/step-schema.png',
    imageAlt: 'Schema mapping review table with stage badges, confidence chips, and expandable column values',
    caption: 'Schema review shows stage badges, confidence scores, provenance chips, and live cell samples.',
    highlights: [
      { label: 'Inspect column values', detail: 'Click the expand chevron (or press Enter) on any row to check top-5 alternative fields and distinct cell values.' },
      { label: 'Batch & keyboard triage', detail: 'Use j/k to move, a to accept, r to reject, e to edit, and x to multi-select look-alike groups.' },
      { label: 'Remembered across studies', detail: 'Signed-in curators’ accepts and edits are saved per target schema so repeated columns pre-fill automatically.' },
    ],
    tip: 'Accepting or changing a schema mapping automatically re-runs ontology value matching for that column.',
  },
  {
    id: 'step-ontology',
    number: '03',
    title: 'Curate standardized ontology terms & codes',
    subtitle: 'Categorical values resolve against local NCIt, UBERON, MONDO, and EFO corpora with verified CURIEs.',
    icon: Tags,
    accent: 'bg-teal-50 text-teal-600 dark:bg-teal-500/15 dark:text-teal-300',
    image: '/guide/step-ontology.png',
    imageAlt: 'Ontology review grouped by curated field showing matched terms, CURIEs, and accept/edit controls',
    caption: 'Ontology review groups values by curated field with confidence scores and editable CURIEs.',
    highlights: [
      { label: 'Only accepted terms rewrite data', detail: 'Pending suggestions (< 90%) never silently overwrite values — unconfirmed cells export as NA until approved.' },
      { label: 'Search real ontology terms', detail: 'Click the pencil icon on any value to search the local NCIt/UBERON/MONDO/EFO corpora and pick an exact code.' },
      { label: 'Preview exact rewrites', detail: 'Expand “Resolved values preview” at the top to see every raw → canonical replacement before exporting.' },
    ],
    tip: 'Use “Find suggestions” inside the unmatched panel to search candidate ontology terms for long-tail values.',
  },
  {
    id: 'step-export',
    number: '04',
    title: 'Preview cell diffs & export standard formats',
    subtitle: 'Verify every renamed column and rewritten value side-by-side before downloading.',
    icon: Download,
    accent: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
    image: '/guide/step-export.png',
    imageAlt: 'Export page with cell-level change preview and downloads for Harmonized CSV, cBioPortal ZIP, and SSSOM TSV',
    caption: 'Preview changes compares uploaded vs. harmonized cells and filters columns cleanly.',
    highlights: [
      { label: 'Harmonized CSV', detail: 'Exports renamed fields plus four curated columns (original, term, ontology_term_id, source) per ontology field.' },
      { label: 'cBioPortal & SSSOM 1.0', detail: 'Download validateData.py-ready cBioPortal study ZIPs or FAIR SSSOM TSV mapping tables with SEMAPV justifications.' },
      { label: 'Provenance & audit trail', detail: 'Export JSON audit reports or labeled training sets (optionally filtered to human-confirmed decisions only).' },
    ],
    tip: 'Previewing changes is read-only and never marks a study as exported until you actually download a file.',
  },
];

export default function GuidePage() {
  const { isAuthenticated } = useAuth();
  const tour = useTour();
  const [zoomed, setZoomed] = useState<{ src: string; alt: string; caption: string } | null>(null);

  useEffect(() => {
    if (!zoomed) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setZoomed(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [zoomed]);

  const content = (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader
        title="How to use MetaHarmonizer"
        description="End-to-end visual guide from raw clinical metadata upload to curated, ontology-coded exports."
        icon={<BookOpen className="h-6 w-6" />}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {isAuthenticated && (
              <button
                type="button"
                onClick={tour.start}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 shadow-2xs transition hover:border-primary-300 hover:text-primary-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:border-primary-500/40 dark:hover:text-primary-300"
              >
                <Sparkles className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
                Quick slideshow
              </button>
            )}
            <Link
              to={isAuthenticated ? '/upload' : '/login'}
              className="inline-flex items-center gap-1.5 rounded-xl bg-primary-600 px-3.5 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-primary-700"
            >
              <Play className="h-3.5 w-3.5" />
              {isAuthenticated ? 'Open workspace' : 'Try without an account'}
            </Link>
          </div>
        }
      />

      {/* Interactive 4-step jump strip */}
      <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
        {STEPS.map((step) => {
          const Icon = step.icon;
          return (
            <a
              key={step.id}
              href={`#${step.id}`}
              className="card flex items-center gap-3 p-3.5 transition hover:border-primary-300 hover:bg-primary-50/30 dark:hover:border-primary-500/40 dark:hover:bg-primary-500/10"
            >
              <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl ${step.accent}`}>
                <Icon className="h-4 w-4" />
              </span>
              <div className="min-w-0">
                <p className="font-mono text-[10px] font-semibold text-slate-400">STEP {step.number}</p>
                <p className="truncate text-xs font-semibold text-slate-900 dark:text-slate-100">{step.title}</p>
              </div>
            </a>
          );
        })}
      </div>

      {/* Step-by-step screenshot cards */}
      <div className="space-y-5">
        {STEPS.map((step, idx) => {
          const Icon = step.icon;
          const reverse = idx % 2 === 1;
          return (
            <Card key={step.id} id={step.id} className="scroll-mt-20">
              <CardBody className="grid gap-6 p-5 lg:grid-cols-12 lg:items-center">
                {/* Text column */}
                <div className={`space-y-4 lg:col-span-5 ${reverse ? 'lg:order-2' : ''}`}>
                  <div className="flex items-start gap-3">
                    <span className={`grid h-10 w-10 shrink-0 place-items-center rounded-xl ${step.accent}`}>
                      <Icon className="h-5 w-5" />
                    </span>
                    <div>
                      <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-primary-600 dark:text-primary-400">
                        Step {step.number}
                      </span>
                      <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">{step.title}</h2>
                      <p className="mt-0.5 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                        {step.subtitle}
                      </p>
                    </div>
                  </div>

                  <ul className="space-y-2.5">
                    {step.highlights.map((h) => (
                      <li key={h.label} className="flex items-start gap-2 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                        <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />
                        <span>
                          <strong className="text-slate-900 dark:text-slate-100">{h.label}:</strong> {h.detail}
                        </span>
                      </li>
                    ))}
                  </ul>

                  <div className="rounded-xl border border-primary-100 bg-primary-50/50 px-3 py-2 text-xs text-primary-900 dark:border-primary-500/20 dark:bg-primary-500/10 dark:text-primary-200">
                    <strong>Tip:</strong> {step.tip}
                  </div>
                </div>

                {/* Screenshot column */}
                <div className={`lg:col-span-7 ${reverse ? 'lg:order-1' : ''}`}>
                  <button
                    type="button"
                    onClick={() => setZoomed({ src: step.image, alt: step.imageAlt, caption: step.caption })}
                    className="group relative block w-full overflow-hidden rounded-xl border border-slate-200 bg-slate-100 text-left shadow-sm transition hover:border-primary-300 hover:shadow-md dark:border-slate-700 dark:bg-slate-800"
                    title="Click to enlarge screenshot"
                  >
                    <div className="flex items-center justify-between border-b border-slate-200/80 bg-slate-50 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-800/80">
                      <div className="flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-rose-300" />
                        <span className="h-2 w-2 rounded-full bg-amber-300" />
                        <span className="h-2 w-2 rounded-full bg-emerald-300" />
                        <span className="ml-2 text-[11px] font-medium text-slate-500 dark:text-slate-400">
                          {step.caption}
                        </span>
                      </div>
                      <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-400 transition group-hover:text-primary-600 dark:group-hover:text-primary-400">
                        <ZoomIn className="h-3.5 w-3.5" />
                        Zoom
                      </span>
                    </div>
                    <img
                      src={step.image}
                      alt={step.imageAlt}
                      loading="lazy"
                      className="block w-full object-cover object-top"
                    />
                  </button>
                </div>
              </CardBody>
            </Card>
          );
        })}
      </div>

      {/* Reading badges & keyboard shortcuts */}
      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardBody className="space-y-3 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Matching stages
            </h3>
            <ul className="space-y-2 text-xs text-slate-600 dark:text-slate-300">
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-blue-50 px-2 py-0.5 font-semibold text-blue-700 dark:bg-blue-500/15 dark:text-blue-300">S1 Dict/Fuzzy</span>
                <span>Exact or close header / alias match</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-amber-50 px-2 py-0.5 font-semibold text-amber-700 dark:bg-amber-500/15 dark:text-amber-300">S2 Value</span>
                <span>Inferred from the column&apos;s cell values</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-md bg-teal-50 px-2 py-0.5 font-semibold text-teal-700 dark:bg-teal-500/15 dark:text-teal-300">S3 Semantic</span>
                <span>Embedding similarity (MiniLM) or numeric units</span>
              </li>
            </ul>
          </CardBody>
        </Card>

        <Card>
          <CardBody className="space-y-3 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Confidence &amp; provenance
            </h3>
            <ul className="space-y-2 text-xs text-slate-600 dark:text-slate-300">
              <li className="flex items-center gap-2">
                <span className="rounded-full bg-emerald-50 px-2 py-0.5 font-semibold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">≥ 90% High</span>
                <span>Auto-accepted (tagged <code className="font-mono">Auto</code>)</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-full bg-amber-50 px-2 py-0.5 font-semibold text-amber-700 dark:bg-amber-500/15 dark:text-amber-300">70–89% Med</span>
                <span>Queued as Pending for curator check</span>
              </li>
              <li className="flex items-center gap-2">
                <span className="rounded-full bg-slate-100 px-2 py-0.5 font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-200">Human / Rule</span>
                <span>Confirmed by you or a saved schema rule</span>
              </li>
            </ul>
          </CardBody>
        </Card>

        <Card>
          <CardBody className="space-y-3 p-4">
            <div className="flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
              <Keyboard className="h-3.5 w-3.5" />
              <h3 className="text-xs font-semibold uppercase tracking-wider">Review shortcuts</h3>
            </div>
            <div className="grid grid-cols-2 gap-1.5 text-xs text-slate-600 dark:text-slate-300">
              <span><kbd className="kbd">j</kbd> / <kbd className="kbd">k</kbd> Move row</span>
              <span><kbd className="kbd">a</kbd> Accept</span>
              <span><kbd className="kbd">r</kbd> Reject</span>
              <span><kbd className="kbd">e</kbd> Edit field</span>
              <span><kbd className="kbd">Enter</kbd> Expand</span>
              <span><kbd className="kbd">/</kbd> Search</span>
            </div>
            <div className="flex items-center justify-between border-t border-slate-100 pt-2 text-xs dark:border-slate-800">
              <Link to="/about" className="inline-flex items-center gap-1 font-medium text-primary-600 hover:underline dark:text-primary-400">
                <ShieldCheck className="h-3.5 w-3.5" />
                Privacy &amp; data handling
              </Link>
              <a
                href="https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main/docs/curator-guide.md"
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
              >
                Full docs
                <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          </CardBody>
        </Card>
      </div>

      {/* Lightbox zoom modal */}
      {zoomed &&
        createPortal(
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-xs animate-fade-in"
            onClick={() => setZoomed(null)}
          >
            <div
              className="w-full max-w-6xl overflow-hidden rounded-2xl border border-slate-700 bg-white shadow-2xl dark:bg-slate-900"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between border-b border-slate-200 px-4 py-2.5 dark:border-slate-800">
                <span className="text-xs font-medium text-slate-600 dark:text-slate-300">{zoomed.caption}</span>
                <button
                  type="button"
                  onClick={() => setZoomed(null)}
                  aria-label="Close zoomed screenshot"
                  className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <div className="max-h-[82vh] overflow-auto bg-slate-50 dark:bg-slate-950">
                <img src={zoomed.src} alt={zoomed.alt} className="block w-full" />
              </div>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );

  if (isAuthenticated) {
    return content;
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50 dark:bg-slate-950">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/80 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/80">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-4 sm:px-6">
          <Brand />
          <div className="flex items-center gap-2">
            <Link
              to="/about"
              className="inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-sm font-medium text-slate-600 transition hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              Privacy
            </Link>
            <ThemeToggle />
            <Link
              to="/login"
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 transition hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Sign in
            </Link>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6">
        {content}
      </main>
    </div>
  );
}
