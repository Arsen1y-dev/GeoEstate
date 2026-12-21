import { useEffect, useState } from 'react';
import { fetchEngelsCapabilities } from '../api';
import { useGeoEstate } from '../context/GeoEstateContext';
import type { CityModelSummary, MarketAnalyticsResult } from '../types';
import { CITY_NAMES, cityArchiveAvailable, cityLiveMarketAvailable } from '../utils/cities.mjs';
import { ENGELS_PUBLIC_MIN_SAMPLE, type MarketPeriod } from '../utils/engelsArchive';
import { marketWindowLabel } from '../utils/marketSections';
import { MarketTrend } from './MarketTrend';
import { useAnalyticsWindow } from './useAnalyticsWindow';

const cityIds = Object.keys(CITY_NAMES);

function ComparisonPlot({ data, cities, title, minDailySample }: {
  data: MarketAnalyticsResult; cities: string[]; title: string; minDailySample?: number;
}) {
  const rows = data.cities.filter(row => cities.includes(row.city));
  const missing = cities.filter(city => !rows.some(row => row.city === city && row.available));
  return <section className="market-comparison-plot" aria-label={title} data-testid="market-comparison-plot">
    <h3>{title}</h3>
    {data.start && data.end && <p className="market-note">{marketWindowLabel(data.start,data.end)}</p>}
    {missing.length > 0 && <p className="market-note">Нет выгрузки: {missing.map(city => CITY_NAMES[city]).join(', ')}.</p>}
    {rows.some(row => row.available) && <MarketTrend key={`${data.start}:${data.end}:${data.observation_scope}`}
      data={{...data,cities:rows}} minDailySample={minDailySample}/>}
  </section>;
}

export function MarketComparison({ selectedCity, period, visible, main }: {
  selectedCity: string; period: MarketPeriod; visible: boolean; main?: MarketAnalyticsResult;
}) {
  const { meta } = useGeoEstate();
  const [open, setOpen] = useState(false);
  const [additional, setAdditional] = useState<string[]>([]);
  const [scoped, setScoped] = useState<CityModelSummary | null>();
  const [metadataAttempt, setMetadataAttempt] = useState(0);
  const needsEngels = open && visible && selectedCity !== 'engels' && additional.includes('engels');
  const needsGeneral = open && visible && selectedCity === 'engels' && additional.some(city => city !== 'engels');
  const knownEngels = metadataAttempt > 0 || scoped !== undefined ? scoped : meta.modelInfo?.cities?.engels;
  // Comparison uses the explicitly labelled archive if a verified local copy
  // exists. Without one, ask for scoped capability only when selected.
  const staticArchive = needsEngels ? meta.engelsArchive?.[period] : undefined;
  useEffect(() => {
    if (!needsEngels || staticArchive || knownEngels !== undefined) return;
    let active = true;
    void fetchEngelsCapabilities().then(info => { if (active) setScoped(info); })
      .catch(() => { if (active) setScoped(null); });
    return () => { active = false; };
  },[needsEngels, staticArchive, knownEngels, metadataAttempt]);
  const capabilities = knownEngels ? {cities:{engels:knownEngels}} : null;
  const live = cityLiveMarketAvailable('engels', capabilities);
  const serverArchive = cityArchiveAvailable('engels', capabilities);
  const remoteEngels = useAnalyticsWindow({
    city:'engels', period, enabled:needsEngels && !staticArchive && (live || serverArchive), scope:live ? 'live' : 'historical_only',
  });
  const remoteGeneral = useAnalyticsWindow({city:'moscow',period,enabled:needsGeneral});
  const chosen = [selectedCity,...additional.filter(city => city !== selectedCity)];
  const generalCities = chosen.filter(city => city !== 'engels');
  const general = selectedCity === 'engels' ? remoteGeneral.data : main;
  const engels = selectedCity === 'engels' ? main : staticArchive ?? remoteEngels.data;
  const showResults = open && chosen.length > 1;
  return <details className="market-section market-compare" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Сравнить города</summary>
    {open && <div className="market-compare-content">
      <fieldset className="market-compare-picker">
        <legend>Добавьте город к сравнению</legend>
        {cityIds.map(city => <label key={city}>
          <input type="checkbox" checked={chosen.includes(city)} disabled={city === selectedCity}
            onChange={event => setAdditional(rows => event.target.checked ? [...rows,city] : rows.filter(row => row !== city))}/>
          <span>{CITY_NAMES[city]}</span>
        </label>)}
      </fieldset>
      {showResults && <div className="market-comparison-results" data-testid="market-comparison-results">
        {general && generalCities.length > 0 && <ComparisonPlot data={general} cities={generalCities}
          title={generalCities.length === 1 ? CITY_NAMES[generalCities[0]] : 'Города за один период'}/>}
        {needsGeneral && !general && (remoteGeneral.failed
          ? <p role="alert" className="market-note">Не удалось загрузить другие города. <button type="button" className="link-action" onClick={remoteGeneral.retry}>Повторить</button></p>
          : <p role="status" className="market-note">Загружаем данные других городов…</p>)}
        {chosen.includes('engels') && <>
          <p className="market-note">У Энгельса отдельное окно наблюдений. Не сравниваем цены из разных дат как один период.</p>
          {engels
            ? <ComparisonPlot data={engels} cities={['engels']}
                title={engels.observation_scope === 'historical_only' ? 'Энгельс · архив цен' : 'Энгельс · наблюдения рынка'}
                minDailySample={engels === meta.engelsArchive?.[period] ? ENGELS_PUBLIC_MIN_SAMPLE : 3}/>
            : remoteEngels.failed
              ? <p className="market-note" role="alert">Не удалось загрузить Энгельс. <button type="button" className="link-action" onClick={remoteEngels.retry}>Повторить</button></p>
              : knownEngels === undefined || live || serverArchive
                ? <p className="market-note" role="status">Загружаем Энгельс…</p>
                : <p className="market-note" role="status">Сопоставимых наблюдений Энгельса пока нет. <button type="button" className="link-action"
                    onClick={() => {setScoped(undefined);setMetadataAttempt(n => n+1);}}>Проверить ещё раз</button></p>}
        </>}
      </div>}
    </div>}
  </details>;
}
