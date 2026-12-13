import { useRef, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Link } from 'react-router-dom';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { FileSpreadsheet, ArrowRight, CircleCheck, CheckCircle2, MoreHorizontal } from 'lucide-react';
import { toast } from 'sonner';
import type { Study } from '../api/types';
import { ApiError } from '../api/http';
import { Card } from './ui/Card';
import Badge from './ui/Badge';
import { CompleteStudyDialog } from './CompleteStudyButton';
import { useCompleteStudy } from '../hooks/queries';
import { useJobs } from '../context/JobsContext';
import { pluralize, studyStatusLabel } from '../lib/format';

const CONFETTI = ['#22c55e', '#16a34a', '#86efac', '#4ade80', '#bbf7d0', '#34d399'];

/** A green burst of particles flying outward from the card centre. */
function Confetti() {
  return (
    <>
      {Array.from({ length: 18 }).map((_, i) => {
        const angle = (i / 18) * Math.PI * 2;
        const dist = 55 + Math.random() * 40;
        return (
          <motion.span
            key={i}
            className="absolute left-1/2 top-1/2 h-2 w-2 rounded-[2px]"
            style={{ backgroundColor: CONFETTI[i % CONFETTI.length] }}
            initial={{ x: 0, y: 0, opacity: 1, scale: 1 }}
            animate={{
              x: Math.cos(angle) * dist,
              y: Math.sin(angle) * dist,
              opacity: 0,
              scale: 0.3,
              rotate: Math.random() * 360,
            }}
            transition={{ duration: 0.8, ease: 'easeOut' }}
          />
        );
      })}
    </>
  );
}

/** Study card used in the picker list. The card opens the study; "Mark
 *  complete" sits in its menu behind a confirmation. Once completing succeeds
 *  the card turns green, pops a confetti burst, then leaves the work list. The
 *  study is kept (its work still counts toward the dashboard) but archived and
 *  dropped from the jobs list. */
export default function StudyListCard({ study, basePath }: { study: Study; basePath: string }) {
  const complete = useCompleteStudy();
  const { dismiss } = useJobs();
  const [celebrating, setCelebrating] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const menuTriggerRef = useRef<HTMLButtonElement>(null);

  const onComplete = () => {
    complete.mutate(study.id, {
      onSuccess: () => {
        setConfirming(false);
        dismiss(study.id);
        setCelebrating(true);
      },
      onError: (err) => {
        setConfirming(false);
        toast.error(err instanceof ApiError ? err.message : 'Could not complete study');
      },
    });
  };

  return (
    <motion.div
      layout
      // The studies refetch removes the card as soon as completion succeeds;
      // hold its exit until the celebration has played.
      exit={{ opacity: 0, scale: 0.6, transition: { delay: celebrating ? 0.6 : 0, duration: 0.35, ease: 'easeIn' } }}
    >
      <Card className="relative overflow-hidden transition hover:border-primary-300 hover:shadow-card dark:hover:border-primary-500/50">
        <AnimatePresence>
          {celebrating && (
            <motion.div
              className="absolute inset-0 z-10 grid place-items-center bg-emerald-500"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
            >
              <Confetti />
              <motion.div
                initial={{ scale: 0, rotate: -30 }}
                animate={{ scale: 1, rotate: 0 }}
                transition={{ type: 'spring', stiffness: 320, damping: 14 }}
                className="flex flex-col items-center gap-1 text-white"
              >
                <CheckCircle2 className="h-10 w-10" />
                <span className="text-sm font-semibold">Done!</span>
              </motion.div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* The whole card opens the study. */}
        <Link
          to={`${basePath}/${study.id}`}
          className="group flex w-full items-center justify-between gap-3 rounded-2xl p-4 pr-12 text-left focus-visible:ring-inset focus-visible:ring-offset-0"
        >
          <div className="flex min-w-0 items-center gap-3">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300">
              <FileSpreadsheet className="h-5 w-5" />
            </span>
            <div className="min-w-0">
              <p className="truncate font-semibold text-slate-900 dark:text-slate-100" title={study.name}>{study.name}</p>
              <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                <span>{pluralize(study.row_count, 'row')}</span>·
                <span>{pluralize(study.column_count, 'column')}</span>
                {study.status && <Badge tone="slate">{studyStatusLabel(study.status)}</Badge>}
              </p>
              {study.upload_date && (
                <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">Uploaded {timeAgo(study.upload_date)}</p>
              )}
            </div>
          </div>
          <span className="inline-flex shrink-0 items-center gap-1 text-xs font-semibold text-primary-700 dark:text-primary-300">
            Open
            <ArrowRight className="h-4 w-4 transition group-hover:translate-x-0.5" />
          </span>
        </Link>

        {/* Completing is one-way, so it stays out of the card's main action. */}
        <DropdownMenu.Root modal={false}>
          <DropdownMenu.Trigger
            ref={menuTriggerRef}
            aria-label={`More actions for ${study.name}`}
            className="absolute right-2 top-2 grid h-8 w-8 place-items-center rounded-lg text-slate-500 transition hover:bg-slate-100 hover:text-slate-800 data-[state=open]:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100 dark:data-[state=open]:bg-slate-800"
          >
            <MoreHorizontal className="h-4 w-4" />
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content
              align="end"
              sideOffset={4}
              className="z-50 min-w-44 rounded-xl border border-slate-200 bg-white p-1 shadow-pop dark:border-slate-800 dark:bg-slate-900"
            >
              <DropdownMenu.Item
                disabled={celebrating || complete.isPending}
                onSelect={() => setConfirming(true)}
                className="flex cursor-pointer items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-slate-700 outline-hidden focus:bg-slate-100 data-disabled:cursor-not-allowed data-disabled:opacity-50 dark:text-slate-200 dark:focus:bg-slate-800"
              >
                <CircleCheck className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
                Mark complete…
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      </Card>

      <CompleteStudyDialog
        open={confirming}
        onOpenChange={setConfirming}
        studyName={study.name}
        pending={complete.isPending}
        returnFocusRef={menuTriggerRef}
        onConfirm={onComplete}
      />
    </motion.div>
  );
}

/** Human-friendly relative time, e.g. "just now", "3m ago", "2h ago", "5d ago". */
function timeAgo(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(diff)) return '';
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}
