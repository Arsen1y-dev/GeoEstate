import React, { createContext, use, useState, useEffect, useCallback, useMemo } from 'react';
import { ModelInfo, ValuationPrefill } from '../types';
import { checkHealth, fetchModelInfo } from '../api';
import { runWithViewTransition } from '../components/ViewTransition';

export type TabId = 'calculator' | 'map' | 'anomalies' | 'about';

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
  };
  actions: {
    setActiveTab: (tab: TabId) => void;
    setSelectedCity: (city: string) => void;
    toggleDarkMode: () => void;
    openInCalculator: (preset: ValuationPrefill) => void;
    clearPrefill: () => void;
  };
  meta: {
    cityLabels: Record<string, string>;
    modelInfo: ModelInfo | null;
  };
}

export const GeoEstateContext = createContext<GeoEstateContextValue | null>(null);

const BASE_CITY_NAMES: Record<string, string> = {
  moscow: 'Москва',
  spb: 'Санкт-Петербург',
  saratov: 'Саратов',
};

const THEME_STORAGE_KEY = 'geoestate-theme';

function initialDarkMode() {
  const savedTheme = localStorage.getItem(THEME_STORAGE_KEY);
  if (savedTheme === 'light' || savedTheme === 'dark') return savedTheme === 'dark';
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

export const GeoEstateProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [activeTab, setActiveTabRaw] = useState<TabId>('calculator');
  const [selectedCity, setSelectedCityRaw] = useState<string>('moscow');
  const [isDarkMode, setIsDarkMode] = useState(initialDarkMode);
  const [isBackendHealthy, setIsBackendHealthy] = useState<boolean>(false);
  const [prefillData, setPrefillData] = useState<ValuationPrefill | null>(null);
  const [modelInfo, setModelInfo] = useState<ModelInfo | null>(null);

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

  // Fetch live modelInfo (including per-city sample counts) on mount & when backend becomes healthy
  useEffect(() => {
    let mounted = true;
    fetchModelInfo()
      .then((info) => {
        if (mounted) setModelInfo(info);
      })
      .catch(() => {
        // Backend offline; keep clean city names without stale hardcoded numbers
      });
    return () => {
      mounted = false;
    };
  }, [isBackendHealthy]);

  const cityLabels = useMemo<Record<string, string>>(() => {
    const labels: Record<string, string> = {};
    for (const [cityKey, baseName] of Object.entries(BASE_CITY_NAMES)) {
      labels[cityKey] = baseName;
    }
    return labels;
  }, [modelInfo]);

  const setActiveTab = useCallback((tab: TabId) => {
    runWithViewTransition('tab-fade', () => {
      setActiveTabRaw(tab);
    });
  }, []);

  const setSelectedCity = useCallback((city: string) => {
    runWithViewTransition('tab-fade', () => {
      setSelectedCityRaw(city);
    });
  }, []);

  const toggleDarkMode = useCallback(() => {
    const next = !isDarkMode;
    localStorage.setItem(THEME_STORAGE_KEY, next ? 'dark' : 'light');
    setIsDarkMode(next);
  }, [isDarkMode]);

  const openInCalculator = useCallback((preset: ValuationPrefill) => {
    runWithViewTransition('nav-forward', () => {
      setPrefillData(preset);
      setActiveTabRaw('calculator');
    });
  }, []);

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
      },
      actions: {
        setActiveTab,
        setSelectedCity,
        toggleDarkMode,
        openInCalculator,
        clearPrefill,
      },
      meta: {
        cityLabels,
        modelInfo,
      },
    }),
    [
      activeTab,
      selectedCity,
      isDarkMode,
      isBackendHealthy,
      prefillData,
      cityLabels,
      modelInfo,
      setActiveTab,
      setSelectedCity,
      toggleDarkMode,
      openInCalculator,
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
