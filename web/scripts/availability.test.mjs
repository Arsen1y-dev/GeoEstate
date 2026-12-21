import test from 'node:test';
import assert from 'node:assert/strict';
import {availabilityState,availabilityLabel,availabilityRank,valuationFields,groupOffers} from '../src/utils/availability.ts';
const now=Date.parse('2026-12-21T12:00:00Z');
const current={status:'observed',checked_at:'2026-12-21T10:00:00Z'};
test('statuses reflect actual check and historical observation separately',()=>{
 assert.equal(availabilityState(current,now),'active');
 assert.equal(availabilityState({...current,checked_at:'2026-12-20T08:00:00Z'},now),'stale');
 assert.equal(availabilityState({...current,checked_at:'2026-12-22T00:00:00Z'},now),'unchecked');
 assert.equal(availabilityState({...current,status_observed_at:'2026-12-21T11:00:00Z'},now),'unchecked');
 assert.equal(availabilityState({...current,status:'withdrawn'},now),'withdrawn');
 assert.equal(availabilityState({status:'unknown',availability:'active'},now),'unchecked');
 assert.equal(availabilityLabel({status:'withdrawn'}),'Снято');
 assert(availabilityRank({status:'withdrawn'})>availabilityRank({status:'unknown'}));
});
test('allowlisted input includes explicit false and numeric values, never identity or price fields',()=>{
 assert.deepEqual(valuationFields({area_living:19,area_kitchen:11,is_apartments:false,building_year:2024,price:1,city:'moscow',description:'private',phone:'123',rooms:1}),{area_living:19,area_kitchen:11,building_year:2024,is_apartments:false});
 assert.deepEqual(valuationFields({area_living:'19',is_apartments:'false',area_kitchen:NaN}),{});
});
test('grouping keeps separate price versions and row identities',()=>{
 const base={city:'saratov',source:'yandex',address:'Саратов, Улица 1',rooms:2,floor:3,floors_total:9,area_total:40,latitude:51,longitude:46,status:'observed',actual_price:4000000};
 const rows=[{...base,offer_id:'1'},{...base,offer_id:'2'},{...base,offer_id:'3',actual_price:4200000},{...base,offer_id:'4',city:'moscow'}];
 const grouped=groupOffers(rows);assert.equal(grouped.length,3);
 assert.deepEqual(grouped[0].relatedOffers.map(x=>x.offer_id),['2']);assert.deepEqual(grouped[0].otherPrices.map(x=>x.offer_id),['3']);assert.equal(grouped[2].offer_id,'4');
});
