
import { useAutoAcceptThreshold } from '../hooks/queries';
import { cn } from '../lib/cn';
import { confidenceBand } from '../lib/confidence';

interface Props {
  score: number | null;
  size?: 'sm' | 'md';
}

/**
 * Colour-coded confidence badge (green→amber→red ramp; the High/Med/Low label
 * is a redundant non-colour cue): green (high) from the server's auto-accept
 * threshold up, amber (review) from 0.5, red (low) below.
 */
export default function ConfidenceBadge({ score, size = 'md' }: Props) {
  const autoAccept = useAutoAcceptThreshold();
  if (score === null || score === undefined) {
    return <span className="text-xs text-slate-500 dark:text-slate-400">—</span>;
  }

  const band = confidenceBand(score, autoAccept);
  let cls: string;
  let text: string;
  if (band === 'high') {
    cls = 'bg-emerald-50 text-emerald-700 ring-emerald-600/20 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/25';
    text = 'High';
  } else if (band === 'med') {
    cls = 'bg-amber-50 text-amber-700 ring-amber-600/20 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/25';
    text = 'Med';
  } else {
    cls = 'bg-rose-50 text-rose-700 ring-rose-600/20 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/25';
    text = 'Low';
  }

  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full font-medium ring-1 ring-inset',
        size === 'sm' ? 'px-1.5 py-0.5 text-xs' : 'px-2 py-1 text-sm',
        cls,
      )}
      title={`Confidence: ${(score * 100).toFixed(1)}%`}
    >
      {(score * 100).toFixed(0)}%
      <span className="text-[10px]">{text}</span>
    </span>
  );
}
