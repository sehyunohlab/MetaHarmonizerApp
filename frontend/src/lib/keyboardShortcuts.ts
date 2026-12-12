/** The parts of a DOM element the check reads, so it also runs without a DOM. */
interface ElementLike {
  tagName?: string;
  type?: string;
  isContentEditable?: boolean;
  getAttribute?: (name: string) => string | null;
  parentElement?: ElementLike | null;
}

// Focus inside these keeps every key: text entry, or an open menu, listbox or dialog.
const TEXT_ENTRY_TAGS = new Set(['INPUT', 'SELECT', 'TEXTAREA']);
const KEY_CAPTURING_ROLES = new Set([
  'textbox', 'searchbox', 'combobox', 'spinbutton', 'menu', 'menubar', 'menuitem', 'menuitemcheckbox',
  'menuitemradio', 'listbox', 'option', 'dialog', 'alertdialog',
]);
// Focus on these keeps only the keys that activate them.
const ACTIVATABLE_TAGS = new Set(['A', 'BUTTON']);
const ACTIVATABLE_ROLES = new Set(['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'slider']);
const CHOICE_INPUT_TYPES = new Set(['checkbox', 'radio']);
const ACTIVATION_KEYS = new Set(['Enter', ' ']);

function focusedControl(target: unknown): 'none' | 'activatable' | 'captures-keys' {
  let found: 'none' | 'activatable' = 'none';
  for (let el = target as ElementLike | null | undefined; el; el = el.parentElement) {
    const tag = el.tagName?.toUpperCase() ?? '';
    const role = el.getAttribute?.('role') ?? '';
    const choice = tag === 'INPUT' && CHOICE_INPUT_TYPES.has(el.type ?? '');
    if (el.isContentEditable || (TEXT_ENTRY_TAGS.has(tag) && !choice) || KEY_CAPTURING_ROLES.has(role)) {
      return 'captures-keys';
    }
    if (choice || ACTIVATABLE_TAGS.has(tag) || ACTIVATABLE_ROLES.has(role)) found = 'activatable';
  }
  return found;
}

/**
 * Whether a keydown may trigger a page-level single-key shortcut. Chords with
 * Ctrl, Cmd or Alt stay browser shortcuts (Ctrl+R reloads, it doesn't reject);
 * fields, menus, listboxes and dialogs keep every key; and a focused button,
 * link or checkbox keeps Enter and Space so they still activate it.
 */
export function isPlainShortcutKey(e: {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  target: unknown;
}): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  const focus = focusedControl(e.target);
  if (focus === 'captures-keys') return false;
  return focus === 'none' || !ACTIVATION_KEYS.has(e.key);
}
