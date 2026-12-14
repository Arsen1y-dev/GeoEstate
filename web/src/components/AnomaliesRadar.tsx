import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Heart, RefreshCw, Search, SlidersHorizontal } from 'lucide-react';
import { addressMatchesMarket } from '../utils/cities.mjs';
import { fetchOfferRadar } from '../api';
import type { OfferRadarResult, RadarOffer } from '../types';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { isRadarOffer, offerKey, matchesRadarFilters, filtersError, radarFiltersDefault, radarTimestampLabel, SOURCE_NAMES, type RadarFilters } from '../utils/radar';
import { requiresListingReview } from '../utils/listingReview';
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
const narrowRadar = '(max-width: 767px)';
type Sort = 'discount' | 'profit' | 'price' | 'drop';

export function AnomaliesRadar({ selectedCity, visible, onEvaluateAnomaly, onShowMap }: AnomaliesRadarProps) {
  const [data, setData] = useState<OfferRadarResult>();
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
  const selection = trail && data?.items.find(row => isSameOffer(row, trail.offer, selectedCity))
    || (trail?.offer.city === selectedCity ? rememberedOffers.current.get(`${selectedCity}:${trail.offer.source}:${trail.offer.offerId}`) : undefined);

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
    const scope = `${selectedCity}:${discount}:${reload}`;
    if (lastReady.current === scope) return;
    lastReady.current = null;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => { controller.abort(); setStatus('error'); }, 28000);
    setStatus('loading'); setData(undefined);
    void fetchOfferRadar(selectedCity, discount, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      lastReady.current = scope;
      const unique = new Map<string, RadarOffer>();
      let invalid = Number.isFinite(result.invalid_count) ? result.invalid_count ?? 0 : 0;
      for (const row of result.items) {
        if (isRadarOffer(row, selectedCity) && addressMatchesMarket(selectedCity, row.address)) unique.set(offerKey(row, selectedCity), row);
        else invalid++;
      }
      setData({ ...result, items: [...unique.values()], invalid_count: invalid }); setStatus('ready');
    }).catch(() => {
      if (!controller.signal.aborted) setStatus('error');
    }).finally(() => window.clearTimeout(timeout));
    return () => { window.clearTimeout(timeout); controller.abort(); };
  }, [selectedCity, discount, reload, visible]);

  const matching = useMemo(() => {
    const term = search.trim().toLocaleLowerCase('ru-RU').replace(/ё/g, 'е');
    const items = (data?.items ?? []).filter(row => (!row.city || row.city === selectedCity) && (includeArchive || !row.is_closed && row.snapshot_status !== 'unknown')
      && (rooms === 'all' || (rooms === '4' ? row.rooms >= 4 : row.rooms === Number(rooms)))
      && (!term || `${row.address} ${row.offer_id} ${row.h3_res8 ?? ''}`.toLocaleLowerCase('ru-RU').replace(/ё/g, 'е').includes(term))
      && (budget == null || row.actual_price <= budget)
      && matchesRadarFilters(row, filters, selectedCity, saved));
    return items.sort((a, b) => sort === 'price' ? a.actual_price - b.actual_price
      : sort === 'drop' ? (b.price_drop_pct ?? 0) - (a.price_drop_pct ?? 0) || b.undervalued_pct - a.undervalued_pct
        : sort === 'profit' ? (b.predicted_price - b.actual_price) - (a.predicted_price - a.actual_price)
          : b.undervalued_pct - a.undervalued_pct);
  }, [data, includeArchive, rooms, search, filters, selectedCity, saved, sort, budget]);
  useEffect(() => { setPage(1); }, [search, rooms, includeArchive, discount, sort, filters, budget]);
  const pages = Math.max(1, Math.ceil(matching.length / PAGE_SIZE));
  const pageNumber = Math.min(trail?.page ?? page, pages);
  const current = matching.slice((pageNumber - 1) * PAGE_SIZE, pageNumber * PAGE_SIZE);
  const reset = (keepSearch = false) => {
    clearRadarBudget();
    setFilters(newFilters); setDraft(newFilters); setValidation('');
    if (!keepSearch) setSearch('');
    setPublicFilters({ rooms: undefined, sort: undefined, discount: undefined, archive: undefined, drop: undefined });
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

  return <section className="workspace-width screen screen-radar offer-radar" aria-labelledby="offer-radar-title">
    <header className="screen-heading">
      <div><h1 id="offer-radar-title">Радар предложений</h1><p>Объявления с ценой ниже оценки модели. Это сравнение цен, а не рекомендация к покупке.</p></div>
      {!compact && <button type="button" className="control-button radar-reload" disabled={status === 'loading'} onClick={() => setReload(value => value + 1)}><RefreshCw size={17} aria-hidden="true" /> Обновить список</button>}
    </header>
    <section className="offer-filter-pane" aria-label="Фильтры радара">
      <div className={compact ? 'offer-compact-filters' : 'offer-fast-filters'}>
        <div className="radar-search"><Search aria-hidden="true" /><label className="sr-only" htmlFor="anomaly-search">По адресу или номеру объявления</label>
          <input id="anomaly-search" type="search" value={search} placeholder={compact ? "Адрес или №…" : "Адрес или № объявления…"} onChange={event => setSearch(event.target.value)} /></div>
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
          if (!issue) {setFilters(previous => ({...draft, drop: previous.drop, favorites: previous.favorites}));setAdvanced(false);advancedTrigger.current?.focus({preventScroll:true});}
        }}>
          <RadarDateAndBounds value={draft} onChange={setDraft} />
          <p className="offer-muted">Публикация берётся с площадки. Если год восстановлен, это указано в карточке. Первая фиксация — день первого появления в нашей выгрузке.</p>
          {validation && <p role="alert" className="offer-filter-error">{validation}</p>}
          <button type="submit" className="estimate-button">Применить фильтры</button>
        </form>}
      </>}
      {compact && visible && sheetOpen && <RadarFilterSheet initial={filterValues} loading={status === 'loading'}
        onApply={value => { quickChange(value); closeSheet(); }} onReset={() => { reset(true); closeSheet(); }}
        onRefresh={() => { setReload(value => value + 1); closeSheet(); }} onClose={closeSheet} />}
      {budget != null && <div className="offer-budget" aria-label="Бюджет из оценки">
        <p>До <strong>{formatRub(budget)}</strong> <span>· Бюджет из оценки</span></p>
        <button type="button" className="link-action" onClick={clearRadarBudget}>Убрать бюджет</button>
      </div>}
    </section>
    {status === 'loading' ? <p className="offer-state" role="status">Загружаем объявления…</p> : status === 'error' ? <div className="offer-state"><p role="alert">Не удалось обновить список. Проверьте соединение.</p>
        {compact && <button type="button" className="control-button radar-retry" onClick={() => setReload(value => value + 1)}>Повторить</button>}</div>
      : <section aria-label="Предложения" className="offer-results">
        {data?.invalid_count ? <p className="offer-muted" role="status">Не показаны карточки с некорректными числовыми параметрами: {formatNum(data.invalid_count)}.</p> : null}
        <div className="offer-results-head"><p><strong>{formatNum(matching.length)}</strong> из {formatNum(data?.total_found)} по фильтрам</p>
          <p className="radar-freshness">Последняя запись в выборке: {radarTimestampLabel(data?.observed_at, selectedCity) ?? 'дата неизвестна'}</p></div>
        {!current.length ? <p className="offer-state" role="status">По заданным критериям объектов не найдено.</p> : <>
          <table className="offer-table" role="table" aria-label="Список предложений">
            <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Квартира</th><th scope="col" role="columnheader">Цена предложения</th><th scope="col" role="columnheader">Ниже оценки модели</th><th scope="col" role="columnheader">Последняя перепроверка</th></tr></thead>
            <tbody role="rowgroup">{current.map(item => {
              const key = offerKey(item, selectedCity);
              return <tr key={key} role="row">
                <td role="cell" className="offer-row-address"><button type="button" id={`radar-${key}`} className="offer-open" aria-label={`Показать подробности: ${item.address}`} onClick={event => {
                  const identity = offerIdentity(item, selectedCity);
                  if (!identity) return;
                  originalFocus.current = event.currentTarget;
                  rememberedOffers.current.set(key, item);
                  setRadarTrail({ offer: identity, origin: 'anomalies', filters: publicFilters, page: pageNumber, scroll: window.scrollY, radarBudgetIntent: budgetToken });
                }}>{item.address}</button>
                  <span>{item.rooms === 0 ? 'Студия' : `${item.rooms} комн.`} · {formatDecimal(item.area_total)} м² · {SOURCE_NAMES[item.source ?? ''] ?? 'Выгрузка'}
                    {saved.has(key) && <> · <Heart size={13} fill="currentColor" aria-label="В избранном" /></>}
                    {item.is_closed && ' · Снято'}</span>
                </td>
                <td role="cell" className="offer-row-price"><span className="offer-mobile-label">Цена</span><strong>{formatRub(item.actual_price)}</strong></td>
                <td role="cell" className="offer-row-spread"><span className="offer-mobile-label">Ниже оценки модели</span><strong>{formatDecimal(item.undervalued_pct)}%</strong>
                  {requiresListingReview(item) && <small className="offer-review-text">Требует проверки</small>}</td>
                <td role="cell" className="offer-row-date"><span className="offer-mobile-label">Перепроверка</span>{radarTimestampLabel(item.last_recheck_at, selectedCity) ?? 'Нет записи'}</td>
              </tr>;
            })}</tbody>
          </table>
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
