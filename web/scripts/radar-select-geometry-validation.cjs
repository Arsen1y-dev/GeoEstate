/* Native selects should remain actual 44px targets, not just tall labels. */
const assert=require('node:assert/strict');
const pw=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const {installMapRoutes}=require('./market-map-fake-server.cjs');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:4173/');
const engine=process.env.BROWSER_ENGINE||'chromium';
assert(['127.0.0.1','localhost','[::1]'].includes(base.hostname));
const shapes=[
  {width:402,height:874,touch:true,sheet:true},
  {width:820,height:1180,touch:true,sheet:false},
  {width:1180,height:820,touch:true,sheet:false},
  {width:1512,height:982,touch:false,sheet:false},
];

(async()=>{
  const browser=await pw[engine].launch(engine==='chromium'&&process.env.CHROME_EXECUTABLE
    ?{executablePath:process.env.CHROME_EXECUTABLE}:{});
  try {
    for(const {width,height,touch,sheet} of shapes){
      const page=await browser.newPage({viewport:{width,height},hasTouch:touch,isMobile:touch,reducedMotion:'reduce'});
      try {
        page.setDefaultTimeout(7500);
        const errors=[];
        page.on('pageerror',err=>errors.push(err.message));
        const {unexpected}=await installMapRoutes(page,base);
        await page.goto(new URL('?section=radar&city=saratov',base).href);
        if(sheet) await page.getByRole('button',{name:'Фильтры',exact:true}).click();
        const results=[];
        for(const [id,title] of [['filter-discount','Ниже оценки'],['filter-rooms','Комнаты'],['filter-sort','Сортировка']]){
          const control=page.locator('#'+id);
          assert(await control.evaluate((el,label)=>[...el.labels].some(root=>root.textContent.trim().startsWith(label)),title));
          const actual=await control.evaluate(el=>{
            el.scrollIntoView({block:'center', inline:'nearest',behavior:'instant'});
            const r=el.getBoundingClientRect();
            const p=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
            return {width:r.width,height:r.height,hit:el===p||el.contains(p),tag:el.tagName};
          });
          results.push({id,...actual});
        }
        console.log(JSON.stringify({engine,width,height,sheet,results}));
        for(const result of results) assert(result.tag==='SELECT'&&result.height>=43.9&&result.width>=43.9&&result.hit,JSON.stringify(result));
        await page.locator('#filter-discount').selectOption('25');
        if(sheet) await page.getByRole('button',{name:'Применить фильтры',exact:true}).click();
        await page.waitForURL(u=>u.searchParams.get('discount')==='25');
        assert.deepEqual(errors,[]);
        assert.deepEqual(unexpected,[]);
      } finally {await page.close();}
    }
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exit(1)});
