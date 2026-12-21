import { LocalBackup } from './LocalBackup';
import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { Map, House, Radar, BarChart3, Heart, BookOpen, MapPin, Sun, Moon, ChevronDown, ChevronRight, Ellipsis, Monitor, X } from 'lucide-react';
import { cityArchiveAvailable, cityForecastAvailable, cityLiveMarketAvailable } from '../utils/cities.mjs';
import { useGeoEstate } from '../context/GeoEstateContext';
import { cycleDialogFocus } from '../utils/dialogFocus';
import { useAppearance } from '../utils/useAppearance';

const sections = [
  { id: 'calculator', label: 'Оценка', icon: House, load: () => import('./ValuationCalculator') },
  { id: 'map', label: 'Карта', icon: Map, load: () => import('./H3Map') },
  { id: 'anomalies', label: 'Радар', icon: Radar, load: () => import('./AnomaliesRadar') },
  { id: 'analytics', label: 'Аналитика', icon: BarChart3, load: () => import('./MarketAnalytics') },
  { id: 'favorites', label: 'Избранное', icon: Heart, load: () => import('./Favorites') },
  { id: 'about', label: 'О сервисе', icon: BookOpen, load: () => import('./AboutThesis') },
] as const;
const themes = [
  { id: 'light', label: 'Светлая', icon: Sun },
  { id: 'dark', label: 'Тёмная', icon: Moon },
  { id: 'system', label: 'Системная', icon: Monitor },
] as const;
const connectionLabels = { checking: 'Проверяем подключение', online: 'Сервер доступен', offline: 'Нет связи с сервером' };

function preload(section: (typeof sections)[number]) {
  void section.load().catch(() => undefined);
}

export function Navbar() {
  const { state, actions, meta } = useGeoEstate();
  const { activeTab, selectedCity, isBackendHealthy, connection } = state;
  const { theme, solid, selectTheme, toggleSolid } = useAppearance();
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const current = sections.findIndex(section => section.id === activeTab);
  const city = meta.cityLabels[selectedCity];
  const forecast = cityForecastAvailable(selectedCity, meta.modelInfo);
  const live = cityLiveMarketAvailable(selectedCity, meta.modelInfo);
  const archive = !!meta.engelsArchive || cityArchiveAvailable(selectedCity, meta.modelInfo);
  const data = selectedCity === 'engels' && !meta.capabilitiesResolved ? 'Проверяем доступность данных.'
    : !live ? archive ? 'Карта и архив цен. Свежих предложений и оценки пока нет.' : 'Только карта города. Оценка квартир пока недоступна.'
    : !forecast ? 'Наблюдения за ценами объявлений. Оценка квартир пока недоступна.'
    : isBackendHealthy ? 'Оценка по ценам объявлений, а не завершённых сделок.' : 'Цены предложений, не сделок. Оценка сейчас недоступна.';

  useEffect(() => {
    document.title = sections[current].label + ' · ' + city + ' — GeoEstate';
    menu.current?.close();
  }, [city, current]);

  return <>
    <header className="app-bar">
      <a href="#main-content" className="skip-link">Перейти к содержимому</a>
      <div className="workspace-width toolbar">
        <div className="app-identity">
          <img src="/geoestate.svg" alt="" width={27} height={27} />
          <span>GeoEstate</span>
        </div>
        <nav className="tab-strip" aria-label="Основная навигация" data-section={activeTab}
          style={{ '--selected-index': current } as CSSProperties}>
          {sections.map(section => {
            const { id, label, icon: Icon } = section;
            return <button key={id} type="button" data-tab={id} onMouseEnter={() => preload(section)} onFocus={() => preload(section)}
              onClick={() => actions.setActiveTab(id)} aria-current={activeTab === id ? 'page' : undefined}>
              <Icon size={18} strokeWidth={activeTab === id ? 2.15 : 1.8} aria-hidden="true" />
              <span>{label}</span>
            </button>;
          })}
        </nav>
        <div className="toolbar-controls">
          <label className="city-control">
            <MapPin size={16} strokeWidth={1.75} aria-hidden="true" />
            <span>{city}</span>
            <ChevronDown size={14} aria-hidden="true" />
            <select id="city-selector" value={selectedCity} aria-label="Выбор города"
              onChange={event => actions.setSelectedCity(event.target.value)}>
              {Object.entries(meta.cityLabels).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
          <button type="button" ref={trigger} className="app-menu-trigger" aria-label="Меню приложения" title="Меню приложения"
            aria-haspopup="dialog" aria-controls="app-menu" aria-expanded={open} data-about={activeTab === 'about'}
            onClick={() => { menu.current?.showModal(); setOpen(true); }}>
            <Ellipsis size={22} strokeWidth={2.25} aria-hidden="true" />
          </button>
        </div>
      </div>
    </header>
    <dialog id="app-menu" ref={menu} className="app-menu" aria-labelledby="app-menu-heading" onKeyDown={cycleDialogFocus}
      onClose={() => { setOpen(false); trigger.current?.focus({ preventScroll: true }); }}
      onClick={event => { if (event.target === event.currentTarget) menu.current?.close(); }}>
      <div className="app-menu-content">
        <header><h2 id="app-menu-heading">Меню приложения</h2>
          <button type="button" className="theme-control" aria-label="Закрыть меню" onClick={() => menu.current?.close()}><X size={20} aria-hidden="true" /></button>
        </header>
        <fieldset><legend>Тема</legend>
          <div className="app-theme-options">
            {themes.map(({ id, label, icon: Icon }) =>
              <button key={id} type="button" aria-pressed={theme === id} onClick={() => selectTheme(id)}>
                <Icon size={20} strokeWidth={1.8} aria-hidden="true" />{label}
              </button>)}
          </div>
        </fieldset>
        <button type="button" className="app-menu-row" role="switch" aria-checked={solid} onClick={toggleSolid}>
          Уменьшить прозрачность<span className="app-switch" aria-hidden="true" />
        </button>
        <div className="app-menu-data">
          <h3>Данные · {city}</h3>
          <p>{data}</p>
          <p className="connection" role="status" data-state={connection}>{connectionLabels[connection]}</p>
        </div>
        <LocalBackup />
        <button type="button" className="app-menu-row" aria-current={activeTab === 'about' ? 'page' : undefined}
          onClick={() => { menu.current?.close(); actions.setActiveTab('about'); }}>
          <BookOpen size={18} aria-hidden="true" />О сервисе<ChevronRight size={17} aria-hidden="true" />
        </button>
      </div>
    </dialog>
  </>;
}
