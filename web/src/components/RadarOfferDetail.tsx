import { verifiedForecast, forecastDeltaLabel, forecastFallback } from "../utils/versionedRadar";
import { availabilityLabel } from '../utils/availability';
import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, Calculator, Heart, MapPin, X } from 'lucide-react';
import { fetchRadarHistory } from '../api';
import type { RadarObservation, RadarOffer } from '../types';
import { formatDecimal, formatRub } from '../utils/format';
import { externalOfferUrl, mapCoordinates, radarChartPoints, radarDayLabel, radarTimestampLabel, SOURCE_NAMES } from '../utils/radar';
import { requiresListingReview } from '../utils/listingReview';
import { ListingReview } from './ListingReview';

interface OfferProps {
  item: RadarOffer;
  city: string;
  saved: boolean;
  onClose: () => void;
  onToggleSaved: () => void;
  onEvaluate?: () => void;
  onShowMap?: () => void;
}

function PriceObservations({ item, city }: { item: RadarOffer; city: string }) {
  const [values, setValues] = useState<RadarObservation[]>([]);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => { controller.abort(); setStatus('error'); }, 18000);
    setStatus('loading'); setValues([]);
    void fetchRadarHistory(city, item.source ?? '', item.offer_id, controller.signal).then(result => {
      if (!controller.signal.aborted) { setValues(radarChartPoints(result, city)); setStatus('ready'); }
    }).catch(() => {
      if (!controller.signal.aborted) setStatus('error');
    }).finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [city, item.offer_id, item.source, retry]);

  const first = values.at(0), last = values.at(-1);
  const sufficient = status === 'ready' && first && last && values.length >= 2;
  const min = sufficient ? Math.min(...values.map(p => p.price)) : 0;
  const max = sufficient ? Math.max(...values.map(p => p.price)) : 0;
  const time = (point: RadarObservation) => Date.parse(`${point.day}T00:00:00Z`);
  return <section className="offer-history" aria-labelledby="offer-history-title" aria-busy={status === 'loading'}>
    <h3 id="offer-history-title">История цены</h3>
    {status === 'loading' && <p role="status">Читаем сохранённые наблюдения…</p>}
    {status === 'error' && <p role="alert">Не удалось загрузить историю. <button className="link-action" onClick={() => setRetry(i => i + 1)}>Повторить</button></p>}
    {status === 'ready' && !sufficient && <p>Недостаточно истории: нужны наблюдения хотя бы за два разных дня.</p>}
    {sufficient && <>
      <p>Только зафиксированные цены предложения. Между наблюдениями данных нет.</p>
      <svg viewBox="0 0 360 116" role="img" aria-label={`График истории: ${values.length} дней наблюдений`} data-testid="radar-price-chart" className="offer-chart">
        <path d="M16 16H344M16 53H344M16 90H344" stroke="var(--line)" fill="none" />
        {values.map(point => <circle key={point.day} cx={16 + 328 * (time(point) - time(first)) / (time(last) - time(first))}
          cy={max === min ? 53 : 90 - 74 * (point.price - min) / (max - min)} r="5" fill="var(--action)" stroke="var(--surface)" strokeWidth="1.5">
          <title>{radarDayLabel(point.day)}: {formatRub(point.price)}</title>
        </circle>)}
      </svg>
      <div className="offer-chart-endpoints"><span>{radarDayLabel(first.day)} · {formatRub(first.price)}</span><span>{radarDayLabel(last.day)} · {formatRub(last.price)}</span></div>
      <details className="offer-observation-list"><summary>Все наблюдения ({values.length})</summary>
        <ol>{values.map(point => <li key={point.day}><span>{radarDayLabel(point.day)}</span><strong>{formatRub(point.price)}</strong></li>)}</ol>
      </details>
    </>}
  </section>;
}

function OfferDates({ item, city }: { item: RadarOffer; city: string }) {
  const publication = radarDayLabel(item.published_on);
  const rows = new Map<string, string[]>();
  // A capture, a price observation and a recheck are separate facts, even on the same local day.
  for (const [label, stamp] of [
    ['Первая фиксация', item.first_seen_at],
    ['Сбор карточки', item.snapshot_at],
    ['Цена предложения', item.price_observed_at],
    ['Последняя перепроверка', item.last_recheck_at],
  ] as const) {
    const day = radarTimestampLabel(stamp, city);
    if (day) rows.set(day, [...(rows.get(day) ?? []), label]);
    else if (label === 'Последняя перепроверка') rows.set('Нет записи', [label]);
  }
  return <details className="offer-dates-detail">
    <summary>Даты объявления</summary>
    <dl className="offer-dates">
      <div><dt>Публикация</dt><dd>{publication ? publication + (item.publication_precision === 'reconstructed' ? ' · год восстановлен по дате сбора' : '')
        : item.publication_label ? `${item.publication_label} (как на площадке, точной даты нет)` : 'Не указана'}</dd></div>
      {Array.from(rows, ([date, labels]) => <div key={date}>
        <dt>{labels.map((label, index) => index ? label.toLowerCase() : label).join(', ')}</dt><dd>{date}</dd>
      </div>)}
    </dl>
  </details>;
}

export function RadarOfferDetail({ item, city, saved, onClose, onToggleSaved, onEvaluate, onShowMap }: OfferProps) {
  const sheet = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = sheet.current;
    if (!dialog?.open) dialog?.showModal();
    return () => { if (dialog?.open) dialog.close(); };
  }, []);
  const platform = SOURCE_NAMES[item.source ?? ''] ?? 'Локальная выгрузка';
  const target = externalOfferUrl(item.url);
  const points = mapCoordinates(item, city);
  const actualCity = item.city || city;
  // Only an observed price has a guaranteed date on which the item wasn't marked withdrawn.
  const status=availabilityLabel(item);
  const versioned=verifiedForecast(item);
  const saveLabel = saved ? 'Убрать из избранного' : 'Добавить в избранное';
  return <dialog ref={sheet} className="listing-sheet offer-sheet" aria-label="Сведения об объявлении" onCancel={event => {event.preventDefault();onClose();}}
    onClick={event => { if (event.target === event.currentTarget) { const frame = event.currentTarget.getBoundingClientRect();
      if (event.clientX < frame.left || event.clientX > frame.right || event.clientY < frame.top || event.clientY > frame.bottom) onClose(); } }}>
    <header className="offer-header">
      <div><h2>{item.address}</h2><p>{item.rooms === 0 ? 'Студия' : item.rooms == null ? 'Комнаты не указаны' : `${item.rooms} комн.`} · {item.observed_fields && item.observed_area==null?"Площадь не указана":formatDecimal(item.area_total)+" м²"}{item.floor ? ` · этаж ${item.floor}${item.floors_total ? ` из ${item.floors_total}` : ''}` : ''} <span className="whitespace-nowrap">· {platform}</span></p></div>
      <button type="button" className="theme-control" aria-label="Закрыть сведения об объявлении" onClick={onClose}><X size={20} aria-hidden="true" /></button>
    </header>
    <div className="offer-sheet-main">
      <div className="offer-quote">
        <div><p>Цена продавца</p><strong>{formatRub(item.actual_price)}</strong></div>
        <div><p>Оценка из радара</p><span>{formatRub(item.predicted_price)}</span><small className="offer-muted">{item.forecast_basis==='versioned' ? 'Проверенная версия модели' : 'Сохранена без версии модели'}</small></div>
      </div>
      <p className="offer-difference"><strong>{forecastDeltaLabel(item.undervalued_pct)}{item.forecast_basis==='historical_unverified'?' (историческая оценка)':''}</strong>{typeof item.price_drop_pct === 'number' && item.price_drop_pct > 0 && <span>· цена снижена на {formatDecimal(item.price_drop_pct)}%</span>}</p>
      {versioned ? <details className="offer-exclusions">
        <summary>Пакетный пересчёт: {formatRub(versioned.predicted_price)} · {forecastDeltaLabel(versioned.undervalued_pct)}</summary>
        <p>Сверено при загрузке с параметрами объявления и текущими версиями модели, обработки и выгрузки. Сохранённая прежняя оценка и история не изменяются.</p>
        <dl><div><dt>Прогноз</dt><dd>{formatRub(versioned.predicted_price)}</dd></div><div><dt>Диапазон</dt><dd>{formatRub(versioned.confidence_interval.lower_bound)} – {formatRub(versioned.confidence_interval.upper_bound)}</dd></div>
          <div><dt>Модель</dt><dd title={versioned.model_version}>{versioned.model_version.slice(0,10)}</dd></div><div><dt>Расчёт</dt><dd title={versioned.calculation_id}>{versioned.calculation_id.slice(0,10)}</dd></div><div><dt>Дата пересчёта</dt><dd>{radarTimestampLabel(versioned.calculated_at,actualCity)??'—'}</dd></div></dl>
        <p className="offer-muted">{item.legacy_saved_estimate && <>Историческая оценка: {formatRub(item.legacy_saved_estimate.predicted_price)}. </>}Это прогноз цены предложения, а не сделки. Кнопка сравнения выполнит новый расчёт по текущим параметрам.</p>
      </details> : <p className="offer-muted">{item.versioned_forecast ? forecastFallback(item) : 'Версионированный пересчёт не предоставлен.'} Используется сохранённая оценка.</p>}
      <p className="offer-muted offer-status">{status}</p>
      <div className="offer-actions">
        <div>
          {onEvaluate && <button type="button" className="estimate-button" onClick={onEvaluate}><Calculator size={17} aria-hidden="true" /> Сравнить с оценкой</button>}
          <button type="button" className="control-button" aria-label={saveLabel} title={saveLabel} aria-pressed={saved} onClick={onToggleSaved}>
            <Heart size={19} fill={saved ? 'currentColor' : 'none'} aria-hidden="true" />{!onEvaluate && saveLabel}
          </button>
        </div>
        <div>
          {points && onShowMap ? <button type="button" className="control-button" onClick={onShowMap}><MapPin size={17} aria-hidden="true" /> Показать на карте</button> : <p className="offer-muted">Точных координат в выгрузке нет.</p>}
          {target && <a className="link-action" href={target} target="_blank" rel="noopener noreferrer">На площадку <ArrowUpRight size={16} aria-hidden="true" /></a>}
        </div>
      </div>
      {requiresListingReview(item) && <div className="offer-warning"><strong>Требует проверки</strong><ListingReview /></div>}
      <OfferDates item={item} city={actualCity} />
      <PriceObservations item={item} city={actualCity} />
      <p className="offer-muted">Проверьте доступность на площадке. Снятие объявления не подтверждает сделку.</p>
    </div>
  </dialog>;
}
