import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { engelsRoomGroups, parseEngelsArchive } from '../src/utils/engelsArchive.ts';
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

test('published room medians are restricted to the same city, historical period and total as the public archive', () => {
  const rooms = JSON.parse(readFileSync(new URL('../src/data/engels-rooms-archive.json', import.meta.url), 'utf8'));
  const archive = parseEngelsArchive(JSON.parse(readFileSync(new URL('../public/engels-market-archive.json', import.meta.url), 'utf8')));
  assert.deepEqual(engelsRoomGroups(rooms, archive), rooms.groups);
  assert.equal(engelsRoomGroups(rooms), undefined);
  assert.equal(engelsRoomGroups(rooms, parseEngelsArchive(publishedEngelsArchive())), undefined);
  for (const change of [
    value => { value.city = 'saratov'; },
    value => { value.availability_evaluated = true; },
    value => { value.period.last_day = '2026-11-25'; },
    value => { value.period.observed_days++; },
    value => { value.groups[1].rooms = '2'; },
    value => { value.groups[2].count++; },
    value => { value.groups[0].count = 9; value.groups[1].count += 25; },
    value => { value.groups[1].median_ppm2 = 0; },
    value => { value.groups[1].address = 'private'; },
    value => { value.period.latitude = 51.49; },
    value => { value.offer_id = 'private'; },
  ]) {
    const changed = structuredClone(rooms);
    change(changed);
    assert.equal(engelsRoomGroups(changed, archive), undefined);
  }
});

test('the separate December sample contains only approved aggregate observations, not live inventory or a series', () => {
  const snapshot = JSON.parse(readFileSync(new URL('../src/data/engels-december-observations.json', import.meta.url), 'utf8'));
  assert.deepEqual(snapshot, {
    city: 'engels', schema_version: 1, observation_scope: 'historical_only', availability_evaluated: false,
    period: { first_day: '2026-12-02', last_day: '2026-12-08', observed_days: 6 },
    median_ppm2: 101300, price_observations: 132, groups: [
      { rooms: '0–1', count: 39, median_ppm2: 130000 },
      { rooms: '2', count: 51, median_ppm2: 98500 },
      { rooms: '3+', count: 42, median_ppm2: 85900 },
    ],
  });
});
