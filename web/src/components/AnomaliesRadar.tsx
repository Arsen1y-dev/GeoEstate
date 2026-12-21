import { verifiedForecast, forecastDeltaLabel, forecastFallback } from "../utils/versionedRadar";
import { availabilityLabel, availabilityRank, availabilityState, groupOffers, type GroupedOffer } from '../utils/availability';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Heart, RefreshCw, Search, SlidersHorizontal } from 'lucide-react';
import { addressMatchesMarket, cityId } from '../utils/cities.mjs';
import { fetchOfferRadar } from '../api';
import { announceAction } from '../utils/actionNotice';
import type { OfferRadarResult, RadarOffer } from '../types';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { isRadarOffer, offerKey, matchesRadarFilters, filtersError, radarFiltersDefault, radarTimestampLabel, SOURCE_NAMES, type RadarFilters } from '../utils/radar';
import { hasUsableListingNumbers, requiresListingReview } from '../utils/listingReview';
import { setOfferFavorite, useFavoriteOffers } from '../utils/favoriteOffers';
import { useGeoEstate, useSectionFilters } from '../context/GeoEstateContext';
import { isSameOffer, offerIdentity, type OfferTrail } from '../utils/dashboardRoute';
import { useSessionCityValue } from '../utils/useSessionCityValue';
import { RadarOfferDetail } from './RadarOfferDetail';
import { RadarDateAndBounds, RadarFilterSheet, RadarQuickFields } from './RadarFilterSheet';
import { readRadarBudget } from '../utils/valuationIntent';
import { radarFilterCount, type RadarControls } from '../utils/radarControls';
import './offer-radar.css';

interface AnomaliesRadarProps {
  selectedCity: string;
  visible: boolean;
  onEvaluateAnomaly?: (item: RadarOffer, trail?: OfferTrail) => void;
  onShowMap?: (item: RadarOffer, trail: OfferTrail) => void;
}
const PAGE_SIZE = 20;
const newFilters = { ...radarFiltersDefault } as RadarFilters;
const narrowRadar = '(max-width: 767px), (max-width: 970px) and (max-height: 500px)';
type Sort = 'discount' | 'profit' | 'price' | 'drop';
type RadarData = OfferRadarResult & { unmatchedCity: number; invalidNumbers: number; invalidCards: number };

function apartmentSummary(item: RadarOffer) {
  const rooms = item.rooms === 0 ? 'Студия' : item.rooms == null ? 'Комнаты не указаны' : `${item.rooms} комн.`;
  const presentFloor = typeof item.floor === 'number' && Number.isInteger(item.floor) && item.floor > 0 ? item.floor : undefined;
  const floor = presentFloor == null ? '' : ` · этаж ${presentFloor}${typeof item.floors_total === 'number' &&
    Number.isInteger(item.floors_total) && item.floors_total >= presentFloor ? ` из ${item.floors_total}` : ''}`;
  return `${rooms} · ${item.observed_fields && item.observed_area==null ? "Площадь не указана" : formatDecimal(item.area_total)+" м²"}${floor}`;
}
function marketStatus(item: RadarOffer) {
  return availabilityLabel(item);
}


export function AnomaliesRadar({ selectedCity, visible, onEvaluateAnomaly, onShowMap }: AnomaliesRadarProps) {
  const [data, setData] = useState<RadarData>();
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [reload, setReload] = useState(0);
  const { state: { route }, actions: { setRadarTrail, clearRadarBudget } } = useGeoEstate();
  const [publicFilters, setPublicFilters] = useSectionFilters('anomalies');
  const discount = Number(publicFilters.discount ?? 15);
  const rooms = publicFilters.rooms ?? 'all';
  const includeArchive = publicFilters.archive === '1';
  const [rawSearch, setSearch] = useSessionCityValue('geoestate-radar-search-v1', selectedCity, '');
  const search = typeof rawSearch === 'string' ? rawSearch : '';
  const sort = (publicFilters.sort ?? 'discount') as Sort;
  const [page, setPage] = useState(1);
  const [privateFilters, setFilters] = useSessionCityValue('geoestate-radar-local-filters-v1', selectedCity, newFilters);
  const filters = useMemo(() => ({ ...newFilters, ...privateFilters, drop: publicFilters.drop === '1' }), [privateFilters, publicFilters.drop]);
  const trail = visible ? route.details.radar : undefined;
  const budgetToken = visible ? route.details.radarBudgetIntent : undefined;
  const budget = readRadarBudget(budgetToken, selectedCity);
  const rememberedOffers = useRef(new Map<string, RadarOffer>());
  const [advanced, setAdvanced] = useState(false);
  const [compact, setCompact] = useState(() => window.matchMedia(narrowRadar).matches);
  const [sheetOpen, setSheetOpen] = useState(false);
  const sheetTrigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const media = window.matchMedia(narrowRadar);
    const change = () => { setCompact(media.matches); if (!media.matches) setSheetOpen(false); };
    media.addEventListener('change', change);
    return () => media.removeEventListener('change', change);
  }, []);
  useEffect(() => { if (!visible) setSheetOpen(false); }, [visible]);
  const [draft, setDraft] = useState<RadarFilters>(newFilters);
  const [validation, setValidation] = useState('');
  const lastReady = useRef<string>(null);
  const originalFocus = useRef<HTMLElement | null>(null);
  const advancedTrigger = useRef<HTMLButtonElement>(null);
  const favorites = useFavoriteOffers();
  const saved = useMemo(() => new Set(favorites.map(entry => entry.key)), [favorites]);
  const candidate = trail && data?.items.find(row => isSameOffer(row, trail.offer, selectedCity))
    || (trail?.offer.city === selectedCity ? rememberedOffers.current.get(`${selectedCity}:${trail.offer.source}:${trail.offer.offerId}`) : undefined);
  const selection = candidate && addressMatchesMarket(selectedCity, candidate.address) ? candidate : undefined;

  const closeDetail = useCallback(() => {
    setRadarTrail(undefined);
    const id = selection ? `radar-${offerKey(selection, selectedCity)}` : '';
    requestAnimationFrame(() => {
      const row = id ? document.getElementById(id) : originalFocus.current;
      if (row?.isConnected) row.focus({ preventScroll: true });
    });
  }, [setRadarTrail, selection, selectedCity]);

  useEffect(() => { setPage(1); }, [selectedCity]);
  useEffect(() => {
    if (!visible) return;
    const scope = `${selectedCity}:${discount}:${includeArchive}:${reload}`;
    if (lastReady.current === scope) return;
    lastReady.current = null;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => { controller.abort(); setStatus('error'); }, 28000);
    setStatus('loading'); setData(undefined);
    void fetchOfferRadar(selectedCity, discount, controller.signal, true, includeArchive).then(result => {
      if (controller.signal.aborted) return;
      lastReady.current = scope;
      const unique = new Map<string, RadarOffer>();
      let unmatchedCity = 0, invalidNumbers = 0, invalidCards = 0;
      for (const row of result.items) {
        if (!row || typeof row !== 'object') { invalidCards++; continue; }
        const reportedCity = cityId(row.city);
        if ((reportedCity && reportedCity !== selectedCity) || !addressMatchesMarket(selectedCity, row.address)) {
          unmatchedCity++; continue;
        }
        if (!hasUsableListingNumbers(row)) { invalidNumbers++; continue; }
        if (!isRadarOffer(row, selectedCity) || !row.address.trim()) { invalidCards++; continue; }
        unique.set(offerKey(row, selectedCity), row);
      }
      setData({ ...result, items: [...unique.values()], unmatchedCity, invalidNumbers, invalidCards });
      setStatus('ready');
    }).catch(() => {
      if (!controller.signal.aborted) setStatus('error');
    }).finally(() => window.clearTimeout(timeout));
    return () => { window.clearTimeout(timeout); controller.abort(); };
  }, [selectedCity, discount, includeArchive, reload, visible]);

  useEffect(()=>{
    if (budget==null) return;
    const merge=(prev:RadarFilters)=>({...prev,maxPrice:String(budget)});
    setFilters(merge); setDraft(merge); clearRadarBudget();
  },[budget,selectedCity,setFilters,clearRadarBudget]);
  const budgetConflict=!!(filters.minPrice && filters.maxPrice && Number(filters.minPrice)>Number(filters.maxPrice));
  const limits = ([['minPrice','От',formatRub],['maxPrice','До',formatRub],['minArea','Площадь от',(v:number)=>formatDecimal(v)+' м²'],['maxArea','Площадь до',(v:number)=>formatDecimal(v)+' м²'],['from',filters.dateType==='first'?'Впервые с':'Опубликовано с',undefined],['to',filters.dateType==='first'?'Впервые по':'Опубликовано по',undefined]] as const).filter(([key])=>filters[key]);
  const matching = useMemo(() => {
    const term = search.trim().toLocaleLowerCase('ru-RU').replace(/ё/g, 'е');
    const items = (data?.items ?? []).filter(row => (!row.city || row.city === selectedCity) && (includeArchive || !row.is_closed && row.snapshot_status !== 'unknown' && availabilityState(row)!=='withdrawn')
      && (rooms === 'all' || (rooms === '4' ? row.rooms != null && row.rooms >= 4 : row.rooms === Number(rooms)))
      && (!term || `${row.address} ${row.offer_id} ${row.h3_res8 ?? ''}`.toLocaleLowerCase('ru-RU').replace(/ё/g, 'е').includes(term))
      && (budget == null || row.actual_price <= budget)
      && matchesRadarFilters(row, filters, selectedCity, saved));
    return items.sort((a, b) => availabilityRank(a)-availabilityRank(b) || Number(a.forecast_basis==='historical_unverified')-Number(b.forecast_basis==='historical_unverified') || (sort === 'price' ? a.actual_price - b.actual_price
      : sort === 'drop' ? (b.price_drop_pct ?? 0) - (a.price_drop_pct ?? 0) || b.undervalued_pct - a.undervalued_pct
        : sort === 'profit' ? (b.predicted_price - b.actual_price) - (a.predicted_price - a.actual_price)
          : b.undervalued_pct - a.undervalued_pct));
  }, [data, includeArchive, rooms, search, filters, selectedCity, saved, sort, budget]);
  useEffect(() => { setPage(1); }, [search, rooms, includeArchive, discount, sort, filters, budget]);
  const grouped=useMemo(()=>groupOffers(matching),[matching]);
  const pages = Math.max(1, Math.ceil(grouped.length / PAGE_SIZE));
  const pageNumber = Math.min(trail?.page ?? page, pages);
  const current = grouped.slice((pageNumber - 1) * PAGE_SIZE, pageNumber * PAGE_SIZE);
  const reset = (keepSearch = false) => {
    const changed = activeFilters > 0 || filters.dateType !== newFilters.dateType || budget != null || (!keepSearch && !!search);
    clearRadarBudget();
    setFilters(newFilters); setDraft(newFilters); setValidation('');
    if (!keepSearch) setSearch('');
    setPublicFilters({ rooms: undefined, sort: undefined, discount: undefined, archive: undefined, drop: undefined });
    if (changed) announceAction('filtersReset');
  };
  const filterValues: RadarControls = { discount, rooms, sort, includeArchive, filters };
  const activeFilters = radarFilterCount(filterValues);
  const quickChange = (patch: Partial<RadarControls>) => {
    const next = {} as Record<string, string | undefined>;
    if (patch.discount != null) next.discount = patch.discount === 15 ? undefined : String(patch.discount);
    if (patch.rooms != null) next.rooms = patch.rooms === 'all' ? undefined : patch.rooms;
    if (patch.sort != null) next.sort = patch.sort === 'discount' ? undefined : patch.sort;
    if (patch.includeArchive != null) next.archive = patch.includeArchive ? '1' : undefined;
    if (patch.filters) { setFilters(patch.filters); setDraft(patch.filters); next.drop = patch.filters.drop ? '1' : undefined; }
    setPublicFilters(next);
  };
  const closeSheet = () => {
    setSheetOpen(false);
    requestAnimationFrame(() => sheetTrigger.current?.focus({ preventScroll: true }));
  };

  useEffect(() => {
    if (!trail || !visible) return;
    if (trail.page) setPage(trail.page);
    const frame = requestAnimationFrame(() => { if (trail.scroll != null) window.scrollTo(0, trail.scroll); });
    return () => cancelAnimationFrame(frame);
  }, [visible, trail, status]);

  const addressAction = (item: RadarOffer, key: string, related=false) => <button type="button" id={`radar-${key}`} className="offer-open"
    aria-label={`Показать подробности: ${item.address}`} onClick={event => {
      const identity = offerIdentity(item, selectedCity);
      if (!identity) return;
      originalFocus.current = event.currentTarget;
      rememberedOffers.current.set(key, item);
      setRadarTrail({ offer: identity, origin: 'anomalies', filters: publicFilters, page: pageNumber, scroll: window.scrollY, radarBudgetIntent: budgetToken });
    }}>{item.address}{related && ` №${item.offer_id}`}</button>;
  const relatedCards=(item:GroupedOffer)=>{
    const rows=[...(item.relatedOffers??[]),...(item.otherPrices??[])]; if(!rows.length) return null;
    return <details className="offer-exclusions"><summary>Похожие объявления ({rows.length})</summary><p className="offer-muted">Совпали адрес, этаж, площадь и комнаты. Это могут быть разные квартиры. Разница цен не означает снижение.</p>
      {rows.map(row=><div key={offerKey(row,selectedCity)}><div className="offer-card-heading">{addressAction(row,offerKey(row,selectedCity),true)}{saveAction(row,offerKey(row,selectedCity))}</div><p>{formatRub(row.actual_price)} · {availabilityLabel(row)}</p></div>)}</details>;
  };
  const saveAction = (item: RadarOffer, key: string) => <button type="button" className="offer-row-save theme-control"
    aria-label={`${saved.has(key) ? 'Убрать из избранного' : 'Добавить в избранное'}: ${item.address}`}
    aria-pressed={saved.has(key)} onClick={() => setOfferFavorite(item, selectedCity, !saved.has(key))}>
    <Heart size={18} fill={saved.has(key) ? 'currentColor' : 'none'} aria-hidden="true" />
  </button>;
  const sellerPrice = (item: RadarOffer) => <>
    <strong>{formatRub(item.actual_price)}</strong>
    {(!item.observed_fields || item.observed_area!=null) && <small>{formatRub(item.actual_price / item.area_total)}/м²</small>}
  </>;
  const modelDifference = (item: RadarOffer) => <>
    <strong>{formatDecimal(item.undervalued_pct)}%</strong>
    {item.forecast_basis==='historical_unverified' && <small>Историческая оценка</small>}
    {data?.versioned_forecasts?.state!=='unavailable' && item.versioned_forecast && (verifiedForecast(item) ? <small title="Пакетный прогноз, сверенный при загрузке">{item.forecast_basis==='versioned' ? 'Проверенная версия' : 'Пересчёт: '+forecastDeltaLabel(verifiedForecast(item)!.undervalued_pct)}</small> : <small>{forecastFallback(item)}</small>)}
    {requiresListingReview(item) && <small className="offer-review-text">Требует проверки</small>}
  </>;
  const recheck = (item: RadarOffer) => radarTimestampLabel(item.last_recheck_at, selectedCity) ?? 'Нет записи';
  const sourceName = (item: RadarOffer) => SOURCE_NAMES[item.source ?? ''] ?? 'Выгрузка';
  const sourceCount = data?.invalid_count ?? 0;
  const excludedBySource = Number.isInteger(sourceCount) && sourceCount > 0 ? sourceCount : 0;
  const exclusions = (data?.unmatchedCity ?? 0) + (data?.invalidNumbers ?? 0) + (data?.invalidCards ?? 0) + excludedBySource;
  return <section className="workspace-width screen screen-radar offer-radar" aria-labelledby="offer-radar-title">
    <header className="screen-heading">
      <div><h1 id="offer-radar-title">Радар предложений</h1><p>Объявления с ценой ниже оценки модели. Это сравнение цен, а не рекомендация к покупке.</p></div>
      {!compact && <button type="button" className="control-button radar-reload" disabled={status === 'loading'} onClick={() => setReload(value => value + 1)}><RefreshCw size={17} aria-hidden="true" /> Обновить список</button>}
    </header>
    <section className="offer-filter-pane" aria-label="Фильтры радара">
      <div className={compact ? 'offer-compact-filters' : 'offer-fast-filters'}>
        <div className="radar-search"><Search aria-hidden="true" /><label className="sr-only" htmlFor="anomaly-search">По адресу или номеру объявления</label>
          <input id="anomaly-search" type="search" value={search} placeholder={compact ? "Адрес / №" : "Адрес или № объявления…"} onChange={event => setSearch(event.target.value)} /></div>
        {compact
          ? <button ref={sheetTrigger} type="button" className="control-button radar-filter-trigger" aria-haspopup="dialog"
            aria-expanded={sheetOpen} aria-controls={sheetOpen ? 'radar-filter-sheet' : undefined} onClick={() => setSheetOpen(true)}>
              <SlidersHorizontal size={16} aria-hidden="true" /> Фильтры{activeFilters > 0 && ` (${activeFilters})`}
            </button>
          : <RadarQuickFields value={filterValues} onChange={quickChange} />}
      </div>
      {!compact && <>
        <div className="offer-filter-actions">
          <button type="button" aria-controls="offer-filters" aria-expanded={advanced} className="control-button" ref={advancedTrigger} onClick={() => { if (!advanced) { setDraft(filters); setValidation(''); } setAdvanced(open => !open); }}><SlidersHorizontal size={16} aria-hidden="true" /> Бюджет, площадь и даты</button>
          <button type="button" aria-pressed={filters.drop} className="control-button" onClick={() => setPublicFilters({ drop: filters.drop ? undefined : '1' })}>Цена снижалась</button>
          <button type="button" aria-pressed={filters.favorites} className="control-button" onClick={() => setFilters(before => ({...before, favorites: !before.favorites}))}><Heart size={16} fill={filters.favorites ? 'currentColor' : 'none'} aria-hidden="true" /> Только избранные</button>
          {(activeFilters > 0 || search || budget != null) && <button type="button" className="link-action" onClick={() => reset()}>Сбросить фильтры</button>}
        </div>
        {advanced && <form id="offer-filters" aria-label="Бюджет, площадь и даты" className="offer-advanced" onSubmit={event => {
          event.preventDefault();const issue = filtersError(draft);setValidation(issue);
          if (!issue) {setFilters(previous => ({...draft, drop: previous.drop, favorites: previous.favorites}));setAdvanced(false);advancedTrigger.current?.focus({preventScroll:true});announceAction('filtersApplied');}
        }}>
          <RadarDateAndBounds value={draft} onChange={setDraft} />
          <p className="offer-muted">Публикация берётся с площадки. Если год восстановлен, это указано в карточке. Первая фиксация — день первого появления в нашей выгрузке.</p>
          {validation && <p role="alert" className="offer-filter-error">{validation}</p>}
          <button type="submit" className="estimate-button">Применить фильтры</button>
        </form>}
      </>}
      {compact && visible && sheetOpen && <RadarFilterSheet initial={filterValues} loading={status === 'loading'}
        onApply={value => { quickChange(value); closeSheet(); announceAction('filtersApplied'); }} onReset={() => { reset(true); closeSheet(); }}
        onRefresh={() => { setReload(value => value + 1); closeSheet(); }} onClose={closeSheet} />}
      {limits.length>0 && <div className="offer-budget" aria-label="Активные ограничения" style={{flexWrap:'wrap',gap:8}}>
        {budgetConflict && <p role="alert" style={{width:'100%'}}>Минимальная цена {formatRub(Number(filters.minPrice))} выше максимальной {formatRub(Number(filters.maxPrice))}. Измените бюджет или уберите одну из границ.</p>}
        {limits.map(([key,title,format])=>{const value=title+' '+(format?format(Number(filters[key])):filters[key].split('-').reverse().join('.'));return <button type="button" key={key} className="control-button" onClick={()=>{const clear=(prev:RadarFilters)=>({...prev,[key]:''});setFilters(clear);setDraft(clear);setValidation('');}} aria-label={'Убрать ограничение «'+value+'»'}>{value} ×</button>;})}
      </div>}
    </section>
    {status === 'loading' ? <p className="offer-state" role="status">Загружаем объявления…</p> : status === 'error' ? <div className="offer-state"><p role="alert">Не удалось обновить список. Проверьте соединение.</p>
        {compact && <button type="button" className="control-button radar-retry" onClick={() => setReload(value => value + 1)}>Повторить</button>}</div>
      : <section aria-label="Предложения" className="offer-results">
        {data?.versioned_forecasts && <div className="offer-muted" role="status">
          {data.versioned_forecasts.state==='unavailable' ? 'Показаны сохранённые оценки без версии модели. Пакетный пересчёт пока недоступен.' : <>
            Пакетный пересчёт сверён: {formatNum(data.versioned_forecasts.matched_count)} из {formatNum(data.versioned_forecasts.shortlist_count)} карточек сохранённой выборки.
            {!data.versioned_forecasts.source_snapshot_matches && ' Исходная выборка изменилась; остальные карточки отмечены как исторические.'}
            {' '}Это не весь рынок. Скидка и сортировка используют проверенную версию, если она есть; иначе явно указана историческая оценка.
          </>}
        </div>}
        <div className="offer-results-head"><p><strong>{formatNum(matching.length)}</strong> по фильтрам{matching.length!==grouped.length && ` · Карточек: ${formatNum(grouped.length)}`}</p>
          <p className="radar-freshness">Последняя запись в выгрузке: {radarTimestampLabel(data?.observed_at, selectedCity) ?? 'дата неизвестна'}</p></div>
        {exclusions > 0 && <details className="offer-exclusions">
          <summary>{data?.unmatchedCity ? `Скрыто из-за города: ${formatNum(data.unmatchedCity)}` : 'О пропущенных карточках'}</summary>
          <dl>
            {!!data?.unmatchedCity && <div><dt>Город в адресе или записи не совпадает</dt><dd>{formatNum(data.unmatchedCity)}</dd></div>}
            {!!data?.invalidNumbers && <div><dt>Некорректные числовые параметры</dt><dd>{formatNum(data.invalidNumbers)}</dd></div>}
            {!!data?.invalidCards && <div><dt>Некорректные данные карточки</dt><dd>{formatNum(data.invalidCards)}</dd></div>}
            {excludedBySource > 0 && <div><dt>Исключено источником до загрузки списка</dt><dd>{formatNum(excludedBySource)}</dd></div>}
          </dl>
        </details>}
        {!current.length ? <p className="offer-state" role="status">{budgetConflict?'После изменения границ предложения появятся автоматически.':'По заданным критериям объектов не найдено.'}</p> : <>
          {compact ? <ul className="offer-card-list" aria-label="Список предложений">
            {current.map(item => {
              const key = offerKey(item, selectedCity);
              return <li key={key} className="offer-card">
                <div className="offer-card-heading">{addressAction(item, key)}{saveAction(item, key)}</div>
                <p className="offer-card-meta">{apartmentSummary(item)}</p>{relatedCards(item)}
                <div className="offer-card-values">
                  <div className="offer-row-price">{sellerPrice(item)}</div>
                  <div className="offer-row-spread"><span>Ниже оценки</span>{modelDifference(item)}</div>
                </div>
                <div className="offer-card-footer"><span>{sourceName(item)}</span><span>{marketStatus(item)}</span><span>Перепроверка: {recheck(item)}</span></div>
              </li>;
            })}
          </ul> : <table className="offer-table" aria-label="Список предложений">
            <thead><tr><th scope="col">Квартира</th><th scope="col">Цена предложения</th><th scope="col">Ниже оценки модели</th><th scope="col">Последняя перепроверка</th></tr></thead>
            <tbody>{current.map(item => {
              const key = offerKey(item, selectedCity);
              return <tr key={key}>
                <td className="offer-row-address"><div className="offer-card-heading">{addressAction(item, key)}{saveAction(item, key)}</div>
                  <span>{apartmentSummary(item)} · {sourceName(item)}</span>{relatedCards(item)}</td>
                <td className="offer-row-price">{sellerPrice(item)}</td>
                <td className="offer-row-spread">{modelDifference(item)}</td>
                <td className="offer-row-date"><strong>{recheck(item)}</strong><small>{marketStatus(item)}</small></td>
              </tr>;
            })}</tbody>
          </table>}
          {pages > 1 && <nav aria-label="Страницы предложений" className="offer-pagination">
            <button type="button" className="control-button" disabled={pageNumber === 1} aria-label="Предыдущая страница" onClick={() => setPage(pageNumber - 1)}><ChevronLeft size={17} /></button>
            <span>Страница {pageNumber} из {pages}</span>
            <button type="button" className="control-button" disabled={pageNumber === pages} aria-label="Следующая страница" onClick={() => setPage(pageNumber + 1)}><ChevronRight size={17} /></button>
          </nav>}
        </>}
      </section>}
    {visible && trail && !selection && status === 'ready' && <p role="status" className="offer-muted">Не удалось найти выбранное объявление в сохранённой выборке.</p>}
    {selection && visible && <RadarOfferDetail key={offerKey(selection, selectedCity)} item={selection} city={selectedCity} saved={saved.has(offerKey(selection, selectedCity))} onClose={closeDetail}
      onToggleSaved={() => setOfferFavorite(selection, selectedCity, !saved.has(offerKey(selection, selectedCity)))}
      onEvaluate={onEvaluateAnomaly ? () => onEvaluateAnomaly(selection, trail) : undefined}
      onShowMap={onShowMap && trail ? () => onShowMap(selection, trail) : undefined} />}
  </section>;
}
