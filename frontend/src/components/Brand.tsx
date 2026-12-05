import { Link } from 'react-router-dom';
import { cn } from '../lib/cn';
import LogoMark, { ScatterMark } from './LogoMark';

/** Clickable identity lockup that returns the user home:
 *  scattered (raw metadata) → wordmark → ordered grid (harmonized). */
export default function Brand({ className }: { className?: string }) {
  return (
    <Link
      to="/"
      aria-label="MetaHarmonizer — go to home"
      className={cn(
        'group flex shrink-0 items-center gap-1.5 rounded-xl py-1 transition hover:opacity-90 sm:gap-2',
        className,
      )}
    >
      <ScatterMark
        size={24}
        className="shrink-0 transition-transform duration-300 group-hover:-translate-x-0.5 sm:h-[26px] sm:w-[26px]"
      />
      <span className="whitespace-nowrap text-[15px] font-extrabold tracking-tight text-slate-900 transition-transform duration-300 group-hover:scale-[1.02] sm:text-[17px] dark:text-slate-100">
        Meta<span className="brand-word">Harmonizer</span>
      </span>
      <LogoMark
        size={20}
        className="hidden shrink-0 transition-transform duration-300 group-hover:scale-105 xl:block"
      />
    </Link>
  );
}
