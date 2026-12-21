/*
 * Local browser regression. REAL_LOCAL=1 uses the existing real snapshot/API; otherwise API replies are fixtures.
 * Run with GEOESTATE_HTTP, PLAYWRIGHT_MODULE, optionally CHROME_EXECUTABLE / BROWSER_ENGINE=webkit.
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const real = process.env.REAL_LOCAL === '1', engine = process.env.BROWSER_ENGINE || 'chromium';
const offerId = '2507808004114917943';
const listingUrl = `https://realty.yandex.ru/offer/${offerId}/`;
const title = 'Москва, Малая Филёвская улица, 10к2';
const point = [55.73917, 37.475018];
const draftTitle = 'Москва, Тверская улица, 12с6';
const historyKey = 'geoestate-estimate-history-v1', intentKey = 'geoestate-valuation-intent-v1';
const filterKey = 'geoestate-radar-local-filters-v1';
const house = { building_year:1961, floors_total:5, building_type:'brick' };
const listing = { city:'moscow', source:'yandex', offer_id:offerId, url:listingUrl, address:title, status:'observed',
  observed_at:'2026-12-09T17:33:44Z', latitude:point[0], longitude:point[1], area_total:43, rooms:2, floor:3, price:6_400_000, house };
const radarOffer = { ...listing, actual_price:6_400_000, predicted_price:20_288_355, undervalued_pct:68.45, is_closed:false,
  snapshot_status:'observed', price_observed_at:listing.observed_at, h3_res8:'8811aa7a4bfffff' };
const comparable = { ...listing, offer_id:'1165', url:'https://realty.yandex.ru/offer/1165/', distance_km:0.3, price:19_200_000 };
const prediction = { predicted_price:22_600_000, predicted_price_per_m2:525_581,
  confidence_interval:{ lower_bound:16_250_000, upper_bound:28_900_000 } };
const widths = [[320,568], [390,844], [1512,980]];
const screenshot = async (page, name, width) => {
  if (process.env.SCREENSHOT_DIR && real) await page.screenshot({path:`${process.env.SCREENSHOT_DIR}/${engine}-${name}-${width}.png`,animations:'disabled'});
};
const digits = s => s.replace(/\D/g,'');

async function main() {
  const browser = await playwright[engine].launch({ headless:true,
    ...(process.env.CHROME_EXECUTABLE ? { executablePath:process.env.CHROME_EXECUTABLE } : {}) });
  try {
    for (const [width, height] of widths) {
      const page = await browser.newPage({ viewport:{width,height}, reducedMotion:'reduce' });
      try {
        page.setDefaultTimeout(25_000);
        const requests = [], errors = [];
        let nearby = 'few';
        page.on('pageerror', error => errors.push(error.message));
        await page.route('**/*', route => {
          const request = route.request(), url = new URL(request.url()), p = url.pathname;
          if (url.origin !== base.origin) return route.abort();
          if (p.startsWith('/api/')) requests.push({ p, url, method:request.method(), data:request.postDataJSON() });
          if (request.method() !== 'GET' && !['/api/v1/predict','/api/v1/explain'].includes(p)) return route.abort();
          if (real || p === '/health' || !p.startsWith('/api/')) return route.continue();
          if (p.endsWith('/listing')) {
            if (url.searchParams.get('url') === listingUrl) return route.fulfill({ json:listing });
            return route.fulfill({ status:404, json:{ detail:'Объявление не найдено в локальных выгрузках. Параметры можно заполнить вручную.' } });
          }
          if (p.endsWith('/nearby')) {
            if (nearby === 'error') return route.fulfill({ status:503, json:{ detail:'Недоступно' } });
            return route.fulfill({ json:{ radius_km:1.5, items:nearby === 'empty' ? [] : [comparable] } });
          }
          if (p.endsWith('/building')) return route.fulfill({ json:house });
          if (p.endsWith('/predict')) return route.fulfill({ json:prediction });
          if (p.endsWith('/explain')) return route.fulfill({ json:{ base_value_rub:20e6, shap_contributions:[] } });
          if (p.endsWith('/offer-radar')) return route.fulfill({ json:{ items:[{ ...radarOffer, offer_id:'2', address:'Москва, второй лот',
            actual_price:7_600_000, price_observed_at:listing.observed_at }, radarOffer], total_found:2, active_count:2 } });
          if (p.includes('/offer-radar/')) return route.fulfill({ json:{ source:'yandex', offer_id:offerId, city:'moscow', history:[] } });
          if (p.endsWith('/market-map/layers')) return route.fulfill({ json:{ type:'FeatureCollection', city:'moscow', resolution:8, features:[], listing_count:0 } });
          return route.fulfill({ status:503,json:{} });
        });
        const post = () => requests.filter(q => q.method === 'POST');
        const section = name => page.getByRole('navigation',{name:'Основная навигация'}).getByRole('button',{name,exact:true});
        const mode = name => page.getByRole('radio',{name,exact:true});
        const result = page.getByRole('region',{name:'Результат оценки'});
        const comparables = () => result.getByRole('region',{name:'Похожие квартиры поблизости'});
        const seller = page.locator('#calc-seller-price');
        const area = page.locator('#calc-area'), loc = page.locator('#calc-location');
        const openImport = page.getByText('Вставить ссылку на объявление',{exact:true});
        const openBudget = page.getByText('Ищу по бюджету',{exact:true});
        const submit = page.getByRole('button',{name:'Оценить квартиру',exact:true});
        const savedHistory = () => page.evaluate(key=>localStorage.getItem(key),historyKey);
        const privateFilters = () => page.evaluate(key=>sessionStorage.getItem(key),filterKey);
        const sourceTraffic = () => requests.filter(q => q.p.endsWith('/listing'));
        const fit = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
        const chooseCity = async city => {
          await page.getByLabel('Выбор города').selectOption(city);
          await page.locator(`.price-scene[data-city="${city}"]`).waitFor();
        };
        await page.goto(base.href);
        await mode('Покупаю').waitFor();
        assert(await mode('Покупаю').isChecked());
        await screenshot(page,'start',width);
        await openImport.click();
        await page.locator('#calc-listing-url').fill('https://example.test/offer/10/');
        await page.getByRole('button',{name:'Заполнить из объявления'}).click();
        await page.getByRole('alert').filter({hasText:'прямую HTTPS-ссылку'}).waitFor();
        assert.equal(sourceTraffic().length,0);
        await page.locator('#calc-listing-url').fill('https://realty.yandex.ru/offer/999999999999999999999999999999/');
        await page.getByRole('button',{name:'Заполнить из объявления'}).click();
        await page.getByRole('alert').filter({hasText:'не найдено в локальных выгрузках'}).waitFor();
        assert.equal(await area.inputValue(),'');
        assert.equal(post().length,0);
        await page.locator('#calc-listing-url').fill(listingUrl+'?private_tracker=never_forward#personal');
        await page.getByRole('button',{name:'Заполнить из объявления'}).click();
        await page.getByText('Параметры взяты из локальной выгрузки.',{exact:true}).waitFor();
        await page.getByRole('button',{name:'Оценить это объявление'}).waitFor();
        assert.equal(await loc.inputValue(),title);
        assert.equal(await seller.inputValue(),'6400000');
        assert.equal(await area.inputValue(),'43');
        assert.equal(sourceTraffic().at(-1).url.searchParams.get('url'),listingUrl);
        assert.equal(post().length,0);
        await page.getByRole('button',{name:'Оценить это объявление'}).click();
        await result.getByRole('heading',{name:'Прогноз модели'}).waitFor();
        await result.getByText('Требует проверки',{exact:true}).waitFor();
        await comparables().getByText(/Показано/).waitFor();
        assert.equal(await comparables().locator('li').count(),real ? 5 : 1);
        assert.match(await comparables().innerText(),/Наблюдения: \d/);
        if (!real) await comparables().getByText(/Мало похожих предложений: 1/).waitFor();
        assert(post().every(q=>!JSON.stringify(q.data).includes('6400000') && !JSON.stringify(q.data).includes(offerId)));
        assert.equal(post().length,2);
        const reportButton = result.getByRole('button',{name:'Отчёт по квартире',exact:true});
        const historyBeforeReport = await savedHistory();
        await reportButton.click();
        const report = page.getByRole('dialog',{name:'Отчёт по квартире',exact:true});
        await report.waitFor();
        await report.getByRole('heading',{name:title,exact:true}).waitFor();
        const printedPrices = await report.locator('.apartment-report-prices').innerText();
        assert.match(digits(printedPrices),/6400000/);
        assert.match(printedPrices,/Цена продавца/);
        assert.match(printedPrices,/Диапазон оценки/);
        assert.equal(await report.locator('.apartment-report-rows li').count(),real ? 3 : 1);
        await page.keyboard.press('Escape');
        await report.waitFor({state:'hidden'});
        assert(await reportButton.evaluate(button=>document.activeElement===button));
        assert.equal(await savedHistory(),historyBeforeReport);
        assert.equal(post().length,2);
        await screenshot(page,'buyer',width);
        await result.getByRole('button',{name:'Сохранить оценку'}).click();
        const buyerSnapshot = await result.locator('.price-value').innerText();
        await mode('Продаю').check();
        assert.equal(await result.locator('.price-value').innerText(),buyerSnapshot);
        await result.getByText('Требует проверки',{exact:true}).waitFor();
        assert.equal(await seller.inputValue(),'6400000');
        assert.match(await result.locator('.calc-price-editor label').innerText(),/Цена продавца/);
        assert(!await openImport.isVisible());
        const historyAfterBuyer = await savedHistory();
        if (width === 320) {
          await chooseCity('spb');
          await result.getByText('Нужны адрес и площадь',{exact:true}).waitFor();
          await area.fill('61');
          await chooseCity('saratov');
          await result.getByText('Нужны адрес и площадь',{exact:true}).waitFor();
          assert.equal(await area.inputValue(),'');
          await chooseCity('moscow');
          await result.getByText('Требует проверки',{exact:true}).waitFor();
          assert.equal(await result.locator('.price-value').innerText(),buyerSnapshot);
          assert.equal(await seller.inputValue(),'6400000');
          assert.equal(await savedHistory(),historyAfterBuyer);
          assert.equal(post().length,2);
        }
        await page.getByRole('button',{name:'Вернуться к черновику'}).click();

        await loc.fill('Тверская 12с6');
        await page.getByRole('option',{name:/Тверская улица, 12с6/}).click();
        await area.fill('51');
        const sellerDraft = await loc.inputValue();
        assert.equal(sellerDraft,draftTitle);
        await mode('Покупаю').check();
        assert.equal(await loc.inputValue(),sellerDraft);
        assert.equal(await area.inputValue(),'51');
        await mode('Продаю').check();
        const historyBefore = await savedHistory();
        if (!real) nearby = 'empty';
        await submit.click();
        await result.getByRole('heading',{name:'Прогноз модели'}).waitFor();
        await result.getByText(/Модель опирается на цены объявлений, не сделок/).waitFor();
        await result.locator('#calc-seller-price').waitFor();
        assert.equal(await seller.inputValue(),'');
        const sellerSnapshot = await result.locator('.price-value').innerText();
        if (!real) await comparables().getByText(/нет предложений/).waitFor();
        await screenshot(page,'seller',width);
        await seller.fill('99000000000');
        await seller.press('Enter');
        await result.getByText(/Цена выше диапазона оценки/).waitFor();
        assert.equal(await result.locator('.price-value').innerText(),sellerSnapshot);
        assert.equal(post().length,4);
        assert.equal(JSON.parse(await savedHistory())[0].price,undefined);
        assert.notEqual(await savedHistory(),historyBefore);
        await result.getByRole('button',{name:'Сохранить оценку',exact:true}).click();
        await mode('Покупаю').check();
        assert.match(await page.locator('label[for="calc-seller-price"]').innerText(),/Цена для сравнения/);
        assert.equal(await seller.inputValue(),'99000000000');
        assert.equal(await result.locator('.price-value').innerText(),sellerSnapshot);
        await mode('Продаю').check();
        if (width === 320) {
          const historyAfterSeller = await savedHistory();
          await chooseCity('spb');
          await result.getByText('Нужны адрес и площадь',{exact:true}).waitFor();
          assert.equal(await area.inputValue(),'61');
          assert.equal(await seller.inputValue(),'');
          await chooseCity('moscow');
          await result.getByText(/Цена выше диапазона оценки/).waitFor();
          assert.equal(await result.locator('.price-value').innerText(),sellerSnapshot);
          assert.equal(await seller.inputValue(),'99000000000');
          assert.equal(await savedHistory(),historyAfterSeller);
          assert.equal(post().length,4);
        }
        await page.reload();
        assert(await mode('Продаю').isChecked());
        assert.equal(await area.inputValue(),'51');
        assert.equal(await loc.inputValue(),sellerDraft);
        assert.equal(await seller.inputValue(),'99000000000');
        if (!real) nearby = 'error';
        await section('Избранное').click();
        await page.getByTestId('favorite-estimate').filter({hasText:draftTitle}).getByRole('button',{name:'Восстановить оценку'}).click();
        assert.equal(await result.locator('.price-value').innerText(),sellerSnapshot);
        assert.equal(await seller.inputValue(),'99000000000');
        if (!real) {
          await comparables().getByRole('alert').waitFor();
          nearby = 'few';
          await comparables().getByRole('button',{name:'Повторить'}).click();
          await comparables().getByText(/Мало похожих предложений: 1/).waitFor();
        }
        assert.equal(post().length,4);
        await mode('Покупаю').check();
        await section('Радар').click();
        const search = page.locator('#anomaly-search');
        await search.fill('Филёвская');
        await page.getByRole('heading',{name:'Радар предложений'}).waitFor();
        await page.getByRole('button',{name:width < 768 ? /^Фильтры/ : 'Бюджет, площадь и даты'}).click();
        await page.getByRole('spinbutton',{name:'Бюджет до',exact:true}).fill('8000000');
        await page.getByRole('spinbutton',{name:'Площадь от',exact:true}).fill('30');
        await page.getByRole('button',{name:'Применить фильтры',exact:true}).click();
        await section('Оценка').click();
        const beforeBudgetHistory = await savedHistory(), beforeRadarFilters = await privateFilters();
        assert.equal(JSON.parse(beforeRadarFilters).moscow.maxPrice,'8000000');
        await openBudget.click();
        await page.locator('#calc-budget').fill('6.9');
        await page.getByRole('button',{name:'Найти предложения'}).click();
        await page.locator('#calc-budget-error').waitFor();
        await page.locator('#calc-budget').fill('6 900 000');
        await page.getByRole('button',{name:'Найти предложения'}).click();
        const indicator = page.getByLabel('Активные ограничения');
        const maxFilter = indicator.getByRole('button',{name:/Убрать ограничение «До/});
        await indicator.waitFor();
        assert.match(await maxFilter.innerText(),/6[\s\u00a0]900[\s\u00a0]000/);
        assert.equal(new URL(page.url()).searchParams.get('city'),'moscow');
        assert.equal(await search.inputValue(),'Филёвская');
        await page.waitForFunction(key=>JSON.parse(sessionStorage.getItem(key)).moscow.maxPrice==='6900000',filterKey);
        assert.deepEqual(JSON.parse(await privateFilters()),{...JSON.parse(beforeRadarFilters),moscow:{...JSON.parse(beforeRadarFilters).moscow,maxPrice:'6900000'}});
        const privateNavigation = await page.evaluate(()=>location.href+' '+JSON.stringify(history.state));
        assert(!/6900000|Филёвская|6%20900/.test(privateNavigation));
        assert.equal(await savedHistory(),beforeBudgetHistory);
        await page.goBack();
        await mode('Покупаю').waitFor();
        assert.equal(await area.inputValue(),'51');
        assert.equal(await loc.inputValue(),sellerDraft);
        assert.equal(await seller.inputValue(),'99000000000');
        await page.goForward();
        await maxFilter.waitFor();
        await page.reload(); await maxFilter.waitFor();
        assert.match(await maxFilter.innerText(),/6[\s\u00a0]900[\s\u00a0]000/);
        const row = page.locator(`[id="radar-moscow:yandex:${offerId}"]`);
        await row.waitFor();
        await search.fill('');
        const shownPrices = await page.locator('.offer-row-price strong').allTextContents();
        assert(shownPrices.every(price=>Number(digits(price)) <= 6_900_000));
        assert(await fit());
        await screenshot(page,'budget',width);
        await row.click();
        const dialog = page.getByRole('dialog',{name:'Сведения об объявлении'});
        await dialog.getByRole('button',{name:'Сравнить с оценкой',exact:true}).click();
        await result.getByRole('heading',{name:'Прогноз модели'}).waitFor();
        assert.match(digits(await result.locator('.saved-forecast').innerText()),/20288355/);
        if(!real) assert.equal(digits(await result.locator('.price-value').innerText()),'22600000');
        assert.equal(post().length,6);
        assert.deepEqual(post().at(-1).data,post().at(-2).data);
        assert(post().slice(-2).every(q=>!JSON.stringify(q.data).includes('6400000') && !JSON.stringify(q.data).includes(offerId)));
        const recalculatedHistory=await savedHistory();
        assert.equal(JSON.parse(recalculatedHistory)[0].label,title);
        await mode('Продаю').check();
        await result.getByText('Требует проверки',{exact:true}).waitFor();
        await result.getByRole('button',{name:'Назад к объявлению'}).click();
        await dialog.waitFor();
        await indicator.waitFor({state:'attached'});
        await dialog.getByRole('button',{name:'Закрыть'}).click();
        await maxFilter.click();
        await maxFilter.waitFor({state:'detached'});
        await indicator.getByRole('button',{name:/Убрать ограничение «Площадь от/}).waitFor();
        await page.waitForFunction(key=>JSON.parse(sessionStorage.getItem(key)).moscow.maxPrice==='',filterKey);
        assert.deepEqual(JSON.parse(await privateFilters()),{...JSON.parse(beforeRadarFilters),moscow:{...JSON.parse(beforeRadarFilters).moscow,maxPrice:''}});
        assert.equal(await savedHistory(),recalculatedHistory);
        assert.equal(post().length,6);
        assert(await fit());
        assert.deepEqual(errors,[]);
        console.log(`PASS ${engine} ${width}px ${real?'real':'fixture'}: buyer known+unknown / seller no-price+add / mode+favorites / budget private Back, Forward, reload and exact return${width === 320 ? ' / three city roundtrip' : ''}`);
      } finally { await page.context().close(); }
    }
  } finally { await browser.close(); }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
