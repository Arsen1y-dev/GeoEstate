const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const { installMapRoutes, measureMapInBrowser } = require('./market-map-fake-server.cjs');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:39874/');
assert(['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname), 'Local app only');
const name = process.env.BROWSER_ENGINE || 'chromium';
const testcases = [];
const equal = (a,b,message) => assert.equal(a,b,message);
const cases = (title, options, test) => testcases.push({ title, options, test });
const visibleRole = (page, role, name) => page.getByRole(role,{name,exact:true});
const mobile = {viewport:{width:375,height:667},isMobile:true,hasTouch:true};
const landscape = {viewport:{width:568,height:320},isMobile:true,hasTouch:true};
const marketURL = 'section=map&city=saratov';
const districtsURL = marketURL+'&geography=districts';
const root = page => page.locator('.market-canvas');
const sheet = page => page.locator('.map-sheet');
const handle = page => page.locator('.map-sheet-handle');
const content = page => page.locator('.map-sheet-content');
const district = async (page, part) => {
  const address = visibleRole(page,'combobox','Поиск района');
  await address.fill(part);
  await page.getByRole('option',{name:new RegExp(part,'i')}).first().waitFor();
  await address.press('ArrowDown'); await address.press('Enter');
  await page.getByTestId('market-map-area').getByRole('heading',{name:new RegExp(part,'i')}).waitFor();
};
const at = async (page, detent) => {
  await page.locator(`.map-sheet[data-detent="${detent}"]`).waitFor();
  equal(await handle(page).getAttribute('aria-expanded'),String(detent!=='peek'));
};
const hit = async (el) => el.evaluate(e=>{
  const r=e.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && e.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
});
const load = async (page, parameters = marketURL) => {
  await page.goto(new URL('?' + parameters,base).href);
  await page.getByTestId('market-map').waitFor();
};
const addDistrict = page => visibleRole(page,'button','Добавить к сравнению').click();
const mapFetches = requests => requests.filter(u=>u.pathname.startsWith('/api/') && u.pathname.includes('market-map')).length;

for (const colorScheme of ['light','dark']) for (const viewport of [{width:320,height:568},{width:390,height:844},{width:1440,height:900},{width:568,height:320}]) {
  cases(`Legend and fill ${viewport.width} × ${viewport.height} ${colorScheme}`, {viewport,colorScheme,isMobile:viewport.width<700,hasTouch:viewport.width<700}, async (p,{calls})=>{
    for (const districts of [false,true]) {
      await load(p,districts?districtsURL:marketURL);
      const legend=visibleRole(p,'button','Легенда карты');
      await legend.waitFor();
      const shape=p.locator('.market-shape'+(districts?'.market-district':'.market-cell')).first();
      await shape.waitFor();
      const opacity=await shape.evaluate(e=>Number(getComputedStyle(e).fillOpacity));
      assert(opacity<=(colorScheme==='dark'?.35:.7) && opacity>=(colorScheme==='dark'?.29:.6), `Unexpected fill opacity: ${opacity}`);
      if (viewport.width<700) await at(p,'peek');
      else await visibleRole(p,'button','Свернуть настройки карты').click();
      assert(await hit(legend),'Legend must be reachable when inspector is collapsed');
      assert(await legend.evaluate(e=>{ const r=e.getBoundingClientRect();return r.width>=43.9 && r.height>=43.9; }),'Legend tap target');
      const count=mapFetches(calls);
      await legend.focus(); await legend.press('Enter');
      const region=p.getByRole('region',{name:'Легенда карты',exact:true});
      await region.waitFor();
      assert.equal(await legend.getAttribute('aria-expanded'),'true');
      assert(await hit(region.getByRole('button',{name:'Закрыть легенду'})),'Legend close must be reachable');
      const rect=await region.boundingBox();
      assert(rect.x>=0 && rect.x+rect.width<=viewport.width+.5 && rect.y>=0 && rect.y+rect.height<=viewport.height+.5,JSON.stringify(rect));
      assert(await region.locator('.market-swatch').count()>0);
      assert(await region.getByRole('button',{name:'Закрыть легенду'}).evaluate(e=>document.activeElement===e),'Focus enters the legend');
      const ratios=await region.evaluate(el=>{
        const luminance=s=>s.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
        const b=luminance(getComputedStyle(el).backgroundColor);
        return [...el.querySelectorAll('h2,.market-muted,.market-swatch,a')].map(e=>{
          const f=luminance(getComputedStyle(e).color);
          return (Math.max(f,b)+.05)/(Math.min(f,b)+.05);
        });
      });
      assert(ratios.every(value=>value>=4.5),JSON.stringify(ratios));
      assert(await p.locator('.map-sheet').evaluate(e=>getComputedStyle(e).transitionDuration==='0s'),'Reduced motion');

      if (process.env.EVIDENCE_OUT) {
        const fs=require('node:fs');fs.mkdirSync(process.env.EVIDENCE_OUT,{recursive:true});
        await p.screenshot({path:process.env.EVIDENCE_OUT+`/${name}-${colorScheme}-${viewport.width}x${viewport.height}-${districts?'districts':'zones'}-legend.png`,animations:'disabled'});
      }
      await p.keyboard.press('Escape');
      await region.waitFor({state:'hidden'});
      assert.equal(await legend.getAttribute('aria-expanded'),'false');
      assert(await legend.evaluate(e=>document.activeElement===e),'Escape restores focus');
      if (viewport.width<700) await at(p,'peek');
      equal(mapFetches(calls),count);
      if (process.env.EVIDENCE_OUT) await p.screenshot({path:process.env.EVIDENCE_OUT+`/${name}-${colorScheme}-${viewport.width}x${viewport.height}-${districts?'districts':'zones'}-map.png`,animations:'disabled'});
    }
  });
}

cases('empty map does not offer a fictitious color range', {...mobile,fixture:{emptyZones:true}}, async p => {
  await load(p);
  const legend=visibleRole(p,'button','Легенда карты');
  await legend.waitFor();
  await legend.click();
  const region=p.getByRole('region',{name:'Легенда карты',exact:true});
  await region.getByText('Нет зон с данными по выбранным фильтрам.').waitFor();
  equal(await region.locator('.market-swatch').count(),0);
  await p.getByRole('button',{name:'Закрыть легенду'}).click();
  await region.waitFor({state:'hidden'});
  await at(p,'peek');
});
cases('mobile sheet is openable and movable without requests or URL edits', mobile, async (p,{calls}) => {
  await load(p,districtsURL);
  await p.getByText(/30 объявл.*6 районов/).filter({visible:true}).waitFor();
  await at(p,'peek');
  const original = p.url(), count = mapFetches(calls);
  const collapsed = await sheet(p).boundingBox();
  await handle(p).press('ArrowUp');
  await at(p,'middle');
  const medium = await sheet(p).boundingBox();
  const map = await p.getByTestId('market-map').boundingBox();
  assert(medium.height/map.height >= .35 && medium.height/map.height <= .45);
  await visibleRole(p,'button','Раскрыть панель карты полностью').click();
  await at(p,'full');
  const full = await sheet(p).boundingBox();
  const search = await visibleRole(p,'combobox','Поиск района').boundingBox();
  assert(full.height/map.height >= .85 && full.height/map.height <= .9);
  assert(full.y >= search.y + search.height, 'Expanded sheet does not overlap search');
  await p.keyboard.press('Escape'); await at(p,'middle');
  await handle(p).press('Home'); await at(p,'peek');
  equal((await sheet(p).boundingBox()).height,collapsed.height);
  const r=await handle(p).boundingBox();
  const x=r.x+r.width/2,y=r.y+r.height/2;
  await p.mouse.move(x,y); await p.mouse.down();
  await p.mouse.move(x,y-155,{steps:6});
  assert((await sheet(p).boundingBox()).height > collapsed.height+100, 'Sheet follows the pointer before release');
  await p.waitForTimeout(150);
  await p.mouse.up(); await at(p,'middle');
  // A cancelled gesture restores the same detent and clears transient height.
  const a=await handle(p).boundingBox();
  await p.mouse.move(a.x+a.width/2,a.y+a.height/2); await p.mouse.down();
  await p.mouse.move(a.x+a.width/2,a.y+80,{steps:4});
  await p.evaluate(()=>document.querySelector('.map-sheet-handle').dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerId:1})));
  await p.mouse.up(); await at(p,'middle');
  await p.mouse.move(275,230); await p.mouse.down(); await p.mouse.move(200,160,{steps:8}); await p.mouse.up();
  await at(p,'peek');
  equal(p.url(),original);
  equal(mapFetches(calls),count);
});

if (name==='chromium') cases('touch input moves the sheet; two fingers zoom Leaflet without zooming the page', mobile, async p => {
  await load(p);
  await p.locator('.leaflet-tile-loaded[src*="/12/"]').first().waitFor();
  const session=await p.context().newCDPSession(p);
  const touch=(type,touchPoints)=>session.send('Input.dispatchTouchEvent',{type,touchPoints});
  const box=await handle(p).boundingBox();
  const x=Math.round(box.x+box.width/2), y=Math.round(box.y+box.height/2);
  await touch('touchStart',[{x,y,id:0}]);
  for(let d=20;d<=150;d+=26) await touch('touchMove',[{x,y:y-d,id:0}]);
  await p.waitForFunction(()=>document.querySelector('.map-sheet').getBoundingClientRect().height>170);
  await p.waitForTimeout(140);
  await touch('touchEnd',[]); await at(p,'middle');
  await handle(p).press('Home'); await at(p,'peek');
  const scale=await p.evaluate(()=>visualViewport.scale);
  const points=d=>[{x:190-d,y:262,id:0},{x:190+d,y:262,id:1}];
  await touch('touchStart',points(25));
  for (const d of [35,48,60,76,92]) await touch('touchMove',points(d));
  await touch('touchEnd',[]);
  await p.locator('.leaflet-tile-loaded:is([src*="/13/"],[src*="/14/"])').first().waitFor();
  equal(await p.evaluate(()=>visualViewport.scale),scale);
});

cases('closing a district panel does not steal focus from a newly focused search', mobile, async p => {
  await load(p,districtsURL);
  await district(p,'Первый проверочный'); await at(p,'middle');
  const focus = await p.evaluate(async () => {
    const close = document.querySelector('[aria-label="Закрыть сведения о районе"]');
    const search = document.querySelector('#market-district-name');
    close.focus();
    close.click();
    search.focus();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    return {
      search: document.activeElement === search,
      active: document.activeElement?.className,
      expanded: search.getAttribute('aria-expanded'),
    };
  });
  assert(focus.search && focus.expanded === 'true', JSON.stringify(focus));
  await at(p,'peek');
  await district(p,'Второй проверочный'); await at(p,'middle');
  await visibleRole(p,'button','Закрыть сведения о районе').click();
  await at(p,'peek');
  await p.waitForFunction(()=>document.activeElement?.classList.contains('map-sheet-handle'));
});
cases('a district stays exposed, filters are private and a pair comes back after reload', mobile, async (p,{calls}) => {
  await load(p,districtsURL);
  await district(p,'Первый проверочный'); await at(p,'middle');
  await p.waitForFunction(()=>{
    const area=document.querySelector('path[data-district-id="osm-1"]')?.getBoundingClientRect();
    const pane=document.querySelector('.map-sheet')?.getBoundingClientRect();
    return area && pane && area.height>10 && area.top+area.height/2 < pane.top-4;
  });
  await visibleRole(p,'button','Раскрыть панель карты полностью').click();
  await p.waitForFunction(()=>{
    const area=document.querySelector('path[data-district-id="osm-1"]')?.getBoundingClientRect();
    return area && document.elementFromPoint(area.left+area.width/2, area.top+area.height/2)?.closest('.market-map');
  });
  await p.keyboard.press('Escape'); await at(p,'middle');
  await addDistrict(p);
  await visibleRole(p,'button','Закрыть сведения о районе').click();
  await at(p,'peek');
  await district(p,'Второй проверочный'); await addDistrict(p);
  await p.getByRole('button',{name:/Сравнить районы.*2/}).click();
  await p.getByTestId('market-map-compare').getByRole('heading',{name:/Второй проверочный/}).waitFor();
  await p.getByTestId('market-map-compare').getByRole('heading',{name:/Первый проверочный/}).waitFor();
  await visibleRole(p,'combobox','Период сравнения районов').selectOption('14');
  await p.reload(); await at(p,'middle');
  await p.getByTestId('market-map-compare').getByRole('heading',{name:/Первый проверочный/}).waitFor();
  equal(await visibleRole(p,'combobox','Период сравнения районов').inputValue(),'14');
  await visibleRole(p,'button','Фильтры').click(); await at(p,'full');
  await p.getByRole('form',{name:'Фильтры карты'}).getByLabel('Цена от, ₽').fill('2000000');
  await visibleRole(p,'button','Применить фильтры').click(); await at(p,'middle');
  await p.waitForFunction(()=>new URL(location.href).searchParams.get('period')==='14');
  assert(!p.url().includes('2000000'));
  assert(calls.some(u=>u.pathname.endsWith('/districts')&&u.searchParams.get('min_price')==='2000000'));
  await p.keyboard.press('Escape'); await p.getByTestId('market-map-compare').waitFor({state:'hidden'});
  assert(await hit(visibleRole(p,'link','OpenStreetMap contributors')));
});

cases('short landscape fullscreen keeps both zoom controls, Exit and credit reachable', landscape, async p => {
  await load(p);
  await p.addStyleTag({ content: ':root { --safe-left: 43px; --safe-right: 42px; --safe-bottom: 20px; }' });
  await p.getByText(/17 объявл.*Зон: 1/).filter({visible:true}).waitFor();
  const coverage = await p.evaluate(measureMapInBrowser);
  // A 2pp margin above the 70% acceptance floor accommodates different
  // attribution font metrics without shrinking any touch target.
  assert(coverage.freeMapPct >= 72, JSON.stringify(coverage));
  console.log(`COVERAGE short landscape with safe area: ${coverage.freeMapPct}%`);
  for (const control of [handle(p), visibleRole(p,'button','Фильтры'), visibleRole(p,'button','Легенда карты')]) {
    assert(await hit(control),'Collapsed sheet control is clipped');
    assert(await control.evaluate(e=>{
      const r=e.getBoundingClientRect();
      return r.width>=43.9 && r.height>=43.9;
    }),'Collapsed sheet target must remain at least 44px');
  }
  assert(await p.locator('.market-search input').evaluate(input => {
    const field=input.getBoundingClientRect(), panel=input.closest('.market-search').getBoundingClientRect();
    return field.left >= panel.left - .5 && field.right <= panel.right + .5 && field.height >= 43.9;
  }), 'Cold map address field must stay inside its control panel');
  await visibleRole(p,'button','На весь экран').click();
  assert(await root(p).getAttribute('data-fullscreen')==='true');
  await p.getByRole('navigation',{name:'Основная навигация'}).waitFor({state:'hidden'});
  await handle(p).press('End'); await at(p,'full');
  for(const el of [p.locator('.leaflet-control-zoom-in'),p.locator('.leaflet-control-zoom-out'),
    visibleRole(p,'button','Выйти из полноэкранного режима'),visibleRole(p,'link','OpenStreetMap contributors')]) assert(await hit(el),'Covered map control');
  await handle(p).press('Escape'); await at(p,'middle');
  await handle(p).press('Escape'); await at(p,'peek');
  const collapsedHeight=(await sheet(p).boundingBox()).height;
  assert(collapsedHeight>=51.9 && collapsedHeight<=52.1,'Landscape peek sizing must stay in sync');
  await handle(p).press('Escape');
  assert(await root(p).getAttribute('data-fullscreen')==='false');
  await p.getByRole('navigation',{name:'Основная навигация'}).waitFor();
});

cases('desktop comparison remains visible when settings collapse', {viewport:{width:3440,height:1050}}, async p => {
  await load(p,districtsURL);
  await district(p,'Первый проверочный'); await addDistrict(p);
  await district(p,'Второй проверочный'); await addDistrict(p);
  await p.getByRole('button',{name:/Сравнить районы.*2/}).click();
  const pair=p.getByTestId('market-map-compare');
  await pair.getByRole('heading',{name:/Первый проверочный/}).waitFor();
  await pair.getByRole('heading',{name:/Второй проверочный/}).waitFor();
  await visibleRole(p,'button','Свернуть настройки карты').click();
  await p.getByRole('group',{name:'Границы на карте'}).waitFor({state:'hidden'});
  await pair.getByRole('heading',{name:/Второй проверочный/}).waitFor();
  const left=await p.locator('.market-settings').boundingBox(),right=await pair.boundingBox();
  assert(left.x>=1000 && right.x>left.x+left.width);
  await visibleRole(p,'button','Развернуть настройки карты').click();
  await visibleRole(p,'button','По зонам').waitFor();
});

cases('Engels street-only map keeps archive, no unsupported boundary mode', mobile, async(p,{calls})=>{
  await load(p,'section=map&city=engels&geography=districts');
  await at(p,'peek');
  equal(await visibleRole(p,'button','Районы').count(),0);
  await handle(p).press('ArrowUp');
  await visibleRole(p,'button','Открыть архив цен').click();
  await p.waitForURL(/section=analytics/);
  assert(!calls.some(u=>u.searchParams.get('city')==='engels'&&u.pathname.includes('district')));
});

cases('future Engels mapped observations still have no invented districts', {...mobile,fixture:{engelsMarket:true}}, async(p,{calls})=>{
  await load(p,'section=map&city=engels&geography=districts');
  await p.getByText(/17 объявл.*Зон: 1/).filter({visible:true}).waitFor();
  await handle(p).press('ArrowUp');
  equal(await visibleRole(p,'button','Районы').count(),0);
  assert(calls.some(u=>u.searchParams.get('city')==='engels'&&u.pathname.endsWith('/layers')));
  assert(!calls.some(u=>u.searchParams.get('city')==='engels'&&u.pathname.includes('district')));
});

cases('return from another tab keeps Leaflet drawn and mobile zoom targets', mobile, async p=>{
  await load(p);
  const tile=p.locator('.leaflet-tile-loaded').first();
  await tile.waitFor();
  await visibleRole(p,'button','Радар').click(); await p.waitForURL(/section=radar/);
  await visibleRole(p,'button','Карта').click(); await tile.waitFor();
  equal(await p.getByTestId('market-map').evaluate(e=>e.clientWidth),375);
  assert(await hit(p.locator('.leaflet-control-zoom-in')));
  const metrics=await p.evaluate(measureMapInBrowser);assert(metrics.freeMapPct>=70);
});

(async()=>{
  const browser=await pw[name].launch(name==='chromium'&&process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{});
  let errors=0;
  try {
    for (const {title,options,test} of testcases) {
      const {fixture,...contextOptions}=options;
      const context=await browser.newContext({reducedMotion:'reduce',colorScheme:'dark',...contextOptions});
      const page=await context.newPage();page.setDefaultTimeout(8500);
      const pageErrors=[];page.on('pageerror',e=>pageErrors.push(e.message));
      const routes=await installMapRoutes(page,base,fixture);
      try {await test(page,routes);assert.deepEqual(pageErrors,[]);assert.deepEqual(routes.unexpected,[]);console.log('PASS',title);}
      catch(e){errors++;console.error('FAIL',title,e.stack);console.error('TRACE',page.url(),(await page.locator('.market-canvas:visible').innerText().catch(()=>'' )).slice(0,950));}
      finally{await context.close();}
    }
  } finally{await browser.close();}
  console.log(name,testcases.length-errors,'/',testcases.length);
  process.exitCode=errors?1:0;
})().catch(e=>{console.error(e);process.exitCode=1;});
