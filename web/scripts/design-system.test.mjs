import assert from 'node:assert/strict';
import { test } from 'node:test';
import { formatRub, formatRubPerSquareMeter } from '../src/utils/format.ts';

test('formatted ruble values keep the digits and unit together', () => {
  const groups = /[\u00a0\u202f]/u;
  const price = formatRub(14_500_000);
  assert.match(price, /^14[\u00a0\u202f]500[\u00a0\u202f]000\u00a0₽$/u);
  assert.deepEqual(price.split(groups), ['14', '500', '000', '₽']);
  assert.equal(formatRub(99.9), '100\u00a0₽');
  assert.match(formatRubPerSquareMeter(153_400), /^153[\u00a0\u202f]400\u00a0₽\/м²$/u);
});

test('the endpoints can separate at a range delimiter but keep their own units', () => {
  const range = `${formatRub(2_900_000)} – ${formatRub(3_200_000)}`;
  assert.deepEqual(range.split(' '), [formatRub(2_900_000), '–', formatRub(3_200_000)]);
});
