/* Isolated fixture browser; no live writes or API calls. Uses built dist. */
const assert=require('node:assert/strict'),fs=require('fs'),path=require('path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const dist=process.argv[2]||path.resolve('dist');
const base='https://versioned-radar.test/';
const old={city:'moscow',source:'yandex',offer_id:'12345',address:'Москва, Тестовая улица, 1',rooms:2,area_total:40,floor:3,floors_total:9,actual_price:4000000,predicted_price:5000000,undervalued_pct:20,is_closed:false,snapshot_status:'observed',price_observed_at:'2026-01-01T10:00:00Z',h3_res8:'8811aa7a4bfffff',latitude:55.74,longitude:37.48,url:'https://realty.yandex.ru/offer/12345/'};
const annotation={state:'matched',predicted_price:6000000,predicted_price_per_m2:150000,undervalued_pct:33.3333,confidence_interval:{lower_bound:5000000,upper_bound:7000000,confidence_level_pct:68,relative_margin_pct:18.5},comparable_count:2,input_mode:'detailed',calculated_at:'2026-01-02T10:00:00Z',model_version:'a'.repeat(64),preprocessing_version:'b'.repeat(64),snapshot_version:'c'.repeat(64),calculation_id:'d'.repeat(64),feature_sha256:'e'.repeat(64)};
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
 try{
 for(const [width,height] of [[320,568],[1512,980]]){
  const page=await browser.newPage({viewport:{width,height},reducedMotion:'reduce'});const errors=[];const requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());if(u.origin!==new URL(base).origin)return r.abort();
    if(r.request().method()!=='GET')throw Error('Unexpected non-GET');
    if(u.pathname==='/health')return r.fulfill({json:{status:'ok',model_loaded:true}});
    if(u.pathname.endsWith('/offer-radar')){
      requests.push([u.searchParams.get('include_versioned'),u.searchParams.get('include_archive')]);
      const items=[{...old,predicted_price:6000000,undervalued_pct:33.3333,forecast_basis:'versioned',legacy_saved_estimate:{predicted_price:5000000,undervalued_pct:20},versioned_forecast:annotation},{...old,offer_id:'12346',address:'Москва, Тестовая улица, 2',rooms:null,observed_fields:true,observed_area:null,forecast_basis:'historical_unverified',versioned_forecast:{state:'stale'}},{...old,offer_id:'12347',address:'Москва, Тестовая улица, 3',versioned_forecast:{...annotation,undervalued_pct:80}},{...old,offer_id:'12348',address:'Москва, Тестовая улица, 4',is_closed:true,snapshot_status:'withdrawn'}];
      return r.fulfill({json:{items,total_found:4,active_count:3,closed_count:1,versioned_forecasts:{state:'available',scope:'saved_forecast_shortlist',market_complete:false,basis:'legacy_saved_forecast',source_snapshot_matches:false,shortlist_count:3,matched_count:1,stale_count:2}}});
    }
    if(u.pathname.includes('/offer-radar/'))return r.fulfill({json:{history:[]}});
    if(u.pathname.startsWith('/api/'))return r.fulfill({status:503,json:{}});
    const f=path.join(dist,u.pathname==='/'?'index.html':u.pathname);if(!fs.existsSync(f))return r.fulfill({status:404});
    const contentType=u.pathname==='/'?'text/html':({js:'application/javascript',css:'text/css',json:'application/json',svg:'image/svg+xml',webp:'image/webp',png:'image/png'})[u.pathname.split('.').pop()]||'application/octet-stream';
    return r.fulfill({contentType,body:fs.readFileSync(f)});
  });
  await page.goto(base+'?section=radar&city=moscow');
  const first=page.locator('#radar-moscow\\:yandex\\:12345');await first.waitFor();
  await page.getByText('Проверенная версия',{exact:true}).waitFor();
  assert.equal(await page.getByText('Проверенная версия',{exact:true}).count(),1);
  await page.getByText(/Комнаты не указаны.*Площадь не указана/).waitFor();
  assert.equal(await page.locator('[id="radar-moscow:yandex:12348"]').count(),0);
  assert(!await page.getByText(/Пересчёт: 80/).count());
  await page.getByText('Пересчёт устарел',{exact:true}).waitFor();
  await page.getByText(/Это не весь рынок. Скидка и сортировка используют проверенную версию/).waitFor();
  assert.deepEqual(requests[0],['true','false']);
  await first.click();const dialog=page.getByRole('dialog',{name:'Сведения об объявлении'});
  await dialog.getByText('Проверенная версия модели').waitFor();
  await dialog.getByText(/Пакетный пересчёт:/).click();
  assert.match((await dialog.locator('.offer-quote').innerText()).replace(/\s/g,''),/4000000.*6000000/);
  assert(await dialog.getByText('aaaaaaaaaa',{exact:true}).isVisible());
  assert(await dialog.getByText(/Сохранённая прежняя оценка и история/).isVisible());
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.goto(base+'?section=radar&city=moscow&archive=1');
  await page.locator('[id="radar-moscow:yandex:12348"]').waitFor();
  assert.deepEqual(requests.at(-1),['true','true']);
  assert.deepEqual(errors,[]);
  console.log('PASS',width,'canonical verified price and historical provenance, unknown rooms, stale and incoherent delta suppressed');
  await page.close();
 }
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1;});
