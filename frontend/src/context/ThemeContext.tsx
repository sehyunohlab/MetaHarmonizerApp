import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';

type Theme = 'light' | 'dark';

interface ThemeContextValue {
  theme: Theme;
  toggle: () => void;
  setTheme: (t: Theme) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function getInitialTheme(): Theme {
  try {
    const saved = localStorage.getItem('theme');
    if (saved === 'light' || saved === 'dark') return saved;
  } catch {
    /* ignore */
  }
  return 'light';
}

/** App-wide light/dark theme. Persists to localStorage and toggles the `dark`
 *  class on <html> (Tailwind `darkMode: 'class'`). The initial class is set by a
 *  tiny inline script in index.html to avoid a flash before hydration. */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(getInitialTheme);

  useEffect(() => {
    const root = document.documentElement;
    const dark = theme === 'dark';
    if (root.classList.contains('dark') !== dark) {
      // Controls with colour transitions would otherwise fade for ~150 ms after
      // the page has switched, leaving light boxes on a dark page.
      root.classList.add('theme-switching');
      root.classList.toggle('dark', dark);
      void root.offsetHeight; // apply the new colours while transitions are off
      root.classList.remove('theme-switching');
    }
    try {
      localStorage.setItem('theme', theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const value: ThemeContextValue = {
    theme,
    setTheme: setThemeState,
    toggle: () => setThemeState((t) => (t === 'dark' ? 'light' : 'dark')),
  };

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error('useTheme must be used within a ThemeProvider');
  return ctx;
}
