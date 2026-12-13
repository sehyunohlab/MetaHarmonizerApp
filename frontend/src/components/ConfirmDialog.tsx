import { useRef, type ReactNode, type RefObject } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import Button from './ui/Button';

interface Props {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  /** "danger" for actions that discard work, "primary" for global changes. */
  tone?: 'primary' | 'danger';
  /** While the action runs the dialog stays open and can't be dismissed. */
  pending?: boolean;
  /** Where focus goes when the dialog closes. Defaults to the element focused
   *  when it opened; pass this when that element disappears, like a menu item. */
  returnFocusRef?: RefObject<HTMLElement>;
  onConfirm: () => void;
  onCancel: () => void;
}

/** Asks before a destructive or instance-wide action runs. Cancel takes focus,
 *  so a stray Enter or Space doesn't confirm. */
export default function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  cancelLabel = 'Cancel',
  tone = 'primary',
  pending = false,
  returnFocusRef,
  onConfirm,
  onCancel,
}: Props) {
  const openerRef = useRef<HTMLElement | null>(null);
  return (
    <Dialog.Root open={open} onOpenChange={(nextOpen) => !nextOpen && !pending && onCancel()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-slate-950/55 backdrop-blur-xs" />
        <Dialog.Content
          role="alertdialog"
          className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-lg border border-slate-200 bg-white p-6 shadow-2xl focus:outline-hidden dark:border-slate-700 dark:bg-slate-900"
          onOpenAutoFocus={(e) => {
            const active = document.activeElement;
            openerRef.current = active instanceof HTMLElement && active !== document.body ? active : null;
            e.preventDefault();
            (e.currentTarget as HTMLElement).querySelector<HTMLElement>('[data-cancel]')?.focus();
          }}
          // Radix only returns focus to a Dialog.Trigger, and this dialog opens from state.
          onCloseAutoFocus={(e) => {
            const target = returnFocusRef?.current ?? openerRef.current;
            if (target?.isConnected) {
              e.preventDefault();
              target.focus();
            }
          }}
        >
          <Dialog.Title className="text-lg font-semibold text-slate-950 wrap-anywhere dark:text-white">
            {title}
          </Dialog.Title>
          <Dialog.Description asChild>
            <div className="mt-2 space-y-2 text-sm leading-6 text-slate-600 dark:text-slate-300">{description}</div>
          </Dialog.Description>
          <div className="mt-6 flex flex-wrap justify-end gap-3">
            <Button variant="secondary" data-cancel disabled={pending} onClick={onCancel}>
              {cancelLabel}
            </Button>
            <Button variant={tone} loading={pending} onClick={onConfirm}>
              {confirmLabel}
            </Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
