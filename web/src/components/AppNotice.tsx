import { useEffect, useRef, useState } from 'react';
import { subscribeToActionNotices } from '../utils/actionNotice';
import './app-notice.css';

const blockers = 'button, input, select, textarea, a[href], summary, [role=button], [role=combobox], [role=listbox], .favorite-dock, .app-bar';

export function AppNotice() {
  const [notice, setNotice] = useState<{ id: number; message: string; favorite: boolean }>();
  const pill = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let timer: number | undefined, id = 0;
    const unsubscribe = subscribeToActionNotices(next => {
      if (!next) {
        setNotice(current => current?.favorite ? undefined : current);
        return;
      }
      clearTimeout(timer);
      setNotice({ message: next.message, id: ++id, favorite: next.kind.startsWith('favorite') });
      timer = window.setTimeout(() => setNotice(undefined), 3400);
    });
    return () => { unsubscribe(); clearTimeout(timer); };
  }, []);

  useEffect(() => {
    const node = pill.current;
    if (!notice || !node) return;
    let frame = 0;
    const check = () => {
      const area = node.getBoundingClientRect();
      const covered = [...document.querySelectorAll(blockers)].some(control => {
        if (control.closest('[hidden], [inert], [aria-hidden=true]')) return false;
        const rect = control.getBoundingClientRect();
        return rect.width > 1 && rect.height > 1 &&
          area.right > rect.left && area.left < rect.right && area.bottom > rect.top && area.top < rect.bottom &&
          getComputedStyle(control).visibility === 'visible';
      });
      // Screen-reader status still updates if there is no safe visual slot.
      node.toggleAttribute('data-clear', !covered);
    };
    const recheck = () => {
      node.removeAttribute('data-clear');
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(check);
    };
    check();
    const observer = new ResizeObserver(recheck);
    const main = document.querySelector('.app-main');
    if (main) observer.observe(main);
    window.addEventListener('resize', recheck);
    window.addEventListener('scroll', recheck, true);
    document.addEventListener('focusin', recheck);
    document.addEventListener('focusout', recheck);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', recheck);
      window.removeEventListener('scroll', recheck, true);
      document.removeEventListener('focusin', recheck);
      document.removeEventListener('focusout', recheck);
    };
  }, [notice]);

  return <>
    <div className="sr-only" role="status" aria-atomic="true" data-testid="action-notice">
      {notice && <span key={notice.id}>{notice.message}</span>}
    </div>
    {notice && <div ref={pill} className="app-notice-pill" aria-hidden="true" key={notice.id}>{notice.message}</div>}
  </>;
}
