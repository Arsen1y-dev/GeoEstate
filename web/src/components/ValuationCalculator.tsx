import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, ChevronDown, FileText, History, RotateCcw, SlidersHorizontal, Wand2, X } from 'lucide-react';
import { ApartmentInput, ValuationPrefill } from '../types';
import { predictPrice, explainPrice } from '../api';
import { AddressSearch, type Place } from './AddressSearch';
import { ValuationResult, type Estimate } from './ValuationResult';
import { formatRub } from '../utils/format';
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
    { name: 'Энгельс (Центр)', lat: 51.4985, lon: 46.1214 },
  ],
};

const CITY_SUGGESTIONS = Object.fromEntries(
  Object.entries(CITY_PRESETS).map(([city, presets]) => [
    city,
    presets.map(({ name, lat, lon }): Place => [name, lat, lon, 'area']),
  ]),
);

const LOCATION_ERROR = 'Выберите адрес, район или станцию из подсказок.';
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
}

function example(city: string): ApartmentInput {
  const { lat, lon } = CITY_PRESETS[city][0];
  return {
    city, latitude: lat, longitude: lon, rooms: 2, area_total: 62,
    renovation: 'other', building_type: 'other', bathroom_type: 'other', windows: 'both',
    has_furniture: false, has_appliances: false, has_passenger_elevator: false,
    has_freight_elevator: false, parking_underground: false, deal_direct: false,
    description: '', nlp_tags: [],
  };
}

export const ValuationCalculator: React.FC<ValuationCalculatorProps> = ({
  selectedCity, prefillData, onClearPrefill, onOpenMap,
}) => {
  const [formData, updateForm] = useState(() => example(selectedCity));
  const [locationLabel, setLocationLabel] = useState(CITY_PRESETS[selectedCity][0].name);
  const [locationDraft, setLocationDraft] = useState(false);
  const [locationRevision, setLocationRevision] = useState(0);
  const [listingPrice, setListingPrice] = useState<number>();
  const [result, setResult] = useState<Estimate | null>(null);
  const [history, setHistory] = useState<Estimate[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const details = useRef<HTMLDetailsElement>(null);
  const results = useRef<HTMLElement>(null);

  function invalidate() {
    requestId.current++;
    setResult(null);
    setLoading(false);
    setError(null);
  }

  function setFormData(next: ApartmentInput) {
    invalidate();
    updateForm(next);
  }

  function restore(input: ApartmentInput, label: string, price?: number) {
    setFormData(input);
    setLocationLabel(label);
    setLocationDraft(!label);
    setLocationRevision(value => value + 1);
    setListingPrice(price);
    if (details.current) details.current.open = false;
  }

  async function calculate(input: ApartmentInput, label: string, price?: number, manual = false) {
    const id = ++requestId.current;
    setLoading(true);
    setError(null);
    try {
      const { city, latitude, longitude, rooms, area_total, nlp_tags, ...details } = input;
      const defaults = example(selectedCity);
      const hasDetails = nlp_tags?.length || (Object.keys(details) as Array<keyof typeof details>).some(key =>
        key !== 'is_studio' && details[key] != null && details[key] !== defaults[key]
      );
      const payload = hasDetails
        ? { ...input, is_studio: rooms === 0 }
        : { city, latitude, longitude, rooms, area_total, is_studio: rooms === 0 };
      const [prediction, explanation] = await Promise.all([
        predictPrice(payload), explainPrice(payload).catch(() => null),
      ]);
      if (id !== requestId.current) return;
      const item = { input, label, price, prediction, explanation };
      setResult(item);
      setHistory(prev => [item, ...prev.filter(old => old.input !== input)].slice(0, 10));
      if (manual && results.current?.getClientRects().length && window.matchMedia('(max-width: 899px)').matches) {
        results.current?.focus({ preventScroll: true });
        results.current?.scrollIntoView({ block: 'start' });
      }
    } catch {
      if (id === requestId.current) setError('Не удалось получить оценку. Проверьте подключение и повторите расчёт.');
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }

  function resetExample() {
    const input = example(selectedCity);
    const label = CITY_PRESETS[selectedCity][0].name;
    restore(input, label);
    void calculate(input, label);
  }

  useEffect(() => {
    if (formData.city !== selectedCity) {
      const { name, lat, lon } = CITY_PRESETS[selectedCity][0];
      restore({ ...formData, city: selectedCity, latitude: lat, longitude: lon }, name);
    }
  }, [selectedCity]);

  useEffect(() => {
    if (prefillData) return;
    const initial = window.setTimeout(() => {
      void calculate(formData, locationLabel);
    }, 0);
    return () => { window.clearTimeout(initial); requestId.current++; };
  }, []);

  useEffect(() => {
    if (!prefillData) return;
    const { locationLabel: label, listingPrice: price, ...apartment } = prefillData;
    const hasLocation = apartment.latitude != null && apartment.longitude != null;
    const input = { ...(price != null ? example(selectedCity) : formData), ...apartment };
    const pointLabel = 'Точка на карте · ' + input.latitude.toFixed(4) + ', ' + input.longitude.toFixed(4);
    restore(input, hasLocation ? label || pointLabel : '', price ?? (!locationLabel ? listingPrice : undefined));
    if (price != null && hasLocation && input.area_total >= 10 && input.area_total <= 500 &&
        input.rooms >= 0 && input.rooms <= 10 && (!input.floor || !input.floors_total || input.floor <= input.floors_total)) {
      void calculate(input, label || pointLabel, price);
    }
    onClearPrefill?.();
  }, [prefillData]);

  function handleCalculate(event: React.FormEvent) {
    event.preventDefault();
    let issue: [string, string] | undefined;
    if (locationDraft || !locationLabel) issue = ['calc-location', LOCATION_ERROR];
    else if (formData.area_total < 10 || formData.area_total > 500) issue = ['calc-area', 'Укажите площадь от 10 до 500 м².'];
    else if (formData.floor && formData.floors_total && formData.floor > formData.floors_total) {
      issue = ['calc-floor', 'Этаж квартиры не может быть выше этажности дома.'];
    }
    if (issue) {
      setError(issue[1]);
      document.getElementById(issue[0])?.focus();
      return;
    }
    if (!loading) void calculate(formData, locationLabel, listingPrice, true);
  }

  function selectLocation([label, latitude, longitude]: Place) {
    if (locationLabel) setListingPrice(undefined);
    setLocationLabel(label);
    setLocationDraft(false);
    setFormData({ ...formData, latitude, longitude });
  }

  function setArea(area: number) {
    setFormData({ ...formData, area_total: area, area_living: undefined });
  }

  function toggleNlpTag(id: string) {
    const tags = formData.nlp_tags || [];
    setFormData({ ...formData, nlp_tags: tags.includes(id) ? tags.filter(tag => tag !== id) : [...tags, id] });
  }

  function fillSampleDescription() {
    setFormData({ ...formData, description: 'Видовая квартира с панорамными окнами в пол и видом на набережную. Мастер-спальня со своим санузлом и гардеробной комнатой. Дизайнерский ремонт, закрытая территория с консьержем и охраной. Один взрослый собственник, свободная продажа.' });
  }

  const recent = history.filter(item => item.input.city === selectedCity);
  const numericFields = [
    ['floor', 'Этаж', 'calc-floor', 1, 100],
    ['floors_total', 'Этажей в доме', 'calc-floors-total', 1, 100],
    ['building_year', 'Год постройки', 'calc-year', 1850, 2030],
  ] as const;

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
      <div className="flex items-center justify-between gap-2 mb-6">
        <h1>Оценка квартиры</h1>
        <button className="history-button" type="button" onClick={() => dialog.current?.showModal()}>
          <History size={17} /> История
        </button>
      </div>
      <dialog ref={dialog} className="estimate-history" aria-labelledby="history-title">
        <div className="flex items-center justify-between gap-3 mb-4">
          <h2 id="history-title">История оценок</h2>
          <button type="button" className="theme-control rounded-full grid place-items-center" aria-label="Закрыть" onClick={() => dialog.current?.close()}><X size={18} /></button>
        </div>
        <p className="text-sm text-slate-600 dark:text-slate-400 mb-3">Последние расчёты для выбранного города в этой вкладке. Выберите оценку, чтобы вернуть параметры и результат.</p>
        {!recent.length && <p>Пока нет расчётов.</p>}
        {recent.map((item, index) => (
          <button key={index} type="button" className="history-entry" onClick={() => {
            restore(item.input, item.label, item.price);
            setResult(item);
            dialog.current?.close();
          }}>
            <span>{item.label}<small className="block">{item.input.rooms ? item.input.rooms + ' комн.' : 'Студия'} · {item.input.area_total} м²</small></span>
            <strong>{formatRub(item.prediction.predicted_price)}</strong>
          </button>
        ))}
      </dialog>
      <div className="valuation-grid">
        <form className="calc-form panel" onSubmit={handleCalculate}>
          <div className="flex items-center justify-between gap-2">
            <h2>Параметры</h2>
            <button type="button" onClick={resetExample} className="link-action">
              <RotateCcw size={15} /> Сбросить
            </button>
          </div>
          <AddressSearch key={locationRevision} city={selectedCity} selectedLabel={locationLabel}
            suggestions={CITY_SUGGESTIONS[selectedCity]} onSelect={selectLocation} onOpenMap={() => onOpenMap(locationDraft ? undefined : [formData.latitude, formData.longitude])}
            onDraftChange={draft => {
              if (draft) invalidate();
              else setError(message => message === LOCATION_ERROR ? null : message);
              setLocationDraft(draft);
            }} />
          <fieldset className="min-w-0">
            <legend className="mb-2">Количество комнат</legend>
            <div className="room-control">
              {[0, 1, 2, 3, 4].map(rooms => (
                <button key={rooms} type="button" className="room-choice" aria-pressed={formData.rooms === rooms}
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
          </fieldset>
          <div>
            <div className="flex justify-between items-center gap-2">
              <label htmlFor="calc-area">Общая площадь</label>
              <div className="area-field">
                <input id="calc-area" aria-label="Общая площадь, м²" type="number" step="any" inputMode="decimal"
                  value={formData.area_total || ''} onChange={event => setArea(Number(event.target.value))} />
                <span>м²</span>
              </div>
            </div>
            <input type="range" min="10" max="500" step="1" aria-label="Площадь на шкале, м²"
              style={{ '--fill': Math.min(100, Math.max(0, (formData.area_total - 10) / 4.9)) + '%' } as React.CSSProperties}
              className="area-slider" value={formData.area_total} onChange={event => setArea(Number(event.target.value))} />
            <div className="flex justify-between text-xs text-slate-500 dark:text-slate-400"><span>10 м²</span><span>500 м²</span></div>
          </div>
          <div className="floor-fields">
            {numericFields.map(([key, title, id, min, max]) => (
              <label key={key} htmlFor={id}>{title}
                <input id={id} type="number" inputMode="numeric" min={min} max={max} placeholder="—"
                  className="calc-field px-3 mt-2" value={formData[key] ?? ''}
                  onChange={e => setFormData({ ...formData, [key]: e.target.value ? Number(e.target.value) : undefined })} />
              </label>
            ))}
          </div>
          <details className="group" ref={details}>
            <summary className="cursor-pointer list-none flex items-center gap-2">
              <SlidersHorizontal size={17} /> Дополнительные параметры
              <ChevronDown size={17} className="ml-auto group-open:rotate-180 transition-transform" />
            </summary>
            <div className="pt-4 space-y-5">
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
                    placeholder="Например: Панорамный вид на набережную, мастер-спальня с гардеробной, клубный дом..."
                    value={formData.description || ''}
                    onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                    className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-white placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-brand-500"
                  />
                </div>
              </div>
            </div>
          </details>
          {error && <p role="alert" className="text-rose-700 dark:text-rose-300 text-sm">{error}</p>}
          <button type="submit" className="estimate-button" disabled={loading} aria-busy={loading}>
            {loading ? 'Считаем стоимость…' : <>Оценить квартиру <ArrowRight size={19} /></>}
          </button>
        </form>
        <section ref={results} tabIndex={-1} aria-label="Результат оценки" aria-live="polite" aria-busy={loading} className="calc-results">
          <ValuationResult city={selectedCity} result={result} loading={loading} price={listingPrice} error={!!error} />
        </section>
      </div>
    </div>
  );
};
