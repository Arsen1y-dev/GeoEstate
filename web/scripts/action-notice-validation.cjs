/* Local fixture-only check. No real network, data or favorites. */
const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const { installMapRoutes } = require('./market-map-fake-server.cjs');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:4173/');
const engine = process.env.BROWSER_ENGINE || 'chromium';
assert(['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname), 'Use a local app');
const visible = node => getComputedStyle(node).visibility === 'visible';

async function main() {
  const b = await pw[engine].launch(engine === 'chromium' && process.env.CHROME_EXECUTABLE
    ? { executablePath: process.env.CHROME_EXECUTABLE } : {});
  try {
    const p = await b.newPage({ viewport: { width: 402, height: 874 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' });
    p.setDefaultTimeout(7500);
    const errors = [];
    p.on('pageerror', error => errors.push(error.message));
    const { unexpected } = await installMapRoutes(p, base);
    const location = new URL(base);
    location.search = '?section=radar&city=saratov';
    await p.goto(location.href);
    const notice = p.getByTestId('action-notice');
    const pill = p.locator('.app-notice-pill');
    const text = message => notice.getByText(message, { exact: true }).waitFor({ state: 'attached' });
    assert.equal(await notice.textContent(), '');

    await p.getByRole('button', { name: /^Добавить в избранное:/ }).first().click();
    await text('Добавлено в избранное');
    await pill.waitFor({ state: 'visible' });
    if (process.env.NOTICE_SCREENSHOT) await p.screenshot({path:process.env.NOTICE_SCREENSHOT});
    const styling = await pill.evaluate(node => ({ pointer: getComputedStyle(node).pointerEvents,
      animation: getComputedStyle(node).animationName, filter: getComputedStyle(node).backdropFilter }));
    assert.deepEqual(styling, { pointer: 'none', animation: 'none', filter: 'none' });
    const keyboardHidden = await pill.evaluate(node => {
      document.documentElement.setAttribute('data-keyboard-open', '');
      const hidden = getComputedStyle(node).visibility === 'hidden';
      document.documentElement.removeAttribute('data-keyboard-open');
      return hidden;
    });
    assert(keyboardHidden);

    const filter = () => p.getByRole('button', { name: /^Фильтры(?: \(\d+\))?$/ });
    await filter().click();
    assert.equal(await pill.evaluate(visible), false, 'no visibility over native dialog');
    const sheet = p.getByRole('dialog', { name: 'Фильтры радара' });
    await p.keyboard.press('Escape');
    await sheet.waitFor({ state: 'hidden' });
    await p.getByRole('button', { name: /^Убрать из избранного:/ }).first().click();
    await pill.waitFor({ state: 'detached' });
    assert.equal(await notice.textContent(), '', 'no stale add or extra removal message');

    await filter().click();
    await sheet.getByLabel('Бюджет от', { exact: true }).fill('10000000');
    await sheet.getByLabel('Бюджет до', { exact: true }).fill('1000000');
    await sheet.getByRole('button', { name: 'Применить фильтры' }).click();
    await sheet.getByRole('alert').waitFor();
    assert.equal(await notice.textContent(), '', 'invalid answers stay inline');
    await sheet.getByLabel('Бюджет до', { exact: true }).fill('100000000');
    await sheet.getByRole('button', { name: 'Применить фильтры' }).click();
    await text('Фильтры применены');
    await sheet.waitFor({ state: 'hidden' });
    await p.waitForFunction(() => document.activeElement?.classList.contains('radar-filter-trigger'));

    // Occupy the visual slot with an unrelated target and ensure the polite
    // confirmation is retained without covering the newly present control.
    await pill.evaluate(node => {
      const area = node.getBoundingClientRect();
      const blocking = document.createElement('button');
      blocking.type = 'button';
      blocking.id = 'fixture-blocker';
      Object.assign(blocking.style, { position:'fixed', zIndex:'10', left:area.left+'px', top:area.top+'px',
        width:area.width+'px', height:area.height+'px' });
      document.body.append(blocking);
      window.dispatchEvent(new Event('resize'));
    });
    await p.waitForFunction(() => {
      const el = document.querySelector('.app-notice-pill');
      return el && !el.hasAttribute('data-clear') && getComputedStyle(el).visibility === 'hidden';
    });
    await p.locator('#fixture-blocker').evaluate(node => node.remove());
    await filter().click();
    await sheet.getByRole('button', { name: 'Сбросить фильтры' }).click();
    await text('Фильтры сброшены');
    await sheet.waitFor({ state: 'hidden' });

    const mapLocation = new URL(base);
    mapLocation.search = '?section=map&city=saratov';
    await p.goto(mapLocation.href);
    await p.getByRole('button', { name:'На весь экран' }).click();
    // Simulate the common event in this temporary test to isolate fullscreen
    // suppression from the details of opening its filters.
    await p.evaluate(() => window.dispatchEvent(new CustomEvent('geoestate:action-notice', { detail:'filtersApplied' })));
    await text('Фильтры применены');
    assert.equal(await pill.evaluate(visible), false, 'no visibility on fullscreen map');
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
    console.log(`PASS ${engine}: polite add/apply/reset, no duplicate remove, inline error, safe focus, keyboard, dialog, collision and fullscreen`);
  } finally { await b.close(); }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
