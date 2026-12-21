/*
 * Independent, read-only first-fold audit, for local production builds.
 * Usage: GEOESTATE_HTTP=http://127.0.0.1:4173/ AUDIT_OUT=/tmp/geo-before \
 *        node scripts/responsive-viewport-audit.cjs
 * Repeat on the same snapshots and viewport list to compare revisions.
 * Requires Playwright (PLAYWRIGHT_MODULE) plus Chromium, WebKit or Firefox.
 * An optional AUDIT_SNAPSHOTS dir replays unmodified captured GET bodies
 * keyed by SHA-256(path+query, or absolute URL for OSM). No API writes.
 * Each snapshot consists of <hash>.json ({url,contentType}) and <hash>.dat
 * (body). Without snapshots, use a local server that also serves /api and
 * /health. Uncached basemap tiles are blocked, not replaced with sample data.
 * Use BROWSER_ENGINE=webkit or CHROME_EXECUTABLE for a specific browser.
 * SIZES=320x568,874x402 SECTIONS=map,analytics THEMES=dark FONT=20 for a subset;
 * SCREENSHOTS= disables PNGs. CITY defaults to saratov. Never check in outputs.
 * Geometric warnings need visual review: closed/scrolling controls, intentional
 * clipping or a larger parent label can affect rectangles and hit tests.
 * Set ASSERT_ISSUES=outside,obscured or MAP_MIN_SCREEN_PCT=50 to gate releases.
 */
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const env = process.env;
const url = new URL(env.GEOESTATE_HTTP || 'http://127.0.0.1:4173/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) throw Error('Local app required');
if (!env.AUDIT_OUT) throw Error('Set AUDIT_OUT outside the source checkout');
const output = path.resolve(env.AUDIT_OUT);
const engine = env.BROWSER_ENGINE || 'chromium';
const city = env.CITY || 'saratov';
const sections = (env.SECTIONS || 'assessment,map,radar,analytics,favorites,about').split(',');
const themes = (env.THEMES || 'light,dark').split(',');
const checks = ['small', 'mobileType', 'clipped', 'outside', 'obscured', 'overlaps'];
const required = (env.ASSERT_ISSUES || '').split(',').filter(Boolean);
const minScreen = Number(env.MAP_MIN_SCREEN_PCT || 0);
if (
  !['chromium', 'webkit', 'firefox'].includes(engine) ||
  !['moscow', 'spb', 'saratov', 'engels'].includes(city) ||
  sections.some((s) => !['assessment', 'map', 'radar', 'analytics', 'favorites', 'about'].includes(s)) ||
  themes.some((t) => !['light', 'dark'].includes(t)) ||
  required.some((k) => !checks.includes(k)) ||
  !Number.isFinite(minScreen) ||
  minScreen < 0 ||
  minScreen > 100
)
  throw Error('Invalid audit options');
const phone = [
  '320x568',
  '360x640',
  '360x800',
  '375x667',
  '375x812',
  '390x844',
  '393x852',
  '402x874',
  '412x915',
  '414x896',
  '428x926',
  '430x932',
  '440x956',
];
const tablet = ['768x1024', '810x1080', '820x1180', '834x1194', '1024x1366'];
const desktop = [
  '1280x720',
  '1366x768',
  '1440x900',
  '1512x982',
  '1680x1050',
  '1920x1080',
  '2560x1440',
  '3440x1440',
  '3840x2160',
];
const extra = ['340x714', '559x759', '681x918', '767x899', '979x680', '980x680', '1200x770'];
const rotate = (size) => size.split('x').reverse().join('x');
const standard = [...phone, ...phone.map(rotate), ...tablet, ...tablet.map(rotate), ...extra, ...desktop];
const sizes = env.SIZES ? env.SIZES.split(',') : standard;
const shots = new Set(
  (env.SCREENSHOTS ?? '320x568,375x667,402x874,874x402,768x1024,1512x982,3440x1440').split(','),
);
const errors = [],
  warnings = [],
  rows = [],
  missingTiles = new Set(),
  replayed = new Set();
const viewport = (value) => {
  if (!/^\d{3,4}x\d{3,4}$/.test(value)) throw Error('Bad viewport: ' + value);
  const [width, height] = value.split('x').map(Number);
  return { width, height };
};
// Preserve the input model on rotation: an iPad in landscape still has touch.
const touchSizes = new Set([
  ...phone,
  ...tablet,
  ...phone.map(rotate),
  ...tablet.map(rotate),
  ...extra.slice(0, 4),
]);
const mobile = (value) => {
  const { width, height } = viewport(value);
  return touchSizes.has(value) || (!standard.includes(value) && Math.min(width, height) < 768);
};
const modes = [...new Set(sizes.map(mobile))];
const traffic = new Map();
async function serve(route) {
  const request = route.request(),
    u = new URL(request.url());
  const tile = u.origin === 'https://tile.openstreetmap.org';
  if (request.method() !== 'GET' || (!tile && u.origin !== url.origin)) {
    errors.push('Rejected ' + request.method() + ' ' + u.pathname);
    return route.abort();
  }
  if (!tile && u.pathname !== '/health' && !u.pathname.startsWith('/api/')) return route.continue();
  const key = tile ? u.href : u.pathname + u.search;
  if (env.AUDIT_SNAPSHOTS) {
    const file = path.join(env.AUDIT_SNAPSHOTS, crypto.createHash('sha256').update(key).digest('hex'));
    if (fs.existsSync(file + '.json')) {
      if (!traffic.has(key)) {
        const meta = JSON.parse(fs.readFileSync(file + '.json', 'utf8'));
        if (meta.url !== key) throw Error('Unexpected snapshot key');
        traffic.set(key, { contentType: meta.contentType, body: fs.readFileSync(file + '.dat') });
        if (!tile) replayed.add(key);
      }
      return route.fulfill(traffic.get(key));
    }
    if (!tile) {
      errors.push('Missing API record: ' + key);
      return route.fulfill({ status: 503, body: 'Unavailable offline' });
    }
  }
  // Do not download large fresh sets of tiles for viewport sweeps.
  if (tile) {
    missingTiles.add(key);
    return route.abort('blockedbyclient');
  }
  return route.continue();
}

function inspect() {
  const doc = document.documentElement,
    w = doc.clientWidth,
    h = doc.clientHeight;
  const r = (n) => Math.round(n * 10) / 10;
  const box = (el) => {
    const b = el?.getBoundingClientRect();
    return b?.width && b.height ? [b.left, b.top, b.width, b.height].map(r) : null;
  };
  const rect = (selector) =>
    box([...document.querySelectorAll(selector)].find((el) => el.getClientRects().length));
  const visible = (el) => {
    if (
      !el.getClientRects().length ||
      getComputedStyle(el).visibility === 'hidden' ||
      el.closest('[hidden],[inert],.sr-only,.skip-link,.leaflet-control-attribution')
    )
      return false;
    // Ignore text alternatives deliberately exposed outside the visual layout.
    if (el.closest('[aria-hidden=true]') && el.tabIndex < 0) return false;
    // A closed <details> can still return client rects for its unpainted body.
    // Only the first summary (and its descendants) is an active control.
    for (let d = el.closest('details:not([open])'); d; d = d.parentElement?.closest('details:not([open])')) {
      if (!d.querySelector(':scope > summary')?.contains(el)) return false;
    }
    return true;
  };
  const label = (el) =>
    [
      el.tagName,
      el.id || el.classList[0],
      (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '')
        .trim()
        .replace(/\s+/gu, ' ')
        .slice(0, 42),
    ]
      .filter(Boolean)
      .join(':');
  const issues = { small: [], mobileType: [], clipped: [], outside: [], obscured: [], overlaps: [] };
  const controls = [],
    count = {};
  for (const el of document.querySelectorAll(
    'button,select,input:not([type=hidden]),textarea,summary,a[href],[role=button]',
  )) {
    if (!visible(el)) continue;
    const b = el.getBoundingClientRect();
    if (b.width < 2 || b.height < 2) continue;
    const name = label(el),
      dims = name + ' ' + r(b.width) + '×' + r(b.height);
    const linkInText =
      el.matches('a') && !el.matches('[role=button],.leaflet-control-zoom-in,.leaflet-control-zoom-out');
    if (!linkInText && (b.width < 43.95 || b.height < 43.95)) issues.small.push(dims);
    if (
      matchMedia('(pointer:coarse)').matches &&
      el.matches('input:not([type=checkbox],[type=radio],[type=range]),select,textarea') &&
      parseFloat(getComputedStyle(el).fontSize) < 15.95
    )
      issues.mobileType.push(name + ' ' + getComputedStyle(el).fontSize);
    if (!el.matches('input,textarea,select') && el.scrollWidth > el.clientWidth + 2 && el.clientWidth)
      issues.clipped.push(name + ' +' + (el.scrollWidth - el.clientWidth));
    if (
      (b.left < -0.51 || b.right > w + 0.51) &&
      !el.closest('.table-scroll,.favorite-comparison-scroll,[data-horizontal-scroll]')
    )
      issues.outside.push(dims);
    const x = (b.left + b.right) / 2,
      y = (b.top + b.bottom) / 2;
    if (x >= 0 && x < w && y >= 0 && y < h && !el.matches(':disabled,[aria-disabled="true"]')) {
      const top = document.elementFromPoint(x, y);
      if (top && !el.contains(top) && !top.contains(el) && !el.labels?.[0]?.contains(top))
        issues.obscured.push(name + ' under ' + label(top));
      if (!linkInText) {
        for (const [prev, a] of controls)
          if (
            !el.contains(prev) &&
            !prev.contains(el) &&
            Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1 &&
            Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1
          )
            issues.overlaps.push(name + ' / ' + label(prev));
        controls.push([el, b]);
      }
    }
  }
  for (const [key, items] of Object.entries(issues)) {
    count[key] = items.length;
    issues[key] = [...new Set(items)].slice(0, 8);
  }
  const map = document.querySelector('[data-testid=market-map]'),
    bounds = map?.getBoundingClientRect();
  let exposure = null;
  if (bounds?.width && bounds.height) {
    // Regular point sampling measures *usable* area, excluding controls, legends,
    // sheets and sticky overlays. First fold and fraction of the canvas differ.
    let open = 0,
      canvas = 0,
      all = 0;
    for (let i = 0; i < 47; i++)
      for (let j = 0; j < 57; j++) {
        const x = (w * (i + 0.5)) / 47,
          y = (h * (j + 0.5)) / 57;
        ++all;
        if (x < bounds.left || x >= bounds.right || y < bounds.top || y >= bounds.bottom) continue;
        ++canvas;
        const target = document.elementFromPoint(x, y);
        if (target && map.contains(target) && !target.closest('.leaflet-control')) ++open;
      }
    const pct = (a, b) => (b ? r((a / b) * 100) : 0);
    exposure = {
      screenPct: pct(open, all),
      mapPct: pct(open, canvas),
      visibleMapPct: pct(canvas, all),
      map: box(map),
      panel: rect('.market-nav'),
      status: rect('.market-bottom'),
      zoom: rect('.leaflet-control-zoom'),
      tiles: [...map.querySelectorAll('.leaflet-tile')].filter((e) => e.naturalWidth > 0).length,
      heading: document.querySelector('#market-title')?.textContent,
    };
  }
  const main = document.querySelector('main');
  const labelBounds = rect('.app-identity'),
    cityBounds = rect('#city-selector');
  const brandOverlap =
    labelBounds &&
    cityBounds &&
    Math.min(labelBounds[0] + labelBounds[2], cityBounds[0] + cityBounds[2]) -
      Math.max(labelBounds[0], cityBounds[0]) >
      1 &&
    Math.min(labelBounds[1] + labelBounds[3], cityBounds[1] + cityBounds[3]) -
      Math.max(labelBounds[1], cityBounds[1]) >
      1;
  if (brandOverlap) {
    issues.overlaps.push('Brand / city selector');
    count.overlaps++;
  }
  const focus = document.activeElement?.matches('input,textarea,select') ? box(document.activeElement) : null;
  return {
    vw: w,
    vh: h,
    dpr: devicePixelRatio,
    scrollWidth: doc.scrollWidth,
    scrollHeight: doc.scrollHeight,
    overflow: Math.max(0, doc.scrollWidth - w),
    theme: doc.classList.contains('dark') ? 'dark' : 'light',
    ready: !!main?.innerText.trim(),
    focus,
    toolbar: rect('.app-bar'),
    primary: rect('main h1'),
    exposure,
    heading: [...(main?.querySelectorAll('h1') || [])]
      .filter(visible)
      .map((el) => el.textContent)
      .join('|'),
    alerts: [...document.querySelectorAll('[role=alert]')].filter(visible).map((el) => el.innerText.slice(0, 100)),
    count,
    issues,
  };
}

async function run(browser, touch, theme) {
  const group = sizes.filter((s) => mobile(s) === touch);
  const page = await browser.newPage({
    viewport: viewport(group[0]),
    reducedMotion: 'reduce',
    hasTouch: touch,
    isMobile: touch && engine !== 'firefox',
    colorScheme: theme,
    deviceScaleFactor: 1,
  });
  page.setDefaultTimeout(15000);
  let current = '';
  page.on('pageerror', (e) => errors.push(current + ' pageerror: ' + e.message));
  page.on('console', (m) => {
    if (
      !['warning', 'error'].includes(m.type()) ||
      m.location().url?.startsWith('https://tile.openstreetmap.org/')
    )
      return;
    if (m.text().includes('ERR_BLOCKED_BY_CLIENT') || m.text().includes('blocked by client')) return;
    (m.type() === 'error' ? errors : warnings).push(current + ' ' + m.text().slice(0, 210));
  });
  page.on('requestfailed', (request) => {
    const location = new URL(request.url());
    const detail = request.failure()?.errorText || '';
    if (location.origin !== url.origin || /abort|cancel/i.test(detail)) return;
    errors.push(current + ' request failure ' + location.pathname + ' ' + detail);
  });
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push(current + ' HTTP ' + r.status() + ' ' + new URL(r.url()).pathname);
  });
  await page.route('**/*', (r) =>
    serve(r).catch((e) => {
      if (!page.isClosed()) errors.push(current + ' ' + e.message);
      return r.abort().catch(() => {});
    }),
  );
  try {
    for (const section of sections) {
      current = [engine, theme, city, section].join('/');
      const target = new URL(url);
      target.search = new URLSearchParams({ section, city });
      if (section === 'map' && env.GEOGRAPHY === 'districts') target.searchParams.set('geography', 'districts');
      await page.goto(target.href, { waitUntil: 'domcontentloaded' });
      await page.locator('main').waitFor();
      await page.waitForLoadState('networkidle');
      if (env.FONT) await page.addStyleTag({ content: 'html{font-size:' + Number(env.FONT) + 'px!important}' });
      await page.evaluate(() => document.fonts.ready);
      for (const size of group) {
        const vp = viewport(size);
        await page.setViewportSize(vp);
        await page.evaluate(
          () =>
            new Promise((res) =>
              requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(res))),
            ),
        );
        if (section === 'map') await page.waitForTimeout(125);
        const row = {
          section,
          city,
          engine,
          size,
          requestedTheme: theme,
          touch,
          ...(await page.evaluate(inspect)),
        };
        rows.push(row);
        if (!row.ready || row.overflow > 1 || row.theme !== theme || (section === 'map' && !row.exposure))
          errors.push(
            current +
              ' ' +
              size +
              ' unexpected state: ' +
              JSON.stringify([row.ready, row.overflow, row.theme, row.exposure?.map]),
          );
        if (row.exposure && row.exposure.screenPct < minScreen)
          errors.push(
            current + ' ' + size + ' accessible map ' + row.exposure.screenPct + '% < ' + minScreen + '%',
          );
        for (const key of required)
          if (row.count[key]) errors.push(current + ' ' + size + ' ' + key + ': ' + row.issues[key][0]);
        if (shots.has(size))
          await page.screenshot({
            path: path.join(output, [engine, city, theme, section, size].join('-') + '.png'),
            animations: 'disabled',
          });
        fs.appendFileSync(path.join(output, 'measurements.jsonl'), JSON.stringify(row) + '\n');
      }
      console.log(current, group.length, 'viewports');
    }
  } finally {
    await page.close();
  }
}

async function main() {
  fs.mkdirSync(output, { recursive: true });
  if (fs.existsSync(path.join(output, 'measurements.jsonl')))
    throw Error('Use a new AUDIT_OUT per run; existing evidence is preserved');
  const options = engine === 'chromium' && env.CHROME_EXECUTABLE ? { executablePath: env.CHROME_EXECUTABLE } : {};
  const browser = await pw[engine].launch(options);
  let summary;
  try {
    for (const theme of themes) for (const mode of modes) await run(browser, mode, theme);
  } finally {
    summary = {
      engine,
      version: browser.version(),
      city,
      sections,
      themes,
      sizes,
      required,
      minScreen,
      rootFontPx: env.FONT ? Number(env.FONT) : undefined,
      rows: rows.length,
      expected: sizes.length * sections.length * themes.length,
      missingTiles: missingTiles.size,
      apiReplays: [...replayed],
      errors: [...new Set(errors)],
      warnings: [...new Set(warnings)],
      issueRows: Object.fromEntries(checks.map((k) => [k, rows.filter((r) => r.count[k]).length])),
    };
    fs.writeFileSync(path.join(output, 'summary.json'), JSON.stringify(summary, null, 2));
    await browser.close();
  }
  console.log(
    JSON.stringify({
      ...summary,
      sizes: sizes.length,
      errors: summary.errors.slice(0, 4),
      warnings: summary.warnings.slice(0, 2),
    }),
  );
  if (errors.length || summary.rows !== summary.expected) process.exitCode = 1;
}
if (require.main === module)
  main().catch((err) => {
    console.error(err);
    process.exitCode = 1;
  });
module.exports = { inspect, serve, errors };
