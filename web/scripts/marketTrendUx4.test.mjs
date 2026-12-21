import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DAY_MS, trendCalendar, trendDay, trendDayMs, trendSegments } from '../src/utils/marketTrend.ts';

const row = (day, median_ppm2, count = 4) => ({ day, median_ppm2, count });

test('explicit null values and omitted calendar dates never bridge price segments', () => {
  const values = [
    row('2026-12-01', 10), row('2026-12-02', 20), row('2026-12-03', null, 2),
    row('2026-12-04', 40), row('2026-12-07', 60), row('2026-12-08', 70),
  ];
  assert.deepEqual(trendSegments(values).map(segment => segment.map(point => point.day)),
    [['2026-12-01','2026-12-02'],['2026-12-04'],['2026-12-07','2026-12-08']]);
  assert.equal(trendDay(trendDayMs(values[3].day) + DAY_MS), '2026-12-05');
});

test('visible interval trims only empty edges; full requested calendar remains available', () => {
  const known = ['2026-12-06','2026-12-09'];
  const trimmed = trendCalendar('2026-11-10','2026-12-09',known,false);
  assert.equal(trendDay(trimmed.start),'2026-12-06');
  assert.equal(trendDay(trimmed.end),'2026-12-09');
  assert.equal(trimmed.clipped,true);
  assert.equal(trendDay(trendCalendar('2026-11-10','2026-12-09',known,true).start),'2026-11-10');
  assert.equal(trendCalendar('2026-11-10','2026-12-09',[],false),undefined);
});

test('daily medians exclude uncovered, out-of-window and below-threshold prices', async () => {
  const { observedMedians, observedPriceChange } = await import('../src/utils/marketTrend.ts');
  const data = [
    row('2026-11-18',500,14), row('2026-11-19',460,4), row('2026-11-20',100,12),
    { ...row('2026-11-21',900,20),covered:false }, row('2026-11-22',0,12), row('2026-11-23',125,10),
  ];
  const eligible = observedMedians(data,10,'2026-11-19','2026-11-23');
  assert.deepEqual(eligible.map(point=>point.day),['2026-11-20','2026-11-23']);
  assert.equal(observedPriceChange(eligible).percent,25);
  assert.equal(observedPriceChange(eligible.slice(0,1)),undefined);
  assert.deepEqual(trendSegments(data,10).map(part=>part.length),[1,1,1]);
});
