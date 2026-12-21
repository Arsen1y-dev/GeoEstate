/*
 * Local navigation acceptance; no real backend, analytics, posts or tile fetches.
 * GEOESTATE_HTTP=http://127.0.0.1:4173/ PLAYWRIGHT_MODULE=/path/to/playwright
 * [BROWSER_ENGINE=webkit] [GEOESTATE_SCREENSHOTS=dir] node scripts/navigation-validation.cjs
 */
const assert = require('node:assert/strict');
const pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:4173/');
if (!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw Error('Local app only');
const engine = process.env.BROWSER_ENGINE || 'chromium';
const primary = ['Оценка','Карта','Радар','Аналитика','Избранное'];
const dimensions = [
  [320,568],[360,640],[360,800],[375,667],[375,812],[390,844],[393,852],
  [402,874],[412,915],[414,896],[428,926],[430,932],[440,956],
  [568,320],[667,375],[844,390],[874,402],[956,440],[561,790],[681,840],[767,1000],
  [768,1024],[810,1080],[820,1180],[834,1194],[900,752],[979,660],[980,700],
  [1024,1366],[1024,768],[1180,820],[1366,1024],[1280,720],[1366,768],[1440,900],
  [1512,982],[1680,1050],[1920,1080],[2560,1440],[3440,1440],[3840,2160]
];

function geometry() {
  const box = e => e.getBoundingClientRect();
  const header = box(document.querySelector('.app-bar'));
  const nav = document.querySelector('nav[aria-label="Основная навигация"]');
  const controls = [...document.querySelectorAll('.app-bar button,.app-bar select,nav button')].filter(e => e.offsetWidth);
  const city = document.querySelector('.city-control span'), logo = document.querySelector('.app-identity');
  const issues = [];
  if (document.documentElement.scrollWidth > document.documentElement.clientWidth) issues.push('horizontal overflow');
  if (city.scrollWidth > city.clientWidth + 1) issues.push('clipped city');
  if (box(logo).right > box(city).left - 1) issues.push('logo overlaps city');
  for (const el of controls) {
    const b = box(el);
    const label = el.innerText || el.getAttribute('aria-label');
    if (b.height < 43.9 || b.width < 43.9) issues.push('small target ' + label);
    if (b.left < -1 || b.right > innerWidth + 1 || b.top < -1 || b.bottom > innerHeight + 1) issues.push('outside ' + label);
    if (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1) issues.push('clipped control ' + label);
    if (!el.contains(document.elementFromPoint(b.x + b.width/2,b.y + b.height/2))) issues.push('obscured ' + label);
    for (const target of controls) {
      if (el === target) continue;
      const t = box(target);
      if (Math.min(b.right, t.right) > Math.max(b.left,t.left)+1 && Math.min(b.bottom,t.bottom)>Math.max(b.top,t.top)+1) {
        issues.push('overlap ' + label + ' / ' + target.innerText);
      }
    }
  }
  return { width:innerWidth, height:innerHeight, toolbar:header.height, dock:box(nav).height, bottom:box(nav).bottom,
    active:nav.querySelector('[aria-current=page]')?.innerText.trim(),
    tabs:[...nav.querySelectorAll('button')].filter(el=>el.offsetWidth).map(e=>e.textContent.trim()), issues };
}

(async()=>{
 const browser=await pw[engine].launch({headless:true,...(engine==='chromium' && process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE}:{})});
 try {
  const page=await browser.newPage({viewport:{width:320,height:568},hasTouch:true,isMobile:engine!=='firefox',reducedMotion:'reduce',colorScheme:'light'});
  page.setDefaultTimeout(7500);
  const errors = [], writes = [], unexpected = [];
  page.on('pageerror',err=>errors.push(err.message));
  page.on('console',m=>{ if(m.type()==='error')errors.push(m.text()); });
  await page.route('**/*',route=>{
    const req=route.request(), url=new URL(req.url()), path=url.pathname;
    if(req.method()!=='GET'){writes.push(path);return route.abort();}
    if(url.hostname==='tile.openstreetmap.org') return route.fulfill({ contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>' });
    if(url.origin!==base.origin){unexpected.push(url.origin);return route.abort();}
    const city=url.searchParams.get('city');
    if(path==='/health')return route.fulfill({json:{status:'healthy',model_loaded:true}});
    if(path.endsWith('/model-info'))return route.fulfill({json:city?{city}:{cities:{}}});
    if(path.endsWith('/market-map/layers')) return route.fulfill({json:{type:'FeatureCollection',city,features:[],listings_count:0}});
    if(path.endsWith('/offer-radar'))return route.fulfill({json:{city,items:[]}});
    if(path.endsWith('/market-analytics'))return route.fulfill({json:{period:30,selected:null,cities:[]}});
    if(path.startsWith('/api/')){unexpected.push(path);return route.abort();}
    return route.continue();
  });
  const nav=page.getByRole('navigation',{name:'Основная навигация'});
  const section=name=>nav.getByRole('button',{name,exact:true});
  const gap=()=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))));
  const tap=async(label,tab)=>{
    // A real coordinate tap avoids Playwright scrolling sticky elements into view before the click.
    const b=await section(label).boundingBox();assert(b,label+' missing');
    await page.touchscreen.tap(b.x+b.width/2,b.y+b.height/2);
    await page.waitForURL(u=>u.searchParams.get('section')===tab);await gap();
  };
  const picture=async name=>{
    if(process.env.GEOESTATE_SCREENSHOTS) await page.screenshot({path:process.env.GEOESTATE_SCREENSHOTS+'/navigation-'+engine+'-'+name+'.png'});
  };
  const choose=async city=>{
    await page.getByRole('combobox',{name:'Выбор города'}).selectOption(city);
    await page.waitForURL(u=>u.searchParams.get('city')===city);await gap();
  };

  await page.goto(new URL('/?section=assessment&city=spb&address=private#fake',base).href);
  await page.locator('#calc-area').waitFor();
  assert.equal(new URL(page.url()).search,'?section=assessment&city=spb');
  assert.equal(new URL(page.url()).hash,'');
  assert.equal(await nav.count(),1);
  assert.equal(await page.locator('#city-selector option').count(),4);
  for(const [width,height] of dimensions) {
    await page.setViewportSize({width,height});await gap();
    const m=await page.evaluate(geometry);
    assert.deepEqual(m.issues,[], JSON.stringify(m));
    assert.deepEqual(m.tabs.slice(0,5),primary);
    assert.equal(m.active,'Оценка');
    if(width<768 || height<=440 && width<=956) {
      assert.deepEqual(m.tabs,primary);
      assert(m.toolbar<=62 && m.bottom>height-36,JSON.stringify(m));
    } else assert(m.bottom<=m.toolbar+1,JSON.stringify(m));
    if([320,402,874,768,1512,3440].includes(width)) await picture(width+'x'+height);
  }
  console.log('PASS '+engine+': '+dimensions.length+' widths, rotation, single nav, five stable mobile labels, 44px targets, no clipping');

  for (const [width,height] of [[320,568],[375,667],[402,874],[874,402],[768,1024],[980,700],[1280,720],[1512,982]]) {
    await page.setViewportSize({width,height});
    for (const px of [20,24,32]) {
      await page.evaluate(n=>document.documentElement.style.fontSize=n+'px',px);await gap();
      const m = await page.evaluate(geometry);
      assert.deepEqual(m.issues,[], JSON.stringify({px,...m}));
    }
  }
  await page.evaluate(()=>document.documentElement.style.removeProperty('font-size'));
  console.log('PASS '+engine+': 24 enlarged root type layouts, 125/150/200%');

  await page.setViewportSize({width:320,height:568});await gap();
  await page.locator('#calc-area').fill('59');await page.locator('#calc-area').blur();
  const scroll=async y=>{await page.evaluate(n=>window.scrollTo(0,n),y);await gap();};
  const expectY=async y=>page.waitForFunction(n=>Math.abs(window.scrollY-n)<2,y);
  await scroll(180);await expectY(180);
  await tap('Радар','radar');
  await page.locator('#anomaly-search').fill('предпочтение');await page.locator('#anomaly-search').blur();
  await tap('Оценка','assessment');await expectY(180);
  assert.equal(await page.locator('#calc-area').inputValue(),'59');
  const count=await page.evaluate(()=>history.length);await tap('Оценка','assessment');await expectY(0);
  assert.equal(await page.evaluate(()=>history.length),count);
  await scroll(85);await page.goBack();await page.locator('#anomaly-search:visible').waitFor();
  assert.equal(await page.locator('#anomaly-search').inputValue(),'предпочтение');
  assert.equal(new URL(page.url()).search,'?section=radar&city=spb');
  await page.goBack();await page.locator('#calc-area:visible').waitFor();await expectY(180);
  await page.goForward();await page.locator('#anomaly-search:visible').waitFor();
  await page.goForward();await page.locator('#calc-area:visible').waitFor();await expectY(85);
  await choose('moscow');await page.locator('#calc-area').fill('44');
  await choose('saratov');await choose('engels');await page.getByTestId('engels-overview').waitFor();
  await choose('spb');assert.equal(await page.locator('#calc-area').inputValue(),'59');
  await choose('moscow');assert.equal(await page.locator('#calc-area').inputValue(),'44');
  console.log('PASS '+engine+': separate positions by tab and history entry, repeat tap, Back/Forward, drafts in four cities');

  const menuButton=page.getByRole('button',{name:'Меню приложения',exact:true});
  const menu=page.getByRole('dialog',{name:'Меню приложения'});
  await menuButton.click();await menu.waitFor();await picture('menu-light');
  assert(await menu.getByRole('status').isVisible());
  for(const key of ['Shift+Tab','Tab','Tab']) {
    await page.keyboard.press(key);assert(await menu.evaluate(el=>el.contains(document.activeElement)));
  }
  await page.keyboard.press('Escape');await menu.waitFor({state:'hidden'});
  assert(await menuButton.evaluate(el=>el===document.activeElement));
  const dark=async value=>page.waitForFunction(value=>document.documentElement.classList.contains('dark')===value,value);
  await page.emulateMedia({colorScheme:'dark'});await dark(true);
  await menuButton.click();await menu.getByText('Светлая',{exact:true}).click();await dark(false);
  await page.reload();await menuButton.waitFor();await dark(false);
  await menuButton.click();await menu.getByText('Тёмная',{exact:true}).click();await dark(true);
  await page.emulateMedia({colorScheme:'light'});await gap();await dark(true);await picture('menu-dark');
  await menu.getByText('Системная',{exact:true}).click();await dark(false);
  await menu.getByRole('button',{name:'О сервисе',exact:true}).click();
  await page.waitForURL(u=>u.searchParams.get('section')==='about');
  await menu.waitFor({state:'hidden'});await page.getByRole('heading',{level:1}).waitFor();
  await page.getByRole('navigation',{name:'Основная навигация'}).getByRole('button',{name:'Карта',exact:true}).click();
  await page.getByRole('button',{name:'На весь экран'}).click();await nav.waitFor({state:'hidden'});
  const exit=page.getByRole('button',{name:'Выйти из полноэкранного режима'});await exit.waitFor();
  await page.setViewportSize({width:874,height:402});await gap();
  assert(await exit.isVisible());assert(!await nav.isVisible());
  await page.keyboard.press('Escape');await nav.waitFor();await gap();
  const map=await page.locator('.market-canvas:visible').boundingBox(),dock=await nav.boundingBox();
  assert(map.y+map.height<=dock.y+1,JSON.stringify({map,dock}));
  // A cutout can resize the header's border box without changing its content.
  await page.setViewportSize({width:320,height:568});await gap();
  await page.evaluate(()=>{
    document.documentElement.style.setProperty('--safe-top','47px');
    document.documentElement.style.setProperty('--safe-bottom','34px');
  });await gap();
  const canvas=await page.locator('.market-canvas:visible').boundingBox(),bar=await nav.boundingBox();
  assert(canvas.y+canvas.height<=bar.y+1 && bar.y+bar.height<=534,JSON.stringify({canvas,bar}));
  await page.evaluate(()=>{
    document.documentElement.style.removeProperty('--safe-top');
    document.documentElement.style.removeProperty('--safe-bottom');
  });await gap();
  console.log('PASS '+engine+': menu focus loop/Escape, system theme, explicit overrides, About, fullscreen + rotation, dock clear of safe-area map');

  await page.goto(new URL('/?section=radar&city=spb&rooms=2&sort=price&address=private',base).href);
  await page.locator('#anomaly-search:visible').waitFor();
  await tap('Избранное','favorites');await tap('Радар','radar');
  const params=new URL(page.url()).searchParams;
  assert.equal(params.get('rooms'),'2');assert.equal(params.get('sort'),'price');assert(!params.has('address'));
  await page.reload();await page.locator('#anomaly-search:visible').waitFor();
  assert.equal(new URL(page.url()).searchParams.get('rooms'),'2');
  await page.goto(base.href);await page.locator('#calc-area').waitFor();
  assert.equal(await page.locator('#city-selector').inputValue(),'spb');
  await tap('Радар','radar');
  assert.equal(new URL(page.url()).searchParams.get('rooms'),'2');
  assert.deepEqual(writes,[]);assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[]);
  console.log('PASS '+engine+': whitelisted deep-link filters and reload, zero writes, zero unexpected requests or console errors');
 } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
