/* Run against the local running app with an existing Playwright installation.
 * PLAYWRIGHT_MODULE=/path/to/playwright CHROME_EXECUTABLE=/path/to/chrome node web/scripts/geoestate-validation.cjs
 * All mutation-like API requests below are intercepted, never sent to the server.
 */
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.GEOESTATE_HTTP || 'http://127.0.0.1:3000/');
if (!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw new Error('Use only the local test entry point.');
const validQuote = {
  predicted_price: 8_132_678, predicted_price_per_m2: 189_132,
  confidence_interval: { lower_bound: 7_000_000, upper_bound: 9_000_000 }, input_mode: 'detailed',
};
const validExplanation = {
  base_value_rub: 8_000_000,
  shap_contributions: [{ feature_name:'area_total', feature_label_ru:'Площадь', shap_value_rub:132_678 }],
};

(async () => {
  const engine=process.env.BROWSER_ENGINE || 'chromium';
  const browser=await playwright[engine].launch({ headless:true, ...(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {}) });
  try {
    const page=await browser.newPage({ viewport:{width:1080,height:820},reducedMotion:'reduce'});
    page.setDefaultTimeout(10000);
    const errors=[], sent=[];
    page.on('pageerror',error=>errors.push(error.message));
    let mode='broken-quote', releaseExplanation, receivedExplanation=false;
    let delayedExplanationDone;
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.origin!==base.origin) return route.abort();
      const path=url.pathname;
      if (path.endsWith('/predict')) {
        sent.push(req.postDataJSON());
        if(mode==='broken-quote') return route.fulfill({status:200,json:{predicted_price:10000000,predicted_price_per_m2:100000}});
        if(mode==='backwards-range') return route.fulfill({status:200,json:{...validQuote,confidence_interval:{lower_bound:9e6,upper_bound:7e6}}});
        return route.fulfill({status:200,json:validQuote});
      }
      if(path.endsWith('/explain')) {
        if(mode==='delayed') {
          receivedExplanation=true;
          await new Promise(resolve=>{releaseExplanation=resolve;});
          await route.fulfill({status:200,json:validExplanation});
          delayedExplanationDone?.();
          return;
        }
        if(mode==='broken-explain') return route.fulfill({status:200,json:{base_value_rub:8e6,shap_contributions:[null]}});
        return route.fulfill({status:200,json:validExplanation});
      }
      if(path.endsWith('/nearby')) return route.fulfill({status:200,json:{radius_km:1.5,items:[]}});
      if(path.endsWith('/building')) return route.fulfill({status:200,json:{}});
      if(req.method()!=='GET') throw new Error(`Unexpected outbound ${req.method()} ${path}`);
      return route.continue();
    });
    await page.goto(base.href);
    const location=page.locator('#calc-location'), area=page.locator('#calc-area');
    const submit=page.getByRole('button',{name:'Оценить квартиру',exact:true});
    await submit.click();await page.getByRole('alert').getByText(/Выберите адрес/).waitFor();
    assert.equal(sent.length,0);
    async function place() {
      await location.fill('Малая Филевская 10к2');
      await page.getByRole('option',{name:/Малая Филёвская улица, 10к2/}).click();
    }
    await place();
    for (const invalid of ['9','501']) {
      await area.fill(invalid);await submit.click();await page.getByRole('alert').getByText(/площадь от 10 до 500/).waitFor();
      assert.equal(sent.length,0);
    }
    await area.fill('43');await page.getByText('Дополнительные параметры',{exact:true}).click();
    await page.locator('#calc-floor').fill('6');await page.locator('#calc-floors-total').fill('5');
    await submit.click();await page.getByRole('alert').getByText(/Этаж квартиры не может/).waitFor();assert.equal(sent.length,0);
    await page.locator('#calc-floor').clear();await page.locator('#calc-floors-total').clear();
    await submit.click();await page.getByRole('alert').getByText(/Не удалось получить оценку/).waitFor();
    const readHistory=()=>page.evaluate(()=>JSON.parse(localStorage.getItem('geoestate-estimate-history-v1')||'[]'));
    assert.equal((await readHistory()).length,0);
    mode='backwards-range';await area.fill('44');await submit.click();await page.getByRole('alert').getByText(/Не удалось получить оценку/).waitFor();
    assert.equal((await readHistory()).length,0);
    mode='broken-explain';await area.fill('10');await submit.click();await page.locator('.price-value').waitFor();
    assert.match(await page.locator('.price-value').innerText(),/8\s130\s000/);
    await page.getByText(/Факторы недоступны/).waitFor();
    assert.equal(sent.at(-1).area_total,10);assert.equal((await readHistory()).length,1);
    mode='delayed';await area.fill('500');await submit.click();await page.locator('.price-value').waitFor();
    await page.getByText('Готовим объяснение оценки…',{exact:true}).waitFor();
    assert(receivedExplanation&&releaseExplanation,'slow explanation issued separately');assert.equal(sent.at(-1).area_total,500);
    await page.getByRole('button',{name:'Сбросить',exact:true}).click();
    const explained=new Promise(resolve=>{delayedExplanationDone=resolve;});releaseExplanation();await explained;
    assert.equal(await page.locator('.price-value').count(),0);
    assert.equal(await page.getByRole('heading',{name:'Что влияет на цену'}).count(),0);
    assert.equal((await readHistory()).length,2);
    const nav=page.getByRole('navigation',{name:'Основная навигация'});
    await nav.getByRole('button',{name:'Радар',exact:true}).click();
    await page.getByRole('searchbox',{name:'По адресу или номеру объявления'}).fill('Малая Филевская улица, 10к2');
    await page.getByRole('button',{name:/Показать подробности: Москва, Малая Филёвская улица, 10к2/}).first().click();
    await page.getByRole('dialog',{name:'Сведения об объявлении'}).getByRole('button',{name:'Показать на карте'}).click();
    await page.getByTestId('market-map-area').waitFor();
    await page.getByRole('button',{name:'На весь экран'}).click();
    await page.keyboard.press('Escape');
    await page.getByTestId('market-map-area').waitFor({state:'hidden'});
    const exitFull=page.getByRole('button',{name:'Выйти из полноэкранного режима'});
    await exitFull.waitFor();
    assert(await page.evaluate(()=>document.querySelector('.market-canvas')?.contains(document.activeElement)));
    const mapSearch=page.getByRole('combobox',{name:'Поиск адреса'});
    await mapSearch.fill('Тверская');await page.keyboard.press('Escape');
    assert(await exitFull.isVisible(),'Escape in search must not exit fullscreen');
    await exitFull.focus();await page.keyboard.press('Escape');
    await page.getByRole('button',{name:'На весь экран'}).waitFor();
    assert.deepEqual(errors,[]);
    console.log(`PASS ${engine}: empty address, 9/501 rejected, 10/500 accepted, invalid floor, malformed quote+range, malformed factors, delayed/late factors and history, radar-to-map Escape with focus restoration.`);
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
