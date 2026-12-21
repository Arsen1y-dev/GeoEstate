/* Browser acceptance on the real built static index, not mocked locations.
 * API is stubbed so no live requests/data changes are needed.
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const cases = [
  ['moscow', 'Малая Филёвская улица, 10к2', ['Тверская улица, 1', 'Дубна']],
  ['spb', 'Октябрьская набережная, 126к2', ['Мурино', 'Кудрово']],
  ['saratov', 'улица имени В.И. Гришаева, 10', ['Балаково', 'Тепличный']],
];
const engine = process.env.BROWSER_ENGINE || 'chromium';
(async () => {
  const b = await playwright[engine].launch({headless:true,
    ...(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {}),
    ...(engine === 'chromium' ? {args:['--no-proxy-server']} : {})});
  try {
    for (const [width,height] of [[390,844],[1440,940]]) {
      for (const section of ['assessment','map']) {
        for (const [city,valid,foreign] of cases) {
          const page = await b.newPage({viewport:{width,height}});
          const errors=[];
          page.on('pageerror', e=>errors.push(e.message));
          await page.route('**/*', route => {
            const req=route.request(), url=new URL(req.url());
            if(url.origin !== base.origin || req.method() !== 'GET') return route.abort();
            if(url.pathname === '/health') return route.fulfill({json:{status:'healthy',model_loaded:true,explainer_loaded:true}});
            if(url.pathname.endsWith('/market-map/layers')) return route.fulfill({json:{type:'FeatureCollection',city,resolution:8,features:[],listings_count:0}});
            if(url.pathname.startsWith('/api/')) return route.fulfill({status:503,json:{}});
            return route.continue();
          });
          try {
            const index = page.waitForResponse(r=>new URL(r.url()).pathname === `/locations/${city}.json` && r.status()===200);
            await page.goto(new URL(`?section=${section}&city=${city}`,base).href);
            const field = page.locator(section==='assessment'?'#calc-location':'#market-location');
            await field.waitFor({state:'visible'});
            await index;
            // A positive exact/near-boundary result proves real index has been loaded.
            await field.fill(valid);
            const options=page.locator('[role="listbox"]:visible [role="option"]');
            await options.filter({hasText:valid}).first().waitFor();
            assert.ok((await options.allTextContents()).some(t=>t.includes(valid)));
            for(const query of foreign){
              await field.fill(query);
              await options.first().waitFor({state:'hidden'});
              assert.equal(await options.count(),0,`${section}/${city}/${query}`);
              await page.locator(`#${section==='assessment'?'calc':'market'}-location-help`).filter({hasText:/Точного адреса нет|Совпадений нет/}).waitFor();
            }
            if(section==='assessment') {
              await field.fill('');
              assert.ok(!(await options.allTextContents()).some(t=>/Мурино|Кудрово|Тепличный/.test(t)));
            }
            assert.deepEqual(errors,[]);
            console.log(`PASS ${engine} ${width} ${section} ${city}: positive address, two negative queries, no JS error`);
          } finally { await page.close(); }
        }
      }
    }
  } finally { await b.close(); }
})().catch(err=>{console.error(err);process.exit(1)});
