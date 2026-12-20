import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
const atlas=JSON.parse(readFileSync(new URL('../public/engels-atlas.json',import.meta.url)));
test('Engels atlas exposes only archival cells and address labels',()=>{
  assert.equal(atlas.city,'engels');
  assert.equal(atlas.scope,'historical_only');
  assert.doesNotMatch(JSON.stringify(atlas),/offer_id|seller_name|photos|phone|https?:/);
  const names=new Set();
  for(const [name,...coords] of atlas.addresses){
    assert.ok(name && !names.has(name));
    names.add(name);
    assert.ok(!coords.length || (coords.length===2 && coords.every(Number.isFinite)));
  }
  for(const res of [7,8,9]){
    const cells=atlas.layers[res];
    assert.ok(cells.length && cells.reduce((n,r)=>n+r.count,0)<=atlas.count);
    assert.ok(cells.every(r=>r.count>=10 && r.ppm>0 && r.polygon.length>=5));
  }
});
