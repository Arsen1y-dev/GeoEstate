/**
 * Module-level hoisted Intl.NumberFormat instances (js-hoist-intl rule
 * from /vercel-react-best-practices and /vercel-react-native-skills).
 * Prevents re-creating locale formatters inside .map() loops on every render.
 */

const intFormatter = new Intl.NumberFormat('ru-RU', {
  maximumFractionDigits: 0,
});

const decimalFormatter = new Intl.NumberFormat('ru-RU', {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

export function formatNum(value: number | undefined | null): string {
  if (value === undefined || value === null || Number.isNaN(value)) return '0';
  return intFormatter.format(Math.round(value));
}

export function formatRub(value: number | undefined | null): string {
  return `${formatNum(value)}\u00a0₽`;
}

export function formatRubPerSquareMeter(value: number | undefined | null): string {
  return `${formatRub(value)}/м²`;
}

export function formatDecimal(value: number | undefined | null): string {
  if (value === undefined || value === null || Number.isNaN(value)) return '0,0';
  return decimalFormatter.format(value);
}
