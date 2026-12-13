import React, { useEffect, useMemo, useState } from 'react';
import {
  Cpu,
  BarChart3,
  Award,
  CheckCircle,
  GitBranch,
  Layers,
  Globe,
} from 'lucide-react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  Cell,
} from 'recharts';
import { fetchModelInfo } from '../api';
import { CityModelSummary, ModelInfo, ModelMetricEntry, SliceMetricItem } from '../types';
import { useGeoEstate } from '../context/GeoEstateContext';

const CITY_DISPLAY_NAMES: Record<string, string> = {
  moscow: 'Москва',
  spb: 'Санкт-Петербург',
  saratov: 'Саратов',
};

const CITY_KEYS = ['moscow', 'spb', 'saratov'] as const;

const FEATURE_LABELS_RU: Record<string, string> = {
  latitude: 'Широта',
  longitude: 'Долгота',
  housing_grade: 'Класс жилья',
  area_total: 'Общая площадь (м²)',
  area_living: 'Жилая площадь (м²)',
  area_kitchen: 'Площадь кухни (м²)',
  rooms: 'Количество комнат',
  floor: 'Этаж',
  floors_total: 'Этажность дома',
  building_age: 'Возраст дома',
  building_year: 'Год постройки',
  dist_center_km: 'До центра (км)',
  h3_res8: 'Микрорайон',
  h3_res9: 'Квартал',
  ceiling_height: 'Высота потолка',
  count_healthcare_1000m: 'Медицинские объекты в радиусе 1 км',
  has_passenger_elevator: 'Пассажирский лифт',
  nlp_is_club_house: 'Упоминание клубного дома',
  dist_metro_m: 'До метро (м)',
  count_metro_1000m: 'Метро в радиусе 1 км',
  dist_school_m: 'До школы (м)',
  dist_schools_m: 'До школы (м)',
  count_schools_1000m: 'Школы в радиусе 1 км',
  dist_park_m: 'До парка (м)',
  dist_parks_m: 'До парка (м)',
  count_parks_1000m: 'Парки в радиусе 1 км',
  dist_mall_m: 'До ТЦ (м)',
  dist_malls_m: 'До ТЦ (м)',
  count_malls_1000m: 'ТЦ в радиусе 1 км',
  dist_clinic_m: 'До поликлиники (м)',
  dist_healthcare_m: 'До поликлиники (м)',
  count_clinics_1000m: 'Клиники в радиусе 1 км',
  urban_quality_index: 'Индекс среды Q(h)',
};

const MODEL_META_RU: Record<string, { label: string; features: string; highlight?: boolean }> = {
  Ridge_Baseline_Tabular: {
    label: 'Ridge Baseline',
    features: 'Табличные (линейная база)',
  },
  Ridge_Baseline: {
    label: 'Ridge Baseline',
    features: 'Табличные характеристики (линейная база)',
  },
  RandomForest_Tabular: {
    label: 'Random Forest',
    features: 'Табличные + радиус от центра',
  },
  Random_Forest: {
    label: 'Random Forest',
    features: 'Табличные + радиус от центра',
  },
  RandomForest: {
    label: 'Random Forest',
    features: 'Табличные + радиус от центра',
  },
  CatBoost_Tabular: {
    label: 'CatBoost Tabular',
    features: 'Только табличные характеристики',
  },
  LightGBM_Spatial_H3_OSM: {
    label: 'LightGBM Spatial + H3 + OSM + NLP',
    features: 'Tab + H3 + OSM + NLP (LightGBM)',
  },
  LightGBM: {
    label: 'LightGBM Multimodal',
    features: 'Полный вектор (Tab + H3 + OSM + NLP)',
  },
  LightGBM_Multimodal: {
    label: 'LightGBM Multimodal',
    features: 'Полный вектор (Tab + H3 + OSM + NLP)',
  },
  CatBoost_Spatial: {
    label: 'CatBoost Spatial + H3 + OSM',
    features: 'Табличные + H3 (res 8, 9) + OSM KDTree',
  },
  CatBoost_Quick: {
    label: 'CatBoost · быстрая оценка',
    features: 'Площадь, комнаты и расположение',
  },
  CatBoost_Spatial_H3_OSM: {
    label: 'CatBoost · подробная оценка',
    features: 'Характеристики квартиры, расположение и описание',
    highlight: true,
  },
  CatBoost_Multimodal: {
    label: 'CatBoost Multimodal + H3 + RuBERT (ВКР)',
    features: 'Полный вектор (Tab + H3 + OSM + NLP)',
    highlight: true,
  },
  CatBoost_Multimodal_NLP: {
    label: 'CatBoost Multimodal + H3 + RuBERT (ВКР)',
    features: 'Полный вектор (Tab + H3 + OSM + NLP)',
    highlight: true,
  },
};

const SLICE_LABELS_RU: Record<string, string> = {
  '0': 'Студии',
  studio: 'Студии',
  '1': '1-комн.',
  '2': '2-комн.',
  '3': '3-комн.',
  '3+': '3+ комн.',
  '4+': '4+ комн.',
  center: 'Центр (0-5 км)',
  middle: 'Срединный пояс (5-12 км)',
  periphery: 'Периферия (>12 км)',
  active: 'Активные',
  closed: 'Снятые объявления',
};

type SliceGroup = 'rooms' | 'belt' | 'lifecycle';

type ExtendedSliceErrorAnalysis = NonNullable<ModelInfo['slice_error_analysis']> & {
  by_lifecycle?: Record<string, SliceMetricItem>;
};

const FALLBACK_BENCHMARK_ROWS: Array<{
  key: string;
  label: string;
  features: string;
  metrics: ModelMetricEntry;
  highlight?: boolean;
}> = [
  {
    key: 'Ridge_Baseline_Tabular',
    label: 'Ridge Baseline',
    features: 'Табличные (линейная база)',
    metrics: { MAE_mean: 13565274, MAPE_mean_pct: 43.89, R2_mean: -0.2167, MAPE_ci95: [42.7, 45.12] },
  },
  {
    key: 'RandomForest_Tabular',
    label: 'Random Forest',
    features: 'Табличные + радиус от центра',
    metrics: { MAE_mean: 11207923, MAPE_mean_pct: 34.13, R2_mean: 0.5342, MAPE_ci95: [33.25, 35.04] },
  },
  {
    key: 'CatBoost_Tabular',
    label: 'CatBoost Tabular',
    features: 'Только табличные характеристики',
    metrics: { MAE_mean: 10719605, MAPE_mean_pct: 33.42, R2_mean: 0.5676, MAPE_ci95: [32.58, 34.29] },
  },
  {
    key: 'LightGBM_Spatial_H3_OSM',
    label: 'LightGBM Spatial + H3 + OSM + NLP',
    features: 'Tab + H3 + OSM + NLP (LightGBM)',
    metrics: { MAE_mean: 10958817, MAPE_mean_pct: 30.65, R2_mean: 0.5334, MAPE_ci95: [29.85, 31.46] },
  },
  {
    key: 'CatBoost_Spatial_H3_OSM',
    label: 'CatBoost Spatial + H3 + OSM + NLP (ВКР)',
    features: 'Tab + H3 (res 8, 9) + OSM + NLP (ВКР)',
    metrics: { MAE_mean: 10938607, MAPE_mean_pct: 30.11, R2_mean: 0.5353, MAPE_ci95: [29.32, 30.91] },
    highlight: true,
  },
];

const FALLBACK_TOP_FEATURES = [
  { name: 'Общая площадь (м²)', value: 30.3, category: 'Tab' },
  { name: 'До центра (км)', value: 11.95, category: 'Geo' },
  { name: 'Микрорайон', value: 6.47, category: 'H3' },
  { name: 'Возраст дома', value: 3.46, category: 'Tab' },
  { name: 'Метро в радиусе 1 км', value: 3.32, category: 'OSM' },
  { name: 'До парка (м)', value: 2.87, category: 'OSM' },
  { name: 'До поликлиники (м)', value: 2.75, category: 'OSM' },
  { name: 'До ТЦ (м)', value: 2.69, category: 'OSM' },
  { name: 'Индекс среды Q(h)', value: 2.24, category: 'H3' },
  { name: 'RuBERT NLP Emb #7', value: 2.12, category: 'NLP' },
];

const FALLBACK_SLICE_DATA: Array<{ slice: string; mape: number; count: number; group: SliceGroup }> = [
  { slice: 'Студии', mape: 24.82, count: 984, group: 'rooms' },
  { slice: '1-комн.', mape: 26.45, count: 2915, group: 'rooms' },
  { slice: '2-комн.', mape: 29.18, count: 3240, group: 'rooms' },
  { slice: '3+ комн.', mape: 34.72, count: 2938, group: 'rooms' },
  { slice: 'Периферия (>12 км)', mape: 26.12, count: 3567, group: 'belt' },
  { slice: 'Срединный пояс (5-12 км)', mape: 28.95, count: 4890, group: 'belt' },
  { slice: 'Центр (0-5 км)', mape: 35.4, count: 1620, group: 'belt' },
];

function inferFeatureCategory(rawName: string, provided?: string): string {
  if (provided) return provided;
  const lower = rawName.toLowerCase();
  if (lower.startsWith('nlp_') || lower.includes('rubert')) return 'NLP';
  if (lower.startsWith('h3_') || lower.includes('urban_quality')) return 'H3';
  if (
    lower.startsWith('dist_') ||
    lower.startsWith('count_') ||
    lower.includes('metro') ||
    lower.includes('school') ||
    lower.includes('park')
  ) {
    return lower === 'dist_center_km' ? 'Geo' : 'OSM';
  }
  return 'Tab';
}

function formatFeatureNameRu(rawName: string): string {
  if (FEATURE_LABELS_RU[rawName]) return FEATURE_LABELS_RU[rawName];
  const osm = rawName.match(/^osm_(metro|schools|parks|malls|healthcare)_(?:count_(\d+)m|fifth_m)$/);
  if (osm) {
    const categories: Record<string, string> = {
      metro: 'Метро', schools: 'Школы', parks: 'Парки', malls: 'ТЦ', healthcare: 'Медучреждения',
    };
    return categories[osm[1]] + (osm[2] ? ` в радиусе ${osm[2]} м` : ' — до 5-го объекта');
  }
  if (rawName.startsWith('nlp_rubert_svd_') || rawName.startsWith('rubert_svd_')) {
    const idx = rawName.split('_').pop();
    return `Семантический признак ${idx}`;
  }
  return rawName.replace(/_/g, ' ');
}

function pickPrimaryMetric(metrics?: Record<string, ModelMetricEntry>): ModelMetricEntry | null {
  if (!metrics) return null;
  const preferred = [
    'CatBoost_Multimodal_NLP',
    'CatBoost_Multimodal',
    'CatBoost_Spatial_H3_OSM',
    'CatBoost_Spatial',
    'CatBoost',
  ];
  for (const key of preferred) {
    if (metrics[key]) return metrics[key];
  }
  const entries = Object.entries(metrics).filter(([k]) => !k.toLowerCase().includes('lightgbm'));
  return entries.length > 0 ? entries[0][1] : null;
}

function pickLightGbmMetric(citySummary: CityModelSummary): ModelMetricEntry | null {
  if (citySummary.lightgbm_comparison) return citySummary.lightgbm_comparison;
  if (!citySummary.metrics) return null;
  for (const [k, v] of Object.entries(citySummary.metrics)) {
    if (k.toLowerCase().includes('lightgbm') || k.toLowerCase().includes('lgbm')) {
      return v;
    }
  }
  return null;
}

export const AboutThesis: React.FC = () => {
  const { state, meta, actions } = useGeoEstate();
  const selectedAboutCity = state.selectedCity;
  const setSelectedAboutCity = actions.setSelectedCity;
  const [modelInfo, setModelInfo] = useState<ModelInfo | null>(meta.modelInfo);

  useEffect(() => {
    let cancelled = false;
    fetchModelInfo(selectedAboutCity)
      .then((info) => {
        if (!cancelled) setModelInfo(info);
      })
      .catch(() => {
        // Fallback to context modelInfo or offline demo data
      });
    return () => {
      cancelled = true;
    };
  }, [selectedAboutCity]);

  const activeCityData = useMemo<CityModelSummary | null>(() => {
    if (!modelInfo) return null;
    if (modelInfo.cities && modelInfo.cities[selectedAboutCity]) {
      return modelInfo.cities[selectedAboutCity];
    }
    if (modelInfo.trained_city === selectedAboutCity || !modelInfo.cities) {
      return {
        trained_city: modelInfo.trained_city,
        model_type: modelInfo.model_type,
        n_train_samples: modelInfo.n_train_samples,
        features_count: modelInfo.features_count,
        metrics: modelInfo.metrics,
        top_features: modelInfo.top_features,
        slice_error_analysis: modelInfo.slice_error_analysis,
        nlp_total_importance_pct: modelInfo.nlp_total_importance_pct,
      };
    }
    return null;
  }, [modelInfo, selectedAboutCity]);

  const benchmarkRows = useMemo(() => {
    const metricsObj = activeCityData?.metrics ?? modelInfo?.metrics;
    if (metricsObj && Object.keys(metricsObj).length > 0) {
      return Object.entries(metricsObj).map(([key, entry]) => {
        const metaInfo = MODEL_META_RU[key];
        const isHighlight =
          metaInfo?.highlight ||
          key.toLowerCase().includes('multimodal') ||
          key === Object.keys(metricsObj)[Object.keys(metricsObj).length - 1];
        return {
          key,
          label: metaInfo?.label ?? key.replace(/_/g, ' '),
          features: entry.features_label ?? metaInfo?.features ?? 'Набор признаков модели',
          metrics: entry,
          highlight: isHighlight,
        };
      });
    }
    return FALLBACK_BENCHMARK_ROWS;
  }, [activeCityData, modelInfo]);

  const topFeaturesData = useMemo(() => {
    const rawFeatures = activeCityData?.top_features ?? modelInfo?.top_features;
    if (rawFeatures && rawFeatures.length > 0) {
      return rawFeatures.slice(0, 12).map((item) => ({
        name: formatFeatureNameRu(item.feature),
        value: Number(item.importance),
        category: inferFeatureCategory(item.feature, item.category),
      }));
    }
    return FALLBACK_TOP_FEATURES;
  }, [activeCityData, modelInfo]);

  const sliceChartData = useMemo(() => {
    const sliceObj = (activeCityData?.slice_error_analysis ??
      modelInfo?.slice_error_analysis) as ExtendedSliceErrorAnalysis | undefined;
    if (sliceObj) {
      const rows: Array<{ slice: string; mape: number; count: number; group: SliceGroup }> = [];
      if (sliceObj.by_rooms) {
        for (const [k, v] of Object.entries(sliceObj.by_rooms)) {
          rows.push({
            slice: SLICE_LABELS_RU[k] ?? k,
            mape: Number(v.MAPE_pct),
            count: Number(v.count),
            group: 'rooms',
          });
        }
      }
      if (sliceObj.by_distance_belt) {
        for (const [k, v] of Object.entries(sliceObj.by_distance_belt)) {
          rows.push({
            slice: SLICE_LABELS_RU[k] ?? k,
            mape: Number(v.MAPE_pct),
            count: Number(v.count),
            group: 'belt',
          });
        }
      }
      if (sliceObj.by_lifecycle) {
        for (const [k, v] of Object.entries(sliceObj.by_lifecycle)) {
          rows.push({
            slice: SLICE_LABELS_RU[k] ?? k,
            mape: Number(v.MAPE_pct),
            count: Number(v.count),
            group: 'lifecycle',
          });
        }
      }
      if (rows.length > 0) return rows;
    }
    return FALLBACK_SLICE_DATA;
  }, [activeCityData, modelInfo]);

  const activeSampleCount = activeCityData?.n_train_samples ?? modelInfo?.n_train_samples;
  const activeFeaturesCount = activeCityData?.features_count ?? modelInfo?.features_count;
  const nlpImportancePct =
    activeCityData?.nlp_total_importance_pct ?? modelInfo?.nlp_total_importance_pct;
  const activePrimaryMetric = activeCityData
    ? pickPrimaryMetric(activeCityData.metrics)
    : benchmarkRows.find((row) => row.key === 'CatBoost_Spatial_H3_OSM')?.metrics ?? null;
  const cityEntries = modelInfo?.cities ? Object.entries(modelInfo.cities) : [];

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-8">
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-slate-900 dark:text-white tracking-tight">Методика и качество</h1>
          <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">Сравните результаты проверки моделей для выбранного города.</p>
        </div>
      </div>

      <section className="grid grid-cols-2 lg:grid-cols-4 gap-3" aria-label="Метрики модели">
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
          <p className="text-xs text-slate-500 dark:text-slate-400">Объём выборки</p>
          <p className="mt-2 text-xl sm:text-2xl font-semibold font-mono tabular-nums text-slate-900 dark:text-white">{activeSampleCount?.toLocaleString('ru-RU') ?? '—'}</p>
          <p className="mt-1 text-xs text-slate-500">{CITY_DISPLAY_NAMES[selectedAboutCity]}</p>
        </div>
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
          <p className="text-xs text-slate-500 dark:text-slate-400">Средняя ошибка MAPE</p>
          <p className="mt-2 text-xl sm:text-2xl font-semibold font-mono tabular-nums text-[#0071eb] dark:text-brand-300">{activePrimaryMetric ? `${activePrimaryMetric.MAPE_mean_pct.toFixed(2)}%` : '—'}</p>
          <p className="mt-1 text-xs text-slate-500">пространственная CV</p>
        </div>
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
          <p className="text-xs text-slate-500 dark:text-slate-400">Средняя ошибка в рублях</p>
          <p className="mt-2 text-xl sm:text-2xl font-semibold font-mono tabular-nums text-slate-900 dark:text-white">{activePrimaryMetric ? `${Math.round(activePrimaryMetric.MAE_mean).toLocaleString('ru-RU')} ₽` : '—'}</p>
          <p className="mt-1 text-xs text-slate-500">MAE модели CatBoost</p>
        </div>
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
          <p className="text-xs text-slate-500 dark:text-slate-400">Коэффициент R²</p>
          <p className="mt-2 text-xl sm:text-2xl font-semibold font-mono tabular-nums text-slate-900 dark:text-white">{activePrimaryMetric?.R2_mean.toFixed(4) ?? '—'}</p>
          <p className="mt-1 text-xs text-slate-500">среднее по фолдам</p>
        </div>
      </section>
      <p className="text-xs text-slate-500 dark:text-slate-400 -mt-2">
        Для подробной оценки две модели с равными весами прогнозируют логарифм цены за м². Для быстрой оценки достаточно адреса, площади и числа комнат. В обоих случаях итоговая цена учитывает площадь. Ошибка рассчитана по пяти пространственным разбиениям H3 Res 6. Средние значения дают одинаковый вес каждому разбиению, интервалы рассчитаны по всем контрольным объявлениям.
      </p>

      {/* Scientific Novelty & Goals */}
      <div className="hidden">
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
          <div className="flex items-center space-x-3 text-brand-600 dark:text-brand-400">
            <Award className="w-5 h-5" />
            <h2 className="text-lg font-bold text-slate-900 dark:text-white">Научная новизна</h2>
          </div>
          <ul className="space-y-3 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-emerald-500 dark:text-emerald-400 shrink-0 mt-0.5" />
              <span>
                <b>Мультимодальный синтез признаков (Tabular + H3/OSM + NLP):</b> В актуальном инференсе используются 17 доменных NLP-индикаторов, извлечённых регулярными правилами из текста карточки.
                {nlpImportancePct != null ? (
                  <>
                    {' '}(суммарная важность NLP-признаков модели — <b>{nlpImportancePct.toFixed(2)}%</b>).
                  </>
                ) : (
                  '.'
                )}
                {' '}Отдельно в пилотном офлайн-эксперименте проверялись эмбеддинги <code className="font-mono">cointegrated/rubert-tiny2</code>; они не рассчитываются в API-инференсе.
              </span>
            </li>
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-emerald-500 dark:text-emerald-400 shrink-0 mt-0.5" />
              <span>
                <b>Spatial Block Cross-Validation без утечек:</b> Блочная валидация по родительским гексагонам H3 со строгим порядком фичеризации исключает завышение метрик из-за пространственной автокорреляции.
              </span>
            </li>
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-emerald-500 dark:text-emerald-400 shrink-0 mt-0.5" />
              <span>
                <b>Интерпретируемость ценообразования (XAI / TreeSHAP):</b> Аддитивная декомпозиция вклада каждого табличного, гео-пространственного и семантического фактора в рублях.
              </span>
            </li>
          </ul>
        </div>

        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
          <div className="flex items-center space-x-3 text-brand-600 dark:text-brand-400">
            <Cpu className="w-5 h-5" />
            <h2 className="text-lg font-bold text-slate-900 dark:text-white">Практическая ценность</h2>
          </div>
          <ul className="space-y-3 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-brand-500 dark:text-brand-400 shrink-0 mt-0.5" />
              <span>
                <b>Масштабный мульти-источниковый сбор и жизненный цикл:</b> Распределенный парсер с нормализацией атрибутов, историей цен (<code className="font-mono">price_history</code>) и сохранением архивных сделок без потери данных.
              </span>
            </li>
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-brand-500 dark:text-brand-400 shrink-0 mt-0.5" />
              <span>
                <b>Радар ценовых отклонений и доля архивных карточек в H3:</b> Поиск объявлений с заметным расхождением цены и оценки модели; карта показывает долю карточек, снятых с публикации, а не подтверждённые сделки.
              </span>
            </li>
            <li className="flex items-start space-x-2">
              <CheckCircle className="w-4 h-4 text-brand-500 dark:text-brand-400 shrink-0 mt-0.5" />
              <span>
                <b>Высокопроизводительное OLAP-хранилище и Airflow-оркестрация:</b> Колоночная СУБД ClickHouse (<code className="font-mono">ReplacingMergeTree</code>), автоконтроль дрейфа PSI/KS и регулярное дообучение по 3 городам.
              </span>
            </li>
          </ul>
        </div>
      </div>

      {/* Multi-City Comparison Summary (when API provides cities map) */}
      {cityEntries.length > 0 && (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div className="flex items-center space-x-3 text-brand-600 dark:text-brand-400">
              <Globe className="w-5 h-5" />
              <h2 className="text-lg font-bold text-slate-900 dark:text-white">
                Сравнительная сводка моделей по 3 целевым городам
              </h2>
            </div>
            <span className="text-[11px] font-mono px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
              Данные из API /api/v1/model-info
            </span>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-100 dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400 uppercase tracking-wider font-semibold">
                  <th className="py-3 px-4">Город</th>
                  <th className="py-3 px-4 text-right">Обучающая выборка</th>
                  <th className="py-3 px-4 text-right">Признаков</th>
                  <th className="py-3 px-4 text-right">CatBoost MAE (₽)</th>
                  <th className="py-3 px-4 text-right">CatBoost MAPE (%)</th>
                  <th className="py-3 px-4 text-right">CatBoost R²</th>
                  <th className="py-3 px-4 text-right">LightGBM MAPE (%)</th>
                  <th className="py-3 px-4 text-right">LightGBM R²</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800 font-medium">
                {cityEntries.map(([cityKey, summary]) => {
                  const primary = pickPrimaryMetric(summary.metrics);
                  const lgbm = pickLightGbmMetric(summary);
                  const isCurrent = selectedAboutCity === cityKey;
                  return (
                    <tr
                      key={cityKey}
                      onClick={() => setSelectedAboutCity(cityKey)}
                      className={`cursor-pointer transition-colors ${
                        isCurrent
                          ? 'bg-brand-50/80 dark:bg-brand-950/40'
                          : 'hover:bg-slate-50 dark:hover:bg-slate-800/40'
                      }`}
                    >
                      <td className="py-3 px-4 font-bold text-slate-900 dark:text-white">
                        {CITY_DISPLAY_NAMES[cityKey] || cityKey}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">
                        {summary.n_train_samples.toLocaleString('ru-RU')}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-500 dark:text-slate-400">
                        {summary.features_count ?? modelInfo?.features_count ?? '—'}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                        {primary ? Math.round(primary.MAE_mean).toLocaleString('ru-RU') : '—'}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums font-bold text-emerald-600 dark:text-emerald-400">
                        {primary ? `${primary.MAPE_mean_pct.toFixed(2)}%` : '—'}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums font-bold text-brand-600 dark:text-brand-300">
                        {primary ? primary.R2_mean.toFixed(4) : '—'}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums text-amber-600 dark:text-amber-300">
                        {lgbm ? `${lgbm.MAPE_mean_pct.toFixed(2)}%` : '—'}
                      </td>
                      <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                        {lgbm ? lgbm.R2_mean.toFixed(4) : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Model Benchmark Results Table */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center space-x-3 text-brand-600 dark:text-brand-400">
            <BarChart3 className="w-5 h-5" />
            <h2 className="text-lg font-bold text-slate-900 dark:text-white">
              Экспериментальные результаты валидации (Spatial Block CV)
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex bg-slate-100 dark:bg-slate-800 p-1 rounded-lg border border-slate-200 dark:border-slate-700 text-xs">
              {CITY_KEYS.map((c) => (
                <button
                  key={c}
                  type="button"
                  aria-pressed={selectedAboutCity === c} onClick={() => setSelectedAboutCity(c)}
                  className={`px-2.5 py-1 rounded font-semibold transition-colors ${
                    selectedAboutCity === c
                      ? 'bg-brand-700 text-white'
                      : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  {CITY_DISPLAY_NAMES[c]}
                </button>
              ))}
            </div>

            {modelInfo ? (
              <span className="text-[11px] font-mono tabular-nums px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
                API: {activeSampleCount?.toLocaleString('ru-RU') ?? '—'} лотов, {activeFeaturesCount ?? '—'} фичей
              </span>
            ) : (
              <span className="text-[11px] font-mono px-2.5 py-1 rounded-full bg-amber-500/10 text-amber-600 dark:text-amber-300 border border-amber-500/20">
                Офлайн-демо (нет связи с API)
              </span>
            )}
          </div>
        </div>

        <p className="text-xs text-slate-500 dark:text-slate-400">
          Сравнение алгоритмов для города <b>{CITY_DISPLAY_NAMES[selectedAboutCity] || selectedAboutCity}</b>{' '}
          {activeSampleCount
            ? `(${activeSampleCount.toLocaleString('ru-RU')} валидных объектов)`
            : ''}{' '}
          на 5-фолдовой пространственной блочной кросс-валидации по родительским гексагонам H3 Res 6:
        </p>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-slate-100 dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400 uppercase tracking-wider font-semibold">
                <th className="py-3 px-4">Модель</th>
                <th className="py-3 px-4">Набор признаков</th>
                <th className="py-3 px-4 text-right">MAE (₽)</th>
                <th className="py-3 px-4 text-right">MAPE (%)</th>
                <th className="py-3 px-4 text-right">95% Bootstrap CI</th>
                <th className="py-3 px-4 text-right">R²</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800 font-medium">
              {benchmarkRows.map((row) => (
                <tr
                  key={row.key}
                  className={
                    row.highlight
                      ? 'bg-brand-50/80 dark:bg-brand-950/40 border-l-4 border-brand-500'
                      : 'hover:bg-slate-50 dark:hover:bg-slate-800/40'
                  }
                >
                  <td
                    className={`py-3 px-4 font-semibold ${
                      row.highlight
                        ? 'font-bold text-brand-700 dark:text-brand-300'
                        : 'text-slate-700 dark:text-slate-300'
                    }`}
                  >
                    {row.label}
                  </td>
                  <td
                    className={`py-3 px-4 ${
                      row.highlight
                        ? 'text-brand-900 dark:text-brand-200'
                        : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {row.features}
                  </td>
                  <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                    {Math.round(row.metrics.MAE_mean).toLocaleString('ru-RU')}
                  </td>
                  <td
                    className={`py-3 px-4 text-right font-mono tabular-nums font-bold ${
                      row.highlight
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-slate-700 dark:text-slate-300'
                    }`}
                  >
                    {row.metrics.MAPE_mean_pct.toFixed(2)}%
                  </td>
                  <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-500 dark:text-slate-400">
                    {row.metrics.MAPE_ci95
                      ? `[${row.metrics.MAPE_ci95[0].toFixed(2)}%, ${row.metrics.MAPE_ci95[1].toFixed(2)}%]`
                      : '—'}
                  </td>
                  <td
                    className={`py-3 px-4 text-right font-mono tabular-nums font-bold ${
                      row.metrics.R2_mean < 0
                        ? 'text-rose-500 dark:text-rose-400'
                        : row.highlight
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-slate-700 dark:text-slate-300'
                    }`}
                  >
                    {row.metrics.R2_mean.toFixed(4)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Interactive Recharts Section: Feature Importance & Slice Error Analysis */}
      <div className="grid grid-cols-1 gap-6">
        <div className="min-w-0 overflow-hidden bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center space-x-2 text-brand-600 dark:text-brand-400">
              <Layers className="w-5 h-5" />
              <h2 className="text-lg font-bold text-slate-900 dark:text-white">
                Вклад данных в оценку ({CITY_DISPLAY_NAMES[selectedAboutCity] || selectedAboutCity})
              </h2>
            </div>
            {nlpImportancePct != null && (
              <span className="text-xs font-mono tabular-nums text-slate-500">
                Суммарный вклад NLP-контура: {nlpImportancePct.toFixed(2)}%
              </span>
            )}
          </div>

          <p className="text-xs text-slate-500 dark:text-slate-400">
            H3 — районная ячейка на карте; OSM — инфраструктура вокруг адреса; NLP — признаки из текста объявления.
          </p>

          <div role="group" aria-label="График вклада признаков" className="h-80 w-full min-w-0 overflow-hidden">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={topFeaturesData}
                layout="vertical"
                margin={{ top: 5, right: 12, left: 0, bottom: 5 }}
              >
                <XAxis type="number" unit="%" tick={{ fontSize: 11, fill: 'var(--chart-tick)' }} />
                <YAxis
                  type="category"
                  dataKey="name"
                  tick={{ fontSize: 11, fill: 'var(--chart-tick)' }}
                  width={132}
                />
                <Tooltip
                  formatter={(value: any) => [`${Number(value).toFixed(2)}%`, 'Важность признака']}
                  allowEscapeViewBox={{ x: false, y: false }}
                  wrapperStyle={{ maxWidth: 'min(220px, calc(100vw - 32px))' }}
                  labelStyle={{ color: '#f8fafc', fontWeight: 600, whiteSpace: 'normal', overflowWrap: 'anywhere' }}
                  itemStyle={{ color: '#e2e8f0' }}
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    borderRadius: '10px',
                    color: '#f8fafc',
                    fontSize: '12px',
                    whiteSpace: 'normal',
                    overflowWrap: 'anywhere',
                  }}
                />
                <Bar dataKey="value" radius={[0, 6, 6, 0]} isAnimationActive={false}>
                  {topFeaturesData.map((entry, index) => {
                    const color =
                      entry.category === 'NLP'
                        ? '#0071eb'
                        : entry.category === 'H3'
                        ? '#64748b'
                        : entry.category === 'OSM'
                        ? '#94a3b8'
                        : '#cbd5e1';
                    return <Cell key={`cell-${index}`} fill={color} />;
                  })}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <details className="border-t border-slate-200 pt-3 text-sm dark:border-slate-800">
            <summary className="cursor-pointer font-medium text-brand-800 dark:text-brand-300">
              Показать вклад признаков списком
            </summary>
            <dl className="mt-2 divide-y divide-slate-100 dark:divide-slate-800">
              {topFeaturesData.map(({ name, value }, index) => (
                <div key={`${name}-${index}`} className="flex items-start justify-between gap-3 py-1.5">
                  <dt>{name}</dt>
                  <dd className="shrink-0 font-mono tabular-nums">
                    {value.toLocaleString('ru-RU', { maximumFractionDigits: 2 })}%
                  </dd>
                </div>
              ))}
            </dl>
          </details>
        </div>

        <div className="min-w-0 overflow-hidden bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center space-x-2 text-brand-600 dark:text-brand-400">
              <BarChart3 className="w-5 h-5" />
              <h2 className="text-lg font-bold text-slate-900 dark:text-white">
                Ошибка оценки по группам квартир (MAPE)
              </h2>
            </div>
            <span className="text-xs text-slate-500">
              {sliceChartData.some((r) => r.group === 'lifecycle')
                ? 'По числу комнат, удалённости и статусу объявления'
                : 'По комнатности и радиальным поясам'}{' '}
              ({CITY_DISPLAY_NAMES[selectedAboutCity] || selectedAboutCity})
            </span>
          </div>

          <p className="text-xs text-slate-500 dark:text-slate-400">
            MAPE — средняя абсолютная процентная ошибка. Меньшее значение означает меньшую ошибку.
          </p>

          <div role="group" aria-label="График процента ошибки по сегментам" className="h-72 w-full min-w-0 overflow-hidden">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={sliceChartData}
                margin={{ top: 10, right: 20, left: 10, bottom: 28 }}
              >
                <XAxis
                  dataKey="slice"
                  interval={0}
                  angle={-15}
                  textAnchor="end"
                  height={50}
                  tick={{ fontSize: 10, fill: 'var(--chart-tick)' }}
                />
                <YAxis unit="%" tick={{ fontSize: 11, fill: 'var(--chart-tick)' }} domain={[0, 'auto']} />
                <Tooltip
                  formatter={(value: any, _name: any, item: any) => [
                    `${Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 2 })}% · объявлений: ${item?.payload?.count ?? '—'}`,
                    'Ошибка MAPE',
                  ]}
                  allowEscapeViewBox={{ x: false, y: false }}
                  wrapperStyle={{ maxWidth: 'min(220px, calc(100vw - 32px))' }}
                  labelStyle={{ color: '#f8fafc', fontWeight: 600, whiteSpace: 'normal', overflowWrap: 'anywhere' }}
                  itemStyle={{ color: '#e2e8f0' }}
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    borderRadius: '10px',
                    color: '#f8fafc',
                    fontSize: '12px',
                    whiteSpace: 'normal',
                    overflowWrap: 'anywhere',
                  }}
                />
                <Bar dataKey="mape" radius={[6, 6, 0, 0]} isAnimationActive={false}>
                  {sliceChartData.map((entry, index) => {
                    const color =
                      entry.group === 'lifecycle'
                        ? '#0071eb'
                        : '#829b90';
                    return <Cell key={`slice-cell-${index}`} fill={color} />;
                  })}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <details className="border-t border-slate-200 pt-3 text-sm dark:border-slate-800">
            <summary className="cursor-pointer font-medium text-brand-800 dark:text-brand-300">
              Показать ошибку по группам списком
            </summary>
            <dl className="mt-2 divide-y divide-slate-100 dark:divide-slate-800">
              {sliceChartData.map(({ slice, mape, count }, index) => (
                <div key={`${slice}-${index}`} className="flex items-start justify-between gap-3 py-1.5">
                  <dt>{slice}</dt>
                  <dd className="shrink-0 text-right">
                    <span className="font-mono tabular-nums">
                      {mape.toLocaleString('ru-RU', { maximumFractionDigits: 2 })}%
                    </span>
                    <span className="block text-xs text-slate-600 dark:text-slate-400">{count.toLocaleString('ru-RU')} объявл.</span>
                  </dd>
                </div>
              ))}
            </dl>
          </details>
        </div>
      </div>

      {/* System Architecture */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-sm space-y-4">
        <div className="flex items-center space-x-3 text-brand-600 dark:text-brand-400">
          <GitBranch className="w-5 h-5" />
          <h2 className="text-lg font-bold text-slate-900 dark:text-white">Архитектурный конвейер системы</h2>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 pt-2 text-xs">
          <div className="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <span className="font-mono text-brand-500 dark:text-brand-400 font-bold text-[10px]">01 / СБОР И ТРЕКИНГ</span>
            <p className="font-bold text-slate-900 dark:text-white">Парсеры и актуальность</p>
            <p className="text-slate-500 dark:text-slate-400 text-[11px]">
              Headless Chromium, контроль актуальности и архив объявлений, снятых с публикации.
            </p>
          </div>

          <div className="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <span className="font-mono text-sky-500 dark:text-sky-400 font-bold text-[10px]">02 / ОБОГАЩЕНИЕ</span>
            <p className="font-bold text-slate-900 dark:text-white">OSM + Uber H3 + NLP</p>
            <p className="text-slate-500 dark:text-slate-400 text-[11px]">
              Overpass API, Scipy KDTree, индексы H3 res 8 и 9, доля архивных карточек и 17 NLP-индикаторов по доменным правилам. RuBERT-tiny2 исследовался отдельно в офлайн-пилоте.
            </p>
          </div>

          <div className="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <span className="font-mono text-amber-500 dark:text-amber-400 font-bold text-[10px]">03 / OLAP &amp; AIRFLOW</span>
            <p className="font-bold text-slate-900 dark:text-white">ClickHouse + DAG</p>
            <p className="text-slate-500 dark:text-slate-400 text-[11px]">
              ReplacingMergeTree, таблица <code className="font-mono">price_history</code>, Airflow TaskGroup и PSI/KS-дрейф.
            </p>
          </div>

          <div className="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <span className="font-mono text-emerald-500 dark:text-emerald-400 font-bold text-[10px]">04 / ИНФЕРЕНС &amp; ML</span>
            <p className="font-bold text-slate-900 dark:text-white">FastAPI + CatBoost / LGBM</p>
            <p className="text-slate-500 dark:text-slate-400 text-[11px]">
              Per-city модели для 3 городов, TreeSHAP XAI, живая перепроверка лотов.
            </p>
          </div>

          <div className="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <span className="font-mono text-emerald-500 dark:text-emerald-400 font-bold text-[10px]">05 / ИНТЕРФЕЙС</span>
            <p className="font-bold text-slate-900 dark:text-white">React 19 + Tailwind</p>
            <p className="text-slate-500 dark:text-slate-400 text-[11px]">
              Leaflet H3-атлас со срезами и долей архивных карточек, XAI-калькулятор, радар ценовых отклонений с историей цен.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};
