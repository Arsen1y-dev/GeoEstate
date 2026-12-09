import React, { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import { RefreshCw, Calculator, SlidersHorizontal, ChevronDown } from 'lucide-react';
import { fetchH3Layers } from '../api';
import { H3Feature, H3FeatureProperties, H3LayerResult, H3SliceType } from '../types';

type MetricType = 'price' | 'urban_quality' | 'density' | 'liquidity';

const CITY_MAP_VIEW: Record<string, { center: [number, number]; zoom: number }> = {
  moscow: { center: [55.751244, 37.618423], zoom: 10 },
  spb: { center: [59.93428, 30.335099], zoom: 11 },
  saratov: { center: [51.533557, 46.034257], zoom: 12 },
};

const SLICE_LABELS: Record<H3SliceType, string> = {
  all: 'Все (рынок)',
  active: 'Только активные',
  closed: 'Архив снятых',
};

function getMedianPrice(p: H3FeatureProperties): number {
  return p.median_price_per_m2 ?? p.price_per_m2_median ?? 0;
}

function getMeanPrice(p: H3FeatureProperties): number {
  return p.mean_price_per_m2 ?? p.price_per_m2_mean ?? 0;
}

function getUrbanQuality(p: H3FeatureProperties): number {
  return p.urban_quality_index ?? p.urban_quality_index_mean ?? 0;
}

function getLiquidityPct(p: H3FeatureProperties): number {
  if (p.liquidity_pct !== undefined && p.liquidity_pct !== null) {
    return p.liquidity_pct;
  }
  const active = p.active_count ?? 0;
  const closed = p.closed_count ?? 0;
  const total = active + closed;
  if (total > 0) {
    return (closed / total) * 100;
  }
  return 0;
}

interface H3MapProps {
  selectedCity: string;
  onEvaluateHexagon?: (lat: number, lon: number, h3Index: string) => void;
}

export const H3Map: React.FC<H3MapProps> = ({ selectedCity, onEvaluateHexagon }) => {
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const mapInstanceRef = useRef<L.Map | null>(null);
  const geoJsonLayerRef = useRef<L.GeoJSON | null>(null);

  const [resolution, setResolution] = useState<number>(8);
  const [metric, setMetric] = useState<MetricType>('price');
  const [slice, setSlice] = useState<H3SliceType>('all');
  const [minListings, setMinListings] = useState<number>(1);
  const [loading, setLoading] = useState<boolean>(true);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const [layerData, setLayerData] = useState<H3LayerResult | null>(null);
  const [selectedHex, setSelectedHex] = useState<H3Feature | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadId = useRef(0);
  const scaleLabel = resolution === 9 ? 'По кварталам · около 170 м' : 'По районам · около 460 м';

  const loadData = async (res: number, minList: number, city: string, dataSlice: H3SliceType) => {
    const request = ++loadId.current;
    setLoading(true);
    setError(null);
    setSelectedHex(null);
    try {
      const data = await fetchH3Layers(res, minList, city, dataSlice);
      if (request !== loadId.current) return;
      setLayerData(data);
    } catch {
      if (request !== loadId.current) return;
      setLayerData(null);
      setError('Проверьте соединение и обновите карту.');
    } finally {
      if (request === loadId.current) setLoading(false);
    }
  };

  useEffect(() => {
    loadData(resolution, minListings, selectedCity, slice);
  }, [resolution, minListings, selectedCity, slice]);

  // Close Hexagon Inspector on Escape key (/web-design-guidelines)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setSelectedHex(null);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const getColor = (value: number, min: number, max: number, type: MetricType): string => {
    if (type === 'liquidity') {
      const pct = Math.max(0, Math.min(100, value));
      if (pct < 20) return '#10b981';
      if (pct < 45) return '#eab308';
      if (pct < 70) return '#f59e0b';
      return '#f43f5e';
    }

    if (max <= min) return '#16776d';
    const norm = Math.max(0, Math.min(1, (value - min) / (max - min)));

    if (type === 'price') {
      if (norm < 0.2) return '#c9e2d9';
      if (norm < 0.4) return '#76b5a0';
      if (norm < 0.6) return '#b7bd7a';
      if (norm < 0.8) return '#d9a95d';
      return '#bd684d';
    } else if (type === 'urban_quality') {
      if (norm < 0.25) return '#d6e5df';
      if (norm < 0.5) return '#a9cec0';
      if (norm < 0.75) return '#6da991';
      return '#277c6c';
    } else {
      if (norm < 0.2) return '#dae6e1';
      if (norm < 0.4) return '#a8c9bc';
      if (norm < 0.7) return '#679b88';
      return '#23695d';
    }
  };

  // Initialize Map
  useEffect(() => {
    if (!mapContainerRef.current) return;

    if (!mapInstanceRef.current) {
      const view = CITY_MAP_VIEW[selectedCity] || CITY_MAP_VIEW.moscow;
      const map = L.map(mapContainerRef.current, {
        center: view.center,
        zoom: view.zoom,
        minZoom: 8,
        maxZoom: 16,
      });

      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        className: 'geoestate-basemap',
        referrerPolicy: 'strict-origin-when-cross-origin',
        maxZoom: 19,
      }).addTo(map);

      mapInstanceRef.current = map;
    }

    return () => {
      if (mapInstanceRef.current) {
        mapInstanceRef.current.remove();
        mapInstanceRef.current = null;
      }
    };
  }, []);

  // Fly to city when selectedCity changes
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map) return;
    const view = CITY_MAP_VIEW[selectedCity] || CITY_MAP_VIEW.moscow;
    map.setView(view.center, view.zoom, { animate: true });
  }, [selectedCity]);

  // Update GeoJSON Layer when data or metric changes
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map || !layerData) return;

    if (geoJsonLayerRef.current) {
      map.removeLayer(geoJsonLayerRef.current);
    }

    const values = layerData.features.map((f) => {
      if (metric === 'price') return getMedianPrice(f.properties);
      if (metric === 'urban_quality') return getUrbanQuality(f.properties);
      if (metric === 'liquidity') return getLiquidityPct(f.properties);
      return f.properties.listings_count;
    });

    const minVal = values.length ? Math.min(...values) : 0;
    const maxVal = values.length ? Math.max(...values) : 1;

    const geoLayer = L.geoJSON(layerData as any, {
      style: (feature) => {
        if (!feature) return {};
        const p = feature.properties as H3FeatureProperties;
        const val =
          metric === 'price'
            ? getMedianPrice(p)
            : metric === 'urban_quality'
            ? getUrbanQuality(p)
            : metric === 'liquidity'
            ? getLiquidityPct(p)
            : p.listings_count;

        return {
          fillColor: getColor(val, minVal, maxVal, metric),
          weight: resolution === 9 ? 0.6 : 1,
          opacity: 0.8,
          color: '#f7faf8',
          fillOpacity: 0.72,
        };
      },
      onEachFeature: (feature, layer) => {
        const p = feature.properties as H3FeatureProperties;
        const medianPrice = getMedianPrice(p);
        const urbanQuality = getUrbanQuality(p);
        const liquidityPct = getLiquidityPct(p);
        const medianDays = p.median_days_on_market;

        const tooltipContent = `
          <div class="p-1 text-xs">
            <p class="font-bold text-white mb-1">Рынок рядом</p>
            <p class="text-slate-300">Медиана: <b class="text-teal-400 font-mono">${Math.round(medianPrice).toLocaleString('ru-RU')} ₽/м²</b></p>
            <p class="text-slate-300">Лотов в ячейке: <b class="text-slate-100 font-mono">${p.listings_count}</b></p>
            <p class="text-slate-300">Индекс урбанизации: <b class="text-emerald-400 font-mono">${urbanQuality.toFixed(1)}/100</b></p>
            <p class="text-slate-300">Доля снятых объявлений: <b class="text-amber-400 font-mono">${liquidityPct.toFixed(1)}%</b></p>
            ${
              medianDays !== undefined && medianDays !== null
                ? `<p class="text-slate-300">Экспозиция (медиана): <b class="text-slate-100 font-mono">${Math.round(medianDays)} дн.</b></p>`
                : ''
            }
          </div>
        `;
        layer.bindTooltip(tooltipContent, { sticky: true, className: 'leaflet-tooltip-dark' });

        layer.on({
          mouseover: (e) => {
            const l = e.target;
            l.setStyle({
              weight: 2,
              color: '#155e59',
              fillOpacity: 0.85,
            });
            l.bringToFront();
          },
          mouseout: (e) => {
            geoLayer.resetStyle(e.target);
          },
          click: () => {
            setSelectedHex(feature as unknown as H3Feature);
          },
        });
      },
    });

    geoLayer.addTo(map);
    geoJsonLayerRef.current = geoLayer;
  }, [layerData, metric, resolution]);

  const stats = React.useMemo(() => {
    if (!layerData || !layerData.features.length) return null;
    const prices = layerData.features.map((f) => getMedianPrice(f.properties));
    const qualities = layerData.features.map((f) => getUrbanQuality(f.properties));
    const counts = layerData.features.map((f) => f.properties.listings_count);
    const liquidities = layerData.features.map((f) => getLiquidityPct(f.properties));

    prices.sort((a, b) => a - b);
    const medianPrice = prices[Math.floor(prices.length / 2)];
    const avgQuality = qualities.reduce((a, b) => a + b, 0) / qualities.length;
    const avgLiquidity = liquidities.reduce((a, b) => a + b, 0) / liquidities.length;
    const totalListings = counts.reduce((a, b) => a + b, 0);

    return {
      hexCount: layerData.features.length,
      medianPrice,
      avgQuality,
      avgLiquidity,
      totalListings,
    };
  }, [layerData]);

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-5">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center space-x-2">
            <h1 className="text-2xl sm:text-3xl font-bold text-slate-900 dark:text-white tracking-tight">
              Карта рынка
            </h1>
          </div>
          <p className="mt-1 text-slate-600 dark:text-slate-400 text-sm max-w-2xl">
            Выберите показатель, затем нажмите ячейку карты, чтобы посмотреть данные района.
          </p>
        </div>

        <button
          type="button"
          onClick={() => loadData(resolution, minListings, selectedCity, slice)}
          disabled={loading}
          className="inline-flex items-center space-x-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 rounded-xl border border-slate-200 dark:border-slate-700 transition-colors font-medium text-sm self-start disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          <span>Обновить карту</span>
        </button>
      </div>

      {/* Stats summary bar */}
      {stats && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2 sm:gap-3">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
              Ячеек на карте
            </p>
            <p className="text-lg sm:text-xl font-bold text-slate-900 dark:text-white mt-0.5 sm:mt-1 font-mono tabular-nums">
              {stats.hexCount.toLocaleString('ru-RU')}
            </p>
            <span className="hidden sm:block text-[11px] text-teal-600 dark:text-teal-400 font-mono">
              {scaleLabel}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
              Медианная цена
            </p>
            <p className="text-lg sm:text-xl font-bold text-teal-700 dark:text-teal-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
              {Math.round(stats.medianPrice).toLocaleString('ru-RU')} ₽
            </p>
            <span className="hidden sm:block text-[11px] text-slate-500 dark:text-slate-400">
              за м² · {SLICE_LABELS[slice]}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
              {metric === 'liquidity' ? 'Доля снятых карточек' : 'Индекс инфраструктуры'}
            </p>
            <p className="text-lg sm:text-xl font-bold text-teal-700 dark:text-teal-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
              {metric === 'liquidity'
                ? `${stats.avgLiquidity.toFixed(1)}%`
                : `${stats.avgQuality.toFixed(1)} / 100`}
            </p>
            <span className="hidden sm:block text-[11px] text-slate-500 dark:text-slate-400">
              {metric === 'liquidity'
                ? 'В архиве объявлений'
                : 'По ближайшим объектам рядом'}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
                Объявлений в срезе
            </p>
            <p className="text-lg sm:text-xl font-bold text-teal-700 dark:text-teal-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
              {stats.totalListings.toLocaleString('ru-RU')}
            </p>
            <span className="hidden sm:block text-[11px] text-slate-500 dark:text-slate-400">
              В текущем срезе ({SLICE_LABELS[slice]})
            </span>
          </div>
        </div>
      )}

      {/* Control panel & Map container */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden shadow-sm flex flex-col">
        <button
          type="button"
          aria-label={mobileFiltersOpen ? 'Свернуть фильтры' : 'Показатель и фильтры'}
          aria-controls="map-controls"
          aria-expanded={mobileFiltersOpen}
          onClick={() => setMobileFiltersOpen((open) => !open)}
          className="sm:hidden mx-3 mt-3 flex items-center gap-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-3 py-2.5 text-left text-slate-800 dark:text-slate-100 hover:bg-slate-50 dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
        >
          <SlidersHorizontal className="h-4 w-4 shrink-0 text-teal-700 dark:text-teal-400" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold">Показатель и фильтры</span>
            <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
              {metric === 'price' ? 'Медианная цена' : metric === 'urban_quality' ? 'Инфраструктура' : metric === 'density' ? 'Плотность' : 'Доля снятых'}
              {' · '}{resolution === 9 ? 'По кварталам' : 'По районам'}{' · '}{SLICE_LABELS[slice]}
            </span>
          </span>
          <ChevronDown className={`h-4 w-4 shrink-0 transition-transform ${mobileFiltersOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
        </button>
        {/* Controls toolbar (relative z-30 per /building-data-apps checklist) */}
        <div id="map-controls" className={`${mobileFiltersOpen ? 'flex' : 'hidden'} sm:flex relative z-30 p-3 sm:p-4 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/80 flex-col gap-3`}>
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-slate-500 dark:text-slate-400 font-semibold uppercase tracking-wider">
                Показатель:
              </span>
              <div role="group" aria-label="Показатель карты" className="flex flex-wrap bg-slate-200/70 dark:bg-slate-800 p-1 rounded-lg border border-slate-300 dark:border-slate-700/60 text-xs gap-1">
                <button
                  type="button"
                  onClick={() => setMetric('price')}
                  aria-pressed={metric === 'price'}
                  className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                    metric === 'price'
                      ? 'bg-teal-700 text-white shadow-sm'
                      : 'text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  Медианная цена м²
                </button>
                <button
                  type="button"
                  onClick={() => setMetric('urban_quality')}
                  aria-pressed={metric === 'urban_quality'}
                  className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                    metric === 'urban_quality'
                      ? 'bg-teal-700 text-white shadow-sm'
                      : 'text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  Индекс инфраструктуры
                </button>
                <button
                  type="button"
                  onClick={() => setMetric('density')}
                  aria-pressed={metric === 'density'}
                  className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                    metric === 'density'
                      ? 'bg-teal-700 text-white shadow-sm'
                      : 'text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  Плотность предложений
                </button>
                <button
                  type="button"
                  onClick={() => setMetric('liquidity')}
                  aria-pressed={metric === 'liquidity'}
                  className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                    metric === 'liquidity'
                      ? 'bg-amber-800 text-white shadow-sm'
                      : 'text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  Доля снятых объявлений
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4 text-xs">
              <div className="flex items-center space-x-2">
                <span className="text-slate-500 dark:text-slate-400 font-semibold">Масштаб:</span>
                <div role="group" aria-label="Масштаб карты" className="flex bg-slate-200/70 dark:bg-slate-800 p-1 rounded-lg border border-slate-300 dark:border-slate-700/60">
                  <button
                    type="button"
                    onClick={() => setResolution(8)}
                    aria-pressed={resolution === 8}
                    className={`px-2.5 py-1 rounded font-medium transition-colors ${
                      resolution === 8
                        ? 'bg-teal-700 text-white'
                        : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                    }`}
                  >
                    По районам · ~460 м
                  </button>
                  <button
                    type="button"
                    onClick={() => setResolution(9)}
                    aria-pressed={resolution === 9}
                    className={`px-2.5 py-1 rounded font-medium transition-colors ${
                      resolution === 9
                        ? 'bg-teal-700 text-white'
                        : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                    }`}
                  >
                    По кварталам · ~170 м
                  </button>
                </div>
              </div>

              <div className="flex items-center space-x-2">
                <label
                  htmlFor="min-listings-select"
                  className="text-slate-500 dark:text-slate-400 font-semibold"
                >
                  Мин. лотов:
                </label>
                <select
                  id="min-listings-select"
                  value={minListings}
                  onChange={(e) => setMinListings(Number(e.target.value))}
                  className="bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 border border-slate-300 dark:border-slate-700/60 rounded px-2 py-1 font-medium focus:outline-none"
                >
                  <option value={1}>1+ лот</option>
                  <option value={3}>3+ лота</option>
                  <option value={5}>5+ лотов</option>
                  <option value={10}>10+ лотов</option>
                </select>
              </div>
            </div>
          </div>

          {/* Data Slice Selector Row */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-200/70 dark:border-slate-800/80">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-slate-500 dark:text-slate-400 font-semibold uppercase tracking-wider">
                Срез данных:
              </span>
              <div
                className="flex flex-wrap bg-slate-200/70 dark:bg-slate-800 p-1 rounded-lg border border-slate-300 dark:border-slate-700/60 text-xs gap-1"
                role="group"
                aria-label="Срез данных по актуальности"
              >
                {(['all', 'active', 'closed'] as H3SliceType[]).map((s) => (
                  <button
                    key={s}
                    type="button"
                    aria-pressed={slice === s}
                    onClick={() => setSlice(s)}
                    className={`px-3 py-1 rounded-md font-medium transition-colors ${
                      slice === s
                        ? s === 'closed'
                          ? 'bg-amber-800 text-white shadow-sm'
                          : 'bg-teal-700 text-white shadow-sm'
                        : 'text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
                    }`}
                  >
                    {SLICE_LABELS[s]}
                  </button>
                ))}
              </div>
            </div>

            <span className="text-[11px] text-slate-500 dark:text-slate-400">
              {slice === 'all' && 'Все найденные объявления, включая архивные'}
              {slice === 'active' && 'Текущая витрина активных объявлений в экспозиции'}
              {slice === 'closed' && 'Архив снятых объявлений'}
            </span>
          </div>
        </div>

        {/* Map view and Hex Inspector */}
        <div className="relative w-full h-[58vh] min-h-[420px] max-h-[720px] bg-slate-100 dark:bg-slate-950">
          <div ref={mapContainerRef} className="w-full h-full" />

          {loading && (
            <div className="absolute inset-0 bg-white/70 dark:bg-slate-950/70 backdrop-blur-sm z-[1000] flex flex-col items-center justify-center space-y-3">
              <div className="w-10 h-10 border-4 border-teal-500 border-t-transparent rounded-full animate-spin" />
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
                Обновляем карту…
              </p>
            </div>
          )}

          {error && (
            <div role="alert" className="absolute top-4 left-4 right-4 z-[1000] bg-white dark:bg-slate-900 border border-rose-300 dark:border-rose-800 text-rose-800 dark:text-rose-200 p-3 rounded-lg text-sm shadow-lg">
              <span>Не удалось загрузить карту. {error}</span>
              <button type="button" onClick={() => loadData(resolution, minListings, selectedCity, slice)} className="ml-2 font-semibold underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600">Повторить</button>
            </div>
          )}

          {!loading && !error && layerData && layerData.features.length === 0 && (
            <div className="absolute inset-4 z-[800] flex items-center justify-center pointer-events-none">
              <div className="bg-white/95 dark:bg-slate-900/95 border border-slate-200 dark:border-slate-700 rounded-xl p-4 text-sm text-slate-700 dark:text-slate-200 shadow-lg">
                Для этого среза нет ячеек с выбранным минимальным числом объявлений.
              </div>
            </div>
          )}

          {/* Map Legend */}
          <div className="absolute bottom-6 left-6 z-[900] bg-slate-900/95 border border-slate-800 p-3.5 rounded-xl backdrop-blur-md shadow-xl text-xs space-y-2 max-w-xs text-slate-200">
            <p className="font-semibold">
              {metric === 'price' && 'Шкала цены за м² (₽)'}
              {metric === 'urban_quality' && 'Индекс инфраструктуры (0-100)'}
              {metric === 'density' && 'Количество предложений'}
              {metric === 'liquidity' && 'Доля снятых объявлений, %'}
            </p>
            {metric === 'price' && (
              <div className="space-y-1">
                <div className="h-2.5 w-48 rounded bg-gradient-to-r from-[#c9e2d9] via-[#76b5a0] via-[#d9a95d] to-[#bd684d]" />
                <div className="flex justify-between text-[10px] text-slate-400 font-mono tabular-nums">
                  <span>&lt; 250k ₽</span>
                  <span>450k ₽</span>
                  <span>&gt; 900k ₽</span>
                </div>
              </div>
            )}
            {metric === 'urban_quality' && (
              <div className="space-y-1">
                <div className="h-2.5 w-48 rounded bg-gradient-to-r from-slate-400 via-sky-400 to-emerald-400" />
                <div className="flex justify-between text-[10px] text-slate-400 font-mono tabular-nums">
                  <span>Низкий (0-30)</span>
                  <span>Средний (50)</span>
                  <span>Высокий (80+)</span>
                </div>
              </div>
            )}
            {metric === 'density' && (
              <div className="space-y-1">
                <div className="h-2.5 w-48 rounded bg-gradient-to-r from-[#dae6e1] via-[#679b88] to-[#23695d]" />
                <div className="flex justify-between text-[10px] text-slate-400 font-mono tabular-nums">
                  <span>1-3 лота</span>
                  <span>15 лотов</span>
                  <span>50+ лотов</span>
                </div>
              </div>
            )}
            {metric === 'liquidity' && (
              <div className="space-y-1">
                <div className="h-2.5 w-48 rounded bg-gradient-to-r from-emerald-500 via-amber-500 to-rose-500" />
                <div className="flex justify-between text-[10px] text-slate-400 font-mono tabular-nums">
                  <span>0% (низкая)</span>
                  <span>50%</span>
                  <span>100% (высокая)</span>
                </div>
              </div>
            )}
          </div>

          {/* Selected Hexagon Card / Inspector */}
          {selectedHex && (
            <section aria-label="Показатели выбранной области" className="absolute top-3 right-3 z-[900] bg-white/95 dark:bg-slate-900/95 border border-slate-200 dark:border-slate-700 p-4 sm:p-5 rounded-xl shadow-xl w-[calc(100%-1.5rem)] sm:w-80 max-h-[calc(100%-1.5rem)] overflow-y-auto text-xs space-y-4">
              <div className="flex items-center justify-between pb-3 border-b border-slate-200 dark:border-slate-700">
                <div className="flex items-center space-x-2">
                  <div className="w-3 h-3 rounded-full bg-teal-500" />
                  <span className="font-bold text-slate-900 dark:text-white text-sm">{resolution === 9 ? 'Квартал рынка' : 'Район рынка'}</span>
                </div>
                <button
                  type="button"
                  aria-label="Закрыть сведения о районе"
                  onClick={() => setSelectedHex(null)}
                  className="text-slate-400 hover:text-slate-900 dark:hover:text-white text-base leading-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
                >
                  &times;
                </button>
              </div>

              <div className="space-y-2.5 bg-slate-50 dark:bg-slate-950/70 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Медианная цена:</span>
                  <span className="font-bold text-slate-900 dark:text-white font-mono tabular-nums">
                    {Math.round(getMedianPrice(selectedHex.properties)).toLocaleString('ru-RU')} ₽/м²
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Средняя цена:</span>
                  <span className="font-bold text-slate-800 dark:text-slate-300 font-mono tabular-nums">
                    {Math.round(getMeanPrice(selectedHex.properties)).toLocaleString('ru-RU')} ₽/м²
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Объявлений:</span>
                  <span className="font-bold text-teal-800 dark:text-teal-300 font-mono tabular-nums">
                    {selectedHex.properties.listings_count} лотов
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Доля снятых:</span>
                  <span className="font-bold text-amber-800 dark:text-amber-300 font-mono tabular-nums">
                    {getLiquidityPct(selectedHex.properties).toFixed(1)}%
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Активных / в архиве:</span>
                  <span className="font-bold text-slate-800 dark:text-slate-200 font-mono tabular-nums">
                    {selectedHex.properties.active_count ?? selectedHex.properties.listings_count} /{' '}
                    {selectedHex.properties.closed_count ?? 0}
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Срок размещения, медиана:</span>
                  <span className="font-bold text-slate-800 dark:text-slate-200 font-mono tabular-nums">
                    {selectedHex.properties.median_days_on_market !== undefined &&
                    selectedHex.properties.median_days_on_market !== null
                      ? `${Math.round(selectedHex.properties.median_days_on_market)} дн.`
                      : '—'}
                  </span>
                </div>

                <div className="flex justify-between">
                  <span className="text-slate-600 dark:text-slate-400">Индекс инфраструктуры:</span>
                  <span className="font-bold text-emerald-800 dark:text-emerald-300 font-mono tabular-nums">
                    {getUrbanQuality(selectedHex.properties).toFixed(1)} / 100
                  </span>
                </div>
              </div>

              {onEvaluateHexagon && (
                <button
                  type="button"
                  onClick={() =>
                    onEvaluateHexagon(
                      selectedHex.properties.centroid_lat,
                      selectedHex.properties.centroid_lon,
                      selectedHex.properties.h3_index
                    )
                  }
                  className="w-full py-2.5 px-3 rounded-xl font-semibold text-white bg-teal-700 hover:bg-teal-800 transition-colors flex items-center justify-center space-x-2 shadow-lg shadow-teal-600/30"
                >
                  <Calculator className="w-4 h-4" />
                  <span>Оценить квартиру в этой области</span>
                </button>
              )}
            </section>
          )}
        </div>
      </div>
    </div>
  );
};
