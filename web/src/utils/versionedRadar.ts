import type { RadarOffer, VersionedRadarForecast } from '../types';
import { formatDecimal } from './format';
const positive=(v:unknown):v is number=>typeof v==='number' && Number.isFinite(v) && v>0;
const hash=(v:unknown)=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
type MatchedForecast=Extract<VersionedRadarForecast,{state:'matched'}>;
export function verifiedForecast(item:RadarOffer):MatchedForecast|undefined{
  const v=item.versioned_forecast;
  if(!v || v.state!=='matched' || item.is_closed || item.snapshot_status!=='observed' || !positive(item.actual_price) || !positive(v.predicted_price) || !positive(v.predicted_price_per_m2) ||
    !v.confidence_interval || !Number.isFinite(v.confidence_interval.lower_bound) || !Number.isFinite(v.confidence_interval.upper_bound) || v.confidence_interval.lower_bound<0 ||
    v.confidence_interval.lower_bound>v.predicted_price || v.confidence_interval.upper_bound<v.predicted_price ||
    ![v.model_version,v.preprocessing_version,v.snapshot_version,v.calculation_id,v.feature_sha256].every(hash) || !Number.isFinite(Date.parse(v.calculated_at)) ||
    !Number.isFinite(v.undervalued_pct) || Math.abs(v.undervalued_pct-100*(v.predicted_price-item.actual_price)/v.predicted_price)>.0001) return;
  return v;
}
export function forecastDeltaLabel(value:number){
  return value>0?formatDecimal(value)+'% ниже прогноза':value<0?formatDecimal(-value)+'% выше прогноза':'Совпадает с прогнозом';
}
export function forecastFallback(item:RadarOffer){
  return item.versioned_forecast?.state==='stale'?'Пересчёт устарел':item.versioned_forecast?.state==='ineligible'?'Недостаточно проверенных данных для пересчёта':'Нет подтверждённого пересчёта';
}
