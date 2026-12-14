/*
 * Isolated regression browser for UX1; requires the app and an existing Playwright.
 * PLAYWRIGHT_MODULE=/path/to/playwright [BROWSER_ENGINE=webkit] node scripts/valuation-ux1-validation.cjs
 * All API replies below are fixtures; POST never reaches the backend.
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const houseA = { building_year: 1961, floors_total: 5, building_type: 'brick' };
const houseB = { building_year: 2011, floors_total: 24, building_type: 'monolith' };
const pointA = [55.745, 37.565], pointB = [55.752, 37.607];
const titleA = 'Малая Филёвская улица, 10к2', titleB = 'Тверская улица, 12с6';
const price = 20_607_406, lower_bound = 14_837_332, upper_bound = 26_377_480;
const quote = { predicted_price: price, predicted_price_per_m2: 479_242,
  confidence_interval: { lower_bound, upper_bound }, input_mode: 'detailed' };
const offersKey = 'geoestate-favorite-estimates-v1';

(async () => {
  const engine = process.env.BROWSER_ENGINE || 'chromium';
  const browser = await playwright[engine].launch({ headless: true,
    ...(process.env.CHROME_EXECUTABLE ? { executablePath: process.env.CHROME_EXECUTABLE } : {}) });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 980 }, reducedMotion: 'reduce' });
    const sent = [], errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== base.origin) return route.abort();
      const p = url.pathname;
      if (p.endsWith('/locations/moscow.json')) return route.fulfill({ json: [[titleA, ...pointA, 'address'], [titleB, ...pointB, 'address']] });
      if (!p.startsWith('/api/')) return req.method() === 'GET' ? route.continue() : route.abort();
      if (p.endsWith('/predict')) { sent.push(req.postDataJSON()); return route.fulfill({ json: quote }); }
      if (p.endsWith('/explain')) return route.fulfill({ json: { base_value_rub: 20e6, shap_contributions: [] } });
      if (p.endsWith('/nearby')) return route.fulfill({ json: { radius_km: 1.5, items: [] } });
      if (p.endsWith('/building')) return route.fulfill({ json: url.searchParams.get('address').includes('Филёвская') ? houseA : houseB });
      if (p.endsWith('/listing')) return route.fulfill({ json: { offer_id: 'ux1', city: 'moscow', source: 'yandex',
        address: titleA, latitude: pointA[0], longitude: pointA[1], floor: 3, rooms: 2, area_total: 43,
        price: 18_500_000, house: houseA, status: 'observed' } });
      return route.fulfill({ status: 503, json: { detail: 'Outside this test fixture' } });
    });
    await page.goto(base.href);
    const loc = page.locator('#calc-location'), area = page.locator('#calc-area');
    const year = page.locator('#calc-year'), floor = page.locator('#calc-floor'), seller = page.locator('#calc-seller-price');
    const submit = page.getByRole('button', { name: 'Оценить квартиру', exact: true });
    const result = page.locator('.price-value');
    const advice = page.getByText(/Точного адреса нет в базе. Попробуйте/);
    const alert = page.getByRole('alert').filter({ hasText: 'Выберите адрес' });
    const oldObject = page.getByText(/Параметры прежней квартиры и цена продавца сброшены/);
    const stored = () => page.evaluate(key => JSON.parse(localStorage.getItem(key)), offersKey);
    await loc.fill('Глубокая улица 999'); await advice.waitFor(); await submit.scrollIntoViewIfNeeded();
    const box = await submit.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height * 0.9);
    await alert.waitFor(); assert.equal(await loc.getAttribute('aria-invalid'), 'true');
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'calc-location');
    await loc.fill('Несуществующая улица 962'); await loc.press('Enter'); await alert.waitFor();
    assert.equal(sent.length, 0);

    await page.getByText('Вставить ссылку на объявление', { exact: true }).click();
    await page.locator('#calc-listing-url').fill('https://realty.yandex.ru/offer/123/');
    await page.getByRole('button', { name: 'Заполнить из объявления' }).click();
    await page.getByText('Параметры взяты из локальной выгрузки.', { exact: true }).waitFor();
    assert.equal(await year.inputValue(), '1961'); assert.equal(await floor.inputValue(), '3');
    await submit.click(); await result.waitFor();
    assert.equal(sent[0].building_year, 1961);

    await page.getByRole('button', { name: 'Сохранить оценку', exact: true }).click();
    await seller.fill('23000000');
    await page.getByText(/Примерно на .*выше ориентира, но внутри диапазона/).waitFor();
    await page.getByRole('button', { name: 'Обновить цену в избранном', exact: true }).click();
    const first = await stored();
    assert.equal(first.length, 1); assert.equal(first[0].estimate.price, 23e6);
    await seller.fill(String(lower_bound - 1));
    await page.getByText(/Цена ниже диапазона оценки/).waitFor(); await page.getByText(/Границы до округления:/).waitFor();
    // Simulate a pre-UX1 key to verify existing local saved estimates rehydrate.
    await page.evaluate(key => {
      const [entry] = JSON.parse(localStorage.getItem(key));
      const row = entry.estimate, p = row.prediction, bounds = p.confidence_interval;
      const fields = Object.entries(row.input).sort(([a],[b]) => a.localeCompare(b));
      const legacy = JSON.stringify([row.label, row.price ?? null, fields, [p.predicted_price,
        p.predicted_price_per_m2, bounds.lower_bound, bounds.upper_bound, p.input_mode ?? null]]);
      localStorage.setItem(key, JSON.stringify([{ ...entry, key: legacy }]));
    }, offersKey);
    await page.reload(); await page.getByRole('navigation', { name: 'Основная навигация' }).getByRole('button', { name: 'Избранное' }).click();
    const saved = page.getByTestId('favorite-estimate');
    await saved.getByRole('button', { name: 'Восстановить оценку' }).click(); await result.waitFor();
    assert.equal(await seller.inputValue(), '23000000'); assert.equal(sent.length, 1);
    await submit.click(); await page.getByRole('button', { name: 'Сохранить оценку', exact: true }).click();
    assert.equal((await stored()).length, 2, 'An explicitly rerun valuation is a separate calculation');

    async function applyPicker(moved) {
      await page.getByRole('button', { name: 'На карте', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Точка на карте' });
      await dialog.waitFor();
      if (moved) await page.getByTestId('valuation-map').click({ position: { x: 120, y: 125 } });
      else await dialog.getByRole('button', { name: 'Выбрать центр' }).click();
      await dialog.getByRole('button', { name: 'Применить точку' }).click();
    }
    await applyPicker(false); assert.equal(await loc.inputValue(), titleA); assert.equal(await seller.inputValue(), '23000000'); assert.equal(await year.inputValue(), '1961');
    await applyPicker(true); await oldObject.waitFor();
    for (const field of [area, seller, year, floor, page.locator('#calc-floors-total')]) assert.equal(await field.inputValue(), '');
    await area.fill('43'); await submit.click(); await result.waitFor();
    for (const key of ['building_year', 'floors_total', 'floor', 'building_type']) assert.equal(sent.at(-1)[key], undefined);
    await loc.fill('Тверская 12с6');
    await page.getByRole('option', { name: /Тверская улица, 12с6/ }).click();
    await page.getByText(/Сведения о доме взяты/).waitFor();
    assert.equal(await year.inputValue(), '2011'); assert.equal(await floor.inputValue(), '');
    assert.deepEqual(errors, []);
    console.log(`PASS ${engine}: first pointer+Enter, favorite price update/reload/new calculation, interval rounding, exact and moved location`);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
