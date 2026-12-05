import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { Check, CheckCircle2, Layers, Sparkles, X } from 'lucide-react';
import type { EngineTargetSchema } from '../api/client';
import { mergeSchemaGuides } from './SchemaGuideData';

interface Props {
  open: boolean;
  onClose: () => void;
  liveSchemas?: EngineTargetSchema[];
  selectedKey?: string;
  onSelect?: (key: string, isDefault: boolean) => void;
}

export default function SchemaCompareModal({
  open,
  onClose,
  liveSchemas,
  selectedKey,
  onSelect,
}: Props) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const guides = mergeSchemaGuides(liveSchemas);

  return createPortal(
    <div
      className="fixed inset-0 z-70 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label="Compare target standards"
      onClick={onClose}
    >
      <div
        className="flex max-h-[88vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl dark:border-slate-700 dark:bg-slate-900"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
          <div className="flex items-center gap-2.5">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
              <Layers className="h-4 w-4" />
            </span>
            <div>
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">
                Which target standard should I choose?
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Pick the standard that matches your study domain — learned curation rules stay cleanly scoped per standard.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close comparison"
            className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="overflow-y-auto p-5">
          <div className="grid gap-3 md:grid-cols-2">
            {guides.map((g, idx) => {
              const isSelected = selectedKey === g.key;
              return (
                <div
                  key={g.key}
                  className={`flex flex-col justify-between rounded-xl border p-4 transition ${
                    isSelected
                      ? 'border-primary-300 bg-primary-50/40 ring-1 ring-primary-200 dark:border-primary-500/50 dark:bg-primary-500/10 dark:ring-primary-500/30'
                      : 'border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900/60'
                  }`}
                >
                  <div className="space-y-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">
                            {g.label}
                          </h3>
                          {g.badge && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-primary-100 px-2 py-0.5 text-[10px] font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">
                              <Sparkles className="h-2.5 w-2.5" />
                              {g.badge}
                            </span>
                          )}
                        </div>
                        <p className="mt-0.5 text-[11px] font-medium text-slate-500 dark:text-slate-400">
                          {g.domain}
                        </p>
                      </div>
                      <span className="shrink-0 rounded-lg bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {g.fields} fields
                      </span>
                    </div>

                    <div className="space-y-1.5 text-xs text-slate-600 dark:text-slate-300">
                      <p className="text-[11px] text-slate-500 dark:text-slate-400">
                        <strong className="text-slate-700 dark:text-slate-300">Field style:</strong>{' '}
                        <span className="font-mono">{g.namingStyle}</span>
                      </p>
                      <p>
                        <strong className="text-slate-900 dark:text-slate-100">When to use:</strong> {g.whenToUse}
                      </p>
                      <p>
                        <strong className="text-slate-900 dark:text-slate-100">Key difference:</strong> {g.difference}
                      </p>
                      <p className="flex items-start gap-1.5 text-[11px]">
                        <CheckCircle2
                          className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${
                            g.hasOntologyDict
                              ? 'text-emerald-600 dark:text-emerald-400'
                              : 'text-amber-500 dark:text-amber-400'
                          }`}
                        />
                        <span>
                          <strong className="text-slate-800 dark:text-slate-200">Ontology curation:</strong>{' '}
                          {g.ontologyCoverage}
                        </span>
                      </p>
                      <p className="text-[11px] text-slate-500 dark:text-slate-400">
                        <strong className="text-slate-700 dark:text-slate-300">Best outputs:</strong> {g.bestExports}
                      </p>
                    </div>
                  </div>

                  {onSelect && g.installed && (
                    <div className="mt-3 flex justify-end border-t border-slate-100 pt-2.5 dark:border-slate-800">
                      <button
                        type="button"
                        onClick={() => {
                          onSelect(g.key, idx === 0);
                          onClose();
                        }}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                          isSelected
                            ? 'bg-primary-600 text-white'
                            : 'border border-slate-200 bg-white text-slate-700 hover:border-primary-300 hover:text-primary-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200'
                        }`}
                      >
                        {isSelected ? (
                          <>
                            <Check className="h-3.5 w-3.5" />
                            Selected
                          </>
                        ) : (
                          'Use this standard'
                        )}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
