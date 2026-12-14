import { useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { fetchMarketAnalytics, fetchResearchEvidence } from '../api';
import type { MarketAnalyticsCity, ResearchCityEvidence } from '../types';
import { formatNum } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import { useGeoEstate } from '../context/GeoEstateContext';
import { cityForecastAvailable } from '../utils/cities.mjs';
import { CITY_NAMES } from '../utils/marketSections';
import './market-sections.css';

const methods: Record<string,string> = {
  Ridge_Baseline_Tabular:'Ridge · линейная база', RandomForest_Tabular:'Random Forest', CatBoost_Tabular:'CatBoost · табличная модель',
  LightGBM_Spatial_H3_OSM:'LightGBM · признаки места и описания', CatBoost_Quick:'CatBoost · быстрая оценка', CatBoost_Spatial_H3_OSM:'CatBoost · подробная оценка',
};
function number(value:number|null|undefined, digits = 1) { return Number.isFinite(value) ? Number(value).toLocaleString('ru-RU',{maximumFractionDigits:digits}) : '—'; }

export function AboutThesis({ selectedCity, visible }: { selectedCity: string; visible: boolean }) {
  const { meta } = useGeoEstate();
  const labels = Object.entries(meta.cityLabels);
  const freshnessCity = selectedCity === 'engels' ? 'engels' : 'moscow';
  const [results,setResults]=useState<ResearchCityEvidence[]>([]);
  const [status,setStatus]=useState<'loading'|'ready'|'error'>('loading');
  const [freshness,setFreshness]=useState<MarketAnalyticsCity[]>([]);
  const [freshStatus,setFreshStatus]=useState<'loading'|'ready'|'error'>('loading');
  const [reviewCity,setReviewCity]=useState(selectedCity);
  const [version,setVersion]=useState(0);
  const [technicalOpen,setTechnicalOpen]=useState(false);
  const evidenceVersion = useRef(-1), dateVersion = useRef<string>(null);
  const dateScope = freshnessCity + ':' + version;
  useEffect(()=>{
    if (!technicalOpen || !visible || evidenceVersion.current === version) return;
    const controller=new AbortController();
    const timeout=window.setTimeout(()=>{controller.abort();setStatus('error');},12000);
    setStatus('loading');
    void fetchResearchEvidence(controller.signal).then(data=>{if(!controller.signal.aborted){evidenceVersion.current=version;setResults(data);setStatus('ready');}})
      .catch(()=>{if(!controller.signal.aborted){setResults([]);setStatus('error');}}).finally(()=>window.clearTimeout(timeout));
    return ()=>{controller.abort();window.clearTimeout(timeout);};
  },[technicalOpen,visible,version]);
  useEffect(()=>{
    if (!technicalOpen || !visible || dateVersion.current === dateScope) return;
    const controller=new AbortController();
    const timeout=window.setTimeout(()=>{controller.abort();setFreshStatus('error');},45000);
    setFreshStatus('loading');
    void fetchMarketAnalytics(freshnessCity,30,controller.signal).then(data=>{if(!controller.signal.aborted){dateVersion.current=dateScope;setFreshness(freshnessCity === 'engels' ? data.cities.filter(row => row.city === 'engels') : data.cities);setFreshStatus('ready');}})
      .catch(()=>{if(!controller.signal.aborted){setFreshness([]);setFreshStatus('error');}}).finally(()=>window.clearTimeout(timeout));
    return ()=>{controller.abort();window.clearTimeout(timeout);};
  },[technicalOpen,visible,dateScope,freshnessCity]);
  useEffect(()=>setReviewCity(selectedCity),[selectedCity]);
  const chosen=cityForecastAvailable(reviewCity, meta.modelInfo) ? results.find(row=>row.city===reviewCity) : undefined;
  return <section className="workspace-width screen about-service" aria-labelledby="about-service-title">
    <header className="screen-heading"><h1 id="about-service-title">О сервисе</h1></header>
    <section className="market-section" aria-labelledby="service-how"><h2 id="service-how">Что означает прогноз</h2>
      <p>Это ориентир, за сколько выставляют похожие квартиры. Модель учитывает расположение и характеристики жилья. Цена продавца не участвует в расчёте: её можно сравнить с оценкой.</p>
    </section>
    <section className="market-section" aria-labelledby="service-data"><h2 id="service-data">Откуда данные</h2>
      <p>Из выгрузок Яндекс Недвижимости, Авито и Циана и уже записанных перепроверок. Данные для карты и сведения об инфраструктуре берём из OpenStreetMap.</p>
    </section>
    <section className="market-section" aria-labelledby="service-limits"><h2 id="service-limits">Чего прогноз не обещает</h2>
      <p>Диапазон не гарантирует цену сделки. Мы не проверяем, продаётся ли квартира прямо сейчас. Если объект необычный или о нём мало данных, оценка менее надёжна.</p>
    </section>
    <details className="market-section market-section-details research-section" data-testid="research-evidence"
      onToggle={event=>setTechnicalOpen(event.currentTarget.open)}>
      <summary>Для защиты диплома</summary>
      <div className="research-content">
      <div className="research-toolbar">
        <h2>Методика и результаты</h2>
        <button type="button" className="control-button" disabled={status==='loading'||freshStatus==='loading'} onClick={()=>setVersion(i=>i+1)}>
          <RefreshCw size={17} aria-hidden="true" /> Обновить данные отчёта
        </button>
      </div>
      <p>Подробная модель CatBoost обучается на логарифме цены за м². Прогноз переводится обратно в рубли и масштабируется на площадь. H3 кодирует расположение, OpenStreetMap даёт признаки доступности инфраструктуры, из описаний извлекаются признаки квартиры. TreeSHAP объясняет вклад признаков, но не устанавливает причинность.</p>
      <p>Проверка пространственная: пять фолдов по блокам H3 Res 6, тестовые блоки не участвовали в обучении своего фолда. Это не проверка на будущих объявлениях. Целевая величина — цена объявления, не сделки. Значения ниже взяты из сохранённых отчётов обучения по соответствующим городам.</p>
      <h3>Последние наблюдения в выгрузках</h3>
      <ul className={freshnessCity === 'engels' ? 'market-city-summaries market-city-single service-freshness' : 'market-city-summaries service-freshness'}>{(freshnessCity === 'engels' ? labels.filter(([id]) => id === 'engels') : labels).map(([city,label])=>{
        const row=dateVersion.current===dateScope ? freshness.find(item=>item.city===city) : undefined;
        return <li key={city}><h3>{label}</h3><span>{freshStatus==='loading'?'Читаем дату…':freshStatus==='error'?'Дату не удалось прочитать':row?.last_day?radarDayLabel(row.last_day):'Подтверждённой даты нет'}</span></li>;
      })}</ul>
      <p className="market-note">Границы на карте — ячейки H3, не официальные районы. Дата последнего наблюдения не подтверждает, что объявление доступно или что квартира продана.</p>
      <label className="market-report-filter">Город для метрик<select value={reviewCity} onChange={event=>setReviewCity(event.target.value)}>{labels.map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label>
      {status==='loading'?<p role="status" className="market-note">Загружаем отчёты обучения…</p>:
        status==='error'?<p role="alert" className="market-note">Отчёты недоступны. Проверенные значения не показаны. <button className="link-action" onClick={()=>setVersion(i=>i+1)}>Повторить</button></p>:
        !chosen?.available||!chosen.methods.length?<p role="status" className="market-note">Для этого города подтверждённых метрик нет.</p>:<>
          <dl className="service-report-details"><div><dt>Выборка исследования</dt><dd>{chosen.n_samples ? `${formatNum(chosen.n_samples)} объявл.` : 'Объём не указан'}</dd></div>
            <div><dt>Протокол</dt><dd>{/H3 Res 6/.test(chosen.validation??'')?`${chosen.validation?.match(/(\d+) splits/)?.[1]??''} фолдов по пространственным блокам H3 Res 6`:chosen.validation??'Не указан'}</dd></div>
            <div><dt>Календарный период выборки</dt><dd>{chosen.period_start&&chosen.period_end?`${radarDayLabel(chosen.period_start)} — ${radarDayLabel(chosen.period_end)}`:'В отчёте не указан'}</dd></div></dl>
          <div className="research-table" role="table" aria-label={`Метрики модели · ${CITY_NAMES[reviewCity]}`}>
            <div className="research-table-row research-head" role="row"><span role="columnheader">Модель</span><span role="columnheader">MAE, ₽</span><span role="columnheader">RMSE, ₽</span><span role="columnheader">MAPE, %</span><span role="columnheader">R²</span></div>
            {chosen.methods.map(row=><div key={row.key} className="research-table-row" role="row"><strong role="cell">{methods[row.key]??row.key}</strong>
              <span role="cell"><small>MAE, ₽</small>{row.mae==null?'—':formatNum(row.mae)}</span><span role="cell"><small>RMSE, ₽</small>{row.rmse==null?'—':formatNum(row.rmse)}</span>
              <span role="cell"><small>MAPE, %</small>{number(row.mape,2)}</span><span role="cell"><small>R²</small>{number(row.r2,4)}</span></div>)}
          </div>
          <p className="market-note">MAE — средняя абсолютная ошибка полной цены в рублях. RMSE сильнее реагирует на крупные ошибки. MAPE — средняя абсолютная процентная ошибка. R² показывает качество относительно простого прогноза по среднему. Не переносите среднюю ошибку исследования на отдельную квартиру.</p>
        </>}
      </div>
    </details>
  </section>;
}
