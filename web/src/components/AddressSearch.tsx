import { useEffect, useMemo, useState } from 'react';
import { MapPin, Search } from 'lucide-react';

export type PlaceKind = 'address' | 'area' | 'metro';
export type Place = [label: string, latitude: number, longitude: number, kind: PlaceKind];

interface Props {
  city: string;
  selectedLabel: string;
  suggestions: Place[];
  onSelect: (place: Place) => void;
  onDraftChange: (draft: boolean) => void;
}

const kinds: Record<PlaceKind, string> = {
  address: 'Адрес из объявлений',
  area: 'Ориентир',
  metro: 'Станция метро',
};

function normalize(text: string) {
  return text.toLowerCase().replace(/ё/g, 'е').replace(/[^а-яa-z0-9]+/g, ' ').trim();
}

export function AddressSearch({ city, selectedLabel, suggestions, onSelect, onDraftChange }: Props) {
  const [query, setQuery] = useState(selectedLabel);
  const [places, setPlaces] = useState<Place[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    const controller = new AbortController();
    setPlaces([]);
    setState('loading');
    fetch(`${import.meta.env.BASE_URL}locations/${city}.json`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error('location index unavailable');
        return await response.json() as Place[];
      })
      .then((items) => {
        if (!controller.signal.aborted) {
          setPlaces(items);
          setState('ready');
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setState('error');
      });
    return () => controller.abort();
  }, [city]);

  useEffect(() => {
    setQuery(selectedLabel);
    setOpen(false);
    setActive(-1);
  }, [city, selectedLabel]);

  const indexed = useMemo(() => [...suggestions, ...places].map((place) => ({
    place,
    name: normalize(place[0]),
    search: normalize(`${place[0]} ${place[3] === 'metro' ? 'метро' : place[3] === 'area' ? 'район' : ''}`),
  })), [places, suggestions]);

  const options = useMemo(() => {
    const term = query === selectedLabel ? '' : normalize(query);
    if (term.length < 2) return suggestions.slice(0, 6);
    const words = term.split(' ');
    return indexed
      .filter(({ search }) => words.every((word) =>
        /^\d+$/.test(word) ? search.split(' ').includes(word) : search.includes(word),
      ))
      .sort((a, b) => Number(b.name === term) - Number(a.name === term) ||
        Number(b.name.startsWith(term)) - Number(a.name.startsWith(term)) ||
        Number(a.place[3] === 'address') - Number(b.place[3] === 'address'))
      .slice(0, 8)
      .map(({ place }) => place);
  }, [indexed, query, selectedLabel, suggestions]);

  useEffect(() => {
    if (open && active >= 0) {
      document.getElementById(`calc-location-option-${active}`)?.scrollIntoView({ block: 'nearest' });
    }
  }, [open, active]);

  const select = (place: Place) => {
    setQuery(place[0]);
    setOpen(false);
    setActive(-1);
    onDraftChange(false);
    onSelect(place);
  };

  return (
    <div className="relative min-w-0">
      <label htmlFor="calc-location" className="block text-sm font-semibold text-slate-800 dark:text-slate-200 mb-1.5">
        {city === 'saratov' ? 'Адрес или район' : 'Адрес, район или метро'}
      </label>
      <div className="relative">
        <Search aria-hidden="true" className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-500 pointer-events-none" />
        <input
          id="calc-location"
          name="location"
          type="text"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open && options.length > 0}
          aria-controls={open && options.length ? 'calc-location-options' : undefined}
          aria-activedescendant={open && active >= 0 ? `calc-location-option-${active}` : undefined}
          aria-describedby="calc-location-help"
          autoComplete="off"
          value={query}
          placeholder={city === 'saratov' ? 'Улица, дом или район…' : 'Улица, дом или метро…'}
          onFocus={(event) => {
            if (query === selectedLabel) event.currentTarget.select();
            setOpen(true);
          }}
          onBlur={() => setOpen(false)}
          onChange={(event) => {
            setQuery(event.target.value);
            onDraftChange(event.target.value !== selectedLabel);
            setOpen(true);
            setActive(-1);
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              setQuery(selectedLabel);
              onDraftChange(false);
              setOpen(false);
              setActive(-1);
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
          className="w-full min-h-11 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 pl-9 pr-3 py-2.5 text-sm text-slate-900 dark:text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
        />
      </div>
      {open && options.length > 0 && (
        <ul id="calc-location-options" role="listbox" aria-label="Подходящие места" className="absolute z-20 mt-1 w-full max-h-72 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-1 shadow-lg">
          {options.map((place, index) => (
            <li
              key={`${place[3]}:${place[0]}`}
              id={`calc-location-option-${index}`}
              role="option"
              aria-selected={index === active}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => select(place)}
              className={`flex min-h-11 cursor-pointer gap-2 rounded-lg px-2.5 py-2 text-sm text-slate-900 dark:text-slate-100 ${index === active ? 'bg-slate-100 dark:bg-slate-800' : 'hover:bg-slate-50 dark:hover:bg-slate-800'}`}
            >
              <MapPin aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-teal-700 dark:text-teal-400" />
              <span className="min-w-0 break-words">
                {place[0]}
                <span className="block text-xs text-slate-600 dark:text-slate-400">{kinds[place[3]]}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      <p id="calc-location-help" role="status" className="mt-1.5 text-xs text-slate-600 dark:text-slate-400">
        {open && !options.length && state === 'loading' ? 'Загружаем подсказки…'
          : open && !options.length && state === 'error' ? 'Адреса недоступны. Выберите район или точку на карте.'
          : open && !options.length ? 'Совпадений нет. Попробуйте название улицы или района.'
          : 'Выберите подсказку. Район или станция задают примерную точку.'}
      </p>
    </div>
  );
}
