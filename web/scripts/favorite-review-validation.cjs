/*
 * Local browser checks: fixtures by default, REAL_LOCAL=1 uses read-only prices from the local API.
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const real = process.env.REAL_LOCAL === '1', engine = process.env.BROWSER_ENGINE || 'chromium';
const key = 'geoestate-favorite-offers-v1';
const stamp = day => `2026-12-${String(day).padStart(2,'0')}T10:00:00Z`;
const titles = ['Филёвская', 'Снятый', 'Неизвестный', 'Отсутствующий', 'Старый', 'Совпавший', 'Без даты снятия', 'Дубликат', 'Рост', 'Будущее'];
const exactId = '2507808004114917943';
const makeRow = (id, name, city='moscow') => ({
  offer_id:String(id), source:'yandex', city, address:name, rooms:2, area_total:43, actual_price:7_500_000,
  predicted_price:20_288_355, undervalued_pct:68, is_closed:false, snapshot_status:'observed',
  price_observed_at:stamp(6), url:`https://realty.yandex.ru/offer/${id}/`,
});
const fixtures = [...titles.map((title,i)=>makeRow(501+i,title)),makeRow(501,'Петербург','spb')];
const dateRecord = (id, day, latest_price=7_500_000, status='observed') => ({
  offer_id:String(id), source:'yandex', latest_price, status, status_observed_at:stamp(day), last_recheck_at:stamp(day),
  price_observed_at:stamp(day),
});
const safeSnapshot = async (page, name, width) => {
  if (process.env.SCREENSHOT_DIR) await page.screenshot({path:`${process.env.SCREENSHOT_DIR}/${engine}-${name}-${width}.png`,animations:'disabled'});
};

(async () => {
  const browser = await playwright[engine].launch({headless:true,
    ...(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {})});
  try {
    for (const [width,height] of [[320,568],[390,844],[1512,980]]) {
      const page = await browser.newPage({viewport:{width,height},reducedMotion:'reduce'});
      try {
        page.setDefaultTimeout(30_000);
        let epoch = 0;
        const requests = [], writes = [], errors = [];
        page.on('pageerror',err=>errors.push(err.message));
        await page.route('**/*', route=>{
          const request=route.request(), url=new URL(request.url());
          if (url.origin !== base.origin) return route.abort();
          if (request.method() !== 'GET') { writes.push(request.url()); return route.abort(); }
          if (!url.pathname.endsWith('/offer-radar/observations')) return route.continue();
          requests.push(url);
          if (real) return route.continue();
          const city=url.searchParams.get('city');
          if (city === 'spb' && epoch === 4) return; // Hold the request until the browser's shared deadline cancels it.
          if (city === 'spb' && epoch === 1) return route.fulfill({status:503,json:{detail:'Нет данных'}});
          if (city === 'spb') return route.fulfill({json:{city,items:[dateRecord(501,6)]}});
          const old=fixtures.filter(row=>row.city===city).map(row=>dateRecord(row.offer_id,6));
          if (!epoch) return route.fulfill({json:{city,items:old}});
          const record = [
            dateRecord(501,epoch>2?12:9,epoch>2?6_200_000:6_400_000),
            {...dateRecord(502,epoch>1?12:10,null,'withdrawn'),latest_price:7_500_000,price_observed_at:stamp(6)},
            {...dateRecord(503,10,5_000_000,'unknown'),status_observed_at:null},
            { ...dateRecord(505,4,5_000_000,'withdrawn'), price_observed_at:stamp(3) },
            { ...dateRecord(506,6,5_000_000,'withdrawn'), price_observed_at:stamp(5) },
            {...dateRecord(507,10,null,'withdrawn'),status_observed_at:undefined,price_observed_at:null},
            dateRecord(508,8,5_800_000), dateRecord(508,8,5_000_000),
            dateRecord(509,epoch>2?12:9,epoch>2?7_900_000:8_000_000),
            { ...dateRecord(510,12,5_000_000,'withdrawn'),status_observed_at:'2999-12-01T10:00:00Z' },
          ];
          return route.fulfill({json:{city,items:record.filter(row=>url.searchParams.getAll('offers').includes('yandex:'+row.offer_id))}});
        });
        const nav = label => page.getByRole('navigation',{name:'Основная навигация'}).getByRole('button',{name:label,exact:true});
        const list = page.getByRole('list',{name:'Изменения в объявлениях'});
        const panel = page.locator('.favorite-changes');
        const summary = panel.locator('summary');
        const acknowledge=panel.getByRole('button',{name:'Отметить просмотренным'});
        const read = () => page.evaluate(k=>JSON.parse(localStorage.getItem(k)),key);
        const exactPage = new URL('?section=favorites&city=moscow', base).href;
        const fit=()=>page.evaluate(()=>document.documentElement.scrollWidth===window.innerWidth);
        await page.addInitScript(({key,fixtures})=>{
          const timer = window.setTimeout.bind(window);
          window.setTimeout = (run, delay, ...args) => timer(run, delay === 44000 && sessionStorage.getItem('test-batch-timeout') ? 750 : delay, ...args);
          if (!localStorage.getItem(key)) localStorage.setItem(key,JSON.stringify(fixtures.map(offer=>({
            key:`${offer.city}:${offer.source}:${offer.offer_id}`, savedAt:100, offer,
          }))));
        }, { key, fixtures:real?[makeRow(exactId,'Москва, Малая Филёвская улица, 10к2')]:fixtures });
        await page.goto(exactPage);
        await summary.click();
        await panel.getByText('Первый подтверждённый просмотр сохранён.',{exact:false}).waitFor();
        assert.equal(await list.count(),0);
        const anchor0 = await read();
        assert(anchor0.every(entry=>entry.review));
        assert(requests.every(url=>url.searchParams.getAll('offers').length<=50));
        assert(!page.url().includes('7500000'));
        assert(await fit());
        if (real) {
          const response=await page.request.get(new URL('/api/v1/offer-radar/yandex/'+exactId+'?city=moscow',base).href);
          assert.equal(response.status(),200);
          const actual=(await response.json()).history;
          const previous=actual.find(x=>x.price===7_500_000);
          assert(previous);
          assert.equal(anchor0[0].review.price.amount,6_400_000);
          // Simulate a previous visit while the earlier, independently recorded price was the latest one.
          await page.evaluate(({key,previous})=>{
            const entries=JSON.parse(localStorage.getItem(key));
            entries[0].review={price:{amount:previous.price,at:previous.checked_at},state:{status:'observed',at:previous.checked_at}};
            localStorage.setItem(key,JSON.stringify(entries));
          },{key,previous});
        } else epoch=1;
        await page.reload();
        await summary.click();
        await list.waitFor();
        const changed = await list.getByRole('listitem').allTextContents();
        assert.equal(changed.length,real?1:2);
        assert(changed.some(text=>/Филёвская.*Цена снизилась:.*7\s500\s000.*6\s400\s000.*Наблюдение \d/ms.test(text)));
        if (!real) {
          assert(changed.some(text=>/Снятый.*Есть запись о снятии.*Наблюдение 10 дек/ms.test(text)));
          assert(!changed.some(text=>/(Старый|Отсутствующий|Неизвестный|Совпавший|Без даты снятия|Дубликат|Рост|Петербург|Будущее)/.test(text)));
          for (const title of ['Старый','Совпавший','Без даты снятия','Будущее']) {
            const card = page.getByTestId('favorite-offer').filter({hasText:title});
            assert.equal(await card.getByText('Снятие отмечено',{exact:false}).count(),0);
          }
          assert.match(await page.getByTestId('favorite-offer').filter({hasText:'Снятый'}).innerText(),/Снятие отмечено 10 дек/);
          const current=await read();
          assert.equal(current.find(entry=>entry.key==='moscow:yandex:509').review.price.amount,8_000_000);
          assert.equal(current.find(entry=>entry.key==='spb:yandex:501').review.price.amount,7_500_000);
        }
        await safeSnapshot(page,real?'real':'fixture',width);
        const first=page.getByTestId('favorite-offer').filter({hasText:'Филёвская'});
        await list.getByRole('button',{name:/Филёвская/}).click();
        assert(await first.evaluate(el=>document.activeElement===el));
        const getCount = requests.length;
        await first.getByRole('button',{name:/Удалить объявление/}).click();
        await page.getByRole('button',{name:'Отменить',exact:true}).click();
        await first.waitFor();
        await list.getByRole('button',{name:/Филёвская/}).waitFor();
        assert.equal(await list.getByRole('listitem').count(),real?1:2);
        assert.equal(requests.length,getCount);
        assert(await first.getByText('Сохранённая цена предложения').isVisible());
        assert.match(await first.getByText('Последняя записанная цена:',{exact:false}).innerText(),/6\s400\s000/);
        if (!real) {
          await first.getByRole('checkbox').check();
          await page.getByTestId('favorite-offer').filter({hasText:'Снятый'}).getByRole('checkbox').check();
          await page.getByRole('button',{name:'Сравнить (2)',exact:true}).click();
          const dialog=page.getByRole('dialog',{name:'Сравнение квартир'});
          await dialog.waitFor();
          await page.keyboard.press('Escape');
          await dialog.waitFor({state:'hidden'});
          assert.equal(requests.length,getCount);
        }
        await nav('Оценка').click();
        await nav('Избранное').click();
        await list.getByRole('listitem').first().waitFor();
        assert.equal(await list.getByRole('listitem').count(),real?1:2);
        assert(await fit());
        await acknowledge.click();
        await panel.getByText('Без изменений',{exact:true}).waitFor();
        await page.reload(); await summary.click();
        await panel.getByText('Новых подтверждённых снижений или снятий нет.',{exact:true}).waitFor();
        assert.equal(await list.count(),0);
        if (!real) {
          epoch=2;
          await page.reload(); await summary.click();
          await panel.getByText('Новых подтверждённых снижений или снятий нет.',{exact:true}).waitFor();
          assert.equal(await list.count(),0,'A later withdrawn observation alone must not trigger a repeat');
          epoch=3;
          await page.reload(); await summary.click();
          await list.waitFor();
          const next = await list.getByRole('listitem').allTextContents();
          assert.equal(next.length,2);
          assert(next.some(text=>/Филёвская.*6\s400\s000.*6\s200\s000/.test(text)));
          assert(next.some(text=>/Рост.*8\s000\s000.*7\s900\s000/.test(text)));
          assert(!next.some(text=>/Снятый/.test(text)));
          epoch=4;
          await page.evaluate(()=>sessionStorage.setItem('test-batch-timeout','1'));
          await page.reload(); await summary.click();
          await list.getByRole('button',{name:/Филёвская/}).waitFor();
          await page.getByRole('button',{name:'Повторить чтение цен'}).waitFor();
          assert.equal(await list.getByRole('listitem').count(),2);
          assert.match(await page.getByTestId('favorite-offer').filter({hasText:'Петербург'}).innerText(),/Не удалось прочитать наблюдения/);
        }
        assert.deepEqual(errors,[]);
        assert.deepEqual(writes,[]);
        assert(await fit());
        console.log(`PASS ${engine} ${width}px ${real?'real':'fixtures'}: first visit, dated change, identity, visit/reload, ack, unchanged saved price, keyboard and Undo`);
      } finally { await page.context().close(); }
    }
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
