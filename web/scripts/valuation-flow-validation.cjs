/* Local stage 5 interface regression. No remote requests or live model writes. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const origin = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
assert(['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname));
const engine = process.env.BROWSER_ENGINE || 'chromium';
const longAddress = 'Москва, Центральный административный округ, Проектируемый проспект Архитектора Щусева, 15к2';
const point = [55.73142319, 37.58148721];
const longQuery = 'Проектируемый проспект Архитектора Щусева 15к2';
const prediction = { predicted_price: 8_132_678, predicted_price_per_m2: 189_132,
  confidence_interval: { lower_bound: 7_000_000, upper_bound: 9_000_000 }, input_mode: 'detailed' };
const fixture = { address: 'Москва, Тестовая улица, 9', city: 'moscow', offer_id: '91', source: 'yandex',
  url: 'https://realty.yandex.ru/offer/91/', rooms: 2, area_total: 43, price: 8_400_000, status: 'observed',
  distance_km: 0.3, observed_at: '2026-12-09T01:00:00Z' };

(async () => {
  const browser = await pw[engine].launch({ headless: true, ...(engine === 'chromium' && process.env.CHROME_EXECUTABLE
    ? { executablePath: process.env.CHROME_EXECUTABLE } : {}) });
  const errors = [], sent = [], indexRequests = [], unexpected = [];
  try {
    const page = await browser.newPage({ viewport: { width: 320, height: 568 }, hasTouch: true,
      isMobile: true, colorScheme: engine === 'webkit' ? 'dark' : 'light', reducedMotion: 'reduce' });
    page.setDefaultTimeout(12000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.hostname === 'tile.openstreetmap.org') return route.fulfill({
        contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>',
      });
      if (url.origin !== origin.origin) { unexpected.push(req.url()); return route.abort(); }
      if (p === '/api/v1/predict') { sent.push(req.postDataJSON()); return route.fulfill({ json: prediction }); }
      if (p === '/api/v1/explain') return route.fulfill({ json: { base_value_rub: 8e6, shap_contributions: [{ feature_name: 'area_total', feature_label_ru: 'Площадь', shap_value_rub: 132678 }] } });
      if (req.method() !== 'GET') { unexpected.push(req.method() + ' ' + p); return route.abort(); }
      if (p === '/locations/moscow.json') { indexRequests.push(p); return route.fulfill({ json: [[longAddress, ...point, 'address']] }); }
      if (p.endsWith('/building')) return route.fulfill({ json: {} });
      if (p.endsWith('/nearby')) return route.fulfill({ json: { radius_km: 1.5, items: [fixture] } });
      if (p === '/health') return route.fulfill({ json: { status: 'healthy', model_loaded: true } });
      if (p.endsWith('/model-info')) return route.fulfill({ json: { cities: { moscow: { trained_city: 'moscow' } } } });
      if (p.startsWith('/api/')) return route.fulfill({ status: 503, json: {} });
      return route.continue();
    });
    await page.addInitScript(() => {
      let keyboard = false;
      Object.defineProperty(visualViewport, 'height', { get: () => keyboard ? Math.round(innerHeight * .46) : innerHeight });
      window.setKeyboard = shown => { keyboard = shown; visualViewport.dispatchEvent(new Event('resize')); };
    });
    const shot = suffix => process.env.GEOESTATE_SCREENSHOTS && page.screenshot({
      path: path.join(process.env.GEOESTATE_SCREENSHOTS, `valuation-flow-${engine}-${suffix}.png`),
    });
    const atTop = () => page.evaluate(() => new Promise(resolve => {
      window.scrollTo(0, 0); requestAnimationFrame(() => requestAnimationFrame(resolve));
    }));
    const historyFromStorage = () => page.evaluate(() => JSON.parse(localStorage.getItem('geoestate-estimate-history-v1') || '[]'));
    await page.goto(new URL('?section=assessment&city=moscow', origin).href);
    const loc = page.locator('#calc-location'), area = page.locator('#calc-area');
    const submit = page.getByRole('button', { name: 'Оценить квартиру', exact: true });
    const dock = page.getByRole('navigation', { name: 'Основная навигация' });
    await loc.waitFor();
    await atTop();
    const [addressBox, areaBox, dockBox] = await Promise.all([loc.boundingBox(), area.boundingBox(), dock.boundingBox()]);
    assert(addressBox.y < 330 && addressBox.y + addressBox.height < dockBox.y);
    assert(areaBox.y + areaBox.height < dockBox.y, 'area fits on the first compact screen');
    assert(await page.locator('.room-control').evaluate(el => [...el.children].every(child => child.offsetWidth >= 44 && child.offsetHeight >= 44)));
    await shot('first-screen');
    await page.getByRole('radio', { name: 'Продаю', exact: true }).check();
    await loc.fill(longQuery);
    await page.getByRole('option', { name: new RegExp(longAddress) }).click();
    assert.equal(await loc.inputValue(), longAddress);
    const label = page.locator('.address-confirmed-label');
    await loc.blur();
    await label.waitFor();
    assert.equal(await label.innerText(), longAddress);
    assert(await label.evaluate(el => el.offsetHeight > 55 && el.scrollWidth <= el.clientWidth), 'long accepted address wraps');
    await area.fill('9');
    await submit.click();
    assert.equal(await area.getAttribute('aria-invalid'), 'true');
    assert.equal(await area.evaluate(el => document.activeElement === el), true);
    assert.match(await page.getByRole('alert').innerText(), /Укажите площадь от 10 до 500/);
    assert.equal(sent.length, 0);
    await area.fill('43');
    await page.locator('h1').click();
    await atTop();
    const bounds = await submit.boundingBox(), dockReadyBox = await dock.boundingBox();
    assert(bounds.y >= 0 && bounds.y + bounds.height <= dockReadyBox.y - 2, 'ready CTA stays above the dock');
    assert(await submit.evaluate(el => el.contains(document.elementFromPoint(el.getBoundingClientRect().x + 25, el.getBoundingClientRect().y + 22))), 'ready CTA is interactive');
    await shot('ready');
    await area.focus();
    await page.evaluate(() => window.setKeyboard(true));
    await page.waitForFunction(() => document.documentElement.hasAttribute('data-keyboard-open'));
    assert.equal(await submit.evaluate(el => getComputedStyle(el.parentElement).position), 'static');
    assert.equal(await area.evaluate(el => document.activeElement === el), true);
    await page.evaluate(() => window.setKeyboard(false));
    await page.waitForFunction(() => !document.documentElement.hasAttribute('data-keyboard-open'));
    await submit.click();
    const result = page.getByRole('region', { name: 'Результат оценки' });
    await result.getByRole('heading', { name: 'Прогноз модели' }).waitFor();
    await result.getByRole('heading', { name: 'Данные для сравнения' }).waitFor();
    assert.match(await result.locator('.valuation-evidence').innerText(), /Предложений: 1.*Последнее наблюдение:/);
    assert.equal(await result.locator('.price-value + .price-range + .unit-value').count(), 1);
    await result.locator('.price-scene').evaluate(node => node.scrollIntoView({ block: 'start' }));
    await shot('estimate');
    assert(!await result.getByText('Базовое значение модели', { exact: false }).isVisible());
    await result.getByText('Инфраструктура и методика', { exact: true }).click();
    await result.getByText('Базовое значение модели', { exact: false }).waitFor();
    await shot('result');
    assert.deepEqual(sent[0], { city: 'moscow', latitude: point[0], longitude: point[1], rooms: 2, area_total: 43, is_studio: false });
    const saved = await historyFromStorage();
    assert.equal(saved[0].label, longAddress);
    await page.getByRole('button', { name: 'История', exact: true }).click();
    const history = page.getByRole('dialog', { name: 'История оценок' });
    assert.match(await history.locator('.history-entry').innerText(), /15к2.*8\s130\s000\s₽.*2 комн.*43 м²/s);
    await shot('history');
    await history.locator('.history-entry').click();
    assert.equal(await loc.inputValue(), longAddress);
    assert.deepEqual(await historyFromStorage(), saved);
    assert.equal(sent.length, 1, 'restoring an estimate does not rerun it');
    await page.getByRole('button', { name: 'На карте', exact: true }).click();
    const picker = page.getByRole('dialog', { name: 'Точка на карте' });
    await picker.getByTestId('valuation-map').click({ position: { x: 90, y: 120 } });
    const coordinateText = await picker.locator('.point-picker-actions [aria-live]').innerText();
    await picker.getByRole('button', { name: 'Применить точку' }).click();
    assert.equal(await loc.inputValue(), 'Точка на карте');
    const coordinates = page.locator('.location-coordinates');
    assert(!await coordinates.locator('p').isVisible());
    await coordinates.locator('summary').click();
    assert.equal(await coordinates.locator('p').innerText(), coordinateText);
    await area.fill('41');
    await submit.click();
    await result.getByRole('heading', { name: 'Прогноз модели' }).waitFor();
    const last = (await historyFromStorage())[0];
    assert.match(last.label, /^Точка на карте · /, 'persisted marker identity remains unchanged');
    assert.equal(await result.locator('.price-city').innerText(), 'Точка на карте');
    assert.equal(sent.length, 2);
    assert.equal(sent[1].latitude, last.input.latitude);
    assert.equal(sent[1].longitude, last.input.longitude);
    assert.equal(indexRequests.length, 1, 'same-city restoration and point selection do not reload index');
    await page.setViewportSize({ width: 568, height: 320 });
    assert.equal(await submit.evaluate(el => getComputedStyle(el.parentElement).position), 'static', 'short landscape does not block the form');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
    console.log(`PASS ${engine}: compact screen, address wrapping, inline validation, keyboard/ready CTA, unchanged payload, result order, history, marker, retained index and landscape`);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
