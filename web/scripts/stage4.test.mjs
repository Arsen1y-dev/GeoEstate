import assert from 'node:assert/strict';
import { test } from 'node:test';
import { changeBands, changeColor, emptyMarketFilters, findMarketCell, marketFilters } from '../src/utils/marketMap.ts';

test('range filters reject reversed bounds; studio is zero, not empty', () => {
  assert.equal(marketFilters({ ...emptyMarketFilters, min_price: '9000000', max_price: '5000000' }), null);
  assert.equal(marketFilters({ ...emptyMarketFilters, min_area: '60', max_area: '20' }), null);
  assert.equal(marketFilters({ ...emptyMarketFilters, rooms: '0' })?.rooms, 0);
  assert.equal(marketFilters(emptyMarketFilters)?.rooms, undefined);
});

test('address and keyboard selection use actual polygon rather than an arbitrary nearby cell', () => {
  const rectangle = { geometry: { coordinates: [[[1, 1], [3, 1], [3, 2], [1, 2], [1, 1]]] } };
  assert.equal(findMarketCell([rectangle], 1.5, 2), rectangle);
  assert.equal(findMarketCell([rectangle], 2.5, 2), undefined);
});

test('zero price change is a neutral data color, not empty history', () => {
  assert.equal(changeColor(0), changeBands[2].color);
  assert.equal(changeColor(null), changeBands[5].color);
  assert.equal(changeColor(-10), changeBands[0].color);
  assert.equal(changeColor(10), changeBands[4].color);
});
