import type { KeyboardEvent } from 'react';

// WebKit can skip buttons on Tab according to browser preferences. For a modal
// task with keyboard-only actions, keep focus inside this dialog's own controls.
export function cycleDialogFocus(event: KeyboardEvent<HTMLDialogElement>) {
  if (event.key !== 'Tab' || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
  const dialog = event.currentTarget;
  const controls = Array.from(dialog.querySelectorAll<HTMLElement>(
    'button, input, select, textarea, a[href], [tabindex], [contenteditable=true]',
  )).filter(control => control.tabIndex >= 0 && !control.matches(':disabled,[aria-disabled=true]')
    && !control.closest('[hidden],[inert]') && control.getClientRects().length > 0
    && getComputedStyle(control).visibility !== 'hidden');
  if (!controls.length) return;
  const current = controls.findIndex(control => control === dialog.ownerDocument.activeElement);
  const next = current < 0 ? (event.shiftKey ? controls.length - 1 : 0)
    : (current + (event.shiftKey ? -1 : 1) + controls.length) % controls.length;
  event.preventDefault();
  controls[next].focus();
}
