import assert from 'node:assert/strict';
import { test } from 'node:test';
import { marketWindowLabel } from '../src/utils/marketSections.ts';

test('short observation window keeps the year on the end and both years when the period crosses a year', () => {
  const within = marketWindowLabel('2026-11-10','2026-12-09');
  assert.match(within,/10\sнояб?\.?\s—\s9\sдек\.?\s2026/);
  const crossing = marketWindowLabel('2025-12-15','2026-01-03');
  assert.match(crossing,/2025.*—.*2026/);
  assert.match(marketWindowLabel('2026-12-09','2026-12-09'),/9\sдек\.?\s2026/);
  assert.equal(marketWindowLabel('2026-02-31','2026-03-05'),'Нет даты');
  assert.equal(marketWindowLabel('2026-12-09','2026-12-01'),'Нет даты');
});
