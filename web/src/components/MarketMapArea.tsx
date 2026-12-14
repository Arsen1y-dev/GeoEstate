import { useEffect, useState } from 'react';
import { ArrowUpRight, Calculator, Heart, LocateFixed, X } from 'lucide-react';
import { fetchMarketArea } from '../api';
import type { ListingSnapshot, MarketFeature, MarketMapQuery } from '../types';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { addressMatchesMarket } from '../utils/cities.mjs';
import { marketFavorite, setOfferFavorite, useFavoriteOffers } from '../utils/favoriteOffers';
import { offerKey } from '../utils/radar';
import { findMarketCell } from '../utils/marketMap';
import { observationDate } from '../utils/valuationPresentation';

export const MARKETPLACES: Record<string, string> = { yandex: 'Яндекс Недвижимость', avito: 'Авито', cian: 'Циан' };
export const marketDate = (value?: string | null) => observationDate(value) ?? 'дата неизвестна';
export const deltaText = (value: number | null | undefined) => value == null ? '—' : `${value > 0 ? '+' : ''}${formatDecimal(value)}%`;
export type MapSelection = { cell: string; label?: string; point?: [number, number]; landmark?: string };

interface PanelProps {
  selection: MapSelection;
  feature?: MarketFeature;
  query: MarketMapQuery;
  pins: MapSelection[];
  onCompare: (item: MapSelection) => void;
  onClose: () => void;
  onMarkers: (rows: ListingSnapshot[]) => void;
  onLocate: (row: ListingSnapshot) => void;
  onEvaluate?: () => void;
  observations: number;
  requestKey: number;
}

export function MarketMapArea({ selection, feature, query, pins, onCompare, onClose, onMarkers, onLocate, onEvaluate, observations, requestKey }: PanelProps) {
  const favorites = useFavoriteOffers();
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [items, setItems] = useState<ListingSnapshot[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const props = feature?.properties;
  const saved = pins.some(pin => pin.cell === selection.cell);
  const sample = props?.listings_count ?? 0;

  useEffect(() => {
    const controller = new AbortController();
    const cutoff = window.setTimeout(() => { controller.abort(); setLoading(false); setError(true); }, 16000);
    setLoading(true);
    setError(false);
    if (!offset) setItems([]);
    void fetchMarketArea(query, selection.cell, offset, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      const records = result.items.filter(row => (query.city !== 'engels' && !row.city || row.city === query.city)
        && addressMatchesMarket(query.city, row.address));
      setItems(before => offset ? [...before.slice(0, offset), ...records] : records);
      setTotal(records.length === result.items.length ? result.total : offset + records.length);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    }).finally(() => {
      window.clearTimeout(cutoff);
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => { window.clearTimeout(cutoff); controller.abort(); };
  }, [query, selection.cell, offset, retry, requestKey]);

  useEffect(() => { onMarkers(items); return () => onMarkers([]); }, [onMarkers, items]);

  const landmark = selection.landmark ?? (feature && items.find(row =>
    row.city === query.city && row.address?.trim() && typeof row.latitude === 'number' && typeof row.longitude === 'number' &&
    Number.isFinite(row.latitude) && Number.isFinite(row.longitude) &&
    findMarketCell([feature], row.latitude, row.longitude))?.address);
  return <aside aria-label="Показатели выбранной области" tabIndex={-1} className="market-float market-drawer market-area-drawer" data-testid="market-map-area">
    <header className="market-drawer-head">
      <div><p>Область сетки H3</p><h2>{landmark ? 'Зона карты' : selection.label ?? 'Зона карты'}</h2>
        {landmark && <p className="market-area-landmark">Ориентир: {landmark}</p>}</div>
      <button type="button" className="theme-control" aria-label="Закрыть сведения об области" onClick={onClose}><X size={18} aria-hidden="true" /></button>
    </header>
    <div className="market-drawer-scroll">
    {props ? <>
      <p className="market-hero-value">{formatNum(props.median_price_per_m2)} <small>₽/м²</small></p>
      <p className="market-muted">Медианная цена предложений после фильтров</p>
      <dl className="market-details">
        <div><dt>Покрытие</dt><dd>{formatNum(sample)} объявл. · {sample < 5 ? 'мало' : sample < 15 ? 'средне' : 'много'}</dd></div>
        <div><dt>Последнее наблюдение</dt><dd>{marketDate(props.observed_at)}</dd></div>
        <div><dt>Не снято / снято</dt><dd>{props.active_count ?? 0} / {props.closed_count ?? 0}{props.unknown_count > 0 && ` · ${props.unknown_count} без статуса`}</dd></div>
        <div><dt>Цена за период</dt><dd>{props.change_pct == null ? 'Мало истории' : deltaText(props.change_pct)} · {props.paired_count ?? 0} пар</dd></div>
        {props.infrastructure_available && <div><dt>Инфраструктура</dt><dd>{formatDecimal(props.urban_quality_index)} / 100</dd></div>}
      </dl>
    </> : <p className="market-muted">Нет показателей области по текущим фильтрам.</p>}
    <div className="market-drawer-actions">
      <button type="button" className="control-button" aria-pressed={saved} disabled={!saved && pins.length >= 2} onClick={() => onCompare(selection)}>{saved ? 'Убрать из сравнения' : 'Добавить к сравнению'}</button>
    </div>
    <section className="market-offers" aria-label="Объявления в области" aria-busy={loading}>
      <h3>Объявления в области {total > 0 && <span>{formatNum(total)}</span>}</h3>
      <p className="market-muted">Цены предложения из выгрузки. Доступность сегодня не проверялась.</p>
      {loading && <p role="status" className="market-muted">Загружаем объявления…</p>}
      {error && <p role="alert" className="market-muted">Не удалось загрузить объявления. <button className="link-action" type="button" onClick={() => setRetry(i => i + 1)}>Повторить</button></p>}
      {!loading && !error && !items.length && <p className="market-muted">Нет объявлений с такими фильтрами.</p>}
      {items.length > 0 && <ol className="market-offer-list">{items.map(row => {
        const favorite = query.city === 'engels' ? marketFavorite(row) : undefined;
        const isSaved = !!favorite && favorites.some(entry => entry.key === offerKey(favorite));
        return <li key={`${row.source}:${row.offer_id}`}>
        <div className="market-offer-heading">
          <a href={row.url} target="_blank" rel="noopener noreferrer">{row.address} <ArrowUpRight size={13} aria-hidden="true" /></a>
          <div className="market-listing-actions">
            <button type="button" className="theme-control" aria-label={`Показать на карте: ${row.address}`} onClick={() => onLocate(row)}><LocateFixed size={17} aria-hidden="true" /></button>
            {favorite && <button type="button" className="theme-control" aria-pressed={isSaved} aria-label={`В избранном: ${row.address}`}
              onClick={() => setOfferFavorite(favorite, query.city, !isSaved)}><Heart size={17} fill={isSaved ? 'currentColor' : 'none'} aria-hidden="true" /></button>}
          </div>
        </div>
        <p><strong>{formatRub(row.price)}</strong> <span>· {row.rooms == null ? 'Комнаты не указаны' : row.rooms === 0 ? 'Студия' : `${row.rooms} комн.`} · {formatDecimal(row.area_total)} м²</span></p>
        <p className="market-muted">{MARKETPLACES[row.source] ?? 'Выгрузка'} · {marketDate(row.observed_at)} · {row.status === 'withdrawn' ? 'Снято' : row.status === 'observed' ? 'Не числилось снятым' : 'Статус неизвестен'}</p>
      </li>;})}</ol>}
      {items.length > 0 && items.length < total && <button type="button" disabled={loading || error} className="control-button" onClick={() => setOffset(items.length)}>Показать ещё объявления</button>}
    </section>
    {observations > 1 && <p className="market-muted market-drawer-foot">Точки показывают местоположение из объявления. В одном доме может быть несколько предложений.</p>}
    </div>
    {onEvaluate && <footer className="market-drawer-cta">
      <button type="button" className="estimate-button" aria-label="Оценить квартиру в этой области" onClick={onEvaluate}>
        <Calculator size={16} aria-hidden="true" /><span className="market-cta-full">Оценить квартиру в этой области</span><span className="market-cta-compact">Оценить здесь</span>
      </button>
    </footer>}
  </aside>;
}

export function MarketMapCompare({ pins, features, onClose, onRemove }: { pins: MapSelection[]; features: MarketFeature[]; onClose: () => void; onRemove: (selection: MapSelection) => void }) {
  return <aside aria-label="Сравнение областей" tabIndex={-1} className="market-float market-drawer" data-testid="market-map-compare">
    <header className="market-drawer-head">
      <div><p>Данные по сетке H3</p><h2>Сравнение областей</h2></div>
      <button type="button" className="theme-control" aria-label="Закрыть сравнение" onClick={onClose}><X size={18} aria-hidden="true" /></button>
    </header>
    <p className="market-muted">Области сетки, не официальные районы. Один масштаб и одни фильтры для обеих.</p>
    {pins.length < 2 && <p className="market-muted">Выберите на карте {pins.length ? 'вторую область' : 'две области'} и добавьте к сравнению.</p>}
    <div className="market-compare-grid">{pins.map((pin, index) => {
      const p = features.find(f => f.properties.h3_index === pin.cell)?.properties;
      return <section key={pin.cell} className="market-compare-column">
        <h3>{pin.landmark ?? pin.label ?? `Область ${index === 0 ? 'А' : 'Б'}`}</h3>
        <button type="button" className="link-action" onClick={() => onRemove(pin)}>Убрать</button>
        {!p ? <p className="market-muted">Нет данных по текущим фильтрам</p> : <dl>
          <div><dt>Медиана</dt><dd>{formatNum(p.median_price_per_m2)} ₽/м²</dd></div>
          <div><dt>Объявления</dt><dd>{formatNum(p.listings_count)}</dd></div>
          <div><dt>Цена за период</dt><dd>{p.change_pct == null ? 'Мало истории' : deltaText(p.change_pct)} · {p.paired_count ?? 0} пар</dd></div>
          <div><dt>Наблюдение</dt><dd>{marketDate(p.observed_at)}</dd></div>
        </dl>}
      </section>;
    })}</div>
  </aside>;
}
