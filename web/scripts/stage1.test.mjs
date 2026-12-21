import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { findPlaces, indexPlaces } from '../src/utils/addressSearch.ts';
import { hasUsableListingNumbers, requiresListingReview } from '../src/utils/listingReview.ts';

const Moscow = JSON.parse(readFileSync(new URL('../public/locations/moscow.json', import.meta.url), 'utf8'));
const indexed = indexPlaces(Moscow);
const exact = ['Москва, Тверская улица, 12', 55.764, 37.607, 'address'];

test('Тверская 12: exact entry first when it exists; no unrelated street', () => {
  const matches = findPlaces(indexPlaces([...Moscow, exact]), 'Тверская 12');
  assert.deepEqual(matches.options[0], exact);
  assert.equal(matches.missingExact, false);
  assert.ok(matches.options.every(([label]) => label.startsWith('Москва, Тверская улица,')));
});

test('Тверская 12: index only has buildings 12с6 and 12с8, no fabricated exact address', () => {
  const matches = findPlaces(indexed, 'Тверская 12');
  assert.deepEqual(matches.options.map(([label]) => label), ['Москва, Тверская улица, 12с6', 'Москва, Тверская улица, 12с8']);
  assert.equal(matches.missingExact, true);
});

test('Moscow prefix, short street form, е/ё and house suffix resolve the correct address', () => {
  const matches = findPlaces(indexed, 'Москва, ул. Малая Филевская, д. 10 к. 2');
  assert.equal(matches.options[0]?.[0], 'Москва, Малая Филёвская улица, 10к2');
  assert.equal(matches.missingExact, false);
});

test('unusually low is a review flag, distinct from invalid numbers', () => {
  const sample = { actual_price: 6400000, predicted_price: 20288355, area_total: 43, rooms: 2, undervalued_pct: 68.5 };
  assert.equal(requiresListingReview(sample), true);
  assert.equal(requiresListingReview({ ...sample, actual_price: 16000000 }), false);
  assert.equal(hasUsableListingNumbers(sample), true);
  assert.equal(hasUsableListingNumbers({ ...sample, area_total: 0 }), false);
  assert.equal(hasUsableListingNumbers({ ...sample, actual_price: null }), false);
  assert.equal(hasUsableListingNumbers({ ...sample, rooms: 0 }), true);
});

test('No fallback into Dubna when Moscow Tverskaya 1 is absent', () => {
  for (const q of ['Тверская улица, 1','Дубна']) {
    const matches = findPlaces(indexed, q);
    assert.deepEqual(matches.options, []);
  }
  assert.equal(findPlaces(indexed, 'Тверская улица, 1').missingExact, true);
});

test('City snapshots retain near-border and intracity settlements but no neighboring towns', () => {
  for (const [city, prohibited, valid] of [
    ['spb', ['Мурино','Кудрово'], 'Октябрьская набережная, 126к2'],
    ['saratov', ['Балаково','Тепличный'], 'улица имени В.И. Гришаева, 10'],
  ]) {
    const rows = JSON.parse(readFileSync(new URL(`../public/locations/${city}.json`, import.meta.url), 'utf8'));
    const cityIndex = indexPlaces(rows);
    for (const query of prohibited) assert.deepEqual(findPlaces(cityIndex,query).options,[]);
    assert.ok(findPlaces(cityIndex,valid).options[0][0].includes(valid));
  }
  assert.ok(Moscow.some(([label]) => label.startsWith('Московский,')));
  const presets=JSON.parse(readFileSync(new URL('../src/data/city-presets.json', import.meta.url), 'utf8'));
  assert.ok(!JSON.stringify(presets).match(/Мурино|Кудрово|Тепличный/));
});
