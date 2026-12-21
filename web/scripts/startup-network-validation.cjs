const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:4185/');
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname), 'Use a loopback production-preview');
const engine = process.env.BROWSER_ENGINE || 'chromium';

async function within(browser, section, run) {
  const page = await browser.newPage({ viewport: { width: 402, height: 874 }, isMobile: true, hasTouch: true,
    deviceScaleFactor: 1, reducedMotion: 'reduce' });
  const errors = [], writes = [], paths = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin !== base.origin) return;
    if (request.method() !== 'GET') writes.push(request.method());
    paths.push(url.pathname);
  });
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== base.origin || route.request().method() !== 'GET') return route.abort();
    if (url.pathname === '/health') return route.fulfill({ json: { status: 'healthy', model_loaded: true } });
    if (url.pathname.startsWith('/api/')) return route.fulfill({ status: 503, json: { detail: 'isolated test' } });
    return route.continue();
  });
  try {
    await page.goto(new URL('/?section=' + section + '&city=moscow', base).href, { waitUntil: 'networkidle' });
    await page.locator('main h1:visible').first().waitFor({ timeout: 8000 });
    const calculatorFiles = () => paths.filter(path => /\/assets\/ValuationCalculator-[\w-]+\.js$/.test(path)).length;
    const indexFiles = () => paths.filter(path => path === '/locations/moscow.json').length;
    await run({ page, calculatorFiles, indexFiles });
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);
  } finally { await page.close(); }
}

(async () => {
  const executablePath = engine === 'chromium' ? process.env.CHROME_EXECUTABLE : undefined;
  const browser = await pw[engine].launch(executablePath ? { executablePath } : {});
  try {
    await within(browser, 'about', async ({ page, calculatorFiles, indexFiles }) => {
      assert.equal(calculatorFiles(), 0, 'About never opened the calculator');
      assert.equal(indexFiles(), 0, 'About does not need the address index');
      await page.getByRole('button', { name: 'Оценка', exact: true }).tap();
      const area = page.locator('#calc-area');
      await area.waitFor({ timeout: 8000 });
      await area.fill('62');
      await page.waitForFunction(() => performance.getEntriesByType('resource').some(e => e.name.endsWith('/locations/moscow.json')));
      assert.equal(calculatorFiles(), 1);
      assert.equal(indexFiles(), 1);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).tap();
      await page.getByRole('button', { name: 'Оценка', exact: true }).tap();
      assert.equal(await area.inputValue(), '62');
      assert.equal(indexFiles(), 1, 'Visiting again preserves the loaded index');
    });
    await within(browser, 'map', async ({ page, calculatorFiles, indexFiles }) => {
      assert.equal(calculatorFiles(), 0, 'Map must not preload a hidden calculator');
      assert.equal(indexFiles(), 1, 'Map uses its own single address index load');
      const colors = await page.evaluate(() => {
        const area = document.createElement('div');
        area.hidden = true;
        area.innerHTML = '<button class="estimate-button">Проверка</button><button class="link-action">Повторить</button>';
        const shell = document.querySelector('.app-shell');
        shell.append(area);
        try {
          const primary = getComputedStyle(area.children[0]);
          const link = getComputedStyle(area.children[1]);
          const expected = getComputedStyle(shell);
          return [primary.backgroundColor, expected.getPropertyValue('--accent-fill').trim(),
            link.color, expected.getPropertyValue('--action').trim()];
        } finally { area.remove(); }
      });
      const normalize = color => page.evaluate(value => {
        const element = document.createElement('span');
        document.body.append(element);
        element.style.color = value;
        const result = getComputedStyle(element).color;
        element.remove();
        return result;
      }, color);
      assert.equal(colors[0], await normalize(colors[1]), 'Map primary action uses the global accent');
      assert.equal(colors[2], await normalize(colors[3]), 'Map retry action uses the global link color');
    });
    console.log(`PASS ${engine}: direct About/Map startup, first calculator load, no duplicate address index, draft preserved`);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
