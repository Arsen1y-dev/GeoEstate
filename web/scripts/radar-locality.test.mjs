import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addressMatchesMarket, cityAddressVerdict } from '../src/utils/cities.mjs';

const cases = [["saratov","Саратов, улица Лазарева, 10",true,"city"],
  ["saratov","Саратовская область, г. Саратов, улица Московская, 1",true,"region then city"],
  ["saratov","410012, город Саратов, улица Энгельса, 9",true,"postal index and homonym"],
  ["saratov","Саратов, Энгельса улица, 9",true,"postpositive street descriptor"],
  ["saratov","Саратов, улица Балаково, 8",true,"city-shaped street name"],
  ["saratov","Саратов, проспект Имени Энгельса, 2",true,"personal name inside street"],
  ["saratov","улица Энгельса, дом 17",true,"unproven city, not contradiction"],
  ["saratov","ЖК Вольск, Московская улица, 4",true,"building name not locality"],
  ["saratov","г. Энгельс, улица Мира, 2",false,"known other city"],
  ["saratov","  Г. БАЛАКОВО , улица Мира, 4",false,"north capital and NBSP"],
  ["saratov","Маркс ул. Мира, 3",false,"known city before inline street"],
  ["saratov","Вольск, улица Мира, 21",false,"other city exact token"],
  ["saratov","Балашов, Московская улица, 8",false,"other city exact token"],
  ["saratov","Саратовская обл., Балаковский р-н, г. Балаково, улица Мира, 1",false,"region not city"],
  ["saratov","улица Мира, 3, г. Балаково",false,"explicit city last"],
  ["saratov","Советский район, рабочий посёлок Степное, улица Кирова, 1",false,"typed known separate locality"],
  ["saratov","Саратов, Энгельс, улица Мира, 2",false,"competing city labels"],
  ["engels","Саратов, улица Энгельса, 9",false,"same street not city"],
  ["engels","Маркс, улица Энгельса, 2",false,"same street not city"],
  ["engels","Саратовская обл., Энгельсский район, пос. Пробуждение",false,"typed known separate locality"],
  ["engels","Саратовская область, Энгельсский район, г. Энгельс, улица Мира, 2",true,"city distinct from district"],
  ["engels","г. Энгельс, проспект Фридриха Энгельса, 1",true,"city and homonym"],
  ["spb","Санкт-Петербург, проспект Энгельса, 42",true,"existing market and homonym"],
  ["moscow","Саратовская улица, 1",true,"adjectival street name"],
  ["moscow","Москва, Саратовская улица, 1",true,"existing market"],
  ["saratov","Саратов; Энгельс, улица Мира, 2",false,"semicolon conflict"],
  ["engels","Саратов\nЭнгельс, улица Мира, 2",false,"newline conflict"],
  ["saratov","Саратов, улица Энгельса, 12/2",true,"house slash remains a component"]];

test('locality ignores streets and administrative prefixes but rejects explicit conflicts', () => {
  for (const [city, address, allow, reason] of cases) assert.equal(addressMatchesMarket(city,address), allow, reason);
  assert.equal(cityAddressVerdict('saratov', 'улица Энгельса, 12/2'),'unknown');
  assert.equal(cityAddressVerdict('saratov', 'Саратов; Энгельс, улица Мира, 2'),'conflict');
  assert.equal(cityAddressVerdict('saratov', 'г. Балаково, улица Мира, 2'),'foreign');
});
