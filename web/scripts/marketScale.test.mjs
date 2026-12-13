import { test } from 'node:test';
import assert from 'node:assert/strict';
import { getLiquidityPct, getMedianPrice, marketScale, median } from '../src/utils/marketScale.ts';

test('Медиана для нечётного и чётного числа ячеек', () => {
  assert.equal(median([100, 1, 3]), 3);
  assert.equal(median([2, 4, 9, 3]), 3.5);
  assert.equal(median([]), 0);
});

test('Совместимость полей API и деление на ноль', () => {
  assert.equal(getMedianPrice({ price_per_m2_median: 125000 }), 125000);
  assert.equal(getLiquidityPct({ active_count: 3, closed_count: 1 }), 25);
  assert.equal(getLiquidityPct({}), 0);
});

test('Цвет на границе соответствует следующей полосе легенды', () => {
  const rows = [10, 30, 20, 50, 40].map(price => ({ median_price_per_m2: price }));
  const scale = marketScale('price', rows);
  assert.equal(scale.bands.length, 5);
  for (const [i, band] of scale.bands.entries()) {
    assert.equal(scale.colorOf({ median_price_per_m2: (i + 1) * 10 }), band.color);
  }
  assert.equal(marketScale('liquidity', []).colorOf({ liquidity_pct: 45 }), '#ef9142');
});

test('При одинаковой плотности в легенде остаётся один интервал', () => {
  const rows = Array(30).fill({ listings_count: 1 });
  const scale = marketScale('density', rows);
  assert.equal(scale.bands.length, 1);
  assert.equal(scale.colorOf(rows[0]), scale.bands[0].color);
});
