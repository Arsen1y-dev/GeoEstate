import React, { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import { RefreshCw, Calculator, SlidersHorizontal, ChevronDown } from 'lucide-react';
import { fetchH3Layers } from '../api';
import { H3Feature, H3FeatureProperties, H3LayerResult, H3SliceType } from '../types';
import { getLiquidityPct, getMedianPrice, getUrbanQuality, marketScale, median, type MetricType } from '../utils/marketScale';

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

function getMeanPrice(p: H3FeatureProperties): number {
  return p.mean_price_per_m2 ?? p.price_per_m2_mean ?? 0;
}

interface H3MapProps {
  selectedCity: string;
  initialPoint?: [number, number];
  onEvaluateHexagon?: (lat: number, lon: number, h3Index: string) => void;
}

export const H3Map: React.FC<H3MapProps> = ({ selectedCity, initialPoint, onEvaluateHexagon }) => {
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
    setLayerData(null);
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

  const scale = React.useMemo(() =>
    marketScale(metric, layerData?.features.map(f => f.properties) ?? []), [metric, layerData]);

  // Initialize Map
  useEffect(() => {
    if (!mapContainerRef.current) return;

    if (!mapInstanceRef.current) {
      const view = CITY_MAP_VIEW[selectedCity] || CITY_MAP_VIEW.moscow;
      const map = L.map(mapContainerRef.current, {
        center: initialPoint ?? view.center,
        zoom: initialPoint ? 14 : view.zoom,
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
    if (initialPoint) {
      map.setView(initialPoint, 14);
      const point = L.circleMarker(initialPoint, {
        radius: 8, weight: 3, color: 'white', fillColor: '#007aff', fillOpacity: 1,
        pane: 'markerPane', interactive: false,
      }).addTo(map);
      return () => { point.remove(); };
    }
    map.setView(view.center, view.zoom, { animate: !window.matchMedia('(prefers-reduced-motion: reduce)').matches });
  }, [selectedCity, initialPoint]);

  // Update GeoJSON Layer when data or metric changes
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map) return;

    if (geoJsonLayerRef.current) {
      map.removeLayer(geoJsonLayerRef.current);
    }

    if (!layerData) return;

    const geoLayer = L.geoJSON(layerData as any, {
      style: (feature) => {
        if (!feature) return {};
        const p = feature.properties as H3FeatureProperties;
        return {
          fillColor: scale.colorOf(p),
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
            <p class="text-slate-300">Медиана: <b class="text-brand-400 font-mono">${Math.round(medianPrice).toLocaleString('ru-RU')} ₽/м²</b></p>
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
              color: '#0071eb',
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
  }, [layerData, scale, resolution]);

  const stats = React.useMemo(() => {
    if (!layerData || !layerData.features.length) return null;
    const prices = layerData.features.map((f) => getMedianPrice(f.properties));
    const qualities = layerData.features.map((f) => getUrbanQuality(f.properties));
    const counts = layerData.features.map((f) => f.properties.listings_count);
    const liquidities = layerData.features.map((f) => getLiquidityPct(f.properties));

    const medianPrice = median(prices);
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
            {initialPoint ? 'Синяя точка отмечает место из оценки. Выберите ячейку, чтобы сравнить районы.' : 'Выберите ячейку, чтобы посмотреть цены и оценить квартиру в этом районе.'}
          </p>
        </div>

        <button
          type="button"
          onClick={() => loadData(resolution, minListings, selectedCity, slice)}
          disabled={loading}
          className="inline-flex items-center space-x-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 rounded-xl border border-slate-200 dark:border-slate-700 transition-colors font-medium text-sm self-start disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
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
            <span className="hidden sm:block text-[11px] text-brand-600 dark:text-brand-400 font-mono">
              {scaleLabel}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
              Медиана за м²
            </p>
            <p className="text-lg sm:text-xl font-bold text-brand-700 dark:text-brand-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
              {Math.round(stats.medianPrice).toLocaleString('ru-RU')} ₽
            </p>
            <span className="hidden sm:block text-[11px] text-slate-500 dark:text-slate-400">
              По ячейкам · {SLICE_LABELS[slice]}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
              {metric === 'liquidity' ? 'Доля снятых карточек' : 'Индекс инфраструктуры'}
            </p>
            <p className="text-lg sm:text-xl font-bold text-brand-700 dark:text-brand-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
              {metric === 'liquidity'
                ? `${stats.avgLiquidity.toFixed(1)}%`
                : `${stats.avgQuality.toFixed(1)} / 100`}
            </p>
            <span className="hidden sm:block text-[11px] text-slate-500 dark:text-slate-400">
              {metric === 'liquidity'
                ? 'В архиве объявлений'
                : 'Среднее по ячейкам'}
            </span>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2 sm:p-3">
            <p className="text-[10px] sm:text-xs text-slate-500 dark:text-slate-400">
                Объявлений в срезе
            </p>
            <p className="text-lg sm:text-xl font-bold text-brand-700 dark:text-brand-300 mt-0.5 sm:mt-1 font-mono tabular-nums">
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
          className="sm:hidden mx-3 mt-3 flex items-center gap-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-3 py-2.5 text-left text-slate-800 dark:text-slate-100 hover:bg-slate-50 dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        >
          <SlidersHorizontal className="h-4 w-4 shrink-0 text-brand-700 dark:text-brand-400" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold">Показатель и фильтры</span>
            <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
              {metric === 'price' ? 'Медианная цена' : metric === 'urban_quality' ? 'Инфраструктура' : metric === 'density' ? 'Плотность' : 'Доля снятых'}
              {' · '}{resolution === 9 ? 'По кварталам' : 'По районам'}{' · '}{SLICE_LABELS[slice]}
            </span>
          </span>
          <ChevronDown className={`h-4 w-4 shrink-0 transition-transform ${mobileFiltersOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
        </button>
        <div id="map-controls" className={`${mobileFiltersOpen ? 'flex' : 'hidden'} sm:flex flex-wrap items-end gap-3 p-4`}>
          <div className="grow">
            <div className="market-segments" role="group" aria-label="Показатель карты">
              {([
                ['price', 'Цена за м²'], ['urban_quality', 'Инфраструктура'],
                ['density', 'Плотность'], ['liquidity', 'Доля снятых'],
              ] as const).map(([id, label]) => (
                <button key={id} type="button" onClick={() => setMetric(id)} aria-pressed={metric === id}>{label}</button>
              ))}
            </div>
          </div>
          <label className="filter-field">Масштаб
            <select value={resolution} onChange={event => setResolution(Number(event.target.value))}>
              <option value="8">Районы · 460 м</option>
              <option value="9">Кварталы · 170 м</option>
            </select>
          </label>
          <label className="filter-field">Объявления
            <select value={slice} onChange={event => setSlice(event.target.value as H3SliceType)}>
              {(['all', 'active', 'closed'] as const).map(key => (
                <option key={key} value={key}>{SLICE_LABELS[key]}</option>
              ))}
            </select>
          </label>
          <label className="filter-field">В ячейке
            <select id="min-listings-select" value={minListings} onChange={event => setMinListings(Number(event.target.value))}>
              {[1, 3, 5, 10].map(count => <option key={count} value={count}>От {count}</option>)}
            </select>
          </label>
        </div>

        {/* Map view and Hex Inspector */}
        <div className="relative isolate w-full h-[58vh] min-h-[420px] max-h-[720px] bg-slate-100 dark:bg-slate-950">
          <div ref={mapContainerRef} className="w-full h-full" />

          {loading && (
            <div className="absolute inset-0 bg-white/70 dark:bg-slate-950/70 backdrop-blur-sm z-[1000] flex flex-col items-center justify-center space-y-3">
              <div className="w-10 h-10 border-4 border-brand-500 border-t-transparent rounded-full animate-spin" />
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
                Обновляем карту…
              </p>
            </div>
          )}

          {error && (
            <div role="alert" className="absolute top-4 left-4 right-4 z-[1000] bg-white dark:bg-slate-900 border border-rose-300 dark:border-rose-800 text-rose-800 dark:text-rose-200 p-3 rounded-lg text-sm shadow-lg">
              <span>Не удалось загрузить карту. {error}</span>
              <button type="button" onClick={() => loadData(resolution, minListings, selectedCity, slice)} className="ml-2 font-semibold underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600">Повторить</button>
            </div>
          )}

          {!loading && !error && layerData && layerData.features.length === 0 && (
            <div className="absolute inset-4 z-[800] flex items-center justify-center pointer-events-none">
              <div className="bg-white/95 dark:bg-slate-900/95 border border-slate-200 dark:border-slate-700 rounded-xl p-4 text-sm text-slate-700 dark:text-slate-200 shadow-lg">
                Для этого среза нет ячеек с выбранным минимальным числом объявлений.
              </div>
            </div>
          )}

          {stats && !loading && (
            <details className="map-key" open>
              <summary>{scale.title}</summary>
              {scale.bands.map(({ color, from, to }) => (
                <div key={color} className="flex items-center gap-2 mt-1.5 tabular-nums">
                  <span className="w-3 h-3 rounded" style={{ backgroundColor: color }} />
                  {from == null && to == null ? 'Все ячейки'
                    : from == null ? 'До ' + to.toLocaleString('ru-RU')
                    : to == null ? 'От ' + from.toLocaleString('ru-RU')
                    : 'От ' + from.toLocaleString('ru-RU') + ' до ' + to.toLocaleString('ru-RU')}
                </div>
              ))}
            </details>
          )}

          {/* Selected Hexagon Card / Inspector */}
          {selectedHex && (
            <section aria-label="Показатели выбранной области" className="absolute top-3 right-3 z-[900] bg-white/95 dark:bg-slate-900/95 border border-slate-200 dark:border-slate-700 p-4 sm:p-5 rounded-xl shadow-xl w-[calc(100%-1.5rem)] sm:w-80 max-h-[calc(100%-1.5rem)] overflow-y-auto text-xs space-y-4">
              <div className="flex items-center justify-between pb-3 border-b border-slate-200 dark:border-slate-700">
                <div className="flex items-center space-x-2">
                  <div className="w-3 h-3 rounded-full bg-brand-500" />
                  <span className="font-bold text-slate-900 dark:text-white text-sm">{resolution === 9 ? 'Квартал рынка' : 'Район рынка'}</span>
                </div>
                <button
                  type="button"
                  aria-label="Закрыть сведения о районе"
                  onClick={() => setSelectedHex(null)}
                  className="text-slate-400 hover:text-slate-900 dark:hover:text-white text-base leading-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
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
                  <span className="font-bold text-brand-800 dark:text-brand-300 font-mono tabular-nums">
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
                  className="w-full py-2.5 px-3 rounded-xl font-semibold text-white bg-brand-700 hover:bg-brand-800 transition-colors flex items-center justify-center space-x-2 shadow-lg shadow-brand-600/30"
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
