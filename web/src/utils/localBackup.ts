import { decodeFavoriteOffers, type FavoriteOffer } from './favoriteOffers';
import { decodeFavoriteEstimates, estimateFavoriteKey, type FavoriteEstimate } from './favoriteEstimates';
import { draftFrom } from './valuationDraft';
import { isEstimate } from './valuationPresentation';
import { valuationFields } from './availability';
import { CITY_IDS } from './cities.mjs';
import type { Estimate } from '../types';

const keys={offers:'geoestate-favorite-offers-v1',estimates:'geoestate-favorite-estimates-v1',history:'geoestate-estimate-history-v1',drafts:'geoestate-manual-drafts-v1',theme:'geoestate-theme',solid:'geoestate-solid-panels'} as const;
type Obj=Record<string,unknown>;
const object=(value:unknown):Obj=>value && typeof value==='object' && !Array.isArray(value)?value as Obj:{};
const arr=(value:unknown):unknown[]=>Array.isArray(value)?value:[];
const scalar=(value:unknown)=>value===null||typeof value==='boolean'||typeof value==='string'&&value.length<=5000||typeof value==='number'&&Number.isFinite(value);
const pick=(value:unknown,names:string)=>Object.fromEntries(names.split(' ').filter(k=>scalar(object(value)[k])).map(k=>[k,object(value)[k]]));
const tags=(value:unknown)=>arr(value).filter(v=>typeof v==='string'&&v.length<=80).slice(0,30);
const arrayFields=(value:unknown,names:string)=>arr(value).slice(0,200).map(x=>pick(x,names));
const provenance='model_version preprocessing_version snapshot_version calculation_id comparable_count';
function input(value:unknown){
  const row=object(value); return {...pick(row,'city rooms area_total latitude longitude is_studio description'),...valuationFields(row)};
}
function estimate(value:unknown):Estimate|undefined{
  const row=object(value), prediction=object(row.prediction), explanation=object(row.explanation);
  const predictionOut={...pick(prediction,'input_mode predicted_price predicted_price_per_m2 h3_res8 h3_res9 nlp_price_adjustment_rub status '+provenance),
    confidence_interval:pick(prediction.confidence_interval,'lower_bound upper_bound confidence_level_pct relative_margin_pct'),
    ...(prediction.spatial_metrics?{spatial_metrics:pick(prediction.spatial_metrics,'dist_center_km dist_metro_m count_metro_1000m dist_schools_m count_schools_1000m dist_parks_m count_parks_1000m dist_malls_m count_malls_1000m dist_healthcare_m count_healthcare_1000m urban_quality_index')}:{}),
    ...(prediction.nlp_extracted_tags?{nlp_extracted_tags:tags(prediction.nlp_extracted_tags)}:{})};
  const factorKeys='feature_name feature_label_ru feature_value shap_value_rub impact_direction';
  const out={...pick(row,'label price savedAt'),input:input(row.input),...(row.submittedInput?{submittedInput:input(row.submittedInput)}:{}),prediction:predictionOut,
    explanation:row.explanation?{...pick(explanation,'predicted_price base_value_rub '+provenance),
      shap_contributions:arrayFields(explanation.shap_contributions,factorKeys),top_positive_factors:arrayFields(explanation.top_positive_factors,factorKeys),top_negative_factors:arrayFields(explanation.top_negative_factors,factorKeys)}:null,
    ...(row.listingReference?{listingReference:pick(row.listingReference,'offerId source observedAt status availability checked_at last_recheck_at status_observed_at')}:{}),
    ...(row.radarEstimate?{radarEstimate:{...pick(row.radarEstimate,'city source offerId predictedPrice askingPrice forecastBasis modelVersion calculationId historicalPrice calculatedAt comparableCount'),...(object(row.radarEstimate).forecastRange?{forecastRange:pick(object(row.radarEstimate).forecastRange,'lower_bound upper_bound confidence_level_pct relative_margin_pct')}:{})}}:{})};
  return isEstimate(out)?out:undefined;
}
function cleanOffer(value:unknown){
  const row=object(value),offer=object(row.offer),review=object(row.review);
  return {...pick(row,'key savedAt'), offer:{...pick(offer,'offer_id city source address rooms area_total floor floors_total actual_price predicted_price undervalued_rub undervalued_pct anomaly_z_score h3_res8 dist_metro_m urban_quality_index latitude longitude url is_closed first_seen_at last_checked_at closed_at days_on_market price_old price_change_pct published_on publication_precision publication_label snapshot_at snapshot_status last_recheck_at price_observed_at price_drop_pct market_only availability checked_at status_observed_at forecast_basis observed_fields observed_area floor_conflict'),
    ...(offer.versioned_forecast?{versioned_forecast:{...pick(offer.versioned_forecast,'state predicted_price predicted_price_per_m2 undervalued_pct calculated_at model_version preprocessing_version snapshot_version calculation_id feature_sha256 comparable_count input_mode'),...(object(offer.versioned_forecast).confidence_interval?{confidence_interval:pick(object(offer.versioned_forecast).confidence_interval,'lower_bound upper_bound confidence_level_pct relative_margin_pct')}:{})}}:{}) ,...(offer.legacy_saved_estimate?{legacy_saved_estimate:pick(offer.legacy_saved_estimate,'predicted_price undervalued_pct')}:{}) ,...(offer.valuation_fields?{valuation_fields:valuationFields(offer.valuation_fields)}:{}),...(offer.price_history?{price_history:arrayFields(offer.price_history,'price checked_at is_closed')}:{})},
    ...(row.review?{review:{state:pick(review.state,'status at'),...(review.price?{price:pick(review.price,'amount at')}:{})}}:{})};
}
function cleanOffers(rows:unknown){return decodeFavoriteOffers(JSON.stringify(arr(rows).map(cleanOffer)));}
function cleanEstimates(rows:unknown):FavoriteEstimate[]{
  const inputRows=arr(rows).flatMap(value=>{const row=object(value),item=estimate(row.estimate);return item&&typeof row.savedAt==='number'?[{key:estimateFavoriteKey(item),savedAt:row.savedAt,estimate:item}]:[]});
  return decodeFavoriteEstimates(JSON.stringify(inputRows));
}
const read=(key:string)=>{const value=localStorage.getItem(key);return value===null?null:JSON.parse(value)};
const draftsFrom=(value:unknown)=>Object.fromEntries([...CITY_IDS].flatMap(city=>{const item=draftFrom(object(value)[city],city);return item?[[city,item]]:[]}));
const historyFrom=(value:unknown)=>arr(value).flatMap(item=>{const clean=estimate(item);return clean?[clean]:[]});
const themeFrom=(value:unknown)=>value==='dark'||value==='light'||value==='system'?value:null;
export function exportLocalBackup(){
  return {format:'GeoEstate-local-backup',version:1,createdAt:new Date().toISOString(),data:{
    offers:cleanOffers(read(keys.offers)),estimates:cleanEstimates(read(keys.estimates)),history:historyFrom(read(keys.history)),drafts:draftsFrom(read(keys.drafts)),
    theme:themeFrom(localStorage.getItem(keys.theme)),solid:localStorage.getItem(keys.solid)==='1'?'1':localStorage.getItem(keys.solid)==='0'?'0':null}};
}
function merge<T>(existing:T[],incoming:T[],identity:(item:T)=>string){
  const seen=new Set(existing.map(identity)); return [...existing,...incoming.filter(item=>{const key=identity(item);if(seen.has(key))return false;seen.add(key);return true;})];
}
export function importLocalBackup(text:string){
  if(text.length>8_000_000) throw Error('Файл слишком большой.');
  const raw=object(JSON.parse(text));
  if(raw.format!=='GeoEstate-local-backup'||raw.version!==1)throw Error('Это не резервная копия GeoEstate версии 1.');
  const data=object(raw.data);
  if(!Array.isArray(data.offers)||!Array.isArray(data.estimates)||!Array.isArray(data.history)||!data.drafts||typeof data.drafts!=='object')throw Error('Неверная структура файла.');
  const incoming={offers:cleanOffers(data.offers),estimates:cleanEstimates(data.estimates),history:historyFrom(data.history),drafts:draftsFrom(data.drafts)};
  if(incoming.offers.length!==data.offers.length||incoming.estimates.length!==data.estimates.length||incoming.history.length!==data.history.length||Object.keys(incoming.drafts).length!==Object.keys(object(data.drafts)).length)throw Error('В файле есть повреждённые или повторяющиеся записи.');
  const rawOffers=read(keys.offers), rawEstimates=read(keys.estimates), rawHistory=read(keys.history), rawDrafts=read(keys.drafts);
  if(rawOffers!==null&&!Array.isArray(rawOffers)||rawEstimates!==null&&!Array.isArray(rawEstimates)||rawHistory!==null&&!Array.isArray(rawHistory)||rawDrafts!==null&&(!rawDrafts||typeof rawDrafts!=='object'||Array.isArray(rawDrafts))) throw Error('Существующие данные повреждены. Они не изменены.');
  const old={offers:decodeFavoriteOffers(JSON.stringify(rawOffers??[])),estimates:decodeFavoriteEstimates(JSON.stringify(rawEstimates??[])),history:arr(rawHistory).filter(isEstimate),drafts:draftsFrom(rawDrafts),theme:themeFrom(localStorage.getItem(keys.theme)),solid:localStorage.getItem(keys.solid)};
  if(old.offers.length!==arr(rawOffers).length||old.estimates.length!==arr(rawEstimates).length||old.history.length!==arr(rawHistory).length||Object.keys(old.drafts).length!==Object.keys(object(rawDrafts)).length) throw Error('Существующие записи не прошли проверку. Они не изменены.');

  const offers=merge<FavoriteOffer>(old.offers,incoming.offers,row=>row.key);
  const estimates=merge<FavoriteEstimate>(old.estimates,incoming.estimates,row=>row.key);
  const history=merge(old.history,incoming.history,row=>estimateFavoriteKey(row));
  // Existing local records always win. History is capped per city by the app; do not silently discard existing records.
  const counts=new Map<string,number>(); const capped=history.filter(row=>{const city=row.input.city!;const n=counts.get(city)??0;counts.set(city,n+1);return n<10;});
  const next={offers,estimates,history:capped,drafts:{...incoming.drafts,...object(rawDrafts)}};
  if(capped.length<old.history.length || old.history.some(row=>!capped.includes(row))) throw Error('В текущей истории больше записей, чем поддерживает приложение. Они не изменены.');
  const values:Record<string,string>={[keys.offers]:JSON.stringify(next.offers),[keys.estimates]:JSON.stringify(next.estimates),[keys.history]:JSON.stringify(next.history),[keys.drafts]:JSON.stringify(next.drafts)};
  if(old.theme==null && themeFrom(data.theme)!=null) values[keys.theme]=String(data.theme);
  if(old.solid==null && (data.solid==='0'||data.solid==='1')) values[keys.solid]=data.solid;
  const previous=Object.fromEntries(Object.keys(values).map(key=>[key,localStorage.getItem(key)]));
  const written:string[]=[];
  try{for(const [key,value] of Object.entries(values)){localStorage.setItem(key,value);written.push(key)}}
  catch{for(const key of written.reverse()){try{const value=previous[key];value===null?localStorage.removeItem(key):localStorage.setItem(key,value)}catch{/* A quota/storage failure is reported below. */}}throw Error('Не удалось записать копию. Проверьте свободное место и настройки браузера.');}
  return {offers:offers.length-old.offers.length,estimates:estimates.length-old.estimates.length,history:capped.length-old.history.length,drafts:Object.keys(next.drafts).length-Object.keys(old.drafts).length,historySkipped:history.length-capped.length};
}
