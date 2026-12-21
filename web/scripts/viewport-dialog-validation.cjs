/* Local-only geometry regression. VisualViewport is simulated; this is not a hardware keyboard test. */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const engine = process.env.BROWSER_ENGINE || 'chromium';
const sizes = [[320,568], [375,667], [402,874], [667,375], [874,402], [768,1024], [1512,982]];

async function check(page, selector, name) {
  const result = await page.evaluate(async selector => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    const vv = visualViewport, problems = [];
    if (document.documentElement.scrollWidth > document.documentElement.clientWidth + 1) problems.push('horizontal overflow');
    const targets = document.querySelectorAll(selector);
    for (const target of targets) {
      const {x,y,width,height,bottom,right} = target.getBoundingClientRect();
      const label = target.getAttribute('aria-label') || target.textContent.trim().slice(0,40);
      if (width < 43.9 || height < 43.9) problems.push([label,'touch size',width,height]);
      if (x < -.5 || right > vv.width + .5 || y < vv.offsetTop - .5 || bottom > vv.height + vv.offsetTop + .5) {
        problems.push([label,'outside visual viewport',x,y,right,bottom]);
      }
      if (!target.contains(document.elementFromPoint(x + width/2, y + height/2))) problems.push([label,'covered']);
    }
    return { count:targets.length, problems };
  },selector);
  assert(result.count > 0, name + ': no controls matched');
  assert.deepEqual(result.problems, [], name);
  if (process.env.SCREENSHOT_DIR) await page.screenshot({path:process.env.SCREENSHOT_DIR+'/'+engine+'-'+name+'.png', animations:'disabled'});
}

async function main() {
  const browser = await playwright[engine].launch(engine==='chromium' && process.env.CHROME_EXECUTABLE
    ? { executablePath:process.env.CHROME_EXECUTABLE } : {});
  try {
    const page = await browser.newPage({ viewport:{width:320,height:568}, hasTouch:true,
      isMobile:engine!=='firefox', colorScheme:engine==='webkit'?'dark':'light', reducedMotion:'reduce' });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (route.request().method() !== 'GET' || url.origin !== base.origin) return route.abort();
      if (url.pathname === '/health') return route.fulfill({ json:{status:'healthy',model_loaded:true} });
      if (url.pathname.endsWith('/model-info')) return route.fulfill({ json:{cities:{spb:{trained_city:'spb'}}} });
      if (url.pathname.endsWith('/offer-radar')) return route.fulfill({json:{items:[],total_found:0,active_count:0}});
      if (url.pathname.startsWith('/locations/')) return route.fulfill({json:[]});
      if (url.pathname.startsWith('/api/')) return route.fulfill({status:503,json:{}});
      return route.continue();
    });
    await page.addInitScript(() => {
      let keyboard = false;
      Object.defineProperty(visualViewport, 'height', { get:() => keyboard ? Math.round(innerHeight * .46) : innerHeight });
      window.setKeyboard = open => {
        keyboard = open;
        visualViewport.dispatchEvent(new Event('resize'));
      };
    });
    await page.goto(new URL('?section=assessment&city=spb', base).href);
    await page.getByRole('button',{name:'На карте',exact:true}).click();
    await page.locator('.point-picker[open] .leaflet-control-zoom').waitFor();
    for (const [width,height] of sizes) {
      await page.setViewportSize({width,height});
      await check(page, '.point-picker button,.point-picker .leaflet-control-zoom a', 'point-'+width);
    }
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:320,height:568});
    await page.goto(new URL('?section=radar&city=spb', base).href);
    for (const [width,height] of sizes.filter(([w]) => w < 768)) {
      await page.setViewportSize({width,height});
      await page.locator('.radar-filter-trigger').click();
      const field = page.getByRole('spinbutton',{name:'Площадь от'});
      await field.focus();
      await page.evaluate(() => window.setKeyboard(true));
      await check(page, '.radar-filter-sheet input:focus,.radar-sheet-footer button,.radar-sheet-header button', 'keyboard-'+width);
      assert(await field.evaluate(node => document.activeElement===node), 'field lost focus');
      await page.evaluate(() => window.setKeyboard(false));
      await page.keyboard.press('Escape');
      await page.locator('.radar-filter-sheet[open]').waitFor({state:'hidden'});
    }
    assert.deepEqual(errors,[]);
    console.log('PASS '+engine+': point-picker orientation and keyboard resize, 11 states');
  } finally { await browser.close(); }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
