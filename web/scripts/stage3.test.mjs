import assert from 'node:assert/strict';
import { test } from 'node:test';
import { addEstimate, presentationPrice, readEstimateHistory, writeEstimateHistory } from '../src/utils/valuationPresentation.ts';

const example = (city, savedAt = 1, area = 44) => ({
  input: { city, area_total: area, rooms: 2, latitude: 55.74, longitude: 37.61 },
  label: 'Тестовый адрес', savedAt, prediction: { predicted_price: 12348765, predicted_price_per_m2: 280654,
    confidence_interval: { lower_bound: 11512340, upper_bound: 15355880 } }, explanation: null,
});

test('presentation rounds estimate and widens both bounds without changing input values', () => {
  const p = example('moscow').prediction;
  assert.deepEqual(presentationPrice(p.predicted_price, p.confidence_interval.lower_bound, p.confidence_interval.upper_bound),
    { price: 12350000, lower: 11500000, upper: 15400000 });
  assert.equal(p.predicted_price, 12348765);
});

test('estimates are limited per city, not globally, and exact duplicates replace the old record', () => {
  let history = [example('spb')];
  for (let i = 0; i < 12; i++) history = addEstimate(history, example('moscow', i, 50+i));
  assert.equal(history.filter(item => item.input.city === 'moscow').length, 10);
  assert.equal(history.filter(item => item.input.city === 'spb').length, 1);
  history = addEstimate(history, example('moscow', 99, 61));
  assert.equal(history[0].savedAt, 99);
  assert.equal(history.filter(item => item.input.area_total === 61).length, 1);
});

test('valid persisted manual calculations can be restored; broken storage has no effect on the page', () => {
  let value;
  const restore = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  try {
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => value, setItem: (key, v) => { value = v; } } });
    writeEstimateHistory([example('saratov')]);
    assert.deepEqual(readEstimateHistory(), [example('saratov')]);
    value = 'broken';
    assert.deepEqual(readEstimateHistory(), []);
  } finally {
    if (restore) Object.defineProperty(globalThis, 'localStorage', restore);
    else delete globalThis.localStorage;
  }
});
