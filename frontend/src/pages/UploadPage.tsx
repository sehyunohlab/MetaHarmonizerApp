import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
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
  Database,
  FolderOpen,
  Lock,
  ShieldCheck,
} from 'lucide-react';
import { toast } from 'sonner';
import FileUploader from '../components/FileUploader';
import JobsPanel from '../components/JobsPanel';
import ColumnTokenInput from '../components/ColumnTokenInput';
import StatusBadge from '../components/StatusBadge';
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
import { useStudies } from '../hooks/queries';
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
  { value: 'both', label: 'Both', desc: 'Map columns to schema fields, then resolve values to ontology terms' },
  { value: 'schema', label: 'Schema only', desc: 'Map column names to target fields; skip ontology pass' },
  { value: 'ontology', label: 'Ontology only', desc: 'Resolve categorical values to ontology terms' },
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
  const [mode, setMode] = useState<HarmonizeMode>('both');
  const [targetSchema, setTargetSchema] = useState<string | undefined>(undefined);
  const [ontologyColumns, setOntologyColumns] = useState<string[]>([]);
  const [skipExternalNci, setSkipExternalNci] = useState(false);
  const [runningSampleId, setRunningSampleId] = useState<string | null>(null);
  const [preview, setPreview] = useState<ParsedPreview | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);

  const { data: studies } = useStudies();
  const { data: engineSchemas } = useQuery({ queryKey: ['engine-target-schemas'], queryFn: listEngineTargetSchemas });
  const { data: publicSamples } = useQuery({ queryKey: ['public-samples'], queryFn: listPublicSamples });
  const { data: serverConfig } = useQuery({ queryKey: ['server-config'], queryFn: getServerConfig });

  const externalNciEnabled = Boolean(serverConfig?.nci_evs_enabled);
  const effectiveNoEgress = !externalNciEnabled || skipExternalNci;
  const uploadHint = isGuest
    ? `CSV, TSV, or TXT · up to ${serverConfig?.anonymous_max_upload_mb ?? 5} MB · ${(serverConfig?.anonymous_max_upload_rows ?? 500).toLocaleString()} rows · de-identified only`
    : 'CSV, TSV, or TXT · up to 50 MB · de-identified metadata only';

  const [currentStudyId, setCurrentStudyId] = useState<string | null>(null);
  const followed = useMemo(
    () => (currentStudyId ? jobs.find((j) => j.studyId === currentStudyId) ?? null : null),
    [currentStudyId, jobs],
  );
  const recentStudies = useMemo(() => (studies ?? []).slice(0, 6), [studies]);

  const acceptFile = (f: File) => {
    setFile(f);
    setError(null);
    setState('idle');
    setPreview(null);
    setPreviewOpen(false);
    setOntologyColumns([]);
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
      track({
        studyId: res.study_id,
        studyName: res.study_name,
        rowCount: res.row_count,
        columnCount: res.column_count,
      });
      toast.success(`Harmonizing ${res.study_name} — progress shows below.`);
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
      toast.success(`Harmonizing sample "${sample.name}" — progress shows below.`);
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
    <div className="space-y-4">
      <PageHeader
        title="Harmonize study metadata"
        description="Upload a clinical metadata table to map columns to curated target standards and biomedical ontologies."
        icon={<Upload className="h-6 w-6" />}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/guide"
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-2xs transition hover:border-primary-300 hover:text-primary-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:border-primary-500/40 dark:hover:text-primary-300"
            >
              <BookOpen className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
              How to use
            </Link>
            <Link
              to="/about"
              className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-200/80 bg-emerald-50/70 px-3 py-1.5 text-xs font-medium text-emerald-800 transition hover:bg-emerald-100/70 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300 dark:hover:bg-emerald-500/20"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {externalNciEnabled ? 'Privacy & lookups' : 'Local-only · Privacy'}
            </Link>
          </div>
        }
      />

      <PhiUploadConsentDialog
        open={pendingFile !== null}
        remember={rememberConsent}
        onRememberChange={setRememberConsent}
        onAccept={acceptPendingFile}
        onCancel={cancelPendingFile}
      />

      {file ? (
        /* File selected: full-width run bar + side-by-side options & live preview */
        <div className="space-y-5">
          <FileUploader
            onFileSelected={handleFileSelected}
            disabled={state === 'uploading'}
            selectedName={file.name}
            hint={uploadHint}
          />

          <Card>
            <CardBody className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex min-w-0 items-center gap-3">
                <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
                  <FileSpreadsheet className="h-5 w-5" />
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{file.name}</p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    {(file.size / 1024).toFixed(1)} KB
                    {preview ? ` · ${preview.columns.length} columns · ${preview.rows.length}${preview.truncated ? '+' : ''} rows` : ''}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={state === 'uploading'}
                  onClick={() => {
                    setFile(null);
                    setPreview(null);
                    setError(null);
                  }}
                >
                  Clear
                </Button>
                <Button
                  onClick={handleUpload}
                  loading={state === 'uploading'}
                  icon={state === 'uploading' ? undefined : <Sparkles className="h-4 w-4" />}
                >
                  {state === 'uploading' ? 'Uploading…' : 'Run harmonization'}
                </Button>
              </div>
            </CardBody>
          </Card>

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

          <div className={preview ? 'grid gap-5 lg:grid-cols-12 lg:items-stretch' : ''}>
            <Card className={preview ? 'h-full lg:col-span-5' : 'h-full'}>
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
                    <p className="text-xs text-slate-500 dark:text-slate-400">Which target schema to map your columns into.</p>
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
                      Restrict value-to-ontology matching to specific columns, or leave blank for all.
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

                {/* Only show the local-only opt-out if the operator actually enabled external NCI EVS lookups */}
                {externalNciEnabled && (
                  <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-slate-800 dark:bg-slate-800/40">
                    <label className="flex cursor-pointer items-start gap-2.5 text-xs text-slate-700 dark:text-slate-300">
                      <input
                        type="checkbox"
                        className="checkbox mt-0.5"
                        checked={skipExternalNci}
                        onChange={(e) => setSkipExternalNci(e.target.checked)}
                      />
                      <span>
                        <span className="inline-flex items-center gap-1 font-semibold text-slate-900 dark:text-slate-100">
                          <Lock className="h-3 w-3 text-slate-400" />
                          Keep all values local (skip external NCI lookup)
                        </span>
                        <span className="mt-0.5 block text-slate-500 dark:text-slate-400">
                          Use only locally cached terminology hits and never send column values to the external NCI EVS API.
                        </span>
                      </span>
                    </label>
                  </div>
                )}
              </CardBody>
            </Card>

            {preview && (
              <Card className="h-full lg:col-span-7">
                <CardBody className="flex h-full flex-col gap-3">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <Table2 className="h-4 w-4 shrink-0 text-slate-400 dark:text-slate-500" />
                      <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">File preview</p>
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
                    heightClass="max-h-72 lg:max-h-none lg:min-h-0 lg:flex-1"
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
        </div>
      ) : (
        /* Default workspace: balanced full-width grid that fits cleanly inside a desktop viewport */
        <div className="space-y-4">
          {/* Row 1: Equal-height upload dropzone (7 cols) + installed target standards (5 cols) */}
          <div className="grid gap-4 lg:grid-cols-12 lg:items-stretch">
            <div className="lg:col-span-7">
              <FileUploader
                onFileSelected={handleFileSelected}
                disabled={state === 'uploading'}
                selectedName={null}
                hint={uploadHint}
              />
            </div>

            {engineSchemas && engineSchemas.length > 0 && (
              <Card className="lg:col-span-5">
                <CardBody className="flex h-full flex-col justify-between gap-2.5 p-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Database className="h-4 w-4 text-primary-600 dark:text-primary-400" />
                      <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        Installed target schemas
                      </h2>
                    </div>
                    <span className="text-[11px] text-slate-400 dark:text-slate-500">
                      Selectable after upload
                    </span>
                  </div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {engineSchemas.map((schema, idx) => (
                      <div
                        key={schema.key}
                        className="flex flex-col justify-between rounded-xl border border-slate-200/80 bg-slate-50/70 px-3 py-2 dark:border-slate-800 dark:bg-slate-800/40"
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="truncate text-xs font-semibold text-slate-800 dark:text-slate-100" title={schema.label}>
                            {schema.label}
                          </span>
                          {idx === 0 && (
                            <span className="shrink-0 rounded bg-primary-50 px-1.5 py-0.5 text-[10px] font-semibold text-primary-700 dark:bg-primary-500/15 dark:text-primary-300">
                              Default
                            </span>
                          )}
                        </div>
                        <span className="mt-0.5 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                          {schema.fields} fields
                        </span>
                      </div>
                    ))}
                  </div>
                </CardBody>
              </Card>
            )}
          </div>

          <JobsPanel />

          {done && followed && (
            <Card className="border-emerald-200 bg-emerald-50/40 dark:border-emerald-500/30 dark:bg-emerald-500/10">
              <CardBody className="flex flex-wrap items-center justify-between gap-4 p-4">
                <div className="flex items-start gap-3">
                  <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <div>
                    <h3 className="text-sm font-semibold text-emerald-900 dark:text-emerald-200">
                      Harmonization complete — {followed.studyName}
                    </h3>
                    <p className="mt-0.5 text-xs text-emerald-700 dark:text-emerald-300">
                      {followed.rowCount != null ? `${followed.rowCount.toLocaleString()} rows` : ''}
                      {followed.columnCount != null ? ` · ${followed.columnCount.toLocaleString()} columns` : ''}
                      {followed.message ? ` · ${followed.message}` : ' · Ready for review.'}
                    </p>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" onClick={() => navigate(`/review/${followed.studyId}`)} icon={<ArrowRight className="h-4 w-4" />}>
                    Review mappings
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => navigate(`/export/${followed.studyId}`)}>
                    Preview &amp; export
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setCurrentStudyId(null)}>
                    Dismiss
                  </Button>
                </div>
              </CardBody>
            </Card>
          )}

          {state === 'error' && error && (
            <Card className="border-rose-200 bg-rose-50/50 dark:border-rose-500/30 dark:bg-rose-500/10">
              <CardBody className="flex items-start gap-3 p-4">
                <AlertCircle className="mt-0.5 h-5 w-5 text-rose-600 dark:text-rose-400" />
                <div>
                  <h3 className="text-sm font-semibold text-rose-900 dark:text-rose-200">Harmonization failed</h3>
                  <p className="mt-0.5 text-sm text-rose-700 dark:text-rose-300">{error}</p>
                </div>
              </CardBody>
            </Card>
          )}

          {/* Row 2: Compact full-width side-by-side public sample datasets */}
          {publicSamples && publicSamples.length > 0 && (
            <section aria-label="Executable public samples" className="space-y-2.5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Try an executable public sample
                </h2>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Run a bundled de-identified dataset through the live pipeline, or download the raw CSV.
                </p>
              </div>
              <div className="grid gap-3 md:grid-cols-2">
                {publicSamples.map((sample) => (
                  <Card key={sample.id}>
                    <CardBody className="flex h-full flex-col justify-between gap-3 p-4">
                      <div className="flex items-start justify-between gap-2.5">
                        <div className="min-w-0">
                          <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{sample.name}</p>
                          <p className="mt-0.5 line-clamp-2 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                            {sample.description}
                          </p>
                        </div>
                        <span className="shrink-0 rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                          {sample.target_schema}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 dark:border-slate-800">
                        <span className="text-[11px] text-slate-500 dark:text-slate-400">
                          {sample.rows} rows · {sample.columns} cols · {sample.license}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <a
                            href={sample.download_url}
                            download={sample.filename}
                            title={`Download ${sample.filename}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                          >
                            <Download className="h-3.5 w-3.5" />
                            CSV
                          </a>
                          <Button
                            size="sm"
                            loading={runningSampleId === sample.id}
                            disabled={runningSampleId !== null}
                            onClick={() => handleRunSample(sample)}
                            icon={runningSampleId === sample.id ? undefined : <Play className="h-3.5 w-3.5" />}
                          >
                            Run sample
                          </Button>
                        </div>
                      </div>
                    </CardBody>
                  </Card>
                ))}
              </div>
            </section>
          )}

          {/* Row 3: Full-width compact Active studies worklist */}
          <Card>
            <CardBody className="p-4">
              {recentStudies.length === 0 ? (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <FolderOpen className="h-4 w-4 text-slate-400" />
                    <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">Active studies</span>
                    <span className="text-xs text-slate-500 dark:text-slate-400">
                      No studies yet — upload a CSV/TSV above or run a sample dataset.
                    </span>
                  </div>
                  <Link
                    to="/guide"
                    className="inline-flex items-center gap-1 text-xs font-medium text-primary-600 hover:underline dark:text-primary-400"
                  >
                    See step-by-step walkthrough
                    <ArrowRight className="h-3 w-3" />
                  </Link>
                </div>
              ) : (
                <div className="space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <FolderOpen className="h-4 w-4 text-slate-400" />
                      <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Active studies</h2>
                    </div>
                    <Link
                      to="/review"
                      className="text-xs font-medium text-primary-600 hover:underline dark:text-primary-400"
                    >
                      View all ({studies?.length})
                    </Link>
                  </div>
                  <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                    {recentStudies.map((study) => (
                      <li key={study.id} className="flex flex-wrap items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                        <div className="min-w-0 flex-1">
                          <Link
                            to={`/review/${study.id}`}
                            className="block truncate text-sm font-medium text-slate-900 hover:text-primary-600 dark:text-slate-100 dark:hover:text-primary-400"
                          >
                            {study.name}
                          </Link>
                          <p className="text-xs text-slate-400 dark:text-slate-500">
                            {study.row_count ?? '—'} rows · {study.column_count ?? '—'} cols
                          </p>
                        </div>
                        <div className="flex items-center gap-2">
                          <StatusBadge status={study.status} />
                          <Link
                            to={`/review/${study.id}`}
                            className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                          >
                            Review
                          </Link>
                          <Link
                            to={`/export/${study.id}`}
                            className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                          >
                            Export
                          </Link>
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </CardBody>
          </Card>
        </div>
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

