const event = 'geoestate:action-notice';
const messages = {
  favoriteAdded: 'Добавлено в избранное',
  favoriteUpdated: 'Оценка обновлена в избранном',
  filtersApplied: 'Фильтры применены',
  filtersReset: 'Фильтры сброшены',
} as const;

type NoticeKind = keyof typeof messages;
type Notice = { kind: NoticeKind; message: string };

export function announceAction(kind: NoticeKind | 'favoriteRemoved') {
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(event, { detail: kind }));
}

export function subscribeToActionNotices(receive: (notice: Notice | null) => void) {
  if (typeof window === 'undefined') return () => {};
  const listener = (change: Event) => {
    const kind = (change as CustomEvent<NoticeKind | 'favoriteRemoved'>).detail;
    if (kind === 'favoriteRemoved') receive(null);
    else if (Object.prototype.hasOwnProperty.call(messages, kind)) receive({ kind, message: messages[kind] });
  };
  window.addEventListener(event, listener);
  return () => window.removeEventListener(event, listener);
}
