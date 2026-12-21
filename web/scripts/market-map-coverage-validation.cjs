const assert=require('node:assert/strict');
const pw=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const {installMapRoutes,measureMapInBrowser,phoneMatrix}=require('./market-map-fake-server.cjs');
const {mkdirSync}=require('node:fs');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:39874/');
assert(['127.0.0.1','localhost','[::1]'].includes(base.hostname),'Local app only');
const engine=process.env.BROWSER_ENGINE||'chromium';
const matrix=process.env.FULL_MAP_MATRIX==='1'?phoneMatrix:[[320,568],[375,667],[402,874],[568,320],[874,402]];
const coverageThreshold=process.env.EXPECT_FREE_MAP==='1'?70:0;
const stage=process.env.STAGE_NAME||'baseline';
const theme=process.env.COLOR_SCHEME||'light';
const shots=process.env.MAP_SHOTS_DIR;
if(shots)mkdirSync(shots,{recursive:true});
(async()=>{
 const browser=await pw[engine].launch(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{});
 let failed=[];
 try {
  for(const [width,height] of matrix) for(const [city,mode] of [['saratov','zones'],['saratov','districts'],['engels','street']]){
   const context=await browser.newContext({viewport:{width,height},screen:{width,height},isMobile:true,hasTouch:true,reducedMotion:'reduce',colorScheme:theme});
   try {
    const p=await context.newPage();
    p.setDefaultTimeout(10000);
    const errors=[];
    p.on('pageerror',err=>errors.push(err.message));
    const {unexpected}=await installMapRoutes(p, base);
    await p.goto(new URL(`?section=map&city=${city}${mode==='districts'?'&geography=districts':''}`,base).href,{waitUntil:'domcontentloaded'});
    await p.getByTestId('market-map').waitFor();
    await p.locator('.leaflet-tile-loaded').first().waitFor();
    if (mode==='districts') await p.getByText(/6 районов/).filter({visible:true}).waitFor();
    if (mode==='zones') await p.getByText(/17 объявл.*1 област/).filter({visible:true}).waitFor();
    await p.evaluate(()=>document.fonts.ready);
    const metrics=await p.evaluate(measureMapInBrowser);
    assert(metrics);
    const attribution=p.getByRole('link',{name:'OpenStreetMap contributors',exact:true});
    const attributionVisible=await attribution.evaluate(e=>{
      const x=e.getBoundingClientRect(); const point=document.elementFromPoint(x.left+x.width/2,x.top+x.height/2);
      return x.width>0&&x.height>0&&e.contains(point);
    });
    const row={stage,engine,theme,city,mode,w:width,h:height,attributionVisible,...metrics};
    console.log(JSON.stringify(row));
    if(shots)await p.screenshot({path:`${shots}/${stage}-${engine}-${theme}-${city}-${mode}-${width}x${height}.png`});
    if(coverageThreshold&&(metrics.freeMapPct<coverageThreshold||!attributionVisible))failed.push(row);
    assert.deepEqual(errors,[]);
    assert.deepEqual(unexpected,[]);
   } finally {await context.close();}
  }
 } finally {await browser.close();}
 if(failed.length) {
  console.error('MAP_COVERAGE_FAILURE',failed.map(({w,h,city,mode,freeMapPct,attributionVisible})=>({w,h,city,mode,freeMapPct,attributionVisible})));
  process.exitCode=1;
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
