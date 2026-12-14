import { Map, House, Radar, BarChart3, Heart, BookOpen, MapPin, Sun, Moon, ChevronDown } from 'lucide-react';
import { cityForecastAvailable, cityMarketAvailable } from '../utils/cities.mjs';
import { useGeoEstate, type TabId } from '../context/GeoEstateContext';

const sections = [
  { id: 'calculator', label: 'Оценка', icon: House, load: () => import('./ValuationCalculator') },
  { id: 'map', label: 'Карта', icon: Map, load: () => import('./H3Map') },
  { id: 'anomalies', label: 'Радар', icon: Radar, load: () => import('./AnomaliesRadar') },
  { id: 'analytics', label: 'Аналитика', icon: BarChart3, load: () => import('./MarketAnalytics') },
  { id: 'favorites', label: 'Избранное', icon: Heart, load: () => import('./Favorites') },
  { id: 'about', label: 'О сервисе', icon: BookOpen, load: () => import('./AboutThesis') },
] as const;

function preload(section: (typeof sections)[number]) {
  void section.load().catch(() => undefined);
}

export function Navbar() {
  const { state, actions, meta } = useGeoEstate();
  const { activeTab, selectedCity, isBackendHealthy, isDarkMode } = state;
  const archiveCity = selectedCity === 'engels' && !!meta.engelsArchive;
  const status = selectedCity === 'engels' && !cityForecastAvailable(selectedCity, meta.modelInfo)
    ? archiveCity || cityMarketAvailable(selectedCity, meta.modelInfo) ? 'Для Энгельса доступны архивные данные, модели оценки пока нет' : 'Рынок Энгельса пока недоступен'
    : isBackendHealthy ? 'Сервис оценки доступен' : 'Нет связи с сервисом оценки';
  const theme = isDarkMode ? 'Включить светлую тему' : 'Включить тёмную тему';

  return (
    <header className="app-bar">
      <a href="#main-content" className="skip-link">Перейти к содержимому</a>
      <div className="workspace-width toolbar">
        <div className="app-identity">
          <img src="/geoestate.svg" alt="" width={27} height={27} />
          <span>GeoEstate</span>
        </div>
        <nav className="tab-strip" aria-label="Основная навигация">
          {sections.map((section) => {
            const { id, label, icon: Icon } = section;
            return (
              <button key={id} type="button" onMouseEnter={() => preload(section)} onFocus={() => preload(section)}
                onClick={() => actions.setActiveTab(id as TabId)} aria-current={activeTab === id ? 'page' : undefined}>
                <Icon size={17} strokeWidth={1.75} aria-hidden="true" />
                {label}
              </button>
            );
          })}
        </nav>
        <div className="toolbar-controls">
          <label className="city-control">
            <MapPin size={16} strokeWidth={1.75} aria-hidden="true" />
            <span className="truncate">{meta.cityLabels[selectedCity]}</span>
            <ChevronDown size={13} aria-hidden="true" />
            <select id="city-selector" value={selectedCity} aria-label="Выбор города"
              onChange={(event) => actions.setSelectedCity(event.target.value)}>
              {Object.entries(meta.cityLabels).map(([id, name]) => <option key={id} value={id} disabled={!cityMarketAvailable(id, meta.modelInfo) && !(id === 'engels' && meta.engelsArchive)}>{name}</option>)}
            </select>
          </label>
          <button type="button" onClick={actions.toggleDarkMode} title={theme} aria-label={theme} className="theme-control">
            {isDarkMode ? <Sun size={18} strokeWidth={1.75} /> : <Moon size={18} strokeWidth={1.75} />}
          </button>
          <span role="status" title={status} aria-label={status} className="service-dot" data-online={isBackendHealthy && (selectedCity !== 'engels' || cityForecastAvailable(selectedCity, meta.modelInfo))} />
        </div>
      </div>
    </header>
  );
}
