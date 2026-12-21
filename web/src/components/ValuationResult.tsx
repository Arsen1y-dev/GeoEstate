import { availabilityLabel, availabilityRank } from '../utils/availability';
import { hasMetro } from '../utils/cities.mjs';
import { useEffect, useState, type ReactNode } from 'react';
import { ArrowUpRight, ChevronDown, Landmark, TrainFront, Trees } from 'lucide-react';
import type { ApartmentInput, Estimate, ExplanationResult, ListingReference, ListingSnapshot, RadarEstimate, ShapContribution } from '../types';
import { useGeoEstate } from '../context/GeoEstateContext';
import { formatRub, formatNum, formatDecimal } from '../utils/format';
import { observationDate, presentationPrice, sellerComparisonText, valuationLocationName } from '../utils/valuationPresentation';
import { fetchNearby } from '../api';
import { externalOfferUrl, localMarketDay, radarDayLabel, radarTimestampLabel, SOURCE_NAMES } from '../utils/radar';
import { matchedRadarEstimate, priceWarning } from '../utils/listingReview';
import { ListingReview } from './ListingReview';
import { ApartmentReport } from './ApartmentReport';
import { EngelsPhotoCredit } from './EngelsPhotoCredit';

export type { Estimate } from '../types';

function factorLabel(factor: ShapContribution) {
  switch (factor.feature_name) {
    case 'h3_res8': return 'Район';
    case 'h3_res9': return 'Квартал';
    case 'dist_center_km': return 'Расстояние до центра';
    case 'urban_quality_index': return 'Инфраструктура поблизости';
    case 'count_healthcare_1000m': return 'Медучреждения в радиусе 1 км';
    default: return factor.feature_label_ru.replace(/^NLP:\s*/, '');
  }
}

const FACTOR_GROUPS = ['Квартира', 'Дом', 'Расположение', 'Описание и прочее'] as const;

function factorGroup(name: string) {
  if (/^(h3_|dist_|count_|osm_|urban_quality|center_|metro_)/.test(name)) return 'Расположение';
  if (/^(building_|floors_total|housing_|is_newbuilding|parking|has_passenger|has_freight|year_|developer)/.test(name)) return 'Дом';
  if (/^(area_|rooms|floor|is_studio|is_apartments|renovation|bathroom|windows|ceiling|has_furniture|has_appliances)/.test(name)) return 'Квартира';
  return 'Описание и прочее';
}

function impact(value: number) {
  return `${value > 0 ? '+' : ''}${formatRub(value)}`;
}

function Factors({ explanation }: { explanation: ExplanationResult }) {
  const factors = Array.isArray(explanation.shap_contributions) ? explanation.shap_contributions : [];
  const modelAnalogues = factors.find(f => f.feature_name === 'local_comparables');
  const groups = FACTOR_GROUPS.map(name => ({ name, rows: factors.filter(f => f.feature_name !== 'local_comparables' && factorGroup(f.feature_name) === name).sort((a, b) => Math.abs(b.shap_value_rub) - Math.abs(a.shap_value_rub)) })).filter(g => g.rows.length);
  if (!groups.length && !modelAnalogues) return null;
  return (
    <section className="panel factors" aria-labelledby="factor-title">
      <h2 id="factor-title">Что влияет на цену</h2>
      <p className="valuation-help">Вклад в расчёт модели, не доказательство причинно-следственной связи.</p>
      <div className="factor-groups">
        {groups.map((group) => {
          const total = group.rows.reduce((sum, row) => sum + row.shap_value_rub, 0);
          return <details key={group.name} className="factor-group">
            <summary><span>{group.name}</span><strong className={total > 0 ? 'positive' : total < 0 ? 'negative' : ''}>{impact(total)}</strong></summary>
            <ul>{group.rows.map(f => <li key={f.feature_name}>
              <span>{factorLabel(f)}</span><strong className={f.shap_value_rub > 0 ? 'positive' : f.shap_value_rub < 0 ? 'negative' : ''}>{impact(f.shap_value_rub)}</strong>
            </li>)}</ul>
          </details>;
        })}
      </div>
      {modelAnalogues && <p className="valuation-help">Поправка модели по аналогам: <strong>{impact(modelAnalogues.shap_value_rub)}</strong>. Карточки поблизости показаны для сравнения и могут относиться к другому набору.</p>}
    </section>
  );
}

type NearbyRow = ListingSnapshot & { price: number; rooms: number; area_total: number; distance_km: number; observed_at: string };
const positive = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0;

function isNearbyRow(row: ListingSnapshot, city: string, radius: number): row is NearbyRow {
  return !!row && typeof row.offer_id === 'string' && !!row.offer_id && typeof row.address === 'string' && !!row.address.trim()
    && row.city === city && Object.prototype.hasOwnProperty.call(SOURCE_NAMES, row.source) && !!externalOfferUrl(row.url)
    && row.status === 'observed' && !!radarTimestampLabel(row.observed_at, city)
    && positive(row.price) && positive(row.area_total) && Number.isInteger(row.rooms) && Number(row.rooms) >= 0
    && typeof row.distance_km === 'number' && Number.isFinite(row.distance_km) && row.distance_km >= 0 && row.distance_km <= radius;
}

function useNearby(input?: ApartmentInput, listing?: ListingReference) {
  const [data, setData] = useState<{ key: string; radiusKm: number; items: NearbyRow[] }>();
  const [failure, setFailure] = useState<string>();
  const [retry, setRetry] = useState(0);
  const { city = 'moscow', latitude, longitude, area_total, rooms } = input ?? {};
  const offerId = listing?.offerId, source = listing?.source;
  const key = JSON.stringify([city, latitude, longitude, area_total, rooms, offerId, source, retry]);
  useEffect(() => {
    if (latitude == null || longitude == null || area_total == null || rooms == null) return;
    const controller = new AbortController();
    setData(undefined);
    setFailure(undefined);
    void fetchNearby({ city, latitude, longitude, area_total, rooms }, offerId ? { offerId, source } : undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      if (!Array.isArray(result?.items) || !positive(result.radius_km)) throw new Error('Invalid comparable data');
      const items = result.items.filter(item => isNearbyRow(item, city, result.radius_km));
      if (items.length !== result.items.length) throw new Error('Invalid comparable listing');
      setData({ key, radiusKm: result.radius_km, items: items.slice().sort((a, b) => availabilityRank(a)-availabilityRank(b)||a.distance_km - b.distance_km).slice(0, 5) });
    }).catch(() => {
      if (!controller.signal.aborted) setFailure(key);
    });
    return () => controller.abort();
  }, [city, latitude, longitude, area_total, rooms, offerId, source, key]);
  const current = data?.key === key ? data : undefined;
  return { data: current, loading: current == null && failure !== key, error: failure === key,
    retry: () => setRetry(value => value + 1) };
}

function Nearby({ state, city }: { state: ReturnType<typeof useNearby>; city: string }) {
  const { data, loading, error, retry } = state;
  const count = data?.items.length ?? 0;
  const radius = data ? `${formatDecimal(data.radiusKm)} км` : '';
  const days = data?.items.map(item => localMarketDay(item.observed_at, city)).sort() ?? [];
  const firstDay = days[0], lastDay = days[count - 1];
  const dates = firstDay === lastDay ? radarDayLabel(lastDay) : `${radarDayLabel(firstDay)} – ${radarDayLabel(lastDay)}`;

  return <section className="panel nearby" aria-labelledby="nearby-title" aria-busy={loading}>
    <h2 id="nearby-title">Похожие квартиры поблизости</h2>
    {loading ? <p role="status" className="valuation-help">Ищем в локальной выгрузке…</p> : error ? <p role="alert" className="valuation-help">Не удалось загрузить похожие квартиры. <button type="button" className="link-action" onClick={retry}>Повторить</button></p>
      : !count ? <p className="valuation-help">В пределах {radius} в локальной выгрузке нет предложений с такой комнатностью и близкой площадью.</p>
        : <>
          <p className="valuation-help">{data!.items.some(item=>availabilityRank(item)===0)?`Активность подтверждена за сутки у ${data!.items.filter(item=>availabilityRank(item)===0).length} из ${count}.`:'За последние сутки активность этих объявлений не подтверждена.'}</p>
          {count < 3 && <p className="valuation-help"><strong>Мало похожих предложений: {count}.</strong> По ним одним сложно судить о цене.</p>}
          <p className="nearby-evidence"><strong>Показано {count}</strong> · Наблюдения: {dates}</p>
          <p className="valuation-help">Та же комнатность, близкая площадь и расстояние до {radius}. Это цены объявлений для сравнения, не цены сделок. Статус указан по последней проверке.</p>
          <ul className="nearby-list">{data!.items.map(item => <li key={`${item.source}:${item.offer_id}`}>
            <div className="nearby-title"><a href={externalOfferUrl(item.url)} target="_blank" rel="noopener noreferrer">{item.address} <ArrowUpRight size={14} aria-hidden="true" /></a><strong>{formatRub(item.price)}</strong></div>
            <p className="nearby-metrics">{item.rooms === 0 ? 'Студия' : `${item.rooms} комн.`} · {formatDecimal(item.area_total)} м² · <strong>{formatRub(item.price / item.area_total)} за м²</strong></p>
            <p className="valuation-help">{item.distance_km === 0 ? 'Менее 10 м по прямой' : `${formatNum(item.distance_km * 1000)} м по прямой`} · {SOURCE_NAMES[item.source]} · Наблюдение {radarTimestampLabel(item.observed_at, city)} · {availabilityLabel(item)}</p>
          </li>)}</ul>
        </>}
  </section>;
}

interface ResultProps {
  priceLabel: string;
  forecastUnavailable?: boolean;
  onBrowseMarket?: () => void;
  marketActionLabel?: string;
  priceEditor?: ReactNode;
  city: string;
  label: string;
  result: Estimate | null;
  price?: number;
  radarEstimate?: RadarEstimate;
  input?: ApartmentInput;
  listingReference?: ListingReference;
  area: number;
  loading: boolean;
  waitingForFactors: boolean;
  error: boolean;
  favoriteAction?: ReactNode;
}

export function ValuationResult({ priceLabel, priceEditor, forecastUnavailable, marketActionLabel, onBrowseMarket, city, label, result, price, radarEstimate, input, listingReference, area, loading, waitingForFactors, error, favoriteAction }: ResultProps) {
  const { meta } = useGeoEstate();
  const prediction = result?.prediction;
  const spatial = prediction?.spatial_metrics;
  const range = prediction?.confidence_interval ?? radarEstimate?.forecastRange;
  const comparedPrice = prediction?.predicted_price ?? radarEstimate?.predictedPrice;
  const previous = matchedRadarEstimate(result?.radarEstimate, listingReference, city);
  const warning = listingReference && priceWarning(price, comparedPrice, previous);
  const address = valuationLocationName(result?.label || label);
  const presentation = prediction && range ? presentationPrice(prediction.predicted_price, range.lower_bound, range.upper_bound) : null;
  const computedInput = result?.input ?? (radarEstimate ? input : undefined);
  const comparableInput = computedInput && computedInput.area_total >= 10 && computedInput.area_total <= 500 ? computedInput : undefined;
  const nearby = useNearby(comparableInput, listingReference);
  const recentComparisonDay = nearby.data?.items.map(item => localMarketDay(item.observed_at, city)).sort().at(-1);
  const showExactBounds = range && presentation && price != null && (
    (price <= range.lower_bound && price >= presentation.lower && range.lower_bound !== presentation.lower) ||
    (price >= range.upper_bound && price <= presentation.upper && range.upper_bound !== presentation.upper)
  );
  return (
    <>
      <div className="panel valuation-summary">
        <div className={comparedPrice ? 'price-scene has-quote' : 'price-scene'} data-city={city}>
          <div className="price-content">
            <p className="price-city">{address || meta.cityLabels[city]}</p>
            {radarEstimate ? <h2>Оценка из радара</h2> : prediction && <h2>Прогноз модели</h2>}
            {prediction && range && presentation ? (
              <>
                <p className="price-value" title={`Неокруглённая оценка: ${formatRub(prediction.predicted_price)}`}>≈ {formatRub(presentation.price)}</p>
                <div className="price-range">
                  <p>Диапазон оценки</p>
                  <strong title={`Диапазон до округления: ${formatRub(range.lower_bound)} – ${formatRub(range.upper_bound)}. Это не гарантия сделки.`}>
                    {formatRub(presentation.lower)} – {formatRub(presentation.upper)}
                  </strong>
                </div>
                {prediction.model_version && <details className="valuation-help"><summary>Параметры расчёта</summary>
                  <p>{prediction.input_mode==='quick'?'Быстрая оценка':'Подробная оценка'}</p><p>{prediction.comparable_count ? `В поправке по месту учтено квартир: ${prediction.comparable_count}.` : 'Поправка по ценам квартир в этой точке не применялась.'}</p>
                  {([['Модель',prediction.model_version],['Обработка данных',prediction.preprocessing_version],['Выгрузка',prediction.snapshot_version],['Расчёт',prediction.calculation_id]] as const).map(([label,id])=>id&&<p key={label} title={id}>{label} · {id.slice(0,10)}</p>)}</details>}
                <p className="unit-value">{formatRub(prediction.predicted_price_per_m2)} за м² · {formatDecimal(result.input.area_total)} м²</p>
              </>
            ) : radarEstimate ? (
              <>
                <p className="price-value">{formatRub(radarEstimate.predictedPrice)}</p>
                {area > 0 && <p className="unit-value">{formatRub(radarEstimate.predictedPrice / area)} за м² · {formatDecimal(area)} м²</p>}
                {radarEstimate.forecastRange && <p className="valuation-help">Диапазон оценки: {formatRub(radarEstimate.forecastRange.lower_bound)} – {formatRub(radarEstimate.forecastRange.upper_bound)}</p>}
                {radarEstimate.historicalPrice != null && radarEstimate.historicalPrice !== radarEstimate.predictedPrice && <p className="valuation-help">Историческая оценка: {formatRub(radarEstimate.historicalPrice)}</p>}
                <p className="valuation-help">{radarEstimate.forecastBasis==='versioned' ? 'Версионированный пересчёт из радара · модель '+radarEstimate.modelVersion?.slice(0,10) : 'Историческая оценка: версия и диапазон не сохранены.'}</p>
              </>
            ) : forecastUnavailable ? (
              <>
                <p className="estimate-prompt">Для Энгельса пока нет проверенной модели оценки.</p>
                {onBrowseMarket && <button type="button" className="link-action mt-2" onClick={onBrowseMarket}>{marketActionLabel}</button>}
              </>
            ) : (
              <p className="estimate-prompt">
                {loading ? 'Считаем стоимость…' : error ? 'Оценка пока недоступна' :
                  input && area >= 10 && area <= 500 ? 'Данные для оценки готовы' : 'Нужны адрес и площадь'}
              </p>
            )}
          </div>
          <div className="price-photo" aria-hidden="true" />
        </div>
        {city === 'engels' && <p className="valuation-help engels-scene-credit"><EngelsPhotoCredit /></p>}
        {(price || priceEditor || forecastUnavailable && listingReference) && (
          <div className="comparison">
            {priceEditor}
            {!!price && <dl className="seller-price-summary">
              {!priceEditor && <div><dt>{priceLabel}</dt><dd>{formatRub(price)}</dd></div>}
              {positive(area) && <div><dt>{priceLabel} за м²</dt><dd>{formatRub(price / area)}</dd></div>}
            </dl>}
            {forecastUnavailable && listingReference && <p className="valuation-help">
              {!price && 'Цена не указана. '}{availabilityLabel(listingReference) + '. '}
              {listingReference.observedAt && observationDate(listingReference.observedAt)
                ? `Снимок за ${observationDate(listingReference.observedAt)}.` : 'Дата снимка неизвестна.'}
            </p>}
            {warning && <strong className="comparison-warning">Требует проверки</strong>}
            {price != null && comparedPrice != null && <p>{sellerComparisonText(price, comparedPrice, range, formatRub)}</p>}
            {showExactBounds && range && <p className="valuation-help">
              Границы до округления: {formatRub(range.lower_bound)} – {formatRub(range.upper_bound)}.
            </p>}
          </div>
        )}
        {radarEstimate && input && <div className="radar-recalculate">
          <button type="submit" form="valuation-editor" className="link-action radar-estimate-range" disabled={loading}>
            {loading ? 'Пересчитываем…' : 'Пересчитать оценку с диапазоном'}
          </button>
          {error
            ? <p className="valuation-help recalculate-error">Не удалось пересчитать. Показана прежняя оценка из радара. Попробуйте ещё раз.</p>
            : <p className="valuation-help">Пересчёт использует текущую модель и параметры формы; прежняя оценка остаётся отдельной.</p>}
        </div>}
        {comparableInput && nearby.data && <div className="valuation-evidence">
          <h3>Данные для сравнения</h3>
          <p className="valuation-help">{recentComparisonDay
            ? <>Предложений: <strong>{nearby.data.items.length}</strong>. Последнее наблюдение: {radarDayLabel(recentComparisonDay)}.</>
            : 'В локальной выгрузке нет похожих предложений поблизости.'}</p>
          {nearby.data.items.length > 0 && nearby.data.items.length < 3 && <p className="valuation-help">Предложений мало, ориентироваться только на них не стоит.</p>}
        </div>}
        {previous && <div className="saved-forecast">
          <p>Оценка из радара: <strong>{formatRub(previous.predictedPrice)}</strong>. Пересчёт по параметрам формы не заменяет её.</p>
        </div>}
        {warning && <div className="comparison"><ListingReview savedOnly={warning === 'saved'} /></div>}
        {prediction && <p className="comparison valuation-help">Модель опирается на цены объявлений, не сделок.</p>}
      </div>
      <div className="valuation-result-actions">
        <ApartmentReport key={JSON.stringify([city, result?.savedAt, radarEstimate?.offerId, radarEstimate?.source])}
          city={city} cityLabel={meta.cityLabels[city]} label={address} result={result} radarEstimate={radarEstimate}
          previousRadar={previous} input={input} price={price} priceLabel={priceLabel} loading={loading}
          comparables={nearby.data?.items ?? []} />
        {favoriteAction}
        {comparedPrice != null && input && onBrowseMarket && <button type="button" className="control-button valuation-map-action" onClick={onBrowseMarket}>{marketActionLabel}</button>}
      </div>
      {comparableInput && <Nearby state={nearby} city={comparableInput.city ?? city} />}
      {result?.explanation
        ? <Factors explanation={result.explanation} />
        : result && <p className="note-line">{waitingForFactors ? 'Готовим объяснение оценки…' : 'Факторы недоступны. Повторите расчёт позже.'}</p>}
      {prediction && <details className="panel valuation-method">
        <summary>Инфраструктура и методика <ChevronDown size={16} aria-hidden="true" /></summary>
        {spatial && <dl className="neighborhood">
          <div><Landmark aria-hidden="true" /><dt>До центра</dt><dd>{formatDecimal(spatial.dist_center_km)} км</dd></div>
          {hasMetro(city) && spatial.dist_metro_m >= 0 && <div>
            <TrainFront aria-hidden="true" /><dt>До метро</dt><dd>{formatNum(spatial.dist_metro_m)} м</dd>
          </div>}
          <div><Trees aria-hidden="true" /><dt>Индекс среды</dt><dd>{formatDecimal(spatial.urban_quality_index)} <span>/ 100</span></dd></div>
        </dl>}
        <div className="valuation-method-body">
          <p className="valuation-help">Прогноз зависит от адреса и характеристик квартиры. Диапазон — ориентир, а не гарантия сделки. Соседние объявления показываются для сравнения и могут относиться к другому набору данных.</p>
          {prediction.nlp_price_adjustment_rub != null && prediction.nlp_price_adjustment_rub !== 0 &&
            <p className="valuation-help">Вклад описания — {formatRub(prediction.nlp_price_adjustment_rub)}.</p>}
          {result?.explanation && <p className="valuation-help">Базовое значение модели — {formatRub(result.explanation.base_value_rub)}.</p>}
        </div>
      </details>}
    </>
  );
}
