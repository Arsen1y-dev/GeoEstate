/*
 * First-frame valuation contrast, using an existing local app and Chrome/WebKit.
 * PLAYWRIGHT_MODULE=/path/to/playwright [BROWSER_ENGINE=webkit] node scripts/valuation-contrast-validation.cjs
 */
const assert=require('node:assert/strict');
const pw=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const base=new URL(process.env.GEOESTATE_HTTP||'http://127.0.0.1:3000/');
if(!['127.0.0.1','localhost','[::1]'].includes(base.hostname)) throw new Error('Use a local app');
const themeLabel={light:'Светлая',dark:'Тёмная'};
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
  const contrast=(a,b)=>{
    const x=lum(a),y=lum(b);
    return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
  };
  const measure=(node,style='color')=>{
    const fg=colors(getComputedStyle(node)[style]),bg=background(node);
    return {text:node.textContent.trim(), fg, bg, ratio:contrast(fg,bg)};
  };
  window.readValuationContrast=()=>{
    const selectors=['label[for=calc-location]','label[for=calc-area]','label[for=calc-seller-price]',
      '.calc-form legend','.calc-form .room-choice','.calc-form .room-more','.calc-form details > summary',
      '.calc-form label .valuation-help'];
    return selectors.flatMap(sel=>Array.from(document.querySelectorAll(sel)).map(el=>measure(el)));
  };
  window.readInputContrast=()=>{
    const field=document.querySelector('#calc-location');
    const style=getComputedStyle(field), placeholder=getComputedStyle(field,'::placeholder');
    return {
      inner:contrast(colors(style.borderTopColor),background(field)),
      outer:contrast(colors(style.borderTopColor),background(field.parentElement)),
      placeholder:contrast(colors(placeholder.color),background(field)),
      opacity:parseFloat(placeholder.opacity),
    };
  };
  window.readChartContrast=()=>{
    const probe=document.createElement('span');
    document.body.append(probe);
    const values={};
    for(const city of ['moscow','spb','saratov','engels']){
      probe.style.color='var(--chart-'+city+')';
      probe.style.backgroundColor='var(--canvas)';
      values[city]=measure(probe).ratio;
    }
    probe.remove();
    return values;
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
  const browser=await pw[engine].launch({headless:true,...(engine==='chromium'&&process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
  try{
    for(const theme of ['light','dark']){
      const p=await browser.newPage({viewport:{width:390,height:844},colorScheme:theme,reducedMotion:'reduce'});p.setDefaultTimeout(12000);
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
      const panelText=await p.evaluate(()=>window.readInputContrast());
      assert(panelText.inner>=3&&panelText.outer>=3&&panelText.placeholder>=4.5&&panelText.opacity===1,
        'field '+theme+' '+JSON.stringify(panelText));
      const chart=await p.evaluate(()=>window.readChartContrast());
      for(const [city,ratio] of Object.entries(chart)) assert(ratio>=3, city+' graph contrast '+ratio);
      await p.keyboard.press('Tab');await p.locator('.calc-form .room-choice').first().focus();
      const focus=await p.evaluate(()=>window.readFocusContrast());
      assert(focus.visible&&focus.width>=2&&focus.ratio>=3, 'focus '+theme+' '+JSON.stringify(focus));
      await p.emulateMedia({contrast:'more'});
      const highFocus=await p.evaluate(()=>window.readFocusContrast());
      assert(highFocus.visible&&highFocus.width>=3&&highFocus.ratio>=3,'increased contrast focus '+theme+' '+JSON.stringify(highFocus));
      await p.emulateMedia({contrast:'no-preference'});
      await p.getByRole('button',{name:'Меню приложения',exact:true}).click();
      const menu=p.getByRole('dialog',{name:'Меню приложения'});
      const reduce=menu.getByRole('switch',{name:'Уменьшить прозрачность'});
      await reduce.click();
      assert.equal(await reduce.getAttribute('aria-checked'),'true');
      for(const selector of ['.app-bar','.tab-strip']){
        assert.equal(await p.locator(selector).evaluate(el=>getComputedStyle(el,el.matches('.app-bar')?'::before':'::after').backdropFilter),'none');
      }
      const next=theme==='dark'?'light':'dark';
      await p.evaluate(nextTheme=>{
        const watch=new MutationObserver(()=>{
          if(document.documentElement.classList.contains('dark')!==(nextTheme==='dark'))return;
          watch.disconnect();
          window.firstThemeChange=window.readValuationContrast();
        });
        watch.observe(document.documentElement,{attributes:true,attributeFilter:['class']});
      },next);
      await menu.getByRole('button',{name:themeLabel[next],exact:true}).click();
      await p.waitForFunction(()=>window.firstThemeChange?.length>=12);
      const changed=await p.evaluate(()=>window.firstThemeChange);
      for(const row of changed) assert(row.ratio>=4.5, 'switch '+theme+' '+JSON.stringify(row));
      await p.keyboard.press('Escape');
      await menu.waitFor({state:'hidden'});
      await p.waitForFunction(()=>document.activeElement?.classList.contains('app-menu-trigger'));
      console.log(`PASS ${engine} 390px ${theme} first frame min=${low.toFixed(2)}:1; field edge=${Math.min(panelText.inner,panelText.outer).toFixed(2)}:1; focus=${focus.ratio.toFixed(2)}:1, high contrast=${highFocus.width}px; chart min=${Math.min(...Object.values(chart)).toFixed(2)}:1; switch to ${next} min=${Math.min(...changed.map(x=>x.ratio)).toFixed(2)}:1; solid appearance and focus return OK`);
      await p.close();
    }
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
