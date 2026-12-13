// The server's password rule (backend/app/schemas/auth.py): 8-200 characters,
// plus a breached-password check only the server can run.
export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 200;

export interface PasswordStrength {
  /** 0 when the server would reject the length, else 1 (weak) to 5. */
  score: number;
  label: string;
  tone: string;
}

const LEVELS = [
  { label: 'Too short', tone: 'bg-rose-500' },
  { label: 'Weak', tone: 'bg-rose-500' },
  { label: 'Fair', tone: 'bg-amber-500' },
  { label: 'Good', tone: 'bg-accent-500' },
  { label: 'Strong', tone: 'bg-emerald-500' },
  { label: 'Excellent', tone: 'bg-emerald-600' },
];

/** Meter reading for a new password: length outside the server's limits always
 *  scores 0, then length and character variety add strength. */
export function passwordStrength(password: string): PasswordStrength {
  if (password.length < PASSWORD_MIN_LENGTH) return { score: 0, ...LEVELS[0] };
  if (password.length > PASSWORD_MAX_LENGTH) return { score: 0, label: 'Too long', tone: 'bg-rose-500' };
  let score = 1;
  if (password.length >= 12) score++;
  if (/[A-Z]/.test(password) && /[a-z]/.test(password)) score++;
  if (/\d/.test(password)) score++;
  if (/[^A-Za-z0-9]/.test(password)) score++;
  return { score, ...LEVELS[score] };
}
