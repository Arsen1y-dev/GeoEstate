import { useEffect, useRef, useState } from 'react';
import { BookOpen, ChevronDown, Database, Info, RefreshCw } from 'lucide-react';
import { fetchMarketAnalytics, fetchResearchEvidence } from '../api';
import type { MarketAnalyticsCity, ResearchCityEvidence } from '../types';
import { formatNum } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import { useGeoEstate } from '../context/GeoEstateContext';
import { cityArchiveAvailable, cityForecastAvailable, cityLiveMarketAvailable, cityMapAvailable } from '../utils/cities.mjs';
import { CITY_NAMES, marketWindowLabel } from '../utils/marketSections';
import roomArchive from '../data/engels-rooms-archive.json';
import { engelsRoomGroups } from '../utils/engelsArchive';
import './market-sections.css';

const roomLabels = { 0:'Студии', 1:'1 комната', 2:'2 комнаты', 3:'3 комнаты', '4+':'4 и более' };
const methods: Record<string,string> = {
  Ridge_Baseline_Tabular:'Ridge · линейная база', RandomForest_Tabular:'Random Forest', CatBoost_Tabular:'CatBoost · табличная модель',
  LightGBM_Spatial_H3_OSM:'LightGBM · признаки места и описания', CatBoost_Quick:'CatBoost · быстрая оценка', CatBoost_Spatial_H3_OSM:'CatBoost · подробная оценка',
};
function number(value:number|null|undefined, digits = 1) { return Number.isFinite(value) ? Number(value).toLocaleString('ru-RU',{maximumFractionDigits:digits}) : '—'; }

export function AboutThesis({ selectedCity, visible }: { selectedCity: string; visible: boolean }) {
  const { meta, actions } = useGeoEstate();
  const labels = Object.entries(meta.cityLabels);
  const engels = selectedCity === 'engels';
  const live = cityLiveMarketAvailable('engels',meta.modelInfo);
  const canArchive = !!meta.engelsArchive || cityArchiveAvailable('engels',meta.modelInfo);
  const localArchive = engels && !live ? meta.engelsArchive : undefined;
  const archiveRooms = engels ? engelsRoomGroups(roomArchive,meta.engelsArchive) : undefined;
  const roomWindow = meta.engelsArchive?.[90].cities[0];
  const freshnessCity = engels ? 'engels' : 'moscow';
  const freshnessScope = engels ? live ? 'live' : 'historical_only' : undefined;
  const [results,setResults]=useState<ResearchCityEvidence[]>([]);
  const [status,setStatus]=useState<'loading'|'ready'|'error'>('loading');
  const [freshness,setFreshness]=useState<MarketAnalyticsCity[]>([]);
  const [freshStatus,setFreshStatus]=useState<'loading'|'ready'|'error'>('loading');
  const [reviewCity,setReviewCity]=useState(selectedCity);
  const [version,setVersion]=useState(0);
  const [technicalOpen,setTechnicalOpen]=useState(false);
  const [dataOpen,setDataOpen]=useState(false);
  const evidenceVersion = useRef(-1), dateVersion = useRef<string>(null);
  const dateScope = freshnessCity + ':' + freshnessScope + ':' + version;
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
    if (!(technicalOpen || dataOpen) || !visible || dateVersion.current === dateScope || localArchive || (engels && !live && !canArchive)) return;
    const controller=new AbortController();
    const timeout=window.setTimeout(()=>{controller.abort();setFreshStatus('error');},45000);
    setFreshStatus('loading');
    void fetchMarketAnalytics(freshnessCity,30,controller.signal,freshnessScope).then(data=>{if(!controller.signal.aborted){dateVersion.current=dateScope;setFreshness(freshnessCity === 'engels' ? data.cities.filter(row => row.city === 'engels') : data.cities);setFreshStatus('ready');}})
      .catch(()=>{if(!controller.signal.aborted){setFreshness([]);setFreshStatus('error');}}).finally(()=>window.clearTimeout(timeout));
    return ()=>{controller.abort();window.clearTimeout(timeout);};
  },[technicalOpen,dataOpen,visible,dateScope,freshnessCity,freshnessScope,localArchive,engels,live,canArchive]);
  useEffect(()=>setReviewCity(selectedCity),[selectedCity]);
  const chosen=cityForecastAvailable(reviewCity, meta.modelInfo) ? results.find(row=>row.city===reviewCity) : undefined;
  return <section className="workspace-width screen about-service" aria-labelledby="about-service-title">
    <header className="screen-heading"><h1 id="about-service-title">О сервисе{engels ? ' · Энгельс' : ''}</h1></header>
    <div className="about-heading">
      <img src="/geoestate.svg" alt="" width={44} height={44}/>
      <div><h2>GeoEstate</h2><p className="market-note">Оценка квартир и карта цен объявлений</p></div>
    </div>
    {engels && <section className="about-settings-group about-city-note" aria-labelledby="about-engels-title">
      <h2 id="about-engels-title">Данные Энгельса</h2>
      <p>{cityForecastAvailable('engels',meta.modelInfo) ? 'Для Энгельса доступна отдельная модель оценки.' :
        'Для Энгельса пока нет проверенной модели оценки. Прогнозы других городов не используем.'}</p>
      <p>{live ? cityMapAvailable('engels',meta.modelInfo) ? 'На карте рынка используем только объявления с подтверждёнными координатами.' :
        'Цены собраны из наблюдений. На карте улицы и дома, без точек объявлений.' : canArchive
          ? 'В архиве сохранены цены объявлений. Их актуальность не проверялась.' : 'Подтверждённая выборка пока недоступна.'}</p>
      {(live || canArchive) && <button type="button" className="link-action"
        onClick={() => actions.setActiveTab('analytics')}>{live ? 'Открыть аналитику' : 'Открыть архив цен'}</button>}
      {archiveRooms && roomWindow?.first_day && roomWindow.last_day && <details className="about-settings-details">
        <summary>Архив по комнатам <ChevronDown size={17} aria-hidden="true"/></summary>
        <p className="market-note">{marketWindowLabel(roomWindow.first_day,roomWindow.last_day)} · сохранённые цены</p>
        <table className="engels-rooms" aria-label="Архив цен Энгельса по комнатам">
          <thead><tr><th scope="col">Квартира</th><th scope="col">Объявлений</th><th scope="col">Медиана, ₽/м²</th></tr></thead>
          <tbody>{archiveRooms.map(group => <tr key={group.rooms}><th scope="row">{roomLabels[group.rooms]}</th>
            <td>{formatNum(group.count)}</td><td>{formatNum(group.median_ppm2)}</td></tr>)}</tbody>
        </table>
      </details>}
    </section>}
    {window.location.hostname === '95.170.96.134' && <section className="about-settings-group" aria-labelledby="about-operator-heading">
      <h2 id="about-operator-heading">Панель оператора</h2>
      <div className="about-settings-row"><p>Закрытый вход для администратора. Для оценки квартир регистрация не нужна.</p>
        <a className="control-button" href="https://95.170.96.134/admin/" target="_blank" rel="noopener noreferrer" style={{display:'inline-flex',alignItems:'center',minHeight:44}}>Войти в панель оператора</a>
      </div>
    </section>}
    <section className="about-settings-group" aria-labelledby="about-purpose-heading">
      <h2 id="about-purpose-heading"><Info size={19} aria-hidden="true"/> О GeoEstate</h2>
    <div className="about-settings-row"><h3>Что означает прогноз</h3>
      <p>Это ориентир, за сколько выставляют похожие квартиры. Модель учитывает расположение и характеристики жилья. Цена продавца не участвует в расчёте: её можно сравнить с оценкой.</p>
    </div>
    <div className="about-settings-row"><h3>Чего прогноз не обещает</h3>
      <p>Диапазон не гарантирует цену сделки. Мы не проверяем, продаётся ли квартира прямо сейчас. Если объект необычный или о нём мало данных, оценка менее надёжна.</p>
    </div>
    </section>
    <section className="about-settings-group" aria-labelledby="about-data-heading">
      <h2 id="about-data-heading"><Database size={19} aria-hidden="true"/> Источники и актуальность</h2>
      <div className="about-settings-row"><h3>Откуда данные</h3>
        <p>Из выгрузок Яндекс Недвижимости, Авито и Циана и уже записанных перепроверок. Данные для карты и сведения об инфраструктуре берём из OpenStreetMap.</p>
      </div>
      <details className="about-settings-details" onToggle={event=>setDataOpen(event.currentTarget.open)}>
        <summary>Последние наблюдения <ChevronDown size={17} aria-hidden="true"/></summary>
        <ul className="about-freshness">{(engels ? labels.filter(([id])=>id==='engels') : labels).map(([id,label])=>{
          const archiveRow = id === 'engels' && (!engels || !live) ? meta.engelsArchive?.[30].cities[0] : undefined;
          const row = archiveRow ?? (dateVersion.current===dateScope ? freshness.find(item=>item.city===id) : undefined);
          const date = row?.last_day && radarDayLabel(row.last_day);
          return <li key={id}><strong>{label}</strong><span>{date
            ? `${archiveRow || (engels && !live) ? 'Архив: ' : ''}${date}`
            : id === 'engels' && !engels ? 'Дату можно проверить в аналитике города'
            : engels && !live && !canArchive ? 'Подтверждённой даты нет'
            : freshStatus==='loading' ? 'Читаем дату…' : freshStatus==='error' ? 'Дату не удалось прочитать' : 'Подтверждённой даты нет'}</span></li>;
        })}</ul>
        <p className="market-note">Дата наблюдения не подтверждает, что объявление доступно или что квартира продана. Сетка H3 и административные районы — разные слои карты.</p>
        {freshStatus==='error' && !localArchive && <button type="button" className="link-action" onClick={()=>setVersion(i=>i+1)}>Повторить загрузку дат</button>}
      </details>
    </section>
    <details className="about-settings-group about-settings-details research-section" data-testid="research-evidence"
      onToggle={event=>setTechnicalOpen(event.currentTarget.open)}>
      <summary><BookOpen size={19} aria-hidden="true"/>Для защиты диплома<ChevronDown size={17} aria-hidden="true"/></summary>
      <div className="research-content">
      <div className="research-toolbar">
        <h2>Методика и результаты</h2>
        <button type="button" className="control-button" disabled={status==='loading'} onClick={()=>setVersion(i=>i+1)}>
          <RefreshCw size={17} aria-hidden="true" /> Обновить данные отчёта
        </button>
      </div>
      <p>Подробная модель CatBoost обучается на логарифме цены за м². Прогноз переводится обратно в рубли и масштабируется на площадь. H3 кодирует расположение, OpenStreetMap даёт признаки доступности инфраструктуры, из описаний извлекаются признаки квартиры. TreeSHAP объясняет вклад признаков, но не устанавливает причинность.</p>
      <p>Проверка пространственная: пять фолдов по блокам H3 Res 6, тестовые блоки не участвовали в обучении своего фолда. Это не проверка на будущих объявлениях. Целевая величина — цена объявления, не сделки. Значения ниже взяты из сохранённых отчётов обучения по соответствующим городам.</p>
      <h3>Сведения о моделях</h3>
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
