/* Local fixture test for the market reader. No live network, mutations or model calls. */
const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const path = require('node:path');
const fs = require('node:fs');
const origin = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1','localhost','[::1]'].includes(origin.hostname)) throw Error('Use a local build');
const engine = process.env.BROWSER_ENGINE || 'chromium';
const archived = process.env.MARKET_READER_SCENARIO !== 'live';
const scenarios = [[320,568],[402,874],[1512,982]];
const prices = {moscow:470000,spb:275000,saratov:106000,engels:99000};
const legacy = ['moscow','spb','saratov'];
const analyticsUrl = (city, period = 30) => new URL(`?section=analytics&city=${city}&period=${period}`,origin).href;
const date = (d,n=0) => new Date(Date.parse(d+'T00:00:00Z')+n*86400000).toISOString().slice(0,10);
function market(city, period, scope){
  const end = city === 'engels' ? '2026-12-11' : '2026-12-16';
  const start = date(end,1-period);
  return {start,end,period,...(scope ? {observation_scope:scope} : {}), cities:(city === 'engels' ? ['engels'] : legacy).map(id => ({
    city:id,available:true,unique_offers:64,price_observations:165,paired_count:5,decreased_count:2,median_ppm2:prices[id]-.25,
    decrease_pct:40,median_decrease_pct:1,last_day:end,series:[
      { day:date(end,-5),count:17,median_ppm2:prices[id],covered:true },
      { day:date(end,-4),count:20,median_ppm2:Math.round(prices[id]*1.02),covered:true },
      { day:date(end,-3),count:2,median_ppm2:999999,covered:true },
      { day:date(end,-2),count:0,median_ppm2:null,covered:false },
      { day:date(end,-1),count:28,median_ppm2:Math.round(prices[id]*1.055),covered:true },
      { day:end,count:30,median_ppm2:Math.round(prices[id]*1.10),covered:true },
    ],
  })), selected:null };
}
function track(p,calls,errors) {
  p.on('pageerror', e => errors.push(e.message));
  return p.route('**/*', async route=>{
    const req=route.request(), url = new URL(req.url()), city=url.searchParams.get('city'), period=Number(url.searchParams.get('period'));
    if (url.origin !== origin.origin || req.method() !== 'GET') { errors.push('Unexpected request: '+url.pathname); return route.abort(); }
    if(url.pathname==='/health')return route.fulfill({ json:{status:'healthy',model_loaded:true} });
    if(url.pathname.endsWith('/model-info'))return route.fulfill({ json:city === 'engels'
      ? {city:'engels',market_supported:true,live_market_supported:!archived,archival_market_supported:archived,forecast_supported:false}
      : {cities:{moscow:{trained_city:'moscow'},spb:{trained_city:'spb'},saratov:{trained_city:'saratov'}}} });
    if(url.pathname.endsWith('/market-analytics')){
      const scope=url.searchParams.get('observation_scope');
      calls.push({type:'analytics',city,period,scope});
      if(city==='engels'&&scope!=='live')return route.fulfill({status:503,body:'No server archive in fixture'});
      return route.fulfill({json:market(city,period,scope)});
    }
    if(url.pathname.endsWith('/research-evidence')){
      calls.push({type:'evidence'});
      return route.fulfill({json:{cities:[{city:'saratov',available:true,n_samples:782,
        validation:'5 splits H3 Res 6',period_start:'2026-11-17',period_end:'2026-11-26',
        methods:[{key:'CatBoost_Spatial_H3_OSM',mae:365000,rmse:490000,mape:15.48,r2:.89}]}]}});
    }
    if(url.pathname.endsWith('/engels-market-archive.json') && !archived) return route.fulfill({status:404,body:'No bundled archive'});
    if(url.pathname.startsWith('/api/')){errors.push('Unexpected API route '+url.pathname);return route.abort();}
    return route.continue();
  });
}

async function view(page,width){
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
  assert.equal(await page.getByRole('heading',{level:1}).count(),1);
  assert.equal(await page.locator('svg:visible').evaluateAll(svg=>svg.some(el=>!Number.isFinite(el.getBoundingClientRect().width))),false);
}
async function shot(page,name){
  if(!process.env.EVIDENCE_OUT)return;
  fs.mkdirSync(process.env.EVIDENCE_OUT,{recursive:true});
  await page.screenshot({path:path.join(process.env.EVIDENCE_OUT,[engine,name].join('-')+'.png'),animations:'disabled'});
}
const plotCities = plot => plot.locator('circle[data-city]').evaluateAll(points=>[...new Set(points.map(p=>p.dataset.city))]);
const styles = value => String(value).replace(/[\s\u00a0\u202f]/gu,'');

async function validate(page,width,height,theme){
  const requests=[], errors=[]; await track(page,requests,errors);
  await page.goto(analyticsUrl('saratov'),{waitUntil:'domcontentloaded'});
  const main=page.getByTestId('market-analytics'), hero=main.locator('.market-primary'), mainPlot=hero.getByTestId('market-trend-chart');
  await mainPlot.waitFor();
  assert.deepEqual(await plotCities(mainPlot),['saratov']);
  assert.match(styles(await hero.getByTestId('market-primary-price').innerText()),/116600₽\/м²/u);
  assert.match(await hero.getByTestId('market-primary-change').innerText(),/\+10\s*%/u);
  const primaryBox=await mainPlot.boundingBox();
  assert(primaryBox && primaryBox.y < height && primaryBox.width > 145);
  const sliders=hero.getByRole('group',{name:'Выбрать день на графике цены'});
  const day=hero.getByTestId('trend-day-summary');
  await sliders.press('End');
  assert.match(await day.textContent(),/N = 30/u);
  await sliders.press('ArrowLeft'); await sliders.press('ArrowLeft');
  assert.match(await day.textContent(),/Нет наблюдений цены/u);
  await sliders.press('ArrowLeft');
  assert.match(await day.textContent(),/N = 2 · нет медианы/u);
  assert.equal(await mainPlot.locator('circle[data-day="2026-12-13"]').count(),0);
  assert.equal(await mainPlot.getByTestId('trend-segment').count(),2);
  assert.equal(requests.filter(q=>q.type==='analytics').length,1);
  await page.evaluate(()=>scrollTo(0,0)); await view(page,width);
  await shot(page,`${width}x${height}-${theme}-analytics`);

  await main.getByText('Сравнить города',{exact:true}).click();
  for(const name of ['Москва','Санкт-Петербург','Энгельс'])await main.getByRole('checkbox',{name,exact:true}).check();
  const comparison=main.getByTestId('market-comparison-results');
  const shared=comparison.getByRole('region',{name:'Города за один период'});
  const separate=comparison.getByRole('region',{name:archived ? 'Энгельс · архив цен' : 'Энгельс · наблюдения рынка'});
  const sharedChart=shared.getByTestId('market-trend-chart'), separateChart=separate.getByTestId('market-trend-chart');
  await sharedChart.waitFor(); await separateChart.waitFor();
  assert.deepEqual(await plotCities(sharedChart),legacy);
  assert.deepEqual(await plotCities(separateChart),['engels']);
  assert.match(await shared.innerText(),/16\s+дек/u);
  assert.match(await separate.innerText(),archived ? /26\s+нояб/u : /11\s+дек/u);
  assert.equal(requests.filter(q=>q.type==='analytics').length,archived ? 1 : 2);
  assert(await sharedChart.locator('path[stroke-dasharray="6 3"]').count() >= 1);
  assert.match(await comparison.textContent(),/отдельное окно наблюдений/u);
  assert.equal(await page.locator('[aria-describedby]:visible').evaluateAll(elements=> {
    const ids=elements.filter(el=>el.classList.contains('price-trend-canvas')).map(el=>el.getAttribute('aria-describedby'));
    return ids.length === new Set(ids).size;
  }),true);
  await shared.scrollIntoViewIfNeeded(); await view(page,width);
  await shot(page,`${width}x${height}-${theme}-comparison`);

  await page.goto(analyticsUrl('engels',7),{waitUntil:'domcontentloaded'});
  const engelsHero=main.locator('.market-primary');
  await engelsHero.getByTestId('market-trend-chart').waitFor();
  assert.deepEqual(await plotCities(engelsHero.getByTestId('market-trend-chart')),['engels']);
  if(archived){
    assert.equal(await engelsHero.getByTestId('market-primary-change').count(),0);
    assert(await engelsHero.getByText(/Медиана есть только за один день/u).isVisible());
    assert.match(await engelsHero.textContent(),/1\/7 дней с медианой/u);
  }
  await main.getByText('Сравнить города',{exact:true}).click();
  await main.getByRole('checkbox',{name:'Москва',exact:true}).check();
  await main.getByRole('checkbox',{name:'Санкт-Петербург',exact:true}).check();
  await main.getByRole('region',{name:'Города за один период'}).getByTestId('market-trend-chart').waitFor();
  assert.equal(requests.filter(q=>q.type==='analytics'&&q.period===7&&q.city==='moscow').length,1);
  const marker=requests.length;
  await page.getByRole('button',{name:'Меню приложения',exact:true}).click();
  await page.getByRole('dialog',{name:'Меню приложения'}).getByRole('button',{name:'О сервисе',exact:true}).click();
  await page.getByRole('heading',{name:'О сервисе · Энгельс'}).waitFor();
  assert.equal(requests.length,marker);
  assert(await page.getByText(/Прогнозы других городов не используем/u).isVisible());
  await page.evaluate(()=>scrollTo(0,0)); await view(page,width);
  await shot(page,`${width}x${height}-${theme}-about`);
  await page.getByText('Для защиты диплома',{exact:true}).press('Enter');
  await page.getByText('Для этого города подтверждённых метрик нет.',{exact:true}).waitFor();
  await page.getByRole('combobox',{name:'Город для метрик'}).selectOption('saratov');
  await page.getByRole('cell').filter({hasText:'15,48'}).waitFor();
  assert.deepEqual(errors,[]);
  console.log(`PASS ${engine} ${width}×${height} ${theme} ${archived?'archive':'live'}: one-city first fold, gaps and dates, lazy four-city comparisons, unified About, scoped metrics`);
}

(async()=>{
  const b=await pw[engine].launch(engine==='chromium'&&process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {});
  try{
    for(const [width,height] of scenarios){
      const theme=width===402?'dark':'light';
      const page=await b.newPage({viewport:{width,height},isMobile:width<700,hasTouch:width<700,colorScheme:theme,reducedMotion:'reduce'});
      page.setDefaultTimeout(7500);
      try{await validate(page,width,height,theme);}finally{await page.context().close();}
    }
  }finally{await b.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
