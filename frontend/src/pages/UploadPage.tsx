import { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { Link, useNavigate } from 'react-router-dom';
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
  Database,
  FolderOpen,
  Lock,
  Search,
  HelpCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import FileUploader from '../components/FileUploader';
import JobsPanel from '../components/JobsPanel';
import ColumnTokenInput from '../components/ColumnTokenInput';
import Badge from '../components/ui/Badge';
import PageHeader from '../components/ui/PageHeader';
import { Card, CardBody } from '../components/ui/Card';
import Button from '../components/ui/Button';
import { ErrorState } from '../components/ui/Feedback';

const SchemaCompareModal = lazy(() => import('../components/SchemaCompareModal'));
import {
  uploadAndHarmonize,
  listEngineTargetSchemas,
  listPublicSamples,
  runPublicSample,
  getServerConfig,
  type HarmonizeMode,
} from '../api/client';
import { useStudies } from '../hooks/queries';
import { headerLabel } from '../lib/columnLabels';
import { parseDelimitedPreview, type ParsedPreview } from '../lib/parseDelimited';
import { useJobs } from '../context/JobsContext';
import { useAuth } from '../context/AuthContext';
import { ApiError } from '../api/http';
import { COMPACT_PREVIEW_ROWS, compactPreviewRows } from '../lib/previewRows';
import PhiUploadConsentDialog from '../components/PhiUploadConsentDialog';
import { hasRememberedPhiConsent, rememberPhiConsent } from '../lib/uploadConsent';
import { handleRovingKey } from '../lib/rovingFocus';
import { nextJobAnnouncement } from '../lib/jobPresentation';
import { formatCount, formatFileSize, pluralize, studyStatusLabel } from '../lib/format';
import type { PublicSample } from '../api/types';

type UploadState = 'idle' | 'uploading' | 'error';

const MODES: { value: HarmonizeMode; label: string; desc: string }[] = [
  { value: 'both', label: 'Both', desc: 'Schema + ontology' },
  { value: 'schema', label: 'Schema only', desc: 'Columns only' },
  { value: 'ontology', label: 'Ontology only', desc: 'Values only' },
];

/** Studies listed on the Upload page before "Show all". */
const STUDY_LIST_PREVIEW = 8;

/** "12 columns · 500+ rows"; "+" when the preview stopped before the end of the file. */
function previewShape(preview: ParsedPreview): string {
  const rows = preview.truncated
    ? `${formatCount(preview.rows.length)}+ rows`
    : pluralize(preview.rows.length, 'row');
  return `${pluralize(preview.columns.length, 'column')} · ${rows}`;
}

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
  const [schemaGuideOpen, setSchemaGuideOpen] = useState(false);
  const [studySearch, setStudySearch] = useState('');
  const [showAllStudies, setShowAllStudies] = useState(false);

  const { data: studies, isError: studiesFailed, error: studiesError, refetch: refetchStudies } = useStudies();
  const { data: engineSchemas } = useQuery({
    queryKey: ['engine-target-schemas'],
    queryFn: listEngineTargetSchemas,
    staleTime: 5 * 60_000,
  });
  const { data: publicSamples } = useQuery({
    queryKey: ['public-samples'],
    queryFn: listPublicSamples,
    staleTime: 5 * 60_000,
  });
  const { data: serverConfig } = useQuery({
    queryKey: ['server-config'],
    queryFn: getServerConfig,
    staleTime: 5 * 60_000,
  });

  const externalNciEnabled = Boolean(serverConfig?.nci_evs_enabled);
  const effectiveNoEgress = !externalNciEnabled || skipExternalNci;
  const uploadHint = isGuest
    ? `CSV, TSV, or TXT · up to ${serverConfig?.anonymous_max_upload_mb ?? 5} MB · ${pluralize(serverConfig?.anonymous_max_upload_rows ?? 500, 'row')} · de-identified only`
    : 'CSV, TSV, or TXT · up to 50 MB · de-identified metadata only';

  const [currentStudyId, setCurrentStudyId] = useState<string | null>(null);
  const followed = useMemo(
    () => (currentStudyId ? jobs.find((j) => j.studyId === currentStudyId) ?? null : null),
    [currentStudyId, jobs],
  );
  // Seeded from the current jobs so opening the page announces nothing.
  const [jobAnnouncement, setJobAnnouncement] = useState(() => nextJobAnnouncement(jobs, null));
  useEffect(() => setJobAnnouncement((prev) => nextJobAnnouncement(jobs, prev)), [jobs]);
  const matchingStudies = useMemo(() => {
    const list = studies ?? [];
    const q = studySearch.trim().toLowerCase();
    return q ? list.filter((s) => s.name.toLowerCase().includes(q)) : list;
  }, [studies, studySearch]);
  const recentStudies = showAllStudies ? matchingStudies : matchingStudies.slice(0, STUDY_LIST_PREVIEW);
  const selectedSchemaKey = targetSchema ?? engineSchemas?.[0]?.key ?? '';
  const schemaFocusIndex = Math.max(0, engineSchemas?.findIndex((s) => s.key === selectedSchemaKey) ?? 0);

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
        targetSchema: selectedSchemaKey || undefined,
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

  return (
    <div className="space-y-4">
      <PageHeader
        title="Harmonize study metadata"
        description="Drop a clinical metadata table to map column headers to curated standards and resolve values to biomedical ontologies."
        icon={<Upload className="h-6 w-6" />}
      />

      <p role="status" className="sr-only">{jobAnnouncement?.text}</p>

      <PhiUploadConsentDialog
        open={pendingFile !== null}
        remember={rememberConsent}
        onRememberChange={setRememberConsent}
        onAccept={acceptPendingFile}
        onCancel={cancelPendingFile}
      />

      {schemaGuideOpen && (
        <Suspense fallback={null}>
          <SchemaCompareModal
            open={schemaGuideOpen}
            onClose={() => setSchemaGuideOpen(false)}
            liveSchemas={engineSchemas}
            selectedKey={selectedSchemaKey}
            onSelect={(key, isDefault) => setTargetSchema(isDefault ? undefined : key)}
          />
        </Suspense>
      )}

      {file ? (
        /* File selected: single compact action bar + balanced side-by-side options & preview (fits desktop viewport without page scroll) */
        <div className="space-y-3.5">
          <Card>
            <CardBody className="flex flex-wrap items-center justify-between gap-3 p-3.5">
              <div className="flex min-w-0 items-center gap-3">
                <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
                  <FileSpreadsheet className="h-4.5 w-4.5" />
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{file.name}</p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    {formatFileSize(file.size)}
                    {preview ? ` · ${previewShape(preview)}` : ''}
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <label className="relative inline-flex cursor-pointer items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-slate-50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary-600 has-[:focus-visible]:ring-offset-2 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:has-[:focus-visible]:ring-primary-400 dark:has-[:focus-visible]:ring-offset-slate-950">
                  <Upload className="h-3.5 w-3.5" />
                  Replace
                  <input
                    type="file"
                    className="sr-only"
                    accept=".csv,.tsv,.txt"
                    disabled={state === 'uploading'}
                    onChange={(e) => {
                      const next = e.target.files?.[0];
                      if (next) handleFileSelected(next);
                      e.target.value = '';
                    }}
                  />
                </label>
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
                  size="sm"
                  onClick={handleUpload}
                  loading={state === 'uploading'}
                  icon={state === 'uploading' ? undefined : <Sparkles className="h-3.5 w-3.5" />}
                >
                  {state === 'uploading' ? 'Uploading…' : 'Run harmonization'}
                </Button>
              </div>
            </CardBody>
          </Card>

          {state === 'error' && error && (
            <Card role="alert" className="border-rose-200 bg-rose-50/50 dark:border-rose-500/30 dark:bg-rose-500/10">
              <CardBody className="flex items-start gap-3 p-3.5">
                <AlertCircle className="mt-0.5 h-5 w-5 text-rose-600 dark:text-rose-400" />
                <div>
                  <h3 className="text-sm font-semibold text-rose-900 dark:text-rose-200">Couldn't start harmonization</h3>
                  <p className="mt-0.5 text-sm text-rose-700 dark:text-rose-300">{error}</p>
                </div>
              </CardBody>
            </Card>
          )}

          <div className={preview ? 'grid gap-4 lg:grid-cols-12 lg:items-stretch' : ''}>
            <Card className={preview ? 'h-full lg:col-span-5' : 'h-full'}>
              <CardBody className="space-y-3.5 p-4">
                <div>
                  <p id="run-mode-label" className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">Run mode</p>
                  <div role="radiogroup" aria-labelledby="run-mode-label" className="mt-2 grid grid-cols-3 gap-2">
                    {MODES.map((m, i) => (
                      <button
                        key={m.value}
                        type="button"
                        role="radio"
                        aria-checked={mode === m.value}
                        tabIndex={mode === m.value ? 0 : -1}
                        onClick={() => setMode(m.value)}
                        onKeyDown={(e) => handleRovingKey(e, i, MODES.length, (next) => setMode(MODES[next].value))}
                        className={`rounded-xl border px-2.5 py-2 text-left transition ${
                          mode === m.value
                            ? 'border-primary-400 bg-primary-50 ring-1 ring-primary-200 dark:border-primary-500/60 dark:bg-primary-500/15 dark:ring-primary-500/30'
                            : 'border-slate-200 hover:border-slate-300 dark:border-slate-700 dark:hover:border-slate-600'
                        }`}
                      >
                        <span className="flex items-center justify-between gap-1 text-xs font-semibold text-slate-900 dark:text-slate-100">
                          {m.label}
                          {mode === m.value && <CheckCircle2 aria-hidden className="h-3.5 w-3.5 shrink-0 text-primary-600 dark:text-primary-400" />}
                        </span>
                        <span className="mt-0.5 block truncate text-[11px] text-slate-500 dark:text-slate-400">{m.desc}</span>
                      </button>
                    ))}
                  </div>
                </div>

                {mode !== 'ontology' && (
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <label htmlFor="target-standard" className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                        Target standard
                      </label>
                      <button
                        type="button"
                        onClick={() => setSchemaGuideOpen(true)}
                        className="inline-flex items-center gap-1 text-[11px] font-medium text-primary-600 hover:underline dark:text-primary-400"
                      >
                        <HelpCircle className="h-3 w-3" />
                        Compare standards
                      </button>
                    </div>
                    <select
                      id="target-standard"
                      className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                      value={targetSchema ?? ''}
                      onChange={(e) => setTargetSchema(e.target.value || undefined)}
                    >
                      <option value="">{engineSchemas?.length ? `Default: ${engineSchemas[0].label}` : 'Default'}</option>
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
                    <label htmlFor="onto-cols" className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                      Ontology columns (optional)
                    </label>
                    <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                      Leave blank to resolve all ontology-backed columns.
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
                  <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-2.5 dark:border-slate-800 dark:bg-slate-800/40">
                    <label className="flex cursor-pointer items-start gap-2 text-xs text-slate-700 dark:text-slate-300">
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
                      </span>
                    </label>
                  </div>
                )}
              </CardBody>
            </Card>

            {preview && (
              <Card className="h-full lg:col-span-7">
                <CardBody className="flex h-full flex-col gap-2.5 p-4">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <Table2 className="h-4 w-4 shrink-0 text-slate-400 dark:text-slate-500" />
                      <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">File preview</p>
                      <span className="truncate text-xs text-slate-500 dark:text-slate-400">
                        {previewShape(preview)}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => setPreviewOpen(true)}
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-600 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                      {preview.rows.length > COMPACT_PREVIEW_ROWS ? `Expand (${formatCount(preview.rows.length)}${preview.truncated ? '+' : ''})` : 'Expand'}
                    </button>
                  </div>
                  <PreviewTable
                    columns={preview.columns}
                    rows={compactPreviewRows(preview.rows)}
                    heightClass="max-h-60 lg:max-h-[250px] lg:min-h-0 lg:flex-1"
                  />
                </CardBody>
              </Card>
            )}
          </div>
        </div>
      ) : (
        /* Option A: Minimal Action-First Workbench (interactive target standard + dropzone + inline samples + studies worklist) */
        <div className="space-y-4">
          <Card>
            <CardBody className="space-y-3.5 p-4 sm:p-5">
              {/* Interactive Target Standard selector right inside the upload workbench */}
              {engineSchemas && engineSchemas.length > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-100 pb-3 dark:border-slate-800">
                  <div className="flex items-center gap-2 text-xs font-semibold text-slate-700 dark:text-slate-200">
                    <Database className="h-3.5 w-3.5 text-primary-600 dark:text-primary-400" />
                    <span>Target standard</span>
                    <button
                      type="button"
                      onClick={() => setSchemaGuideOpen(true)}
                      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-primary-600 transition hover:bg-primary-50 dark:text-primary-400 dark:hover:bg-primary-500/15"
                      title="Compare target standards and see when to use each"
                    >
                      <HelpCircle className="h-3 w-3" />
                      Compare
                    </button>
                  </div>
                  <div
                    role="radiogroup"
                    aria-label="Target standard"
                    className="flex flex-wrap items-center gap-1.5"
                  >
                    {engineSchemas.map((schema, idx) => {
                      const active = selectedSchemaKey === schema.key;
                      const pick = (i: number) => setTargetSchema(i === 0 ? undefined : engineSchemas[i].key);
                      return (
                        <button
                          key={schema.key}
                          type="button"
                          role="radio"
                          aria-checked={active}
                          tabIndex={idx === schemaFocusIndex ? 0 : -1}
                          onClick={() => pick(idx)}
                          onKeyDown={(e) => handleRovingKey(e, idx, engineSchemas.length, pick)}
                          className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1 text-xs font-medium transition ${
                            active
                              ? 'border-primary-300 bg-primary-50 text-primary-800 ring-1 ring-inset ring-primary-200 dark:border-primary-500/50 dark:bg-primary-500/15 dark:text-primary-200 dark:ring-primary-500/30'
                              : 'border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:border-slate-600 dark:hover:text-slate-100'
                          }`}
                        >
                          <span>{schema.label}</span>
                          <span className="font-mono text-[10px] opacity-70">{schema.fields}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Primary full-width upload dropzone */}
              <FileUploader
                onFileSelected={handleFileSelected}
                disabled={state === 'uploading'}
                selectedName={null}
                hint={uploadHint}
              />

              {/* Compact single-line inline public sample strip */}
              {publicSamples && publicSamples.length > 0 && (
                <div
                  aria-label="Executable public samples"
                  className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3 text-xs dark:border-slate-800"
                >
                  <span className="font-medium text-slate-500 dark:text-slate-400">
                    Try a sample:
                  </span>
                  {publicSamples.map((sample) => (
                    <div
                      key={sample.id}
                      className="inline-flex items-center overflow-hidden rounded-xl border border-slate-200 bg-slate-50/70 dark:border-slate-700 dark:bg-slate-800/50"
                    >
                      <button
                        type="button"
                        disabled={runningSampleId !== null}
                        onClick={() => handleRunSample(sample)}
                        title={sample.description}
                        aria-label={`Run sample: ${sample.name}`}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 font-medium text-slate-700 transition hover:bg-primary-50 hover:text-primary-700 disabled:opacity-50 dark:text-slate-200 dark:hover:bg-primary-500/15 dark:hover:text-primary-300"
                      >
                        <Play className="h-3 w-3 shrink-0 text-primary-600 dark:text-primary-400" />
                        <span>{runningSampleId === sample.id ? 'Starting…' : sample.name}</span>
                        <span className="hidden font-mono text-[10px] text-slate-400 sm:inline">
                          {sample.rows}×{sample.columns}
                        </span>
                      </button>
                      <a
                        href={sample.download_url}
                        download={sample.filename}
                        title={`Download raw ${sample.filename}`}
                        aria-label={`Download ${sample.filename}`}
                        className="inline-flex items-center gap-1 border-l border-slate-200 px-2 py-1 text-[11px] text-slate-500 transition hover:bg-slate-100 hover:text-slate-800 dark:border-slate-700 dark:text-slate-400 dark:hover:bg-slate-700 dark:hover:text-slate-100"
                      >
                        <Download className="h-3 w-3" />
                        CSV
                      </a>
                    </div>
                  ))}
                </div>
              )}
            </CardBody>
          </Card>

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
                      {followed.rowCount != null ? pluralize(followed.rowCount, 'row') : ''}
                      {followed.columnCount != null ? ` · ${pluralize(followed.columnCount, 'column')}` : ''}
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
            <Card role="alert" className="border-rose-200 bg-rose-50/50 dark:border-rose-500/30 dark:bg-rose-500/10">
              <CardBody className="flex items-start gap-3 p-4">
                <AlertCircle className="mt-0.5 h-5 w-5 text-rose-600 dark:text-rose-400" />
                <div>
                  <h3 className="text-sm font-semibold text-rose-900 dark:text-rose-200">Couldn't start harmonization</h3>
                  <p className="mt-0.5 text-sm text-rose-700 dark:text-rose-300">{error}</p>
                </div>
              </CardBody>
            </Card>
          )}

          {/* Full-width Your Studies Worklist */}
          <Card>
            <CardBody className="p-4">
              {studiesFailed && !studies ? (
                <ErrorState title="Couldn't load your studies" error={studiesError} onRetry={() => refetchStudies()} />
              ) : (studies?.length ?? 0) === 0 ? (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <FolderOpen className="h-4 w-4 text-slate-400" />
                    <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">Active studies</span>
                    <span className="text-xs text-slate-500 dark:text-slate-400">
                      No studies yet — drop a CSV/TSV above or click a sample chip to begin.
                    </span>
                  </div>
                  <Link
                    to="/guide"
                    className="inline-flex items-center gap-1 text-xs font-medium text-primary-600 hover:underline dark:text-primary-400"
                  >
                    How to use
                    <ArrowRight className="h-3 w-3" />
                  </Link>
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <FolderOpen className="h-4 w-4 text-slate-400" />
                      <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        Active studies
                      </h2>
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                        {studies?.length}
                      </span>
                    </div>
                    <div className="flex items-center gap-2.5">
                      {(studies?.length ?? 0) > 3 && (
                        <label className="relative">
                          <span className="sr-only">Filter studies</span>
                          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                          <input
                            type="search"
                            value={studySearch}
                            onChange={(e) => setStudySearch(e.target.value)}
                            placeholder="Filter studies…"
                            className="w-44 rounded-lg border border-slate-200 bg-white py-1 pl-7 pr-2.5 text-xs text-slate-700 outline-hidden focus:border-primary-400 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
                          />
                        </label>
                      )}
                      <Link
                        to="/review"
                        className="text-xs font-medium text-primary-600 hover:underline dark:text-primary-400"
                      >
                        View all
                      </Link>
                    </div>
                  </div>
                  {recentStudies.length === 0 ? (
                    <p className="py-3 text-center text-xs text-slate-500 dark:text-slate-400">
                      No studies match &ldquo;{studySearch}&rdquo;.
                    </p>
                  ) : (
                    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                      {recentStudies.map((study) => (
                        <li key={study.id} className="flex flex-wrap items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                          <div className="min-w-0 flex-1">
                            <Link
                              to={`/review/${study.id}`}
                              title={study.name}
                              className="block truncate text-sm font-medium text-slate-900 hover:text-primary-600 dark:text-slate-100 dark:hover:text-primary-400"
                            >
                              {study.name}
                            </Link>
                            <p className="text-xs text-slate-400 dark:text-slate-500">
                              {pluralize(study.row_count, 'row')} · {pluralize(study.column_count, 'column')}
                            </p>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <Badge tone="slate">{studyStatusLabel(study.status)}</Badge>
                            <Link
                              to={`/review/${study.id}`}
                              className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 transition hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                            >
                              Schema
                            </Link>
                            <Link
                              to={`/ontology/${study.id}`}
                              className="hidden rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 transition hover:bg-slate-50 sm:inline-block dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                            >
                              Ontology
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
                  )}
                  {matchingStudies.length > STUDY_LIST_PREVIEW && (
                    <button
                      type="button"
                      onClick={() => setShowAllStudies((all) => !all)}
                      className="text-xs font-medium text-primary-600 hover:underline dark:text-primary-400"
                    >
                      {showAllStudies ? 'Show fewer' : `Show all ${formatCount(matchingStudies.length)} studies`}
                    </button>
                  )}
                </div>
              )}
            </CardBody>
          </Card>
        </div>
      )}

      {preview && file && (
        <Dialog.Root open={previewOpen} onOpenChange={setPreviewOpen}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-xs animate-fade-in" />
            <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-6xl -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-pop focus:outline-hidden dark:border-slate-700 dark:bg-slate-900">
              <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
                <div className="flex min-w-0 items-center gap-2">
                  <Table2 className="h-4 w-4 shrink-0 text-slate-400 dark:text-slate-500" />
                  <Dialog.Title className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">{file.name}</Dialog.Title>
                  <Dialog.Description className="shrink-0 text-xs text-slate-500 dark:text-slate-400">
                    {previewShape(preview)}
                  </Dialog.Description>
                </div>
                <Dialog.Close asChild>
                  <button
                    type="button"
                    aria-label="Close preview"
                    className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </Dialog.Close>
              </div>
              <div className="p-4">
                <PreviewTable columns={preview.columns} rows={preview.rows} heightClass="max-h-[calc(100vh-9rem)]" />
              </div>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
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
            {columns.map((c, i) => {
              const label = headerLabel(c);
              return (
                <th
                  key={`${c}-${i}`}
                  className="whitespace-nowrap border-b border-slate-200 px-3 py-1.5 text-left font-semibold text-slate-700 dark:border-slate-700 dark:text-slate-300"
                >
                  {label.placeholder ? <span className="italic text-slate-400 dark:text-slate-500">{label.text}</span> : label.text}
                </th>
              );
            })}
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

