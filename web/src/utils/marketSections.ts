export const CITY_NAMES: Record<string, string> = { moscow: 'Москва', spb: 'Санкт-Петербург', saratov: 'Саратов' };

const dateShort = new Intl.DateTimeFormat('ru-RU', { timeZone:'UTC', day:'numeric', month:'short' });
const dateYear = new Intl.DateTimeFormat('ru-RU', { timeZone:'UTC', day:'numeric', month:'short', year:'numeric' });

export function marketWindowLabel(start: string, end: string) {
  const left = new Date(`${start}T00:00:00Z`), right = new Date(`${end}T00:00:00Z`);
  if (!Number.isFinite(left.valueOf()) || !Number.isFinite(right.valueOf()) || left > right || left.toISOString().slice(0,10) !== start || right.toISOString().slice(0,10) !== end) return 'Нет даты';
  if (start === end) return dateYear.format(right);
  return `${(left.getUTCFullYear() === right.getUTCFullYear() ? dateShort : dateYear).format(left)} — ${dateYear.format(right)}`;
}
