import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sameListingAddress } from '../src/utils/addressSearch.ts';
import { estimateWithSellerPrice, sellerComparisonText, sellerPriceForComparison } from '../src/utils/valuationPresentation.ts';
import { matchedRadarEstimate, priceWarning } from '../src/utils/listingReview.ts';

const rub = value => `${value} ₽`;
const forecast = 20_607_406;
const range = { lower_bound: 14_837_332, upper_bound: 26_377_480 };
const compare = price => sellerComparisonText(price, forecast, range, rub);

test('current seller comparison price never mutates the immutable calculation snapshot', () => {
  const snapshot = { price: 18_500_000, prediction: { predicted_price: forecast, confidence_interval: range } };
  const saved = estimateWithSellerPrice(snapshot, sellerPriceForComparison(23_000_000));
  assert.equal(saved.price, 23_000_000);
  assert.equal(snapshot.price, 18_500_000);
  assert.equal(saved.prediction, snapshot.prediction);
  assert.equal(estimateWithSellerPrice(snapshot, 18_500_000), snapshot);
  assert.equal(estimateWithSellerPrice(snapshot).price, undefined);
  for (const invalid of [-1, 0, 0.1, NaN, Infinity, 100_000_000_001]) assert.equal(sellerPriceForComparison(invalid), undefined);
});

test('seller text rounds deltas, distinguishes range and exact boundaries, without inferring a missing range', () => {
  assert.match(compare(23_000_000), /2400000 ₽ выше ориентира, но внутри диапазона/);
  assert.match(compare(18_500_000), /2100000 ₽ ниже ориентира, но внутри диапазона/);
  assert.match(compare(range.lower_bound), /на нижней границе/);
  assert.match(compare(range.upper_bound), /на верхней границе/);
  assert.match(compare(range.lower_bound - 1), /Цена ниже диапазона/);
  assert.match(compare(range.upper_bound + 1), /Цена выше диапазона/);
  assert.match(compare(forecast), /совпадает с ориентиром и внутри диапазона/);
  assert.match(compare(forecast + 1), /выше ориентира менее чем на 1000 ₽/);
  assert.equal(sellerComparisonText(6_400_000, 20_288_355, undefined, rub), 'Примерно на 13900000 ₽ ниже ориентира.');
});

test('only the exact street and full house key can confirm a listing without coordinates', () => {
  assert.equal(sameListingAddress('Москва, Малая Филёвская ул., дом 10 корпус 2', 'Малая Филёвская улица, 10к2'), true);
  assert.equal(sameListingAddress('Москва, Тверская улица, 12', 'Тверская улица, 12с6'), false);
  assert.equal(sameListingAddress('Москва, Тверская улица, 12', '1-я Тверская-Ямская улица, 12'), false);
  assert.equal(sameListingAddress('улица Пушкина, 10', 'переулок Пушкина, 10'), false);
  assert.equal(sameListingAddress('Точка на карте', 'Точка на карте'), false);
});

test('a saved radar warning follows the same city, source, item and unmodified asking price only', () => {
  const ref = { offerId:'1234', source:'yandex' };
  const saved = { ...ref, city:'moscow', predictedPrice:20_288_355, askingPrice:6_400_000 };
  assert.equal(matchedRadarEstimate(saved,ref,'moscow'),saved);
  for (const bad of [{city:'spb'}, {source:'avito'}, {offerId:'001234'}, {predictedPrice:Infinity}, {askingPrice:-1}]) {
    assert.equal(matchedRadarEstimate({...saved,...bad},ref,'moscow'),undefined);
  }
  assert.equal(matchedRadarEstimate(saved,undefined,'moscow'),undefined);
  assert.equal(priceWarning(saved.askingPrice,22_579_234,saved),'current');
  assert.equal(priceWarning(saved.askingPrice,11_000_000,saved),'saved');
  assert.equal(priceWarning(7_500_000,11_000_000,saved),undefined);
  assert.equal(priceWarning(11_000_000,22_000_000,saved),'current');
  assert.equal(priceWarning(23_000_000,22_579_234,saved),undefined);
  assert.equal(priceWarning(undefined,22_579_234,saved),undefined);
});
