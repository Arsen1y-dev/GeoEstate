import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { Search, X } from 'lucide-react';
import L from 'leaflet';
import type { FeatureCollection, MultiPolygon, Polygon } from 'geojson';
import type { MarketMapQuery } from '../types';
import { formatNum } from '../utils/format';
import { changeColor } from '../utils/marketMap';
import { marketScale } from '../utils/marketScale';
import { radarDayLabel } from '../utils/radar';
import { deltaText, marketDate, type MapSelection } from './MarketMapArea';

type Point = [number, number];
type Geometry = Polygon | MultiPolygon;
export type DistrictFeature = GeoJSON.Feature<Geometry, { name: string; point: Point; okrug?: string | null }> & { id: string };
type DistrictBoundary = {
  city: string; title: string; scope: string; features: DistrictFeature[]; retrieved_on: string;
};
type DistrictObservation = { id: string; listings_count: number; median_price_per_m2: number | null;
  observed_at: string | null; paired_count: number; change_pct: number | null };
type DistrictReport = { city: string; period: number; period_start: string | null; period_end: string | null;
  districts: DistrictObservation[]; min_sample: number; listings_count: number };
type Load<T> = { key: string; status: 'loading' | 'ready' | 'error'; data?: T };

const mapUrl = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '') + '/api/v1/market-map';
const noBoundaries: DistrictFeature[] = [];
const districtIds = /^osm-\d+$/;
const count = (value: unknown) => Number.isInteger(value) && Number(value) >= 0;
const validNumber = (value: unknown) => typeof value === 'number' && Number.isFinite(value);
const nullableNumber = (value: unknown) => value === null || validNumber(value);
const day = (value: unknown) => value === null || (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)));
const unique = (values: string[]) => new Set(values).size === values.length;
const snapshotCache = new Map<string, DistrictBoundary>();
const startsAt = (value: string) => value.trim().toLocaleLowerCase('ru-RU').replace(/ё/g, 'е');
function validGeometry(geometry?: Geometry) {
  if (!geometry) return false;
  const polygons = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.type === 'MultiPolygon' ? geometry.coordinates : [];
  return Array.isArray(polygons) && !!polygons.length && polygons.every(poly => Array.isArray(poly) && !!poly.length &&
    poly.every(ring => Array.isArray(ring) && ring.length >= 4 && ring.every(point => Array.isArray(point) &&
      point.length === 2 && point.every(validNumber)) && ring[0][0] === ring.at(-1)?.[0] && ring[0][1] === ring.at(-1)?.[1]));
}
async function districtGet(path: string, query: URLSearchParams, signal: AbortSignal) {
  const response = await fetch(`${mapUrl}/${path}?${query}`, { signal });
  if (!response.ok) throw new Error('districts');
  return response.json();
}
async function getBoundaries(city: string, signal: AbortSignal): Promise<DistrictBoundary> {
  const expected = ({ moscow: 132, spb: 18, saratov: 6 } as Record<string, number>)[city];
  const body: DistrictBoundary = await districtGet('district-boundaries', new URLSearchParams({ city }), signal);
  if (!body || body.city !== city || typeof body.title !== 'string' || typeof body.scope !== 'string' || !day(body.retrieved_on) ||
      !Array.isArray(body.features) || body.features.length !== expected || !body.features.every(row => row &&
        typeof row.id === 'string' && districtIds.test(row.id) && typeof row.properties?.name === 'string' &&
        row.properties.name.trim() && Array.isArray(row.properties.point) && row.properties.point.length === 2 &&
        row.properties.point.every(validNumber) && validGeometry(row.geometry)) || !unique(body.features.map(row => row.id))) throw new Error('district boundaries');
  return body;
}
async function getDistrictReport(query: MarketMapQuery, period: number, signal: AbortSignal): Promise<DistrictReport> {
  const { resolution: _resolution, ...fields } = query;
  const params = new URLSearchParams({ period: String(period) });
  for (const [k,v] of Object.entries(fields)) if (v !== undefined) params.set(k, String(v));
  const body: DistrictReport = await districtGet('districts', params, signal);
  if (!body || body.city !== query.city || body.period !== period || !day(body.period_start) || !day(body.period_end) ||
      (body.period_start && body.period_end && body.period_start > body.period_end) ||
      !count(body.min_sample) || Number(body.min_sample) < 1 || !count(body.listings_count) || !Array.isArray(body.districts) ||
      !body.districts.every(row => row && typeof row.id === 'string' && districtIds.test(row.id) &&
        count(row.listings_count) && count(row.paired_count) && nullableNumber(row.median_price_per_m2) &&
        (row.median_price_per_m2 === null || row.median_price_per_m2 > 0) && nullableNumber(row.change_pct) &&
        (row.observed_at === null || typeof row.observed_at === 'string' && Number.isFinite(Date.parse(row.observed_at)))) ||
      !unique(body.districts.map(row => row.id))) throw new Error('district observations');
  return body;
}

export function useDistrictMap(query: MarketMapQuery, period: number, visible: boolean, refresh: number) {
  const [shapes, setShapes] = useState<Load<DistrictBoundary>>();
  const [stats, setStats] = useState<Load<DistrictReport>>();
  const reportKey = JSON.stringify([query, period, refresh]);
  const successfulReport = useRef<string>(null);
  useEffect(() => {
    if (!visible) return;
    const cached = snapshotCache.get(query.city);
    if (cached) { setShapes({ key: query.city, status: 'ready', data: cached }); return; }
    const controller = new AbortController();
    const timer = window.setTimeout(() => { controller.abort(); setShapes({ key: query.city, status: 'error' }); }, 14000);
    setShapes({ key: query.city, status: 'loading' });
    void getBoundaries(query.city, controller.signal).then(result => {
      if (!controller.signal.aborted) {
        snapshotCache.set(query.city, result);
        setShapes({ key: query.city, status: 'ready', data: result });
      }
    }).catch(() => { if (!controller.signal.aborted) setShapes({ key: query.city, status: 'error' }); })
      .finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [query.city, visible, refresh]);
  useEffect(() => {
    if (!visible || successfulReport.current === reportKey) return;
    successfulReport.current = null;
    const controller = new AbortController();
    const timer = window.setTimeout(() => { controller.abort(); setStats({ key: reportKey, status: 'error' }); }, 30000);
    setStats({ key: reportKey, status: 'loading' });
    void getDistrictReport(query, period, controller.signal).then(result => {
      if (!controller.signal.aborted) {
        successfulReport.current = reportKey;
        setStats({ key: reportKey, status: 'ready', data: result });
      }
    }).catch(() => { if (!controller.signal.aborted) setStats({ key: reportKey, status: 'error' }); })
      .finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [reportKey, query, period, visible]);

  const metadata = shapes?.key === query.city ? shapes?.data : undefined;
  const report = stats?.key === reportKey ? stats?.data : undefined;
  const features = metadata?.features ?? noBoundaries;
  const byId = useMemo(() => new Map(features.map(row => [row.id, row])), [features]);
  const rows = useMemo(() => new Map(report?.districts.map(row => [row.id, row]) ?? []), [report]);
  const malformed = !!(metadata && report && (rows.size !== byId.size || [...rows.keys()].some(id => !byId.has(id))));
  const status = stats?.key !== reportKey ? 'loading' : malformed ? 'error' : stats.status;
  return { features, byId, rows, period, report: malformed ? undefined : report, metadata,
    boundaryStatus: shapes?.key === query.city ? shapes.status : 'loading', status } as const;
}
export type DistrictMap = ReturnType<typeof useDistrictMap>;

function inside(ring: number[][], latitude: number, longitude: number) {
  let yes = false;
  for (let i=0, j=ring.length-1;i<ring.length;j=i++) {
    const [x,y]=ring[i], [u,v]=ring[j];
    if ((y>latitude)!==(v>latitude) && longitude<(u-x)*(latitude-y)/(v-y)+x) yes=!yes;
  }
  return yes;
}
export function findDistrict(features: DistrictFeature[], lat: number, lon: number) {
  const hits = features.filter(feature => (feature.geometry.type === 'Polygon' ? [feature.geometry.coordinates] : feature.geometry.coordinates)
    .some(([shell,...holes]) => inside(shell,lat,lon) && !holes.some(ring=>inside(ring,lat,lon))));
  return hits.length === 1 ? hits[0] : undefined;
}
export function districtSelection(feature: DistrictFeature): MapSelection {
  return { cell: feature.id, label: feature.properties.name, point: feature.properties.point };
}

export function useDistrictPolygons(mapRef: RefObject<L.Map|null>, layer: DistrictMap, enabled: boolean, metric: 'price' | 'density' | 'change',
  selected: MapSelection | undefined, pins: MapSelection[], onSelect: (selection: MapSelection) => void) {
  const scale = useMemo(() => marketScale(metric === 'density' ? 'density' : 'price', [...layer.rows.values()]
    .filter(row => metric === 'density' ? row.listings_count > 0 : row.median_price_per_m2 !== null)
    .map(row => ({ listings_count: row.listings_count, median_price_per_m2: row.median_price_per_m2 ?? undefined }))), [layer.rows, metric]);
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !enabled || !layer.features.length) return;
    const data: FeatureCollection<Geometry, DistrictFeature['properties']> = { type: 'FeatureCollection', features: layer.features };
    const group = L.geoJSON(data, {
      style: (item) => {
        const id = item?.id, stats = layer.status === 'ready' && typeof id === 'string' ? layer.rows.get(id) : undefined;
        const known = !!stats && (metric === 'density' ? stats.listings_count > 0 :
          metric === 'change' ? stats.change_pct != null : stats.median_price_per_m2 != null);
        const color = stats && known ? metric === 'change' ? changeColor(stats.change_pct)
          : scale.colorOf({ listings_count: stats.listings_count, median_price_per_m2: stats.median_price_per_m2 ?? undefined })
          : '#78818d';
        const emphasized = id === selected?.cell || pins.some(pin => pin.cell === id);
        const muted = !!(selected || pins.length) && !emphasized;
        return { color: emphasized ? '#1e5ab4' : '#f1f3f5', weight: emphasized ? 3 : 1.3, opacity: muted ? .52 : .9, fillColor: color,
          fillOpacity: known ? (muted ? .37 : .62) : muted ? .17 : .28,
          className: ['market-shape', 'market-district', !known ? 'market-shape-unknown' : '', muted ? 'market-shape-muted' : '', emphasized ? 'market-shape-emphasis' : ''].filter(Boolean).join(' ') };
      },
      onEachFeature: (item, path) => {
        const row = item as DistrictFeature;
        const tooltip = document.createElement('span');
        tooltip.textContent = row.properties.name;
        path.bindTooltip(tooltip,{ sticky: true, className:'market-tooltip' });
        path.on('add', () => (path as L.Path).getElement()?.setAttribute('data-district-id', row.id));
        path.on('click', () => onSelect(districtSelection(row)));
      },
    }).addTo(map);
    pins.forEach((pin, index) => {
      const row = layer.byId.get(pin.cell);
      if (row) L.marker(row.properties.point, {
        icon: L.divIcon({ className: 'market-pin-tag', html: index === 0 ? 'А' : 'Б', iconSize: [23,23] }),
        interactive: false, keyboard: false,
      }).addTo(group);
    });
    return () => { group.remove(); };
  }, [mapRef, enabled, layer.features, layer.rows, layer.byId, layer.status, metric, selected?.cell, pins, scale, onSelect]);
  return scale;
}

export function DistrictSearch({ features, onSelect }: { features: DistrictFeature[]; onSelect: (feature: DistrictFeature) => void }) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const normalized = startsAt(query);
  const matches = useMemo(() => features.filter(feature => !normalized || startsAt(feature.properties.name).includes(normalized))
    .sort((a,b) => Number(!startsAt(a.properties.name).startsWith(normalized))-Number(!startsAt(b.properties.name).startsWith(normalized)) ||
      a.properties.name.localeCompare(b.properties.name,'ru')).slice(0, 9), [features, normalized]);
  function choose(feature: DistrictFeature) {
    setOpen(false); setActive(-1); setQuery(feature.properties.name); onSelect(feature);
  }
  return <div className="district-search">
    <label htmlFor="market-district-name">Поиск района</label>
    <div><Search size={16} aria-hidden="true"/><input className="calc-field" id="market-district-name" type="search" role="combobox"
      aria-autocomplete="list" aria-expanded={open && !!matches.length} aria-controls={open && matches.length ? 'market-district-options' : undefined}
      aria-activedescendant={open && active >= 0 && active < matches.length ? `market-district-${matches[active].id}` : undefined}
      autoComplete="off" placeholder="Название района" value={query} onChange={event => {
        setQuery(event.target.value); setOpen(true); setActive(-1);
      }} onFocus={() => setOpen(true)} onBlur={() => {setOpen(false);setActive(-1);}} onKeyDown={event => {
        if (event.key === 'Escape' && open) { event.preventDefault(); setOpen(false); setActive(-1); return; }
        if (!matches.length) return;
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault(); setOpen(true);
          setActive(old => event.key === 'ArrowDown' ? (old + 1) % matches.length : old <= 0 ? matches.length - 1 : old - 1);
        } else if (event.key === 'Enter' && open) { event.preventDefault(); choose(matches[active >= 0 ? active : 0]); }
      }} /></div>
    {open && features.length > 0 && (matches.length ? <ul role="listbox" id="market-district-options" aria-label="Найденные районы">
      {matches.map((feature,index) => <li role="option" aria-selected={active === index} id={`market-district-${feature.id}`} key={feature.id}
        onMouseDown={event=>event.preventDefault()} onClick={()=>choose(feature)}>
        {feature.properties.name}{feature.properties.okrug && <small>{feature.properties.okrug}</small>}
      </li>)}
      {!normalized && features.length>9 && <li aria-hidden="true" className="market-muted">Введите название, чтобы найти другие районы.</li>}
    </ul> : <p role="status" className="market-muted district-no-results">Такого района нет в списке.</p>)}
  </div>;
}

export function DistrictReportPeriod({ report, period }: { report?: DistrictReport; period?: number }) {
  if (!report && period) return <>Период: {period} дней</>;
  return report?.period_start && report.period_end
    ? <>{radarDayLabel(report.period_start)} — {radarDayLabel(report.period_end)}</> : <>Нет дат наблюдений</>;
}

function DistrictValues({ layer, id }: { layer: DistrictMap; id: string }) {
  const row = layer.status === 'ready' ? layer.rows.get(id) : undefined;
  if (!row) return <p className="market-muted" role={layer.status === 'error' ? 'alert' : 'status'}>
    {layer.status === 'error' ? 'Не удалось прочитать наблюдения.' : 'Загружаем наблюдения…'}</p>;
  const empty = row.listings_count === 0;
  return <>
    {empty && <p className="market-muted">Нет наблюдений по текущим фильтрам.</p>}
    <dl className="market-details">
      <div><dt>Объявления</dt><dd>{formatNum(row.listings_count)}</dd></div>
      <div><dt>Медиана цены</dt><dd>{row.median_price_per_m2 === null ? (empty ? 'Нет данных' : 'Мало данных') : `${formatNum(row.median_price_per_m2)} ₽/м²`}</dd></div>
      <div><dt>Последнее наблюдение</dt><dd>{row.observed_at ? marketDate(row.observed_at) : 'Нет даты'}</dd></div>
      <div><dt>Изменение цены</dt><dd>{row.change_pct === null ? (empty ? 'Нет данных' : 'Мало истории') : deltaText(row.change_pct)} · {row.paired_count} пар</dd></div>
    </dl>
  </>;
}

export function DistrictPanels({ layer, selected, compare, pins, onClose, onToggle, onCompare, onRetry }: {
  layer: DistrictMap; selected?: MapSelection; compare: boolean; pins: MapSelection[];
  onClose: () => void; onToggle: (selection: MapSelection) => void; onCompare: () => void; onRetry: () => void;
}) {
  if (!compare && !selected) return null;
  const pinned = !!selected && pins.some(pin => pin.cell === selected.cell);
  return <aside aria-label={compare ? 'Сравнение районов' : 'Показатели выбранного района'} tabIndex={-1}
    className="market-float market-drawer market-area-drawer district-drawer" data-testid={compare ? 'market-map-compare' : 'market-map-area'}>
    <header className="market-drawer-head">
      <div><h2>{compare ? 'Сравнение районов' : selected?.label}</h2>
        <p><DistrictReportPeriod report={layer.report} period={layer.period} /></p></div>
      <button type="button" className="theme-control" aria-label={compare ? 'Закрыть сравнение' : 'Закрыть сведения о районе'} onClick={onClose}><X size={18} aria-hidden="true" /></button>
    </header>
    <div className="market-drawer-scroll district-drawer-scroll">
      {layer.status === 'error' && <button type="button" className="control-button" onClick={onRetry}>Повторить загрузку наблюдений</button>}
      {compare ? <>
        {pins.length < 2 && <p className="market-muted">Найдите или выберите {pins.length ? 'второй район' : 'два района'} и добавьте к сравнению.</p>}
        <div className="market-compare-grid district-pair">{pins.map((pin, index) => <section key={pin.cell} className="market-compare-column">
          <h3><span>{index ? 'Б' : 'А'}</span> {pin.label}</h3>
          <DistrictValues layer={layer} id={pin.cell}/>
          <button type="button" className="link-action" onClick={()=>onToggle(pin)} aria-label={`Убрать из сравнения: ${pin.label}`}>Убрать</button>
        </section>)}</div>
        {pins.length === 2 && <p className="market-muted">Один период и одни фильтры для обоих районов.</p>}
      </> : selected && <>
        <DistrictValues layer={layer} id={selected.cell}/>
      </>}
      <p className="market-muted">Цены объявлений, не сделок. Изменение по тем же объявлениям за разные дни; для медианы нужны минимум {layer.report?.min_sample ?? 3} объявления или пары.</p>
    </div>
    {!compare && selected && (
        <div className="market-drawer-actions district-actions">
          <button type="button" className="control-button" aria-pressed={pinned} disabled={!pinned && pins.length >= 2}
            onClick={()=>onToggle(selected)}>{pinned ? 'Убрать из сравнения' : 'Добавить к сравнению'}</button>
          {pins.length >= 2 && <button type="button" className="control-button" onClick={onCompare}>Открыть сравнение</button>}
        </div>
    )}
  </aside>;
}
