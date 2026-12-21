import type { MarketAnalyticsResult } from '../types';
import { CITY_NAMES, cityId } from './cities.mjs';
const columns = ['Город','Дата','Неполный день','Наблюдений цены','Медиана ₽/м²','Первых фиксаций в индексе','Снятий в индексе','Парных объявлений к предыдущему дню','Медиана парного изменения %','Циклы мониторинга','Новые ссылки (зарегистрировано)','Новые карточки','Перепроверки','Подтверждённо активные','Подтверждённо снятые','Новые снятия','Изменения цены','Неопределённые',
  'Название города','Режим данных','Период с','Период по','Окно, дней'];
const quote = (value: string | number | boolean | null | undefined) => {
  // CSV must not execute text formulas in spreadsheet apps. Negative numbers are numeric, not formula strings.
  let text = value == null ? '' : typeof value === 'boolean' ? value ? 'Да' : 'Нет' : String(value);
  if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return '"' + text.replace(/"/g,'""') + '"';
};
type Cell = string | number | boolean | null | undefined;
function marketRows(data: MarketAnalyticsResult): Cell[][] {
  const rows = data.cities.flatMap(city => city.series.map(day => [
    city.city,day.day,day.partial_day,day.count,day.median_ppm2,day.appeared,day.withdrawn,
    day.paired_previous_day_count,day.paired_previous_day_median_pct,day.monitoring?.cycles,
    day.monitoring?.new_links,day.monitoring?.new_cards,day.monitoring?.rechecked,
    day.monitoring?.confirmed_active,day.monitoring?.confirmed_removed,day.monitoring?.newly_removed,
    day.monitoring?.price_changes,day.monitoring?.unknown,
    CITY_NAMES[city.city] ?? city.city,
    (city.observation_scope ?? data.observation_scope) === 'historical_only' ? 'Архив цен (актуальность не проверялась)' : 'Наблюдения объявлений',
    data.start,data.end,data.period]));
  return [columns,...rows];
}
export function marketCsv(data: MarketAnalyticsResult) {
  return '\ufeff' + marketRows(data).map(row=>row.map(quote).join(';')).join('\r\n')+'\r\n';
}
function download(data: MarketAnalyticsResult, body: BlobPart, extension: string, type: string) {
  const url=URL.createObjectURL(new Blob([body],{type}));
  const link=document.createElement('a');
  const scope = data.cities.length === 1 ? cityId(data.cities[0].city) ?? 'market' : 'compare';
  link.href=url;link.download=`GeoEstate-${scope}-${data.start??'market'}-${data.end??'market'}.${extension}`;
  document.body.append(link);link.click();link.remove();window.setTimeout(()=>URL.revokeObjectURL(url),2000);
}

export function downloadMarketCsv(data: MarketAnalyticsResult) {
  download(data,marketCsv(data),'csv','text/csv;charset=utf-8');
}

const encode = (text: string) => new TextEncoder().encode(text);
const xml = (value: string) => value.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g,'');
const crcTable = Array.from({length:256},(_,i)=>{
  let n=i;
  for(let k=0;k<8;k++) n=n&1 ? 0xedb88320^(n>>>1) : n>>>1;
  return n>>>0;
});
function crc32(data: Uint8Array) {
  let n=0xffffffff;
  for(const byte of data) n=crcTable[(n^byte)&255]^(n>>>8);
  return (n^0xffffffff)>>>0;
}
// Uncompressed ZIP of the five required OOXML parts; numeric cells stay numeric.
// No external library or remote service is needed to export the bounded 90-day table.
function zip(files: [string,string][]) {
  const local: Uint8Array[] = [], central: Uint8Array[] = [];
  let offset=0, size=0;
  for(const [name,text] of files) {
    const filename=encode(name), contents=encode(text), crc=crc32(contents);
    const l=new Uint8Array(30+filename.length), c=new Uint8Array(46+filename.length);
    const lv=new DataView(l.buffer), cv=new DataView(c.buffer);
    lv.setUint32(0,0x04034b50,true);lv.setUint16(4,20,true);
    lv.setUint16(12,33,true);lv.setUint32(14,crc,true);lv.setUint32(18,contents.length,true);
    lv.setUint32(22,contents.length,true);lv.setUint16(26,filename.length,true);l.set(filename,30);
    cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);
    cv.setUint16(14,33,true);cv.setUint32(16,crc,true);cv.setUint32(20,contents.length,true);
    cv.setUint32(24,contents.length,true);cv.setUint16(28,filename.length,true);cv.setUint32(42,offset,true);c.set(filename,46);
    local.push(l,contents);central.push(c);offset+=l.length+contents.length;size+=c.length;
  }
  const end=new Uint8Array(22), ev=new DataView(end.buffer);
  ev.setUint32(0,0x06054b50,true);ev.setUint16(8,files.length,true);ev.setUint16(10,files.length,true);
  ev.setUint32(12,size,true);ev.setUint32(16,offset,true);
  const buffer=new ArrayBuffer(offset+size+end.length), out=new Uint8Array(buffer);
  let cursor=0;
  for(const bytes of [...local,...central,end]) {out.set(bytes,cursor);cursor+=bytes.length;}
  return buffer;
}
export function marketXlsx(data: MarketAnalyticsResult) {
  const schema='http://schemas.openxmlformats.org/spreadsheetml/2006/main';
  const rel='http://schemas.openxmlformats.org/officeDocument/2006/relationships';
  const packageRel='http://schemas.openxmlformats.org/package/2006/relationships';
  const sheet=marketRows(data).map((row,ri)=>`<row r="${ri+1}">${row.map((cell,ci)=>{
    if(cell==null)return '';
    const address=String.fromCharCode(65+ci)+(ri+1);
    if(typeof cell==='number' && Number.isFinite(cell)) return `<c r="${address}"><v>${cell}</v></c>`;
    if(typeof cell==='boolean')return `<c r="${address}" t="b"><v>${cell?1:0}</v></c>`;
    return `<c r="${address}" t="inlineStr"><is><t xml:space="preserve">${xml(String(cell))}</t></is></c>`;
  }).join('')}</row>`).join('');
  return zip([
    ['[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'],
    ['_rels/.rels',`<Relationships xmlns="${packageRel}"><Relationship Id="rId1" Type="${rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>`],
    ['xl/workbook.xml',`<workbook xmlns="${schema}" xmlns:r="${rel}"><sheets><sheet name="Аналитика" sheetId="1" r:id="rId1"/></sheets></workbook>`],
    ['xl/_rels/workbook.xml.rels',`<Relationships xmlns="${packageRel}"><Relationship Id="rId1" Type="${rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>`],
    ['xl/worksheets/sheet1.xml',`<worksheet xmlns="${schema}"><sheetData>${sheet}</sheetData></worksheet>`],
  ]);
}
export function downloadMarketXlsx(data: MarketAnalyticsResult) {
  download(data,marketXlsx(data),'xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
}
