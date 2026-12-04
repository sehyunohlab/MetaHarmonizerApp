import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  CheckCircle2,
  AlertCircle,
  FileSpreadsheet,
  ArrowRight,
  Sparkles,
  Table2,
  Upload,
  Maximize2,
  X,
  Play,
  Download,
  ShieldCheck,
  WifiOff,
  BookOpen,
} from 'lucide-react';
import { toast } from 'sonner';
import FileUploader from '../components/FileUploader';
import JobsPanel from '../components/JobsPanel';
import ColumnTokenInput from '../components/ColumnTokenInput';
import PageHeader from '../components/ui/PageHeader';
import { Card, CardBody } from '../components/ui/Card';
import Button from '../components/ui/Button';
import {
  uploadAndHarmonize,
  listEngineTargetSchemas,
  listPublicSamples,
  runPublicSample,
  getServerConfig,
  type HarmonizeMode,
} from '../api/client';
import { parseDelimitedPreview, type ParsedPreview } from '../lib/parseDelimited';
import { useJobs } from '../context/JobsContext';
import { useAuth } from '../context/AuthContext';
import { ApiError } from '../api/http';
import { COMPACT_PREVIEW_ROWS, compactPreviewRows } from '../lib/previewRows';
import PhiUploadConsentDialog from '../components/PhiUploadConsentDialog';
import { hasRememberedPhiConsent, rememberPhiConsent } from '../lib/uploadConsent';
import type { PublicSample } from '../api/types';

type UploadState = 'idle' | 'uploading' | 'error';

const MODES: { value: HarmonizeMode; label: string; desc: string }[] = [
  { value: 'both', label: 'Both', desc: 'Schema mapping, then value → ontology resolution' },
  { value: 'schema', label: 'Schema only', desc: 'Map columns to curated fields; skip ontology' },
  { value: 'ontology', label: 'Ontology only', desc: 'Resolve cell values to ontology terms; skip schema mapping' },
];

const STAGES = [
  { stage: 'Stage 1', title: 'Dict / Fuzzy', desc: 'Dictionary lookup + RapidFuzz string matching against curated fields', tone: 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300' },
  { stage: 'Stage 2', title: 'Value / Ontology', desc: 'Column value overlap analysis using ontology-aware matching', tone: 'bg-orange-50 text-orange-700 dark:bg-orange-500/10 dark:text-orange-300' },
  { stage: 'Stage 3', title: 'Semantic', desc: 'Sentence-transformer embeddings (all-MiniLM-L6-v2) cosine similarity', tone: 'bg-teal-50 text-teal-700 dark:bg-teal-500/10 dark:text-teal-300' },
  { stage: 'Stage 4', title: 'LLM', desc: 'Large-language-model fallback for columns unmatched by earlier stages', tone: 'bg-pink-50 text-pink-700 dark:bg-pink-500/10 dark:text-pink-300' },
];

export default function UploadPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { track, jobs } = useJobs();
  const { isGuest } = useAuth();
  const [state, setState] = useState<UploadState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [rememberConsent, setRememberConsent] = useState(false);
  // Harmonization options (Sehyun follow-ups): mapper mode, target schema,
  // optional column allow-list, and strict no-egress / offline NCI EVS mode.
  const [mode, setMode] = useState<HarmonizeMode>('both');
  const [targetSchema, setTargetSchema] = useState<string | undefined>(undefined);
  const [ontologyColumns, setOntologyColumns] = useState<string[]>([]);
  const [noEgress, setNoEgress] = useState(false);
  const [runningSampleId, setRunningSampleId] = useState<string | null>(null);
  // Client-side preview of the selected file (header + first rows) so the
  // curator can sanity-check the upload and so column names can power the
  // ontology-column autocomplete.
  const [preview, setPreview] = useState<ParsedPreview | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const { data: engineSchemas } = useQuery({ queryKey: ['engine-target-schemas'], queryFn: listEngineTargetSchemas });
  const { data: publicSamples } = useQuery({ queryKey: ['public-samples'], queryFn: listPublicSamples });
  const { data: serverConfig } = useQuery({ queryKey: ['server-config'], queryFn: getServerConfig });
  const serverOfflineOnly = Boolean(serverConfig?.nci_offline_only);
  const effectiveNoEgress = serverOfflineOnly || noEgress;
  // The study this upload session is following. Falls back (after a reload) to
  // the most recently-started job so the in-page view is restored too.
  // The run whose "complete → review" card we surface inline once it finishes.
  // Harmonization is never required to stay in view: every run continues in the
  // docked tray (bottom-right), so the upload form below is never blocked while
  // a run is processing (or being cancelled). We only keep a handle to the
  // most-recently-started run so its success card can appear here.
  const [currentStudyId, setCurrentStudyId] = useState<string | null>(null);

  const followed = useMemo(
    () => (currentStudyId ? jobs.find((j) => j.studyId === currentStudyId) ?? null : null),
    [currentStudyId, jobs],
  );

  const acceptFile = (f: File) => {
    setFile(f);
    setError(null);
    setState('idle');
    setPreview(null);
    setPreviewOpen(false);
    setOntologyColumns([]);
    // Parse a preview client-side (no upload yet) so the curator can review
    // the file and the column names can drive the ontology-column picker.
    parseDelimitedPreview(f)
      .then(setPreview)
      .catch(() => toast.error('Could not preview this file.'));
  };

  const handleFileSelected = (f: File) => {
    if (hasRememberedPhiConsent(window.localStorage)) {
      acceptFile(f);
      return;
    }
    setPendingFile(f);
    setRememberConsent(false);
  };

  const acceptPendingFile = () => {
    if (!pendingFile) return;
    if (rememberConsent) rememberPhiConsent(window.localStorage);
    acceptFile(pendingFile);
    setPendingFile(null);
    setRememberConsent(false);
  };

  const cancelPendingFile = () => {
    setPendingFile(null);
    setRememberConsent(false);
  };

  const handleUpload = async () => {
    if (!file) return;
    const cols = ontologyColumns.map((c) => c.trim()).filter(Boolean);
    setState('uploading');
    setError(null);
    try {
      const res = await uploadAndHarmonize(file, {
        mode,
        targetSchema,
        ontologyColumns: cols,
        noEgress: effectiveNoEgress,
      });
      setCurrentStudyId(res.study_id);
      setState('idle');
      setFile(null);
      setPreview(null);
      qc.invalidateQueries({ queryKey: ['studies'] });
      // Hand off to the persistent tracker — it polls the backend, survives
      // refresh/tab-switch, and drives both this page and the docked tray.
      track({
        studyId: res.study_id,
        studyName: res.study_name,
        rowCount: res.row_count,
        columnCount: res.column_count,
      });
      // The run continues in the background (docked tray, bottom-right); the
      // form is immediately free for the next upload.
      toast.success(`Harmonizing ${res.study_name} — progress shows in the jobs tray.`);
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : 'Upload failed';
      setError(msg);
      setState('error');
      toast.error(msg);
    }
  };

  const handleRunSample = async (sample: PublicSample) => {
    setRunningSampleId(sample.id);
    setError(null);
    setState('idle');
    try {
      const res = await runPublicSample(sample.id, {
        mode: 'both',
        targetSchema: sample.target_schema,
        noEgress: effectiveNoEgress,
      });
      setCurrentStudyId(res.study_id);
      qc.invalidateQueries({ queryKey: ['studies'] });
      track({
        studyId: res.study_id,
        studyName: res.study_name,
        rowCount: res.row_count,
        columnCount: res.column_count,
      });
      toast.success(`Harmonizing sample "${sample.name}" — progress shows in the jobs tray.`);
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : 'Could not run sample dataset';
      setError(msg);
      setState('error');
      toast.error(msg);
    } finally {
      setRunningSampleId(null);
    }
  };

  const done = followed && followed.phase === 'done';

  useEffect(() => {
    if (!previewOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPreviewOpen(false);
    };
    window.addEventListener('keydown', onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [previewOpen]);

  return (
    <div className={`mx-auto space-y-7 ${file ? 'max-w-5xl' : 'max-w-3xl'}`}>
      <PageHeader
        title="Upload study metadata"
        description="Upload a CSV/TSV of clinical metadata to map columns to the curated reference schema."
        icon={<Upload className="h-6 w-6" />}
      />

      <div className="mt-7">
        <FileUploader
          onFileSelected={handleFileSelected}
          disabled={state === 'uploading'}
          selectedName={file?.name ?? null}
        />
        {isGuest && (
          <p className="mt-2 text-center text-xs text-slate-500 dark:text-slate-400">
            Guest workspace limits: up to {serverConfig?.anonymous_max_upload_mb ?? 5} MB and{' '}
            {(serverConfig?.anonymous_max_upload_rows ?? 500).toLocaleString()} rows per file, auto-purged after{' '}
            {serverConfig?.anonymous_session_ttl_hours ?? 24} hours.
          </p>
        )}
      </div>

      {/* One-click executable public samples */}
      {!file && publicSamples && publicSamples.length > 0 && (
        <Card>
          <CardBody className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  Try an executable public sample
                </h2>
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  Run a bundled de-identified dataset end-to-end through the real harmonization pipeline, or download the raw CSV to inspect it first.
                </p>
              </div>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 dark:border-slate-700 dark:text-slate-300">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={effectiveNoEgress}
                  disabled={serverOfflineOnly}
                  onChange={(e) => setNoEgress(e.target.checked)}
                />
                <WifiOff className="h-3.5 w-3.5 text-slate-400" />
                <span>{serverOfflineOnly ? 'No-egress enforced' : 'No-egress mode'}</span>
              </label>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              {publicSamples.map((sample) => (
                <div
                  key={sample.id}
                  className="flex flex-col justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 dark:border-slate-800 dark:bg-slate-800/40"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">{sample.name}</p>
                      <span className="shrink-0 rounded-full bg-primary-50 px-2 py-0.5 text-[11px] font-medium text-primary-700 dark:bg-primary-500/15 dark:text-primary-300">
                        {sample.target_schema}
                      </span>
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                      {sample.description}
                    </p>
                    <p className="mt-1.5 text-[11px] text-slate-400 dark:text-slate-500">
                      {sample.rows} rows · {sample.columns} columns · {sample.license}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      loading={runningSampleId === sample.id}
                      disabled={runningSampleId !== null}
                      onClick={() => handleRunSample(sample)}
                      icon={runningSampleId === sample.id ? undefined : <Play className="h-3.5 w-3.5" />}
                    >
                      Run sample
                    </Button>
                    <a
                      href={sample.download_url}
                      download={sample.filename}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800"
                    >
                      <Download className="h-3.5 w-3.5" />
                      Download CSV
                    </a>
                  </div>
                </div>
              ))}
            </div>
          </CardBody>
        </Card>
      )}

      <PhiUploadConsentDialog
        open={pendingFile !== null}
        remember={rememberConsent}
        onRememberChange={setRememberConsent}
        onAccept={acceptPendingFile}
        onCancel={cancelPendingFile}
      />

      {/* Live + failed harmonization runs (replaces the old floating tray). */}
      <JobsPanel />

      {/* Success — the most-recently-started run, once it finishes. Shown here,
          in place of the run controls (which clear on submit). */}
      {done && followed && !file && (
        <Card className="border-emerald-200 bg-emerald-50/40 dark:border-emerald-500/30 dark:bg-emerald-500/10">
          <CardBody className="space-y-5">
            <div className="flex items-start gap-3">
              <CheckCircle2 className="mt-0.5 h-6 w-6 text-emerald-600 dark:text-emerald-400" />
              <div>
                <h3 className="text-lg font-semibold text-emerald-900 dark:text-emerald-200">Harmonization complete</h3>
                <p className="mt-0.5 text-sm text-emerald-700 dark:text-emerald-300">{followed.message || 'Done.'}</p>
              </div>
            </div>

            <div className="grid grid-cols-3 gap-3">
              <Stat label="Study" value={followed.studyName} />
              <Stat label="Rows" value={followed.rowCount != null ? followed.rowCount.toLocaleString() : '—'} />
              <Stat label="Columns" value={followed.columnCount != null ? followed.columnCount.toLocaleString() : '—'} />
            </div>

            <div className="flex flex-wrap gap-3">
              <Button onClick={() => navigate(`/review/${followed.studyId}`)} icon={<ArrowRight className="h-4 w-4" />}>
                Review mappings
              </Button>
              <Button variant="secondary" onClick={() => navigate(`/quality/${followed.studyId}`)}>
                View quality dashboard
              </Button>
              <Button variant="ghost" onClick={() => setCurrentStudyId(null)}>
                Upload another
              </Button>
            </div>
          </CardBody>
        </Card>
      )}

      {/* Error */}
      {state === 'error' && error && (
        <Card className="border-rose-200 bg-rose-50/50 dark:border-rose-500/30 dark:bg-rose-500/10">
          <CardBody className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-5 w-5 text-rose-600 dark:text-rose-400" />
            <div>
              <h3 className="text-sm font-semibold text-rose-900 dark:text-rose-200">Harmonization failed</h3>
              <p className="mt-0.5 text-sm text-rose-700 dark:text-rose-300">{error}</p>
            </div>
          </CardBody>
        </Card>
      )}

      {/* Selected file → run action on top, options + preview side by side */}
      {file && (
        <>
          <Card>
            <CardBody className="flex items-center justify-between gap-4">
              <div className="flex min-w-0 items-center gap-3">
                <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
                  <FileSpreadsheet className="h-5 w-5" />
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{file.name}</p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">{(file.size / 1024).toFixed(1)} KB</p>
                </div>
              </div>
              <Button
                onClick={handleUpload}
                loading={state === 'uploading'}
                icon={state === 'uploading' ? undefined : <Sparkles className="h-4 w-4" />}
              >
                {state === 'uploading' ? 'Uploading…' : 'Run harmonization'}
              </Button>
            </CardBody>
          </Card>

          <div className={preview ? 'grid gap-5 lg:grid-cols-2 lg:items-stretch' : ''}>
            <Card className="h-full">
              <CardBody className="space-y-5">
                <div>
                  <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">Run mode</p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">Choose which mappers run on this upload.</p>
                  <div className="mt-3 grid gap-2 sm:grid-cols-3">
                    {MODES.map((m) => (
                      <button
                        key={m.value}
                        type="button"
                        onClick={() => setMode(m.value)}
                        className={`rounded-xl border p-3 text-left transition ${
                          mode === m.value
                            ? 'border-primary-400 bg-primary-50 ring-1 ring-primary-200 dark:border-primary-500/60 dark:bg-primary-500/15 dark:ring-primary-500/30'
                            : 'border-slate-200 hover:border-slate-300 dark:border-slate-700 dark:hover:border-slate-600'
                        }`}
                      >
                        <span className="block text-sm font-semibold text-slate-900 dark:text-slate-100">{m.label}</span>
                        <span className="mt-0.5 block text-xs text-slate-500 dark:text-slate-400">{m.desc}</span>
                      </button>
                    ))}
                  </div>
                </div>

                {mode !== 'ontology' && (
                  <div>
                    <label htmlFor="target-standard" className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      Target standard
                    </label>
                    <p className="text-xs text-slate-500 dark:text-slate-400">Which standard schema to map the columns into.</p>
                    <select
                      id="target-standard"
                      className="mt-2 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                      value={targetSchema ?? ''}
                      onChange={(e) => setTargetSchema(e.target.value || undefined)}
                    >
                      <option value="">Default{engineSchemas?.length ? ` (${engineSchemas[0].label})` : ''}</option>
                      {engineSchemas?.map((s) => (
                        <option key={s.key} value={s.key}>
                          {s.label} — {s.fields} fields
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                {mode !== 'schema' && (
                  <div>
                    <label htmlFor="onto-cols" className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      Ontology columns (optional)
                    </label>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Type to pick columns from your file to resolve against ontologies.
                      Leave blank to resolve all columns.
                    </p>
                    <ColumnTokenInput
                      id="onto-cols"
                      value={ontologyColumns}
                      onChange={setOntologyColumns}
                      options={preview?.columns ?? []}
                      placeholder={preview ? 'Start typing a column name…' : 'PRIMARY_SITE, SAMPLE_TYPE'}
                    />
                  </div>
                )}

                <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-slate-800 dark:bg-slate-800/40">
                  <label className="flex cursor-pointer items-start gap-2.5 text-xs text-slate-700 dark:text-slate-300">
                    <input
                      type="checkbox"
                      className="checkbox mt-0.5"
                      checked={effectiveNoEgress}
                      disabled={serverOfflineOnly}
                      onChange={(e) => setNoEgress(e.target.checked)}
                    />
                    <span>
                      <span className="font-semibold text-slate-900 dark:text-slate-100">
                        Strict no-egress / offline NCI EVS mode
                      </span>
                      <span className="mt-0.5 block text-slate-500 dark:text-slate-400">
                        {serverOfflineOnly
                          ? 'Enforced server-wide: Stage-2 ontology lookups use local cached hits only and never contact the external NCI EVS REST API.'
                          : 'When enabled, serves cached NCI EVS hits locally and prevents outbound HTTP calls to api-evsrest.nci.nih.gov during schema mapping.'}
                      </span>
                    </span>
                  </label>
                </div>
              </CardBody>
            </Card>

            {preview && (
              <Card className="h-full">
                <CardBody className="flex h-full flex-col gap-3">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <Table2 className="h-4 w-4 shrink-0 text-slate-400 dark:text-slate-500" />
                      <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">Preview</p>
                      <span className="truncate text-xs text-slate-500 dark:text-slate-400">
                        {preview.columns.length} cols · {preview.rows.length}{preview.truncated ? '+' : ''} rows
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => setPreviewOpen(true)}
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-semibold text-slate-600 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                      Expand
                    </button>
                  </div>
                  <PreviewTable
                    columns={preview.columns}
                    rows={compactPreviewRows(preview.rows)}
                    heightClass="max-h-64 lg:max-h-none lg:min-h-0 lg:flex-1"
                  />
                  <button
                    type="button"
                    onClick={() => setPreviewOpen(true)}
                    className="w-full rounded-lg py-1 text-center text-xs font-semibold text-primary-600 transition hover:bg-primary-50 dark:text-primary-300 dark:hover:bg-primary-500/10"
                  >
                    {preview.rows.length > COMPACT_PREVIEW_ROWS
                      ? `View all ${preview.rows.length}${preview.truncated ? '+' : ''} rows`
                      : 'Open full preview'}
                  </button>
                </CardBody>
              </Card>
            )}
          </div>
        </>
      )}

      {previewOpen && preview && file &&
        createPortal(
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs animate-fade-in"
            onClick={() => setPreviewOpen(false)}
          >
            <div
              className="w-full max-w-6xl overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-pop dark:border-slate-700 dark:bg-slate-900"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
                <div className="flex min-w-0 items-center gap-2">
                  <Table2 className="h-4 w-4 shrink-0 text-slate-400 dark:text-slate-500" />
                  <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{file.name}</p>
                  <span className="shrink-0 text-xs text-slate-500 dark:text-slate-400">
                    {preview.columns.length} columns · {preview.rows.length}{preview.truncated ? '+' : ''} rows
                  </span>
                </div>
                <button
                  type="button"
                  aria-label="Close preview"
                  onClick={() => setPreviewOpen(false)}
                  className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <div className="p-4">
                <PreviewTable columns={preview.columns} rows={preview.rows} heightClass="max-h-[calc(100vh-9rem)]" />
              </div>
            </div>
          </div>,
          document.body,
        )}

      {/* Pipeline explainer + data-handling & external-services disclosure */}
      {!file && !followed && (
        <>
          <Card>
            <CardBody>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">How the pipeline works</h2>
              <p className="mb-5 mt-1 text-xs text-slate-500 dark:text-slate-400">
                Powered by the MetaHarmonizer SchemaMapEngine — a 4-stage cascade.
              </p>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {STAGES.map((s) => (
                  <div key={s.stage} className="rounded-xl border border-slate-100 bg-slate-50/60 p-3 dark:border-slate-800 dark:bg-slate-800/40">
                    <span className={`chip ${s.tone}`}>{s.stage}</span>
                    <p className="mt-2 text-sm font-semibold text-slate-900 dark:text-slate-100">{s.title}</p>
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{s.desc}</p>
                  </div>
                ))}
              </div>
            </CardBody>
          </Card>

          <Card>
            <CardBody className="space-y-3">
              <div className="flex items-start gap-2.5">
                <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-primary-600 dark:text-primary-400" />
                <div className="space-y-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                  <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                    Data handling, external services &amp; documentation
                  </h2>
                  <p>
                    <strong>De-identified metadata only:</strong> never upload protected health information (PHI) or directly identifiable patient records.
                    Guest workspaces are isolated and automatically purged after{' '}
                    <strong>{serverConfig?.anonymous_session_ttl_hours ?? 24} hours</strong>; incomplete account studies expire after{' '}
                    <strong>{serverConfig?.retention_idle_study_days ?? 7} days</strong>.
                  </p>
                  <p>
                    <strong>External services status:</strong>{' '}
                    NCI EVS Stage-2 lookups:{' '}
                    <span className="font-medium text-slate-800 dark:text-slate-100">
                      {serverOfflineOnly ? 'Disabled (strict no-egress mode)' : 'Cached locally (toggle no-egress above to disable outbound lookups)'}
                    </span>
                    {' · '}
                    Stage-4 LLM re-match:{' '}
                    <span className="font-medium text-slate-800 dark:text-slate-100">
                      {serverConfig?.llm_enabled ? 'Enabled on-demand only' : 'Disabled on this server'}
                    </span>.
                    Value-level ontology mapping runs offline against the local pre-indexed FAISS/SQLite knowledge base.
                  </p>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-1">
                    <a
                      href="https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main/docs/curator-guide.md"
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-primary-600 hover:underline dark:text-primary-400"
                    >
                      <BookOpen className="h-3.5 w-3.5" />
                      Curator guide &amp; interpreting results
                    </a>
                    <a
                      href={serverConfig?.license_url ?? 'https://github.com/sehyunohlab/MetaHarmonizerApp/blob/main/LICENSE'}
                      target="_blank"
                      rel="noreferrer"
                      className="font-medium text-primary-600 hover:underline dark:text-primary-400"
                    >
                      {serverConfig?.license ?? 'MIT'} License
                    </a>
                  </div>
                </div>
              </div>
            </CardBody>
          </Card>
        </>
      )}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-emerald-200 bg-white p-3 text-center dark:border-emerald-500/30 dark:bg-slate-900">
      <div className="text-xs text-slate-500 dark:text-slate-400">{label}</div>
      <div className="mt-0.5 truncate text-lg font-bold text-slate-900 dark:text-slate-100" title={value}>
        {value}
      </div>
    </div>
  );
}

function PreviewTable({
  columns,
  rows,
  heightClass = 'max-h-80',
}: {
  columns: string[];
  rows: string[][];
  heightClass?: string;
}) {
  return (
    <div className={`${heightClass} overflow-auto overscroll-contain rounded-lg border border-slate-200 dark:border-slate-800`}>
      <table className="min-w-full border-collapse text-xs">
        <thead className="sticky top-0 bg-slate-50 dark:bg-slate-800">
          <tr>
            <th className="border-b border-r border-slate-200 px-2 py-1.5 text-left font-semibold text-slate-400 dark:border-slate-700 dark:text-slate-500">#</th>
            {columns.map((c, i) => (
              <th
                key={`${c}-${i}`}
                className="whitespace-nowrap border-b border-slate-200 px-3 py-1.5 text-left font-semibold text-slate-700 dark:border-slate-700 dark:text-slate-300"
              >
                {c || <span className="italic text-slate-400 dark:text-slate-500">(unnamed)</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, ri) => (
            <tr key={ri} className="even:bg-slate-50/50 dark:even:bg-slate-800/40">
              <td className="border-r border-slate-200 px-2 py-1 text-slate-400 dark:border-slate-700 dark:text-slate-500">{ri + 1}</td>
              {columns.map((_, ci) => (
                <td key={ci} className="whitespace-nowrap px-3 py-1 text-slate-700 dark:text-slate-300">
                  {row[ci] ?? ''}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

