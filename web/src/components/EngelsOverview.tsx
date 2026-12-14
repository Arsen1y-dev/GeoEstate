import { useGeoEstate, type TabId } from '../context/GeoEstateContext';
import { formatNum } from '../utils/format';
import { marketWindowLabel } from '../utils/marketSections';
import './market-sections.css';

const sections = {
  calculator: ['Оценка квартиры', 'Для Энгельса пока нет проверенной модели оценки.'],
  anomalies: ['Радар предложений', 'Без свежих объявлений и оценки квартиры нельзя определить, какие предложения дешевле прогноза.'],
  favorites: ['Избранное', 'В архиве Энгельса нет отдельных карточек для сохранения. Избранное других городов осталось на месте.'],
  analytics: ['Аналитика рынка', ''],
  about: ['О сервисе', 'Для Энгельса доступны улицы и дома на карте OpenStreetMap. Архив показывает цены объявлений, а не сделок.'],
} as const;

// A historical aggregate is not an address index, listing feed or forecast.
export function EngelsOverview({ tab, hasArchive }: { tab: Exclude<TabId, 'map'>; hasArchive: boolean }) {
  const { actions, meta } = useGeoEstate();
  const [title, note] = sections[tab];
  const summary = meta.engelsArchive?.[90].cities[0];
  return <section className="workspace-width screen market-report" aria-labelledby="engels-section" data-testid="engels-overview">
    <header className="screen-heading">
      <div>
        <h1 id="engels-section">{title} · Энгельс</h1>
        {note && <p>{note}</p>}
      </div>
    </header>
    {hasArchive ? <section className="market-section" aria-labelledby="engels-history">
      <h2 id="engels-history">Архив цен</h2>
      {summary?.first_day && summary.last_day && <p>{marketWindowLabel(summary.first_day, summary.last_day)} · Наблюдений: {formatNum(summary.price_observations)}</p>}
      {summary?.median_ppm2 != null && <p>Медиана в архиве: <strong>{formatNum(summary.median_ppm2)} ₽/м²</strong></p>}
      <p className="market-note">Актуальность объявлений не проверялась. Эти цены не заменяют оценку квартиры.</p>
    </section> : <p className="market-note" role="status">{meta.capabilitiesResolved ? 'Архив цен Энгельса недоступен.' : 'Проверяем архив цен…'}</p>}
    <div className="flex flex-wrap gap-2">
      {hasArchive && <button type="button" className="control-button" onClick={() => actions.setActiveTab('analytics')}>Открыть архив цен</button>}
      <button type="button" className="control-button" onClick={() => actions.setActiveTab('map')}>Карта Энгельса</button>
    </div>
  </section>;
}
