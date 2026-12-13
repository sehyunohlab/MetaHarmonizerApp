import { useNavigate } from 'react-router-dom';
import { AnimatePresence } from 'framer-motion';
import { Upload } from 'lucide-react';
import type { ReactNode } from 'react';
import { useStudies } from '../hooks/queries';
import Button from './ui/Button';
import { EmptyState, ErrorState, LoadingBlock } from './ui/Feedback';
import PageHeader from './ui/PageHeader';
import StudyListCard from './StudyListCard';

/** Landing list shown by review/quality/export pages when no study is selected. */
export default function StudyPicker({
  title,
  description,
  basePath,
  icon,
}: {
  title: string;
  description?: string;
  /** e.g. '/review' — navigates to `${basePath}/${study.id}`. */
  basePath: string;
  icon?: ReactNode;
}) {
  const navigate = useNavigate();
  const { data: studies, isLoading, isError, error, refetch } = useStudies();

  // Cancelled studies are hidden from the pick list — you can't review/export
  // them, and they auto-delete after a week anyway.
  const visible = (studies ?? []).filter((s) => s.status !== 'cancelled');

  return (
    <div>
      <PageHeader title={title} description={description} icon={icon} />
      {isLoading ? (
        <LoadingBlock label="Loading studies…" />
      ) : isError && !studies ? (
        <ErrorState title="Couldn't load your studies" error={error} onRetry={() => refetch()} />
      ) : !visible.length ? (
        <EmptyState
          icon={<Upload className="h-6 w-6" />}
          title="No studies yet"
          description="Upload a metadata file to start harmonizing."
          action={
            <Button icon={<Upload className="h-4 w-4" />} onClick={() => navigate('/upload')}>
              Upload a file
            </Button>
          }
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <AnimatePresence>
            {visible.map((s) => (
              <StudyListCard key={s.id} study={s} basePath={basePath} />
            ))}
          </AnimatePresence>
        </div>
      )}
    </div>
  );
}
