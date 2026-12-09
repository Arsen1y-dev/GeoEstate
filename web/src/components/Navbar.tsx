import React from 'react';
import { Layers, Calculator, TrendingUp, BookOpen, MapPin, Sun, Moon } from 'lucide-react';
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

  const navItems: Array<{ id: TabId; label: string; shortLabel: string; icon: React.ReactNode }> = [
    { id: 'calculator', label: 'Оценка квартиры', shortLabel: 'Оценка', icon: <Calculator className="w-4 h-4" /> },
    { id: 'map', label: 'Карта рынка', shortLabel: 'Карта', icon: <Layers className="w-4 h-4" /> },
    { id: 'anomalies', label: 'Радар отклонений', shortLabel: 'Радар', icon: <TrendingUp className="w-4 h-4" /> },
    { id: 'about', label: 'Методика', shortLabel: 'Методика', icon: <BookOpen className="w-4 h-4" /> },
  ];

  return (
    <header className="sticky top-0 z-50 bg-[#fbfbfc]/95 dark:bg-[#171a20]/95 backdrop-blur border-b border-slate-200 dark:border-slate-800">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-2 focus:z-[60] focus:rounded-lg focus:bg-white focus:px-4 focus:py-3 focus:font-semibold focus:text-teal-900 focus:shadow-lg"
      >
        Перейти к содержимому
      </a>
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-2 py-2.5 lg:grid-cols-[1fr_auto_1fr] lg:py-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-[#155e59] flex items-center justify-center text-white shrink-0">
              <Layers className="w-[18px] h-[18px]" />
            </div>
            <div className="min-w-0">
              <span className="block font-bold text-base sm:text-lg tracking-tight text-slate-950 dark:text-white">GeoEstate</span>
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 lg:col-start-3 lg:row-start-1">
            <div className="relative z-30 flex items-center gap-1 bg-white dark:bg-slate-800 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs">
              <MapPin className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
              <label htmlFor="city-selector" className="sr-only">
                Выбор города
              </label>
              <select
                id="city-selector"
                value={selectedCity}
                onChange={(e) => setSelectedCity(e.target.value)}
                className="max-w-[108px] sm:max-w-none bg-transparent text-slate-800 dark:text-slate-200 font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 cursor-pointer"
              >
                <option value="moscow" className="bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-200">
                  {cityLabels.moscow || 'Москва'}
                </option>
                <option value="spb" className="bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-200">
                  {cityLabels.spb || 'Санкт-Петербург'}
                </option>
                <option value="saratov" className="bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-200">
                  {cityLabels.saratov || 'Саратов'}
                </option>
              </select>
            </div>

            <button
              type="button"
              onClick={onToggleDarkMode}
              aria-label={isDarkMode ? 'Включить светлую тему' : 'Включить темную тему'}
              title={isDarkMode ? 'Светлая тема' : 'Темная тема'}
              className="p-2 rounded-lg bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:text-teal-700 dark:hover:text-teal-400 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
            >
              {isDarkMode ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
            </button>

            <div role="status" aria-live="polite" aria-label={isBackendHealthy ? 'Сервис оценки доступен' : 'Нет связи с сервисом оценки'} title={isBackendHealthy ? 'Сервис оценки доступен' : 'Нет связи с сервисом оценки'} className="flex items-center gap-1.5 text-xs px-2 py-1.5 rounded-lg bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700">
              <span aria-hidden="true"
                className={`w-2 h-2 rounded-full ${
                  isBackendHealthy ? 'bg-emerald-600 dark:bg-emerald-400' : 'bg-amber-500'
                }`}
              />
              <span className="hidden xl:inline text-slate-600 dark:text-slate-400 font-medium">
                <span className="whitespace-nowrap">{isBackendHealthy ? 'Доступно' : 'Нет связи'}</span>
              </span>
            </div>
          </div>

          <nav className="col-span-2 lg:col-span-1 lg:col-start-2 lg:row-start-1 grid grid-cols-4 gap-1 rounded-xl bg-slate-100 dark:bg-slate-800 p-1" aria-label="Основная навигация">
            {navItems.map((item) => (
              <button
                key={item.id}
                type="button"
                onMouseEnter={() => preloadTabChunk(item.id)}
                onFocus={() => preloadTabChunk(item.id)}
                onClick={() => setActiveTab(item.id)}
                aria-current={activeTab === item.id ? 'page' : undefined}
                className={`min-w-0 flex flex-col lg:flex-row items-center justify-center gap-1 lg:gap-2 px-1.5 lg:px-3 py-1.5 lg:py-2 rounded-lg text-[10px] sm:text-xs lg:text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 ${
                  activeTab === item.id
                    ? 'bg-[#155e59] text-white'
                    : 'text-slate-600 dark:text-slate-300 hover:text-slate-950 dark:hover:text-white hover:bg-white/70 dark:hover:bg-slate-700'
                }`}
              >
                {item.icon}
                <span className="truncate"><span className="hidden sm:inline">{item.label}</span><span className="sm:hidden">{item.shortLabel}</span></span>
              </button>
            ))}
          </nav>
        </div>
      </div>
    </header>
  );
};
