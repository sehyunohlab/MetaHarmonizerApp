import { useState, type RefObject } from 'react';
import { useNavigate } from 'react-router-dom';
import { CircleCheck } from 'lucide-react';
import { toast } from 'sonner';
import { ApiError } from '../api/http';
import { useCompleteStudy } from '../hooks/queries';
import { useJobs } from '../context/JobsContext';
import { safeInternalPath } from '../lib/navigation';
import ConfirmDialog from './ConfirmDialog';

interface Props {
  studyId: string;
  studyName?: string;
  /** Visual variant of the trigger button. */
  variant?: 'solid' | 'outline';
  size?: 'sm' | 'md';
  /** Where to go after completing. Defaults to staying put (no navigation). */
  redirectTo?: string;
  className?: string;
}

/** The "Complete this study?" confirmation, shared with the study card menu. */
export function CompleteStudyDialog({
  open,
  onOpenChange,
  studyName,
  pending,
  returnFocusRef,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  studyName?: string;
  pending: boolean;
  returnFocusRef?: RefObject<HTMLElement>;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      onCancel={() => onOpenChange(false)}
      title="Complete this study?"
      description={
        <>
          <p>
            Completing <span className="font-semibold">{studyName ?? 'this study'}</span> finalizes it and
            removes it from your active work list. This <span className="font-semibold">cannot be undone</span> from here.
          </p>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Download every export you need <span className="font-semibold">before</span> completing.
          </p>
        </>
      }
      confirmLabel="Complete study"
      pending={pending}
      returnFocusRef={returnFocusRef}
      onConfirm={onConfirm}
    />
  );
}

/**
 * "Complete study" trigger + confirmation dialog, reusable across pages.
 * Completing files a study away (kept for stats, removed from the work list);
 * the dialog makes the curator confirm because it can't be undone from the UI.
 */
export default function CompleteStudyButton({
  studyId,
  studyName,
  variant = 'outline',
  size = 'md',
  redirectTo,
  className = '',
}: Props) {
  const [open, setOpen] = useState(false);
  const complete = useCompleteStudy();
  const { dismiss } = useJobs();
  const navigate = useNavigate();

  const onConfirm = () => {
    complete.mutate(studyId, {
      onSuccess: () => {
        dismiss(studyId);
        setOpen(false);
        if (redirectTo) navigate(safeInternalPath(redirectTo));
      },
      onError: (err) =>
        toast.error(err instanceof ApiError ? err.message : 'Could not complete study'),
    });
  };

  const sizeCls = size === 'sm' ? 'px-3 py-1.5 text-xs' : 'px-4 py-2 text-sm';
  const trigger =
    variant === 'solid'
      ? `inline-flex shrink-0 items-center gap-2 rounded-full bg-emerald-700 font-semibold text-white shadow-xs transition hover:bg-emerald-800 active:scale-95 disabled:opacity-60 ${sizeCls}`
      : `group/btn inline-flex shrink-0 items-center gap-2 rounded-full border border-emerald-200 bg-white font-semibold text-emerald-700 shadow-xs transition hover:border-emerald-300 hover:bg-emerald-50 hover:shadow-sm active:scale-95 disabled:opacity-60 dark:border-emerald-500/30 dark:bg-slate-900 dark:text-emerald-300 dark:hover:bg-emerald-500/10 ${sizeCls}`;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        disabled={complete.isPending}
        title="Mark this study complete"
        className={`${trigger} ${className}`}
      >
        <CircleCheck className="h-4 w-4 transition group-hover/btn:scale-110" />
        Complete
      </button>

      <CompleteStudyDialog
        open={open}
        onOpenChange={setOpen}
        studyName={studyName}
        pending={complete.isPending}
        onConfirm={onConfirm}
      />
    </>
  );
}
