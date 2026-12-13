import { useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { AlertTriangle } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import Button from './ui/Button';
import { useAuth } from '../context/AuthContext';

export type GuestExitTarget = '/login' | '/register';

/** Confirms leaving guest mode, which deletes the guest's studies on the
 *  server, before signing out and opening the sign-in or register page. */
export default function GuestExitDialog({
  target,
  onStay,
}: {
  target: GuestExitTarget;
  onStay: () => void;
}) {
  const { exitGuest } = useAuth();
  const navigate = useNavigate();
  const [leaving, setLeaving] = useState(false);

  const leave = async () => {
    setLeaving(true);
    try {
      await exitGuest();
    } catch {
      setLeaving(false);
      toast.error("Couldn't delete your guest work. Try again.");
      return;
    }
    navigate(target);
  };

  return (
    <Dialog.Root open onOpenChange={(open) => !open && !leaving && onStay()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-slate-950/55 backdrop-blur-xs" />
        <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 rounded-lg border border-slate-200 bg-white p-6 shadow-2xl focus:outline-hidden dark:border-slate-700 dark:bg-slate-900">
          <div className="flex items-start gap-4">
            <span className="grid h-11 w-11 shrink-0 place-items-center rounded-lg bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300">
              <AlertTriangle className="h-5 w-5" />
            </span>
            <div className="min-w-0 flex-1">
              <Dialog.Title className="text-lg font-semibold text-slate-950 dark:text-white">
                Leave guest mode?
              </Dialog.Title>
              <Dialog.Description className="mt-2 text-sm leading-6 text-slate-600 dark:text-slate-300">
                Your guest studies and uploaded files will be deleted now. Download any exports you need first. Your new account starts empty.
              </Dialog.Description>
            </div>
          </div>

          <div className="mt-6 flex flex-wrap justify-end gap-3">
            <Button variant="secondary" autoFocus disabled={leaving} onClick={onStay}>
              Stay as guest
            </Button>
            <Button variant="danger" loading={leaving} onClick={leave}>
              Delete guest work and continue
            </Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
