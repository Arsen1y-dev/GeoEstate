import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, ArrowUpRight, Heart, MapPin, Search, X } from 'lucide-react';
import { fetchEngelsObservations } from '../api';
import { isSameOffer, type OfferTrail } from '../utils/dashboardRoute';
import { marketFavorite, setOfferFavorite, useFavoriteOffers, type MarketOnlyOffer } from '../utils/favoriteOffers';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { mapCoordinates, offerKey, radarTimestampLabel, SOURCE_NAMES } from '../utils/radar';
import './market-sections.css';

const PAGE_SIZE = 20;
type Page = { items: MarketOnlyOffer[]; total: number };

interface Props {
  visible: boolean;
  canPlacePins: boolean;
  returnTrail?: OfferTrail;
  onShowMap: (offer: MarketOnlyOffer) => void;
  onOpenAnalytics: () => void;
}

export function EngelsObservations({ visible, canPlacePins, returnTrail, onShowMap, onOpenAnalytics }: Props) {
  const favorites = useFavoriteOffers();
  const title = useRef<HTMLHeadingElement>(null);
  const returnRow = useRef<HTMLLIElement>(null);
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [addressDraft, setAddressDraft] = useState('');
  const [address, setAddress] = useState('');
  const includePoint = canPlacePins && !address;
  const key = JSON.stringify([offset, retry, includePoint, address]);
  const [response, setResponse] = useState<{ key: string; page?: Page; addressInvalid?: boolean }>();
  const settled = response?.key === key;
  const page = settled ? response.page : undefined;

  useEffect(() => {
    if (!visible || settled) return;
    const controller = new AbortController();
    void fetchEngelsObservations(PAGE_SIZE, offset, controller.signal, address || undefined).then(data => {
      if (controller.signal.aborted) return;
      if (!data || !Array.isArray(data.items) || !Number.isSafeInteger(data.total) || data.total < 0
          || data.items.length > PAGE_SIZE || data.items.length !== Math.min(PAGE_SIZE, Math.max(0, data.total - offset))) {
        throw new Error('Invalid observation page');
      }
      const seen = new Set<string>();
      const items = data.items.map(row => {
        const offer = marketFavorite(row, includePoint);
        if (!offer || seen.has(offerKey(offer))) throw new Error('Invalid observation row');
        seen.add(offerKey(offer));
        return offer;
      });
      setResponse({ key, page: { items, total: data.total } });
    }).catch(error => {
      if (!controller.signal.aborted) setResponse({ key, addressInvalid: error instanceof Error &&
        error.message.startsWith('Укажите улицу и номер дома в Энгельсе') });
    });
    return () => controller.abort();
  }, [address, includePoint, key, offset, settled, visible]);

  useEffect(() => {
    if (!visible || !returnTrail || !page) return;
    const frame = requestAnimationFrame(() => {
      if (returnRow.current) {
        returnRow.current.focus({ preventScroll: true });
        returnRow.current.scrollIntoView({ block: 'nearest' });
      } else if (returnTrail.scroll != null) window.scrollTo(0, returnTrail.scroll);
    });
    return () => cancelAnimationFrame(frame);
  }, [page, returnTrail, visible]);

  const openPage = (next: number) => {
    setOffset(next);
    title.current?.focus({ preventScroll: true });
    title.current?.scrollIntoView({ block: 'start' });
  };

  return <section className="workspace-width screen engels-observations" data-testid="engels-observations" aria-labelledby="engels-radar-title">
    <header className="screen-heading"><div>
      <h1 id="engels-radar-title" ref={title} tabIndex={-1}>Радар предложений · Энгельс</h1>
      <p>Для Энгельса пока нет проверенной модели оценки. Предложения «ниже оценки» не показываем.</p>
    </div></header>
    <form className="engels-observations-search" aria-label="Поиск по адресу Энгельса" onSubmit={event => {
      event.preventDefault();
      const value = addressDraft.trim();
      if (value.length < 3) return;
      setAddress(value);
      setOffset(0);
      setRetry(revision => revision + 1);
    }}>
      <label htmlFor="engels-house-search">Улица и номер дома</label>
      <div>
        <input id="engels-house-search" type="search" autoComplete="off" value={addressDraft}
          placeholder="Например, Лесная улица, 12" minLength={3} maxLength={240}
          aria-describedby="engels-house-help"
          onChange={event => setAddressDraft(event.currentTarget.value)} />
        <button type="submit" className="control-button" disabled={addressDraft.trim().length < 3}>
          <Search size={16} aria-hidden="true" /> Найти
        </button>
        {address && <button type="button" className="control-button" onClick={() => { setAddressDraft(''); setAddress(''); setOffset(0); }}>
          <X size={16} aria-hidden="true" /> Сбросить
        </button>}
      </div>
      <p id="engels-house-help" className="market-note">Ищем точный дом среди объявлений, сверенных с ГАР. Адрес не подставляет точку на карте.</p>
    </form>
    <section className="market-section" aria-labelledby="engels-observations-title" aria-busy={!settled}>
      <h2 id="engels-observations-title">Последние наблюдения</h2>
      <p className="market-note">Цены объявлений, подтверждённых за последние 24 часа. Дата показывает время нашего наблюдения, не публикации. После этого объявление могли снять.</p>
      {!settled ? <p className="market-note" role="status">Загружаем объявления Энгельса…</p>
        : !page ? response?.addressInvalid ? <p className="market-note" role="alert">Введите улицу и номер дома в Энгельсе, например «Лесная улица, 12».</p>
          : <p className="market-note" role="alert">Не удалось загрузить объявления. <button className="link-action" type="button" onClick={() => setRetry(value => value + 1)}>Повторить</button></p>
          : <>{page.items.length > 0 ? <>
            <p className="market-note" role="status">{formatNum(offset + 1)}–{formatNum(offset + page.items.length)} из {formatNum(page.total)}</p>
            <ul className="favorite-list">
              {page.items.map(offer => {
                const id = offerKey(offer);
                const saved = favorites.some(entry => entry.key === id);
                return <li key={id} data-testid="engels-observation" tabIndex={-1}
                  ref={returnTrail && isSameOffer(offer, returnTrail.offer, 'engels') ? returnRow : undefined}>
                  <div className="favorite-main-info">
                    <div><h3>{offer.address}</h3>
                      <p className="market-note">{offer.rooms == null ? 'Комнаты не указаны' : offer.rooms === 0 ? 'Студия' : `${offer.rooms} комн.`} · {formatDecimal(offer.area_total)} м²</p></div>
                    <div><strong>{formatRub(offer.actual_price)}</strong>
                      <p className="market-note">{formatNum(offer.actual_price / offer.area_total)} ₽/м²</p></div>
                  </div>
                  <p className="market-note">{SOURCE_NAMES[offer.source]} · Наблюдение {radarTimestampLabel(offer.price_observed_at, 'engels')}</p>
                  <div className="favorite-actions">
                    <button className="control-button" type="button" aria-pressed={saved} aria-label={`В избранном: ${offer.address}`}
                      onClick={() => setOfferFavorite(offer, 'engels', !saved)}><Heart size={16} fill={saved ? 'currentColor' : 'none'} aria-hidden="true" /> {saved ? 'В избранном' : 'Сохранить'}</button>
                    {includePoint && mapCoordinates(offer, 'engels') && <button className="control-button" type="button" onClick={() => onShowMap(offer)}>
                      <MapPin size={16} aria-hidden="true" /> На карте</button>}
                    <a href={offer.url} className="link-action" target="_blank" rel="noopener noreferrer">На площадку <ArrowUpRight size={15} aria-hidden="true" /></a>
                  </div>
                </li>;
              })}
            </ul>
          </> : <div>
            <p className="market-note" role="status">{page.total > 0 ? 'На этой странице уже нет объявлений.' : address ? 'За последние 24 часа по этому адресу нет подтверждённых объявлений.' : 'За последние 24 часа подтверждённых объявлений нет.'}</p>
            {page.total === 0 && <button type="button" className="control-button mt-2" onClick={onOpenAnalytics}>Посмотреть историю цен</button>}
          </div>}
          {(offset > 0 || offset + PAGE_SIZE < page.total) && <nav className="engels-observations-pagination" aria-label="Страницы наблюдений">
            <button type="button" className="control-button" disabled={!offset} onClick={() => openPage(offset - PAGE_SIZE)}><ArrowLeft size={17} aria-hidden="true" /> Назад</button>
            <button type="button" className="control-button" disabled={offset + PAGE_SIZE >= page.total} onClick={() => openPage(offset + PAGE_SIZE)}>Дальше <ArrowRight size={17} aria-hidden="true" /></button>
          </nav>}
          </>}
    </section>
  </section>;
}
