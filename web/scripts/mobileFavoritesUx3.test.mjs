import assert from 'node:assert/strict';
import { test } from 'node:test';
import { favoritePosition, restoreFavoriteOrder } from '../src/utils/favoriteOrder.ts';
import { radarFilterCount } from '../src/utils/radarControls.ts';

const filters = { minPrice:'', maxPrice:'', minArea:'', maxArea:'', dateType:'publication',from:'',to:'',drop:false,favorites:false };
const initial = { discount:15, rooms:'all', sort:'discount', includeArchive:false, filters };

test('filter count counts applied groups, not text input, both boundaries, or dates without a window', () => {
  assert.equal(radarFilterCount(initial), 0);
  assert.equal(radarFilterCount({ ...initial, rooms:'0', filters:{...filters,minPrice:'1',maxPrice:'20',dateType:'first'} }), 2);
  assert.equal(radarFilterCount({ ...initial, sort:'drop', includeArchive:true, filters:{...filters,from:'2026-01-01',to:'2026-01-05',drop:true,favorites:true} }), 5);
});

test('undo restores the saved objects and original order even after overlapping deletions', () => {
  const a = {key:'a',savedAt:5,price:8}, b = {key:'b',savedAt:5,price:7}, c = {key:'c',savedAt:5,price:6};
  const order = [a.key,b.key,c.key];
  let rows = [c];
  rows = restoreFavoriteOrder(rows,b,favoritePosition(rows,b.key,order));
  rows = restoreFavoriteOrder(rows,a,favoritePosition(rows,a.key,order));
  assert.deepEqual(rows,[a,b,c]);
  assert.equal(restoreFavoriteOrder(rows,{...a,price:999},{index:3}),rows,'An intervening save must not be overwritten or duplicated');
});
