import { availabilityLabel } from '../utils/availability';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpRight, Calculator, ChevronDown, GitCompare, Heart, MapPin, Trash2 } from 'lucide-react';
import { fetchSavedOfferObservations } from '../api';
import type { Estimate, SavedOfferObservation } from '../types';
import { useFavoriteOffers, useFavoriteOfferSyncRevision, setOfferFavorite, undoFavoriteOffer, saveFavoriteReviews, type FavoriteOffer, type SavedListing } from '../utils/favoriteOffers';
import { useFavoriteEstimates, setEstimateFavorite, undoFavoriteEstimate, type FavoriteEstimate } from '../utils/favoriteEstimates';
import { externalOfferUrl, mapCoordinates, offerKey, radarTimestampLabel, SOURCE_NAMES } from '../utils/radar';
import { formatDecimal, formatRub } from '../utils/format';
import { observationDate } from '../utils/valuationPresentation';
import { addressMatchesMarket, cityForecastAvailable, cityLiveMarketAvailable, cityMapAvailable } from '../utils/cities.mjs';
import { CITY_NAMES } from '../utils/marketSections';
import './market-sections.css';

import { isSameOffer, type OfferTrail } from '../utils/dashboardRoute';
import { useGeoEstate } from '../context/GeoEstateContext';
import { favoritePosition, restoreFavoriteOrder, type FavoritePosition } from '../utils/favoriteOrder';
import { compareFavoriteReview, favoriteEvidence, type FavoriteReviewAnchor } from '../utils/favoriteReview';
import { FavoriteComparison, type CompareRow } from './FavoriteComparison';

interface FavoritesProps { visible: boolean; returnTrail?: OfferTrail; onRestore: (estimate: Estimate) => void; onMap: (offer: SavedListing) => void }
type Observed = { state:'loading'|'ready'; byKey:Record<string,SavedOfferObservation>; failed: Set<string> };
const emptyObservations: Observed = { state:'ready', byKey:{}, failed: new Set<string>() };
const MAX_COMPARE = 4;
const UNDO_MS = 8500;
type RemovedFavorite = {
  key: string; expires: number; position: FavoritePosition; comparisonIndex: number;
} & ({ kind:'offer'; entry:FavoriteOffer } | { kind:'estimate'; entry:FavoriteEstimate });

function PriceTracking({ offer, status, item, failed, review }: { offer: SavedListing; status: Observed['state']; item?: SavedOfferObservation; failed: boolean; review?: FavoriteReviewAnchor }) {
  if (status === 'loading') return <p className="market-note" role="status">Читаем локальные наблюдения цены…</p>;
  if (failed) return <p className="market-note">Не удалось прочитать наблюдения. Сохранённая цена не изменена.</p>;
  if (!item || item.latest_price == null || !item.price_observed_at) return <p className="market-note">{availabilityLabel(item)}. Нет подтверждённой даты цены.</p>;
  const shownDate = radarTimestampLabel(item.price_observed_at, offer.city ?? 'moscow');
  const state = favoriteEvidence(item, review)?.state;
  const withdrawnDate = state?.status === 'withdrawn' && radarTimestampLabel(state.at, offer.city ?? 'moscow');
  const savedStamp = offer.price_observed_at;
  const currentStamp = Date.parse(item.price_observed_at);
  const savedInstant = savedStamp ? Date.parse(savedStamp) : NaN;
  const difference = item.latest_price - offer.actual_price;
  const newer = Number.isFinite(savedInstant) && Number.isFinite(currentStamp) && currentStamp > savedInstant;
  return <div className="favorite-observation"><p>{availabilityLabel(item)}</p>
    <p>Последняя записанная цена: <strong>{formatRub(item.latest_price)}</strong>{shownDate ? ` · ${shownDate}` : ''}</p>
    {!Number.isFinite(savedInstant) ? <p className="market-note">У сохранённой цены нет подтверждённой даты для сопоставления.</p>
      : newer ? <p className="market-note">{difference === 0 ? 'Более поздняя запись подтвердила ту же цену.' : `Изменение: ${difference > 0 ? '+' : '−'}${formatRub(Math.abs(difference))} относительно сохранённой цены.`}</p>
      : <p className="market-note">Более поздней записи цены нет.</p>}
    {withdrawnDate && <p className="market-note">Снятие отмечено {withdrawnDate}. Это не подтверждает сделку.</p>}
  </div>;
}

export function Favorites({ visible, onRestore, onMap, returnTrail }: FavoritesProps) {
  const allOffers = useFavoriteOffers(), allEstimates = useFavoriteEstimates();
  const { actions: { setActiveTab }, meta, state: { selectedCity } } = useGeoEstate();
  const engels = selectedCity === 'engels';
  const offers = useMemo(() => engels ? allOffers.filter(entry => entry.offer.city === 'engels') : allOffers, [engels, allOffers]);
  const estimates = useMemo(() => engels ? allEstimates.filter(entry => entry.estimate.input.city === 'engels') : allEstimates, [engels, allEstimates]);
  const marketMapAvailable = cityMapAvailable(selectedCity, meta.modelInfo);
  const liveMarket = cityLiveMarketAvailable(selectedCity, meta.modelInfo);
  const engelsObservations = cityLiveMarketAvailable('engels', meta.modelInfo) && offers.some(entry => entry.offer.city === 'engels');
  const forecastAvailable = cityForecastAvailable(selectedCity, meta.modelInfo);
  const [tab, setTab] = useState<'offer' | 'estimate'>();
  const shown = tab ?? (offers.length || !estimates.length ? 'offer' : 'estimate');
  useLayoutEffect(() => { if (returnTrail) setTab('offer'); }, [returnTrail]);
  const externalRevision=useFavoriteOfferSyncRevision();
  const currentOffers = useRef(offers);
  currentOffers.current = offers;
  const returnRow = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (!visible || !returnTrail) return;
    const frame = requestAnimationFrame(() => {
      if (returnRow.current) {
        returnRow.current.focus({ preventScroll: true });
        returnRow.current.scrollIntoView({ block: 'nearest' });
      } else if (returnTrail.scroll != null) window.scrollTo(0, returnTrail.scroll);
    });
    return () => cancelAnimationFrame(frame);
  }, [visible, returnTrail]);
  const [picked,setPicked] = useState<string[]>([]);
  const [removed, setRemoved] = useState<RemovedFavorite[]>([]);
  const [compareOpen, setCompareOpen] = useState(false);
  const section = useRef<HTMLElement>(null);
  const compareButton = useRef<HTMLButtonElement>(null);
  const undoButtons = useRef(new Map<string, HTMLButtonElement>());
  const pendingUndoFocus = useRef<string>(null);
  const rowsByKey = useRef(new Map<string, HTMLLIElement>());
  const comparisonOrder = useRef<string[]>([]);
  const removalOrder = useRef<Record<'offer' | 'estimate', string[]>>({ offer:[], estimate:[] });
  const emptyActions = (kind: 'offer' | 'estimate') => kind === 'offer'
    ? <button type="button" className="control-button" onClick={() => setActiveTab(engels && !liveMarket ? 'analytics' : 'anomalies')}>
      {engels && !liveMarket ? 'Открыть аналитику' : 'Открыть радар'}</button>
    : forecastAvailable ? <button type="button" className="control-button" onClick={() => setActiveTab('calculator')}>Оценить квартиру</button> : null;
  useEffect(() => {
    if (!visible) setCompareOpen(false);
  }, [visible]);
  useEffect(() => {
    const next = Math.min(...removed.map(row => row.expires));
    if (!Number.isFinite(next)) return;
    if (pendingUndoFocus.current) {
      undoButtons.current.get(pendingUndoFocus.current)?.focus({ preventScroll: true });
      pendingUndoFocus.current = null;
    }
    const timer = window.setTimeout(() => {
      const now = Date.now();
      if (removed.some(row => row.expires <= now && undoButtons.current.get(row.key) === document.activeElement)) {
        (compareButton.current ?? section.current)?.focus({ preventScroll: true });
      }
      setRemoved(before => before.filter(row => row.expires > now));
    }, Math.max(0, next - Date.now()));
    return () => window.clearTimeout(timer);
  }, [removed]);
  const [tracking,setTracking]=useState<Observed>(emptyObservations);
  const [refresh,setRefresh]=useState(0);
  const reviewSummary = useRef<HTMLElement>(null);
  const [changesOpen, setChangesOpen] = useState(false);
  const [established, setEstablished] = useState(false);
  useEffect(() => { if (!visible) setEstablished(false); }, [visible]);
  useEffect(() => {
    const offers = currentOffers.current;
    if (!visible || !offers.length) { setTracking(emptyObservations); return; }
    const cities = new Map<string,string[]>();
    for (const entry of offers) {
      const city = entry.offer.city;
      if (!city || !entry.offer.source || !addressMatchesMarket(city, entry.offer.address) || city === 'engels' && !engelsObservations) continue;
      const keys = cities.get(city) ?? [];
      keys.push(`${entry.offer.source}:${entry.offer.offer_id}`);
      cities.set(city, keys);
    }
    const jobs = [...cities].flatMap(([city,keys])=>Array.from({ length: Math.ceil(keys.length/50) }, (_,i)=>({city,keys:keys.slice(i*50,i*50+50)})));
    const controller = new AbortController();
    let disposed = false;
    const timer = window.setTimeout(() => controller.abort(), 44000);
    setTracking({state:'loading',byKey:{},failed:new Set()});
    void Promise.allSettled(jobs.map(job=>fetchSavedOfferObservations(job.city,job.keys,controller.signal))).then(results=>{
      // A deadline cancels pending requests, not results from cities that already answered.
      if (disposed) return;
      const failed=new Set<string>(); const byKey: Record<string,SavedOfferObservation>={};
      results.forEach((value,i)=>{
        const {city,keys}=jobs[i];
        if (value.status==='rejected') keys.forEach(key=>failed.add(`${city}:${key}`));
        else value.value.forEach(row=>{
          const key = offerKey(row,city);
          if (!keys.includes(`${row.source}:${row.offer_id}`)) return;
          if (byKey[key]) { delete byKey[key]; failed.add(key); }
          else if (!failed.has(key)) byKey[key] = row;
        });
      });
      setTracking({state:'ready',byKey,failed});
    }).finally(()=>window.clearTimeout(timer));
    return ()=>{ disposed = true; controller.abort(); window.clearTimeout(timer); };
  // Observations are fetched upon opening the view or retrying, not when
  // comparing, removing or undoing locally saved items.
  },[visible,refresh,engelsObservations,engels,externalRevision]);

  const review = useMemo(() => {
    const changes = [], baselines = [];
    let evidence = 0, initial = false;
    if (visible && tracking.state === 'ready') {
      for (const { key, savedAt, offer, review } of offers) {
        const observation = tracking.byKey[key];
        if (!favoriteEvidence(observation, review)) continue;
        evidence++;
        const decision = compareFavoriteReview(review, observation);
        if (!decision.anchor) continue;
        const update = { key, savedAt, anchor: decision.anchor };
        if (decision.change) changes.push({ ...update, offer, change: decision.change });
        else {
          baselines.push(update);
          initial ||= !!decision.initial;
        }
      }
    }
    changes.sort((a, b) => Date.parse(b.change.at) - Date.parse(a.change.at));
    return { changes, baselines, evidence, initial };
  }, [visible, offers, tracking]);

  useEffect(() => {
    if (review.initial) setEstablished(true);
    saveFavoriteReviews(review.baselines);
  }, [review]);

  const allRows = useMemo<CompareRow[]>(()=>[
    ...offers.filter(({offer}) => addressMatchesMarket(offer.city ?? '', offer.address)).map(({key,offer})=>({key:`offer:${key}`,label:offer.address,city:offer.city??'',rooms:offer.rooms,area:!('market_only' in offer) && offer.observed_fields && offer.observed_area==null ? null : offer.area_total,
      price:offer.actual_price,type:'offer' as const,source:SOURCE_NAMES[offer.source??''],day:radarTimestampLabel(offer.price_observed_at,offer.city??'moscow'),availabilityLabel:availabilityLabel(tracking.byKey[key]),recorded:tracking.byKey[key]?.latest_price})),
    ...estimates.filter(({estimate}) => {
      const city = estimate.input.city ?? '';
      return cityForecastAvailable(city, meta.modelInfo) && addressMatchesMarket(city, estimate.label);
    }).map(({key,estimate})=>({key:`estimate:${key}`,label:estimate.label,city:estimate.input.city??'',rooms:estimate.input.rooms,area:estimate.input.area_total,
      price:estimate.prediction.predicted_price,type:'estimate' as const,day:observationDate(estimate.savedAt),seller:estimate.price})),
  ],[offers,estimates,tracking.byKey,meta.modelInfo]);
  const comparison=picked.flatMap(key=>allRows.find(row=>row.key===key)??[]);
  useEffect(() => { if (comparison.length < 2) setCompareOpen(false); }, [comparison.length]);
  const toggle=(key:string)=>setPicked(before=>{
    const active = before.filter(candidate => allRows.some(row => row.key === candidate));
    return active.includes(key) ? active.filter(value=>value!==key) : active.length < MAX_COMPARE ? [...active,key] : active;
  });
  const removeFavorite = (entry: FavoriteOffer | FavoriteEstimate) => {
    const kind = 'offer' in entry ? 'offer' : 'estimate';
    const key = `${kind}:${entry.key}`;
    const rows = kind === 'offer' ? allOffers : allEstimates;
    if (!removed.some(row => row.kind === kind)) removalOrder.current[kind] = rows.map(row => row.key);
    const comparisonIndex = picked.indexOf(key);
    if (comparisonIndex >= 0 && !removed.some(row => row.comparisonIndex >= 0)) comparisonOrder.current = picked;
    const common = { key, expires: Date.now() + UNDO_MS, comparisonIndex };
    if ('offer' in entry) {
      const position = favoritePosition(allOffers, entry.key);
      setRemoved(previous => [...previous.filter(row => row.key !== key), { ...common, position, kind:'offer', entry }]);
      setOfferFavorite(entry.offer, entry.offer.city ?? '', false);
    } else {
      const position = favoritePosition(allEstimates, entry.key);
      setRemoved(previous => [...previous.filter(row => row.key !== key), { ...common, position, kind:'estimate', entry }]);
      setEstimateFavorite(entry.estimate, false);
    }
    setPicked(before => before.filter(value => value !== key));
    pendingUndoFocus.current = key;
  };
  const undo = (row: RemovedFavorite) => {
    setTab(row.kind);
    const order = removalOrder.current[row.kind];
    if (row.kind === 'offer') undoFavoriteOffer(row.entry, order.includes(row.entry.key) ? favoritePosition(allOffers,row.entry.key,order) : row.position);
    else undoFavoriteEstimate(row.entry, order.includes(row.entry.key) ? favoritePosition(allEstimates,row.entry.key,order) : row.position);
    setRemoved(previous => previous.filter(item => item.key !== row.key));
    if (row.comparisonIndex >= 0) {
      const original = comparisonOrder.current;
      setPicked(before => {
        if (before.includes(row.key) || before.length >= MAX_COMPARE) return before;
        const current = before.map(key => ({ key }));
        const position = original.includes(row.key) ? favoritePosition(current,row.key,original) : { index:row.comparisonIndex };
        return restoreFavoriteOrder(current,{ key:row.key },position).map(item => item.key);
      });
    }
    requestAnimationFrame(() => {
      const restored = rowsByKey.current.get(row.key);
      (restored ?? section.current)?.focus({ preventScroll:true });
      restored?.scrollIntoView({ block:'nearest' });
    });
  };
  const setRow = (key: string, node: HTMLLIElement | null) => {
    if (node) rowsByKey.current.set(key, node);
    else rowsByKey.current.delete(key);
  };
  const closeCompare = (clear = false) => {
    setCompareOpen(false);
    if (clear) setPicked([]);
    requestAnimationFrame(() => { (compareButton.current ?? section.current)?.focus({ preventScroll: true }); });
  };
  const rowCheckbox=(key:string,label:string)=> <label className="favorite-compare-check">
    <input type="checkbox" checked={picked.includes(key)} disabled={!picked.includes(key)&&comparison.length>=MAX_COMPARE} onChange={()=>toggle(key)} aria-label={`В сравнении: ${label}`} /> В сравнении</label>;
  const noItems = !offers.length && !estimates.length;
  const empty = (kind: 'offer' | 'estimate') => <div className="favorite-empty">
    {kind === 'offer' ? <Heart size={23} aria-hidden="true" /> : <Calculator size={23} aria-hidden="true" />}
    <p><strong>{kind === 'offer' ? 'Нет сохранённых объявлений' : 'Нет сохранённых оценок'}</strong></p>
    <p className="market-note">{kind === 'offer' ?
      engels && !liveMarket ? 'Свежие наблюдения Энгельса пока недоступны.' : 'Нажмите на сердце в Радаре, чтобы сохранить объявление.' :
      forecastAvailable ? 'После расчёта нажмите «Сохранить оценку».' : 'Для этого города пока нет проверенной модели.'}</p>
    <div className="favorite-actions">{kind === 'estimate' && !forecastAvailable ?
      <button type="button" className="control-button" onClick={() => setTab('offer')}>К объявлениям</button> : emptyActions(kind)}</div>
  </div>;
  return <section ref={section} tabIndex={-1} className="workspace-width screen favorite-screen"
    data-favorite-dock={comparison.length >= 2 || removed.length > 0} aria-labelledby="favorite-title">
    <header className="screen-heading"><div><h1 id="favorite-title">Избранное</h1><p>Объявления и оценки сохранены на этом устройстве. Новые записи цены показываются отдельно от сохранённой.</p></div></header>
    <div className="market-segments favorite-switcher" role="group" aria-label="Тип избранного">
      <button type="button" aria-pressed={shown === 'offer'} onClick={() => setTab('offer')}>Объявления</button>
      <button type="button" aria-pressed={shown === 'estimate'} onClick={() => setTab('estimate')}>Оценки</button>
    </div>
    {offers.length > 0 && <details className="market-section favorite-changes" hidden={shown !== 'offer'} open={changesOpen} onToggle={event => setChangesOpen(event.currentTarget.open)}>
      <summary ref={reviewSummary}>
        <span>Что изменилось с прошлого визита</span>
        <span className="favorite-changes-count" aria-live="polite">
          {tracking.state === 'loading' ? 'Читаем записи…' : review.changes.length ? `Новых: ${review.changes.length}` : review.evidence ? 'Без изменений' : 'Нет данных'}
        </span>
        <ChevronDown size={16} aria-hidden="true" />
      </summary>
      <div className="favorite-changes-body">
        {review.changes.length > 0 ? <>
          <ul aria-label="Изменения в объявлениях">
            {review.changes.map(({ key, offer, change }) => {
              const city = offer.city ?? 'moscow';
              return <li key={key}>
                <button type="button" className="link-action" onClick={() => {
                  const row = rowsByKey.current.get(`offer:${key}`);
                  row?.focus({ preventScroll:true });
                  row?.scrollIntoView({ block:'nearest' });
                }}>{offer.address}</button>
                <p className="favorite-change-value">{change.kind === 'withdrawn' ? 'Есть запись о снятии' :
                  <>Цена снизилась: <strong>{formatRub(change.before)}</strong> → <strong>{formatRub(change.after)}</strong></>}</p>
                <p className="market-note">{CITY_NAMES[city]} · Наблюдение {radarTimestampLabel(change.at, city)}</p>
              </li>;
            })}
          </ul>
          <div className="favorite-changes-actions">
            <p className="market-note">Перезагрузка не отмечает изменения просмотренными. Снятие объявления не подтверждает сделку.</p>
            <button type="button" className="control-button" onClick={() => {
              reviewSummary.current?.focus({ preventScroll:true });
              saveFavoriteReviews(review.changes);
            }}>Отметить просмотренным</button>
          </div>
        </> : <p className="market-note">{tracking.state === 'loading' ? 'Читаем сохранённые наблюдения.' :
          established ? 'Первый подтверждённый просмотр сохранён. Новые записи будем сравнивать с ним.' :
          review.evidence ? 'Новых подтверждённых снижений или снятий нет.' :
          'Нет подтверждённых наблюдений для сравнения. Старые записи не считаем изменением.'}</p>}
        {tracking.state !== 'loading' && review.evidence > 0 && review.evidence < offers.length &&
          <p className="market-note">Для части объявлений нет подтверждённых наблюдений. Это не означает, что их сняли.</p>}
      </div>
    </details>}
    <section className="market-section" aria-labelledby="favorite-offers-title" hidden={shown !== 'offer'}>
      <div className="favorite-list-head"><h2 id="favorite-offers-title">Сохранённые объявления</h2>
      {offers.length>0&&tracking.failed.size>0&&<button type="button" className="link-action" onClick={()=>setRefresh(i=>i+1)}>Повторить чтение цен</button>}</div>
      {!offers.length ? empty('offer') :
        <ul className="favorite-list">{offers.map(entry=>{
          const { key, offer, savedAt } = entry;
          const link=externalOfferUrl(offer.url), city=offer.city??'moscow';
          const matchingCity = addressMatchesMarket(city, offer.address);
          const scoped = matchingCity && cityLiveMarketAvailable(city, meta.modelInfo);
          const wasRequested = returnTrail && isSameOffer(offer, returnTrail.offer, city);
          return <li key={key} data-testid="favorite-offer" data-offer-id={offer.offer_id} data-source={offer.source}
            data-city={city} ref={node => { setRow(`offer:${key}`,node); if (wasRequested) returnRow.current = node; }} tabIndex={-1}>
            <div className="favorite-main-info"><div><h3>{offer.address}</h3><p className="market-note">{scoped ? CITY_NAMES[city] : 'Ранее сохранённое объявление'} · {offer.rooms===0?'Студия':offer.rooms==null?'Комнаты не указаны':`${offer.rooms} комн.`} · {!('market_only' in offer) && offer.observed_fields && offer.observed_area==null ? 'Площадь не указана' : formatDecimal(offer.area_total)+' м²'} · {SOURCE_NAMES[offer.source??'']??'Выгрузка'}</p>
                {!matchingCity && <p className="market-note favorite-geo-warning">Город в адресе не совпадает с сохранённым. Снимок оставлен без изменений.</p>}</div>
              <div><p className="market-note">Сохранённая цена предложения</p><strong>{formatRub(offer.actual_price)}</strong><p className="market-note">Сохранено {observationDate(savedAt)}</p></div></div>
            {scoped ? <PriceTracking offer={offer} status={tracking.state} item={tracking.byKey[key]} failed={tracking.failed.has(key)} review={entry.review}/>
              : matchingCity && <p className="market-note">Для этого сохранённого снимка новые городские наблюдения недоступны.</p>}
            <div className="favorite-actions">{matchingCity && rowCheckbox(`offer:${key}`,offer.address)}
              {scoped && (!engels || marketMapAvailable) && cityMapAvailable(city, meta.modelInfo) && mapCoordinates(offer,city)&&<button type="button" className="control-button" onClick={()=>onMap(offer)}><MapPin size={16}/> На карте</button>}
              {link&&<a href={link} target="_blank" rel="noopener noreferrer" className="link-action">На площадку <ArrowUpRight size={15}/></a>}
              <button type="button" className="control-button favorite-remove" onClick={()=>removeFavorite(entry)} aria-label={`Удалить объявление: ${offer.address}`}><Trash2 size={16}/> Удалить</button>
            </div>
          </li>;
        })}</ul>}
      {offers.length>0&&<p className="market-note">Это только уже записанная история. Новые проверки на площадках не запускаются.</p>}
    </section>
    <section className="market-section" aria-labelledby="favorite-estimates-title" hidden={shown !== 'estimate'}><h2 id="favorite-estimates-title">Сохранённые оценки</h2>
      {!estimates.length ? empty('estimate') :
        <ul className="favorite-list">{estimates.map(entry=>{ const { key, estimate } = entry;
          const city = estimate.input.city ?? '';
          const matchingCity = addressMatchesMarket(city, estimate.label);
          const scoped = cityForecastAvailable(city, meta.modelInfo) && matchingCity;
          return <li key={key} data-testid="favorite-estimate"
          tabIndex={-1} ref={node => setRow(`estimate:${key}`,node)}>
          <div className="favorite-main-info"><div><h3>{estimate.label}</h3><p className="market-note">{CITY_NAMES[estimate.input.city??'']} · {estimate.input.rooms===0?'Студия':`${estimate.input.rooms} комн.`} · {formatDecimal(estimate.input.area_total)} м²</p></div>
            <div>{scoped ? <><p className="market-note">Оценка модели</p><strong>{formatRub(estimate.prediction.predicted_price)}</strong></>
              : <p className="market-note">{matchingCity ? 'Не удалось подтвердить модель для города сохранённой оценки.'
                : 'Город в адресе не совпадает с городом сохранённой оценки.'}</p>}
              {estimate.price != null && estimate.price > 0 && <p className="market-note">Цена продавца: {formatRub(estimate.price)}</p>}
              <p className="market-note">Рассчитано {observationDate(estimate.savedAt)}</p></div></div>
          <div className="favorite-actions">{scoped && rowCheckbox(`estimate:${key}`,estimate.label)}
            <button type="button" className="control-button" disabled={!scoped} onClick={()=>onRestore(estimate)}><Calculator size={16}/> Восстановить оценку</button>
            <button type="button" className="control-button favorite-remove" aria-label={`Удалить оценку: ${estimate.label}`} onClick={()=>removeFavorite(entry)}><Trash2 size={16}/> Удалить</button>
          </div>
        </li>;})}</ul>}
    </section>
    {!noItems && <p className="market-note favorite-compare-help">Выберите от двух до четырёх квартир для сравнения.</p>}
    {(removed.length > 0 || comparison.length >= 2) && <div className="favorite-dock">
      {removed.length > 0 && <ul aria-label="Недавние удаления" className="favorite-undo-list">
        {removed.map(row => <li key={row.key}>
          <span role="status">{row.kind === 'offer' ? 'Объявление удалено' : 'Оценка удалена'}<small>{row.kind === 'offer' ? row.entry.offer.address : row.entry.estimate.label}</small></span>
          <button type="button" className="control-button" ref={node => {
            if (node) undoButtons.current.set(row.key, node);
            else undoButtons.current.delete(row.key);
          }} onClick={() => undo(row)}>Отменить</button>
        </li>)}
      </ul>}
      {comparison.length >= 2 && <div className="favorite-dock-compare">
        <button ref={compareButton} type="button" className="estimate-button" aria-haspopup="dialog" onClick={() => setCompareOpen(true)}>
          <GitCompare size={17} aria-hidden="true" /> Сравнить ({comparison.length})
        </button>
      </div>}
    </div>}
    {visible && compareOpen && comparison.length >= 2 && <FavoriteComparison rows={comparison}
      onClose={() => closeCompare()} onClear={() => closeCompare(true)} />}
  </section>;
}
