import { sellerPriceForComparison } from './valuationPresentation';

export type ValuationIntent = 'buy' | 'sell';
const INTENT_KEY = 'geoestate-valuation-intent-v1';
const BUDGET_KEY = 'geoestate-radar-budget-intents-v1';

export function readValuationIntent(): ValuationIntent {
  try { if (localStorage.getItem(INTENT_KEY) === 'sell') return 'sell'; }
  catch { /* The switch can still be used with storage blocked. */ }
  return 'buy';
}

export function writeValuationIntent(intent: ValuationIntent) {
  try { localStorage.setItem(INTENT_KEY, intent); } catch { /* Keep the current view. */ }
}

type BudgetIntent = { city: string; ceiling: number };
const budgets = new Map<string, BudgetIntent>();

function readBudgetIntents(): Record<string, BudgetIntent> {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(BUDGET_KEY) ?? '{}');
    if (saved && typeof saved === 'object' && !Array.isArray(saved)) return saved as Record<string, BudgetIntent>;
  } catch { /* Restricted/corrupt session storage. */ }
  return {};
}

export function readRadarBudget(token: string | undefined, city: string) {
  if (!token) return undefined;
  const entry = budgets.get(token) ?? readBudgetIntents()[token];
  return entry?.city === city ? sellerPriceForComparison(entry.ceiling) : undefined;
}

export function parseRadarBudget(value: string) {
  const clean = value.trim().replace(/\s/g, '');
  return /^\d+$/.test(clean) ? sellerPriceForComparison(Number(clean)) : undefined;
}

export function saveRadarBudget(city: string, value: number) {
  const ceiling = sellerPriceForComparison(value);
  if (!ceiling) return undefined;
  const time = Date.now();
  const saved = readBudgetIntents();
  let counter = 0, token = `${time}-${counter}`;
  while (budgets.has(token) || Object.prototype.hasOwnProperty.call(saved, token)) token = `${time}-${++counter}`;
  budgets.set(token, { city, ceiling });
  try {
    // Persist the private limit outside the URL and history.state. Existing radar filters are untouched.
    sessionStorage.setItem(BUDGET_KEY, JSON.stringify({ ...saved, [token]: { city, ceiling } }));
  } catch { /* The current navigation still works in memory. */ }
  return token;
}
