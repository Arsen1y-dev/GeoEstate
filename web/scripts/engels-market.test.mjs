import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cityArchiveAvailable, cityForecastAvailable, cityLiveMarketAvailable, cityMapAvailable, cityMarketAvailable, addressMatchesMarket, isEngelsAddress } from '../src/utils/cities.mjs';
import { readDashboardRoute, offerIdentity, routeSearch } from '../src/utils/dashboardRoute.ts';
import { readValuationDraft, writeValuationDraft } from '../src/utils/valuationDraft.ts';

test('Engels retains its own URL, review and capability without inheriting Saratov', () => {
  const route=readDashboardRoute('?section=assessment&city=engels&offer_id=secret',null);
  assert.equal(route.city,'engels');
  assert.equal(routeSearch(route),'?section=assessment&city=engels');
  assert.equal(offerIdentity({city:'engels',source:'yandex',offer_id:'71'},'saratov').city,'engels');
  assert.equal(cityMarketAvailable('engels',null),false);
  assert.equal(cityForecastAvailable('engels',{cities:{saratov:{forecast_supported:true}}}),false);
  const auth = { cities:{engels:{market_supported:true,live_market_supported:true,forecast_supported:true,trained_city:'saratov'}} };
  assert.equal(cityMarketAvailable('engels',auth),true);
  assert.equal(cityMapAvailable('engels',auth),false);
  assert.equal(cityMapAvailable('engels',{cities:{engels:{market_supported:false,map_supported:true}}}),false);
  assert.equal(cityForecastAvailable('engels',auth),false);
  assert.equal(cityForecastAvailable('engels',{cities:{engels:{...auth.cities.engels,trained_city:'engels'}}}),true);
  assert.equal(cityForecastAvailable('saratov',null),true);
  assert.equal(cityMarketAvailable('engels',{cities:{engels:{market_supported:'true'}}}),false);
  const archive={cities:{engels:{market_supported:true,map_supported:true,forecast_supported:true,trained_city:'engels',market_observation_scope:'historical_only'}}};
  assert(cityArchiveAvailable('engels',archive));
  assert(!cityLiveMarketAvailable('engels',archive));
  assert(cityMarketAvailable('engels',archive));
  assert(!cityMapAvailable('engels',archive));
  assert(!cityForecastAvailable('engels',archive));
  const both = {cities:{engels:{...archive.cities.engels,live_market_supported:true,forecast_supported:false}}};
  assert(cityArchiveAvailable('engels',both));
  assert(cityLiveMarketAvailable('engels',both));
  assert(cityMapAvailable('engels',both));
  assert(!cityForecastAvailable('engels',both));
  assert(!cityLiveMarketAvailable('engels',{cities:{engels:{market_supported:true,live_market_supported:'true'}}}));
  assert.equal(routeSearch(readDashboardRoute('?section=analytics&city=engels&scope=archive&offer_id=should-not-be-in-link',null)),
    '?section=analytics&city=engels&scope=archive');
  assert.equal(routeSearch(readDashboardRoute('?section=analytics&city=saratov&scope=archive',null)), '?section=analytics&city=saratov');
});

test('locality match uses town, not similarly named streets or the municipality', () => {
  for (const address of ['Энгельс, Степная ул., 11','Саратовская обл., Энгельсский район, г. Энгельс, Транспортная ул., 8']) {
    assert.equal(isEngelsAddress(address),true);
    assert.equal(addressMatchesMarket('saratov',address),false);
    assert.equal(addressMatchesMarket('engels',address),true);
  }
  assert.equal(isEngelsAddress('Маркс, улица Энгельса, 2'),false);
  assert.equal(isEngelsAddress('Саратовская область, Энгельсский район, пос. Пробуждение'),false);
  assert.equal(addressMatchesMarket('engels','Саратов, Московская улица, 9'),false);
  assert.equal(addressMatchesMarket('saratov','Саратов, Московская улица, 9'),true);
});

test('Engels draft never aliases Saratov', () => {
  let payload = '{}';
  const descriptor = Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  try {
    Object.defineProperty(globalThis,'localStorage',{configurable:true,value:{getItem:()=>payload,setItem:(_,s)=>{payload=s}}});
    for (const [city,area] of [['engels',42],['saratov',51]]) {
      writeValuationDraft(city,{ input:{city,rooms:2, area_total:area, latitude:51.49, longitude:46.13},label:'',query:'',hasPoint:false });
    }
    assert.equal(readValuationDraft('engels').input.area_total,42);
    assert.equal(readValuationDraft('saratov').input.area_total,51);
  } finally { if (descriptor) Object.defineProperty(globalThis,'localStorage',descriptor); else delete globalThis.localStorage; }
});
