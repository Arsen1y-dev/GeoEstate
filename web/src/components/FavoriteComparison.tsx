import { useEffect, useRef } from 'react';
import { X } from 'lucide-react';
import { cycleDialogFocus } from '../utils/dialogFocus';
import { formatDecimal, formatRub } from '../utils/format';
import { CITY_NAMES } from '../utils/marketSections';

export type CompareRow = { key: string; label: string; city: string; rooms: number | null; area: number | null;
  price: number; type: 'offer'|'estimate'; day: string | null; availabilityLabel?: string; recorded?: number | null; seller?: number; source?: string };

export function FavoriteComparison({ rows, onClose, onClear }: { rows: CompareRow[]; onClose: () => void; onClear: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) { node.showModal(); closeButton.current?.focus({ preventScroll: true }); }
    return () => { if (node?.open) node.close(); };
  }, []);
  return <dialog ref={dialog} className="favorite-comparison-dialog" aria-labelledby="favorite-compare-title"
    onKeyDown={cycleDialogFocus} onCancel={event => { event.preventDefault(); onClose(); }}>
    <header className="favorite-compare-heading"><h2 id="favorite-compare-title">Сравнение квартир</h2>
      <button ref={closeButton} type="button" className="theme-control" aria-label="Закрыть сравнение" onClick={onClose}><X size={20} aria-hidden="true" /></button>
    </header>
    <div className="favorite-compare-body">
      <p className="market-note">Цена объявления и оценка модели показаны отдельно. Это сохранённые значения.</p>
      <p className="market-note favorite-compare-scroll-hint">Прокрутите таблицу вбок, чтобы увидеть все квартиры.</p>
      <div className="favorite-comparison-scroll" role="region" aria-label="Таблица сравнения" tabIndex={0} data-testid="favorite-comparison"
        onKeyDown={event => {
          const scroller = event.currentTarget;
          if (event.target !== scroller || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
          const limit = scroller.scrollWidth - scroller.clientWidth;
          if (limit <= 0) return;
          const distance = Math.max(48, Math.round(scroller.clientWidth * .65));
          const move = event.key === 'Home' ? 0 : event.key === 'End' ? limit
            : event.key === 'ArrowRight' ? scroller.scrollLeft + distance
            : event.key === 'ArrowLeft' ? scroller.scrollLeft - distance : null;
          if (move == null) return;
          event.preventDefault();
          scroller.scrollLeft = Math.min(limit, Math.max(0, move));
        }}>
        <table className="favorite-compare-table" aria-label="Сравнение выбранных квартир">
          <thead><tr><th scope="col">Параметр</th>{rows.map(row => <th key={row.key} scope="col">
            <span>{row.label}</span><small>{CITY_NAMES[row.city]}</small>
          </th>)}</tr></thead>
          <tbody>
            <tr><th scope="row">Площадь</th>{rows.map(row => <td key={row.key}>{row.area==null?'Не указана':formatDecimal(row.area)+' м²'}</td>)}</tr>
            <tr><th scope="row">Комнаты</th>{rows.map(row => <td key={row.key}>{row.rooms === 0 ? 'Студия' : row.rooms ?? '—'}</td>)}</tr>
            <tr><th scope="row">Сохранённая цена</th>{rows.map(row => <td key={row.key}>
              <strong>{formatRub(row.price)}</strong><small>{row.type === 'offer' ? `Из объявления${row.source ? ` · ${row.source}` : ''}` : 'Из модели'}</small>
            </td>)}</tr>
            <tr><th scope="row">Цена за м²</th>{rows.map(row => <td key={row.key}>{row.area != null && row.area > 0 ? `${formatRub(row.price / row.area)} / м²` : '—'}</td>)}</tr>
            <tr><th scope="row">Дата значения</th>{rows.map(row => <td key={row.key}>{row.day ?? 'Нет даты'}<small>{row.type === 'offer' ? 'Наблюдение' : 'Расчёт'}</small></td>)}</tr>
            {rows.some(row=>row.type==='offer') && <tr><th scope="row">Статус</th>{rows.map(row=><td key={row.key}>{row.availabilityLabel??'—'}</td>)}</tr>}
            {rows.some(row => row.recorded != null) && <tr><th scope="row">Последняя записанная цена</th>
              {rows.map(row => <td key={row.key}>{row.recorded != null ? formatRub(row.recorded) : '—'}</td>)}</tr>}
            {rows.some(row => row.seller != null) && <tr><th scope="row">Цена продавца в расчёте</th>
              {rows.map(row => <td key={row.key}>{row.seller != null ? formatRub(row.seller) : '—'}</td>)}</tr>}
          </tbody>
        </table>
      </div>
    </div>
    <footer className="favorite-compare-footer"><button type="button" className="link-action" onClick={onClear}>Очистить сравнение</button></footer>
  </dialog>;
}
