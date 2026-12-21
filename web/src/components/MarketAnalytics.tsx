import { useSectionFilters } from '../context/GeoEstateContext';
import { Download, MapPin, RefreshCw } from 'lucide-react';
import { MarketTrend } from './MarketTrend';
import { useAnalyticsWindow } from './useAnalyticsWindow';
import { MarketComparison } from './MarketComparison';
import type { MarketAnalyticsCity } from '../types';
import { formatDecimal, formatNum, formatRubPerSquareMeter } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import { observedMedians, observedPriceChange, trendHasPrice } from '../utils/marketTrend';
import './market-sections.css';
import './market-analytics-enhanced.css';
import { downloadMarketCsv, downloadMarketXlsx } from '../utils/marketExport';

import december from '../data/engels-december-observations.json';
import { CITY_NAMES, marketWindowLabel } from '../utils/marketSections';
import { ENGELS_PUBLIC_MIN_SAMPLE, MARKET_PERIODS, type MarketPeriod, type EngelsArchive } from '../utils/engelsArchive';
const valueOrDash = (value: number | null | undefined) => Number.isFinite(value) ? formatNum(value) : '—';
const percentOrDash = (value: number | null | undefined) => Number.isFinite(value) ? `${formatDecimal(value)}%` : '—';
const pps = formatRubPerSquareMeter;
const signedPercent = new Intl.NumberFormat('ru-RU',{ signDisplay:'exceptZero', maximumFractionDigits:1 });

function Activity({ city }: { city: MarketAnalyticsCity }) {
  const days = city.series, known = days.filter(d => d.appeared != null || d.withdrawn != null);
  const peak = Math.max(1, ...days.flatMap(day => [day.appeared ?? 0, day.withdrawn ?? 0]));
  const step = 680 / Math.max(days.length, 1);
  return <section className="market-section" aria-labelledby="activity-market-title">
    <h2 id="activity-market-title">События в аналитическом индексе</h2>
    <p className="market-note">Первую фиксацию считаем только среди предложений, вошедших в аналитический индекс. Этот показатель не заменяет счётчик собранных карточек. Снято — есть явная запись о снятии. Повторные отметки не считаем. Это не число продаж.</p>
    {known.length > 0 ? <>
      <ul className="series-legend"><li><i style={{background:'var(--chart-appeared)'}} />Первые фиксации: {valueOrDash(city.appeared)}</li><li><i style={{background:'var(--chart-withdrawn)'}} />Снятия: {valueOrDash(city.withdrawn)}</li></ul>
      <svg viewBox="0 0 720 132" role="img" aria-label="Дневное число первых фиксаций и явных снятий" data-testid="market-lifecycle-chart" className="market-chart">
        <path d="M22 112H706" stroke="var(--line)" />
        {days.map((day,i) => <g key={day.day}>{([['appeared','var(--chart-appeared)'],['withdrawn','var(--chart-withdrawn)']] as const).map(([field,color],j) => {
          const count = day[field];
          if (!Number.isFinite(count) || count === 0) return null;
          const bar = count! / peak * 96;
          return <rect key={field} x={24+i*step+j*step*.44} y={112-bar} width={Math.min(18,step*.37)} height={bar} rx="1" fill={color}>
            <title>{radarDayLabel(day.day)}: {field === 'appeared' ? 'Первые фиксации' : 'Снятия'} {formatNum(count)}</title>
          </rect>;
        })}</g>)}
      </svg>
      <div className="market-chart-axis"><span>{radarDayLabel(days[0]?.day)}</span><span>Число событий</span><span>{radarDayLabel(days.at(-1)?.day)}</span></div>
      <details className="market-section-details"><summary>Данные по дням</summary><ul className="market-lifecycle-table">{days.map(day=><li key={day.day}>
        <strong>{radarDayLabel(day.day)}</strong><span>Наблюдений цены: {day.count}</span><span>Первые фиксации: {valueOrDash(day.appeared)}</span><span>Снятия: {valueOrDash(day.withdrawn)}</span>
      </li>)}</ul></details>
    </> : <p className="market-note" role="status">За этот период нет локальных записей о событиях.</p>}
  </section>;
}

interface AnalyticsProps {
  selectedCity: string;
  visible: boolean;
  onOpenZone?: (point: [number, number]) => void;
  archive?: EngelsArchive;
  engelsLive?: boolean;
  engelsServerArchive?: boolean;
}

export function MarketAnalytics({ selectedCity, visible, onOpenZone, archive, engelsLive, engelsServerArchive }: AnalyticsProps) {
  const [publicFilters, setPublicFilters] = useSectionFilters('analytics');
  const period = Number(publicFilters.period ?? 30) as MarketPeriod;
  const engels = selectedCity === 'engels';
  const canBrowseArchive = engels && (!!archive || engelsServerArchive);
  const archived = engels && (!engelsLive || canBrowseArchive && publicFilters.scope === 'archive');
  const localArchive = archived ? archive : undefined;
  const scope = engels ? archived ? 'historical_only' : 'live' : undefined;
  const request = useAnalyticsWindow({ city:selectedCity, period, scope, enabled:visible && !localArchive });
  const data = localArchive?.[period] ?? request.data;
  const status = data ? 'ready' : request.failed ? 'error' : 'loading';
  const city = data?.cities.find(c=>c.city===selectedCity);
  const details = data?.selected?.city === selectedCity ? data.selected : undefined;
  const maximum = details ? Math.max(1,...details.distribution.map(b=>b.count)) : 1;
  const minDailySample = localArchive ? ENGELS_PUBLIC_MIN_SAMPLE : 3;
  const name = CITY_NAMES[selectedCity] ?? selectedCity;
  const medians = city?.available ? observedMedians(city.series,minDailySample,data?.start,data?.end) : [];
  const fullMedians = medians.filter(row => !row.partial_day);
  const latest = fullMedians.at(-1) ?? medians.at(-1), change = observedPriceChange(fullMedians);
  const cityData = data && city ? {...data, cities:[city]} : undefined;
  const dateWindow = data?.start && data.end ? marketWindowLabel(data.start,data.end) : null;
  return <section className="workspace-width screen market-report" data-testid="market-analytics" aria-labelledby="market-report-title">
    <header className="screen-heading market-report-heading"><h1 id="market-report-title">Аналитика рынка</h1></header>
    {engels && engelsLive && canBrowseArchive && <div className="engels-analytics-scope" role="group" aria-label="Данные Энгельса">
      <button type="button" className="control-button" aria-pressed={!archived} onClick={() => setPublicFilters({ scope: undefined })}>Новые наблюдения</button>
      <button type="button" className="control-button" aria-pressed={archived} onClick={() => setPublicFilters({ scope: 'archive' })}>Архив цен</button>
    </div>}
    <section className="market-primary" aria-labelledby="market-trend-title">
      <h2 id="market-trend-title">{engels && data ? archived ? 'Архив цен · Энгельс' : 'Наблюдения рынка · Энгельс' : name}</h2>
      <p className="market-primary-label">Медиана цены предложения за м²</p>
      {latest && <p className="market-primary-value" data-testid="market-primary-price">{pps(latest.median_ppm2)}</p>}
      {latest && <p className="market-note">{radarDayLabel(latest.day)} · {formatNum(latest.count)} наблюд.{latest.partial_day ? ' · неполный день' : ''}</p>}
      {!archived && Number.isFinite(city?.complete_paired_median_pct) && <p className="market-primary-change" data-testid="market-primary-change">
        <b>{signedPercent.format(city!.complete_paired_median_pct!)}%</b>
        <span>медиана изменений цен одних объявлений · {valueOrDash(city?.complete_paired_count)} сопоставимых</span>
      </p>}
      {change && <p className="market-note">Разница дневных медиан: <strong>{signedPercent.format(change.percent)}%</strong> · {marketWindowLabel(change.first.day,change.last.day)}. Состав выборки меняется.</p>}
      {latest && medians.some(row=>row.partial_day) && <p className="market-note">Неполный день исключён из сравнения цен.</p>}
      {engels && <p className="market-note">{archived
        ? 'Сохранённые цены. Сколько квартир сейчас в продаже, неизвестно.'
        : 'Наблюдения объявлений, не сделки и не подтверждение продажи.'}</p>}
      {status === 'loading' ? <p className="market-note" role="status">Загружаем цены…</p>
        : status === 'error' ? <p className="market-note" role="alert">Не удалось загрузить аналитику. <button type="button" className="link-action" onClick={request.retry}><RefreshCw size={16}/> Повторить</button></p>
        : !cityData || !city?.available ? <p className="market-note" role="status">Нет подтверждённой выборки для выбранного периода.</p>
        : <MarketTrend key={`${selectedCity}:${scope}:${data?.start}:${data?.end}`} data={cityData} minDailySample={minDailySample}/>}
      <div className="market-period-row">
        <label className="market-report-filter">Период<select aria-label="Период наблюдения" value={period}
          onChange={event=>setPublicFilters({ period: event.target.value })}>{MARKET_PERIODS.map(days=><option key={days} value={days}>{days} дней</option>)}</select></label>
        {dateWindow && <p className="market-note"><strong>{dateWindow}</strong><br/>{medians.length}/{period} дней с медианой</p>}
        {cityData && city?.available && <div className="market-analytics-tools"><button type="button" className="control-button" onClick={()=>downloadMarketCsv(cityData)}><Download size={16}/> CSV</button><button type="button" className="control-button" onClick={()=>downloadMarketXlsx(cityData)}><Download size={16}/> XLSX</button></div>}
      </div>
    </section>
    {data && <>
      {city?.available && <section className="market-section" aria-labelledby="market-city-title"><h2 id="market-city-title">Показатели за период</h2>
        <dl className="market-city-summaries market-report-overview">
          <div><dt>Медиана по выборке</dt><dd><strong>{pps(city.median_ppm2)}</strong></dd></div>
          <div><dt>Наблюдения цен</dt><dd><strong>{formatNum(city.price_observations)}</strong></dd></div>
          <div><dt>{archived ? 'Объявлений в архиве' : 'Уникальных объявлений'}</dt><dd><strong>{formatNum(city.unique_offers)}</strong></dd></div>
        </dl>
        {archived && <p className="market-note">{formatNum(city.unique_offers)} архивных объявл. · {formatNum(city.price_observations)} наблюдений.</p>}
        {!archived && engels && city.latest_offer_count != null && <p className="market-note">
          К концу окна: {formatNum(city.latest_offer_count)} объявл. без подтверждённого снятия. Всего {formatNum(city.price_observations)} наблюдений цены.
        </p>}
      </section>}
    </>}
    <MarketComparison selectedCity={selectedCity} period={period} visible={visible} main={data}/>
    {data && <>
        {city?.available && details ? <>
          {!archived && <>
          <section className="market-section" aria-labelledby="market-monitoring-title"><h2 id="market-monitoring-title">Обновление данных · {CITY_NAMES[selectedCity]}</h2>
          {city.monitoring?.cycles ? <><div className="market-monitoring-counts">
            {([['Новые ссылки','new_links'],['Собрано карточек','new_cards'],['Перепроверено','rechecked']] as const).map(([label,field])=><div key={field}><span>{label}</span><strong>{valueOrDash(city.monitoring?.[field])}</strong>
              <small>Записей в циклах: {valueOrDash(city.monitoring?.[`${field}_reported_cycles`])} / {city.monitoring?.cycles}</small></div>)}
            </div><p className="market-note">Сумма операций из завершённых циклов парсера, не число уникальных квартир. Неизвестные значения не заменяем нулями. День окончания цикла учитывается по времени города. Индекс цен формируется отдельно и может отставать от сбора.</p>
            <details className="market-section-details"><summary>По дням</summary><ul className="market-lifecycle-table">{city.series.map(day=><li key={day.day}><strong>{radarDayLabel(day.day)}{day.partial_day?' · неполный':''}</strong><span>Карточки: {valueOrDash(day.monitoring?.new_cards)}</span><span>Перепроверки: {valueOrDash(day.monitoring?.rechecked)}</span><span>Снятия: {valueOrDash(day.monitoring?.newly_removed)}</span></li>)}</ul></details>
           </> : <p className="market-note">За этот период подтверждённых записей о циклах нет. Это не означает, что новых объявлений не было.</p>}
          {city.monitoring_truncated && <p className="market-note">Журнал обрезан по лимиту чтения; ранние дни могут быть неполными.</p>}
          </section><Activity city={city}/>
          <section className="market-section" aria-labelledby="market-drops-title"><h2 id="market-drops-title">Изменения цены одних объявлений · {CITY_NAMES[selectedCity]}</h2>
            <div className="market-matched-headline"><span>Медиана изменения между первым и последним полными днями наблюдения</span>
            <strong>{percentOrDash(city.complete_paired_median_pct)}</strong><small>{valueOrDash(city.complete_paired_count)} сопоставимых объявлений. Незавершённый день исключён.</small></div>
            <dl className="market-city-summaries market-drop-summary"><div><dt>Доля объявлений со снижением</dt><dd><strong>{percentOrDash(city.decrease_pct)}</strong></dd><dd>{valueOrDash(city.decreased_count)} из {valueOrDash(city.paired_count)} сопоставимых</dd></div>
              <div><dt>Медиана снижения</dt><dd><strong>{percentOrDash(city.median_decrease_pct)}</strong></dd><dd>Только среди тех, где цена снизилась</dd></div></dl>
            <p className="market-note">Сравниваем первую и последнюю фактические цены одного объявления в выбранном периоде. В знаменателе объявления, наблюдавшиеся минимум в два разных дня, включая лоты с неизменной ценой. Доля снижений выше учитывает и текущий день; отдельная медиана по полным дням не зависит от его состава.</p>
          </section>
          </>}
          <section className="market-section" aria-labelledby="market-distribution-title"><h2 id="market-distribution-title">Распределение цен · {CITY_NAMES[selectedCity]}</h2>
            <p className="market-note">{archived ? `Сохранённые цены из ${formatNum(details.distribution_count)} объявл. Общая цена квартиры, ₽.` :
              `Последние наблюдения по ${formatNum(details.distribution_count)} предложениям ${engels ? 'без подтверждённого снятия' : 'не снятым'} к концу периода. Общая цена квартиры, ₽.`}</p>
            {details.distribution_count>0 ? <ul className="market-distribution">{details.distribution.map(bin=><li key={bin.from}><span>{bin.to==null?`От ${formatNum(bin.from/1e6)} млн`:bin.from===0?`До ${formatNum(bin.to/1e6)} млн`:`${formatNum(bin.from/1e6)}–${formatNum(bin.to/1e6)} млн`}</span>
              <i aria-hidden="true"><i style={{width:`${100*bin.count/maximum}%`}}/></i><strong>{formatNum(bin.count)}</strong></li>)}</ul> : <p className="market-note">Нет датированных цен для распределения.</p>}
          </section>
          {!archived && (!engels || onOpenZone) && <section className="market-section" aria-labelledby="market-zones-title"><h2 id="market-zones-title">Цены по областям карты · {CITY_NAMES[selectedCity]}</h2>
            <p className="market-note">Области карты — не административные районы. Показываем до 12 зон с наибольшим числом наблюдаемых предложений в текущем периоде.</p>
            {details.zones.length ? <ul className="market-zone-table" aria-label="Цены по областям карты">{details.zones.map((row,index)=><li key={row.h3_index}>
              <div><strong>Область {index+1}</strong><span>Откройте на карте</span></div><div><strong>{pps(row.median_ppm2)}</strong><span>{formatNum(row.count)} объявл. · {radarDayLabel(row.last_day)}</span></div>
              <button type="button" className="control-button" aria-label={`Открыть область ${index+1} на карте`} onClick={()=>onOpenZone?.([row.latitude,row.longitude])}><MapPin size={16}/> На карте</button>
            </li>)}</ul>:<p className="market-note">Нет зон с ценами в выбранном окне.</p>}
          </section>}
        </>:null}
        {city?.available && <details className="market-section market-section-details"><summary>Как считаем</summary>
          <p className="market-note">Это цены объявлений, не сделок и не весь рынок. Период заканчивается последним днём наблюдений или завершённых циклов. Дни без цен остаются пустыми.</p>
          <p className="market-note">Берём одну цену на объявление в день. Для медианы нужно не меньше {minDailySample} цен за день; пропуски не соединяем. Разница первой и последней медиан не показывает, как изменилась цена одних и тех же квартир.</p>
          <p className="market-note">{archived ? 'Медиана за период считается по сохранённым ценам. Актуальность и снятие объявлений не проверялись.' :
            'Для медианы по выборке берём последнюю наблюдавшуюся цену каждого объявления и исключаем снятые к концу периода. Одна квартира может встречаться на нескольких площадках.'}</p>
          <details className="market-section-details"><summary>Дневные значения и объём</summary>
            <ul className="market-lifecycle-table" aria-label={name}>{city.series.map(row=><li key={row.day}>
              <strong>{radarDayLabel(row.day)}{row.partial_day?' · неполный':''}</strong><span>{trendHasPrice(row,minDailySample) ? pps(row.median_ppm2) : 'Нет медианы'}</span>
              <span>{row.covered === false || !row.count ? 'Нет наблюдений цены' : `${formatNum(row.count)} наблюд.`}</span>
            </li>)}</ul>
          </details>
        </details>}
      </>}
    {localArchive?.[90].end === '2026-11-26' && <section className="market-section" aria-labelledby="engels-december-title">
      <h2 id="engels-december-title">Наблюдения за 2–8 декабря 2026 г.</h2>
      <p>Медиана цены предложения: <strong>{pps(december.median_ppm2)}</strong>. {formatNum(december.price_observations)} наблюдения за {december.period.observed_days} дней.</p>
      <p className="market-note">Это отдельная выборка. Выбор периода выше меняет только ноябрьский архив. По разнице медиан нельзя судить об изменении цен.</p>
    </section>}
  </section>;
}
