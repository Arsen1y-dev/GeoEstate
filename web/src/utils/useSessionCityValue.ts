import { useCallback, useEffect, useState, type SetStateAction } from 'react';

// Private filters never go in links; retain them only in this browser tab.
export function useSessionCityValue<T>(key: string, city: string, empty: T) {
  const [values, setValues] = useState<Record<string,T>>(() => {
    try {
      const data = JSON.parse(sessionStorage.getItem(key) ?? '{}');
      if (data && typeof data === 'object' && !Array.isArray(data)) return data;
    } catch { /* Restricted/corrupt session storage falls back to in-memory state. */ }
    return {};
  });
  const value = values[city] ?? empty;
  useEffect(() => {
    try { sessionStorage.setItem(key, JSON.stringify(values)); } catch { /* Keep current tab state. */ }
  }, [key, values]);
  const setValue = useCallback((action: SetStateAction<T>) => setValues(previous => ({
    ...previous, [city]: typeof action === 'function' ? (action as (current: T) => T)(previous[city] ?? empty) : action,
  })), [city, empty]);
  return [value, setValue] as const;
}
