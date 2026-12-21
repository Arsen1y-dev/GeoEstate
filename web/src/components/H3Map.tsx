import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { announceAction } from '../utils/actionNotice';
import L from 'leaflet';
import { ArrowLeft, Columns2, LocateFixed, MapPin, Maximize, Minimize, PanelLeft, RefreshCw, SlidersHorizontal, X } from 'lucide-react';
import { fetchMarketLayers } from '../api';
import { AddressSearch, type Place } from './AddressSearch';
import { MarketMapArea, MarketMapCompare, deltaText, marketDate, type MapSelection } from './MarketMapArea';
import { type H3SliceType, type ListingSnapshot, type MarketFeature, type MarketMapQuery, type MarketMapResult, type MarketListingTarget } from '../types';
import { getLiquidityPct, getMedianPrice, getUrbanQuality, marketScale, type MetricType } from '../utils/marketScale';
import { changeBands, changeColor, emptyMarketFilters, findMarketCell, marketFilters, type MarketBounds } from '../utils/marketMap';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { ENGELS_CENTER } from '../utils/cities.mjs';
import { SOURCE_NAMES, radarDayLabel } from '../utils/radar';
import { useSectionFilters } from '../context/GeoEstateContext';
import { useSessionCityValue } from '../utils/useSessionCityValue';
import { DistrictPanels, DistrictReportPeriod, DistrictSearch, districtSelection, findDistrict, useDistrictMap, useDistrictPolygons, type DistrictFeature } from './MarketDistricts';
import { MapSheet, mapSheetHeight, mobileMap, type MapDetent } from './MapSheet';
import { MapLegend } from './MapLegend';
import './market-map.css';

const CITY_MAP_VIEW: Record<string, { center: [number, number]; zoom: number }> = {
  moscow: { center: [55.751244, 37.618423], zoom: 10 },
  spb: { center: [59.93428, 30.335099], zoom: 11 },
  saratov: { center: [51.533557, 46.034257], zoom: 12 },
  engels: { center: ENGELS_CENTER, zoom: 12 },
};
const SLICE_LABELS: Record<H3SliceType, string> = { all: 'Все статусы', active: 'Не числились снятыми', closed: 'Снятые' };
const metrics: { id: MetricType | 'change'; label: string }[] = [
  { id: 'price', label: 'Цена за м²' }, { id: 'density', label: 'Число объявлений' },
  { id: 'change', label: 'Изменение цен' }, { id: 'urban_quality', label: 'Инфраструктура' }, { id: 'liquidity', label: 'Доля снятых' },
];
const periodDays = [7, 14, 30, 60];
const noSuggestions: Place[] = [];
const NO_BOUNDS: MarketBounds = {};
const NO_DISTRICTS: { ids: string[]; open: boolean } = { ids: [], open: false };
const ignoreDraft = () => undefined;
const motion = () => !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const filtersLabels = [['min_price', 'Цена от'], ['max_price', 'Цена до'], ['min_area', 'Площадь от'], ['max_area', 'Площадь до']] as const;

interface H3MapProps {
  selectedCity: string;
  visible: boolean;
  marketLayerAvailable?: boolean;
  onOpenArchive?: () => void;
  onOpenObservations?: () => void;
  initialPoint?: [number, number];
  initialListing?: MarketListingTarget;
  initialListingOrigin?: 'anomalies' | 'favorites';
  initialLabel?: string;
  onReturnToOffer?: () => void;
  onEvaluateListing?: () => void;
  onDismissTarget?: () => void;
  targetUnavailable?: boolean;
  onEvaluateHexagon?: (lat: number, lon: number, h3Index: string) => void;
}

type LayerState = { data?: MarketMapResult; status: 'loading' | 'ready' | 'error' };
type Pointer = { point: [number, number]; label: string; listing?: MarketListingTarget; landmark?: string; preserveControls?: boolean };

export function H3Map({ selectedCity, visible, marketLayerAvailable = true, onOpenArchive, onOpenObservations, initialPoint, initialListing, initialListingOrigin, initialLabel, onEvaluateHexagon, onReturnToOffer, onEvaluateListing, onDismissTarget, targetUnavailable }: H3MapProps) {
  const mapContainer = useRef<HTMLDivElement>(null);
  const mapShell = useRef<HTMLElement>(null);
  const previousCity = useRef(selectedCity);
  const cityViews = useRef(new Map<string,{center:L.LatLng,zoom:number}>());
  const savedPins = useRef(new Map<string, MapSelection[]>());
  const mapRef = useRef<L.Map>(null);
  const tiles = useRef<L.TileLayer>(null);
  const [tileError, setTileError] = useState(false);
  const lastReady = useRef<string>(null);
  const mapPoints = useRef<L.LayerGroup>(null);
  const addressMarker = useRef<L.CircleMarker>(null);
  const pendingSearch = useRef<Pointer>(null);
  const drawerTrigger = useRef<HTMLElement | null>(null);
  const fullscreenTrigger = useRef<HTMLButtonElement>(null);
  const filterTrigger = useRef<HTMLButtonElement>(null);
  const sheetFilter = useRef<HTMLButtonElement>(null);
  const sheetHandle = useRef<HTMLButtonElement>(null);
  const detentBeforeFilters = useRef<MapDetent>('peek');
  const [detent, setDetent] = useState<MapDetent>('peek');
  const [desktopCompact, setDesktopCompact] = useState(false);
  const [legendMount, setLegendMount] = useState<HTMLSpanElement | null>(null);
  const [publicFilters, setPublicFilters] = useSectionFilters('map');
  const resolution = Number(publicFilters.scale ?? 8);
  const districtsAvailable = selectedCity !== 'engels';
  const districtMode = districtsAvailable && publicFilters.geography === 'districts';
  const scope = districtMode ? 'districts' : String(resolution);
  const previousScope = useRef(scope);
  const slice = (publicFilters.status ?? 'all') as H3SliceType;
  const minListings = Number(publicFilters.min ?? 1);
  const chosenMetric = (publicFilters.layer ?? 'price') as MetricType | 'change';
  const districtMetric = chosenMetric === 'density' || chosenMetric === 'change' ? chosenMetric : 'price';
  const metric = districtMode ? districtMetric : chosenMetric;
  const period = Number(publicFilters.period ?? 7);
  const room = publicFilters.rooms ?? '';
  const [draft, setDraft] = useState(emptyMarketFilters);
  const [privateBounds, setBounds] = useSessionCityValue('geoestate-map-local-filters-v1', selectedCity, NO_BOUNDS);
  const bounds = useMemo(() => room ? { ...privateBounds, rooms: Number(room) } : privateBounds, [privateBounds, room]);
  useEffect(() => { setDraft(value => ({ ...value, rooms: room })); }, [room]);
  const [filtersInvalid, setFiltersInvalid] = useState(false);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [selection, setSelected] = useState<(MapSelection & { city: string; scope: string })>();
  const [gridPins, setPins] = useState<MapSelection[]>([]);
  const [pair, setPair] = useSessionCityValue('geoestate-district-pair-v1', selectedCity, NO_DISTRICTS);
  const compareTrigger = useRef<HTMLButtonElement>(null);
  const [comparisonScope, setComparisonScope] = useState<string>();
  const currentScope = selectedCity + ':' + scope;
  const compare = comparisonScope === currentScope;
  const setCompare = useCallback((open: boolean) => setComparisonScope(open ? currentScope : undefined), [currentScope]);
  const [locationLabel, setLocationLabel] = useState('');
  const browsePoint = useRef<Pointer | null>(null);
  const background = useRef<{ city: string; center: L.LatLng; zoom: number; pointer: Pointer | null;
    selection?: (MapSelection & { city: string; scope: string }); label: string; compare: boolean }>(null);
  const [notice, setNotice] = useState('');
  const [fullscreen, setFullscreen] = useState(false);
  const [markers, setMarkers] = useState<ListingSnapshot[]>([]);
  const [radarTarget, setRadarTarget] = useState<MarketListingTarget>();
  const [refresh, setRefresh] = useState(0);
  const [layer, setLayer] = useState<LayerState>({ status: 'loading' });
  const query = useMemo<MarketMapQuery>(() => ({ city: selectedCity, resolution, slice, ...bounds }), [selectedCity, resolution, slice, bounds]);
  const data = marketLayerAvailable && layer.data &&
    (layer.data.city === selectedCity || (!layer.data.city && selectedCity !== 'engels')) && layer.data.resolution === resolution ? layer.data : undefined;
  const selected = selection?.city === selectedCity && selection.scope === scope ? selection : undefined;
  const districts = useDistrictMap(query, period, visible && districtMode, refresh);
  const pins = useMemo(() => {
    if (!districtMode) return gridPins;
    // Restore only IDs present in this city's current boundary set. Names,
    // coordinates and prices always come from the server, never from storage.
    if (!Array.isArray(pair?.ids)) return [];
    return [...new Set(pair.ids.slice(0, 2))].flatMap(id => {
      const feature = districts.byId.get(id);
      return feature ? [districtSelection(feature)] : [];
    });
  }, [districtMode, gridPins, pair, districts.byId]);
  const paired = districtMode && compare && pins.length === 2;
  const features = useMemo(() => districtMode ? [] : data?.features ?? [], [data, districtMode]);
  const byCell = useMemo(() => new Map(features.map(feature => [feature.properties.h3_index, feature])), [features]);
  const chosen = selected && byCell.get(selected.cell);
  const scale = useMemo(() => marketScale(metric === 'change' ? 'price' : metric, (metric === 'urban_quality'
    ? features.filter(f => f.properties.infrastructure_available) : features).map(f => f.properties)), [metric, features]);
  const filterCount = Object.values(bounds).filter(v => v !== undefined).length;

  const focusFilter = () => (mobileMap() ? sheetFilter : filterTrigger).current?.focus({ preventScroll: true });
  const closeFilters = () => {
    setControlsOpen(false);
    setDetent(detentBeforeFilters.current);
    mapShell.current?.querySelector('.map-sheet-content')?.scrollTo(0, 0);
    focusFilter();
  };
  const openFilters = () => {
    if (controlsOpen) { closeFilters(); return; }
    setDraft({ min_price: String(bounds.min_price ?? ''), max_price: String(bounds.max_price ?? ''),
      min_area: String(bounds.min_area ?? ''), max_area: String(bounds.max_area ?? ''), rooms: room });
    setFiltersInvalid(false);
    detentBeforeFilters.current = detent;
    setControlsOpen(true);
    setDetent('full');
    mapShell.current?.querySelector('.map-sheet-content')?.scrollTo(0, 0);
    focusFilter();
  };

  const closeDrawer = useCallback(() => {
    if (compare) {
      setCompare(false);
      if (districtMode) setPair({ ids: pins.map(pin => pin.cell), open: false });
      if (mobileMap()) setDetent('middle');
    } else {
      setSelected(undefined);
      if (mobileMap()) setDetent(initialListing || targetUnavailable ? 'middle' : 'peek');
    }
    const trigger = drawerTrigger.current;
    drawerTrigger.current = null;
    const previouslyFocused = document.activeElement;
    requestAnimationFrame(() => {
      const currentFocus = document.activeElement;
      // This is a fallback. Do not steal focus from a control the user
      // already reached while the old drawer was being removed.
      if (currentFocus instanceof HTMLElement && currentFocus !== previouslyFocused &&
        currentFocus !== document.body && currentFocus !== document.documentElement) return;
      // Opening the address combobox again would consume the next Escape.
      const appropriate = trigger && !(trigger instanceof HTMLInputElement) ? trigger : compare ? compareTrigger.current : null;
      const fallback = mobileMap() ? sheetHandle.current : fullscreenTrigger.current;
      (appropriate?.isConnected && appropriate.getClientRects().length ? appropriate : fallback)?.focus({ preventScroll: true });
    });
  }, [compare, districtMode, pins, setPair, setCompare, initialListing, targetUnavailable]);

  useEffect(() => {
    const container = mapContainer.current;
    if (!container) return;
    const view = CITY_MAP_VIEW[selectedCity] ?? CITY_MAP_VIEW.moscow;
    const map = L.map(container, { center: view.center, zoom: view.zoom, minZoom: 8, maxZoom: 18,
      zoomControl: false, zoomAnimation: motion(), fadeAnimation: motion(), markerZoomAnimation: motion() });
    mapRef.current = map;
    const basemap = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
      className: 'geoestate-basemap', referrerPolicy: 'strict-origin-when-cross-origin', maxZoom: 19,
    });
    tiles.current = basemap;
    {
      // Street tiles may fail independently of the market API.
      basemap.on('load', () => {
        const images = basemap.getContainer()?.querySelectorAll<HTMLImageElement>('img');
        setTileError(!!images?.length && !Array.from(images).some(image => image.naturalWidth > 0));
      });
    }
    basemap.addTo(map);
    L.control.zoom({ position: 'bottomright', zoomInTitle: 'Приблизить', zoomOutTitle: 'Отдалить' }).addTo(map);
    mapPoints.current = L.layerGroup().addTo(map);
    const focusWithoutScroll = (event: MouseEvent) => {
      if (event.button === 0 && !(event.target instanceof Element && event.target.closest('button,a,input,select')) && document.activeElement !== container) {
        container.focus({ preventScroll: true });
      }
    };
    container.addEventListener('mousedown', focusWithoutScroll, true);
    const collapseOnPan = () => {
      if (!mobileMap() || mapShell.current?.dataset.controls === 'true') return;
      setDetent('peek');
    };
    map.on('dragstart', collapseOnPan);
    const size = new ResizeObserver(([entry]) => {
      // Going back to a saved offer hides the map. Do not replace a real
      // viewport with a zero-size one or shift the restored map centre on reopen.
      if (entry.contentRect.width > 0 && entry.contentRect.height > 0) map.invalidateSize({ pan: true });
    });
    size.observe(container);
    return () => { size.disconnect(); container.removeEventListener('mousedown', focusWithoutScroll, true); basemap.off('load'); map.remove(); tiles.current = null; mapRef.current = null; };
  }, []);

  const mark = useCallback((pointer: Pointer) => {
    const map = mapRef.current;
    if (!map) return;
    pendingSearch.current = pointer;
    addressMarker.current?.remove();
    addressMarker.current = L.circleMarker(pointer.point, { pane: 'markerPane', radius: pointer.listing ? 11 : 8, weight: 3,
      color: '#ffffff', fillColor: pointer.listing ? '#9a4921' : '#1466cc', fillOpacity: 1, interactive: false,
      className: pointer.listing ? 'radar-location-marker' : '' }).addTo(map);
    if (pointer.listing) {
      const marker = addressMarker.current.getElement();
      marker?.setAttribute('data-offer-id', pointer.listing.offer_id);
      marker?.setAttribute('data-source', pointer.listing.source ?? '');
    }
    map.setView(pointer.point, pointer.listing ? 16 : 14, { animate: !mobileMap() && motion() });
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const cityChanged = previousCity.current !== selectedCity;
    if (cityChanged) {
      if(map && !initialListing) cityViews.current.set(previousCity.current,{center:map.getCenter(),zoom:map.getZoom()});
      previousCity.current = selectedCity;
      background.current = null;
      browsePoint.current = null;
      setPins(savedPins.current.get(`${selectedCity}:${scope}`) ?? []);
      setControlsOpen(false);
      setDesktopCompact(false);
      setDetent('peek');
    }
    const before = background.current;
    if (initialListing && map && !before) {
      background.current = { city: selectedCity, center: map.getCenter(), zoom: map.getZoom(),
        pointer: browsePoint.current, selection, label: locationLabel, compare };
    }
    if (!initialPoint && !initialListing && !targetUnavailable && !before && !cityChanged) return;
    setSelected(undefined); setCompare(false); setLocationLabel(''); setNotice('');
    setRadarTarget(initialListing);
    if (initialPoint || initialListing || targetUnavailable) setDetent('middle');
    pendingSearch.current = null;
    addressMarker.current?.remove();
    const view = CITY_MAP_VIEW[selectedCity] ?? CITY_MAP_VIEW.moscow;
    if (initialPoint) {
      const pointer = { point: initialPoint, label: initialListing?.address ?? initialLabel ?? 'Точка из оценки',
        listing: initialListing, landmark: initialListing?.address };
      if (!initialListing) browsePoint.current = pointer;
      mark(pointer);
    } else if (before?.city === selectedCity && !initialListing) {
      background.current = null;
      browsePoint.current = before.pointer;
      if (before.pointer) { mark(before.pointer); pendingSearch.current = null; }
      map?.setView(before.center, before.zoom, { animate: false });
      setSelected(before.selection); setLocationLabel(before.label); setCompare(before.compare);
      setDetent(before.selection || before.compare ? 'middle' : 'peek');
    } else if (cityChanged) {
      const cached=cityViews.current.get(selectedCity);
      map?.setView(cached?.center??view.center, cached?.zoom??view.zoom, { animate: false });
    }
  }, [selectedCity, initialPoint, initialListing, initialLabel, targetUnavailable, mark]);

  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope;
    setPins(savedPins.current.get(`${selectedCity}:${scope}`) ?? []);
    if (selection?.city === selectedCity && selection.point && !(districtMode && pair?.open === true)) pendingSearch.current = {
      point: selection.point, label: selection.label ?? 'Выбранная область', landmark: selection.landmark, preserveControls: true,
    };
    setSelected(undefined); setCompare(false); setNotice('');
  }, [scope, selectedCity]);

  useEffect(() => {
    if (!visible || !districtMode || pins.length !== 2 || pair?.open !== true ||
        initialPoint || initialListing || pendingSearch.current) return;
    setCompare(true);
    setDetent('middle');
  }, [visible, districtMode, pins, pair, initialPoint, initialListing, setCompare]);

  const selectionPadding = useCallback((map: L.Map, position: MapDetent) => {
    const { x, y } = map.getSize();
    if (!mobileMap()) {
      const side = Math.min(365, Math.max(18, (x - 140) / 2));
      return { paddingTopLeft: L.point(side, 28), paddingBottomRight: L.point(side, 36) };
    }
    if (window.matchMedia('(orientation: landscape) and (max-height: 550px)').matches) {
      return { paddingTopLeft: L.point(Math.min(x * .48, 410) + 8, 55), paddingBottomRight: L.point(68, 32) };
    }
    // In the full detent the thin strip beside search remains unobstructed.
    const start = position === 'full' ? L.point(Math.min(248, x - 96) + 13, 4) : L.point(14, 62);
    return { paddingTopLeft: start,
      paddingBottomRight: L.point(62, Math.min(y - 27, mapSheetHeight(position, y) + 22)) };
  }, []);

  useEffect(() => {
    if (!paired || !visible || detent === 'peek' && mobileMap()) return;
    const map = mapRef.current;
    const points = pins.flatMap(pin => pin.point ? [pin.point] : []);
    if (!map || points.length !== 2 || radarTarget || initialListing) return;
    const id = requestAnimationFrame(() => {
      map.invalidateSize({ pan: false });
      map.fitBounds(points, { animate: false, maxZoom: 13, ...selectionPadding(map, detent) });
    });
    return () => cancelAnimationFrame(id);
  }, [paired, pins, visible, radarTarget, initialListing, detent, fullscreen, selectionPadding]);

  useEffect(() => {
    if (!visible) { setFullscreen(false); return; }
    if (districtMode || !marketLayerAvailable) return;
    const requestId = JSON.stringify([query, minListings, period, refresh]);
    if (lastReady.current === requestId) return;
    lastReady.current = null;
    const controller = new AbortController();
    const timer = window.setTimeout(() => { controller.abort(); setLayer({ status: 'error' }); }, 30000);
    setLayer({ status: 'loading' });
    void fetchMarketLayers(query, minListings, period, controller.signal).then(result => {
      if (!controller.signal.aborted) { lastReady.current = requestId; setLayer({ status: 'ready', data: result }); }
    }).catch(() => {
      if (!controller.signal.aborted) setLayer({ status: 'error' });
    }).finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [query, minListings, period, visible, refresh, districtMode, marketLayerAvailable]);

  const openSelection = useCallback((selection: MapSelection, preserveControls = false) => {
    drawerTrigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setSelected({ ...selection, city: selectedCity, scope });
    if (districtMode && pair?.open === true && !initialListing && !initialPoint) {
      setPair({ ids: pins.map(pin => pin.cell), open: false });
    }
    setCompare(false);
    if (!preserveControls) {
      setControlsOpen(false);
      setDetent('middle');
      mapShell.current?.querySelector('.map-sheet-content')?.scrollTo(0, 0);
    }
    setNotice('');
  }, [selectedCity, scope, districtMode, pair, setPair, pins, initialListing, initialPoint]);

  const districtScale = useDistrictPolygons(mapRef, districts, districtMode && visible, districtMetric, selected, pins, openSelection);
  const selectDistrict = (district: DistrictFeature) => {
    const map = mapRef.current;
    if (map) {
      const area = L.geoJSON(district);
      const padding = selectionPadding(map, 'middle');
      map.fitBounds(area.getBounds(), { maxZoom: 14, ...padding, animate: !mobileMap() && motion() });
    }
    openSelection(districtSelection(district));
  };
  const selectAt = useCallback((pointer: Pointer) => {
    if (districtMode) {
      const district = findDistrict(districts.features, ...pointer.point);
      if (district) openSelection(districtSelection(district), pointer.preserveControls);
      else {
        setSelected(undefined); setCompare(false);
        setNotice(`${pointer.label}: точка вне границ доступных районов.`);
      }
      return;
    }
    const feature = findMarketCell(features, ...pointer.point);
    if (feature) openSelection({ cell: feature.properties.h3_index, label: pointer.label, point: pointer.point, landmark: pointer.landmark }, pointer.preserveControls);
    else {
      setSelected(undefined); setCompare(false);
      setNotice(`${pointer.label}: нет видимой области по текущим фильтрам.`);
    }
  }, [features, openSelection, districtMode, districts.features]);

  useEffect(() => {
    if (!visible) return;
    if ((districtMode ? districts.boundaryStatus === 'ready' : layer.status === 'ready' && data) && pendingSearch.current) {
      const pointer = pendingSearch.current;
      pendingSearch.current = null;
      selectAt(pointer);
    }
  }, [layer, data, selectAt, districtMode, districts.boundaryStatus, visible, initialPoint, initialListing]);

  const locateAddress = (place: Place) => {
    const [label, lat, lng, kind] = place;
    const pointer: Pointer = { point: [lat, lng], label, landmark: kind === 'address' ? label : undefined };
    setLocationLabel(label);
    setRadarTarget(undefined);
    browsePoint.current = pointer;
    background.current = null;
    onDismissTarget?.();
    mark(pointer);
    if (layer.status === 'ready') { pendingSearch.current = null; selectAt(pointer); }
  };

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (!features.length) return;
    function style(feature: MarketFeature) {
      const p = feature.properties;
      const unknown = metric === 'urban_quality' && !p.infrastructure_available || metric === 'liquidity' && p.liquidity_pct == null;
      const color = metric === 'change' ? changeColor(p.change_pct) : unknown ? '#78818d' : scale.colorOf(p);
      const muted = !!chosen && chosen.properties.h3_index !== p.h3_index;
      const unavailable = metric === 'change' && p.change_pct == null || unknown;
      return { fillColor: color, weight: resolution === 9 ? .6 : 1, opacity: muted ? .45 : .8, color: '#f4f6f7',
        fillOpacity: unavailable ? (muted ? .17 : .28) : muted ? .38 : .70,
        className: ['market-shape', 'market-cell', unavailable ? 'market-shape-unknown' : '', muted ? 'market-shape-muted' : ''].filter(Boolean).join(' ') };
    }
    const group = L.geoJSON({ type: 'FeatureCollection', features } as unknown as GeoJSON.GeoJsonObject, {
      style: feature => feature ? style(feature as unknown as MarketFeature) : {},
      onEachFeature: (item, path) => {
        const feature = item as unknown as MarketFeature;
        const p = feature.properties;
        const detail = metric === 'change' ? (p.change_pct == null ? `Мало истории · ${p.paired_count ?? 0} пар` : `${deltaText(p.change_pct)} · ${p.paired_count} пар`)
          : metric === 'density' ? `${formatNum(p.listings_count)} объявл.`
          : metric === 'urban_quality' ? (p.infrastructure_available ? `${formatDecimal(getUrbanQuality(p))} / 100` : 'Нет индекса')
          : metric === 'liquidity' ? (p.liquidity_pct == null ? 'Статус неизвестен' : `${formatDecimal(getLiquidityPct(p))}% снято`)
          : `${formatNum(getMedianPrice(p))} ₽/м²`;
        const tooltip = document.createElement('span');
        tooltip.textContent = detail;
        path.bindTooltip(tooltip, { sticky: true, className: 'market-tooltip' });
        path.on({ mouseover: () => (path as L.Path).setStyle({ weight: 2, color: '#215599' }),
          mouseout: () => group.resetStyle(path as L.Path),
          click: () => openSelection({ cell: p.h3_index, point: [p.centroid_lat, p.centroid_lon] }) });
      },
    }).addTo(map);
    return () => { group.remove(); };
  }, [features, metric, scale, resolution, openSelection, chosen]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !chosen) return;
    const highlight = L.geoJSON(chosen.geometry as unknown as GeoJSON.GeoJsonObject, {
      interactive: false, style: { color: '#1e5ab4', weight: 3, fillOpacity: 0 },
    }).addTo(map);
    return () => { highlight.remove(); };
  }, [chosen, metric]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !pins.length) return;
    const groups = L.layerGroup().addTo(map);
    pins.forEach((pin, index) => {
      const area = byCell.get(pin.cell);
      if (!area) return;
      const color = index === 0 ? '#24498a' : '#985630';
      L.geoJSON(area.geometry as unknown as GeoJSON.GeoJsonObject, { interactive: false,
        style: { color, weight: 3, fillOpacity: 0 },
      }).addTo(groups);
      L.marker([area.properties.centroid_lat, area.properties.centroid_lon], {
        icon: L.divIcon({ className: 'market-pin-tag', html: index === 0 ? 'А' : 'Б', iconSize: [23, 23] }),
        interactive: false, keyboard: false,
      }).addTo(groups);
    });
    return () => { groups.remove(); };
  }, [pins, byCell, metric]);

  const onMarkers = useCallback((items: ListingSnapshot[]) => setMarkers(items), []);
  useEffect(() => {
    const group = mapPoints.current;
    if (!group || !visible) return;
    group.clearLayers();
    const positions = new Map<string, { lat: number; lon: number; listings: ListingSnapshot[] }>();
    for (const row of markers) {
      if ((row.city || selectedCity) !== selectedCity || selectedCity === 'engels' && row.city !== 'engels') continue;
      const lat = row.latitude, lon = row.longitude;
      if (lat == null || lon == null || !Number.isFinite(lat) || !Number.isFinite(lon)) continue;
      const id = `${lat},${lon}`;
      if (!positions.has(id)) positions.set(id, { lat, lon, listings: [] });
      positions.get(id)!.listings.push(row);
    }
    for (const { lat, lon, listings } of positions.values()) {
      const content = document.createElement('div');
      for (const row of listings) {
        const link = document.createElement('a');
        link.href = row.url;
        link.rel = 'noopener noreferrer'; link.target = '_blank';
        link.textContent = `${row.address} · ${formatRub(row.price)}`;
        content.append(link);
      }
      L.circleMarker([lat, lon], { pane: 'markerPane', radius: 6 + Math.min(listings.length - 1, 5), weight: 2,
        color: '#ffffff', fillColor: '#164e93', fillOpacity: 1, bubblingMouseEvents: false,
      }).bindPopup(content, { className: 'market-marker-popup' }).addTo(group);
    }
    return () => { group.clearLayers(); };
  }, [markers, visible, selectedCity]);

  const locateListing = (row: ListingSnapshot) => {
    const map = mapRef.current;
    if (!map || row.latitude == null || row.longitude == null) return;
    const point = L.latLng(row.latitude, row.longitude);
    if (mobileMap()) setDetent('middle');
    map.setView(point, 16, { animate: false });
    mapPoints.current?.eachLayer(item => {
      const m = item as L.CircleMarker;
      if (m.getLatLng().equals(point)) m.openPopup();
    });
  };

  const togglePin = (selection: MapSelection) => {
    const next = pins.some(p => p.cell === selection.cell) ? pins.filter(p => p.cell !== selection.cell) : [...pins.slice(0, 1), selection];
    if (districtMode) {
      setPair({ ids: next.map(pin => pin.cell), open: compare && next.length === 2 });
      return;
    }
    savedPins.current.set(`${selectedCity}:${scope}`, next);
    setPins(next);
  };
  const openCompare = (trigger?: HTMLElement) => {
    if (compare) { closeDrawer(); return; }
    drawerTrigger.current = trigger ?? document.activeElement as HTMLElement | null;
    if (districtMode) {
      setSelected(undefined);
      setPair({ ids: pins.map(pin => pin.cell), open: pins.length === 2 });
    }
    setCompare(true);
    setControlsOpen(false);
    setDetent('middle');
    mapShell.current?.querySelector('.map-sheet-content')?.scrollTo(0, 0);
  };
  const canSelectCenter = districtMode ? districts.boundaryStatus === 'ready' : !!data && layer.status === 'ready';
  useEffect(() => {
    if (!visible || controlsOpen || detent === 'peek' && mobileMap() || (!selected && !compare)) return;
    const id = compare ? 'market-map-compare' : 'market-map-area';
    const target = mapShell.current?.querySelector<HTMLElement>(`[data-testid="${id}"]`);
    if (target && !target.contains(document.activeElement)) target.focus({ preventScroll: true });
  }, [visible, selected?.cell, compare]);

  useEffect(() => {
    if (!visible || detent === 'peek' || controlsOpen || compare || !mobileMap()) return;
    const map = mapRef.current;
    const point = pendingSearch.current?.point ?? (radarTarget ? addressMarker.current?.getLatLng() : undefined) ?? selected?.point;
    if (!map || !point) return;
    const id = requestAnimationFrame(() => map.panInside(point, { ...selectionPadding(map, detent), animate: false }));
    return () => cancelAnimationFrame(id);
  }, [visible, detent, controlsOpen, compare, selected?.cell, selected?.point, radarTarget, fullscreen, selectionPadding]);

  useEffect(() => {
    if (!visible || !(fullscreen || controlsOpen || selected || compare || detent !== 'peek' && mobileMap())) return;
    function escape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented || event.target instanceof HTMLSelectElement) return;
      if (event.target instanceof HTMLElement && event.target.closest('dialog[open]')) return;
      event.preventDefault();
      if (controlsOpen) closeFilters();
      else if (mobileMap() && detent === 'full') { setDetent('middle'); sheetHandle.current?.focus({ preventScroll: true }); }
      else if (selected || compare) closeDrawer();
      else if (mobileMap() && detent === 'middle') { setDetent('peek'); sheetHandle.current?.focus({ preventScroll: true }); }
      else { setFullscreen(false); fullscreenTrigger.current?.focus({ preventScroll: true }); }
    }
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [visible, fullscreen, controlsOpen, selected, compare, closeDrawer, detent]);

  const view = CITY_MAP_VIEW[selectedCity] ?? CITY_MAP_VIEW.moscow;
  const title = marketLayerAvailable ? 'Карта рынка' : 'Карта Энгельса';
  const recenter = selectedCity === 'engels' ? 'Вернуться к центру Энгельса' : 'Вернуться к центру города';
  const tools = <div className="market-interaction">
    <button ref={fullscreenTrigger} type="button" className="market-float market-center" aria-label={fullscreen ? 'Выйти из полноэкранного режима' : 'На весь экран'}
      title={fullscreen ? 'Выйти из полноэкранного режима' : 'На весь экран'}
      onClick={event => { event.currentTarget.focus({ preventScroll: true }); setFullscreen(value => !value); }}>
      {fullscreen ? <Minimize size={17} aria-hidden="true" /> : <Maximize size={17} aria-hidden="true" />}
    </button>
    <button type="button" className="market-float market-center" aria-label={recenter} title={recenter}
      onClick={() => { if (mobileMap() && !controlsOpen) setDetent('peek'); mapRef.current?.setView(view.center, view.zoom, { animate: motion() }); }}>
      <LocateFixed size={19} aria-hidden="true" />
    </button>
    {marketLayerAvailable && <button type="button" className="market-float market-center" aria-label="Выбрать область в центре" title="Выбрать область в центре" onClick={() => {
      const center = mapRef.current?.getCenter();
      if (center && canSelectCenter) selectAt({ point: [center.lat, center.lng], label: 'Область в центре карты' });
    }} disabled={!canSelectCenter}><MapPin size={19} aria-hidden="true" /></button>}
      {districtMode && districts.metadata && <MapLegend mobileMount={legendMount} key={selectedCity + ":districts"} title={`Районы · ${metric === 'change' ? 'Изменение цен' : metric === 'density' ? 'Число объявлений' : 'Цена за м², ₽'}`}>
        <p className="market-muted">{districts.metadata.scope}</p>
        <p className="market-muted"><DistrictReportPeriod report={districts.report} period={period}/></p>
        {districts.status === 'ready' && metric === 'change' && changeBands.map(band => <div className="market-swatch" key={band.label}><i style={{ backgroundColor: band.color }}/>{band.label}</div>)}
        {districts.status === 'ready' && metric !== 'change' && [...districts.rows.values()].some(row => metric === 'density' ? row.listings_count > 0 : row.median_price_per_m2 != null) &&
          districtScale.bands.map(({from,to,color})=><div className="market-swatch" key={color}><i style={{backgroundColor:color}}/>{from == null && to == null ? 'Один диапазон' : from == null ? `До ${formatNum(to)}` : to == null ? `От ${formatNum(from)}` : `${formatNum(from)} – ${formatNum(to)}`}</div>)}
        <div className="market-swatch"><i style={{ backgroundColor: '#78818d' }} aria-hidden="true"/>Нет данных или мало наблюдений</div>
        <p className="market-muted">Источник границ: <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap contributors (ODbL)</a>, снимок получен {radarDayLabel(districts.metadata.retrieved_on)}.</p>
      </MapLegend>}
      {!districtMode && layer.status === 'ready' && data && <MapLegend mobileMount={legendMount} key={selectedCity + ":zones"} title={metric === 'change' ? 'Изменение цен' : scale.title}>
        {metric === 'change' ? <>
          <p className="market-muted">{data.period_start && data.period_end ? `${marketDate(data.period_start)} — ${marketDate(data.period_end)}` : 'Нет дат наблюдений.'}</p>
          {changeBands.map(band => <div className="market-swatch" key={band.label}><i style={{ backgroundColor: band.color }} />{band.label}</div>)}
          <p className="market-muted">Изменение цен тех же объявлений. Не менее {data.min_pairs ?? 3} пар наблюдений. Не цены сделок.</p>
          {!features.some(f => f.properties.change_pct != null) && <p className="market-muted">Нет областей с достаточной историей за этот период.</p>}
        </> : <>
          {(metric === 'urban_quality' ? features.some(f => f.properties.infrastructure_available) : metric === 'liquidity' ? features.some(f => f.properties.liquidity_pct != null) : features.length > 0) ? scale.bands.map(({ from, to, color }) => <div className="market-swatch" key={color}><i style={{ backgroundColor: color }} />{from == null && to == null ? 'Один диапазон' : from == null ? `До ${formatNum(to)}` : to == null ? `От ${formatNum(from)}` : `${formatNum(from)} – ${formatNum(to)}`}</div>) : <p className="market-muted">Нет зон с данными по выбранным фильтрам.</p>}
          <p className="market-muted">{metric === 'urban_quality' ? 'Серые ячейки — индекса нет. Индекс инфраструктуры из готового слоя. Фильтры меняют видимые области, а не значения индекса.'
            : metric === 'liquidity' ? 'Доля снятых среди объявлений с известным статусом после фильтров. Снятое объявление не равно сделке.'
              : 'Данные выгрузки после фильтров. Зоны карты не являются официальными районами.'}</p>
        </>}
      </MapLegend>}
  </div>;
  const canvas = <div ref={mapContainer} className="market-map" role="region" aria-label="Карта недвижимости" aria-describedby="market-keyboard-help" data-testid="market-map" />;
  const tileWarning = tileError && <div role="status" className="market-tile-warning">
    <p>Не удалось загрузить карту улиц.</p>
    <button type="button" className="control-button mt-2" onClick={() => { setTileError(false); tiles.current?.redraw(); }}>Повторить</button>
  </div>;
  if (!marketLayerAvailable) {
    return <section ref={mapShell} className="market-canvas market-base-only" aria-labelledby="market-title" data-fullscreen={fullscreen}>
      {canvas}{tools}<h1 id="market-title" className="sr-only">{title}</h1>
      <p id="market-keyboard-help" className="sr-only">Перемещайтесь стрелками, меняйте масштаб клавишами плюс и минус.</p>
      <MapSheet detent={detent} onDetent={setDetent} handleRef={sheetHandle}
        description={<><strong>{title}</strong><span>{tileError ? 'Карта улиц не загрузилась' : 'Только карта улиц'}</span></>}>
        <div className="market-float market-nav">
          <p className="market-caption" aria-hidden="true">{title}</p>
          <p className="market-muted">Слой рынка Энгельса пока недоступен.</p>
          <p className="market-muted">Координаты объявлений не подтверждены.</p>
          {onOpenObservations && <button type="button" className="control-button mt-2" onClick={onOpenObservations}>Смотреть объявления</button>}
          {onOpenArchive && <button type="button" className="control-button mt-2" onClick={onOpenArchive}>Открыть архив цен</button>}
          {tileWarning}
        </div>
      </MapSheet>
    </section>;
  }

  const targetBanner = radarTarget && !controlsOpen && <div className="market-radar-target" data-testid="radar-map-target" data-offer-id={radarTarget.offer_id} data-source={radarTarget.source}>
        <MapPin size={16} aria-hidden="true" />
        <div><p><strong>{initialListingOrigin === 'favorites' ? 'Сохранённое объявление' : selectedCity === 'engels' ? 'Наблюдение из радара' : 'Предложение из радара'}</strong></p><p>{radarTarget.address}</p><p className="market-muted">{formatRub(radarTarget.actual_price)} · {SOURCE_NAMES[radarTarget.source ?? ''] ?? 'Выгрузка'} · №{radarTarget.offer_id}</p>
          <p className="market-muted">Фильтры карты не изменены.</p>
          {onEvaluateListing && <div><button type="button" className="link-action market-return-offer" onClick={onEvaluateListing}>Сравнить с оценкой</button></div>}
          {onReturnToOffer && <button type="button" className="link-action market-return-offer" onClick={onReturnToOffer}><ArrowLeft size={16} aria-hidden="true" /> Назад к объявлению</button>}
        </div>
        <button type="button" className="market-clear-target" aria-label="Снять выделение объекта" onClick={() => {
          setRadarTarget(undefined); addressMarker.current?.remove(); pendingSearch.current = null; onDismissTarget?.();
        }}><X size={15} aria-hidden="true" /></button>
      </div>;

  const visibleCount = districtMode ? districts.report?.listings_count : data?.listings_count;
  const areaSummary = notice || (tileError ? 'Карта улиц не загрузилась' : '') || (visibleCount == null ? (districtMode ? districts.status === 'error' || districts.boundaryStatus === 'error' : layer.status === 'error') ? 'Данные не загрузились' : 'Загружаем данные…' :
    `${formatNum(visibleCount)} объявл. · ${districtMode ? `${districts.features.length} районов` : `Зон: ${formatNum(data?.features.length)}`}`);
  const filterButton = (inSheet: boolean) => <button ref={inSheet ? sheetFilter : filterTrigger} type="button"
    className={inSheet ? "theme-control map-peek-filter" : "control-button map-settings-filter"} aria-expanded={controlsOpen}
    aria-controls={controlsOpen ? "map-controls" : undefined}
    aria-label={inSheet ? `Фильтры${filterCount ? ` · ${filterCount}` : ''}` : undefined}
    onClick={openFilters}>
    <SlidersHorizontal size={17} aria-hidden="true" />{!inSheet && <span>Фильтры</span>}{filterCount > 0 && (inSheet ? <span aria-hidden="true">{filterCount}</span> : ` · ${filterCount}`)}
  </button>;
  const inspection = districtMode ? <DistrictPanels layer={districts} selected={selected} compare={compare} pins={pins} onClose={closeDrawer} onToggle={togglePin} onCompare={()=>openCompare()} onRetry={()=>setRefresh(value=>value+1)}/>
    : compare ? <MarketMapCompare pins={pins} features={features} onClose={closeDrawer} onRemove={togglePin} />
    : selected && <MarketMapArea key={`${selected.cell}:${JSON.stringify(query)}:${minListings}:${refresh}`}
      selection={selected} feature={chosen} query={query} pins={pins} observations={markers.length} onCompare={togglePin}
      onClose={closeDrawer} onMarkers={onMarkers} onLocate={locateListing} requestKey={refresh}
      onEvaluate={onEvaluateHexagon && selected.point ? () => onEvaluateHexagon(selected.point![0], selected.point![1], selected.cell) : undefined} />;
  return <section ref={mapShell} className="market-canvas" aria-labelledby="market-title" data-fullscreen={fullscreen}
    data-drawer={!!selected || compare} data-controls={controlsOpen} data-nav-compact={desktopCompact && !controlsOpen}>
    {canvas}{tools}<h1 id="market-title" className="sr-only">{title}</h1>
    <p id="market-keyboard-help" className="sr-only">Перемещайтесь стрелками. Чтобы открыть данные, нажмите «Выбрать область в центре».</p>
    <div className="market-search" data-map-occluder>
      {districtMode ? <DistrictSearch key={selectedCity} features={districts.features} onSelect={selectDistrict}/>
        : <AddressSearch key={selectedCity} inputId="market-location" label="Поиск адреса" city={selectedCity} selectedLabel={locationLabel}
          onDraftChange={ignoreDraft} suggestions={noSuggestions} onSelect={locateAddress} />}
    </div>
    <MapSheet detent={detent} onDetent={next => {
      if (controlsOpen && next !== 'full') setControlsOpen(false);
      setDetent(next);
    }} handleRef={sheetHandle} actions={<>{filterButton(true)}<span ref={setLegendMount} className="market-mobile-legend-anchor"/></>} description={<>
      <strong>{compare ? 'Сравнение' : selected?.label ?? metrics.find(option => option.id === metric)?.label}</strong>
      <span aria-live="polite">{areaSummary}</span></>}>
      <div className="market-inspection"><div className="market-target-slot">{targetBanner}
        {targetUnavailable && onReturnToOffer && !controlsOpen && <div className="market-radar-target market-radar-target-unavailable">
          <p role="status">Точка этого объявления недоступна.</p>
          <button type="button" className="link-action market-return-offer" onClick={onReturnToOffer}><ArrowLeft size={16} aria-hidden="true" /> Назад к объявлению</button>
        </div>}
      </div>{inspection}</div>
      <div className="market-settings">
      <div className="market-float market-nav">
        <header className="market-nav-head">
          <p className="market-caption" aria-hidden="true">{title}</p>
          <button type="button" className="theme-control" aria-label={desktopCompact ? 'Развернуть настройки карты' : 'Свернуть настройки карты'}
            aria-controls="market-controls-content" aria-expanded={!desktopCompact || controlsOpen} onClick={() => { if (controlsOpen) closeFilters(); setDesktopCompact(value => !value); }}>
            <PanelLeft size={17} aria-hidden="true" />
          </button>
        </header>
        <div className="market-nav-content" id="market-controls-content">
      {districtsAvailable && <div className="district-mode" role="group" aria-label="Границы на карте">
        <button type="button" className="control-button" aria-pressed={!districtMode} onClick={() => setPublicFilters({ geography: undefined })}>По зонам</button>
        <button type="button" className="control-button" aria-pressed={districtMode} onClick={() => setPublicFilters({ geography: 'districts' })}>Районы</button>
      </div>}
      <div className="market-nav-actions">
        {filterButton(false)}
        <button ref={compareTrigger} type="button" className="control-button" aria-pressed={compare} onClick={event => openCompare(event.currentTarget)}>
          <Columns2 size={16} aria-hidden="true" />
          {districtMode ? 'Сравнить районы' : 'Сравнить области'}{pins.length > 0 && ` · ${pins.length}`}</button>
      </div>
      <label className="market-metric"><span>Слой</span><select aria-label="Слой карты" value={metric} onChange={event => setPublicFilters({ layer: event.target.value })}>
        {(districtMode ? metrics.filter(item => ['price','density','change'].includes(item.id)) : metrics).map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
      </select></label>
      {(metric === 'change' || districtMode) && <label className="market-metric market-period"><span>Период</span><select aria-label={districtMode ? 'Период сравнения районов' : 'Период изменения цен'} value={period} onChange={event => setPublicFilters({ period: event.target.value })}>
        {periodDays.map(days => <option value={days} key={days}>{days} дней</option>)}
      </select></label>}
      {controlsOpen && <form id="map-controls" aria-label="Фильтры карты" className="market-filters" onSubmit={event => {
        event.preventDefault();
        const values = marketFilters(draft);
        setFiltersInvalid(!values);
        if (values) {
          const { rooms, ...localBounds } = values;
          setBounds(localBounds);
          setPublicFilters({ rooms: rooms == null ? undefined : String(rooms) });
          closeFilters(); setNotice('');
          announceAction('filtersApplied');
        }
      }}>
        <div className="market-bounds">
          {filtersLabels.map(([key, label]) => <label key={key}>{label}, {key.includes('price') ? '₽' : 'м²'}<input type="number" min="0" step="any" value={draft[key]}
            onChange={event => { setDraft(value => ({ ...value, [key]: event.target.value })); setFiltersInvalid(false); }} /></label>)}
          <label>Комнаты<select value={draft.rooms} onChange={event => setDraft(value => ({ ...value, rooms: event.target.value }))}>
            <option value="">Любые</option><option value="0">Студия</option>
            {Array.from({ length: 10 }, (_, index) => <option value={index + 1} key={index}>{index + 1}</option>)}
          </select></label>
          {!districtMode && <><label>В ячейке<select value={minListings} onChange={event => setPublicFilters({ min: event.target.value })} id="min-listings-select">
            {[1, 3, 5, 10].map(count => <option key={count} value={count}>От {count}</option>)}
          </select></label>
          <label>Масштаб<select value={resolution} onChange={event => setPublicFilters({ scale: event.target.value })}>
            <option value="8">Ячейки ≈460 м</option><option value="9">Ячейки ≈170 м</option>
          </select></label></>}
          <label>Объявления<select value={slice} onChange={event => setPublicFilters({ status: event.target.value })}>
            {(['all', 'active', 'closed'] as const).map(key => <option key={key} value={key}>{SLICE_LABELS[key]}</option>)}
          </select></label>
        </div>
        {filtersInvalid && <p role="alert" className="market-muted">Проверьте границы: нижняя не может превышать верхнюю. Площадь до 500 м².</p>}
        <div className="market-nav-actions">
          <button type="submit" className="estimate-button">Применить фильтры</button>
          <button type="button" className="control-button" onClick={() => {
            const changed = filterCount > 0 || room !== '';
            setDraft(emptyMarketFilters); setBounds({}); setPublicFilters({ rooms: undefined }); setFiltersInvalid(false); setNotice('');
            if (changed) announceAction('filtersReset');
          }}>Сбросить</button>
        </div>
      </form>}
        </div>
      </div>

    <div className="market-bottom">
      {tileWarning}
      <div className="market-float market-status">
        <div aria-live="polite">
          {districtMode ? districts.boundaryStatus === 'error' ? <p role="alert">Не удалось загрузить границы районов.</p>
            : districts.boundaryStatus === 'loading' ? <p>Загружаем границы районов…</p>
            : districts.status === 'error' ? <p role="alert">Границы есть. Не удалось загрузить наблюдения.</p>
            : districts.status === 'loading' ? <p>Загружаем наблюдения по районам…</p>
            : <><p><strong>{formatNum(districts.report?.listings_count)}</strong> объявл. · {districts.features.length} районов</p>
              <p className="market-muted"><DistrictReportPeriod report={districts.report} period={period}/></p></>
            : layer.status === 'loading' ? <p>Загружаем данные карты…</p> : layer.status === 'error' ? <p role="alert">Не удалось загрузить данные карты.</p>
            : data?.features.length ? <><p><strong>{formatNum(data.listings_count)}</strong> объявл. · Зон: {formatNum(data.features.length)}</p>
              <p className="market-muted">Последнее наблюдение: {marketDate(data.observed_at)}</p>
              {metric === 'change' && <p className="market-muted">{data.period_end ? `Период до ${marketDate(data.period_end)}` : 'Нет дат для сравнения'} · Зон с историей: {formatNum(features.filter(f => f.properties.change_pct != null).length)}</p>}</>
              : <p role="status">{selectedCity === 'engels' && !data ? 'Подтверждённой выборки для карты Энгельса нет.' : 'Нет областей с такими фильтрами.'}</p>}
          {notice && <p role="status" className="market-muted">{notice}</p>}
        </div>
        <button type="button" className="theme-control" disabled={districtMode ? districts.boundaryStatus === 'loading' || districts.status === 'loading' : layer.status === 'loading'} aria-label="Обновить карту" title="Обновить карту" onClick={() => setRefresh(value => value + 1)}><RefreshCw size={17} aria-hidden="true" /></button>
      </div>
    </div>

      </div>
    </MapSheet>
  </section>;
}
