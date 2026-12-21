import { useEffect, useRef, useState } from 'react';
import { RefreshCw, X } from 'lucide-react';
import { cycleDialogFocus } from '../utils/dialogFocus';
import { filtersError, type RadarFilters } from '../utils/radar';
import type { RadarControls } from '../utils/radarControls';

export const radarBoundsFields = [['minPrice', 'Бюджет от', '₽'], ['maxPrice', 'Бюджет до', '₽'],
  ['minArea', 'Площадь от', 'м²'], ['maxArea', 'Площадь до', 'м²']] as const;

export function RadarDateAndBounds({ value, onChange }: { value: RadarFilters; onChange: (value: RadarFilters) => void }) {
  return <>
    {radarBoundsFields.map(([key,label,unit]) => <label key={key} className="offer-filter-field"><span>{label} · {unit}</span>
      <input aria-label={label} type="number" inputMode="decimal" min="0" step="any" value={value[key]} onChange={event => onChange({ ...value, [key]: event.target.value })} />
    </label>)}
    <label className="offer-filter-field radar-sheet-wide">Тип даты<select value={value.dateType}
      onChange={event => onChange({ ...value, dateType: event.target.value as RadarFilters['dateType'] })}>
      <option value="publication">Дата публикации</option><option value="first">Первая фиксация</option>
    </select></label>
    <label className="offer-filter-field">Дата от<input type="date" value={value.from} onChange={event => onChange({ ...value, from: event.target.value })} /></label>
    <label className="offer-filter-field">Дата до<input type="date" value={value.to} onChange={event => onChange({ ...value, to: event.target.value })} /></label>
  </>;
}

export function RadarQuickFields({ value, onChange }: { value: RadarControls; onChange: (patch: Partial<RadarControls>) => void }) {
  return <>
    <div className="market-segments" role="group" aria-label="Статус объявлений">
      <button type="button" aria-pressed={!value.includeArchive} onClick={() => onChange({ includeArchive:false })}>Не снятые</button>
      <button type="button" aria-pressed={value.includeArchive} onClick={() => onChange({ includeArchive:true })}>С архивом</button>
    </div>
    <label className="offer-filter-field">Ниже оценки<select id="filter-discount" value={value.discount}
      onChange={event => onChange({ discount:Number(event.target.value) })}>
      {[10,15,20,25,30,40,50].map(pct => <option value={pct} key={pct}>От {pct}%</option>)}
    </select></label>
    <label className="offer-filter-field">Комнаты<select id="filter-rooms" value={value.rooms} onChange={event => onChange({rooms:event.target.value})}>
      <option value="all">Любые</option><option value="0">Студия</option><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4 и более</option>
    </select></label>
    <label className="offer-filter-field radar-sheet-wide">Сортировка<select id="filter-sort" value={value.sort} onChange={event => onChange({sort:event.target.value})}>
      <option value="discount">Разница с оценкой, %</option><option value="profit">Разница с оценкой, ₽</option>
      <option value="price">Сначала дешевле</option><option value="drop">Сильнее подешевели</option>
    </select></label>
  </>;
}

export function RadarFilterSheet({ initial, onApply, onReset, onRefresh, onClose, loading }: {
  initial: RadarControls; onApply: (value: RadarControls) => void; onReset: () => void;
  onRefresh: () => void; onClose: () => void; loading: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const [draft, setDraft] = useState(initial);
  const [error, setError] = useState('');
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) {
      node.showModal();
      closeButton.current?.focus({ preventScroll: true });
    }
    return () => { if (node?.open) node.close(); };
  }, []);
  const update = (patch: Partial<RadarControls>) => { setError(''); setDraft(prior => ({...prior,...patch})); };
  return <dialog id="radar-filter-sheet" ref={dialog} className="radar-filter-sheet screen-dialog" aria-labelledby="radar-filter-title"
    onKeyDown={cycleDialogFocus} onCancel={event => { event.preventDefault(); onClose(); }}>
    <form onSubmit={event => {
      event.preventDefault();
      const issue = filtersError(draft.filters);
      if (issue) { setError(issue); return; }
      onApply(draft);
    }}>
      <header className="radar-sheet-header"><h2 id="radar-filter-title">Фильтры радара</h2>
        <button ref={closeButton} type="button" className="theme-control" aria-label="Закрыть фильтры" onClick={onClose}><X size={20} aria-hidden="true" /></button>
      </header>
      <div className="radar-sheet-body">
        <RadarQuickFields value={draft} onChange={update} />
        <RadarDateAndBounds value={draft.filters} onChange={filters => update({filters})} />
        <p className="offer-muted radar-sheet-wide">Публикация берётся с площадки. Первая фиксация — день первого появления в нашей выгрузке.</p>
        <label className="radar-sheet-check"><input type="checkbox" checked={draft.filters.drop}
          onChange={event => update({filters:{...draft.filters,drop:event.target.checked}})} /> Цена снижалась</label>
        <label className="radar-sheet-check"><input type="checkbox" checked={draft.filters.favorites}
          onChange={event => update({filters:{...draft.filters,favorites:event.target.checked}})} /> Только избранные</label>
        <button type="button" className="control-button radar-sheet-wide" disabled={loading} onClick={onRefresh}><RefreshCw size={17} aria-hidden="true" /> Обновить список</button>
      </div>
      <footer className="radar-sheet-footer">
        {error && <p role="alert" className="offer-filter-error">{error}</p>}
        <button type="button" className="link-action" onClick={onReset} aria-label="Сбросить фильтры">Сбросить</button>
        <button type="submit" className="estimate-button" aria-label="Применить фильтры">Применить</button>
      </footer>
    </form>
  </dialog>;
}
