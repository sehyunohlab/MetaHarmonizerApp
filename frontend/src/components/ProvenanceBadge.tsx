import { cn } from '../lib/cn';

const SOURCE_META: Record<string, { label: string; title: string; style: string }> = {
  human: {
    label: 'Curator',
    title: 'Explicitly confirmed or edited by a human curator',
    style: 'bg-sky-50 text-sky-700 ring-sky-600/20 dark:bg-sky-500/10 dark:text-sky-300 dark:ring-sky-500/25',
  },
  personal_rule: {
    label: 'Personal rule',
    title: 'Pre-applied from your remembered personal curation rules',
    style: 'bg-indigo-50 text-indigo-700 ring-indigo-600/20 dark:bg-indigo-500/10 dark:text-indigo-300 dark:ring-indigo-500/25',
  },
  shared_rule: {
    label: 'Shared rule',
    title: 'Pre-applied from an admin-promoted team curation rule',
    style: 'bg-violet-50 text-violet-700 ring-violet-600/20 dark:bg-violet-500/10 dark:text-violet-300 dark:ring-violet-500/25',
  },
  engine_auto: {
    label: 'Auto',
    title: 'Automatically accepted above the engine confidence threshold',
    style: 'bg-slate-100 text-slate-600 ring-slate-500/20 dark:bg-slate-800 dark:text-slate-300 dark:ring-slate-600/30',
  },
};

export default function ProvenanceBadge({
  source,
  status,
}: {
  source?: string | null;
  status?: string;
}) {
  if (!source || status === 'pending') return null;
  const meta = SOURCE_META[source];
  if (!meta) return null;
  return (
    <span
      title={meta.title}
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset',
        meta.style,
      )}
    >
      {meta.label}
    </span>
  );
}
