import { useLayoutEffect } from 'react';

// CSS handles bars, rotations and safe areas. iOS leaves the layout viewport
// unchanged when its keyboard opens, so only that case needs visualViewport.
export function useViewport() {
  useLayoutEffect(() => {
    const root = document.documentElement;
    const header = document.querySelector<HTMLElement>('.app-bar');
    const viewport = window.visualViewport;
    let frame = 0;
    let previousField: Element | null = null;
    let previousHeight = 0;

    function measureHeader() {
      if (!header) return;
      const height = header.getBoundingClientRect().height + 'px';
      if (root.style.getPropertyValue('--header-height') !== height) root.style.setProperty('--header-height', height);
    }
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measureHeader) : null;
    // A safe-area change can change padding without changing the content box.
    if (header) observer?.observe(header, { box: 'border-box' });
    measureHeader();

    function resetKeyboard() {
      previousField = null;
      previousHeight = 0;
      root.removeAttribute('data-keyboard-open');
      root.removeAttribute('data-keyboard-compact');
      for (const name of ['--visible-height', '--keyboard-height', '--visual-top']) root.style.removeProperty(name);
    }

    function measureKeyboard() {
      frame = 0;
      if (!observer) measureHeader();
      const field = document.activeElement;
      const editable = field instanceof HTMLElement &&
        field.matches('textarea, [contenteditable=true], input:not([type=checkbox],[type=radio],[type=range],[type=button],[readonly])');
      const inset = viewport ? window.innerHeight - viewport.height : 0;
      // Do not mistake browser chrome changes or pinch-zoom for a keyboard.
      if (!viewport || !editable || Math.abs(viewport.scale - 1) > 0.02 || inset < 80) {
        if (previousField) resetKeyboard();
        return;
      }
      const top = viewport.offsetTop;
      const height = viewport.height;
      root.toggleAttribute('data-keyboard-open', true);
      root.toggleAttribute('data-keyboard-compact', height < 300);
      root.style.setProperty('--visible-height', height + 'px');
      root.style.setProperty('--keyboard-height', inset + 'px');
      root.style.setProperty('--visual-top', top + 'px');

      // Never fight a user scrolling to the results or to the submit button.
      if (field !== previousField || height < previousHeight) {
        previousField = field;
        previousHeight = height;
        const bounds = field.getBoundingClientRect();
        const extra = field.getAttribute('role') === 'combobox' ? Math.min(110, height / 3) : 8;
        if (field.closest('dialog[open]') || bounds.top < top + 8 || bounds.bottom + extra > top + height) {
          field.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
        }
      }
    }

    function schedule() {
      if (!frame) frame = requestAnimationFrame(measureKeyboard);
    }
    function onPan() {
      if (previousField) schedule();
    }
    const events = new AbortController();
    const options = { passive: true, signal: events.signal };
    window.addEventListener('resize', schedule, options);
    viewport?.addEventListener('resize', schedule, options);
    viewport?.addEventListener('scroll', onPan, options);
    document.addEventListener('focusin', schedule, options);
    document.addEventListener('focusout', schedule, options);
    return () => {
      events.abort();
      observer?.disconnect();
      cancelAnimationFrame(frame);
      resetKeyboard();
      root.style.removeProperty('--header-height');
    };
  }, []);
}
