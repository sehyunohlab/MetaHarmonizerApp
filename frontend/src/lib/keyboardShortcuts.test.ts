import { describe, expect, it } from 'vitest';
import { isPlainShortcutKey } from './keyboardShortcuts';

const page = { tagName: 'BODY', parentElement: { tagName: 'HTML', parentElement: null } };

function withRole(role: string, parentElement: object = page) {
  return { tagName: 'DIV', getAttribute: (name: string) => (name === 'role' ? role : null), parentElement };
}

function press(key: string, init: { ctrl?: boolean; meta?: boolean; alt?: boolean; target?: object } = {}) {
  return {
    key,
    ctrlKey: init.ctrl ?? false,
    metaKey: init.meta ?? false,
    altKey: init.alt ?? false,
    target: init.target ?? page,
  };
}

describe('isPlainShortcutKey', () => {
  it('handles plain keys pressed on the page', () => {
    expect(isPlainShortcutKey(press('r'))).toBe(true);
    expect(isPlainShortcutKey(press('Enter'))).toBe(true);
  });

  it('leaves Ctrl, Cmd and Alt chords to the browser', () => {
    expect(isPlainShortcutKey(press('r', { ctrl: true }))).toBe(false);
    expect(isPlainShortcutKey(press('a', { meta: true }))).toBe(false);
    expect(isPlainShortcutKey(press('a', { alt: true }))).toBe(false);
  });

  it('keeps letters working on a focused button or link but leaves them Enter and Space', () => {
    const button = { tagName: 'BUTTON', parentElement: page };
    expect(isPlainShortcutKey(press('j', { target: button }))).toBe(true);
    expect(isPlainShortcutKey(press('Enter', { target: button }))).toBe(false);
    expect(isPlainShortcutKey(press(' ', { target: button }))).toBe(false);
    const linkIcon = { tagName: 'svg', parentElement: { tagName: 'A', parentElement: page } };
    expect(isPlainShortcutKey(press('Enter', { target: linkIcon }))).toBe(false);
  });

  // The row checkbox only uses Space, and clicking it also moves the review
  // cursor to its row, so 'x' toggles that same row.
  it('lets x work on a focused row checkbox', () => {
    const checkbox = { tagName: 'INPUT', type: 'checkbox', parentElement: page };
    expect(isPlainShortcutKey(press('x', { target: checkbox }))).toBe(true);
    expect(isPlainShortcutKey(press(' ', { target: checkbox }))).toBe(false);
  });

  it('ignores every key in fields, editable regions, menus and dialogs', () => {
    expect(isPlainShortcutKey(press('/', { target: { tagName: 'INPUT', type: 'text', parentElement: page } }))).toBe(false);
    expect(isPlainShortcutKey(press('a', { target: { tagName: 'DIV', isContentEditable: true } }))).toBe(false);
    expect(isPlainShortcutKey(press('r', { target: withRole('menuitem', withRole('menu')) }))).toBe(false);
    expect(isPlainShortcutKey(press('a', { target: { tagName: 'BUTTON', parentElement: withRole('dialog') } }))).toBe(false);
  });
});
