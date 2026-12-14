import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isSameOffer, readDashboardRoute, routeSearch, validFilters } from '../src/utils/dashboardRoute.ts';
import { readValuationDraft, writeValuationDraft } from '../src/utils/valuationDraft.ts';

test('legacy link opens intended city/section, and re-encoding drops private query data', () => {
  const route = readDashboardRoute('?tab=anomalies&city=spb&discount=30&rooms=0&sort=price&address=personal&price=23&offerId=77', null);
  assert.equal(route.tab, 'anomalies');
  assert.equal(route.city, 'spb');
  assert.deepEqual(route.filters, { discount: '30', rooms: '0', sort: 'price' });
  assert.equal(routeSearch(route), '?section=radar&city=spb&discount=30&rooms=0&sort=price');
  assert.equal(routeSearch(readDashboardRoute('?section=typo&city=outside', null)), '?section=assessment&city=moscow');
});
test('only whitelisted choices affect map and analytics requests', () => {
  assert.deepEqual(validFilters('map',{ scale:'0',layer:'change',rooms:'0',min:'3', period:'14', status:'closed', price:'100' }),
    { layer:'change', period:'14',status:'closed',min:'3',rooms:'0' });
  assert.deepEqual(validFilters('analytics',{ period:'90',rooms:'2',source:'yandex' }), { period:'90' });
});
test('offer return is based on city, source and ID, not on ID or text alone', () => {
  const offer = { city:'spb', source:'yandex', offerId:'5531' };
  const trail = { offer, origin:'anomalies', page:2, scroll:400, filters:{discount:'30',address:'not safelisted'} };
  const parsed = readDashboardRoute('?section=map&city=spb&offerId=private', { geoestate:{map:trail} });
  assert.deepEqual(parsed.details.map, {...trail,filters:{discount:'30'}});
  assert.equal(readDashboardRoute('?section=map&city=moscow', { geoestate:{map:trail} }).details.map, undefined);
  assert(isSameOffer({city:'spb',source:'yandex',offer_id:'5531'}, offer, 'spb'));
  assert(!isSameOffer({city:'spb',source:'avito',offer_id:'5531'}, offer, 'spb'));
  assert(!isSameOffer({city:'moscow',source:'yandex',offer_id:'5531'}, offer, 'spb'));
});
test('manual draft storage isolates cities, retains incomplete input, ignores unrecognized fields, and tolerates blocked writes', () => {
  let payload = '{}', blocked = false;
  const prior = Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  try {
    Object.defineProperty(globalThis,'localStorage',{configurable:true,value:{getItem:()=>payload,setItem:(key, value)=>{
      assert.equal(key,'geoestate-manual-drafts-v1'); if (blocked) throw Error('quota'); payload=value;
    }}});
    const draft = (city, area, query) => ({ input:{city, rooms:0, area_total:area, latitude:55, longitude:37,
      description:'Ручное описание', prediction:{predicted_price:999}}, label:'', query, hasPoint:false, price:23e6, result:'ignored' });
    writeValuationDraft('moscow', draft('moscow',43,'Недописанный адрес'));
    writeValuationDraft('spb', draft('spb',61,'Невский'));
    assert.equal(readValuationDraft('moscow').query, 'Недописанный адрес');
    assert.equal(readValuationDraft('spb').input.area_total, 61);
    assert(!('prediction' in readValuationDraft('moscow').input));
    assert(!('result' in readValuationDraft('moscow')));
    writeValuationDraft('moscow');
    assert.equal(readValuationDraft('moscow'), undefined);
    assert.equal(readValuationDraft('spb').input.area_total, 61);
    blocked = true;
    writeValuationDraft('saratov', draft('saratov',55,'Черновик без записи на диск'));
    assert.equal(readValuationDraft('saratov').input.area_total, 55);
  } finally { if (prior) Object.defineProperty(globalThis,'localStorage',prior); else delete globalThis.localStorage; }
});

test('assessment restores its exact offer privately and never encodes listing fields in the URL', () => {
  const trail = { offer:{city:'moscow',source:'yandex',offerId:'130'}, origin:'anomalies', page:2, scroll:42,
    filters:{discount:'30', rooms:'2', privateAddress:'Тестовая'}};
  const data = {geoestate:{assessment:trail}};
  const route=readDashboardRoute('?section=assessment&city=moscow&address=personal&price=100&offerId=130',data);
  assert.deepEqual(route.details.assessment, {...trail,filters:{discount:'30',rooms:'2'}});
  assert.equal(routeSearch(route),'?section=assessment&city=moscow');
  assert.equal(readDashboardRoute('?section=assessment&city=spb',data).details.assessment,undefined);
  assert.equal(readDashboardRoute('?section=assessment&city=moscow',{geoestate:{assessment:{...trail,offer:{...trail.offer,source:'fake'}}}}).details.assessment,undefined);
});

test('budget handoff uses only a private token and preserves it on an exact radar offer trail', () => {
  const token = '1797250422000-2';
  const trail = { offer:{city:'moscow',source:'yandex',offerId:'130'}, origin:'anomalies', radarBudgetIntent:token };
  const shared = '?section=radar&city=moscow&discount=30&budget=6543000&radarBudgetIntent=' + token;
  const route = readDashboardRoute(shared,{geoestate:{radar:trail,radarBudgetIntent:token}});
  assert.equal(route.details.radarBudgetIntent,token);
  assert.equal(route.details.radar.radarBudgetIntent,token);
  assert.equal(routeSearch(route),'?section=radar&city=moscow&discount=30');
  assert.equal(readDashboardRoute(shared,null).details.radarBudgetIntent,undefined);
  assert.equal(readDashboardRoute(shared,{geoestate:{radarBudgetIntent:'не токен'}}).details.radarBudgetIntent,undefined);
  assert.equal(readDashboardRoute('?section=assessment&city=moscow',{geoestate:{assessment:trail}}).details.assessment.radarBudgetIntent,token);
});
