import { useState } from 'react';
import { Database, Download, FileJson, FileText, FolderArchive, Share2, Tags } from 'lucide-react';
import { downloadExport, downloadLabeledExport } from '../../api/client';
import { Card, CardBody } from '../../components/ui/Card';
import CompleteStudyButton from '../../components/CompleteStudyButton';
import { useAuth } from '../../context/AuthContext';
import { useGuestLifetime } from '../../hooks/queries';
import { useExportDownload } from './useExportDownload';

const DATA_EXPORTS = [
  {
    icon: FileText,
    title: 'Harmonized CSV',
    desc: 'Table with columns renamed to curated schema fields and ontology IDs added.',
    format: 'harmonized' as const,
    tone: 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-400',
  },
  {
    icon: Database,
    title: 'cBioPortal Format',
    desc: 'Tab-separated clinical file with cBioPortal header lines ready for import.',
    format: 'cbioportal' as const,
    tone: 'bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300',
  },
  {
    icon: FolderArchive,
    title: 'cBioPortal Study Folder (ZIP)',
    desc: 'Complete study bundle (meta + clinical files) ready for validateData.py.',
    format: 'cbioportal-study' as const,
    tone: 'bg-indigo-50 text-indigo-600 dark:bg-indigo-500/15 dark:text-indigo-300',
  },
];

const PROVENANCE_EXPORTS = [
  {
    icon: Share2,
    title: 'SSSOM Mapping TSV',
    desc: 'Standardized SSSOM 1.0 TSV with YAML curie_map metadata and SEMAPV justifications.',
    format: 'sssom' as const,
    tone: 'bg-teal-50 text-teal-600 dark:bg-teal-500/15 dark:text-teal-300',
  },
  {
    icon: FileJson,
    title: 'Mapping Report (JSON)',
    desc: 'Full audit trail of mapping decisions, curator edits, and study metadata.',
    format: 'report' as const,
    tone: 'bg-purple-50 text-purple-600 dark:bg-purple-500/15 dark:text-purple-300',
  },
];

export function ExportDownloads({ studyId, studyName }: { studyId: string; studyName?: string }) {
  const { downloading, run } = useExportDownload();
  const { isGuest } = useAuth();
  const guestLifetime = useGuestLifetime();
  const [humanOnly, setHumanOnly] = useState(false);

  return (
    <div className="space-y-4">
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
          Harmonized data
        </h2>
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
          {DATA_EXPORTS.map(({ icon: Icon, title, desc, format, tone }) => (
            <Card key={format} className="flex flex-col transition hover:shadow-card">
              <CardBody className="flex flex-1 flex-col justify-between gap-3 p-4">
                <div className="flex items-start gap-3.5">
                  <div className={`grid h-10 w-10 shrink-0 place-items-center rounded-xl ${tone}`}>
                    <Icon className="h-5 w-5" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">{desc}</p>
                  </div>
                </div>
                <div className="flex justify-end">
                  <button
                    type="button"
                    aria-label={`Download ${title}`}
                    disabled={downloading !== null}
                    onClick={() => run(format, () => downloadExport(studyId, format))}
                    className="btn-primary btn-sm disabled:cursor-wait disabled:opacity-60"
                  >
                    <Download className="h-4 w-4" />
                    {downloading === format ? 'Preparing…' : 'Download'}
                  </button>
                </div>
              </CardBody>
            </Card>
          ))}
        </div>
      </section>

      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
          Standards &amp; provenance
        </h2>
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
          {PROVENANCE_EXPORTS.map(({ icon: Icon, title, desc, format, tone }) => (
            <Card key={format} className="flex flex-col transition hover:shadow-card">
              <CardBody className="flex flex-1 flex-col justify-between gap-3 p-4">
                <div className="flex items-start gap-3.5">
                  <div className={`grid h-10 w-10 shrink-0 place-items-center rounded-xl ${tone}`}>
                    <Icon className="h-5 w-5" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">{desc}</p>
                  </div>
                </div>
                <div className="flex justify-end">
                  <button
                    type="button"
                    aria-label={`Download ${title}`}
                    disabled={downloading !== null}
                    onClick={() => run(format, () => downloadExport(studyId, format))}
                    className="btn-primary btn-sm disabled:cursor-wait disabled:opacity-60"
                  >
                    <Download className="h-4 w-4" />
                    {downloading === format ? 'Preparing…' : 'Download'}
                  </button>
                </div>
              </CardBody>
            </Card>
          ))}

          {/* Labeled dataset (G9) — accepted mappings with explicit provenance */}
          <Card className="flex flex-col transition hover:shadow-card">
            <CardBody className="flex flex-1 flex-col justify-between gap-3 p-4">
              <div className="flex items-start gap-3.5">
                <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300">
                  <Tags className="h-5 w-5" />
                </div>
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Labeled Dataset</h3>
                  <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                    Accepted mappings with decision provenance and ontology snapshot version.
                  </p>
                  <label className="mt-2 inline-flex cursor-pointer items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={humanOnly}
                      onChange={(e) => setHumanOnly(e.target.checked)}
                    />
                    Human-confirmed only
                  </label>
                </div>
              </div>
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  aria-label="Download Labeled Dataset CSV"
                  disabled={downloading !== null}
                  onClick={() => run('labeled-csv', () => downloadLabeledExport(studyId, 'csv', humanOnly))}
                  className="btn-secondary btn-sm disabled:cursor-wait disabled:opacity-60"
                >
                  <Download className="h-4 w-4" />
                  {downloading === 'labeled-csv' ? 'Preparing…' : 'CSV'}
                </button>
                <button
                  type="button"
                  aria-label="Download Labeled Dataset JSONL"
                  disabled={downloading !== null}
                  onClick={() => run('labeled-jsonl', () => downloadLabeledExport(studyId, 'jsonl', humanOnly))}
                  className="btn-secondary btn-sm disabled:cursor-wait disabled:opacity-60"
                >
                  <Download className="h-4 w-4" />
                  {downloading === 'labeled-jsonl' ? 'Preparing…' : 'JSONL'}
                </button>
              </div>
            </CardBody>
          </Card>
        </div>
      </section>

      {/* Study lifecycle action — completing files the study away */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-slate-50 px-4 py-3 dark:border-slate-800 dark:bg-slate-800/40">
        <p className="text-xs text-slate-500 dark:text-slate-400">
          {isGuest
            ? `Guest sessions and their studies are automatically purged ${guestLifetime}. Download any outputs you want to keep.`
            : 'Completing files this study away and clears it from your work list. Studies left incomplete are auto-removed after a week.'}
        </p>
        <CompleteStudyButton studyId={studyId} studyName={studyName} redirectTo="/export" />
      </div>
    </div>
  );
}
