import { useGeoEstate, type TabId } from '../context/GeoEstateContext';
import { formatNum } from '../utils/format';
import { marketWindowLabel } from '../utils/marketSections';
import roomArchive from '../data/engels-rooms-archive.json';
import { engelsRoomGroups } from '../utils/engelsArchive';
import { EngelsPhotoCredit } from './EngelsPhotoCredit';
import './market-sections.css';

const roomLabels = { 0: 'Студии', 1: '1 комната', 2: '2 комнаты', 3: '3 комнаты', '4+': '4 и более' };

const sections = {
  calculator: ['Оценка квартиры', 'Для Энгельса пока нет проверенной модели оценки.'],
  anomalies: ['Радар предложений', 'Без свежих объявлений и оценки квартиры нельзя определить, какие предложения дешевле прогноза.'],
  favorites: ['Избранное', 'В архиве Энгельса нет отдельных карточек для сохранения. Избранное других городов осталось на месте.'],
  analytics: ['Аналитика рынка', ''],
} as const;

// A historical aggregate is not an address index, listing feed or forecast.
export function EngelsOverview({ tab, hasArchive }: {
  tab: Exclude<TabId, 'map' | 'about'>; hasArchive: boolean;
}) {
  const { actions, meta } = useGeoEstate();
  const [title, note] = sections[tab];
  const summary = meta.engelsArchive?.[90].cities[0];
  const groups = tab === 'calculator' ? engelsRoomGroups(roomArchive, meta.engelsArchive) : undefined;
  return <section className="workspace-width screen engels-overview" aria-labelledby="engels-section" data-testid="engels-overview">
    <header className="screen-heading">
      <div>
        <h1 id="engels-section">{title}<span className="sr-only sm:not-sr-only"> · Энгельс</span></h1>
        {note && <p>{note}</p>}
      </div>
    </header>
    {tab === 'calculator' && <figure className="engels-city-cover">
      <img src="/residence-engels-illustration.webp" width={1672} height={941} alt="Иллюстрация Энгельса: современный жилой фасад и вид на Волгу с мостом" />
      <figcaption className="market-note"><EngelsPhotoCredit /></figcaption>
    </figure>}
    {hasArchive ? <section className="market-section" aria-labelledby="engels-history">
      <h2 id="engels-history">{groups ? 'Цены из архива по комнатности' : 'Архив цен'}</h2>
      {summary?.first_day && summary.last_day && <p className="market-note flex flex-wrap gap-x-3">
        <span>{marketWindowLabel(summary.first_day, summary.last_day)}</span>
        <span>Дней с данными: {summary.observed_days}</span>
        <span>Наблюдений: {formatNum(summary.price_observations)}</span>
      </p>}
      {groups && <table className="engels-rooms" aria-labelledby="engels-history">
        <thead><tr><th scope="col">Квартира</th><th scope="col">Объявлений</th><th scope="col">Медиана, ₽/м²</th></tr></thead>
        <tbody>{groups.map(group => <tr key={group.rooms}>
          <th scope="row">{roomLabels[group.rooms]}</th><td>{formatNum(group.count)}</td><td>{formatNum(group.median_ppm2)}</td>
        </tr>)}</tbody>
      </table>}
      {summary?.median_ppm2 != null && <p>Медиана в архиве: <strong>{formatNum(summary.median_ppm2)} ₽/м²</strong></p>}
      <p className="market-note">Актуальность объявлений не проверялась. Эти цены не заменяют оценку квартиры.</p>
    </section> : <p className="market-note" role="status">{meta.capabilitiesResolved ? 'Архив цен Энгельса недоступен.' : 'Проверяем архив цен…'}</p>}
    <div className="flex flex-wrap gap-2">
      {hasArchive && <button type="button" className="control-button" onClick={() => actions.setActiveTab('analytics')}>Открыть архив цен</button>}
      <button type="button" className="control-button" onClick={() => actions.setActiveTab('map')}>Карта Энгельса</button>
    </div>
  </section>;
}
