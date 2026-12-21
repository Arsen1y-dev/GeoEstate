import { useLayoutEffect, useState } from 'react';

const THEME = 'geoestate-theme';
const SOLID = 'geoestate-solid-panels';
type Theme = 'system' | 'light' | 'dark';

function saved(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function persist(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* Still apply to this page. */ }
}

export function useAppearance() {
  const [theme, setTheme] = useState<Theme>(() => {
    const value = saved(THEME);
    return value === 'dark' || value === 'light' ? value : 'system';
  });
  const [solid, setSolid] = useState(() => saved(SOLID) === '1');

  useLayoutEffect(() => {
    const system = window.matchMedia('(prefers-color-scheme: dark)');
    const apply = () => {
      const dark = theme === 'system' ? system.matches : theme === 'dark';
      document.documentElement.classList.toggle('dark', dark);
      document.querySelector('meta[name="theme-color"]')?.setAttribute('content', dark ? '#14171b' : '#f5f6f7');
    };
    apply();
    if (theme !== 'system') return;
    system.addEventListener('change', apply);
    return () => system.removeEventListener('change', apply);
  }, [theme]);

  useLayoutEffect(() => {
    document.documentElement.toggleAttribute('data-solid-panels', solid);
  }, [solid]);

  return {
    theme, solid,
    selectTheme(next: Theme) { setTheme(next); persist(THEME, next); },
    toggleSolid() { setSolid(!solid); persist(SOLID, solid ? '0' : '1'); },
  };
}
