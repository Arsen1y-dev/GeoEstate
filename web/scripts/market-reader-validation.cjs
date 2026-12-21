/* Local fixture test for the market reader. No live network, mutations or model calls. */
const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const path = require('node:path');
const fs = require('node:fs');
const origin = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1','localhost','[::1]'].includes(origin.hostname)) throw Error('Use a local build');
const engine = process.env.BROWSER_ENGINE || 'chromium';
const archived = process.env.MARKET_READER_SCENARIO !== 'live';
const scenarios = [[320,568],[390,844],[1440,900]];
const prices = {moscow:470000,spb:275000,saratov:106000,engels:99000};
const legacy = ['moscow','spb','saratov'];
const bundledArchive = JSON.parse(fs.readFileSync(path.join(__dirname,'../public/engels-market-archive.json'),'utf8')).periods;
const shortDate = value => new Intl.DateTimeFormat('ru-RU',{timeZone:'UTC',day:'numeric',month:'short'}).format(new Date(value+'T00:00:00Z'));
const normal = value => value.replace(/\s+/gu,' ').trim();
const analyticsUrl = (city, period = 30) => new URL(`?section=analytics&city=${city}&period=${period}`,origin).href;
const date = (d,n=0) => new Date(Date.parse(d+'T00:00:00Z')+n*86400000).toISOString().slice(0,10);
function market(city, period, scope){
  const end = city === 'engels' ? '2026-12-11' : '2026-12-16';
  const start = date(end,1-period);
  return {start,end,period,...(scope ? {observation_scope:scope} : {}), cities:(city === 'engels' ? ['engels'] : legacy).map(id => ({
    city:id,available:true,unique_offers:64,price_observations:165,paired_count:5,decreased_count:2,median_ppm2:prices[id]-.25,
    decrease_pct:40,median_decrease_pct:1,complete_paired_median_pct:4.2,complete_paired_count:4,last_day:end,series:[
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
      const response=market(city,period,scope);
      if(city==='saratov'&&period===14){
        const row=response.cities.find(c=>c.city===city);
        Object.assign(row,{available:false,unique_offers:0,price_observations:0,median_ppm2:null,complete_paired_median_pct:null,complete_paired_count:null,series:[]});
      }
      return route.fulfill({json:response});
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
  assert.match(await hero.getByTestId('market-primary-change').innerText(),/\+4,2\s*%/u);
  assert.match(await hero.getByTestId('market-primary-change').innerText(),/Как менялись цены тех же квартир/u);
  assert.match(await hero.getByTestId('market-composition-change').innerText(),/\+10\s*%/u);
  const primaryBox=await mainPlot.boundingBox();
  assert(primaryBox && primaryBox.y < height-90 && primaryBox.width > 145, JSON.stringify(primaryBox));
  const ratios=await hero.evaluate(el=>{
    const luminance=s=>s.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
    const b=luminance(getComputedStyle(el).backgroundColor);
    return [...el.querySelectorAll('.market-primary-head h2,.market-primary-label,.market-primary-value,.market-price-changes dt,.market-price-changes dd,.market-note')].map(e=>{
      const f=luminance(getComputedStyle(e).color);
      return (Math.max(f,b)+.05)/(Math.min(f,b)+.05);
    });
  });
  assert(ratios.every(value=>value>=4.5),JSON.stringify(ratios));
  const filter=hero.getByRole('combobox',{name:'Период наблюдения'});
  assert(await filter.evaluate(e=>e.getBoundingClientRect().height>=43.9),'Period tap target');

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
  assert(normal(await separate.innerText()).includes(normal(shortDate(archived ? bundledArchive[30].end : '2026-12-11'))));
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
    const expectedDays = bundledArchive[7].cities[0].series.filter(row=>row.count>=10 && row.median_ppm2!=null).length;
    if (expectedDays===1) assert(await engelsHero.getByText(/Медиана есть только за один день/u).isVisible());
    assert((await engelsHero.textContent()).includes(`${expectedDays}/7 дней с медианой`));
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
  // An empty period must be an explicit empty state, not a fake zero or a stale chart.
  await page.goto(analyticsUrl('saratov',14),{waitUntil:'domcontentloaded'});
  await hero.getByText('Нет подтверждённой выборки для выбранного периода.').waitFor();
  assert.equal(await mainPlot.count(),0);
  assert.equal(await hero.getByTestId('market-primary-price').count(),0);
  assert.equal(await hero.getByRole('button',{name:'CSV',exact:true}).count(),0);
  await filter.selectOption('30');
  await mainPlot.waitFor();
  assert.equal(await filter.inputValue(),'30');
  assert.deepEqual(errors,[]);
  console.log(`PASS ${engine} ${width}×${height} ${theme} ${archived?'archive':'live'}: one-city first fold, gaps and dates, lazy four-city comparisons, unified About, scoped metrics`);
}

(async()=>{
  const b=await pw[engine].launch(engine==='chromium'&&process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {});
  try{
    for(const [width,height] of scenarios) for (const theme of ['light','dark']) {
      const page=await b.newPage({viewport:{width,height},isMobile:width<700,hasTouch:width<700,colorScheme:theme,reducedMotion:'reduce'});
      page.setDefaultTimeout(7500);
      try{await validate(page,width,height,theme);}finally{await page.context().close();}
    }
  }finally{await b.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
