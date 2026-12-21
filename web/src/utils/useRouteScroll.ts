import { useCallback, useLayoutEffect, useRef } from 'react';
import type { DashboardRoute } from './dashboardRoute';

export type RouteChange = 'section' | 'push' | 'replace';
const slot = (route: DashboardRoute) => route.tab + ':' + route.city;
function entry() {
  const id = history.state?.geoestateEntry;
  return typeof id === 'string' ? id : 'initial';
}

// A tab remembers its last position, while Back/Forward must restore the exact
// history entry (including earlier visits to that same tab). Never persist forms.
export function useRouteScroll(route: DashboardRoute) {
  const positions = useRef(new Map<string, number>());
  const id = useRef(entry());
  const serial = useRef(0);
  const target = useRef<number | undefined>(undefined);

  useLayoutEffect(() => {
    const previous = history.scrollRestoration;
    history.scrollRestoration = 'manual';
    return () => { history.scrollRestoration = previous; };
  }, []);

  useLayoutEffect(() => {
    const y = target.current;
    target.current = undefined;
    if (y === undefined) return;
    const restore = () => window.scrollTo({ top: y, behavior: 'instant' });
    restore();
    // A lazy section or a list waiting on data may initially be too short.
    // Wait for layout rather than polling, but never fight the user's scroll.
    const main = document.getElementById('main-content');
    if (!main || window.scrollY >= y - 1) return;
    const observer = new ResizeObserver(() => {
      if (document.documentElement.scrollHeight - window.innerHeight >= y - 1) {
        restore();
        stop();
      }
    });
    const timer = window.setTimeout(stop, 5000);
    const events = ['pointerdown', 'keydown', 'wheel', 'touchstart'];
    function stop() {
      observer.disconnect();
      window.clearTimeout(timer);
      for (const event of events) window.removeEventListener(event, stop);
    }
    observer.observe(main);
    for (const event of events) window.addEventListener(event, stop, { passive: true });
    return stop;
  }, [route]);

  return useCallback((from: DashboardRoute, next: DashboardRoute, change?: RouteChange) => {
    if (change === 'replace') return id.current;
    positions.current.set(id.current, window.scrollY);
    positions.current.set(slot(from), window.scrollY);
    id.current = change ? performance.timeOrigin + '-' + ++serial.current : entry();
    const trail = next.details.radar ?? next.details.favorites;
    if (change === 'section') target.current = positions.current.get(slot(next)) ?? 0;
    else if (!change) target.current = positions.current.get(id.current) ?? trail?.scroll ?? 0;
    else if (slot(from) !== slot(next)) target.current = trail?.scroll ?? 0;
    return id.current;
  }, []);
}
