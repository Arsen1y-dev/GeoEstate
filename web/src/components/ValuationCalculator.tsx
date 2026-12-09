import React, { useState, useEffect, useRef } from 'react';
import {
  Sparkles,
  Building,
  TrendingUp,
  TrendingDown,
  FileText,
  Wand2,
} from 'lucide-react';
import { ApartmentInput, PredictionResult, ExplanationResult, ShapContribution, ValuationPrefill } from '../types';
import { predictPrice, explainPrice } from '../api';
import { AddressSearch, type Place } from './AddressSearch';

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
const ROOM_COUNTS = Array.from({ length: 11 }, (_, count) => count);

function factorLabel(factor: ShapContribution) {
  switch (factor.feature_name) {
    case 'h3_res8': return 'Окрестность квартиры';
    case 'h3_res9': return 'Квартал квартиры';
    case 'urban_quality_index': return 'Инфраструктура поблизости';
    default: return factor.feature_label_ru.replace(/^NLP:\s*/, '');
  }
}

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
  onOpenMap: () => void;
}

export const ValuationCalculator: React.FC<ValuationCalculatorProps> = ({
  selectedCity,
  prefillData,
  onClearPrefill,
  onOpenMap,
}) => {
  const [formData, setFormData] = useState<ApartmentInput>({
    city: selectedCity,
    rooms: 2,
    area_total: 62.0,
    latitude: 55.7314,
    longitude: 37.5815,
    floor: undefined,
    floors_total: undefined,
    building_year: undefined,
    renovation: 'other',
    building_type: 'other',
    bathroom_type: 'other',
    windows: 'both',
    has_furniture: false,
    has_appliances: false,
    has_passenger_elevator: false,
    has_freight_elevator: false,
    parking_underground: false,
    deal_direct: false,
    description: '',
    nlp_tags: [],
  });

  const [loading, setLoading] = useState(false);
  const [prediction, setPrediction] = useState<PredictionResult | null>(null);
  const [explanation, setExplanation] = useState<ExplanationResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const requestIdRef = useRef(0);
  const presets = CITY_PRESETS[selectedCity] || CITY_PRESETS.moscow;
  const [locationLabel, setLocationLabel] = useState(presets[0].name);
  const [locationDraft, setLocationDraft] = useState(false);
  const [locationRevision, setLocationRevision] = useState(0);


  // Sync city coordinates when city changes in Navbar
  useEffect(() => {
    requestIdRef.current += 1;
    setPrediction(null);
    setExplanation(null);
    setError(null);
    setLoading(false);
    setLocationLabel(presets[0].name);
    setLocationDraft(false);
    setFormData((prev) => ({
      ...prev,
      city: selectedCity,
      latitude: prefillData?.latitude ?? presets[0].lat,
      longitude: prefillData?.longitude ?? presets[0].lon,
    }));
  }, [selectedCity]);

  // Apply prefill data when navigating from H3Map or AnomaliesRadar
  useEffect(() => {
    if (prefillData) {
      const { locationLabel: label, ...apartment } = prefillData;
      const hasLocation = apartment.latitude !== undefined && apartment.longitude !== undefined;
      setLocationLabel(hasLocation ? label || 'Выбранная точка' : '');
      setLocationDraft(!hasLocation);
      setFormData((prev) => ({
        ...prev,
        ...apartment,
        city: apartment.city || selectedCity,
      }));
      if (onClearPrefill) onClearPrefill();
    }
  }, [prefillData]);

  const handleCalculate = async () => {
    if (locationDraft || !locationLabel) {
      setError(LOCATION_ERROR);
      document.getElementById('calc-location')?.focus();
      return;
    }
    if (formData.area_total < 10 || formData.area_total > 500) {
      setError('Укажите площадь от 10 до 500 м².');
      document.getElementById('calc-area')?.focus();
      return;
    }
    const requestId = ++requestIdRef.current;
    setLoading(true);
    setError(null);
    try {
      const payload: ApartmentInput = {
        ...formData,
        city: selectedCity,
      };
      const [predRes, expRes] = await Promise.all([
        predictPrice(payload),
        explainPrice(payload),
      ]);
      if (requestId !== requestIdRef.current) return;
      setPrediction(predRes);
      setExplanation(expRes);
    } catch {
      if (requestId !== requestIdRef.current) return;
      setError('Не удалось рассчитать цену. Проверьте параметры квартиры и попробуйте ещё раз.');
    } finally {
      if (requestId === requestIdRef.current) setLoading(false);
    }
  };

  const resetExample = () => {
    requestIdRef.current += 1;
    setLoading(false);
    const preset = presets[0];
    setLocationLabel(preset.name);
    setLocationDraft(false);
    setLocationRevision((value) => value + 1);
    setFormData({
      city: selectedCity,
      rooms: 2,
      area_total: 55,
      latitude: preset.lat,
      longitude: preset.lon,
      renovation: 'other',
      building_type: 'other',
      bathroom_type: 'other',
      windows: 'both',
      has_furniture: false,
      has_appliances: false,
      has_passenger_elevator: false,
      has_freight_elevator: false,
      parking_underground: false,
      deal_direct: false,
      description: '',
      nlp_tags: [],
    });
    setPrediction(null);
    setExplanation(null);
    setError(null);
  };

  const selectLocation = ([label, latitude, longitude]: Place) => {
    requestIdRef.current += 1;
    setLoading(false);
    setLocationLabel(label);
    setLocationDraft(false);
    setFormData((prev) => ({ ...prev, latitude, longitude }));
    setPrediction(null);
    setExplanation(null);
    setError(null);
  };

  const toggleNlpTag = (tagId: string) => {
    setFormData((prev) => {
      const current = prev.nlp_tags || [];
      const exists = current.includes(tagId);
      return {
        ...prev,
        nlp_tags: exists ? current.filter((t) => t !== tagId) : [...current, tagId],
      };
    });
  };

  const fillSampleDescription = () => {
    setFormData((prev) => ({
      ...prev,
      description:
        'Видовая квартира с панорамными окнами в пол и видом на набережную. Продуманная планировка: просторная мастер-спальня со своим санузлом и гардеробной комнатой. Авторский дизайнерский ремонт, закрытая территория с консьерж-сервисом и охраной. Один взрослый собственник, свободная продажа.',
    }));
  };


  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6">
      <div className="mb-4 flex flex-col gap-1 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-slate-900 dark:text-white tracking-tight">
            Оценка квартиры
          </h1>
          <p className="mt-1 text-slate-600 dark:text-slate-400 text-sm">
            Узнайте ориентир цены и главные факторы оценки.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-[minmax(340px,0.88fr)_minmax(0,1.12fr)] gap-5 lg:gap-6 items-start">
        {/* Left Form: Apartment parameters */}
        <div className="min-w-0 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 sm:p-5 shadow-sm space-y-4">
          <div className="flex items-center justify-between gap-3 pb-3 border-b border-slate-200 dark:border-slate-800">
            <div className="flex items-center gap-2">
              <Building className="w-5 h-5 text-teal-700 dark:text-teal-400" />
              <h2 className="text-base font-bold text-slate-900 dark:text-white">Параметры квартиры</h2>
            </div>
            <button type="button" onClick={resetExample} className="shrink-0 rounded-lg border border-slate-300 dark:border-slate-700 px-2.5 py-1.5 text-xs font-medium text-teal-800 dark:text-teal-200 hover:bg-teal-50 dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600">
              Сбросить пример
            </button>
          </div>

          <AddressSearch
            key={`${selectedCity}:${locationRevision}`}
            city={selectedCity}
            selectedLabel={locationLabel}
            suggestions={CITY_SUGGESTIONS[selectedCity] || CITY_SUGGESTIONS.moscow}
            onSelect={selectLocation}
            onDraftChange={(draft) => {
              setLocationDraft(draft);
              if (!draft) setError((message) => message === LOCATION_ERROR ? null : message);
            }}
          />
          <button type="button" onClick={onOpenMap} className="text-sm font-medium text-teal-800 underline underline-offset-4 dark:text-teal-300">
            Выбрать место на карте
          </button>

          {/* Rooms and Area */}
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="calc-rooms" className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                Комнат
              </label>
              <select
                id="calc-rooms"
                name="rooms"
                value={formData.rooms}
                onChange={(event) => setFormData({ ...formData, rooms: Number(event.target.value) })}
                className="w-full min-h-10 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 px-3 py-1.5 text-sm text-slate-900 dark:text-slate-100"
              >
                {ROOM_COUNTS.map((count) => (
                  <option key={count} value={count}>{count || 'Студия'}</option>
                ))}
              </select>
            </div>

            <div>
              <label htmlFor="calc-area" className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                Площадь общая, м²
              </label>
              <input
                id="calc-area"
                name="area_total"
                type="number"
                autoComplete="off"
                min="10"
                max="500"
                value={formData.area_total}
                onChange={(e) => {
                  const val = parseFloat(e.target.value) || 0;
                  setFormData({
                    ...formData,
                    area_total: val,
                    area_living: Math.round(val * 0.6 * 10) / 10,
                  });
                }}
                className="w-full min-h-10 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm font-mono tabular-nums text-slate-900 dark:text-white focus-visible:ring-2 focus-visible:ring-teal-600 font-semibold"
              />
            </div>
          </div>

          <button
            type="button"
            onClick={handleCalculate}
            disabled={loading}
            aria-busy={loading}
            className="w-full min-h-12 py-3 px-4 rounded-xl font-semibold text-white bg-teal-700 hover:bg-teal-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 focus-visible:ring-offset-2 flex items-center justify-center gap-2 transition-colors disabled:opacity-60"
          >
            {loading ? (
              <>
                <div aria-hidden="true" className="w-4 h-4 border-2 border-white/40 border-t-white rounded-full animate-spin" />
                <span>Считаем цену…</span>
              </>
            ) : (
              <>
                <Sparkles className="w-4 h-4" />
                <span>Оценить квартиру</span>
              </>
            )}
          </button>

          {error && (
            <div role="alert" className="p-3 rounded-lg bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-200 text-sm">
              {error}
            </div>
          )}

          <details className="group border-t border-slate-200 dark:border-slate-800 pt-3">
            <summary className="cursor-pointer list-none flex items-center justify-between text-sm font-semibold text-slate-700 dark:text-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 rounded-md">
              Дополнительные параметры
              <span className="text-teal-700 dark:text-teal-300 group-open:rotate-180 transition-transform">⌄</span>
            </summary>
            <div className="pt-4 space-y-5">
          {/* Floor, Total Floors, Year */}
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label htmlFor="calc-floor" className="block text-xs text-slate-500 dark:text-slate-400 mb-1">
                Этаж
              </label>
              <input
                id="calc-floor"
                type="number"
                min="1"
                max="100"
                value={formData.floor ?? ''}
                onChange={(e) =>
                  setFormData({ ...formData, floor: parseInt(e.target.value) || 1 })
                }
                className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900 dark:text-white"
              />
            </div>
            <div>
              <label htmlFor="calc-floors-total" className="block text-xs text-slate-500 dark:text-slate-400 mb-1">
                Всего этажей
              </label>
              <input
                id="calc-floors-total"
                type="number"
                min="1"
                max="100"
                value={formData.floors_total ?? ''}
                onChange={(e) =>
                  setFormData({ ...formData, floors_total: parseInt(e.target.value) || 1 })
                }
                className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900 dark:text-white"
              />
            </div>
            <div>
              <label htmlFor="calc-year" className="block text-xs text-slate-500 dark:text-slate-400 mb-1">
                Год постройки
              </label>
              <input
                id="calc-year"
                type="number"
                min="1900"
                max="2030"
                value={formData.building_year ?? ''}
                onChange={(e) =>
                  setFormData({ ...formData, building_year: parseInt(e.target.value) || 2015 })
                }
                className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900 dark:text-white"
              />
            </div>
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

          {/* Amenities switches */}
          <div>
            <span className="block text-xs font-semibold text-slate-600 dark:text-slate-300 uppercase tracking-wider mb-2">
              Удобства и инфраструктура дома
            </span>
            <div className="grid grid-cols-2 gap-2 text-xs">
              <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                <input
                  type="checkbox"
                  checked={formData.has_furniture}
                  onChange={(e) => setFormData({ ...formData, has_furniture: e.target.checked })}
                  className="rounded text-teal-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                />
                <span className="text-slate-700 dark:text-slate-300">Мебель</span>
              </label>

              <label className="flex items-center space-x-2 bg-slate-100 dark:bg-slate-800/40 p-2 rounded-lg cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-800">
                <input
                  type="checkbox"
                  checked={formData.has_appliances}
                  onChange={(e) => setFormData({ ...formData, has_appliances: e.target.checked })}
                  className="rounded text-teal-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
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
                  className="rounded text-teal-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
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
                  className="rounded text-teal-600 focus:ring-0 bg-slate-200 dark:bg-slate-700 border-slate-400 dark:border-slate-600"
                />
                <span className="text-slate-700 dark:text-slate-300">Лифты</span>
              </label>
            </div>
          </div>

          {/* Multimodal NLP Block: Semantic Tags & Listing Description */}
          <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-teal-600 dark:text-teal-400 uppercase tracking-wider flex items-center space-x-1.5">
                <FileText className="w-3.5 h-3.5" />
                <span>Семантические факторы (доменные правила)</span>
              </span>
              <button
                type="button"
                onClick={fillSampleDescription}
                className="inline-flex items-center space-x-1 text-[11px] font-medium text-teal-600 dark:text-teal-300 hover:underline"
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
                    onClick={() => toggleNlpTag(tag.id)}
                    className={`px-2 py-1 rounded-md text-[11px] font-medium border transition-colors ${
                      isSelected
                        ? tag.isDiscount
                          ? 'bg-rose-500/20 border-rose-500 text-rose-600 dark:text-rose-300'
                          : 'bg-emerald-500/20 border-emerald-500 text-emerald-700 dark:text-emerald-300'
                        : 'bg-slate-100 dark:bg-slate-800/70 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-400 hover:border-teal-400'
                    }`}
                  >
                    {tag.label}
                  </button>
                );
              })}
            </div>

            <div>
              <label htmlFor="calc-description" className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                Текст объявления (автоматическое извлечение скрытых признаков):
              </label>
              <textarea
                id="calc-description"
                rows={2}
                placeholder="Например: Панорамный вид на набережную, мастер-спальня с гардеробной, клубный дом..."
                value={formData.description || ''}
                onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-white placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-teal-500"
              />
            </div>
          </div>
            </div>
          </details>
        </div>

        {/* Right Area: Valuation Results & TreeSHAP breakdown */}
        <section aria-label="Результат оценки" aria-live="polite" aria-busy={loading} className="min-w-0 space-y-4">
          {!prediction || locationDraft ? (
            <div className="min-h-[220px] rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-5 sm:p-6 shadow-sm">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Результат оценки</h2>
              <p className="mt-8 font-mono tabular-nums text-4xl sm:text-5xl font-semibold tracking-tight text-slate-300 dark:text-slate-600" aria-hidden="true">— ₽</p>
              <p className="mt-3 max-w-lg text-sm leading-6 text-slate-600 dark:text-slate-400">
                Здесь появятся цена, ориентировочный диапазон и факторы оценки.
              </p>
            </div>
          ) : (
            <div className="space-y-6">
              {/* Main Price Card */}
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 sm:p-8 text-slate-900 dark:text-slate-100 shadow-sm">
                <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-5">
                  <div>
                    <h2 className="text-sm font-semibold text-slate-600 dark:text-slate-300">
                      Оценка предложения
                    </h2>
                    <div className="text-4xl sm:text-5xl font-bold text-teal-800 dark:text-teal-300 mt-2 tracking-tight font-mono tabular-nums">
                      {prediction.predicted_price.toLocaleString('ru-RU')} ₽
                    </div>
                    <div className="text-sm text-slate-600 dark:text-slate-300 mt-2 font-mono tabular-nums">
                      {prediction.predicted_price_per_m2.toLocaleString('ru-RU')} ₽ / м²
                    </div>
                  </div>

                  <div className="sm:max-w-[250px] border-t sm:border-t-0 sm:border-l border-slate-200 dark:border-slate-700 pt-4 sm:pt-0 sm:pl-5 text-xs space-y-1.5">
                    <span className="text-slate-700 dark:text-slate-200 block">
                      Ориентировочный диапазон
                    </span>
                    <span className="text-slate-500 dark:text-slate-400 block">
                      ±{(prediction.confidence_interval.relative_margin_pct ?? 18.5).toLocaleString('ru-RU')}% от оценки
                    </span>
                    <div className="font-semibold text-slate-900 dark:text-white font-mono tabular-nums text-sm">
                      {prediction.confidence_interval.lower_bound.toLocaleString('ru-RU')} ₽ —{' '}
                      {prediction.confidence_interval.upper_bound.toLocaleString('ru-RU')} ₽
                    </div>
                    {prediction.nlp_price_adjustment_rub !== undefined &&
                    prediction.nlp_price_adjustment_rub !== 0 ? (
                      <div
                        className={`text-[11px] font-mono tabular-nums font-semibold ${
                          prediction.nlp_price_adjustment_rub > 0
                            ? 'text-emerald-700 dark:text-emerald-300'
                            : 'text-rose-700 dark:text-rose-300'
                        }`}
                      >
                        Вклад признаков из описания:{' '}
                        {prediction.nlp_price_adjustment_rub > 0 ? '+' : ''}
                        {prediction.nlp_price_adjustment_rub.toLocaleString('ru-RU')} ₽
                      </div>
                    ) : null}
                  </div>
                </div>

                {/* Spatial metrics badge bar */}
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 mt-6 pt-5 border-t border-slate-200 dark:border-slate-800">
                  <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-800/70">
                    <span className="text-xs text-slate-500 dark:text-slate-400 block">До центра</span>
                    <span className="text-sm font-bold text-slate-900 dark:text-white font-mono tabular-nums">
                      {prediction.spatial_metrics.dist_center_km} км
                    </span>
                  </div>
                  {selectedCity !== 'saratov' && prediction.spatial_metrics.dist_metro_m >= 0 && <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-800/70">
                    <span className="text-xs text-slate-500 dark:text-slate-400 block">До метро</span>
                    <span className="text-sm font-bold text-slate-900 dark:text-white font-mono tabular-nums">
                      {prediction.spatial_metrics.dist_metro_m} м
                    </span>
                  </div>}
                  <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-800/70">
                    <span className="text-xs text-slate-500 dark:text-slate-400 block">Индекс среды</span>
                    <span className="text-sm font-bold text-teal-800 dark:text-teal-300 font-mono tabular-nums">
                      {prediction.spatial_metrics.urban_quality_index} / 100
                    </span>
                  </div>
                </div>
              </div>

              {/* TreeSHAP Explainability Card */}
              {explanation && (
                <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm">
                  <div className="flex items-center justify-between pb-4 border-b border-slate-200 dark:border-slate-800">
                    <div>
                      <h3 className="text-base font-bold text-slate-900 dark:text-white flex items-center space-x-2">
                        <span>Что повлияло на оценку</span>
                      </h3>
                      <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                        Базовый уровень модели:{' '}
                        <span className="font-semibold font-mono tabular-nums text-slate-800 dark:text-slate-200">
                          {explanation.base_value_rub.toLocaleString('ru-RU')} ₽
                        </span>
                      </p>
                    </div>
                  </div>

                  {/* Factor Contribution Bars */}
                  <div className="mt-4 space-y-3">
                    <div className="text-xs font-semibold text-slate-500 dark:text-slate-400 uppercase tracking-wider">
                      Три главных фактора
                    </div>

                    {explanation.shap_contributions.slice(0, 3).map((c, idx) => {
                      const isPositive = c.shap_value_rub > 0;
                      const isNlp = c.feature_name.startsWith('nlp_');
                      return (
                        <div key={idx} className="space-y-1">
                          <div className="flex items-center justify-between text-xs">
                            <span className="text-slate-700 dark:text-slate-300 font-medium flex items-center space-x-1.5">
                              {isPositive ? (
                                <TrendingUp className="w-3.5 h-3.5 text-emerald-500 dark:text-emerald-400 shrink-0" />
                              ) : (
                                <TrendingDown className="w-3.5 h-3.5 text-rose-500 dark:text-rose-400 shrink-0" />
                              )}
                              <span className={isNlp ? 'text-teal-600 dark:text-teal-300 font-semibold' : ''}>
                                {factorLabel(c)}
                              </span>
                            </span>
                            <span
                              className={`font-semibold font-mono tabular-nums ${
                                isPositive
                                  ? 'text-emerald-600 dark:text-emerald-400'
                                  : 'text-rose-600 dark:text-rose-400'
                              }`}
                            >
                              {isPositive ? '+' : ''}
                              {c.shap_value_rub.toLocaleString('ru-RU')} ₽
                            </span>
                          </div>

                          {/* Mini progress bar */}
                          <div className="w-full h-1.5 bg-slate-100 dark:bg-slate-800 rounded-full overflow-hidden flex">
                            {isPositive ? (
                              <div
                                className="bg-emerald-500 rounded-full h-full transition-[width] duration-300"
                                style={{
                                  width: `${Math.min(
                                    100,
                                    (Math.abs(c.shap_value_rub) / 25000000) * 100
                                  )}%`,
                                }}
                              />
                            ) : (
                              <div
                                className="bg-rose-500 rounded-full h-full ml-auto transition-[width] duration-300"
                                style={{
                                  width: `${Math.min(
                                    100,
                                    (Math.abs(c.shap_value_rub) / 25000000) * 100
                                  )}%`,
                                }}
                              />
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  {explanation.shap_contributions.length > 3 && (
                    <details className="mt-5 border-t border-slate-200 dark:border-slate-800 pt-3">
                      <summary className="cursor-pointer text-sm font-medium text-teal-700 dark:text-teal-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 rounded-md">
                        Показать все факторы ({explanation.shap_contributions.length})
                      </summary>
                      <div className="mt-3 divide-y divide-slate-100 dark:divide-slate-800">
                        {explanation.shap_contributions.slice(3).map((factor) => (
                          <div key={factor.feature_name} className="flex items-center justify-between gap-3 py-2 text-sm">
                            <span className="text-slate-600 dark:text-slate-300">{factorLabel(factor)}</span>
                            <span className={`shrink-0 font-mono tabular-nums ${factor.shap_value_rub >= 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-700 dark:text-rose-400'}`}>
                              {factor.shap_value_rub > 0 ? '+' : ''}{factor.shap_value_rub.toLocaleString('ru-RU')} ₽
                            </span>
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
