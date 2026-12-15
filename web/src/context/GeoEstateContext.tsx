import React, { createContext, use, useState, useRef, useEffect, useCallback, useMemo } from 'react';
import { CityModelSummary, ModelInfo, ValuationPrefill } from '../types';
import { checkHealth, fetchEngelsCapabilities, fetchModelInfo } from '../api';
import { runWithViewTransition } from '../components/ViewTransition';

import { cityId, readDashboardRoute, routeSearch, validFilters, type DashboardRoute, type FilterQuery, type NavigationDetails, type OfferTrail, type TabId } from '../utils/dashboardRoute';
import { CITY_NAMES, cityForecastAvailable } from '../utils/cities.mjs';
import { saveRadarBudget } from '../utils/valuationIntent';
import { fetchEngelsArchive, type EngelsArchive } from '../utils/engelsArchive';
export type { TabId } from '../utils/dashboardRoute';

const routeKey = (tab: TabId, city: string) => `${tab}:${city}`;
const EMPTY_FILTERS: FilterQuery = {};
const districtRouteKey = (city: string) => 'geoestate-district-filters-v1:' + city;

// A link and browser history always win. Use these public filters only when
// returning via the Map tab after a reload on another section or city.
function districtFilters(city: string) {
  try {
    const filters = validFilters('map', new URLSearchParams(sessionStorage.getItem(districtRouteKey(city)) ?? ''));
    if (filters.geography === 'districts') return filters;
  } catch { /* The in-memory cache still works. */ }
  return EMPTY_FILTERS;
}
const loadRoute = () => readDashboardRoute(window.location.search, window.history.state);

/**
 * Structured Context Interface following /vercel-composition-patterns:
 * state-context-interface ({ state, actions, meta }) + react19-no-forwardref (use()).
 */
export interface GeoEstateContextValue {
  state: {
    activeTab: TabId;
    selectedCity: string;
    isDarkMode: boolean;
    isBackendHealthy: boolean;
    prefillData: ValuationPrefill | null;
    route: DashboardRoute;
    filterCache: Readonly<Record<string, FilterQuery>>;
  };
  actions: {
    setActiveTab: (tab: TabId) => void;
    setSelectedCity: (city: string) => void;
    toggleDarkMode: () => void;
    openInCalculator: (preset: ValuationPrefill, trail?: OfferTrail) => void;
    openInMap: (city: string, details?: NavigationDetails) => void;
    openRadarBudget: (budget: number) => void;
    clearRadarBudget: () => void;
    setRadarTrail: (trail?: OfferTrail) => void;
    setFavoriteTrail: (trail: OfferTrail) => void;
    setSectionFilters: (tab: TabId, patch: Record<string, string | undefined>) => void;
    returnToOffer: (trail: OfferTrail) => void;
    clearMapTarget: () => void;
    clearPrefill: () => void;
  };
  meta: {
    cityLabels: Record<string, string>;
    modelInfo: Pick<ModelInfo, 'cities'> | null;
    capabilitiesResolved: boolean;
    engelsArchive?: EngelsArchive;
  };
}

export const GeoEstateContext = createContext<GeoEstateContextValue | null>(null);

const THEME_STORAGE_KEY = 'geoestate-theme';

function initialDarkMode() {
  let savedTheme: string | null = null;
  try { savedTheme = localStorage.getItem(THEME_STORAGE_KEY); } catch { /* Storage can be blocked. */ }
  if (savedTheme === 'light' || savedTheme === 'dark') return savedTheme === 'dark';
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

export const GeoEstateProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [route, setRoute] = useState(loadRoute);
  const routeRef = useRef(route);
  const filterCache = useRef<Record<string, FilterQuery>>({ [routeKey(route.tab, route.city)]: route.filters });
  const activeTab = route.tab, selectedCity = route.city;
  useEffect(() => {
    if (route.tab !== 'map') return;
    try {
      const key = districtRouteKey(route.city);
      if (route.filters.geography === 'districts') {
        sessionStorage.setItem(key, new URLSearchParams(validFilters('map', route.filters)).toString());
      } else sessionStorage.removeItem(key);
    } catch { /* Restricted session storage. */ }
  }, [route]);
  const applyRoute = useCallback((next: DashboardRoute, write?: 'push' | 'replace') => {
    routeRef.current = next;
    filterCache.current[routeKey(next.tab, next.city)] = next.filters;
    if (write) {
      const current = window.history.state;
      const history = { ...(current && typeof current === 'object' ? current : {}), geoestate: next.details };
      const url = write === 'replace' ? undefined : routeSearch(next);
      if (write === 'push') window.history.pushState(history, '', url);
      else window.history.replaceState(history, '');
    }
    setRoute(next);
  }, []);
  const navigate = useCallback((tab: TabId, city: string, details: NavigationDetails = {}, restoreFilters?: FilterQuery) => {
    const current = routeRef.current;
    const filters = restoreFilters ?? filterCache.current[routeKey(tab, city)] ?? (tab === 'map' ? districtFilters(city) : EMPTY_FILTERS);
    const next = { tab, city, filters, details };
    if (tab === current.tab && city === current.city && JSON.stringify(details) === JSON.stringify(current.details)) return;
    applyRoute(next, 'push');
  }, [applyRoute]);
  useEffect(() => {
    const canonicalize = (next: DashboardRoute) => {
      const current = window.location.search;
      const clean = routeSearch(next);
      const oldHash = window.location.hash;
      const hash = oldHash === '#main-content' ? oldHash : '';
      if ((current && current !== clean) || oldHash !== hash) {
        window.history.replaceState(window.history.state, '', (current ? clean : window.location.pathname) + hash);
      }
    };
    canonicalize(routeRef.current);
    const pop = () => {
      const next = loadRoute();
      canonicalize(next);
      setPrefillData(null);
      applyRoute(next);
    };
    window.addEventListener('popstate', pop);
    return () => window.removeEventListener('popstate', pop);
  }, [applyRoute]);
  const [isDarkMode, setIsDarkMode] = useState(initialDarkMode);
  const [isBackendHealthy, setIsBackendHealthy] = useState<boolean>(false);
  const [prefillData, setPrefillData] = useState<ValuationPrefill | null>(null);
  const [generalInfo, setGeneralInfo] = useState<ModelInfo | null>(null);
  const [engelsInfo, setEngelsInfo] = useState<CityModelSummary | null>();
  const [generalResolved, setGeneralResolved] = useState(false);
  const engelsSelected = selectedCity === 'engels';
  const capabilitiesResolved = engelsSelected ? engelsInfo !== undefined : generalResolved;
  const modelInfo = useMemo(() => {
    if (engelsInfo === undefined) return generalInfo;
    // A failed scoped request must not grant old capabilities from another response.
    const cities = { ...generalInfo?.cities };
    if (engelsInfo) cities.engels = engelsInfo;
    else delete cities.engels;
    return { cities };
  }, [engelsInfo, generalInfo]);
  const [archiveResolved, setArchiveResolved] = useState(false);
  const [staticEngels, setStaticEngels] = useState<EngelsArchive>();

  useEffect(() => {
    document.documentElement.classList.toggle('dark', isDarkMode);
  }, [isDarkMode]);

  useEffect(() => {
    let mounted = true;
    const verifyHealth = async () => {
      try {
        const res = await checkHealth();
        if (mounted) {
          setIsBackendHealthy((res.status === 'healthy' || res.status === 'ok') && res.model_loaded);
        }
      } catch {
        if (mounted) setIsBackendHealthy(false);
      }
    };

    verifyHealth();
    const interval = setInterval(verifyHealth, 15000);
    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, []);

  // An Engels catalogue can exist without a forecast process. Its scoped
  // metadata request does not depend on an unrelated city's trained model.
  useEffect(() => {
    let mounted = true;
    if (engelsSelected) {
      void fetchEngelsCapabilities().then(info => { if (mounted) setEngelsInfo(info); })
        .catch(() => { if (mounted) setEngelsInfo(null); });
    } else {
      void fetchModelInfo().then(info => { if (mounted) setGeneralInfo(info); })
        .catch(() => { if (mounted) setGeneralInfo(null); })
        .finally(() => { if (mounted) setGeneralResolved(true); });
    }
    return () => { mounted = false; };
  }, [isBackendHealthy, engelsSelected]);

  useEffect(() => {
    const controller = new AbortController();
    let mounted = true;
    const timeout = window.setTimeout(() => controller.abort(), 4500);
    void fetchEngelsArchive(controller.signal).then(result => {
      if (mounted && !controller.signal.aborted) setStaticEngels(result);
    }).catch(() => undefined).finally(() => {
      if (mounted) setArchiveResolved(true);
      window.clearTimeout(timeout);
    });
    return () => { mounted = false; window.clearTimeout(timeout); controller.abort(); };
  }, []);

  // The published archive remains available when the live feed is enabled.
  const engelsArchive = staticEngels;
  // Availability belongs to individual features, not to the city selector.
  const cityLabels = CITY_NAMES;

  const setActiveTab = useCallback((tab: TabId) => {
    if (tab === routeRef.current.tab) return;
    runWithViewTransition('tab-fade', () => {
      setPrefillData(null);
      navigate(tab, routeRef.current.city);
    });
  }, [navigate]);

  const setSelectedCity = useCallback((city: string) => {
    if (!cityId(city) || city === routeRef.current.city) return;
    runWithViewTransition('tab-fade', () => {
      setPrefillData(null);
      navigate(routeRef.current.tab, city);
    });
  }, [navigate]);

  const toggleDarkMode = useCallback(() => {
    const next = !isDarkMode;
    try { localStorage.setItem(THEME_STORAGE_KEY, next ? 'dark' : 'light'); } catch { /* Apply for this page only. */ }
    setIsDarkMode(next);
  }, [isDarkMode]);

  const openInCalculator = useCallback((preset: ValuationPrefill, trail?: OfferTrail) => {
    runWithViewTransition('nav-forward', () => {
      navigate('calculator', cityId(preset.city) ?? routeRef.current.city, trail ? { assessment: trail } : {});
      setPrefillData(preset);
    });
  }, [navigate]);

  const openInMap = useCallback((city: string, details?: NavigationDetails) => {
    runWithViewTransition('nav-forward', () => {
      setPrefillData(null);
      navigate('map', cityId(city) ?? routeRef.current.city, details);
    });
  }, [navigate]);

  const setSectionFilters = useCallback((tab: TabId, patch: Record<string, string | undefined>) => {
    const current = routeRef.current;
    if (current.tab !== tab) return;
    const filters = validFilters(tab, new URLSearchParams(Object.entries({ ...current.filters, ...patch })
      .filter((pair): pair is [string, string] => typeof pair[1] === 'string')));
    if (JSON.stringify(filters) !== JSON.stringify(current.filters)) applyRoute({ ...current, filters }, 'push');
  }, [applyRoute]);

  const openRadarBudget = useCallback((ceiling: number) => {
    const city = routeRef.current.city;
    if (!cityForecastAvailable(city, modelInfo)) return;
    const radarBudgetIntent = saveRadarBudget(city, ceiling);
    if (!radarBudgetIntent) return;
    runWithViewTransition('nav-forward', () => navigate('anomalies', city, { radarBudgetIntent }));
  }, [navigate, modelInfo]);

  const clearRadarBudget = useCallback(() => {
    const current = routeRef.current;
    if (current.tab !== 'anomalies' || !current.details.radarBudgetIntent) return;
    const { radarBudgetIntent: _, ...details } = current.details;
    applyRoute({ ...current, details }, 'replace');
  }, [applyRoute]);

  const setRadarTrail = useCallback((trail?: OfferTrail) => {
    const current = routeRef.current;
    if (current.tab === 'anomalies') applyRoute({ ...current, details: { ...current.details, radar: trail } }, 'replace');
  }, [applyRoute]);

  const setFavoriteTrail = useCallback((trail: OfferTrail) => {
    const current = routeRef.current;
    if (current.tab === 'favorites') applyRoute({ ...current, details: { favorites: trail } }, 'replace');
  }, [applyRoute]);

  const returnToOffer = useCallback((trail: OfferTrail) => {
    runWithViewTransition('nav-forward', () => {
      setPrefillData(null);
      navigate(trail.origin, trail.offer.city, trail.origin === 'anomalies' ? { radar: trail, radarBudgetIntent: trail.radarBudgetIntent } : { favorites: trail }, trail.filters);
    });
  }, [navigate]);

  const clearMapTarget = useCallback(() => {
    const current = routeRef.current;
    if (current.tab === 'map' && (current.details.map || current.details.mapIntent)) applyRoute({ ...current, details: {} }, 'replace');
  }, [applyRoute]);

  const clearPrefill = useCallback(() => {
    setPrefillData(null);
  }, []);

  const value = useMemo<GeoEstateContextValue>(
    () => ({
      state: {
        activeTab,
        selectedCity,
        isDarkMode,
        isBackendHealthy,
        prefillData,
        route,
        filterCache: filterCache.current,
      },
      actions: {
        setActiveTab,
        setSelectedCity,
        toggleDarkMode,
        openInCalculator,
        openInMap,
        openRadarBudget,
        clearRadarBudget,
        setRadarTrail,
        setFavoriteTrail,
        setSectionFilters,
        returnToOffer,
        clearMapTarget,
        clearPrefill,
      },
      meta: {
        cityLabels,
        modelInfo,
        capabilitiesResolved: capabilitiesResolved && archiveResolved,
        engelsArchive,
      },
    }),
    [
      activeTab,
      selectedCity,
      isDarkMode,
      isBackendHealthy,
      prefillData,
      route,
      cityLabels,
      modelInfo,
      capabilitiesResolved,
      archiveResolved,
      engelsArchive,
      setActiveTab,
      setSelectedCity,
      toggleDarkMode,
      openInCalculator,
      openInMap,
      openRadarBudget,
      clearRadarBudget,
      setRadarTrail,
      setFavoriteTrail,
      setSectionFilters,
      returnToOffer,
      clearMapTarget,
      clearPrefill,
    ]
  );

  return <GeoEstateContext value={value}>{children}</GeoEstateContext>;
};

/**
 * React 19 `use()` hook consumer (react19-no-forwardref rule).
 */
export function useGeoEstate(): GeoEstateContextValue {
  const ctx = use(GeoEstateContext);
  if (!ctx) {
    throw new Error('useGeoEstate must be used within a GeoEstateProvider');
  }
  return ctx;
}

export function useSectionFilters(tab: TabId) {
  const { state, actions } = useGeoEstate();
  const values = state.filterCache[routeKey(tab, state.selectedCity)] ?? EMPTY_FILTERS;
  const update = useCallback((patch: Record<string, string | undefined>) => actions.setSectionFilters(tab, patch), [actions.setSectionFilters, tab]);
  return [values, update] as const;
}
