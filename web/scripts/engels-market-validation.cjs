/* Local frontend regression; no live marketplace, dataset writes, or model calls. */
const assert=require('node:assert/strict'), playwright=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:39755/');
if (!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const engine=process.env.BROWSER_ENGINE||'chromium';
const cityStamp='2026-11-09T10:00:00+00:00', geocentre=[51.495,46.13];
const a='Энгельс, Тестовая улица, 9', b='Энгельс, Тестовая улица, 11', foreign='Саратов, Тестовая улица, 9';
const place=(label, point=geocentre)=>[label,...point,'address'];
const listing=(id,address,price,city='engels')=>({city, offer_id:String(id), source:'yandex', address, price, rooms:2, area_total:47,
  latitude:geocentre[0], longitude:geocentre[1], url:`https://realty.yandex.ru/offer/${id}/`,status:'observed',observed_at:cityStamp});
const first=listing(7001,a,5_300_000), second=listing(7002,b,5_700_000), neighbor=listing(8001,foreign,5_500_000,'saratov');
const cell='8811aa7a4bfffff';
const region={type:'Feature',geometry:{type:'Polygon',coordinates:[[[46.11,51.48],[46.15,51.48],[46.15,51.51],[46.11,51.51],[46.11,51.48]]]},
  properties:{h3_index:cell,centroid_lat:51.495,centroid_lon:46.13,listings_count:2,median_price_per_m2:116000,active_count:2,closed_count:0,
    unknown_count:0,infrastructure_available:false,observed_at:cityStamp,paired_count:0,change_pct:null}};
const series=(city)=>({city,available:true,unique_offers:8,latest_offer_count:7,price_observations:12,paired_count:2,decreased_count:1,
  median_ppm2:119000,decrease_pct:50,last_day:'2026-11-09',appeared:8,withdrawn:1,
  series:[{day:'2026-11-08',count:4,median_ppm2:121000},{day:'2026-11-09',count:8,median_ppm2:119000}]});
const analytics=(city,period)=>({start:'2026-11-08',end:'2026-11-09',period,cities:[series(city),series('moscow')],selected:{
  city,distribution_count:2,distribution:[{from:5000000,to:6000000,count:2}],zones:[]}});
async function fixture(page, capability, calls, configuration={}) {
  await page.route('**/*',route=>{
    const req=route.request(), url=new URL(req.url()), path=url.pathname, city=url.searchParams.get('city');
    if(url.origin==='https://tile.openstreetmap.org') {
      if (configuration.tilesOffline) return route.abort();
      // Exercise the real Leaflet grid, never download tiles from a CI runner.
      return route.fulfill({ contentType:'image/svg+xml', body:'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>' });
    }
    if(url.origin!==base.origin) return route.abort();
    if(path.startsWith('/api/') || path.includes('/locations/') || path.endsWith('/engels-market-archive.json')) {
      calls.push({path,city,method:req.method(),params:url.searchParams,headers:req.headers()});
    }
    if(req.method()!=='GET') return route.abort();
    if(path.endsWith('/engels-market-archive.json')) {
      if (configuration.staticArchive === 'published') return route.continue();
      if (configuration.staticArchive === 'html') return route.fulfill({contentType:'text/html',body:'<p>Not found</p>'});
      if (configuration.staticArchive) return route.fulfill({json:configuration.staticArchive});
      return route.fulfill({status:404});
    }
    if(path==='/health') return route.fulfill({json:{status:'healthy',model_loaded:true}});
    if(path.endsWith('/model-info')) {
      const send = () => route.fulfill({json:city === 'engels' ? {city,...capability} : {cities:{saratov:{trained_city:'saratov'}, ...(capability?{engels:capability}:{})}}});
      return configuration.slowModelInfo ? new Promise(resolve=>setTimeout(resolve,300)).then(send) : send();
    }
    if(path.endsWith('/locations/engels.json')) return configuration.missingIndex ? route.fulfill({status:404}) : route.fulfill({json:[place(a),place(b),place(foreign)]});
    if(path.endsWith('/locations/saratov.json')) return route.fulfill({json:[place(a),place(foreign)]});
    if(path.endsWith('/valuation-catalog/building')) return route.fulfill({json:{}});
    if(path.endsWith('/valuation-catalog/listing')) return route.fulfill({json:configuration.lookupRecord || neighbor});
    if(path.endsWith('/valuation-catalog/engels-observations')) {
      assert.equal(city,null);
      const offset=Number(url.searchParams.get('offset')), limit=Number(url.searchParams.get('limit'));
      const address=url.searchParams.get('address');
      if (address && /^Саратов/.test(address)) return route.fulfill({status:422,json:{detail:'Укажите улицу и номер дома в Энгельсе.'}});
      const rows=address ? (address === 'Тестовая улица, 9' ? [first] : []) : configuration.observations || [first,second];
      return route.fulfill({json:{total:rows.length,items:rows.slice(offset,offset+limit)}});
    }
    if(path.endsWith('/market-map/layers')) return route.fulfill({json:{type:'FeatureCollection',city:configuration.foreignLayer?'saratov':city,
      resolution:8,features:[region],listings_count:2,observed_at:cityStamp}});
    if(path.includes('/market-map/areas/')) return route.fulfill({json:{items:[first,second,neighbor],total:3,observed_at:cityStamp}});
    if(path.endsWith('/market-analytics')) {
      const body=analytics(configuration.foreignAnalytics?'saratov':city,Number(url.searchParams.get('period')));
      if (city === 'engels' && url.searchParams.get('observation_scope') === 'live' && !configuration.wrongScope) body.observation_scope='live';
      if (configuration.archival && city === 'engels' && !body.observation_scope) {
        body.observation_scope='historical_only';
        body.availability_evaluated=false;
        body.cities=[{...body.cities[0], latest_offer_count:null, appeared:null, withdrawn:null,
          paired_count:null, decreased_count:null, decrease_pct:null, median_decrease_pct:null}];
      }
      return route.fulfill({json:body});
    }
    if(path.endsWith('/research-evidence')) return route.fulfill({json:{cities:[]}});
    if(path.endsWith('/offer-radar/observations')) return route.fulfill({json:{city,items:[first,second].filter(row=>url.searchParams.getAll('offers').includes('yandex:'+row.offer_id)).map(row=>({
      source:row.source,offer_id:row.offer_id,latest_price:row.price,price_observed_at:cityStamp,status:'observed',status_observed_at:cityStamp,last_recheck_at:null,
    }))}});
    if(path.endsWith('/offer-radar')) return route.fulfill({json:{items:[],total_found:0,active_count:0}});
    if(path.startsWith('/api/')) return route.fulfill({status:503,json:{}});
    return route.continue();
  });
}
const allowed={market_supported:true,live_market_supported:true,map_supported:true,forecast_supported:false,trained_city:null};
const nav=(page,name)=>page.getByRole('navigation',{name:'Основная навигация'}).getByRole('button',{name,exact:true});
const choose=(page,city)=>page.getByLabel('Выбор города').selectOption(city);
const heading=(page,name)=>page.getByRole('heading',{name,exact:true});
const noForecast=page=>page.getByText('Для Энгельса пока нет проверенной модели оценки.',{exact:true});
const notMetadata=q=>!q.path.endsWith('/model-info');
const noWrites=calls=>assert(!calls.some(q=>q.method!=='GET' || /\/predict$|\/explain$/.test(q.path)));
async function setup(browser, viewport, capability, config) {
  const page=await browser.newPage({viewport,reducedMotion:'reduce'}), calls=[], errors=[];
  page.setDefaultTimeout(20_000);
  page.on('pageerror',error=>errors.push(error.message));
  await fixture(page,capability,calls,config);
  return {page,calls,errors};
}

async function openMapInfo(page) {
  const toggle=page.getByRole('button',{name:'Развернуть панель карты',exact:true});
  if (await toggle.isVisible()) await toggle.click();
}
async function checkBaseMap(page) {
  await heading(page,'Карта Энгельса').waitFor();
  const map = page.getByTestId('market-map');
  const close = page.getByRole('button',{name:'Свернуть панель карты',exact:true});
  if (await close.isVisible()) await page.locator('.map-sheet-handle').press('Home');
  const tile = ([lat,lon],zoom) => {
    const n=2**zoom;
    return '/'+zoom+'/'+Math.floor((lon+180)/360*n)+'/'+Math.floor((1-Math.asinh(Math.tan(lat*Math.PI/180))/Math.PI)/2*n)+'.png';
  };
  const atCenter = zoom => map.locator('img.leaflet-tile-loaded[src$="'+tile(geocentre,zoom)+'"]').first();
  await atCenter(12).waitFor();
  await map.getByRole('button',{name:'Приблизить',exact:true}).click();
  await atCenter(13).waitFor();
  await page.getByRole('button',{name:'Вернуться к центру Энгельса'}).click();
  await atCenter(12).waitFor();
  await page.getByRole('button',{name:'На весь экран'}).click();
  await page.locator('.market-canvas[data-fullscreen=true]').waitFor();
  await page.keyboard.press('Escape');
  await page.locator('.market-canvas[data-fullscreen=false]').waitFor();
  const link=map.getByRole('link',{name:'OpenStreetMap contributors',exact:true});
  assert.equal(await link.getAttribute('href'),'https://www.openstreetmap.org/copyright');
  assert(await link.evaluate(el=>{const r=el.getBoundingClientRect();return r.width>0 && r.bottom<=innerHeight+1 && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}));
  assert.equal(await page.locator('#market-location, .district-mode, .market-metric, .radar-location-marker, .leaflet-overlay-pane path').count(),0);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth===window.innerWidth));
}

(async()=>{
  const browser=await playwright[engine].launch({headless:true,
    ...(engine==='chromium'&&process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
  try {
    const off=await setup(browser,{width:390,height:844},null);
    try {
      await off.page.goto(base.href); await heading(off.page,'Оценка квартиры').waitFor();
      assert(await off.page.locator('#city-selector option[value="engels"]').isEnabled());
      off.calls.length=0;
      await off.page.goto(new URL('?section=map&city=engels&geography=districts',base).href);
      await checkBaseMap(off.page);
      assert.equal(new URL(off.page.url()).searchParams.get('city'),'engels');
      await nav(off.page,'Аналитика').click();
      await off.page.getByText('Архив цен Энгельса недоступен.').waitFor();
      assert(!off.calls.filter(notMetadata).some(q=>q.city || q.path.includes('market-map') || q.path.includes('/locations/')));
      assert.deepEqual(off.errors,[]);
    } finally { await off.page.context().close(); }
    const offline = { tilesOffline:true };
    const unavailable=await setup(browser,{width:320,height:568},null,offline);
    try {
      await unavailable.page.goto(new URL('?section=map&city=engels',base).href);
      await heading(unavailable.page,'Карта Энгельса').waitFor();
      await openMapInfo(unavailable.page);
      await unavailable.page.getByText('Не удалось загрузить карту улиц.').waitFor();
      offline.tilesOffline=false;
      await unavailable.page.getByRole('button',{name:'Повторить'}).click();
      const close=unavailable.page.getByRole('button',{name:'Свернуть панель карты',exact:true});
      if (await close.isVisible()) await close.click();
      await checkBaseMap(unavailable.page);
      assert.deepEqual(unavailable.errors,[]);
    } finally { await unavailable.page.context().close(); }
    const empty=await setup(browser,{width:390,height:844},{...allowed,map_supported:false,forecast_supported:true,trained_city:'saratov'},
      {missingIndex:true,foreignAnalytics:true});
    try {
      await empty.page.goto(new URL('?section=assessment&city=engels',base).href);
      await noForecast(empty.page).waitFor();
      assert.equal(await empty.page.locator('#calc-location').count(),0);
      await empty.page.getByRole('button',{name:'Найти объявление'}).waitFor({state:'visible'});
      await empty.page.getByRole('button',{name:'Смотреть объявления',exact:true}).click();
      await heading(empty.page,'Последние наблюдения').waitFor();
      await nav(empty.page,'Карта').click();
      await heading(empty.page,'Карта Энгельса').waitFor();
      await openMapInfo(empty.page);
      await empty.page.getByText('Слой рынка Энгельса пока недоступен.').waitFor();
      assert(!empty.calls.some(q=>q.path.includes('market-map')));
      await nav(empty.page,'Аналитика').click();
      await empty.page.getByRole('alert').filter({hasText:'Не удалось загрузить аналитику'}).waitFor();
      noWrites(empty.calls); assert.deepEqual(empty.errors,[]);
    } finally { await empty.page.context().close(); }
    const historical=await setup(browser,{width:390,height:844},{...allowed,map_supported:true,
      // Legacy API can describe an archive, but only the new explicit flag opens cards.
      live_market_supported:undefined,archival_market_supported:true, market_observation_scope:'historical_only', archival_price_observations:12,
      archival_first_day:'2026-11-08', archival_last_day:'2026-11-09'},
      {missingIndex:true,archival:true});
    try {
      await historical.page.goto(new URL('?section=assessment&city=engels',base).href);
      await noForecast(historical.page).waitFor();
      assert(!await historical.page.getByText('Вставить ссылку на объявление',{exact:true}).isVisible());
      await historical.page.getByRole('button',{name:'Открыть архив цен',exact:true}).click();
      const archive = historical.page.getByTestId('market-analytics');
      await heading(historical.page,'Архив цен · Энгельс').waitFor();
      await archive.getByText('Объявлений в архиве',{exact:true}).locator('..').getByText('8',{exact:true}).waitFor();
      await archive.getByText('Наблюдения цен',{exact:true}).locator('..').getByText('12',{exact:true}).waitFor();
      await archive.getByText(/Сколько квартир сейчас в продаже, неизвестно/).waitFor();
      assert(await archive.getByTestId('market-trend-chart').isVisible());
      assert.equal(await archive.locator('#engels-december-title').count(),0);
      assert.match(await archive.innerText(),/9 нояб\./);
      assert(!await archive.getByRole('heading',{name:/Первые фиксации|Снижения|Цены по областям карты|Обновление данных/}).count());
      assert(!await archive.getByText(/не снятым к концу периода/).count());
      assert(historical.calls.filter(notMetadata).filter(q=>q.city).every(q=>q.city==='engels' && q.path.endsWith('/market-analytics')));
      noWrites(historical.calls); assert.deepEqual(historical.errors,[]);
      console.log(`PASS ${engine}: historical-only nullable operational metrics, archival sample/dates/chart, no active stock or listing lookup`);
    } finally { await historical.page.context().close(); }
    const bad = {wrongScope:true,archival:true,observations:[first,neighbor],staticArchive:'published'};
    const mixed=await setup(browser,{width:390,height:844},allowed,bad);
    try {
      const {page,calls,errors}=mixed;
      await page.goto(new URL('?section=radar&city=engels',base).href);
      await page.getByRole('alert').filter({hasText:'Не удалось загрузить объявления'}).waitFor();
      assert.equal(await page.getByTestId('engels-observation').count(),0);
      bad.observations=[first];
      await page.getByRole('button',{name:'Повторить'}).click();
      await page.getByTestId('engels-observation').waitFor();
      assert.equal(await page.getByText(neighbor.address,{exact:true}).count(),0);
      await nav(page,'Аналитика').click();
      await page.getByRole('alert').filter({hasText:'Не удалось загрузить аналитику'}).waitFor();
      assert.equal(await heading(page,'Наблюдения рынка · Энгельс').count(),0);
      await page.getByRole('button',{name:'Архив цен',exact:true}).click();
      await heading(page,'Архив цен · Энгельс').waitFor();
      noWrites(calls); assert.deepEqual(errors,[]);
    } finally { await mixed.page.context().close(); }
    const houseFilter=await setup(browser,{width:320,height:568},allowed);
    try {
      const {page,calls,errors}=houseFilter;
      await page.goto(new URL('?section=radar&city=engels',base).href);
      const cards = page.getByTestId('engels-observation');
      const field = page.getByRole('searchbox',{name:'Улица и номер дома'});
      await cards.first().waitFor();
      assert.equal(await cards.count(),2);
      const uri = page.url();
      await field.fill('Тестовая улица, 9');
      assert(!calls.some(q=>q.params.has('address')));
      await page.getByRole('button',{name:'Найти',exact:true}).click();
      await cards.first().getByText(a,{exact:true}).waitFor();
      assert.equal(await cards.count(),1);
      assert.equal(await cards.first().getByRole('button',{name:'На карте'}).count(),0);
      assert.equal(page.url(),uri);
      assert(calls.some(q=>q.path.endsWith('/engels-observations')&&q.params.get('address')==='Тестовая улица, 9'));
      await field.fill('Тестовая улица, 99');
      await field.press('Enter');
      await page.getByRole('status').filter({hasText:'За последние 24 часа по этому адресу нет подтверждённых объявлений.'}).waitFor();
      assert.equal(await cards.count(),0);
      await field.fill('Саратов, Тестовая улица, 9');
      await field.press('Enter');
      await page.getByRole('alert').filter({hasText:'Введите улицу и номер дома в Энгельсе'}).waitFor();
      await page.getByRole('button',{name:'Сбросить',exact:true}).click();
      await cards.last().getByText(b,{exact:true}).waitFor();
      assert.equal(await field.inputValue(),'');
      assert.equal(await cards.count(),2);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
      noWrites(calls); assert.deepEqual(errors,[]);
      console.log(`PASS ${engine}: private exact house query, no pins in filtered list, empty and invalid states, reset`);
    } finally { await houseFilter.page.context().close(); }
    const noRecent = await setup(browser,{width:390,height:844},{...allowed,map_supported:false},{observations:[]});
    try {
      const {page,calls,errors}=noRecent;
      await page.goto(new URL('?section=radar&city=engels',base).href);
      await page.getByRole('status').filter({hasText:'За последние 24 часа подтверждённых объявлений нет.'}).waitFor();
      await page.getByRole('button',{name:'Посмотреть историю цен'}).click();
      await heading(page,'Наблюдения рынка · Энгельс').waitFor();
      assert(calls.some(q=>q.path.endsWith('/model-info') && q.city==='engels'));
      noWrites(calls); assert.deepEqual(errors,[]);
    } finally { await noRecent.page.context().close(); }
    const { publishedEngelsArchive } = await import('./engels-archive.fixture.mjs');
    const invalid = publishedEngelsArchive();
    invalid.periods[90].cities[0].series[0].offer_id = 'not-aggregate';
    for (const staticArchive of ['html', invalid]) {
      const blocked = await setup(browser,{width:390,height:844},null,{staticArchive});
      try {
        await blocked.page.goto(new URL('?section=analytics&city=engels',base).href);
        await blocked.page.getByText('Архив цен Энгельса недоступен.').waitFor();
        assert(await blocked.page.locator('#city-selector option[value="engels"]').isEnabled());
        assert.equal(await blocked.page.getByTestId('market-analytics').count(),0);
        await blocked.page.getByRole('button',{name:'Карта Энгельса'}).click();
        await checkBaseMap(blocked.page);
        assert(!blocked.calls.filter(notMetadata).some(q=>q.city || q.path.includes('/locations/')));
        assert.deepEqual(blocked.errors,[]);
      } finally { await blocked.page.context().close(); }
    }
    const unrelated = await setup(browser,{width:390,height:844},allowed,{staticArchive:publishedEngelsArchive(),slowModelInfo:true});
    try {
      await unrelated.page.goto(new URL('?section=analytics&city=engels',base).href);
      await heading(unrelated.page,'Наблюдения рынка · Энгельс').waitFor();
      const unrelatedAnalytics=unrelated.page.getByTestId('market-analytics');
      await unrelatedAnalytics.getByText(/7 объявл.*без подтверждённого снятия/).waitFor();
      await unrelatedAnalytics.getByText('Наблюдения цен',{exact:true}).locator('..').getByText('12',{exact:true}).waitFor();
      assert(unrelated.calls.some(q=>q.city==='engels' && q.path.endsWith('/market-analytics')));
      assert.deepEqual(unrelated.errors,[]);
    } finally { await unrelated.page.context().close(); }
    for (const [width,height] of [[320,568],[390,844],[1512,980]]) {
      const release = await setup(browser,{width,height},null,{staticArchive:'published'});
      let resume;
      const gate = new Promise(resolve => { resume=resolve; });
      try {
        const {page,calls,errors}=release;
        await page.route(/\/EngelsOverview[^/]*\.(js|tsx)/,async route=>{ await gate; await route.continue(); });
        await page.goto(new URL('?section=assessment&city=engels',base).href,{waitUntil:'domcontentloaded'});
        await page.locator('.skeleton-screen').waitFor();
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        resume();
        const table=page.getByRole('table',{name:'Цены из архива по комнатности'});
        await table.waitFor();
        assert.equal(await table.getByRole('row').count(),6);
        assert.match(await table.getByRole('row').filter({hasText:'Студии'}).innerText(),/39\s+129\s?500/);
        assert.match(await table.getByRole('row').filter({hasText:'2 комнаты'}).innerText(),/454\s+101\s?700/);
        assert(await noForecast(page).evaluate(el=>el.getBoundingClientRect().height>10));
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        await page.getByRole('button',{name:'Открыть архив цен',exact:true}).click();
        // The current archive already includes December. Never add the old standalone sample twice.
        await page.getByTestId('market-analytics').getByText('Объявлений в архиве',{exact:true}).locator('..').getByText('283',{exact:true}).waitFor();
        assert.equal(await page.locator('#engels-december-title').count(),0);
        await page.getByLabel('Период наблюдения').selectOption('7');
        await page.waitForFunction(()=>new URL(location.href).searchParams.get('period')==='7');
        await page.getByTestId('market-analytics').getByText('Объявлений в архиве',{exact:true}).locator('..').getByText('29',{exact:true}).waitFor();
        assert.equal(await page.locator('#engels-december-title').count(),0);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        assert(!calls.filter(notMetadata).some(q=>q.city || q.path.includes('/locations/')));
        noWrites(calls); assert.deepEqual(errors,[]);
        console.log(`PASS ${engine} ${width}px: published room medians, no overflow during lazy load or settled assessment`);
      } finally { resume(); await release.page.context().close(); }
      const fixturePage=await setup(browser,{width,height},allowed);
      const {page,calls,errors}=fixturePage;
      try {
        await page.goto(new URL('?section=assessment&city=saratov',base).href);
        const loc=page.locator('#calc-location');
        await loc.fill('Тестовая 9');
        await page.getByRole('listbox').getByRole('option').filter({hasText:foreign}).waitFor();
        assert.equal(await page.getByRole('listbox').getByRole('option').count(),1);
        assert.equal(await page.getByRole('listbox').getByRole('option').filter({hasText:a}).count(),0);
        await page.getByRole('listbox').getByRole('option').filter({hasText:foreign}).click();
        await page.locator('#calc-area').fill('59');
        assert(await page.getByRole('button',{name:'Оценить квартиру',exact:true}).isEnabled());
        await page.evaluate(()=>{
          window.foreignDraft=false;
          const observer=new MutationObserver(()=>{
            const area=document.querySelector('#calc-area');
            if (document.querySelector('#city-selector')?.value==='engels' && area?.getClientRects().length && area.value==='59') window.foreignDraft=true;
          });
          observer.observe(document.querySelector('main'),{childList:true,subtree:true,attributes:true});
        });
        await choose(page,'engels'); await noForecast(page).waitFor();
        assert.equal(await page.locator('#calc-area:visible').inputValue(),'');
        assert.equal(await page.evaluate(()=>window.foreignDraft),false);
        const marker=calls.length;
        await loc.fill('Тестовая 9');
        await page.getByRole('listbox').getByRole('option').filter({hasText:a}).click();
        assert.equal(await page.getByRole('listbox').getByRole('option').filter({hasText:foreign}).count(),0);
        await page.locator('#calc-area').fill('47'); await page.locator('#calc-area').press('Enter');
        assert.equal(await page.getByRole('button',{name:'Оценить квартиру',exact:true}).count(),0);
        assert.equal(await page.getByText('Ищу по бюджету',{exact:true}).count(),0);
        await page.getByText('Вставить ссылку на объявление',{exact:true}).click();
        await page.locator('#calc-listing-url').fill('https://realty.yandex.ru/offer/8001/');
        await page.getByRole('button',{name:'Заполнить из объявления'}).click();
        await page.getByText('Не удалось подтвердить, что объявление относится к выбранному городу.').waitFor();
        assert.equal(await loc.inputValue(),a);
        await nav(page,'Радар').click(); await page.getByText(/Предложения «ниже оценки» не показываем/).waitFor();
        const radarRow = page.getByTestId('engels-observation').filter({hasText:a});
        await radarRow.getByRole('button',{name:'На карте',exact:true}).click();
        await page.getByText('Наблюдение из радара',{exact:true}).waitFor();
        await page.getByRole('button',{name:'Назад к объявлению'}).click();
        await radarRow.waitFor();
        assert(await radarRow.evaluate(el=>el===document.activeElement || el.contains(document.activeElement)) ||
          await page.waitForFunction(()=>document.activeElement?.matches('[data-testid=engels-observation]')));
        assert(!calls.slice(marker).some(q=>q.path.endsWith('/offer-radar')));
        await nav(page,'Карта').click(); await heading(page,'Карта рынка').waitFor();
        assert.equal(await page.getByRole('button',{name:'Районы',exact:true}).count(),0);
        await page.getByRole('button',{name:'Выбрать область в центре'}).click();
        const panel=page.getByTestId('market-map-area');
        await panel.getByRole('link',{name:a,exact:true}).waitFor();
        assert(!await panel.getByRole('link',{name:foreign,exact:true}).count());
        for(const label of [a,b]) await panel.getByRole('button',{name:'В избранном: '+label}).click();
        assert.equal(await panel.getByRole('button',{name:'Оценить квартиру в этой области'}).count(),0);
        const stored=await page.evaluate(()=>JSON.parse(localStorage.getItem('geoestate-favorite-offers-v1')));
        assert.equal(stored.length,2);
        assert(stored.every(item=>item.key.startsWith('engels:yandex:') && item.offer.market_only && !('predicted_price' in item.offer) && !('undervalued_pct' in item.offer)));
        await nav(page,'Избранное').click();
        const rows=page.getByTestId('favorite-offer');
        await rows.first().waitFor();
        assert.equal(await rows.count(),2);
        for(const row of await rows.all()) await row.getByRole('checkbox').check();
        await page.getByRole('button',{name:'Сравнить (2)',exact:true}).click();
        const dialog=page.getByRole('dialog',{name:'Сравнение квартир'});
        const savedPrices=dialog.getByRole('row').filter({hasText:'Сохранённая цена'});
        assert.match(await savedPrices.innerText(),/5\s300\s000/); assert.match(await savedPrices.innerText(),/5\s700\s000/);
        await page.keyboard.press('Escape');
        await rows.filter({hasText:a}).getByRole('button',{name:'На карте',exact:true}).click();
        await page.getByText('Сохранённое объявление',{exact:true}).waitFor();
        assert.equal(await page.getByRole('button',{name:'Сравнить с оценкой',exact:true}).count(),0);
        await page.getByRole('button',{name:'Назад к объявлению'}).click();
        await rows.filter({hasText:a}).waitFor();
        assert.equal(new URL(page.url()).searchParams.get('city'),'engels');
        await page.reload(); await rows.first().waitFor();
        assert.equal(await rows.count(),2);
        await nav(page,'Аналитика').click(); await heading(page,'Наблюдения рынка · Энгельс').waitFor();
        assert.equal(await page.locator('.market-report').getByText('Москва',{exact:true}).count(),0);
        assert(calls.some(q=>q.path.endsWith('/offer-radar/observations')&&q.city==='engels'));
        assert(calls.slice(marker).every(q=>q.city==null || q.city==='engels'), 'A selected Engels view must not fetch another city');
        await nav(page,'Оценка').click(); await noForecast(page).waitFor();
        assert.equal(await loc.inputValue(),a);
        assert.equal(await page.locator('#calc-area').inputValue(),'47');
        await choose(page,'saratov');
        await page.waitForFunction(()=>document.querySelector('#calc-area').value==='59');
        assert.equal(await loc.inputValue(),foreign);
        assert(await page.evaluate(()=>document.documentElement.scrollWidth===window.innerWidth));
        noWrites(calls); assert.deepEqual(errors,[]);
        console.log(`PASS ${engine} ${width}px: separate locality/capability, map+analytics, genuine prices in favorites, Back, reload, no other city or inference`);
      } finally { await page.context().close(); }
      const observations = Array.from({length:22},(_,i)=>({ ...listing(9000+i,`Энгельс, Лесная улица, ${i+1}`,4_300_000+i*21_000),
        latitude:null,longitude:null,rooms:i === 0 ? null : 2 }));
      const withArchive = await setup(browser,{width,height},{...allowed,map_supported:false,archival_market_supported:true},
        {staticArchive:'published',observations,lookupRecord:observations[0]});
      try {
        const {page,calls,errors}=withArchive;
        await page.addInitScript(({address,url,observed}) => {
          const key='geoestate-favorite-offers-v1';
          if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify([{
            key:'saratov:yandex:8001',savedAt:Date.now(),offer:{city:'saratov',source:'yandex',offer_id:'8001',address,url,
              actual_price:5_500_000,predicted_price:7_000_000,undervalued_pct:21,rooms:2,area_total:47,
              is_closed:false,price_observed_at:observed},
          }]));
        }, {address:neighbor.address,url:neighbor.url,observed:cityStamp});
        await page.goto(new URL('?section=radar&city=engels',base).href);
        const cards=page.getByTestId('engels-observation');
        await cards.first().waitFor();
        assert.equal(await cards.count(),20);
        assert.match(await cards.first().innerText(),/4\s?300\s?000[\u0020\u00a0]₽/);
        assert.match(await cards.first().innerText(),/Комнаты не указаны/);
        assert.equal(await page.getByRole('button',{name:'На карте',exact:true}).count(),0);
        assert.equal(await page.getByText(/Прогноз модели|Оценить квартиру/).count(),0);
        await cards.first().getByRole('button',{name:/В избранном/}).click();
        await page.getByRole('button',{name:'Дальше',exact:true}).click();
        await cards.first().getByText('Энгельс, Лесная улица, 21',{exact:true}).waitFor();
        assert.equal(await cards.count(),2);
        assert(calls.some(q=>q.path.endsWith('/engels-observations') && q.params.get('offset')==='20' && q.params.get('limit')==='20'));
        await nav(page,'Избранное').click();
        const saved=page.getByTestId('favorite-offer');
        await saved.getByText('Энгельс, Лесная улица, 1',{exact:true}).waitFor();
        assert.equal(await saved.count(),1);
        assert.equal(await page.getByText(neighbor.address,{exact:true}).count(),0);
        assert.equal(await saved.getByRole('button',{name:'На карте',exact:true}).count(),0);
        const record=await page.evaluate(()=>JSON.parse(localStorage.getItem('geoestate-favorite-offers-v1'))[0].offer);
        assert(!('latitude' in record) && !('longitude' in record) && !('predicted_price' in record));
        await page.reload(); await saved.getByText('Энгельс, Лесная улица, 1',{exact:true}).waitFor();
        await nav(page,'Карта').click(); await checkBaseMap(page);
        assert(!calls.some(q=>q.path.includes('/market-map/') || q.path.includes('/locations/engels')));
        await nav(page,'Аналитика').click(); await heading(page,'Наблюдения рынка · Энгельс').waitFor();
        assert.equal(await page.getByRole('heading',{name:/Цены по областям карты/}).count(),0);
        assert(calls.some(q=>q.city==='engels'&&q.path.endsWith('/market-analytics')&&q.params.get('observation_scope')==='live'));
        await page.getByRole('button',{name:'Архив цен',exact:true}).click(); await heading(page,'Архив цен · Энгельс').waitFor();
        assert.equal(new URL(page.url()).searchParams.get('scope'),'archive');
        await page.getByTestId('market-analytics').getByText('Объявлений в архиве',{exact:true}).locator('..').getByText('283',{exact:true}).waitFor();
        assert.equal(await page.locator('#engels-december-title').count(),0);
        await page.reload(); await heading(page,'Архив цен · Энгельс').waitFor();
        await page.getByRole('button',{name:'Новые наблюдения',exact:true}).click(); await heading(page,'Наблюдения рынка · Энгельс').waitFor();
        assert.equal(await heading(page,'Наблюдения за 2–8 декабря 2026 г.').count(),0);
        await nav(page,'Оценка').click(); await noForecast(page).waitFor();
        const photo = page.locator('.price-scene[data-city=engels] .price-photo');
        assert(await photo.isVisible());
        assert.match(await photo.evaluate(el=>getComputedStyle(el,'::before').backgroundImage),/\/residence-engels-illustration\.webp["']?\)$/);
        await page.getByText('Сгенерированная иллюстрация, не фотография объекта.',{exact:true}).waitFor();
        assert.equal(await page.getByRole('link',{name:'CC BY-SA 4.0'}).count(),0);
        assert.equal(await page.locator('#calc-area, #calc-location, #calc-seller-price').count(),0);
        await page.locator('#calc-listing-url').fill(observations[0].url);
        await page.getByRole('button',{name:'Найти объявление'}).click();
        await page.getByText('Объявление найдено в локальной выгрузке.').waitFor();
        const result = page.getByRole('region',{name:'Результат оценки'});
        await result.getByText(observations[0].address,{exact:true}).waitFor();
        await result.getByText('Цена в объявлении',{exact:true}).waitFor();
        await result.getByText(/Снимок за 9 нояб\.? 2026/).waitFor();
        assert.equal(await page.getByRole('button',{name:'Оценить квартиру',exact:true}).count(),0);
        assert(!calls.some(q=>q.city && q.city!=='engels'),JSON.stringify(calls));
        noWrites(calls); assert.deepEqual(errors,[]);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        console.log(`PASS ${engine} ${width}px: separate live/archive analytics, 20-row pages, stored offer without forecast or pin`);
      } finally { await withArchive.page.context().close(); }
      const fallback = await setup(browser,{width,height},null,{staticArchive:publishedEngelsArchive()});
      try {
        const {page,calls,errors}=fallback;
        await page.goto(new URL('?section=assessment&city=saratov',base).href);
        await page.locator('#calc-area').fill('59');
        await page.locator('#city-selector option[value="engels"]:enabled').waitFor({state:'attached'});
        const switchMarker=calls.length;
        await choose(page,'engels');
        await noForecast(page).waitFor();
        assert.equal(new URL(page.url()).searchParams.get('section'),'assessment');
        assert.equal(await page.locator('#calc-area:visible').count(),0);
        await page.getByText(/Медиана в архиве:/).waitFor();
        assert.equal(await page.locator('.engels-rooms').count(),0);
        assert(!calls.slice(switchMarker).filter(notMetadata).some(q=>q.city || q.path.includes('/locations/')));
        await page.goBack();
        await page.waitForFunction(()=>document.querySelector('#calc-area')?.value==='59' && document.querySelector('#city-selector').value==='saratov');
        await page.goForward();
        await noForecast(page).waitFor();
        await page.getByRole('button',{name:'Карта Энгельса'}).click();
        await checkBaseMap(page);
        await openMapInfo(page);
        await page.getByRole('button',{name:'Открыть архив цен',exact:true}).click();
        const archive = page.getByTestId('market-analytics');
        await archive.getByText('Объявлений в архиве',{exact:true}).locator('..').getByText('13',{exact:true}).waitFor();
        await archive.getByText('Наблюдения цен',{exact:true}).locator('..').getByText('28',{exact:true}).waitFor();
        assert.equal(await archive.locator('#engels-december-title').count(),0);
        assert.equal(new URL(page.url()).searchParams.get('section'),'analytics');
        await page.reload();
        await heading(page,'Архив цен · Энгельс').waitFor();
        const marker = calls.map(q=>q.path).lastIndexOf('/engels-market-archive.json');
        assert(marker>=0);
        const selector=page.getByLabel('Период наблюдения');
        const openDays = archive.getByRole('group',{name:'Выбрать день на графике цены'});
        for (const period of ['7','14','30','60','90']) {
          await selector.selectOption(period);
          await archive.getByText(new RegExp(`2/${period} дней с медианой`)).waitFor();
          await openDays.press('End');
        }
        await page.getByText(/Сколько квартир сейчас в продаже, неизвестно/).waitFor();
        assert(!await archive.getByRole('heading',{name:/Первые фиксации|Снижения|Цены по областям карты|Обновление данных/}).count());
        for (const [tab,section,title] of [
          ['Оценка','assessment','Оценка квартиры · Энгельс'],['Карта','map','Карта Энгельса'],
          ['Радар','radar','Радар предложений · Энгельс'],['Избранное','favorites','Избранное · Энгельс'],['О сервисе','about','О сервисе · Энгельс']
        ]) {
          if (section === 'about') {
            await page.getByRole('button',{name:'Меню приложения',exact:true}).click();
            await page.getByRole('dialog',{name:'Меню приложения'}).getByRole('button',{name:tab,exact:true}).click();
          } else await nav(page,tab).click();
          await heading(page,title).waitFor();
          assert.equal(new URL(page.url()).searchParams.get('section'),section);
          assert.equal(new URL(page.url()).searchParams.get('city'),'engels');
          assert(!await page.locator('#calc-area, #calc-location, #calc-listing-url, [data-testid="favorite-offer"]').count());
          if (section==='map') { await checkBaseMap(page); await openMapInfo(page); }
          await page.getByRole('button',{name:'Открыть архив цен',exact:true}).click();
          await heading(page,'Архив цен · Энгельс').waitFor();
        }
        assert(calls.slice(marker+1).every(q=>q.path.endsWith('/model-info')), JSON.stringify(calls.slice(marker+1)));
        assert(calls.every(q=>!q.path.endsWith('/engels-market-archive.json') || q.method==='GET' && q.city===null && !q.headers.referer));
        assert(await page.evaluate(()=>document.documentElement.scrollWidth===window.innerWidth));
        noWrites(calls); assert.deepEqual(errors,[]);
        console.log(`PASS ${engine} ${width}px: city across all six tabs, street tiles, verified archive, no listing/forecast calls, reload and Back`);
      } finally { await fallback.page.context().close(); }
    }
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
