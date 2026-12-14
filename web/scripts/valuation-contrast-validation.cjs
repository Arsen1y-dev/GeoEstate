/*
 * First-frame valuation contrast, using an existing local app and Chrome/WebKit.
 * PLAYWRIGHT_MODULE=/path/to/playwright [BROWSER_ENGINE=webkit] node scripts/valuation-contrast-validation.cjs
 */
const assert=require('node:assert/strict');
const pw=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:3000/');
if(!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const userTheme={light:'Включить тёмную тему',dark:'Включить светлую тему'};
const init=({theme})=>{
  const colors=s=>s.match(/[\d.]+/g)?.map(Number)??[];
  const lum=color=>.2126*gamma(color[0])+.7152*gamma(color[1])+.0722*gamma(color[2]);
  const gamma=value=>value/255<=.04045?value/255/12.92:((value/255+.055)/1.055)**2.4;
  const background=node=>{
    for(let n=node;n;n=n.parentElement){
      const color=colors(getComputedStyle(n).backgroundColor);
      if (color.length===3||(color.length===4&&color[3]===1)) return color;
    }
  };
  const measure=(node,style='color')=>{
    const fg=colors(getComputedStyle(node)[style]),bg=background(node), a=lum(fg),b=lum(bg);
    return {text:node.textContent.trim(), fg, bg, ratio:Math.round((Math.max(a,b)+.05)/(Math.min(a,b)+.05)*100)/100};
  };
  window.readValuationContrast=()=>{
    const selectors=['label[for=calc-location]','label[for=calc-area]','label[for=calc-seller-price]',
      '.calc-form legend','.calc-form .room-choice','.calc-form .room-more','.calc-form details > summary',
      '.calc-form label .valuation-help'];
    return selectors.flatMap(sel=>Array.from(document.querySelectorAll(sel)).map(el=>measure(el)));
  };
  window.readFocusContrast=()=>({ ...measure(document.activeElement,'outlineColor'),
    width:parseFloat(getComputedStyle(document.activeElement).outlineWidth), visible:document.activeElement.matches('.room-choice:focus-visible') });
  const first=new MutationObserver(()=>{
    if(document.documentElement.classList.contains('dark')!==(theme==='dark'))return;
    if(document.querySelectorAll('.calc-form .room-choice').length<5)return;
    const sampled=window.readValuationContrast();
    if(sampled.length>=12) { window.initialValuationContrast=sampled;first.disconnect(); }
  });
  first.observe(document,{subtree:true,childList:true,attributes:true,attributeFilter:['class']});
};
(async()=>{
  const engine=process.env.BROWSER_ENGINE||'chromium';
  const browser=await pw[engine].launch({headless:true,...(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
  try{
    for(const theme of ['light','dark']){
      const p=await browser.newPage({viewport:{width:390,height:844},colorScheme:theme});p.setDefaultTimeout(12000);
      await p.route('**/*',r=>{
        const request=r.request(),url=new URL(request.url());
        if(url.origin!==base.origin||request.method()!=='GET')return r.abort();
        if(url.pathname==='/health'||url.pathname.startsWith('/api/'))return r.fulfill({status:503,json:{detail:'Isolated visual test'}});
        return r.continue();
      });
      await p.addInitScript(init,{theme});
      await p.goto(base.href);await p.waitForFunction(()=>window.initialValuationContrast?.length>=12);
      const initial=await p.evaluate(()=>window.initialValuationContrast);
      const low=Math.min(...initial.map(x=>x.ratio));
      for(const row of initial) assert(row.ratio>=4.5, 'first '+theme+' '+JSON.stringify(row));
      if(process.env.GEOESTATE_SCREENSHOTS) await p.screenshot({path:process.env.GEOESTATE_SCREENSHOTS+'/assessment-390-'+theme+'.png'});
      await p.keyboard.press('Tab');await p.locator('.calc-form .room-choice').first().focus();
      const focus=await p.evaluate(()=>window.readFocusContrast());
      assert(focus.visible&&focus.width>=2&&focus.ratio>=3, 'focus '+theme+' '+JSON.stringify(focus));
      const next=theme==='dark'?'light':'dark';
      const nextTheme=p.evaluate(nextTheme=>new Promise(resolve=>{
        const watch=new MutationObserver(()=>{
          if(document.documentElement.classList.contains('dark')!==(nextTheme==='dark'))return;
          watch.disconnect();resolve(window.readValuationContrast());
        });watch.observe(document.documentElement,{attributes:true,attributeFilter:['class']});
      }),next);
      await p.getByRole('button',{name:userTheme[theme]}).click();
      const changed=await nextTheme;
      for(const row of changed) assert(row.ratio>=4.5, 'switch '+theme+' '+JSON.stringify(row));
      console.log(`PASS ${engine} 390px ${theme} first frame min=${low}:1; focus=${focus.ratio}:1; immediate switch to ${next} min=${Math.min(...changed.map(x=>x.ratio))}:1`);
      await p.close();
    }
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
