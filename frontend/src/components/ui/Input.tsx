import { forwardRef, useId, useState, type InputHTMLAttributes, type ReactNode } from 'react';
import { Eye, EyeOff } from 'lucide-react';
import { cn } from '../../lib/cn';

interface Props extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  hint?: string;
  error?: string;
  leftIcon?: ReactNode;
}

const Input = forwardRef<HTMLInputElement, Props>(
  ({ label, hint, error, leftIcon, className, id, type = 'text', ...rest }, ref) => {
    const autoId = useId();
    const inputId = id || rest.name || autoId;
    const messageId = error || hint ? `${inputId}-message` : undefined;
    const describedBy = [rest['aria-describedby'], messageId].filter(Boolean).join(' ') || undefined;
    const isPassword = type === 'password';
    const [reveal, setReveal] = useState(false);
    return (
      <div className="space-y-1.5">
        {label && (
          <label htmlFor={inputId} className="block text-xs font-semibold text-slate-700 dark:text-slate-300">
            {label}
          </label>
        )}
        <div className="relative">
          {leftIcon && (
            <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400">
              {leftIcon}
            </span>
          )}
          <input
            ref={ref}
            id={inputId}
            type={isPassword && reveal ? 'text' : type}
            className={cn(
              'field',
              leftIcon && 'pl-10',
              isPassword && 'pr-10',
              error && 'border-rose-400 focus:border-rose-500 focus:ring-rose-500/30',
              className,
            )}
            {...rest}
            aria-invalid={error ? true : rest['aria-invalid']}
            aria-describedby={describedBy}
          />
          {isPassword && (
            <button
              type="button"
              onClick={() => setReveal((v) => !v)}
              aria-label={reveal ? 'Hide password' : 'Show password'}
              title={reveal ? 'Hide password' : 'Show password'}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-sm p-1 text-slate-400 transition hover:text-slate-600 dark:hover:text-slate-200"
            >
              {reveal ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          )}
        </div>
        {error ? (
          <p id={messageId} role="alert" className="text-xs text-rose-600">{error}</p>
        ) : hint ? (
          <p id={messageId} className="text-xs text-slate-500 dark:text-slate-400">{hint}</p>
        ) : null}
      </div>
    );
  },
);
Input.displayName = 'Input';
export default Input;
