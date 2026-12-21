const assert = require('node:assert/strict');
// Synthetic UI-only coordinates and values. Routes never call marketplaces or production.
const fixtureCities = {
  moscow: { name:'Москва', center:[55.751244,37.618423], districts:132 },
  spb: { name:'Санкт-Петербург', center:[59.93428,30.335099], districts:18 },
  saratov: { name:'Саратов', center:[51.533557,46.034257], districts:6 },
  engels: { name:'Энгельс', center:[51.495,46.13], districts:0 },
};
const stamp='2026-12-13T13:05:00Z';
const day='2026-12-13';
const polygon = ([lat,lon],dy,dx) => ({type:'Polygon', coordinates:[[
  [lon-dx,lat-dy],[lon+dx,lat-dy],[lon+dx,lat+dy],[lon-dx,lat+dy],[lon-dx,lat-dy],
]]});
const districtNames = ['Первый проверочный район с достаточно длинным названием','Второй проверочный — северная часть города','Южная часть'];
const zone='8811aa7a4bfffff';
const address=(city,index=22)=>`${fixtureCities[city].name}, Тестовая улица для проверки переноса, ${index} корпус 2`;
const projection=city => ({
  city,offer_id:'7001',source:'yandex',address:address(city),price:53_000_000,rooms:2,area_total:71.9,
  latitude:fixtureCities[city].center[0],longitude:fixtureCities[city].center[1],
  url:'https://realty.yandex.ru/offer/7001/',status:'observed',observed_at:stamp,
});
const fixtureDistricts = city => Array.from({length:fixtureCities[city].districts},(_,i)=>{
  const [lat,lon]=fixtureCities[city].center;
  const point=[lat+Math.floor(i/4)*.027,lon+(i%4)*.069];
  return {type:'Feature',id:'osm-'+(i+1),properties:{name:districtNames[i]||('Проверочный район '+(i+1)),point},
    geometry:polygon(point,.013,.03)};
});
async function installMapRoutes(page, base, options={}) {
  const calls=[], unexpected=[];
  await page.route('**/*', route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname,city=url.searchParams.get('city')||'moscow';
    if (req.method()!=='GET') { unexpected.push(req.method()+':'+path); return route.abort(); }
    if (url.origin==='https://tile.openstreetmap.org') {
      return options.tilesOffline ? route.abort() : route.fulfill({contentType:'image/svg+xml',body:'<svg width="256" height="256" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="#e0e6da"/></svg>'});
    }
    if (url.origin!==base.origin) { unexpected.push(url.origin); return route.abort(); }
    if(path.startsWith('/api/')||path.startsWith('/locations/')) calls.push(url);
    if(path==='/health') return route.fulfill({json:{status:'healthy',model_loaded:true}});
    if(path.endsWith('/model-info')) return route.fulfill({json:url.searchParams.has('city') ? {
      city:'engels',market_supported:!!options.engelsMarket,live_market_supported:!!options.engelsMarket,
      map_supported:!!options.engelsMarket,forecast_supported:false,districts_supported:false} : {
      cities:{moscow:{trained_city:'moscow'},saratov:{trained_city:'saratov'},spb:{trained_city:'spb'}},
    }});
    if(path.endsWith('/market-map/layers')) {
      const centre=fixtureCities[city].center;
      return route.fulfill({json:{type:'FeatureCollection',city,resolution:Number(url.searchParams.get('resolution')||8),
        features:options.emptyZones?[]:[{type:'Feature',geometry:polygon(centre,.028,.036),
          properties:{h3_index:zone,centroid_lat:centre[0],centroid_lon:centre[1],listings_count:17,median_price_per_m2:956400,
            active_count:16,closed_count:1,unknown_count:0,infrastructure_available:false,observed_at:stamp,
            paired_count:9,change_pct:-3.5}}],
        listings_count:options.emptyZones?0:17,observed_at:stamp,period_start:'2026-12-06',period_end:day,min_pairs:3}});
    }
    if(path.includes('/market-map/areas/')) return route.fulfill({json:{items:[projection(city)],total:1,observed_at:stamp}});
    if (path.endsWith('/market-map/district-boundaries') || path.endsWith('/market-map/districts')) {
      if(city==='engels') { unexpected.push('Engels official boundary request');return route.fulfill({status:422,json:{}}); }
      const features=fixtureDistricts(city);
      if(path.endsWith('/district-boundaries')) return route.fulfill({json:{city,title:'Районы: проверочная геометрия',scope:'Проверка интерфейса',retrieved_on:day,features}});
      const empty=Number(url.searchParams.get('min_price'))>1e10,period=Number(url.searchParams.get('period')||7);
      return route.fulfill({json:{city,period,period_start:period===7?'2026-12-06':'2026-11-29',period_end:day,min_sample:3,
        listings_count:empty?0:features.length*5,districts:features.map(({id})=>({id,listings_count:empty?0:5,median_price_per_m2:empty?null:1356000,
          observed_at:empty?null:stamp,paired_count:empty?0:3,change_pct:empty?null:-3.2}))}});
    }
    if(path.startsWith('/locations/')) {
      const which=path.slice('/locations/'.length,-'.json'.length);
      return route.fulfill({json:[[address(which),...fixtureCities[which].center,'address']]});
    }
    if(path.endsWith('/offer-radar')) {
      const row=projection(city);
      return route.fulfill({json:{items:[{...row,actual_price:row.price,predicted_price:75_000_000,undervalued_pct:29.3,
           is_closed:false,snapshot_status:'observed',price_observed_at:stamp}],total_found:1,active_count:1}});
    }
    if(path.startsWith('/api/')) return route.fulfill({status:503,json:{}});
    return route.continue();
  });
  return {calls,unexpected};
}

// The browser evaluator is self-contained so it works in Chromium, WebKit and
// at altered VisualViewport offsets. Count the UNION, never sum overlays twice.
// A covering panel is counted even if translucent or partially tappable.
function measureMapInBrowser() {
  const visible = node => {
    if (!node?.getClientRects().length) return false;
    return getComputedStyle(node).visibility !== 'hidden';
  };
  const rect = e => {
    const {left,top,right,bottom}=e.getBoundingClientRect();
    return {left,top,right,bottom};
  };
  const viewport = window.visualViewport, v = viewport ?
    {left:viewport.offsetLeft,top:viewport.offsetTop,right:viewport.offsetLeft+viewport.width,bottom:viewport.offsetTop+viewport.height} :
    {left:0,top:0,right:innerWidth,bottom:innerHeight};
  const width = r => Math.max(0,r.right-r.left), height = r => Math.max(0,r.bottom-r.top);
  const area = r => width(r)*height(r);
  const intersection = (a,b) => ({left:Math.max(a.left,b.left),top:Math.max(a.top,b.top),right:Math.min(a.right,b.right),bottom:Math.min(a.bottom,b.bottom)});
  const map=document.querySelector('[data-testid="market-map"]');
  if (!visible(map)) return null;
  const mapRegion=intersection(rect(map),v);
  if (!area(mapRegion)) return null;
  const selectors = '[data-map-occluder], .market-nav, .market-bottom, .market-drawer, .market-interaction, .market-sheet, .leaflet-control, .leaflet-popup, .app-bar, .tab-strip, .app-mobile-nav, .mobile-nav, .app-bottom-bar';
  const obstructions = [...document.querySelectorAll(selectors)].filter(visible).flatMap(e => {
    // The sheet can be animated using transforms; its rendered box already
    // captures that offset. Account for clipped children such as legends.
    let r=intersection(rect(e),mapRegion);
    for (let p=e.parentElement; p && p!==document.body; p=p.parentElement) {
      const css=getComputedStyle(p);
      if (/(hidden|clip|auto|scroll)/.test(css.overflowX+css.overflowY)) r=intersection(r,rect(p));
    }
    return area(r)?[{e,r}]:[];
  });
  const mergeRanges = ranges => ranges.sort(([a],[b])=>a-b).reduce((all,next)=>{
    const last=all.at(-1);
    if(!last||last[1]<next[0])all.push(next.slice());
    else last[1]=Math.max(last[1],next[1]);
    return all;
  },[]);
  const xs=[...new Set(obstructions.flatMap(({r})=>[r.left,r.right]))].sort((a,b)=>a-b);
  const excluded=xs.slice(1).reduce((sum,x,i)=>{
    const l=xs[i],ranges=obstructions.filter(({r})=>r.left<x&&r.right>l).map(({r})=>[r.top,r.bottom]);
    return sum+(x-l)*mergeRanges(ranges).reduce((total,[a,b])=>total+b-a,0);
  },0);
  const mid=(mapRegion.left+mapRegion.right)/2;
  const vertical = mergeRanges(obstructions.filter(({r})=>r.left<=mid&&r.right>mid).map(({r})=>[r.top,r.bottom]));
  let cursor=mapRegion.top,max=0;
  for(const [a,b] of vertical){max=Math.max(max,a-cursor);cursor=b;}
  max=Math.max(max,mapRegion.bottom-cursor);
  const free=Math.max(0,area(mapRegion)-excluded);
  const rounded=n=>Math.round(n*100)/100;
  return {map:{width:rounded(width(mapRegion)),height:rounded(height(mapRegion)),area:rounded(area(mapRegion))},
    viewport:{width:rounded(width(v)),height:rounded(height(v)),area:rounded(area(v))},
    freePx2:rounded(free),freeMapPct:rounded(100*free/area(mapRegion)),freeViewportPct:rounded(100*free/area(v)),
    equivalentFullWidthHeight:rounded(free/width(mapRegion)),centerContinuousHeight:rounded(max),
    covered:obstructions.map(({e,r})=>({part:e.getAttribute('data-map-occluder')||e.className,area:rounded(area(r))})),
  };
}

const phoneMatrix=[[320,568],[360,640],[360,800],[375,667],[375,812],[390,844],[393,852],[402,874],[412,915],[414,896],[428,926],[430,932],[440,956],[568,320],[667,375],[844,390],[874,402],[956,440]];
module.exports={installMapRoutes,measureMapInBrowser,phoneMatrix,fixtureCities,address};
