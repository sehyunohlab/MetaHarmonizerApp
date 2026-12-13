import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, Columns3, Search } from 'lucide-react';
import { cn } from '../../lib/cn';
import { computePopoverPosition, type PopoverPosition } from '../../lib/popoverPosition';
import { describeColumnChange, normalizeSelection, selectionLabel } from './presentation';

function Count({ value }: { value: number }) {
  return (
    <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[11px] font-semibold tabular-nums text-slate-600 dark:bg-slate-800 dark:text-slate-300">
      {value.toLocaleString()}
    </span>
  );
}

/** A checklist of the exported columns: show any combination of them, every
 *  column, only the changed ones, or none. ``selected`` is null for all.
 *  ``described`` replaces a column's change summary (a curated field's
 *  companion columns say what they hold). */
export function ColumnPicker({
  columns,
  selected,
  changed,
  renamedFrom,
  mergedFrom,
  changedCells,
  described = {},
  onChange,
}: {
  columns: string[];
  selected: string[] | null;
  changed: ReadonlySet<string>;
  renamedFrom: Record<string, string>;
  mergedFrom: Record<string, string[]>;
  changedCells: Record<string, number>;
  described?: Record<string, string>;
  onChange: (next: string[] | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [position, setPosition] = useState<PopoverPosition | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const panelId = useId();

  const chosen = new Set(selected ?? columns);
  const changedList = columns.filter((name) => changed.has(name));
  const needle = search.trim().toLowerCase();
  const uploadedNames = (name: string) => [renamedFrom[name] ?? '', ...(mergedFrom[name] ?? [])];
  const shown = needle
    ? columns.filter((name) =>
        [name, ...uploadedNames(name)].some((candidate) => candidate.toLowerCase().includes(needle)),
      )
    : columns;

  const updatePosition = useCallback(() => {
    const btn = buttonRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    setPosition(
      computePopoverPosition(rect, { width: window.innerWidth, height: window.innerHeight }, {
        preferredWidth: 336,
        minDesiredHeight: 300,
        maxHeightCap: 420,
        gap: 8,
        margin: 12,
      }),
    );
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    updatePosition();
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return;
    searchRef.current?.focus({ preventScroll: true });
    const closeOnOutsidePointer = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!rootRef.current?.contains(target) && !panelRef.current?.contains(target)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setOpen(false);
        buttonRef.current?.focus();
      }
    };
    const onViewportChange = () => updatePosition();
    // Scrolling the column list doesn't move the panel; re-rendering every row
    // on each list scroll event made long lists stutter.
    const onScroll = (event: Event) => {
      if (!panelRef.current?.contains(event.target as Node)) updatePosition();
    };
    document.addEventListener('pointerdown', closeOnOutsidePointer);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onViewportChange);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsidePointer);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onViewportChange);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, updatePosition]);

  const choose = (names: Iterable<string>) => onChange(normalizeSelection(columns, names));
  const toggle = (name: string, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(name);
    else next.delete(name);
    choose(next);
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((value) => !value)}
        className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-700 shadow-xs transition hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
      >
        <Columns3 className="h-4 w-4 text-slate-500 dark:text-slate-400" aria-hidden="true" />
        Columns
        <span className="max-w-[12rem] truncate rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-slate-700 dark:bg-slate-800 dark:text-slate-200">
          {selectionLabel(selected, columns.length)}
        </span>
        <ChevronDown
          className={cn('h-4 w-4 text-slate-500 transition-transform dark:text-slate-400', open && 'rotate-180')}
          aria-hidden="true"
        />
      </button>

      {open &&
        position &&
        createPortal(
          <div
            ref={panelRef}
            id={panelId}
            style={{
              position: 'fixed',
              left: position.left,
              top: position.top,
              bottom: position.bottom,
              width: position.width,
              maxHeight: position.maxHeight,
            }}
            className="z-50 flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white p-2 shadow-xl dark:border-slate-700 dark:bg-slate-900"
          >
            <label className="relative block shrink-0">
              <span className="sr-only">Search columns</span>
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
                aria-hidden="true"
              />
              <input
                ref={searchRef}
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search columns…"
                className="field py-1.5 pl-8 text-xs"
              />
            </label>

            <div className="mt-2 flex shrink-0 flex-wrap items-center gap-1" role="group" aria-label="Quick picks">
              <button type="button" className="btn-ghost btn-sm px-2" onClick={() => onChange(null)}>
                All <Count value={columns.length} />
              </button>
              <button
                type="button"
                className="btn-ghost btn-sm px-2"
                disabled={changedList.length === 0}
                title="Columns that were renamed, merged, or have changed values"
                onClick={() => choose(changedList)}
              >
                Changed <Count value={changedList.length} />
              </button>
              <button type="button" className="btn-ghost btn-sm px-2" onClick={() => onChange([])}>
                None
              </button>
            </div>

            {/* flex-1 + min-h-0 keeps search/actions/footer pinned while only the list scrolls.
                A div, not a fieldset: Chrome doesn't pass a fieldset's height down, so the list never scrolled. */}
            <div
              role="group"
              aria-label="Columns to show"
              className="mt-1 flex min-h-0 min-w-0 flex-1 flex-col border-t border-slate-100 pt-1 dark:border-slate-800"
            >
              {shown.length === 0 ? (
                <p className="px-2 py-6 text-center text-xs text-slate-500 dark:text-slate-400">No columns match.</p>
              ) : (
                <ul className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
                  {shown.map((name) => {
                    const index = columns.indexOf(name);
                    const inputId = `${panelId}-column-${index}`;
                    return (
                      <li
                        key={name}
                        className="flex items-start gap-2.5 rounded-lg px-2 py-1.5 hover:bg-slate-50 dark:hover:bg-slate-800"
                      >
                        <input
                          id={inputId}
                          type="checkbox"
                          className="checkbox mt-0.5 shrink-0"
                          checked={chosen.has(name)}
                          aria-describedby={`${inputId}-change`}
                          onChange={(event) => toggle(name, event.target.checked)}
                        />
                        <span className="min-w-0 flex-1">
                          <label
                            htmlFor={inputId}
                            title={name}
                            className="block cursor-pointer truncate font-mono text-xs font-semibold text-slate-800 dark:text-slate-100"
                          >
                            {name}
                          </label>
                          <span
                            id={`${inputId}-change`}
                            title={mergedFrom[name] ? `Merged from ${mergedFrom[name].join(', ')}` : undefined}
                            className="block truncate text-[11px] text-slate-500 dark:text-slate-400"
                          >
                            {described[name] ??
                              describeColumnChange(renamedFrom[name], changedCells[name] ?? 0, mergedFrom[name])}
                          </span>
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>

            <p className="mt-1 shrink-0 border-t border-slate-100 px-2 pt-2 text-[11px] text-slate-500 dark:border-slate-800 dark:text-slate-400">
              {`${chosen.size.toLocaleString()} of ${columns.length.toLocaleString()} columns shown`}
            </p>
          </div>,
          document.body,
        )}
    </div>
  );
}
