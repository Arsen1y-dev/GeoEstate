import React from 'react';
import { Map, House, Radar, BookOpen, MapPin, Sun, Moon, ChevronDown } from 'lucide-react';
import { useGeoEstate, TabId } from '../context/GeoEstateContext';

interface NavbarProps {
  activeTab?: TabId;
  setActiveTab?: (tab: TabId) => void;
  selectedCity?: string;
  setSelectedCity?: (city: string) => void;
  isBackendHealthy?: boolean;
  isDarkMode?: boolean;
  onToggleDarkMode?: () => void;
}

// Preload chunk helper per /vercel-react-best-practices (bundle-preload)
const preloadTabChunk = (tab: TabId) => {
  if (tab === 'calculator') import('./ValuationCalculator');
  else if (tab === 'map') import('./H3Map');
  else if (tab === 'anomalies') import('./AnomaliesRadar');
  else if (tab === 'about') import('./AboutThesis');
};

export const Navbar: React.FC<NavbarProps> = (props) => {
  const ctx = useGeoEstate();
  const activeTab = props.activeTab ?? ctx.state.activeTab;
  const setActiveTab = props.setActiveTab ?? ctx.actions.setActiveTab;
  const selectedCity = props.selectedCity ?? ctx.state.selectedCity;
  const setSelectedCity = props.setSelectedCity ?? ctx.actions.setSelectedCity;
  const isBackendHealthy = props.isBackendHealthy ?? ctx.state.isBackendHealthy;
  const isDarkMode = props.isDarkMode ?? ctx.state.isDarkMode;
  const onToggleDarkMode = props.onToggleDarkMode ?? ctx.actions.toggleDarkMode;
  const cityLabels = ctx.meta.cityLabels;

  const navItems = [
    { id: 'calculator', label: 'Оценка', icon: House },
    { id: 'map', label: 'Карта', icon: Map },
    { id: 'anomalies', label: 'Радар', icon: Radar },
    { id: 'about', label: 'Методика', icon: BookOpen },
  ] as const;
  const status = isBackendHealthy ? 'Сервис оценки доступен' : 'Нет связи с сервисом оценки';
  const theme = isDarkMode ? 'Включить светлую тему' : 'Включить тёмную тему';

  return (
    <header className="app-bar sticky top-0 z-50">
      <a href="#main-content" className="sr-only focus:not-sr-only focus:absolute focus:bg-white focus:text-brand-900 focus:p-3">
        Перейти к содержимому
      </a>
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 grid grid-cols-[1fr_auto] items-center gap-y-2 py-2.5 lg:grid-cols-[1fr_auto_1fr] lg:py-4">
        <div className="flex items-center gap-2.5">
          <img src="/geoestate.svg" alt="" className="w-8 sm:w-9" />
          <span className="font-bold text-lg sm:text-xl tracking-tight">GeoEstate</span>
          <span role="status" title={status} aria-label={status}
            className={`w-2 h-2 rounded-full ${isBackendHealthy ? 'bg-emerald-500' : 'bg-amber-500'}`} />
        </div>
        <div className="flex items-center justify-end gap-2 lg:col-start-3 lg:row-start-1">
          <label className="city-control relative flex items-center gap-1.5 rounded-full px-3 text-sm font-medium">
            <MapPin size={16} aria-hidden="true" />
            <span className="truncate">{cityLabels[selectedCity]}</span>
            <ChevronDown size={14} aria-hidden="true" />
            <select id="city-selector" value={selectedCity} aria-label="Выбор города"
              onChange={(event) => setSelectedCity(event.target.value)}
              className="absolute inset-0 w-full cursor-pointer opacity-0">
              {Object.entries(cityLabels).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
          <button type="button" onClick={onToggleDarkMode} title={theme} aria-label={theme}
            className="theme-control rounded-full grid place-items-center">
            {isDarkMode ? <Sun size={19} /> : <Moon size={18} />}
          </button>
        </div>
        <nav className="tab-strip col-span-2 lg:col-span-1 lg:col-start-2 lg:row-start-1" aria-label="Основная навигация">
          {navItems.map(({ id, label, icon: Icon }) => (
            <button key={id} type="button" onMouseEnter={() => preloadTabChunk(id)}
              onFocus={() => preloadTabChunk(id)} onClick={() => setActiveTab(id)}
              aria-current={activeTab === id ? 'page' : undefined}>
              <Icon size={17} aria-hidden="true" />
              {label}
            </button>
          ))}
        </nav>
      </div>
    </header>
  );
};
