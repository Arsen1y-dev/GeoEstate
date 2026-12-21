/*
 * Isolated copy/provenance regression; no real backend or external request.
 * PLAYWRIGHT_MODULE=/path/to/playwright [BROWSER_ENGINE=webkit] node scripts/editorial-ux5-validation.cjs
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const metrics = { moscow:14.73, spb:14.77, saratov:15.48 };
const sample = { available:true, unique_offers:8, price_observations:12, paired_count:4, decreased_count:1,
  median_ppm2:500_000, decrease_pct:25, median_decrease_pct:2, last_day:'2026-12-09', series:[
    { day:'2026-12-06', median_ppm2:490_000, count:5 }, { day:'2026-12-07', median_ppm2:null, count:2 },
    { day:'2026-12-08', median_ppm2:493_000, count:6 }, { day:'2026-12-09', median_ppm2:500_000,count:7 },
  ] };

(async () => {
  const name = process.env.BROWSER_ENGINE || 'chromium';
  const browser = await playwright[name].launch({ headless:true,
    ...(process.env.CHROME_EXECUTABLE ? { executablePath:process.env.CHROME_EXECUTABLE } : {}) });
  try {
    const page = await browser.newPage({ viewport:{width:390,height:844},reducedMotion:'reduce',hasTouch:true });
    await page.addInitScript(() => {
      const NormalObserver = window.ResizeObserver, held = new Map();
      let released = false;
      window.ResizeObserver = class extends NormalObserver {
        constructor(callback) {
          super((entries, observer) => {
            if (released) callback(entries,observer);
            else held.set(observer,() => callback(entries,observer));
          });
        }
      };
      window.releaseChartObservers = () => {
        released = true;
        for (const invoke of held.values()) invoke();
        held.clear();
      };
    });
    const requested = [], errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', route => {
      const req=route.request(), url=new URL(req.url());
      if (url.origin!==base.origin || req.method()!=='GET') return route.abort();
      if (url.pathname.endsWith('/research-evidence')) {
        requested.push('evidence');
        return route.fulfill({ json:{ cities:Object.entries(metrics).map(([city,mape])=>({ city, available:true, n_samples:2500,
          validation:'5 splits H3 Res 6', methods:[{ key:'CatBoost_Spatial_H3_OSM', mae:200000, rmse:500000, mape, r2:.78 }] })) } });
      }
      if (url.pathname.endsWith('/market-analytics')) {
        requested.push('analytics');
        return route.fulfill({ json:{ start:'2026-11-10', end:'2026-12-09', period:30,
          cities:Object.keys(metrics).map(city=>({ ...sample, city })), selected:null } });
      }
      if (url.pathname.startsWith('/api/') || url.pathname==='/health') return route.fulfill({ status:503, json:{ detail:'Fixture unavailable' } });
      return route.continue();
    });
    const nav = page.getByRole('navigation', { name:'Основная навигация' });
    await page.goto(base.href);
    await page.getByText('Нужны адрес и площадь',{exact:true}).waitFor();
    assert.equal(await page.getByRole('heading',{level:1}).count(),1);
    assert.equal(await page.locator('.price-value').count(),0);
    assert.equal(await page.getByText('Оценка стоимости',{exact:true}).count(),0);
    await page.getByRole('button',{name:'Меню приложения',exact:true}).click();
    await page.getByRole('dialog',{name:'Меню приложения'}).getByRole('button',{name:'О сервисе',exact:true}).click();
    for(const text of ['Что означает прогноз','Откуда данные','Чего прогноз не обещает']) await page.getByRole('heading',{name:text}).waitFor();
    assert(!await page.getByRole('button',{name:'Обновить данные отчёта'}).isVisible());
    assert.deepEqual(requested,[]);
    const disclosure=page.getByText('Для защиты диплома',{exact:true});
    await disclosure.focus(); await page.keyboard.press('Enter');
    const select=page.getByRole('combobox',{name:'Город для метрик'});
    for(const [city,mape] of Object.entries(metrics)){
      await select.selectOption(city); await page.getByRole('cell').filter({hasText:String(mape).replace('.',',')}).waitFor();
    }
    await page.getByRole('button',{name:'Обновить данные отчёта'}).waitFor();
    assert.deepEqual(requested.slice().sort(),['analytics','evidence']);
    await disclosure.click(); await disclosure.click();
    await page.getByRole('cell').filter({hasText:'15,48'}).waitFor();
    assert.equal(requested.length,2);
    await nav.getByRole('button',{name:'Аналитика',exact:true}).click();
    const plot=page.getByTestId('market-trend-chart');await plot.waitFor();
    assert((await plot.boundingBox()).y<844);
    const summary=page.getByTestId('trend-day-summary');
    const chartInput=page.getByRole('group',{name:'Выбрать день на графике цены'});
    const apiBeforeTouch=requested.length;
    async function tapDay(offset) {
      // The fixture renders Dec 6–9, leaving Dec 7 unplotted (N=2).
      // Tap the date column just below the SVG dots to exercise conversion.
      const point=await plot.evaluate((svg,index) => {
        const cursor=svg.createSVGPoint(), current=svg.viewBox.baseVal;
        cursor.x=8+(current.width-16)*index/3; cursor.y=current.height-4;
        const screen=cursor.matrixTransform(svg.getScreenCTM());
        return {x:screen.x,y:screen.y};
      },offset);
      await page.touchscreen.tap(point.x,point.y);
    }
    await chartInput.focus();await page.keyboard.press('Home');
    await tapDay(3);assert.match(await summary.textContent(),/N = 7/);
    await page.setViewportSize({width:320,height:844});
    await tapDay(2);assert.match(await summary.textContent(),/N = 6/);
    await page.evaluate(()=>window.releaseChartObservers());
    await tapDay(1);assert.match(await summary.textContent(),/N = 2 · нет медианы/);
    assert.equal(requested.length,apiBeforeTouch);
    assert.match(await page.locator('.market-period-row').innerText(),/2026.*дней с медианой/s);
    assert.deepEqual(await plot.locator('circle[data-city]').evaluateAll(points=>[...new Set(points.map(p=>p.dataset.city))]),['moscow']);
    const method=page.getByText('Как считаем',{exact:true});
    assert(!await page.getByText(/Это цены объявлений, не сделок и не весь рынок/).isVisible());
    await method.click();await page.getByText(/Это цены объявлений, не сделок и не весь рынок/).waitFor();
    assert(await page.getByText('Дневные значения и объём',{exact:true}).isVisible());
    assert.deepEqual(errors,[]);
    console.log(`PASS ${name}: empty valuation, plain About with opt-in technical requests and unmodified city evidence, plot, collapsed analytics method and touch before ResizeObserver/after resize`);
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
