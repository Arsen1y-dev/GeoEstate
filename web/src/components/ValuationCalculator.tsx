import { availabilityLabel, valuationFields } from '../utils/availability';
import React, { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, ChevronDown, FileText, Heart, History, Link2, RotateCcw, Search, SlidersHorizontal, Wand2, X } from 'lucide-react';
import { ApartmentInput, ListingReference, RadarEstimate, ValuationPrefill } from '../types';
import { predictPrice, explainPrice, fetchBuilding, fetchListingSnapshot } from '../api';
import { AddressSearch, type Place } from './AddressSearch';
import { ValuationResult, type Estimate } from './ValuationResult';
import { formatRub } from '../utils/format';
import { addEstimate, estimateWithSellerPrice, observationDate, presentationPrice, readEstimateHistory, sellerPriceForComparison, valuationLocationName, writeEstimateHistory } from '../utils/valuationPresentation';
import { estimateFavoriteKey, setEstimateFavorite, useFavoriteEstimates } from '../utils/favoriteEstimates';
import { readValuationDraft, writeValuationDraft } from '../utils/valuationDraft';
import { matchedRadarEstimate } from '../utils/listingReview';
import { parseRadarBudget, readValuationIntent, writeValuationIntent } from '../utils/valuationIntent';
import { externalOfferUrl, mapCoordinates } from '../utils/radar';
import { addressMatchesMarket, cityForecastAvailable, cityMapAvailable, cityLiveMarketAvailable, ENGELS_CENTER } from '../utils/cities.mjs';
import { cityId, offerIdentity } from '../utils/dashboardRoute';
import { sameListingAddress } from '../utils/addressSearch';
import { useGeoEstate } from '../context/GeoEstateContext';
const PointPicker = lazy(() => import('./ValuationPointPicker').then(module => ({ default: module.ValuationPointPicker })));
import './valuation.css';

interface DistrictPreset {
  name: string;
  lat: number;
  lon: number;
}

const CITY_PRESETS: Record<string, DistrictPreset[]> = {
  moscow: [
    { name: 'Хамовники (ЦАО)', lat: 55.7314, lon: 37.5815 },
    { name: 'Тверской (ЦАО)', lat: 55.7642, lon: 37.6056 },
    { name: 'Раменки (ЗАО)', lat: 55.7011, lon: 37.5023 },
    { name: 'Сокольники (ВАО)', lat: 55.7905, lon: 37.6798 },
    { name: 'Митино (СЗАО)', lat: 55.8458, lon: 37.3621 },
    { name: 'Южное Бутово (ЮЗАО)', lat: 55.5412, lon: 37.5348 },
  ],
  spb: [
    { name: 'Петроградский о-в', lat: 59.9664, lon: 30.3115 },
    { name: 'Центральный (Невский)', lat: 59.9343, lon: 30.3351 },
    { name: 'Василеостровский', lat: 59.9412, lon: 30.2581 },
    { name: 'Московский пр-т', lat: 59.8694, lon: 30.3214 },
    { name: 'Приморский р-н', lat: 60.0085, lon: 30.2367 },
    { name: 'Мурино / Кудрово', lat: 60.0512, lon: 30.4425 },
  ],
  saratov: [
    { name: 'Набережная Космонавтов', lat: 51.5245, lon: 46.0489 },
    { name: 'Волжский район, Волжская улица', lat: 51.528614, lon: 46.041588 },
    { name: 'Заводской район, Ново-Астраханское шоссе', lat: 51.512352, lon: 45.96788 },
    { name: 'Ленинский район, Гвардейская улица', lat: 51.587444, lon: 45.93522 },
    { name: 'Фрунзенский район, проспект Столыпина', lat: 51.5336, lon: 46.0343 },
    { name: 'Октябрьский район, Горпарк', lat: 51.5218, lon: 46.0041 },
    { name: 'Кировский район, СХИ', lat: 51.5582, lon: 46.0265 },
    { name: 'Гагаринский район, посёлок Тепличный', lat: 51.47767, lon: 45.880887 },
    { name: 'Солнечный-2', lat: 51.6012, lon: 45.9845 },
  ],
  engels: [],
};

const CITY_SUGGESTIONS = Object.fromEntries(
  Object.entries(CITY_PRESETS).map(([city, presets]) => [
    city,
    presets.map(({ name, lat, lon }): Place => [name, lat, lon, 'area']),
  ]),
);

const LOCATION_ERROR = 'Выберите адрес, район или станцию из подсказок.';
const CALCULATION_ERROR = 'Не удалось получить оценку. Проверьте подключение и повторите расчёт.';
const numericFields = [
  ['floor', 'Этаж', 'calc-floor', 1, 100],
  ['floors_total', 'Этажей в доме', 'calc-floors-total', 1, 100],
  ['building_year', 'Год постройки', 'calc-year', 1850, 2030],
] as const;
type ErrorField = 'calc-location' | 'calc-room-choice' | 'calc-area' | 'calc-seller-price' | (typeof numericFields)[number][2];

const LOCATION_RESET = 'Местоположение изменилось. Параметры прежней квартиры и цена продавца сброшены.';
const NLP_TAG_OPTIONS: Array<{ id: string; label: string; isDiscount?: boolean }> = [
  { id: 'nlp_view_panoramic', label: 'Панорамные окна в пол' },
  { id: 'nlp_view_water_or_kremlin', label: 'Вид на набережную / воду' },
  { id: 'nlp_view_park', label: 'Вид на парк' },
  { id: 'nlp_has_master_bedroom', label: 'Мастер-спальня' },
  { id: 'nlp_has_terrace_penthouse', label: 'Терраса / Пентхаус' },
  { id: 'nlp_is_club_house', label: 'Клубный дом' },
  { id: 'nlp_has_dressing_room', label: 'Гардеробная комната' },
  { id: 'nlp_renov_designer_luxury', label: 'Авторский дизайн-проект' },
  { id: 'nlp_security_concierge', label: 'Охрана 24/7 и консьерж' },
  { id: 'nlp_deal_single_owner', label: '1 собственник / полная ДКП' },
  { id: 'nlp_renov_white_box', label: 'White Box (предчистовая)', isDiscount: true },
  { id: 'nlp_renov_needs_work', label: 'Под ремонт / бетон', isDiscount: true },
];

interface ValuationCalculatorProps {
  selectedCity: string;
  prefillData?: ValuationPrefill | null;
  onClearPrefill?: () => void;
  onOpenMap: (point?: [number, number]) => void;
  onReturnToOffer?: () => void;
  offerRestoreStatus?: 'loading' | 'unavailable';
}

type CityValuation = {
  input: ApartmentInput;
  label: string;
  query: string;
  hasPoint: boolean;
  manual: boolean;
  price?: number;
  reference?: ListingReference;
  result: Estimate | null;
  radarEstimate?: RadarEstimate;
};

function optionalSizesValid(input: ApartmentInput) {
  return ([['area_living',5,400],['area_kitchen',2,150],['ceiling_height',2.2,6]] as const).every(([key,min,max]) => input[key]==null || (Number.isFinite(input[key]) && input[key]!>=min && input[key]!<=max));
}
function emptyDraft(city: string): ApartmentInput {
  const { lat, lon } = CITY_PRESETS[city][0] ?? { lat: ENGELS_CENTER[0], lon: ENGELS_CENTER[1] };
  return {
    city, latitude: lat, longitude: lon, rooms: 2, area_total: 0,
    renovation: 'other', building_type: 'other', bathroom_type: 'other', windows: 'both',
    has_furniture: false, has_appliances: false, has_passenger_elevator: false,
    has_freight_elevator: false, parking_underground: false, deal_direct: false,
    description: '', nlp_tags: [],
  };
}

function sameLocationPoint(input: ApartmentInput, city: string, latitude: number, longitude: number) {
  return input.city === city && Math.abs(input.latitude - latitude) < 1e-8 && Math.abs(input.longitude - longitude) < 1e-8;
}

export const ValuationCalculator: React.FC<ValuationCalculatorProps> = ({
  selectedCity, prefillData, onClearPrefill, onOpenMap, onReturnToOffer, offerRestoreStatus,
}) => {
  const { actions, meta } = useGeoEstate();
  const liveMarketAvailable = cityLiveMarketAvailable(selectedCity, meta.modelInfo);
  const marketMapAvailable = cityMapAvailable(selectedCity, meta.modelInfo);
  const forecastAvailable = cityForecastAvailable(selectedCity, meta.modelInfo);
  const observationsOnly = selectedCity === 'engels' && !forecastAvailable && !marketMapAvailable;
  const [intent, setIntent] = useState(readValuationIntent);
  const [budgetText, setBudgetText] = useState('');
  const [budgetError, setBudgetError] = useState(false);
  const budget = parseRadarBudget(budgetText);
  const [initialDraft] = useState(() => readValuationDraft(selectedCity));
  const [formData, updateForm] = useState(() => ({ ...emptyDraft(selectedCity), ...initialDraft?.input }));
  const [locationLabel, setLocationLabel] = useState(initialDraft?.label ?? '');
  const [locationQuery, setLocationQuery] = useState(initialDraft?.query ?? '');
  const locationDraft = locationQuery !== locationLabel;
  const [hasConfirmedPoint, setHasConfirmedPoint] = useState(initialDraft?.hasPoint ?? false);
  const [manualDraft, setManualDraft] = useState(true);
  const [locationRevision, setLocationRevision] = useState(0);
  const [listingPrice, setListingPrice] = useState<number | undefined>(initialDraft?.price);
  const [radarEstimate, setRadarEstimate] = useState<RadarEstimate>();
  const [result, setResult] = useState<Estimate | null>(null);
  const [history, setHistory] = useState(readEstimateHistory);
  const cityValuations = useRef(new Map<string, CityValuation>());
  const favorites = useFavoriteEstimates();
  const sameCity = formData.city === selectedCity;
  const comparisonPrice = sameCity ? sellerPriceForComparison(listingPrice) : undefined;
  const locationInMarket = addressMatchesMarket(selectedCity, locationLabel);
  const favoriteEstimate = forecastAvailable && locationInMarket && sameCity && result && !locationDraft && (listingPrice == null || comparisonPrice != null)
    ? estimateWithSellerPrice(result, comparisonPrice) : null;
  const favorite = favoriteEstimate && favorites.find(entry => entry.key === estimateFavoriteKey(favoriteEstimate));
  const updateFavorite = !!favorite && favorite.estimate.price !== favoriteEstimate?.price;
  const [listingReference, setListingReference] = useState<ListingReference>();
  const [importUrl, setImportUrl] = useState('');
  const [importState, setImportState] = useState<{ phase: 'idle' | 'loading' | 'error' | 'success'; message?: string; note?: string }>({ phase: 'idle' });
  const importReady = useRef<{ reference: ListingReference; message: string; note: string } | undefined>(undefined);
  const [pointPicker, setPointPicker] = useState<{ initialPoint?: [number, number] }>();
  const [houseHint, setHouseHint] = useState('');
  const [locationNotice, setLocationNotice] = useState('');
  const buildingRequest = useRef<AbortController | null>(null);
  const listingRequest = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(false);
  const [waitingForFactors, setWaitingForFactors] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorField, setErrorField] = useState<ErrorField>();
  const requestId = useRef(0);
  const calculationRequest = useRef<AbortController | null>(null);
  const priorRadar = useRef<RadarEstimate | undefined>(undefined);
  const dialog = useRef<HTMLDialogElement>(null);
  const details = useRef<HTMLDetailsElement>(null);
  const results = useRef<HTMLElement>(null);

  // Wait for React to commit the result before scrolling: on a short page an early scroll stops at the old end of the form.
  const [revealRequest, setRevealRequest] = useState(0);
  useEffect(() => {
    if (!revealRequest || !window.matchMedia('(max-width: 899px)').matches) return;
    const frame = requestAnimationFrame(() => {
      if (revealRequest !== requestId.current || !results.current?.getClientRects().length) return;
      results.current.focus({ preventScroll: true });
      results.current.scrollIntoView({ block: 'start' });
    });
    return () => cancelAnimationFrame(frame);
  }, [revealRequest]);

  function invalidate() {
    requestId.current++;
    calculationRequest.current?.abort();
    setResult(null);
    setRadarEstimate(undefined);
    setLoading(false);
    setWaitingForFactors(false);
    setError(null);
  }

  function setFormData(next: ApartmentInput) {
    invalidate();
    updateForm(next);
  }

  function restore(input: ApartmentInput, label: string, price?: number, reference?: ListingReference,
    options?: { moved?: boolean; keepImport?: boolean; hasPoint?: boolean; keepAddressFocus?: boolean; manual?: boolean; query?: string }) {
    buildingRequest.current?.abort();
    buildingRequest.current = null;
    if (!options?.keepImport) {
      listingRequest.current?.abort();
      listingRequest.current = null;
      importReady.current = undefined;
      setImportUrl('');
      setImportState({ phase: 'idle' });
    }
    setHouseHint('');
    setLocationNotice(options?.moved ? LOCATION_RESET : '');
    setListingReference(reference);
    priorRadar.current = undefined;
    setFormData(input);
    setLocationLabel(label);
    setLocationQuery(options?.query ?? label);
    setManualDraft(options?.manual ?? !reference);
    setHasConfirmedPoint(options?.hasPoint ?? !!label);
    if (!options?.keepAddressFocus) setLocationRevision(value => value + 1);
    setListingPrice(price);
    if (details.current) details.current.open = false;
  }

  async function calculate(input: ApartmentInput, label: string, price?: number, reference = listingReference, prior = radarEstimate ?? result?.radarEstimate ?? priorRadar.current) {
    calculationRequest.current?.abort();
    const controller = new AbortController(); calculationRequest.current = controller;
    const id = ++requestId.current;
    setLoading(true);
    setWaitingForFactors(false);
    setError(null);
    setErrorField(undefined);
    try {
      const { city, latitude, longitude, rooms, area_total, nlp_tags, ...details } = input;
      const defaults = emptyDraft(selectedCity);
      const hasDetails = nlp_tags?.length || (Object.keys(details) as Array<keyof typeof details>).some(key =>
        key !== 'is_studio' && details[key] != null && details[key] !== defaults[key]
      );
      const payload = hasDetails
        ? { ...input, is_studio: rooms === 0 }
        : { city, latitude, longitude, rooms, area_total, is_studio: rooms === 0 };
      const pendingExplanation = explainPrice(payload, controller.signal).catch(() => null);
      const prediction = await predictPrice(payload, controller.signal);
      if (id !== requestId.current) return;
      const item: Estimate = {
        input, submittedInput: payload, label, price, prediction, explanation: null, savedAt: Date.now(), listingReference: reference,
        radarEstimate: matchedRadarEstimate(prior, reference, input.city ?? selectedCity),
      };
      setRadarEstimate(undefined);
      setResult(item);
      setHistory(prev => addEstimate(prev, item));
      setWaitingForFactors(true);
      void pendingExplanation.then(explanation => {
        if (id !== requestId.current) return;
        setWaitingForFactors(false);
        if (!explanation || explanation.predicted_price !== prediction.predicted_price || explanation.calculation_id !== prediction.calculation_id) return;
        const complete = { ...item, explanation };
        setResult(current => current === item ? complete : current);
        setHistory(previous => previous.map(entry => entry === item ? complete : entry));
      });
      setRevealRequest(requestId.current);
    } catch {
      if (id === requestId.current) setError(CALCULATION_ERROR);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }

  function resetForm() {
    writeValuationDraft(selectedCity);
    restore(emptyDraft(selectedCity), '');
  }

  function restoreManualDraft() {
    const saved = readValuationDraft(selectedCity);
    restore({ ...emptyDraft(selectedCity), ...saved?.input }, saved?.label ?? '', saved?.price, undefined,
      { query: saved?.query, hasPoint: saved?.hasPoint });
  }

  useEffect(() => {
    if (sameCity) return;
    const outgoing = cityId(formData.city);
    if (outgoing) {
      // Only carry the last visible calculation/snapshot for each city.
      // Manual drafts are stored separately and an imported offer never overwrites one.
      if (result || radarEstimate) cityValuations.current.set(outgoing, {
        input: formData, label: locationLabel, query: locationQuery, price: listingPrice, hasPoint: hasConfirmedPoint,
        manual: manualDraft, reference: listingReference, result, radarEstimate,
      });
      else cityValuations.current.delete(outgoing);
    }
    if (prefillData) return;
    const saved = cityValuations.current.get(selectedCity);
    if (saved) {
      restore(saved.input, saved.label, saved.price, saved.reference, { manual: saved.manual, query: saved.query, hasPoint: saved.hasPoint });
      setResult(saved.result);
      setRadarEstimate(saved.radarEstimate);
    } else restoreManualDraft();
  }, [selectedCity, prefillData]);

  useEffect(() => {
    const city = formData.city;
    if (!manualDraft || !city || city !== selectedCity) return;
    const defaults = emptyDraft(city);
    const changed = Object.entries(formData).some(([key, value]) => key !== 'nlp_tags' && value !== defaults[key as keyof ApartmentInput])
      || !!formData.nlp_tags?.length || !!locationQuery || !!locationLabel || listingPrice != null;
    writeValuationDraft(city, changed ? { input: formData, label: locationLabel, query: locationQuery,
      hasPoint: hasConfirmedPoint, price: listingPrice } : undefined);
  }, [selectedCity, manualDraft, formData, locationLabel, locationQuery, listingPrice, hasConfirmedPoint]);

  useEffect(() => () => {
    requestId.current++;
    calculationRequest.current?.abort();
    buildingRequest.current?.abort();
    listingRequest.current?.abort();
  }, []);

  useEffect(() => { writeEstimateHistory(history); }, [history]);

  useEffect(() => () => { listingRequest.current?.abort(); }, [selectedCity]);

  useEffect(() => {
    if (!prefillData) return;
    const { locationLabel: label, listingPrice: price, radarEstimate: snapshot, listingReference: reference, restoredEstimate: saved, listingImport, ...apartment } = prefillData;
    if (saved) {
      restore(saved.input, saved.label, saved.price, saved.listingReference, { manual: false });
      setResult(saved);
      setRevealRequest(requestId.current);
      onClearPrefill?.();
      return;
    }
    const fromListing = reference != null || price != null || snapshot != null;
    const hasLocation = apartment.latitude != null && apartment.longitude != null;
    const nextCity = apartment.city ?? selectedCity;
    const destinationDraft = formData.city !== nextCity ? readValuationDraft(nextCity) : undefined;
    if (!fromListing && locationLabel && hasConfirmedPoint && hasLocation &&
        sameLocationPoint(formData, nextCity, apartment.latitude!, apartment.longitude!)) {
      if (locationDraft) {
        setLocationQuery(locationLabel);
        setError(message => message === LOCATION_ERROR ? null : message);
        setLocationRevision(value => value + 1);
      }
      onClearPrefill?.();
      return;
    }
    const sameCity = formData.city === nextCity;
    const moved = !fromListing && !!(sameCity ? locationLabel || listingReference : destinationDraft?.label);
    const cityDraft = sameCity ? formData : { ...emptyDraft(nextCity), ...destinationDraft?.input };
    const base = moved || fromListing ? emptyDraft(nextCity) : cityDraft;
    const input = { ...base, ...apartment };
    const pointLabel = 'Точка на карте · ' + input.latitude.toFixed(4) + ', ' + input.longitude.toFixed(4);
    restore(input, hasLocation ? label || pointLabel : label || '', fromListing ? price : moved ? undefined : sameCity ? listingPrice : destinationDraft?.price, reference, { moved, keepImport: listingImport, hasPoint: hasLocation, manual: !fromListing });
    setRadarEstimate(snapshot);
    priorRadar.current = snapshot;
    if (listingImport && importReady.current?.reference === reference) {
      const completed = importReady.current;
      importReady.current = undefined;
      if (completed) setImportState({ phase: 'success', message: completed.message, note: completed.note });
    }
    if (snapshot && onReturnToOffer) setRevealRequest(requestId.current);
    onClearPrefill?.();
    if (snapshot && reference && hasLocation && nextCity===selectedCity && forecastAvailable &&
        input.area_total>=10 && input.area_total<=500 && Number.isInteger(input.rooms) && input.rooms>=0 && input.rooms<=10 &&
        !(input.floor && input.floors_total && input.floor>input.floors_total)) {
      const generation=requestId.current;
      queueMicrotask(()=>{if(requestId.current===generation) void calculate(input,label||pointLabel,price,reference,snapshot);});
    }
  }, [prefillData]);

  function handleCalculate(event: React.FormEvent) {
    event.preventDefault();
    if (!sameCity || !forecastAvailable) return;
    let issue: [ErrorField, string] | undefined;
    if (!locationInMarket) issue = ['calc-location', 'Адрес не относится к выбранному городу.'];
    else if (locationDraft || !locationLabel || !hasConfirmedPoint) issue = ['calc-location', LOCATION_ERROR];
    else if (!Number.isFinite(formData.area_total) || formData.area_total < 10 || formData.area_total > 500) issue = ['calc-area', 'Укажите площадь от 10 до 500 м².'];
    else if (!Number.isInteger(formData.rooms) || formData.rooms < 0 || formData.rooms > 10) issue = ['calc-room-choice', 'Укажите количество комнат.'];
    else if (listingPrice != null && comparisonPrice == null) issue = ['calc-seller-price', 'Укажите цену целым числом от 1 ₽ до 100 млрд ₽ или оставьте поле пустым.'];
    else if ((formData.area_living ?? 0)+(formData.area_kitchen ?? 0)>formData.area_total+.1 || !optionalSizesValid(formData)) {
      if(details.current) details.current.open=true;
      issue=['calc-area','Проверьте жилую площадь, кухню и высоту потолков; сумма площадей не должна превышать общую.'];
    } else {
      for (const [key, title, id, min, max] of numericFields) {
        const value = formData[key];
        if (value != null && (!Number.isInteger(value) || value < min || value > max)) {
          issue = [id, `${title}: укажите целое число от ${min} до ${max}.`];
          break;
        }
      }
      if (!issue && formData.floor && formData.floors_total && formData.floor > formData.floors_total) {
        issue = ['calc-floor', 'Этаж квартиры не может быть выше этажности дома.'];
      }
    }
    if (issue) {
      const [id, message] = issue;
      setErrorField(id);
      setError(message);
      if (numericFields.some(field => field[2] === id) && details.current) details.current.open = true;
      document.getElementById(id)?.focus();
      return;
    }
    if (!loading) {
      if (buildingRequest.current && !buildingRequest.current.signal.aborted) {
        buildingRequest.current.abort();
        setHouseHint(message => message === 'Проверяем сведения о доме…' ? '' : message);
      }
      void calculate(formData, locationLabel, comparisonPrice);
    }
  }

  function selectLocation([label, latitude, longitude, kind]: Place) {
    if (!addressMatchesMarket(selectedCity, label) || selectedCity === 'engels' && !marketMapAvailable) return;
    const same = hasConfirmedPoint && locationLabel === label && sameLocationPoint(formData, selectedCity, latitude, longitude);
    if (same) {
      setLocationQuery(locationLabel);
      return;
    }
    const confirmingListing = !!listingReference && kind === 'address' && sameListingAddress(locationLabel, label);
    if (confirmingListing) {
      // An exact address can supply missing coordinates without replacing
      // the listing; keep the original coordinates and snapshot if present.
      setLocationLabel(label);
      setLocationQuery(label);
      if (!hasConfirmedPoint) {
        setHasConfirmedPoint(true);
        updateForm(current => ({ ...current, latitude, longitude }));
      }
      return;
    }
    const moved = !!(locationLabel || listingReference);
    // A selected address belongs to a specific property. Retain the form only for
    // the initial location choice; an existing property's inputs must not cross over.
    const next = moved || formData.city !== selectedCity ? emptyDraft(selectedCity) : formData;
    restore({ ...next, latitude, longitude }, label, moved ? undefined : listingPrice, undefined, { moved, keepAddressFocus: true });
    if (kind !== 'address') return;
    const controller = new AbortController();
    buildingRequest.current = controller;
    setHouseHint('Проверяем сведения о доме…');
    void fetchBuilding(selectedCity, label, controller.signal).then(house => {
      if (controller.signal.aborted) return;
      const year = typeof house.building_year === 'number' && Number.isInteger(house.building_year) && house.building_year >= 1850 && house.building_year <= 2030 ? house.building_year : undefined;
      const floors = typeof house.floors_total === 'number' && Number.isInteger(house.floors_total) && house.floors_total >= 1 && house.floors_total <= 100 ? house.floors_total : undefined;
      const type = typeof house.building_type === 'string' && ['panel', 'brick', 'monolith'].includes(house.building_type) ? house.building_type : undefined;
      updateForm(current => {
        if (!sameLocationPoint(current, selectedCity, latitude, longitude)) return current;
        return {
          ...current,
          building_year: current.building_year ?? year,
          floors_total: current.floors_total ?? floors,
          building_type: current.building_type == null || current.building_type === 'other' ? type ?? current.building_type : current.building_type,
        };
      });
      setHouseHint(year != null || floors != null || type
        ? 'Сведения о доме взяты из локальной выгрузки. Их можно исправить.'
        : 'В локальной выгрузке нет однозначных сведений о доме.');
    }).catch(() => {
      if (!controller.signal.aborted) setHouseHint('Сведения о доме недоступны. Поля можно заполнить вручную.');
    }).finally(() => {
      if (buildingRequest.current === controller) buildingRequest.current = null;
    });
  }

  function applyPoint([latitude, longitude]: [number, number]) {
    setPointPicker(undefined);
    if (locationLabel && hasConfirmedPoint && sameLocationPoint(formData, selectedCity, latitude, longitude)) {
      if (locationDraft) {
        setLocationQuery(locationLabel);
        setError(message => message === LOCATION_ERROR ? null : message);
        setLocationRevision(value => value + 1);
      }
      return;
    }
    const moved = !!(locationLabel || listingReference);
    const next = moved || formData.city !== selectedCity ? emptyDraft(selectedCity) : formData;
    restore({ ...next, latitude, longitude }, `Точка на карте · ${latitude.toFixed(5)}, ${longitude.toFixed(5)}`, moved ? undefined : listingPrice, undefined, { moved });
  }

  async function importListing() {
    if (!liveMarketAvailable) return;
    listingRequest.current?.abort();
    const link = externalOfferUrl(importUrl.trim());
    if (!link || link.length > 1200) {
      setImportState({ phase: 'error', message: 'Вставьте прямую HTTPS-ссылку на объявление Яндекс Недвижимости, Авито или Циан. Или заполните параметры ниже.' });
      return;
    }
    const url = new URL(link);
    const controller = new AbortController();
    listingRequest.current = controller;
    setImportState({ phase: 'loading' });
    try {
      const record = await fetchListingSnapshot(selectedCity, url.origin + url.pathname, controller.signal);
      if (controller.signal.aborted) return;
      if (!record || typeof record.offer_id !== 'string' || !cityId(record.city) || !offerIdentity(record, selectedCity) || typeof record.address !== 'string' || !record.address.trim()) {
        throw new Error('В локальной выгрузке нет пригодных параметров объявления.');
      }
      if (!cityLiveMarketAvailable(record.city, meta.modelInfo) || !addressMatchesMarket(record.city, record.address) ||
          (selectedCity === 'engels' && record.city !== 'engels')) {
        throw new Error('Не удалось подтвердить, что объявление относится к выбранному городу.');
      }
      const point = record.city === 'engels' && !marketMapAvailable ? undefined :
        mapCoordinates({ city: record.city, latitude: record.latitude ?? undefined, longitude: record.longitude ?? undefined }, selectedCity);
      const rooms = typeof record.rooms === 'number' && Number.isInteger(record.rooms) && record.rooms >= 0 && record.rooms <= 10 ? record.rooms : -1;
      const area = typeof record.area_total === 'number' && record.area_total >= 10 && record.area_total <= 500 ? record.area_total : 0;
      const price = sellerPriceForComparison(record.price ?? undefined);
      const reference: ListingReference = { offerId: record.offer_id, source: record.source, availability: record.availability, checked_at: record.checked_at, status_observed_at: record.status_observed_at, observedAt: record.observed_at, status: record.status === 'observed' || record.status === 'withdrawn' ? record.status : 'unknown' };
      const missing = [!point && forecastAvailable && 'адрес', rooms < 0 && 'комнатность', !area && 'площадь', !price && 'цену продавца'].filter(Boolean).join(', ');
      importReady.current = { reference, message: record.status === 'withdrawn' ? 'Найден снимок снятого объявления.' :
        observationsOnly ? 'Объявление найдено в локальной выгрузке.' : 'Параметры взяты из локальной выгрузки.',
        note: !observationsOnly && missing ? `Уточните вручную: ${missing}.` : availabilityLabel(reference) + '. Уточните условия у продавца.' };
      actions.openInCalculator({ city: record.city, locationLabel: record.address, listingPrice: price, listingImport: true,
        ...valuationFields(record.valuation_fields), rooms, area_total: area, ...(point ? { latitude: point[0], longitude: point[1] } : {}),
        floor: record.floor ?? valuationFields(record.valuation_fields).floor, building_year: valuationFields(record.valuation_fields).building_year ?? record.house?.building_year ?? undefined,
        floors_total: valuationFields(record.valuation_fields).floors_total ?? record.house?.floors_total ?? undefined, building_type: valuationFields(record.valuation_fields).building_type ?? record.house?.building_type ?? 'other', listingReference: reference,
      });
    } catch (error) {
      if (!controller.signal.aborted) setImportState({ phase: 'error', message: error instanceof Error && !['AbortError', 'TypeError'].includes(error.name)
        ? error.message : 'Локальная выгрузка недоступна. Параметры можно заполнить вручную.' });
    } finally {
      if (listingRequest.current === controller) listingRequest.current = null;
    }
  }

  function setArea(area: number) {
    setFormData({ ...formData, area_total: area });
  }

  function toggleNlpTag(id: string) {
    const tags = formData.nlp_tags || [];
    setFormData({ ...formData, nlp_tags: tags.includes(id) ? tags.filter(tag => tag !== id) : [...tags, id] });
  }

  function fillSampleDescription() {
    setFormData({ ...formData, description: 'Панорамные окна выходят на набережную. У спальни отдельный санузел и гардеробная. Дизайнерский ремонт. В доме есть консьерж. Один собственник, прямая продажа.' });
  }

  // The selector updates before the city-specific draft is restored. Never
  // mount a new city's form with the previous city's address, area or price.
  if (!sameCity) return <div className="workspace-width screen" role="status">Открываем параметры квартиры…</div>;

  const recent = history.filter(item => item.input.city === selectedCity);
  const observed = observationDate(listingReference?.observedAt);
  const displayLocation = valuationLocationName(locationLabel);
  const isMapPoint = hasConfirmedPoint && !locationDraft && displayLocation !== locationLabel;
  const readyForEstimate = hasConfirmedPoint && !locationDraft && !!locationLabel && locationInMarket &&
    formData.area_total >= 10 && formData.area_total <= 500 && Number.isInteger(formData.rooms) && formData.rooms >= 0 && formData.rooms<=10 &&
    (listingPrice==null || comparisonPrice!=null) && optionalSizesValid(formData) && (formData.area_living??0)+(formData.area_kitchen??0)<=formData.area_total+.1 && !(formData.floor && formData.floors_total && formData.floor>formData.floors_total);
  const invalidField = (id: ErrorField) => !!error && errorField === id;
  const fieldDescription = (id: ErrorField) => invalidField(id) ? 'calc-error' : undefined;
  const fieldError = (id: ErrorField) => invalidField(id) &&
    <p id="calc-error" className="calc-error" role="alert">{error}</p>;

  const currentEstimate = forecastAvailable && locationInMarket && sameCity && !locationDraft ? result : null;
  const currentSnapshot = forecastAvailable && locationInMarket && sameCity && !locationDraft ? radarEstimate : undefined;
  const priceInResult = intent === 'sell' && currentEstimate != null;
  const priceLabel = observationsOnly ? 'Цена в объявлении' : listingReference ? 'Цена продавца' : intent === 'sell' ? 'Ваша цена' : 'Цена для сравнения';
  const priceEditor = <div className="calc-price-editor">
    <label htmlFor="calc-seller-price">{priceLabel}, ₽ <span className="valuation-help">необязательно</span></label>
    <input id="calc-seller-price" form="valuation-editor" className="calc-field px-3 mt-2" type="number" min="1" max="100000000000" step="1" inputMode="numeric"
      placeholder={intent === 'sell' ? 'Сравнить с диапазоном' : 'Для сравнения с оценкой'}
      value={listingPrice ?? ''} aria-invalid={listingPrice != null && comparisonPrice == null || undefined}
      aria-describedby={fieldDescription('calc-seller-price')}
      onKeyDown={event => { if (priceInResult && event.key === 'Enter') event.preventDefault(); }}
      onChange={event => {
        if (errorField === 'calc-seller-price') setError(null);
        setListingPrice(event.target.value ? Number(event.target.value) : undefined);
      }} />
    {fieldError('calc-seller-price')}
    {priceInResult && <p className="valuation-help mt-1">{listingPrice != null && comparisonPrice == null
      ? 'Введите целую сумму от 1 ₽ до 100 млрд ₽.' : 'Цена для сравнения. Прогноз не меняется.'}</p>}
    {listingReference && <p className="valuation-help mt-1">{availabilityLabel(listingReference) + '. '}{observed ? `Снимок объявления от ${observed}.` : 'Дата снимка неизвестна.'}</p>}
  </div>;

  return (
    <div className="workspace-width screen screen-calc">
      <div className="screen-heading">
        <h1>Оценка квартиры</h1>
        {forecastAvailable && <button className="history-button" type="button" onClick={() => dialog.current?.showModal()}>
          <History size={17} /> История
        </button>}
      </div>
      <div className="valuation-intent">
        {forecastAvailable && <fieldset className="valuation-intent-switch">
          <legend className="sr-only">Цель оценки</legend>
          {([['buy', 'Покупаю'], ['sell', 'Продаю']] as const).map(([value, name]) =>
            <label key={value}>
              <input type="radio" name="valuation-intent" checked={intent === value} onChange={() => { setIntent(value); writeValuationIntent(value); }} />
              <span>{name}</span>
            </label>)}
        </fieldset>}
        <p className={forecastAvailable ? "valuation-intent-description" : undefined}>{!forecastAvailable ? 'Вставьте ссылку, чтобы посмотреть цену из выгрузки. Это не оценка квартиры и не проверка доступности.' :
          intent === 'buy' ? 'Проверьте цену объявления или посмотрите предложения по бюджету.' : 'Оцените квартиру по адресу и параметрам. Цену можно добавить позже.'}</p>
      </div>
      <dialog ref={dialog} className="estimate-history" aria-labelledby="history-title">
        <div className="flex items-center justify-between gap-3 mb-4">
          <h2 id="history-title">История оценок</h2>
          <button type="button" className="theme-control rounded-full grid place-items-center" aria-label="Закрыть" onClick={() => dialog.current?.close()}><X size={18} /></button>
        </div>
        <p className="valuation-history-note">Расчёты для выбранного города. Нажмите на запись, чтобы восстановить результат.</p>
        {!recent.length && <p>Пока нет расчётов.</p>}
        {!!recent.length && <ul className="valuation-history-list">
          {recent.map((item, index) => (
            <li key={index}><button type="button" className="history-entry" onClick={() => {
              restore(item.input, item.label, item.price, item.listingReference, { manual: false });
              setResult(item);
              dialog.current?.close();
              setRevealRequest(requestId.current);
            }}>
              <span className="history-entry-address">{valuationLocationName(item.label)}</span>
              <strong>{formatRub(presentationPrice(item.prediction.predicted_price, item.prediction.predicted_price, item.prediction.predicted_price).price)}</strong>
              <small>{item.input.rooms ? item.input.rooms + ' комн.' : 'Студия'} · {item.input.area_total} м² · {observationDate(item.savedAt)}</small>
            </button></li>
          ))}
        </ul>}
        {!!recent.length && <p className="valuation-history-note">Сохраните нужные оценки в избранное, чтобы сравнить их.
          {favorites.length >= 2 && <> <button type="button" className="link-action" onClick={() => {
            dialog.current?.close();
            actions.setActiveTab('favorites');
          }}>Открыть избранное</button></>}
        </p>}
      </dialog>
      <div className="valuation-grid">
        <div className="calc-editor">
          <div className="panel valuation-buyer-actions" data-observations={observationsOnly || undefined} hidden={!liveMarketAvailable || forecastAvailable && intent !== 'buy'}>
            <details className="listing-import" name="valuation-buyer-action" open={observationsOnly || undefined}>
              <summary><Link2 size={16} aria-hidden="true" /> <span>Вставить ссылку <span className="listing-action-long">на объявление</span></span> <ChevronDown size={16} aria-hidden="true" /></summary>
              <div className="listing-import-body">
                <label htmlFor="calc-listing-url">Ссылка на объявление</label>
                <input id="calc-listing-url" type="text" inputMode="url" className="calc-field px-3" placeholder="https://…" value={importUrl}
                  onChange={event => { listingRequest.current?.abort(); setImportState({ phase: 'idle' }); setImportUrl(event.target.value); }}
                  onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); if (importState.phase !== 'loading') void importListing(); } }} />
                <button type="button" className="control-button" disabled={!importUrl.trim() || importState.phase === 'loading'} onClick={() => void importListing()}>{importState.phase === 'loading' ? 'Ищем в выгрузке…' : observationsOnly ? 'Найти объявление' : 'Заполнить из объявления'}</button>
                {forecastAvailable && importState.phase === 'success' && !locationDraft && hasConfirmedPoint && formData.rooms >= 0 && formData.area_total >= 10 &&
                  <button type="submit" form="valuation-editor" className="estimate-button" disabled={loading}>{loading ? 'Считаем стоимость…' : 'Оценить это объявление'}</button>}
                {importState.message ? <p role={importState.phase === 'error' ? 'alert' : 'status'} className="valuation-help">{importState.message}</p> : <p className="valuation-help">Поиск по сохранённым объявлениям, без обращения к площадке.</p>}
                {importState.note && <p className="valuation-help">{importState.note}</p>}
              </div>
            </details>
            {forecastAvailable && <details className="listing-import" name="valuation-buyer-action">
              <summary><Search size={16} aria-hidden="true" /> <span>Ищу по бюджету</span> <ChevronDown size={16} aria-hidden="true" /></summary>
              <form className="listing-import-body" onSubmit={event => {
                event.preventDefault();
                if (budget == null) { setBudgetError(true); return; }
                actions.openRadarBudget(budget);
              }} noValidate>
                <label htmlFor="calc-budget">Бюджет до, ₽</label>
                <input id="calc-budget" type="text" inputMode="numeric" maxLength={24} className="calc-field px-3"
                  placeholder="Например, 12 000 000" value={budgetText} aria-invalid={budgetError}
                  aria-describedby={budgetError ? "calc-budget-error" : "calc-budget-help"} onChange={event => { setBudgetError(false); setBudgetText(event.target.value); }} />
                {budgetError && <p id="calc-budget-error" className="valuation-help" role="alert">Укажите бюджет целым числом от 1 до 100 млрд ₽.</p>}
                <p id="calc-budget-help" className="valuation-help">Добавим ограничение цены в радаре для выбранного города. Остальные фильтры сохранятся.</p>
                <button type="submit" className="control-button">Найти предложения <ArrowRight size={16} aria-hidden="true" /></button>
              </form>
            </details>}
          </div>
        {!observationsOnly && <form id="valuation-editor" className="calc-form panel" onSubmit={handleCalculate} aria-labelledby="calc-form-title" noValidate>
          <h2 id="calc-form-title" className="sr-only">Параметры квартиры</h2>
          <div className="calc-address">
            <AddressSearch city={selectedCity} lookupAvailable={marketMapAvailable} selectedLabel={locationLabel} queryValue={locationQuery} resetKey={locationRevision}
              displayLabel={displayLocation} onQueryChange={setLocationQuery} suggestions={CITY_SUGGESTIONS[selectedCity]}
              onSelect={selectLocation} onOpenMap={selectedCity === 'engels' ? undefined : () => setPointPicker({ initialPoint: !hasConfirmedPoint || locationDraft ? undefined : [formData.latitude, formData.longitude] })}
              invalid={invalidField('calc-location')} errorId="calc-error" submitOnUnmatchedEnter
              onDraftChange={draft => {
                if (draft && listingRequest.current) {
                  listingRequest.current.abort();
                  listingRequest.current = null;
                  setImportState({ phase: 'idle' });
                }
                if (errorField === 'calc-location') setError(null);
              }} />
            {fieldError('calc-location')}
            {isMapPoint && <details className="location-coordinates">
              <summary>Координаты <ChevronDown size={14} aria-hidden="true" /></summary>
              <p>{formData.latitude.toFixed(5)}, {formData.longitude.toFixed(5)}</p>
            </details>}
          </div>
          {!manualDraft && <button type="button" className="link-action" onClick={restoreManualDraft}>Вернуться к черновику</button>}
          {locationNotice && <p className="valuation-help" role="status">{locationNotice}</p>}
          {houseHint && !locationDraft && <p className="valuation-help" role="status">{houseHint}</p>}
          <fieldset className="min-w-0" aria-describedby={fieldDescription('calc-room-choice')}>
            <legend className="mb-2">Количество комнат</legend>
            <div className="room-control">
              {[0, 1, 2, 3, 4].map(rooms => (
                <button key={rooms} type="button" id={rooms === 0 ? "calc-room-choice" : undefined} className="room-choice" aria-pressed={formData.rooms === rooms} aria-invalid={rooms === 0 && invalidField('calc-room-choice') || undefined}
                  onClick={() => setFormData({ ...formData, rooms })}>
                  {rooms || 'Студия'}
                </button>
              ))}
              <label className={`room-more ${formData.rooms >= 5 ? 'is-selected' : ''}`}>
                {formData.rooms >= 5 ? formData.rooms : '5+'} <ChevronDown size={13} />
                <select id="calc-rooms" aria-label="Пять и более комнат" className="absolute inset-0 w-full opacity-0 cursor-pointer"
                  value={formData.rooms >= 5 ? formData.rooms : ''}
                  onChange={event => setFormData({ ...formData, rooms: Number(event.target.value) })}>
                  <option value="" disabled>5+</option>
                  {[5, 6, 7, 8, 9, 10].map(count => <option key={count}>{count}</option>)}
                </select>
              </label>
            </div>
            {fieldError('calc-room-choice')}
          </fieldset>
          <div>
            <div className="flex justify-between items-center gap-2">
              <label htmlFor="calc-area">Общая площадь</label>
              <div className="area-field">
                <input id="calc-area" aria-label="Общая площадь, м²" type="number" step="any" inputMode="decimal"
                  aria-invalid={invalidField('calc-area') || undefined} aria-describedby={fieldDescription('calc-area')}
                  value={formData.area_total || ''} onChange={event => setArea(Number(event.target.value))} />
                <span>м²</span>
              </div>
            </div>
            {fieldError('calc-area')}
            <input type="range" min="10" max="500" step="1" aria-label="Площадь на шкале, м²"
              style={{ '--fill': Math.min(100, Math.max(0, (formData.area_total - 10) / 4.9)) + '%' } as React.CSSProperties}
              className="area-slider" value={formData.area_total || 10} onChange={event => setArea(Number(event.target.value))} />
            <div className="area-scale"><span>10 м²</span><span>500 м²</span></div>
          </div>
          {!priceInResult && priceEditor}
          <details className="calc-optional group" ref={details}>
            <summary className="cursor-pointer list-none flex items-center gap-2">
              <SlidersHorizontal size={17} /> Дополнительные параметры
              <ChevronDown size={17} className="ml-auto group-open:rotate-180 transition-transform" />
            </summary>
            <div className="pt-4 space-y-5">
            {listingReference && <p className="valuation-help">Доступные параметры взяты из объявления. Проверьте их перед расчётом.</p>}
            <label className="block valuation-help">Тип помещения
            <select className="calc-field px-3" value={String(formData.is_apartments ?? '')} onChange={event=>setFormData({...formData,is_apartments:event.target.value===''?undefined:event.target.value==='true'})}><option value="">Не указано</option><option value="false">Квартира</option><option value="true">Апартаменты</option></select></label>
            <div className="floor-fields">
              {([['area_living','Жилая, м²',5,400],['area_kitchen','Кухня, м²',2,150],['ceiling_height','Потолки, м',2.2,6]] as const).map(([key,title,min,max])=><label key={key} htmlFor={'calc-'+key}>{title}
                <input id={'calc-'+key} type="number" inputMode="decimal" min={min} max={max} step="any" placeholder="—" className="calc-field px-3" value={formData[key]??''} onChange={event=>setFormData({...formData,[key]:event.target.value===''?undefined:Number(event.target.value)})}/>
              </label>)}
            </div>
          <div className="floor-fields">
            {numericFields.map(([key, title, id, min, max]) => (
              <label key={key} htmlFor={id}>{title}
                <input id={id} type="number" inputMode="numeric" min={min} max={max} placeholder="—"
                  className="calc-field px-3 mt-2" value={formData[key] ?? ''}
                  aria-invalid={invalidField(id) || undefined} aria-describedby={fieldDescription(id)}
                  onChange={e => setFormData({ ...formData, [key]: e.target.value ? Number(e.target.value) : undefined })} />
              </label>
            ))}
            {numericFields.map(([, , id]) => fieldError(id) && <div className="calc-floor-error" key={id}>{fieldError(id)}</div>)}

          </div>
              {/* Renovation & Building Type */}
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label htmlFor="calc-renov" className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                    Ремонт
                  </label>
                  <select
                    id="calc-renov"
                    value={formData.renovation}
                    onChange={(e) => setFormData({ ...formData, renovation: e.target.value })}
                    className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-white focus:outline-none"
                  >
                    <option value="other">Не указано</option>
                    <option value="design">Дизайнерский</option>
                    <option value="euro">Евроремонт</option>
                    <option value="cosmetic">Косметический</option>
                    <option value="needs_repair">Требует ремонта</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="calc-btype" className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                    Тип дома
                  </label>
                  <select
                    id="calc-btype"
                    value={formData.building_type}
                    onChange={(e) => setFormData({ ...formData, building_type: e.target.value })}
                    className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-white focus:outline-none"
                  >
                    <option value="other">Не указано</option>
                    <option value="monolith">Монолитный</option>
                    <option value="brick">Кирпичный</option>
                    <option value="panel">Панельный</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <label className="text-xs font-semibold">Класс жилья
                  <select className="calc-field px-3 mt-2" value={formData.housing_class ?? ''}
                    onChange={e => setFormData({ ...formData, housing_class: e.target.value || undefined })}>
                    <option value="">Не указан</option>
                    {['Эконом', 'Комфорт', 'Комфорт+', 'Бизнес', 'Элитный'].map(name =>
                      <option key={name}>{name}</option>)}
                  </select>
                </label>
                <label className="text-xs font-semibold">Тип рынка
                  <select className="calc-field px-3 mt-2" value={String(formData.is_newbuilding ?? '')}
                    onChange={e => setFormData({ ...formData, is_newbuilding: e.target.value ? e.target.value === 'true' : undefined })}>
                    <option value="">Не указан</option>
                    <option value="true">Новостройка</option>
                    <option value="false">Вторичный</option>
                  </select>
                </label>
              </div>

              {/* Amenities switches */}
              <div>
                <span className="block text-xs font-semibold text-slate-600 dark:text-slate-300 uppercase tracking-wider mb-2">
                  Удобства в доме
                </span>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                    <input
                      type="checkbox"
                      checked={formData.has_furniture}
                      onChange={(e) => setFormData({ ...formData, has_furniture: e.target.checked })}
                      className="rounded text-brand-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                    />
                    <span className="text-slate-700 dark:text-slate-300">Мебель</span>
                  </label>

                  <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                    <input
                      type="checkbox"
                      checked={formData.has_appliances}
                      onChange={(e) => setFormData({ ...formData, has_appliances: e.target.checked })}
                      className="rounded text-brand-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                    />
                    <span className="text-slate-700 dark:text-slate-300">Техника</span>
                  </label>

                  <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                    <input
                      type="checkbox"
                      checked={formData.parking_underground}
                      onChange={(e) =>
                        setFormData({ ...formData, parking_underground: e.target.checked })
                      }
                      className="rounded text-brand-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                    />
                    <span className="text-slate-700 dark:text-slate-300">Подземный паркинг</span>
                  </label>

                  <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                    <input
                      type="checkbox"
                      checked={formData.has_passenger_elevator}
                      onChange={(e) =>
                        setFormData({ ...formData, has_passenger_elevator: e.target.checked })
                      }
                      className="rounded text-brand-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                    />
                    <span className="text-slate-700 dark:text-slate-300">Лифты</span>
                  </label>
                </div>
              </div>

              {/* Multimodal NLP Block: Semantic Tags & Listing Description */}
              <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-3">
                <div className="flex flex-wrap gap-2 items-center justify-between">
                  <span className="text-xs font-semibold text-brand-600 dark:text-brand-400 uppercase tracking-wider flex items-center space-x-1.5">
                    <FileText className="w-3.5 h-3.5" />
                    <span>Особенности квартиры</span>
                  </span>
                  <button
                    type="button"
                    onClick={fillSampleDescription}
                    className="inline-flex items-center space-x-1 text-[11px] font-medium text-brand-600 dark:text-brand-300 hover:underline"
                  >
                    <Wand2 className="w-3 h-3" />
                    <span>Пример текста</span>
                  </button>
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {NLP_TAG_OPTIONS.map((tag) => {
                    const isSelected = (formData.nlp_tags || []).includes(tag.id);
                    return (
                      <button
                        key={tag.id}
                        type="button"
                        aria-pressed={isSelected}
                        onClick={() => toggleNlpTag(tag.id)}
                        className={`px-2 py-1 rounded-md text-[11px] font-medium border transition-colors ${
                          isSelected
                            ? tag.isDiscount
                              ? 'bg-rose-500/20 border-rose-500 text-rose-600 dark:text-rose-300'
                              : 'bg-emerald-500/20 border-emerald-500 text-emerald-700 dark:text-emerald-300'
                            : 'bg-slate-100 dark:bg-slate-800/70 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-400 hover:border-brand-400'
                        }`}
                      >
                        {tag.label}
                      </button>
                    );
                  })}
                </div>

                <div>
                  <label htmlFor="calc-description" className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                    Текст объявления
                  </label>
                  <textarea
                    id="calc-description"
                    rows={2}
                    placeholder="Например: окна во двор, ремонт в 2024 году."
                    value={formData.description || ''}
                    onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                    className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-white placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-brand-500"
                  />
                </div>
              </div>
            </div>
          </details>
          {error && !errorField && <p role="alert" className="calc-error">{error}</p>}
          <div className="calc-submit" data-ready={forecastAvailable && readyForEstimate || undefined}>
            {forecastAvailable && <button type="submit" className="estimate-button" disabled={loading} aria-busy={loading}>
              {loading ? 'Считаем стоимость…' : <>{radarEstimate ? 'Пересчитать оценку' : 'Оценить квартиру'} <ArrowRight size={19} aria-hidden="true" /></>}
            </button>}
            <button type="button" onClick={resetForm} className="link-action calc-reset">
              <RotateCcw size={15} aria-hidden="true" /> Сбросить
            </button>
          </div>
        </form>}
        </div>
        <section ref={results} tabIndex={-1} aria-label="Результат оценки" aria-live="polite" aria-busy={loading} className="calc-results">
          {onReturnToOffer && <div className="calc-offer-trail">
            <button type="button" className="link-action" onClick={onReturnToOffer}><ArrowLeft size={16} aria-hidden="true" /> Назад к объявлению</button>
            {offerRestoreStatus && <p role="status" className="valuation-help">{offerRestoreStatus === 'loading'
              ? 'Восстанавливаем параметры объявления…' : 'Не удалось восстановить параметры этого объявления.'}</p>}
          </div>}
          <ValuationResult priceLabel={priceLabel} priceEditor={priceInResult && priceEditor} forecastUnavailable={!forecastAvailable} marketActionLabel={marketMapAvailable ? 'Открыть карту рынка' : 'Смотреть объявления'}
            onBrowseMarket={() => marketMapAvailable
              ? onOpenMap(hasConfirmedPoint && !locationDraft && locationInMarket ? [formData.latitude, formData.longitude] : undefined)
              : actions.setActiveTab('anomalies')} city={selectedCity} label={sameCity && !locationDraft && (!observationsOnly || listingReference) ? locationLabel : ''} result={currentEstimate} radarEstimate={currentSnapshot}
            area={formData.area_total} loading={loading} waitingForFactors={waitingForFactors} price={observationsOnly && !listingReference ? undefined : comparisonPrice}
            input={!observationsOnly && sameCity && !locationDraft && hasConfirmedPoint ? formData : undefined} listingReference={listingReference} error={error===CALCULATION_ERROR}
            favoriteAction={favoriteEstimate && !loading && <div className="calc-favorite-action">
              <button type="button" className="control-button" aria-pressed={updateFavorite ? undefined : !!favorite}
                onClick={() => setEstimateFavorite(favoriteEstimate, !favorite || updateFavorite)}>
                <Heart size={16} fill={favorite ? 'currentColor' : 'none'} aria-hidden="true" />
                {updateFavorite ? 'Обновить цену в избранном' : favorite ? 'Убрать сохранённую оценку' : 'Сохранить оценку'}
              </button>
            </div>} />
        </section>
      </div>
      {pointPicker && selectedCity !== 'engels' && <Suspense fallback={<p role="status" className="valuation-help">Открываем карту…</p>}>
        <PointPicker city={selectedCity} initialPoint={pointPicker.initialPoint} onClose={() => setPointPicker(undefined)} onApply={applyPoint}
          onBrowseMarket={() => { setPointPicker(undefined); onOpenMap(pointPicker.initialPoint); }} />
      </Suspense>}
    </div>
  );
};
