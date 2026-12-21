/* Isolated decision-flow regression. REAL_LOCAL=1 uses existing local models and CSVs. */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
assert(['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname), 'Use a local app');
const real = process.env.REAL_LOCAL === '1';
const id = real ? '2507808004114917943' : '10001';
const address = 'Москва, Малая Филёвская улица, 10к2';
const offer = { offer_id: id, city: 'moscow', source: 'yandex', address, latitude: 55.73917, longitude: 37.475018,
  rooms: 2, area_total: 43, floor: 3, floors_total: 5, actual_price: 6400000, predicted_price: 20288355,
  undervalued_pct: 68.45, is_closed: false, snapshot_status: 'observed', url:'https://realty.yandex.ru/offer/10001/',
  published_on:'2026-11-17', publication_precision:'reconstructed', first_seen_at:'2026-11-17T22:30:00Z',
  snapshot_at:'2026-11-18T04:00:00Z', last_recheck_at:'2026-12-10T03:00:00Z', price_observed_at:'2026-12-09T04:00:00Z' };
const other = { ...offer, source: 'avito', actual_price: 8500000 };
const comparables = [190, 160, 280, 100, 50, 350].map((distance, index) => ({
  offer_id: String(20001 + index), source: 'yandex', address: `Москва, Тестовая улица, ${index + 1}`,
  url: `https://realty.yandex.ru/offer/${20001 + index}/`, city: 'moscow', rooms: 2, area_total: 44,
  price: 17600000, observed_at: '2026-12-09T01:00:00Z', status: 'observed', distance_km: distance / 1000,
}));
const engine = process.env.BROWSER_ENGINE || 'chromium';
const digits = s => s.replace(/\D/g, '');

(async () => {
  const browser = await playwright[engine].launch({ headless:true, ...(process.env.CHROME_EXECUTABLE ? { executablePath:process.env.CHROME_EXECUTABLE } : {}) });
  try {
    for (const width of [320, 390, 1512]) {
      const page = await browser.newPage({ viewport: { width, height: width === 320 ? 568 : width < 500 ? 844 : 980 },
        colorScheme: width < 500 ? 'dark' : 'light', reducedMotion:'reduce', hasTouch: width < 500, isMobile: width < 500 });
      page.setDefaultTimeout(28000);
      let nearbyResponse = 'many', failNext = false;
      const seen = [], issues = [];
      page.on('pageerror', error => issues.push(error.message));
      await page.route('**/*', route => {
        const req = route.request(), url = new URL(req.url()), path = url.pathname;
        if (url.origin !== base.origin) return route.abort();
        if (path.startsWith('/api/')) seen.push({ path, method: req.method(), url, data: req.postDataJSON() });
        if (req.method() !== 'GET' && !['/api/v1/predict', '/api/v1/explain'].includes(path)) return route.abort();
        if (real || !path.startsWith('/api/')) return route.continue();
        if (path === '/api/v1/offer-radar') return route.fulfill({ json:{ items:[other, offer], total_found:2, active_count:2 } });
        if (path.startsWith('/api/v1/offer-radar/')) return route.fulfill({ json:{ source:url.pathname.split('/').at(-2), offer_id:id, city:'moscow', history:[] } });
        if (path.endsWith('/market-map/layers')) return route.fulfill({ json:{ type:'FeatureCollection', city:'moscow', resolution:8, features:[], listing_count:0 } });
        if (path.endsWith('/valuation-catalog/nearby')) {
          if (nearbyResponse === 'error') return route.fulfill({ status:503, json:{ detail:'No local catalog' } });
          const items = nearbyResponse === 'malformed' ? [{...comparables[0], price:0}] : nearbyResponse === 'many' ? comparables
            : nearbyResponse === 'few' ? comparables.slice(0,2) : [];
          return route.fulfill({json:{radius_km:1.5,items}});
        }
        if (path.endsWith('/predict') && failNext) {
          failNext = false;
          return route.fulfill({ status:503, json:{ detail:'Model unavailable' } });
        }
        if (path.endsWith('/predict') && width === 320) return route.fulfill({json:{ predicted_price:11000000, predicted_price_per_m2:255814,
          confidence_interval:{ lower_bound:8500000, upper_bound:13500000 } }});
        if (path.endsWith('/predict')) return route.fulfill({json:{ predicted_price:21000000, predicted_price_per_m2:488372,
          confidence_interval:{ lower_bound:18500000, upper_bound:23500000 } }});
        if (path.endsWith('/explain')) return route.fulfill({json:{base_value_rub:20000000,shap_contributions:[]}});
        return route.fulfill({ status:503, json:{} });
      });
      const radarUrl = new URL('?section=radar&city=moscow&discount=30&rooms=2&sort=price',base);
      await page.goto(radarUrl.href);
      const search = page.locator('#anomaly-search');
      await search.fill('Филёвская');
      await page.locator(`[id="radar-moscow:yandex:${id}"]`).click();
      const detail = page.getByRole('dialog',{name:'Сведения об объявлении'});
      await detail.getByText('% ниже оценки модели',{exact:false}).waitFor();
      for (const label of [/только доля/, /торги со стартовой ценой/, /Условия продажи и полная стоимость/]) await detail.getByText(label).waitFor();
      const status = await detail.locator('.offer-status').innerText();
      assert.match(status,real ? /На .+ не отмечено снятым/ : /На 9 дек.*не отмечено снятым/);
      const dates = detail.locator('.offer-dates-detail');
      assert(!await dates.locator('dl').isVisible());
      const actions = detail.locator('.offer-actions :is(a,button)');
      assert.equal(await actions.count(),4);
      for (const action of await actions.all()) {
        const bounds = await action.boundingBox();
        assert(bounds && bounds.height >= 44 && bounds.width >= 44, 'Each radar action has a full touch target');
        assert(bounds.y >= 0 && bounds.y + bounds.height <= page.viewportSize().height, 'Actions fit without scrolling');
      }
      const dialogFits = () => detail.evaluate(el => el.scrollWidth <= el.clientWidth);
      assert(await dialogFits());
      await dates.locator('summary').click();
      assert(await dialogFits());
      if (!real) {
        const dateLabels = await dates.locator('dd').allTextContents();
        assert.deepEqual(dateLabels.map(text=>text.slice(0,6)), ['17 ноя', '18 ноя', '9 дек.', '10 дек']);
        assert.match(dateLabels[0],/год восстановлен/);
      }
      await dates.locator('summary').click();
      await detail.getByRole('button',{name:'Добавить в избранное'}).click();
      await detail.getByRole('button',{name:'Убрать из избранного'}).click();
      await detail.getByRole('button',{name:'Показать на карте'}).click();
      const pin = page.getByTestId('radar-map-target');
      await pin.waitFor(); assert.equal(await pin.getAttribute('data-source'),'yandex');
      assert.equal(await pin.getAttribute('data-offer-id'),id);
      const box = await pin.getByRole('button',{name:'Сравнить с оценкой',exact:true}).boundingBox();
      assert(box && box.width > 40 && box.height >= 44);
      await pin.getByRole('button',{name:'Сравнить с оценкой',exact:true}).click();
      const result = page.getByRole('region',{name:'Результат оценки'});
      await result.getByRole('heading',{name:'Оценка из радара'}).waitFor();
      assert.equal(digits(await result.locator('.price-value').innerText()),'20288355');
      assert.equal(digits(await result.locator('.seller-price-summary dd').first().innerText()),'6400000');
      assert.equal(digits(await result.locator('.seller-price-summary dd').last().innerText()),'148837');
      await result.getByText('Диапазон не сохранён в радаре.').waitFor();
      assert.equal(await result.locator('.price-city').innerText(), address);
      const review = result.getByText('Требует проверки', { exact:true });
      await review.waitFor();
      assert.equal(await page.locator('#calc-area').inputValue(),'43');
      assert.equal(await page.locator('#calc-seller-price').inputValue(),'6400000');
      assert.match(await page.locator('#calc-location').inputValue(),/Филёвская улица, 10к2/);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      assert(!seen.some(q=>q.method==='POST'), 'Snapshot navigation must not call predict or actuality');
      const nearby = result.getByRole('region',{name:'Похожие квартиры поблизости'});
      await nearby.locator('li').first().waitFor();
      const records = await nearby.locator('li').allTextContents();
      assert.equal(records.length,5);
      assert(records.every(row => /м².*за м².*м по прямой.*Наблюдение/.test(row)));
      assert.deepEqual(new URL(page.url()).search, '?section=assessment&city=moscow');
      const qs=seen.find(q=>q.path.endsWith('/nearby')).url.searchParams;
      assert.deepEqual(['latitude','longitude','area','rooms','exclude_id','exclude_source'].map(k=>qs.get(k)),
        ['55.73917','37.475018','43','2',id,'yandex']);
      if (width < 500) {
        await page.waitForFunction(()=>document.activeElement?.classList.contains('calc-results'));
        assert((await result.locator('.price-value').boundingBox()).y < 430, 'Display the result, not a long form, on arrival');
      }
      if (!real) {
        assert.match(records[0],/Тестовая улица, 5.*400\s000\s₽ за м²/);
        for (const [mode, text] of [['few', /Мало похожих предложений: 2/], ['empty', /нет предложений с такой комнатностью и близкой площадью/],
          ['error', /Не удалось загрузить похожие квартиры/], ['malformed', /Не удалось загрузить похожие квартиры/]]) {
          nearbyResponse = mode;
          await page.reload();
          await result.getByRole('heading',{name:'Оценка из радара'}).waitFor();
          await nearby.getByText(text).waitFor();
          assert(await result.locator('.price-value').isVisible());
          assert.equal(await nearby.locator('li').count(),mode==='few'?2:0);
        }
        nearbyResponse = 'many';
        await nearby.getByRole('button',{name:'Повторить'}).click();
        await nearby.locator('li').first().waitFor();
      } else {
        await page.reload();
        await result.getByRole('heading',{name:'Оценка из радара'}).waitFor();
        await nearby.locator('li').first().waitFor();
      }
      await result.getByRole('button',{name:'Назад к объявлению'}).click();
      await detail.getByRole('heading',{name:address,exact:true}).waitFor();
      assert.match(await detail.locator('.offer-header').innerText(),/Яндекс Недвижимость/);
      assert.equal(digits(await detail.locator('.offer-quote strong').innerText()),'6400000');
      assert.equal(new URL(page.url()).search,radarUrl.search);
      assert.equal(await search.inputValue(),'Филёвская');
      await detail.getByRole('button',{name:'Сравнить с оценкой'}).click();
      await result.getByRole('heading',{name:'Оценка из радара'}).waitFor();
      const calc=result.getByRole('button',{name:'Пересчитать оценку с диапазоном',exact:true});
      const predictCount = () => seen.filter(q=>q.path.endsWith('/predict')).length;
      if (width < 500) await page.waitForFunction(()=>document.activeElement?.classList.contains('calc-results'));
      const calcBox = await calc.boundingBox();
      assert(calcBox && calcBox.y + calcBox.height <= page.viewportSize().height, 'Recalculate without scrolling');
      if (!real) {
        failNext = true;
        await calc.click();
        await result.getByText(/Не удалось пересчитать/).waitFor();
        await review.waitFor();
        assert.equal(digits(await result.locator('.price-value').innerText()),'20288355');
        assert.equal(await page.locator('.history-entry').count(),0);
      }
      const before = predictCount();
      await calc.click();
      await result.getByRole('heading',{name:'Прогноз модели'}).waitFor();
      await result.getByText('Диапазон оценки',{exact:true}).waitFor();
      assert(!await result.getByText('Диапазон не сохранён в радаре.').isVisible());
      const liveQuote = await result.locator('.price-value').getAttribute('title');
      const liveBounds = await result.locator('.price-range strong').getAttribute('title');
      assert(liveQuote && liveBounds);
      assert.equal(await result.locator('.price-city').innerText(), address);
      assert.equal(digits(await result.locator('.saved-forecast strong').innerText()), '20288355');
      await review.waitFor();
      if (width < 500) {
        await page.waitForFunction(()=>document.activeElement?.classList.contains('calc-results'));
        const bounds = await review.boundingBox();
        assert(bounds && bounds.y >= 0 && bounds.y + bounds.height <= page.viewportSize().height, 'Warning visible after recalculate');
      }
      const seller = page.locator('#calc-seller-price');
      if (!real && width === 320) {
        await result.getByText(/Цена была заметно ниже оценки в радаре/).waitFor();
        await seller.fill('7500000');
        await review.waitFor({state:'hidden'});
      }
      await seller.fill('24500000');
      await review.waitFor({state:'hidden'});
      await seller.fill('6400000');
      await review.waitFor();
      await seller.fill('');
      await review.waitFor({state:'hidden'});
      assert.equal(predictCount(),before + 1);
      await page.getByRole('button',{name:'История',exact:true}).click();
      await page.getByRole('dialog',{name:'История оценок'}).locator('.history-entry').first().click();
      assert.equal(await seller.inputValue(),'6400000');
      await review.waitFor();
      assert.equal(digits(await result.locator('.saved-forecast strong').innerText()),'20288355');
      if (width < 500) {
        await page.waitForFunction(()=>document.activeElement?.classList.contains('calc-results'));
        const bounds = await result.locator('.seller-price-summary').boundingBox();
        assert(bounds && bounds.y + bounds.height <= page.viewportSize().height, 'History opens at the quote');
      }
      assert.equal(predictCount(),before + 1, 'restoring the saved calculation must not rerun it');
      await page.getByRole('button',{name:'Сбросить',exact:true}).click();
      assert.equal(await seller.inputValue(),'');
      assert.equal(await result.locator('.saved-forecast,.listing-review').count(),0);
      assert.equal(new URL(page.url()).search,'?section=assessment&city=moscow');
      await result.getByRole('button',{name:'Назад к объявлению'}).click();
      await detail.getByRole('heading',{name:address,exact:true}).waitFor();
      assert.equal(digits(await detail.locator('.offer-quote strong').innerText()),'6400000');
      assert.equal(new URL(page.url()).search,radarUrl.search);
      const query=seen.filter(q=>q.path.endsWith('/predict')).at(-1).data;
      assert(!seen.filter(q=>q.method==='POST').some(q=>/6400000|Филёвская|offer_id|listingReference|radarEstimate|askingPrice/.test(JSON.stringify(q.data))));
      assert.deepEqual([query.latitude,query.longitude,query.rooms,query.area_total],[55.73917,37.475018,2,43]);
      assert(!seen.some(q=>q.path.includes('check-actuality')));
      assert.deepEqual(issues,[]);
      console.log(`PASS ${engine} ${width}px ${real?'real':'fixture'}: exact radar→map→estimate→same card, filters and reload, 5 nearby cards, seller/model/interval, warning after recalc and history`);
      if (real) console.log(liveQuote, liveBounds, '\nComparable listings:', JSON.stringify(records));
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
