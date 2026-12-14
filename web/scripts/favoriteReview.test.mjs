import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compareFavoriteReview, favoriteEvidence } from '../src/utils/favoriteReview.ts';

const t = day => `2024-12-${String(day).padStart(2,'0')}T10:00:00Z`;
const row = (day, latest_price = 7_500_000, status = 'observed') => ({
  source:'yandex', offer_id:'501', latest_price, status, status_observed_at:t(day), price_observed_at:t(day), last_recheck_at:t(day),
});
const first = favoriteEvidence(row(6));

test('first valid observation sets a baseline, not a notification', () => {
  assert.deepEqual(compareFavoriteReview(undefined, row(6)), { initial:true, anchor:first });
  assert.deepEqual(compareFavoriteReview(first, row(6)), {});
  assert.deepEqual(compareFavoriteReview(undefined, { ...row(6), status:'unknown' }), {});
});

test('date and price must be newer and compatible; stale or same-time contradictions do not alert', () => {
  for (const candidate of [row(3,6_400_000), row(6,6_400_000), { ...row(8,6_400_000), status:'unknown' },
    { ...row(8,6_400_000), price_observed_at:t(2) }, { ...row(8,6_400_000), status_observed_at:t(2) },
    { ...row(8,6_400_000), status_observed_at:'2999-01-01T10:00:00Z' },
    { ...row(8,6_400_000), status_observed_at:'2026-11-31T10:00:00Z' }]) {
    const decision = compareFavoriteReview(first,candidate);
    assert.equal(decision.change,undefined);
    assert.equal(decision.anchor?.price?.amount ?? first.price.amount,7_500_000);
  }
  const decision = compareFavoriteReview(first,row(9,6_400_000));
  assert.deepEqual(decision.change,{kind:'drop',before:7_500_000,after:6_400_000,at:t(9)});
  assert.deepEqual(compareFavoriteReview(decision.anchor,row(9,6_400_000)),{});
});

test('withdrawal requires the specific status event date and does not repeat after review', () => {
  const close = { ...row(9,null,'withdrawn'), price_observed_at:null };
  assert.deepEqual(compareFavoriteReview(first,{...close,status_observed_at:undefined}),{});
  assert.equal(favoriteEvidence({...close,status_observed_at:t(4)},first),undefined);
  assert.equal(favoriteEvidence({...close,status_observed_at:t(6)},first),undefined);
  assert.equal(favoriteEvidence(close,first).state.status,'withdrawn');
  const decision = compareFavoriteReview(first,close);
  assert.deepEqual(decision.change,{kind:'withdrawn',at:t(9)});
  assert.equal(compareFavoriteReview(decision.anchor,{...close,status_observed_at:t(10)}).change,undefined);
  const reopened = compareFavoriteReview(decision.anchor,row(10,6_400_000));
  assert.equal(reopened.change,undefined);
  assert.equal(reopened.anchor.state.status,'observed');
  assert.equal(compareFavoriteReview(reopened.anchor,{...close,status_observed_at:t(11)}).change.kind,'withdrawn');
});

test('a later comparable rise quietly advances the baseline and an unknown visit never consumes it', () => {
  const rise = compareFavoriteReview(first,row(8,8_000_000));
  assert.equal(rise.change,undefined);
  assert.deepEqual(compareFavoriteReview(rise.anchor,undefined),{});
  assert.equal(compareFavoriteReview(rise.anchor,row(9,7_900_000)).change.before,8_000_000);
  const legacy = { ...row(8), status_observed_at:undefined };
  assert.equal(favoriteEvidence(legacy).state.at,legacy.price_observed_at);
});
