import assert from 'node:assert/strict';
import { test } from 'node:test';
import { marketCsv, marketXlsx } from '../src/utils/marketExport.ts';

const payload = (city, scope) => ({
  start:'2026-11-22',end:'2026-12-21',period:30,observation_scope:scope,
  cities:[{city,series:[
    {day:'2026-12-19',covered:true,count:3,partial_day:false,median_ppm2:119000,appeared:1,withdrawn:0,paired_previous_day_count:3,paired_previous_day_median_pct:-2.5,monitoring:{cycles:4,new_links:0,new_cards:2,rechecked:9,confirmed_active:8,confirmed_removed:1,newly_removed:1,price_changes:3,unknown:0}},
    {day:'2026-12-20',covered:false,count:0,partial_day:false,median_ppm2:null,appeared:null,withdrawn:null},
    {day:'2026-12-21',covered:true,count:4,partial_day:true,median_ppm2:120000,appeared:1,withdrawn:0,paired_previous_day_count:null,paired_previous_day_median_pct:null}
  ]}]
});

function unzipStored(blob) {
  const view=new DataView(blob), bytes=new Uint8Array(blob), out={};
  let pos=0; const decoder=new TextDecoder();
  while (view.getUint32(pos,true)===0x04034b50) {
    assert.equal(view.getUint16(pos+8,true),0);
    const size=view.getUint32(pos+18,true),len=view.getUint16(pos+26,true),extra=view.getUint16(pos+28,true);
    const name=decoder.decode(bytes.slice(pos+30,pos+30+len));
    const start=pos+30+len+extra;
    out[name]=decoder.decode(bytes.slice(start,start+size));
    pos=start+size;
  }
  return out;
}

test('CSV appends actual selected city and explicit period/scope metadata, preserving numeric and empty cells',()=>{
  const text=marketCsv(payload('spb'));
  assert.ok(text.startsWith('\ufeff"Город";"Дата";"Неполный день"'));
  const [header,first,gap,partial]=text.split('\r\n');
  assert.match(header,/"Название города";"Режим данных";"Период с";"Период по";"Окно, дней"$/u);
  const suffix='"Санкт-Петербург";"Наблюдения объявлений";"2026-11-22";"2026-12-21";"30"';
  assert.equal(first,'"spb";"2026-12-19";"Нет";"3";"119000";"1";"0";"3";"-2.5";"4";"0";"2";"9";"8";"1";"1";"3";"0";'+suffix);
  assert.equal(gap,'"spb";"2026-12-20";"Нет";"0";'+Array(14).fill('""').join(';')+';'+suffix);
  assert.match(partial,/^"spb";"2026-12-21";"Да";"4";"120000";"1";"0";"";"";/u);
  assert.match(marketCsv(payload('moscow')),/"Москва";"Наблюдения объявлений"/u);
  assert.match(marketCsv(payload('engels','historical_only')),/"Энгельс";"Архив цен \(актуальность не проверялась\)"/u);
});

test('XLSX stores same metadata with typed numbers and genuine missing observations',()=>{
  const sheets=unzipStored(marketXlsx(payload('spb')));
  const xml=sheets['xl/worksheets/sheet1.xml'];
  assert.match(xml,/<c r="S1" t="inlineStr"><is><t xml:space="preserve">Название города<\/t>/u);
  assert.match(xml,/<c r="S2" t="inlineStr"><is><t xml:space="preserve">Санкт-Петербург<\/t>/u);
  assert.match(xml,/<c r="T2" t="inlineStr"><is><t xml:space="preserve">Наблюдения объявлений<\/t>/u);
  assert.match(xml,/<c r="U2" t="inlineStr"><is><t xml:space="preserve">2026-11-22<\/t>/u);
  assert.match(xml,/<c r="V2" t="inlineStr"><is><t xml:space="preserve">2026-12-21<\/t>/u); // fixed below
  assert.match(xml,/<c r="W2"><v>30<\/v><\/c>/u);
  assert.match(xml,/<c r="I2"><v>-2\.5<\/v><\/c>/u);
  assert.match(xml,/<c r="C4" t="b"><v>1<\/v><\/c>/u);
  assert.match(xml,/<c r="D3"><v>0<\/v><\/c>/u);
  assert.doesNotMatch(xml,/<c r="E3"/u);
});
