import { createRequire } from 'node:module';
const { chromium, webkit } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
import assert from 'node:assert/strict';
const name=process.env.BROWSER_ENGINE||'chromium';
const entry=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:3000/');
assert.ok(['127.0.0.1','localhost','[::1]'].includes(entry.hostname),'Use a local GeoEstate');
const origin=entry.origin;
const browser=await (name==='webkit'?webkit.launch():chromium.launch(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {}));
const cases=[
 ['moscow',132,'Тверской район','район Хамовники'],
 ['spb',18,'Центральный район','Приморский район'],
 ['saratov',6,'Фрунзенский район','Октябрьский район'],
];
const clean=s=>s.replace(/[\u00a0\u202f]/g,' ').replace(/\s+/g,' ').trim();
const timeout=45000;
const fixText=(s)=>s.replace('район ','').replace(' район','');
let passed=0,total=0;
console.log('ENGINE',name,browser.version());
for(const [city,n,first,second] of cases){
 for(const [width,scheme] of [[320,'light'],[390,'dark'],[1512,'light']]){
  const context=await browser.newContext({viewport:{width,height:width===320?568:width===390?844:980},colorScheme:scheme,isMobile:width<768,hasTouch:width<768,reducedMotion:'reduce'});
  const p=await context.newPage();p.setDefaultTimeout(timeout);const requests=[],fail=[];
  p.on('pageerror',e=>fail.push(e.message));p.on('request',req=>{const u=new URL(req.url());if(u.origin===origin&&u.pathname.startsWith('/api/'))requests.push([req.method(),u]);});
  await context.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  const phone=width<768;
  const state=p.locator(phone?'.map-sheet-label':'.market-status:visible');
  const openSheet=async()=>{
    const expand=p.getByRole('button',{name:'Развернуть панель карты',exact:true});
    if(await expand.isVisible()) await expand.click();
  };
  const mode=p.getByRole('group',{name:'Границы на карте'});
  const area=p.getByTestId('market-map-area').filter({visible:true});
  const comparison=p.getByTestId('market-map-compare').filter({visible:true});
  const districtSearch=p.getByRole('combobox',{name:'Поиск района'});
  const resp=(period,filter)=>p.waitForResponse(r=>{const u=new URL(r.url());return u.pathname.endsWith('/market-map/districts')&&u.searchParams.get('city')===city&&u.searchParams.get('period')===String(period)&&(!filter||filter(u.searchParams));});
  async function pick(label){
    const text=fixText(label);
    await districtSearch.fill(text);
    await p.getByRole('option',{name:new RegExp(text,'i')}).first().waitFor();
    await p.keyboard.press('ArrowDown');await p.keyboard.press('Enter');
    await area.getByRole('heading',{name:new RegExp(text,'i')}).waitFor();
    assert.ok(!(await p.locator('#market-district-name').getAttribute('aria-expanded')==='true'));
  }
  async function checkMobilePanel(drawer) {
    if(width>=768)return;
    await p.locator('.map-sheet[data-detent=middle]').waitFor();
    const map=await p.getByTestId('market-map').boundingBox();
    const sheet=await p.locator('.map-sheet').boundingBox();
    assert.ok(sheet.y-map.y>map.height*.45,'visible map strip');
    assert.ok(sheet.y+sheet.height<=p.viewportSize().height+1,'sheet stays on screen');
    for (const selector of ['.market-center[aria-label="Выбрать область в центре"]','.leaflet-control-zoom-in','.leaflet-control-zoom-out']) {
      const tappable=await p.locator(selector+':visible').evaluate(el=>{
        const {x,y,width,height}=el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(x+width/2,y+height/2));
      });
      assert.ok(tappable,selector+' covered');
    }
  }
  async function checkPair() {
    await comparison.getByText('Последнее наблюдение',{exact:true}).first().waitFor();
    for(const district of [first,second])await comparison.getByRole('heading',{name:new RegExp(fixText(district),'i')}).waitFor();
    assert.equal(await p.getByRole('combobox',{name:'Период сравнения районов'}).inputValue(),'14');
    const columns=await comparison.locator('.market-compare-column').evaluateAll(cols=>cols.map(col=>
      [...col.querySelectorAll('dd')].map(row=>Math.round(row.getBoundingClientRect().top))));
    assert.deepEqual(columns[0],columns[1]);
    assert.ok(!decodeURIComponent(p.url()).includes('osm-'));
    await checkMobilePanel(comparison);
  }
  total++;
  try{
   await p.goto(origin+'/?section=map&city='+city);
   await state.getByText(/объявл.*областей/).waitFor();await openSheet();
   assert.equal(await mode.getByRole('button',{name:'По зонам'}).getAttribute('aria-pressed'),'true');
   await p.getByRole('combobox',{name:'Поиск адреса'}).waitFor();
   const r0=resp(7);await mode.getByRole('button',{name:'Районы',exact:true}).click();
   const data=await (await r0).json();
   await state.getByText(new RegExp(n+' районов')).waitFor();
   assert.equal(data.districts.length,n);
   assert.ok(data.period_start&&data.period_end&&data.period_start<data.period_end);
   assert.ok(data.listings_count>0);
   assert.ok(data.districts.some(a=>a.median_price_per_m2>0));
   await districtSearch.fill('ненастоящий округ проверочный');
   await p.getByText('Такого района нет в списке.').waitFor();
   await p.keyboard.press('Escape');
   await p.getByText('Такого района нет в списке.').waitFor({state:'hidden'});
   await pick(first);await checkMobilePanel(area);await area.getByRole('button',{name:'Добавить к сравнению'}).click();
   await area.getByRole('button',{name:'Убрать из сравнения'}).waitFor();
   await area.getByRole('button',{name:'Закрыть сведения о районе'}).click();
   await pick(second);await area.getByRole('button',{name:'Добавить к сравнению'}).click();
   await p.getByRole('button',{name:/Сравнить районы · 2/}).click();
   await comparison.getByRole('heading',{name:'Сравнение районов'}).waitFor();
   for(const district of [first,second])await comparison.getByRole('heading',{name:new RegExp(fixText(district),'i')}).waitFor();
   assert.equal(await comparison.getByText('Последнее наблюдение',{exact:true}).count(),2);
   assert.equal(await comparison.getByText('Объявления',{exact:true}).count(),2);
   assert.match(clean(await comparison.innerText()),/Цены объявлений, не сделок/);
   assert.match(clean(await comparison.innerText()),/Один период и одни фильтры/);
   const p14=resp(14);await p.getByRole('combobox',{name:'Период сравнения районов'}).selectOption('14');
   const d14=await (await p14).json();
   assert.equal(d14.period_end,data.period_end);assert.notEqual(d14.period_start,data.period_start);
   assert.equal(new URL(p.url()).searchParams.get('period'),'14');
   await checkPair();await p.reload();await checkPair();
   if(width<768){
     await p.getByRole('button',{name:'Раскрыть панель карты полностью'}).click();
     await p.locator('.map-sheet[data-detent=full]').waitFor();
     await p.keyboard.press('Escape');
     await checkPair();
   }
   const nav=p.getByRole('navigation',{name:'Основная навигация'});
   await p.getByRole('button',{name:'Меню приложения',exact:true}).click();
   await p.getByRole('dialog',{name:'Меню приложения'}).getByRole('button',{name:'О сервисе',exact:true}).click();
   await p.waitForURL(/section=about/);await p.reload();
   await nav.getByRole('button',{name:'Карта',exact:true}).click();
   await checkPair();
   const other=city==='moscow'?'saratov':'moscow';
   const cityPicker=p.getByRole('combobox',{name:'Выбор города'});
   await cityPicker.selectOption(other);
   await p.waitForURL(new RegExp('city='+other));
   await p.getByRole('combobox',{name:'Поиск адреса'}).waitFor();
   await comparison.waitFor({state:'hidden'});
   assert.equal(await comparison.count(),0);
   await cityPicker.selectOption(city);await checkPair();
   await p.getByRole('button',{name:/^Фильтры/}).click();
   await p.keyboard.press('Escape');
   await checkPair();
   await p.getByRole('button',{name:/^Фильтры/}).click();
   const f=p.getByRole('form',{name:'Фильтры карты'});
   await f.getByLabel('Цена от, ₽').fill('99999999999');
   await f.getByLabel('Площадь от, м²').fill('499');
   await f.getByRole('combobox',{name:'Комнаты'}).selectOption('2');
   const p0=resp(14,u=>u.get('min_price')==='99999999999' && u.get('min_area')==='499' && u.get('rooms')==='2');
   await f.getByRole('button',{name:'Применить фильтры'}).click();
   const empty=await (await p0).json();assert.equal(empty.listings_count,0);
   await comparison.getByText('Нет наблюдений по текущим фильтрам.').first().waitFor();
   assert.equal(await comparison.getByText('Нет наблюдений по текущим фильтрам.').count(),2);
   assert.doesNotMatch(clean(await comparison.innerText()),/\b0 ₽|\b0%/);
   assert.equal(new URL(p.url()).searchParams.get('geography'),'districts');
   assert.ok(!decodeURIComponent(p.url()).includes('99999999999'));
   assert.ok((await p.evaluate(()=>document.documentElement.scrollWidth))<=width+1);
   await comparison.getByRole('button',{name:'Закрыть сравнение'}).click();
   await mode.getByRole('button',{name:'По зонам'}).click();
   await p.getByRole('combobox',{name:'Поиск адреса'}).waitFor();
   assert.equal(new URL(p.url()).searchParams.get('geography'),null);
   await p.goBack();await districtSearch.waitFor();
   assert.equal(new URL(p.url()).searchParams.get('geography'),'districts');
   await p.reload();await districtSearch.waitFor();await openSheet();
   assert.equal(await p.getByRole('combobox',{name:'Период сравнения районов'}).inputValue(),'14');
   await p.getByRole('button',{name:/Сравнить районы · 2/}).waitFor();
   assert.equal(await comparison.count(),0);
   await p.getByRole('button',{name:/Сравнить районы · 2/}).click();
   await comparison.waitFor();await p.keyboard.press('Escape');
   await p.waitForFunction(()=>document.activeElement?.textContent?.includes('Сравнить районы'));
   assert.ok(!requests.some(([m])=>m==='POST'));
   assert.ok(!requests.some(([,u])=>u.pathname.includes('/areas/osm-')));
   assert.deepEqual(fail,[]);
   console.log('PASS',city,width,scheme,'geometry',n,'data',data.listings_count,'same-window compare/filter/Back/reload and H3');passed++;
  }catch(e){console.log('FAIL',city,width,String(e?.stack??e).split('\n').slice(0,12).join('\n'));console.log('TRACE',p.url(),clean((await p.locator('main').innerText().catch(()=>''))).slice(0,1150),requests.slice(-12).map(v=>v[1].pathname+v[1].search));process.exitCode=1;}
  finally{await context.close();}
 }
}
console.log('DISTRICTS',passed,total);await browser.close();
