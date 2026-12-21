/* Local Stage 6 browser smoke. Addresses, identity and values are synthetic. */
const assert=require('node:assert/strict');
const pw=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const {installMapRoutes}=require('./market-map-fake-server.cjs');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:39973/');
const engine=process.env.BROWSER_ENGINE||'chromium';
assert(['127.0.0.1','localhost','[::1]'].includes(base.hostname),'Use local GeoEstate only');
const date='2026-12-12T10:00:00Z', old='2026-12-10T10:00:00Z';
const store='geoestate-favorite-offers-v1';
const role=(p,name,label)=>p.getByRole(name,{name:label,exact:true});
const rows=new Set(['9011','9012','9013','9014','9015','9016','9091']);
const street='Саратов, улица Энгельса, 9';
const neighbor='Саратовская область, г. Саратов, Тестовый проезд, 32';
const legacyAddress='Маркс, улица Энгельса, 22';
const listing=(address,patch={})=>({city:'saratov',source:'yandex',offer_id:'7001',url:'https://realty.yandex.ru/offer/7001/',
  address,rooms:2,area_total:60,floor:4,floors_total:9,actual_price:4_200_000,predicted_price:7_000_000,
  undervalued_pct:40,anomaly_z_score:0,h3_res8:'8811aa7a4bfffff',is_closed:false,
  latitude:51.533557,longitude:46.034257,price_observed_at:date,last_recheck_at:date,snapshot_status:'observed',...patch});
const offered=[
  listing(street),
  listing(neighbor,{source:'avito',url:'https://www.avito.ru/saratov/7001',rooms:0,actual_price:5_400_000,last_recheck_at:null,floor:null,
    floors_total:null,undervalued_pct:22.9}),
  listing('Саратов, улица Карла Маркса, 11',{offer_id:'7002',is_closed:true,snapshot_status:'withdrawn',undervalued_pct:35}),
  listing('Вольск, улица Лазарева, 41',{offer_id:'9011'}),
  listing('Маркс, улица Энгельса, 30',{offer_id:'9012'}),
  listing('Саратов; Энгельс, улица Мира, 3',{offer_id:'9013'}),
  listing('Саратов, улица Мира, 3',{offer_id:'9014',city:'engels'}),
  listing('Саратов, Тестовый проезд, 1',{offer_id:'9015',predicted_price:0}),
  listing('Саратов, Тестовый проезд, 2',{offer_id:'9016',source:'unknown'}),
];
const seeded=[{key:'engels:yandex:9091',savedAt:1,offer:{market_only:true,city:'engels',source:'yandex',offer_id:'9091',
  url:'https://realty.yandex.ru/offer/9091/',address:legacyAddress,rooms:2,area_total:50,actual_price:5_900_000,
  is_closed:false,price_observed_at:date}}];
const nav=(page,label)=>role(page.getByRole('navigation',{name:'Основная навигация'}),'button',label);
async function tappable(control) {
  assert(await control.evaluate(e=>{const r=e.getBoundingClientRect();const found=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
    return r.width>=43.9&&r.height>=43.9&&e.contains(found);}));
}

async function main(browser,width,height) {
  const compact=width<980;
  const context=await browser.newContext({viewport:{width,height},isMobile:compact,hasTouch:compact,
    colorScheme:width===402?'dark':'light',reducedMotion:'reduce'});
  const page=await context.newPage();
  const errors=[], called=[];
  try {
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(10000);
    const {unexpected}=await installMapRoutes(page,base,{engelsMarket:true});
    await page.route(url=>url.origin===base.origin&&url.pathname.includes('/offer-radar'),async route=>{
      const u=new URL(route.request().url()), path=u.pathname, city=u.searchParams.get('city');
      called.push({url:u, method:route.request().method()});
      if (route.request().method()!=='GET') return route.abort();
      if (path.endsWith('/observations')) {
        return route.fulfill({json:{city,items:offered.filter(r=>r.city===city&&u.searchParams.getAll('offers').includes(r.source+':'+r.offer_id))
          .map(r=>({city,source:r.source,offer_id:r.offer_id,latest_price:r.actual_price-100_000,price_observed_at:date,
           status:'observed',status_observed_at:date,last_recheck_at:date}))}});
      }
      if (path.endsWith('/offer-radar')) return route.fulfill({json:{items:offered,total_found:98,active_count:7,
        closed_count:1,unknown_count:0,invalid_count:7,observed_at:date}});
      const [,source,offer_id]=path.match(/offer-radar\/([^/]+)\/([^/]+)/)||[];
      return route.fulfill({json:{city,source,offer_id,history:[{checked_at:old,price:4_500_000,is_closed:false},
        {checked_at:date,price:4_200_000,is_closed:false}]}});
    });
    await page.goto(new URL('?section=radar&city=saratov',base).href);
    await page.evaluate(({store,seeded})=>localStorage.setItem(store,JSON.stringify(seeded)),{store,seeded});
    await page.reload();
    const title=role(page,'button','Показать подробности: '+street);
    await title.waitFor();
    const otherTitle=role(page,'button','Показать подробности: '+neighbor);
    await otherTitle.waitFor();
    await page.getByText('Скрыто из-за города: 4').click();
    for(const [label,count] of [['Город в адресе или записи не совпадает','4'],['Некорректные числовые параметры','1'],
      ['Некорректные данные карточки','1'],['Исключено источником до загрузки списка','7']]) {
      const dl=page.locator('.offer-exclusions dl > div').filter({hasText:label});
      assert.equal(await dl.locator('dd').innerText(),count);
    }
    await page.getByText('Скрыто из-за города: 4').click();
    for(const id of rows) assert.equal(await page.locator(`[id$=":${id}"]`).count(),0);
    await page.getByText('4 200 000 ₽',{exact:true}).waitFor();
    await page.getByText('70 000 ₽/м²',{exact:true}).waitFor();
    await page.getByText(/этаж 4 из 9/).first().waitFor();
    await page.getByText('Студия · 60,0 м²',{exact:false}).first().waitFor();
    await page.getByText(compact?'Перепроверка: Нет записи':'Нет записи',{exact:true}).waitFor();
    assert.equal(await page.locator('.offer-card').count(),compact?2:0);
    assert.equal(await page.locator('.offer-table').count(),compact?0:1);
    const h=role(page,'button','Добавить в избранное: '+street);
    await tappable(h); await h.click();
    await role(page,'button','Добавить в избранное: '+neighbor).click();
    assert.equal(await role(page,'button','Убрать из избранного: '+street).getAttribute('aria-pressed'),'true');

    if(compact){
      const trigger=role(page,'button','Фильтры');
      await trigger.click();
      const filter=role(page,'dialog','Фильтры радара');
      await filter.getByLabel('Бюджет от',{exact:true}).fill('5000000');
      await page.keyboard.press('Escape'); await filter.waitFor({state:'hidden'});
      await page.waitForFunction(()=>document.activeElement?.matches('.radar-filter-trigger'));
      await trigger.click(); assert.equal(await filter.getByLabel('Бюджет от',{exact:true}).inputValue(),'');
      await filter.getByLabel('Сортировка').selectOption('price');
      const apply=role(filter,'button','Применить фильтры');
      await filter.locator('.radar-sheet-body').evaluate(e=>e.scrollTop=e.scrollHeight);
      await tappable(apply);
      const safe=await filter.evaluate(e=>e.getBoundingClientRect().bottom<=innerHeight+1&&e.scrollWidth<=e.clientWidth+1);
      assert(safe,'filter stays inside viewport');
      await apply.click(); await filter.waitFor({state:'hidden'});
      await role(page,'button','Фильтры (1)').waitFor();
    }
    await title.click();
    const detail=role(page,'dialog','Сведения об объявлении');
    await detail.getByTestId('radar-price-chart').waitFor();
    await detail.getByText('Цена продавца',{exact:true}).waitFor();
    assert(called.some(({url})=>url.pathname.endsWith('/yandex/7001')&&url.searchParams.get('city')==='saratov'));
    await page.keyboard.press('Escape');await detail.waitFor({state:'hidden'});
    await page.waitForFunction(()=>document.activeElement?.id==='radar-saratov:yandex:7001');

    await nav(page,'Избранное').click();
    const bad=page.getByTestId('favorite-offer').filter({hasText:legacyAddress});
    await bad.getByText(/Город в адресе не совпадает/).waitFor();
    assert.equal(await bad.getByRole('checkbox').count(),0);
    assert.equal(await bad.getByRole('button',{name:'На карте'}).count(),0);
    await page.waitForFunction(()=>!document.body.textContent.includes('Читаем локальные наблюдения цены'));
    const calls=called.filter(({url})=>url.pathname.endsWith('/observations'));
    assert(calls.some(({url})=>url.searchParams.getAll('offers').includes('yandex:7001')));
    assert(calls.every(({url})=>!url.searchParams.getAll('offers').includes('yandex:9091')));
    const read=()=>page.evaluate(key=>JSON.parse(localStorage.getItem(key)),store);
    assert.deepEqual((await read()).find(r=>r.key===seeded[0].key),seeded[0],'old legacy retained after saving other favorites');
    const prices=page.getByTestId('favorite-offer');
    const good=prices.filter({hasText:street});
    await good.getByRole('checkbox').check();
    await prices.filter({hasText:neighbor}).getByRole('checkbox').check();
    await role(page,'button','Сравнить (2)').click();
    const compare=role(page,'dialog','Сравнение квартир');
    await compare.waitFor();
    assert.equal(await compare.getByText(legacyAddress,{exact:true}).count(),0);
    await page.keyboard.press('Escape');await compare.waitFor({state:'hidden'});
    await role(page,'button','Оценки').click();
    await page.getByText('Нет сохранённых оценок',{exact:true}).waitFor();
    assert(!await good.isVisible());
    await role(page,'button','Объявления').click();
    await role(bad,'button','Удалить объявление: '+legacyAddress).click();
    await page.locator('.favorite-undo-list').getByRole('status').filter({hasText:'Объявление удалено'}).waitFor();
    assert(!(await read()).some(r=>r.key===seeded[0].key));
    await role(page,'button','Отменить').click();
    assert.deepEqual((await read()).find(r=>r.key===seeded[0].key),seeded[0],'restore preserves untouched snapshot');
    await page.reload();
    await bad.getByText(/Город в адресе не совпадает/).waitFor();
    assert.equal(await page.locator('.favorite-list:visible').count(),1);
    await role(good,'button','На карте').click();
    const banner=page.getByTestId('radar-map-target');
    await banner.waitFor(); assert.equal(await banner.getAttribute('data-offer-id'),'7001');
    await role(page,'button','Назад к объявлению').click();
    await good.waitFor();
    await page.waitForFunction(()=>document.activeElement?.getAttribute('data-offer-id')==='7001');
    assert.equal(await role(page,'button','Объявления').getAttribute('aria-pressed'),'true');
    assert(called.every(({url,method})=>method==='GET'&&!Array.from(rows).some(id=>url.pathname.endsWith('/'+id))));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(unexpected,[]); assert.deepEqual(errors,[]);
    if(process.env.RADAR_SHOTS_DIR) {
      const fs=require('node:fs');const dir=process.env.RADAR_SHOTS_DIR;fs.mkdirSync(dir,{recursive:true});
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:dir+'/'+engine+'-'+width+'-favorites.png'});
      await nav(page,'Радар').click(); await title.waitFor();
      await page.screenshot({path:dir+'/'+engine+'-'+width+'-radar.png'});
    }
  } catch(e) {
    console.error('TRACE',page.url(),(await page.locator('main').innerText().catch(()=>'' )).slice(0,1800),called.map(c=>c.url.pathname+c.url.search));
    throw e;
  } finally {await context.close();}
}

(async()=>{
  const browser=await pw[engine].launch(engine==='chromium'&&process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{});
  let failed=0;
  try{
    for(const [w,h] of [[320,568],[402,874],[874,402],[1512,982]]) {
      try {await main(browser,w,h);console.log('PASS',engine,w,h,'quarantine/counters, cards & controls, legacy storage, compare/undo/return');}
      catch(e){failed++;console.error('FAIL',engine,w,h,e.stack);}
    }
  }finally{await browser.close();}
  process.exitCode=failed?1:0;
})().catch(e=>{console.error(e);process.exitCode=1;});
