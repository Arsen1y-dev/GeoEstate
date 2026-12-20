'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium,webkit} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const origin = new URL(process.env.GEOESTATE_OPERATOR_URL || 'http://127.0.0.1:18731/').origin;
assert.ok(new URL(origin).protocol==='http:' && ['localhost','127.0.0.1'].includes(new URL(origin).hostname));
const engine = process.env.BROWSER_ENGINE || 'chromium';

(async()=>{
  const browser = await (engine==='webkit' ? webkit.launch() :
    chromium.launch(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : undefined));
  try {
    for (const width of [390,1440]) for (const theme of ['light','dark']) {
      const context=await browser.newContext({viewport:{width,height:width===390?844:900},colorScheme:theme,
        isMobile:width===390,hasTouch:width===390,reducedMotion:'reduce'});
      const page=await context.newPage();
      const errors=[], external=[];
      let broken=false;
      page.on('pageerror', e=>errors.push(e.message));
      await context.route('**/*',route=>{
        const url=new URL(route.request().url());
        if (url.origin!==origin) {external.push(url.origin); return route.abort();}
        if (broken && url.pathname==='/api/status') return route.abort();
        return route.continue();
      });
      try {
        await page.goto(origin+'/');
        await page.getByRole('heading',{name:'Панель оператора'}).waitFor();
        await page.getByRole('heading',{name:'Москва',exact:true}).waitFor();
        await page.getByRole('heading',{name:'Санкт-Петербург',exact:true}).waitFor();
        await page.getByRole('heading',{name:'Саратов',exact:true}).waitFor();
        await page.getByRole('heading',{name:'Энгельс',exact:true}).waitFor();
        assert.equal(await page.getByRole('button').count(),1);
        assert.match(await page.locator('#fixture').innerText(),/Тестовая сводка/);
        assert.match(await page.locator('#city-moscow').innerText(),/Вне региона: 1/);
        assert.match(await page.locator('#city-moscow .step').last().innerText(),/11 из 12/);
        assert.match(await page.locator('#city-spb').innerText(),/Очередь пуста/);
        assert.match(await page.locator('#city-saratov').innerText(),/Цикл просрочен/);
        assert.equal(await page.locator('#city-spb .step').first().locator('.step-count').innerText(),'—');
        await page.getByRole('heading',{name:'Проверенная копия'}).waitFor();
        await page.getByRole('heading',{name:'Сверенные версии'}).waitFor();
        const dims=await page.evaluate(()=>({page:document.documentElement.scrollWidth,w:innerWidth,
          top:document.querySelector('#resources-title').getBoundingClientRect().top,
          h:document.querySelector('#refresh').getBoundingClientRect().height}));
        assert.ok(dims.page<=dims.w && dims.h>=44, JSON.stringify(dims));
        if (width===1440) assert.ok(dims.top<850,'system summary title above fold');
        if (process.env.GEOESTATE_OPERATOR_SHOTS) {
          await page.screenshot({path:path.join(process.env.GEOESTATE_OPERATOR_SHOTS,
            'operator-'+engine+'-'+width+'-'+theme+'.png'),fullPage:true});
        }
        if (width===390) {
          await page.getByRole('navigation',{name:'Перейти к городу'}).getByRole('link',{name:'Саратов'}).click();
          assert.equal(new URL(page.url()).hash,'#city-saratov');
          await page.evaluate(()=>window.scrollTo(0,0));
        }
        // Real Tab order in Chromium with the default keyboard setting. Safari's
        // link-tab preference can skip links; still test keyboard activation.
        if (engine==='chromium' && width===1440) {
          await page.keyboard.press('Tab');
          assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'К сводке');
        } else await page.getByRole('link',{name:'К сводке'}).focus();
        await page.keyboard.press('Enter');
        assert.equal(new URL(page.url()).hash,'#main');
        await page.getByRole('button',{name:'Обновить'}).focus();
        assert.equal(await page.evaluate(()=>document.activeElement?.id),'refresh');
        broken=true;
        await page.keyboard.press('Enter');
        await page.getByText('Свежая сводка недоступна.',{exact:false}).waitFor();
        assert.equal(await page.getByRole('heading',{name:'Москва',exact:true}).count(),1);
        broken=false;
        await page.getByRole('button',{name:'Обновить'}).click();
        await page.getByText('Свежая сводка недоступна.',{exact:false}).waitFor({state:'hidden'});
        assert.deepEqual(errors,[]);
        assert.deepEqual(external,[]);
        console.log('PASS',engine,width,theme);
      } finally {await context.close();}
    }
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
