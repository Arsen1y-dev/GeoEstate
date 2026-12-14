import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseEngelsArchive } from '../src/utils/engelsArchive.ts';
import { publishedEngelsArchive } from './engels-archive.fixture.mjs';

test('public archive has exactly five verified aggregate windows with dates and no live values', () => {
  const valid = publishedEngelsArchive();
  assert.deepEqual(parseEngelsArchive(valid), valid.periods);
});

test('wrong scope, city, dates, period or totals fail the entire static archive closed', () => {
  for (const change of [
    manifest => { manifest.city = 'saratov'; },
    manifest => { manifest.availability_evaluated = true; },
    manifest => { delete manifest.periods[14]; },
    manifest => { manifest.periods[60].start = '2026-11-31'; },
    manifest => { manifest.periods[60].cities[0].series[4].day = '2026-11-31'; },
    manifest => { manifest.periods[30].cities[0].price_observations++; },
    manifest => { manifest.periods[7].cities[0].latest_offer_count = 0; },
    manifest => { manifest.periods[90].cities[0].series.at(-1).withdrawn = 0; },
    manifest => { manifest.periods[14].selected.distribution_count++; },
  ]) {
    const manifest = publishedEngelsArchive();
    change(manifest);
    assert.equal(parseEngelsArchive(manifest), undefined);
  }
});

test('nested private fields, geographic output and thin public prices fail closed', () => {
  for (const change of [
    manifest => { manifest.raw_offers = ['slot']; },
    manifest => { manifest.periods[7].cities[0].series[0].offer_id = 'slot'; },
    manifest => { manifest.periods[14].selected.distribution[0].address = 'street'; },
    manifest => { manifest.periods[30].selected.zones.push({ h3_index: 'cell', latitude: 51.49, longitude: 46.13 }); },
    manifest => { manifest.periods[60].cities[0].series.at(-3).median_ppm2 = 120000; },
    manifest => { manifest.periods[90].selected.distribution[0].count = 9; manifest.periods[90].selected.distribution_count = 9; },
  ]) {
    const manifest = publishedEngelsArchive();
    change(manifest);
    assert.equal(parseEngelsArchive(manifest), undefined);
  }
});
