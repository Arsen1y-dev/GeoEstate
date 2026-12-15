import { useEffect, useState } from 'react';
import { useSectionFilters } from '../context/GeoEstateContext';
import { MapPin, RefreshCw } from 'lucide-react';
import { MarketTrend } from './MarketTrend';
import { fetchMarketAnalytics } from '../api';
import type { MarketAnalyticsCity, MarketAnalyticsResult } from '../types';
import { formatDecimal, formatNum } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import './market-sections.css';

import december from '../data/engels-december-observations.json';
import { CITY_NAMES, marketWindowLabel } from '../utils/marketSections';
import { ENGELS_PUBLIC_MIN_SAMPLE, MARKET_PERIODS, type MarketPeriod, type EngelsArchive } from '../utils/engelsArchive';
const valueOrDash = (value: number | null | undefined) => Number.isFinite(value) ? formatNum(value) : '—';
const percentOrDash = (value: number | null | undefined) => Number.isFinite(value) ? `${formatDecimal(value)}%` : '—';
const pps = (value: number | null | undefined) => Number.isFinite(value) ? `${formatNum(value)} ₽/м²` : '—';
function Activity({ city }: { city: MarketAnalyticsCity }) {
  const days = city.series, known = days.filter(d => d.appeared != null || d.withdrawn != null);
  const peak = Math.max(1, ...days.flatMap(day => [day.appeared ?? 0, day.withdrawn ?? 0]));
  const step = 680 / Math.max(days.length, 1);
  return <section className="market-section" aria-labelledby="activity-market-title">
    <h2 id="activity-market-title">Появления и снятия</h2>
    <p className="market-note">Появилось — впервые увидели в выгрузке, не впервые опубликовали. Снято — есть явная запись о снятии. Повторные отметки не считаем. Это не число продаж.</p>
    {known.length > 0 ? <>
      <ul className="series-legend"><li><i style={{background:'var(--series-a)'}} />Первые фиксации: {valueOrDash(city.appeared)}</li><li><i style={{background:'var(--series-b)'}} />Снятия: {valueOrDash(city.withdrawn)}</li></ul>
      <svg viewBox="0 0 720 132" role="img" aria-label="Дневное число первых фиксаций и явных снятий" data-testid="market-lifecycle-chart" className="market-chart">
        <path d="M22 112H706" stroke="var(--line)" />
        {days.map((day,i) => <g key={day.day}>{([['appeared','var(--series-a)'],['withdrawn','var(--series-b)']] as const).map(([field,color],j) => {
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
  const [reload, setReload] = useState(0);
  const [load, setLoad] = useState<{ key: string; data?: MarketAnalyticsResult }>();
  const engels = selectedCity === 'engels';
  const canBrowseArchive = engels && (!!archive || engelsServerArchive);
  const archived = engels && (!engelsLive || canBrowseArchive && publicFilters.scope === 'archive');
  const localArchive = archived ? archive : undefined;
  const requestScope = engels ? archived ? 'historical_only' : 'live' : undefined;
  const key = `${selectedCity}:${period}:${requestScope}:${reload}`;
  const settled = load?.key === key;
  useEffect(() => {
    if (!visible || localArchive || settled) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => { controller.abort(); setLoad({ key }); }, 45000);
    void fetchMarketAnalytics(selectedCity, period, controller.signal, requestScope).then(result => {
      if (controller.signal.aborted) return;
      const data = engels ? { ...result, cities: result.cities.filter(row => row.city === selectedCity),
        selected: result.selected?.city === selectedCity ? result.selected : null } : result;
      if (engels && result.cities.length > 0 && data.cities.length !== 1) { setLoad({ key }); return; }
      setLoad({ key, data });
    }).catch(() => {
      if (!controller.signal.aborted) setLoad({ key });
    }).finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [selectedCity, period, visible, key, requestScope, engels, localArchive, settled]);
  const data = localArchive?.[period] ?? (settled ? load?.data : undefined);
  const status = data ? 'ready' : settled ? 'error' : 'loading';
  const city = data?.cities.find(c=>c.city===selectedCity);
  const details = data?.selected?.city === selectedCity ? data.selected : undefined;
  const maximum = details ? Math.max(1,...details.distribution.map(b=>b.count)) : 1;
  return <section className="workspace-width screen market-report" data-testid="market-analytics" aria-labelledby="market-report-title">
    <header className="screen-heading"><h1 id="market-report-title">Аналитика рынка</h1>
      <label className="market-report-filter">Период<select aria-label="Период наблюдения" value={period} onChange={event=>setPublicFilters({ period: event.target.value })}>{MARKET_PERIODS.map(days=><option key={days} value={days}>{days} дней</option>)}</select></label>
    </header>
    {engels && engelsLive && canBrowseArchive && <div className="engels-analytics-scope" role="group" aria-label="Данные Энгельса">
      <button type="button" className="control-button" aria-pressed={!archived} onClick={() => setPublicFilters({ scope: undefined })}>Новые наблюдения</button>
      <button type="button" className="control-button" aria-pressed={archived} onClick={() => setPublicFilters({ scope: 'archive' })}>Архив цен</button>
    </div>}
    {engels && <p className="market-note">{archived ? 'Архивные наблюдения цен объявлений. Актуальность предложений не проверялась.' :
      'Новые наблюдения цен объявлений Энгельса. Это не цены сделок и не подтверждение, что квартиры всё ещё в продаже.'}</p>}
    {status==='loading' ? <p role="status" className="market-note">Считаем показатели по выгрузкам…</p> : status==='error' ? <p role="alert" className="market-note">Не удалось загрузить аналитику. <button className="link-action" onClick={()=>setReload(n=>n+1)}><RefreshCw size={16}/> Повторить</button></p>
      : data && (engels && !city?.available ? <p className="market-note" role="status">Для Энгельса нет подтверждённой статистики в выбранном периоде.</p> : <>
        <section className="market-section market-trend-section" aria-labelledby="market-trend-title">
          <h2 id="market-trend-title">Динамика цены за м²</h2>
          <p className="market-note market-trend-dates"><span>Цены объявлений</span>
            {data.start && data.end && <> · <strong>{marketWindowLabel(data.start,data.end)}</strong></>}</p>
          <MarketTrend key={`${data.start}:${data.end}`} data={data} minDailySample={archived ? ENGELS_PUBLIC_MIN_SAMPLE : 3} />
          <details className="market-section-details"><summary>Как считаем</summary>
            <p className="market-note">Это цены объявлений, не сделок и не весь рынок. Период заканчивается последней датой в выгрузке, не сегодняшним днём.</p>
            <p className="market-note">Берём одну цену на объявление в день. Для медианы нужно не меньше {archived ? 'десяти' : 'трёх'} цен; дни без медианы оставляем пустыми. N показывает, сколько цен наблюдалось в выбранный день. Состав объявлений меняется, поэтому график не показывает изменение цены одних и тех же квартир.</p>
            <p className="market-note">{archived ? 'Для выборки города берём сохранённые цены объявлений. Не оценивали доступность, даты снятия или изменения конкретных объявлений.' :
              `Для ${engels ? 'выборки города' : 'сравнения городов'} берём последнюю наблюдавшуюся цену каждого объявления в окне. ${engels ? 'Исключаем только объявления с подтверждённым снятием к концу окна.' : 'Объявления, числившиеся снятыми к концу окна, исключаем.'} Одну квартиру могут разместить на нескольких площадках.`}</p>
            <details className="market-section-details"><summary>Дневные значения и объём</summary>
              {data.cities.map(row=><details className="market-section-details" key={row.city}><summary>{CITY_NAMES[row.city]}</summary>
                <ul className="market-lifecycle-table">{row.series.map(day=><li key={day.day}>
                  <strong>{radarDayLabel(day.day)}</strong><span>{pps(day.median_ppm2)}</span><span>{formatNum(day.count)} наблюд.</span>
                </li>)}</ul>
              </details>)}
            </details>
          </details>
        </section>
        <section className="market-section" aria-labelledby="market-city-title"><h2 id="market-city-title">{engels ? archived ? 'Архив цен · Энгельс' : 'Наблюдения рынка · Энгельс' : 'Сравнение трёх городов'}</h2>
          <ul className={engels ? 'market-city-summaries market-city-single' : 'market-city-summaries'}>{data.cities.map(row=> <li key={row.city} data-active={row.city===selectedCity}>
            <h3>{CITY_NAMES[row.city]??row.city}</h3>
            {!row.available ? <p className="market-note">Выгрузка недоступна</p> : <>
              <strong>{pps(row.median_ppm2)}</strong>
              <p>{formatNum(archived ? row.unique_offers : row.latest_offer_count ?? row.unique_offers)} {archived ? 'архивных объявл.' : engels ? 'объявл. без подтверждённого снятия' : 'объявл.'} · {formatNum(row.price_observations)} наблюдений</p>
              <p className="market-note">Данные до {radarDayLabel(row.last_day) ?? 'нет даты'}</p>
            </>}
          </li>)}</ul>
          <p className="market-note">{archived ? 'Медиана архивных цен объявлений. Сколько квартир сейчас в продаже, неизвестно.' : engels ? 'Медиана по объявлениям без подтверждённого снятия к концу периода. Сколько квартир осталось в продаже, неизвестно.' : 'Медиана по предложениям, не снятым к концу периода.'}</p>
        </section>
        {city?.available && details ? <>
          {!archived && <>
          <Activity city={city}/>
          <section className="market-section" aria-labelledby="market-drops-title"><h2 id="market-drops-title">Снижения цены · {CITY_NAMES[selectedCity]}</h2>
            <dl className="market-city-summaries market-drop-summary"><div><dt>Доля объявлений со снижением</dt><dd><strong>{percentOrDash(city.decrease_pct)}</strong></dd><dd>{formatNum(city.decreased_count)} из {formatNum(city.paired_count)} сопоставимых</dd></div>
              <div><dt>Медиана снижения</dt><dd><strong>{percentOrDash(city.median_decrease_pct)}</strong></dd><dd>Только среди тех, где цена снизилась</dd></div></dl>
            <p className="market-note">Сравниваем первую и последнюю фактические цены одного объявления в выбранном периоде. В знаменателе объявления, наблюдавшиеся минимум в два разных дня, включая лоты с неизменной ценой.</p>
          </section>
          </>}
          <section className="market-section" aria-labelledby="market-distribution-title"><h2 id="market-distribution-title">Распределение цен · {CITY_NAMES[selectedCity]}</h2>
            <p className="market-note">{archived ? `Сохранённые цены из ${formatNum(details.distribution_count)} объявл. Общая цена квартиры, ₽.` :
              `Последние наблюдения по ${formatNum(details.distribution_count)} предложениям ${engels ? 'без подтверждённого снятия' : 'не снятым'} к концу периода. Общая цена квартиры, ₽.`}</p>
            {details.distribution_count>0 ? <ul className="market-distribution">{details.distribution.map(bin=><li key={bin.from}><span>{bin.to==null?`От ${formatNum(bin.from/1e6)} млн`:bin.from===0?`До ${formatNum(bin.to/1e6)} млн`:`${formatNum(bin.from/1e6)}–${formatNum(bin.to/1e6)} млн`}</span>
              <i aria-hidden="true"><i style={{width:`${100*bin.count/maximum}%`}}/></i><strong>{formatNum(bin.count)}</strong></li>)}</ul> : <p className="market-note">Нет датированных цен для распределения.</p>}
          </section>
          {!archived && (!engels || onOpenZone) && <section className="market-section" aria-labelledby="market-zones-title"><h2 id="market-zones-title">Статистика по зонам H3 · {CITY_NAMES[selectedCity]}</h2>
            <p className="market-note">Зоны сетки, не административные районы: достоверных границ районов в выгрузке нет. Показываем до 12 зон с наибольшим числом наблюдаемых предложений в текущем периоде.</p>
            {details.zones.length ? <ul className="market-zone-table" aria-label="Статистика по зонам H3">{details.zones.map(row=><li key={row.h3_index}>
              <div><strong>{row.latitude.toFixed(3)}, {row.longitude.toFixed(3)}</strong><span>{row.h3_index}</span></div><div><strong>{pps(row.median_ppm2)}</strong><span>{formatNum(row.count)} объявл. · {radarDayLabel(row.last_day)}</span></div>
              <button type="button" className="control-button" aria-label={`Открыть область ${row.h3_index} на карте`} onClick={()=>onOpenZone?.([row.latitude,row.longitude])}><MapPin size={16}/> На карте</button>
            </li>)}</ul>:<p className="market-note">Нет зон с ценами в выбранном окне.</p>}
          </section>}
        </>:<p className="market-note" role="status">Детальная статистика выбранного города недоступна.</p>}
      </>)}
    {localArchive?.[90].end === '2026-11-26' && <section className="market-section" aria-labelledby="engels-december-title">
      <h2 id="engels-december-title">Наблюдения за 2–8 декабря 2026 г.</h2>
      <p>Медиана цены предложения: <strong>{pps(december.median_ppm2)}</strong>. {formatNum(december.price_observations)} наблюдения за {december.period.observed_days} дней.</p>
      <p className="market-note">Это отдельная выборка. Выбор периода выше меняет только ноябрьский архив. По разнице медиан нельзя судить об изменении цен.</p>
    </section>}
  </section>;
}
