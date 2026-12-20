import L from 'leaflet';
import rooms from '../src/data/engels-rooms-archive.json';
import 'leaflet/dist/leaflet.css';
const el = selector => document.querySelector(selector);
const fmt = n => n.toLocaleString('ru-RU');
const norm = s => s.toLowerCase().replaceAll('ё','е').replace(/[^а-я0-9]/g,'');
const labels = {schools:'Школы',parks:'Парки',healthcare:'Медицина',malls:'Торговля',bus:'Остановки',kindergarten:'Детские сады'};
async function start(){
  const data = await (await fetch('/engels-atlas.json')).json();
  if(data.city!=='engels'||data.scope!=='historical_only') throw Error();
  el('#period').textContent = data.start+' — '+data.end+' · '+data.count+' архивных предложений с координатами. Цены продавцов, актуальность не проверена.';
  el('#rooms').textContent = 'Медианы по всему архиву · '+fmt(rooms.price_observations)+' предложений за '+rooms.period.first_day+' — '+rooms.period.last_day;
  for (const group of rooms.groups) {
    const row = document.createElement('p');
    row.textContent = (group.rooms==='0'?'Студии':group.rooms+' комн.')+' · '+fmt(group.median_ppm2)+' ₽/м² · '+group.count+' шт.';
    el('#medians').append(row);
  }
  const map = L.map('map').setView([51.49,46.12],12);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© OpenStreetMap contributors'}).addTo(map);
  const cells=L.featureGroup().addTo(map);
  function paint(){
    cells.clearLayers();
    const rows=data.layers[el('select').value];
    const prices=rows.map(r=>r.ppm), min=Math.min(...prices),max=Math.max(...prices);
    el('#range').textContent=fmt(min)+' — '+fmt(max)+' ₽/м²';
    el('#summary').textContent='Выберите ячейку на карте, чтобы увидеть медиану цен и расстояния до инфраструктуры.';
    for(const row of rows){
      const f=(row.ppm-min)/(max-min||1);
      const polygon=L.polygon(row.polygon,{weight:1,color:'#17485d',fillOpacity:.77,fillColor:'hsl('+(155+58*f)+' 60% '+(78-54*f)+'%)'}).addTo(cells);
      polygon.bindTooltip(fmt(row.ppm)+' ₽/м²');
      polygon.on('click',()=>{
        el('#summary').innerHTML='<h2>Медиана цены предложения</h2><strong>'+fmt(row.ppm)+' ₽/м²</strong><p>'+row.count+' объявлений · доступность '+row.access+'/100</p>'+Object.entries(labels).map(([k,v])=>v+' · '+fmt(row.dist[k])+' м').join('<br>');
        polygon.bindPopup(fmt(row.ppm)+' ₽/м² · '+row.count+' объявлений').openPopup();
      });
    }
    if(rows.length)map.fitBounds(cells.getBounds(),{padding:[18,18]});
  }
  paint(); el('select').onchange=paint;
  for(const [name] of data.addresses)el('datalist').append(new Option(name,name));
  let marker;
  el('form').onsubmit=e=>{
    e.preventDefault();
    if(marker)marker.remove();
    const q=norm(el('input').value);
    const matches=data.addresses.filter(([n])=>norm(n)===q);
    if(matches.length!==1){el('#result').textContent='Выберите точный адрес из списка.';return;}
    const [name,y,x]=matches[0];
    el('#result').textContent=name+(y&&x?' · ГАР и OpenStreetMap':' · Адрес подтверждён ГАР. Точка не проверена.');
    if(y&&x){map.setView([y,x],16);marker=L.circleMarker([y,x],{color:'#ac3b13',fillOpacity:1}).addTo(map);el('#map').scrollIntoView({block:'nearest'});}
  };
}
start().catch(()=>{el('#period').textContent='Не удалось открыть архив. Повторите попытку позже.'});
