import { useEffect, useMemo, useRef, useState } from 'react';
import { MapPin, Map as MapIcon } from 'lucide-react';

import { addressMatchesMarket, hasMetro, isEngelsAddress } from '../utils/cities.mjs';
import { findPlaces, indexPlaces, type Place, type PlaceKind } from '../utils/addressSearch';
export type { Place } from '../utils/addressSearch';

interface Props {
  city: string;
  lookupAvailable?: boolean;
  selectedLabel: string;
  suggestions: Place[];
  onOpenMap?: () => void;
  inputId?: string;
  label?: string;
  invalid?: boolean;
  errorId?: string;
  queryValue?: string;
  resetKey?: number;
  displayLabel?: string;
  onQueryChange?: (text: string) => void;
  submitOnUnmatchedEnter?: boolean;
  onSelect: (place: Place) => void;
  onDraftChange: (draft: boolean) => void;
}

const kinds: Record<PlaceKind, string> = {
  address: 'Адрес из объявлений',
  area: 'Ориентир',
  metro: 'Станция метро',
};

// The checked index ships with the dashboard. Keep successful loads for the
// session; a failed fetch must still be retryable after a city change.
const locationRows = new Map<string, Place[]>();

export function AddressSearch({ city, lookupAvailable = true, selectedLabel, suggestions, onOpenMap, onSelect, onDraftChange, inputId = 'calc-location', label = 'Местоположение', invalid, errorId, submitOnUnmatchedEnter, queryValue, onQueryChange, resetKey, displayLabel }: Props) {
  const [localQuery, setLocalQuery] = useState(selectedLabel);
  const query = queryValue ?? localQuery;
  function setQuery(next: string) {
    if (queryValue == null) setLocalQuery(next);
    onQueryChange?.(next);
  }
  const [places, setPlaces] = useState<{ city: string; rows: Place[] }>();
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    if (!lookupAvailable) { setPlaces(undefined); setState('error'); return; }
    const cached = locationRows.get(city);
    if (cached) { setPlaces({ city, rows: cached }); setState('ready'); return; }
    const controller = new AbortController();
    setPlaces(undefined);
    setState('loading');
    fetch(`${import.meta.env.BASE_URL}locations/${city}.json`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error('location index unavailable');
        return await response.json() as Place[];
      })
      .then((items) => {
        if (!controller.signal.aborted) {
          if (!Array.isArray(items)) throw new Error('invalid location index');
          const rows = items.filter(item => Array.isArray(item) && typeof item[0] === 'string'
            && addressMatchesMarket(city, item[0]) && (city !== 'engels' || isEngelsAddress(item[0]))
            && Number.isFinite(item[1]) && Number.isFinite(item[2]) && Object.prototype.hasOwnProperty.call(kinds, item[3]));
          if (rows.length) locationRows.set(city, rows);
          setPlaces({ city, rows });
          setState('ready');
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setState('error');
      });
    return () => controller.abort();
  }, [city, lookupAvailable]);

  const accepted = useRef({ city, selectedLabel, resetKey });
  const controlled = queryValue != null;
  useEffect(() => {
    if (accepted.current.city !== city || accepted.current.selectedLabel !== selectedLabel || accepted.current.resetKey !== resetKey) {
      accepted.current = { city, selectedLabel, resetKey };
      if (!controlled) setLocalQuery(selectedLabel);
      setOpen(false);
      setActive(-1);
    }
  }, [city, selectedLabel, resetKey, controlled]);

  const indexed = useMemo(() => indexPlaces([...suggestions, ...(places?.city === city ? places.rows : [])]), [city, places, suggestions]);
  const { options, missingExact } = useMemo(() => {
    const term = query === selectedLabel ? '' : query.trim();
    if (term.length < 2) return { options: suggestions.slice(0, 6), missingExact: false };
    return findPlaces(indexed, term);
  }, [indexed, query, selectedLabel, suggestions]);
  const hasDraft = query !== selectedLabel;
  const confirmedDisplay = !hasDraft && displayLabel || '';
  // The text stays in place on blur; only the absolutely positioned suggestions
  // close. A submit button must not move between pointerdown and pointerup.
  const showExactNotice = hasDraft && state === 'ready' && missingExact;
  const showEmptyNotice = hasDraft && query.trim().length >= 2 && !options.length;
  const noCityIndex = city === 'engels' && (state === 'error' || state === 'ready' && !places?.rows.length);
  const descriptionIds = [`${inputId}-help`, invalid && errorId].filter(Boolean).join(' ');

  useEffect(() => {
    if (open && active >= 0) {
      document.getElementById(`${inputId}-option-${active}`)?.scrollIntoView({ block: 'nearest' });
    }
  }, [open, active, inputId]);

  const select = (place: Place) => {
    setQuery(place[0]);
    setOpen(false);
    setActive(-1);
    onDraftChange(false);
    onSelect(place);
  };

  return (
    <div className="address-search relative min-w-0">
      <div className="address-search-heading flex items-center justify-between mb-2">
        <label htmlFor={inputId}>{label}</label>
        {onOpenMap && <button type="button" className="link-action" onClick={onOpenMap}>
          <MapIcon size={16} aria-hidden="true" /> На карте
        </button>}
      </div>
      <div className="address-field relative" data-confirmed={!!confirmedDisplay || undefined}>
        <MapPin aria-hidden="true" className="absolute left-3.5 top-1/2 -translate-y-1/2 h-[18px] w-[18px] address-note pointer-events-none" />
        <input
          id={inputId}
          name="location"
          type="text"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open && options.length > 0}
          aria-controls={open && options.length ? `${inputId}-options` : undefined}
          aria-activedescendant={open && active >= 0 ? `${inputId}-option-${active}` : undefined}
          aria-describedby={descriptionIds}
          aria-invalid={invalid || undefined}
          autoComplete="off"
          value={confirmedDisplay || query}
          placeholder={!hasMetro(city) ? 'Улица, дом или район…' : 'Улица, дом или метро…'}
          onFocus={(event) => {
            if (!hasDraft && event.currentTarget.value) event.currentTarget.select();
            setOpen(true);
          }}
          onBlur={() => { setOpen(false); setActive(-1); }}
          onChange={(event) => {
            setQuery(event.target.value);
            onDraftChange(event.target.value !== selectedLabel);
            setOpen(true);
            setActive(-1);
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape' && (open || hasDraft)) {
              event.preventDefault();
              setQuery(selectedLabel);
              onDraftChange(false);
              setOpen(false);
              setActive(-1);
              return;
            }
            if (event.key === 'Enter' && open && (!options.length || (active < 0 && (missingExact || (submitOnUnmatchedEnter && (!hasDraft || query.trim().length < 2)))))) {
              event.preventDefault();
              if (submitOnUnmatchedEnter) event.currentTarget.form?.requestSubmit();
              return;
            }
            if (!options.length) return;
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
              event.preventDefault();
              setOpen(true);
              setActive((index) => event.key === 'ArrowDown'
                ? (index + 1) % options.length
                : index <= 0 ? options.length - 1 : index - 1);
            }
            if (event.key === 'Enter' && open) {
              event.preventDefault();
              select(options[Math.max(0, active)]);
            }
          }}
          className="calc-field pl-10 pr-3"
        />
        {confirmedDisplay && <span className="address-confirmed-label" aria-hidden="true">{confirmedDisplay}</span>}
      </div>
      {open && options.length > 0 && (
        <ul id={`${inputId}-options`} role="listbox" aria-label="Подходящие места" className="absolute z-20 mt-1 w-full max-h-72 overflow-y-auto address-options rounded-xl border p-1">
          {showExactNotice && <li aria-hidden="true" className="px-2.5 py-1.5 text-xs address-note">Точного адреса нет в базе</li>}
          {options.map((place, index) => (
            <li
              key={`${place[3]}:${place[0]}`}
              id={`${inputId}-option-${index}`}
              role="option"
              aria-selected={index === active}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => select(place)}
              className="address-option flex min-h-11 cursor-pointer gap-2 rounded-lg px-2.5 py-2 text-sm"
            >
              <MapPin aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 address-option-icon" />
              <span className="min-w-0 break-words">
                {place[0]}
                <span className="block text-xs address-note">{kinds[place[3]]}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      <p id={`${inputId}-help`} role="status" className={noCityIndex || showEmptyNotice || showExactNotice ? "mt-1.5 text-xs address-note" : "sr-only"}>
        {noCityIndex ? 'Для Энгельса пока нет подтверждённого адресного индекса.'
          : showEmptyNotice && state === 'loading' ? 'Загружаем подсказки…'
          : showEmptyNotice && state === 'error' ? 'Адреса недоступны. Выберите район или точку на карте.'
          : showExactNotice ? (options.length ? 'Точного адреса нет в базе. Можно выбрать похожий адрес или точку на карте.' : 'Точного адреса нет в базе. Попробуйте название улицы или выберите точку на карте.')
          : showEmptyNotice ? 'Совпадений нет. Попробуйте название улицы или района.'
          : confirmedDisplay ? 'Местоположение задано. Введите адрес, чтобы изменить его.'
          : 'Выберите подсказку. Район или станция задают примерную точку.'}
      </p>
    </div>
  );
}
