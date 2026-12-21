const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright'),fs=require('fs'),assert=require('node:assert/strict')
const dir=process.argv[2]||require('path').resolve('dist'),out=process.env.GEOESTATE_SCREENSHOTS||require('fs').mkdtempSync(require('path').join(require('os').tmpdir(),'geoestate-backup-test-'))
;(async()=>{
 const b=await chromium.launch({headless:true,...(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})})
 try{
 const c=await b.newContext({viewport:{width:390,height:844},acceptDownloads:true});
 await c.route('**/*',async r=>{
  const u=new URL(r.request().url()),path=u.pathname;
  if(u.hostname!=='test.geoestate.invalid')return r.abort();
  if(path==='/health')return r.fulfill({json:{status:'ok',model_loaded:true}});
  if(path.startsWith('/api/'))return r.fulfill({json:{}});
  const file=dir+(path==='/'?'/index.html':path); if(!fs.existsSync(file))return r.fulfill({status:404});
  const contentType=path==='/'?'text/html':({js:'application/javascript',css:'text/css',svg:'image/svg+xml',webp:'image/webp',png:'image/png',json:'application/json'})[path.split('.').pop()]||'application/octet-stream';
  return r.fulfill({body:fs.readFileSync(file),contentType});
 });
 const p=await c.newPage();const errors=[];p.on('pageerror',e=>errors.push(e.message));
 const http='http://test.geoestate.invalid/?city=saratov',https='https://test.geoestate.invalid/?city=saratov';
 const input={city:'saratov',rooms:2,area_total:42,latitude:51.53,longitude:46.03,area_kitchen:10,is_apartments:false};
 const estimate={label:'Саратов, Контрольная, 1',savedAt:1700000000000,input,prediction:{predicted_price:4500000,predicted_price_per_m2:107000,confidence_interval:{lower_bound:4000000,upper_bound:5000000,confidence_level_pct:90},model_version:'sample',calculation_id:'test'},explanation:null}
 const favorite={offer_id:'12345',city:'saratov',source:'yandex',address:'Саратов, Контрольная улица, 1',rooms:2,area_total:42,floor:3,floors_total:9,actual_price:4300000,predicted_price:4700000,undervalued_pct:8.5,anomaly_z_score:-1,h3_res8:'x',dist_metro_m:-1,urban_quality_index:1,latitude:51.53,longitude:46.03,url:'https://realty.yandex.ru/offer/12345/',is_closed:false,price_observed_at:'2026-12-19T13:00:00Z',snapshot_status:'observed'};
 await p.goto(http,{waitUntil:'domcontentloaded'});
 await p.evaluate(({estimate,favorite,input})=>{
  localStorage.setItem('geoestate-estimate-history-v1',JSON.stringify([estimate]));
  localStorage.setItem('geoestate-manual-drafts-v1',JSON.stringify({saratov:{input,label:'Саратов, Контрольная, 1',query:'Саратов, Контрольная, 1',hasPoint:true,price:4200000}}));
  localStorage.setItem('geoestate-favorite-offers-v1',JSON.stringify([{key:'saratov:yandex:12345',savedAt:1700000000000,offer:favorite}]));
  localStorage.setItem('geoestate-theme','dark');localStorage.setItem('secret-token','DO-NOT-EXPORT');sessionStorage.setItem('secret-session','DO-NOT-EXPORT');
 },{estimate,favorite,input});await p.reload();
 await p.getByRole('button',{name:'Меню приложения'}).click();const download=p.waitForEvent('download');await p.getByRole('button',{name:'Скачать копию'}).click();const file=out+'/backup-transfer.json';await (await download).saveAs(file);const contents=fs.readFileSync(file,'utf8');const json=JSON.parse(contents);assert.equal(json.version,1);assert(!contents.includes('DO-NOT-EXPORT'));assert.equal(json.data.offers.length,1);assert.equal(json.data.history.length,1);
 console.log('HTTP exported actual UI, whitelisted keys',Object.keys(json.data));
 await p.goto(https);await p.evaluate(({estimate})=>{
  localStorage.setItem('geoestate-estimate-history-v1',JSON.stringify([{...estimate,label:'Саратов, Уже сохранено',savedAt:1700000000001}]));
  localStorage.setItem('geoestate-theme','light');
 },{estimate});await p.reload();
 await p.getByRole('button',{name:'Меню приложения'}).click();await p.locator('#local-backup-file').setInputFiles(file);await p.getByRole('button',{name:'Добавить записи'}).click();await p.getByText(/Добавлено: объявлений 1/).waitFor();
 const snapshot=await p.evaluate(()=>({history:JSON.parse(localStorage.getItem('geoestate-estimate-history-v1')),offers:JSON.parse(localStorage.getItem('geoestate-favorite-offers-v1')),drafts:JSON.parse(localStorage.getItem('geoestate-manual-drafts-v1')),theme:localStorage.getItem('geoestate-theme')}));
 assert.equal(snapshot.history.length,2);assert.equal(snapshot.history[0].label,'Саратов, Уже сохранено');assert.equal(snapshot.offers.length,1);assert.equal(snapshot.drafts.saratov.input.is_apartments,false);assert.equal(snapshot.theme,'light');
 await p.getByRole('button',{name:'Обновить страницу'}).click();await p.getByRole('button',{name:'Меню приложения'}).click();await p.locator('#local-backup-file').setInputFiles(file);await p.getByRole('button',{name:'Добавить записи'}).click();await p.getByText(/Добавлено: объявлений 0, оценок 0, истории 0/).waitFor();
 const newSnapshot=await p.evaluate(()=>JSON.parse(localStorage.getItem('geoestate-estimate-history-v1')));assert.deepEqual(newSnapshot,snapshot.history);
 await p.locator('#local-backup-file').setInputFiles({name:'invalid.json',mimeType:'application/json',buffer:Buffer.from('{"format":"GeoEstate-local-backup","version":2}')});await p.getByRole('button',{name:'Добавить записи'}).click();await p.getByText(/Это не резервная копия/).waitFor();assert.deepEqual(await p.evaluate(()=>JSON.parse(localStorage.getItem('geoestate-estimate-history-v1'))),snapshot.history);
 console.log('HTTPS origin import; existing history/theme preserved; reimport idempotent, wrong format rejected; page errors',errors);assert.deepEqual(errors,[]);
 await p.screenshot({path:out+'/backup-import.png'})
 }finally{await b.close()}
})()
