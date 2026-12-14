import { useEffect, useMemo, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import type { MarketAnalyticsResult } from '../types';
import { formatDecimal, formatNum } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import { CITY_NAMES } from '../utils/marketSections';
import { DAY_MS, trendCalendar, trendDay, trendDayMs, trendHasPrice, trendSegments } from '../utils/marketTrend';

const CITY_COLORS: Record<string, string> = { moscow: 'var(--series-a)', spb: 'var(--series-b)', saratov: 'var(--series-c)', engels: 'var(--series-a)' };
const axisDate = new Intl.DateTimeFormat('ru-RU', { timeZone:'UTC', day:'numeric', month:'short' });
const marketPrice = (value: number) => `${formatNum(value)} ₽/м²`;

export function MarketTrend({ data, minDailySample = 3 }: { data: MarketAnalyticsResult; minDailySample?: number }) {
  const [full, setFull] = useState(false);
  const [chosen, setChosen] = useState<number>();
  const [box, setBox] = useState({ width: 400, height: 172 });
  const canvas = useRef<HTMLDivElement>(null);
  const plot = useRef<SVGSVGElement>(null);
  const cities = useMemo(() => data.cities.map(city => ({
    ...city, segments: trendSegments(city.series), byDay: new Map(city.series.map(day => [day.day, day])),
  })), [data.cities]);
  const points = useMemo(() => cities.flatMap(city => city.segments.flatMap(segment => segment)), [cities]);
  const calendar = data.start && data.end ? trendCalendar(data.start, data.end, points.map(point => point.day), full) : undefined;
  useEffect(() => {
    const node = canvas.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width > 0 && height > 0) setBox({ width, height });
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [!!calendar]);
  if (!calendar) return <p className="market-note" role="status">Недостаточно данных для динамики цены за м². Для одной точки нужно не меньше {minDailySample} цен за день.</p>;

  const {start, end, last} = calendar;
  const selected = chosen != null && chosen >= start && chosen <= end ? chosen : last;
  const currentDay = trendDay(selected);
  const spokenDate = radarDayLabel(currentDay)?.replace(/\s*г\.$/, ' года');
  const minimum = Math.min(...points.map(point => point.median_ppm2!));
  const maximum = Math.max(...points.map(point => point.median_ppm2!));
  const spread = maximum - minimum || Math.max(1000, maximum * .025);
  const lower = Math.max(0, minimum - spread * .1), upper = maximum + spread * .1;
  const top = 9, bottom = box.height - 9, left = 8, right = Math.max(left + 1, box.width - 8);
  const x = (day: number) => start === end ? (left + right) / 2 : left + (right-left)*(day-start)/(end-start);
  const y = (price: number) => bottom - (bottom-top)*(price-lower)/(upper-lower);
  const levels = [upper, (upper+lower)/2, lower];
  const wholeThousands = levels.map(value => formatNum(value / 1000));
  const axisLabels = new Set(wholeThousands).size === levels.length
    ? wholeThousands : levels.map(value => formatDecimal(value / 1000));
  const chooseFromPointer = (event: MouseEvent<HTMLDivElement> | PointerEvent<HTMLDivElement>) => {
    const exact = event.target instanceof Element ? event.target.closest('circle[data-day]')?.getAttribute('data-day') : null;
    const exactTime = exact ? trendDayMs(exact) : NaN;
    if (exactTime >= start && exactTime <= end) { setChosen(exactTime); return; }
    if (start === end) { setChosen(start); return; }
    // A touch can arrive before ResizeObserver has synced the viewBox. Translate
    // CSS event coordinates to SVG space, including any initial letterboxing.
    const svg = plot.current;
    const matrix = svg?.getScreenCTM();
    const relative = svg && matrix ? (() => {
      const cursor = svg.createSVGPoint();
      cursor.x = event.clientX; cursor.y = event.clientY;
      return cursor.matrixTransform(matrix.inverse()).x;
    })() : (event.clientX - event.currentTarget.getBoundingClientRect().left) *
      (box.width / Math.max(1,event.currentTarget.getBoundingClientRect().width));
    if (!Number.isFinite(relative)) return;
    const ratio = Math.min(1, Math.max(0, (relative - left) / (right - left)));
    setChosen(start + Math.round((end - start)/DAY_MS * ratio) * DAY_MS);
  };
  return <div className="price-trend">
    <div className="price-trend-coverage" data-single-city={cities.length === 1 || undefined}>
      {cities.map(city => <div key={city.city} className="price-trend-city">
        <b><i style={{ background: CITY_COLORS[city.city] }} />{CITY_NAMES[city.city] ?? city.city}</b>
        <span>{city.available ? `${city.segments.reduce((count, segment) => count + segment.length, 0)}/${data.period} дней с медианой · ${formatNum(city.price_observations)} наблюд.` : 'Нет выгрузки'}</span>
      </div>)}
    </div>
    {data.observation_scope === 'historical_only' && points.length === 1 &&
      <p className="market-note">Медиана есть только за один день. Этого недостаточно, чтобы определить тренд.</p>}
    <div className="price-trend-body">
      <div className="price-trend-y" aria-hidden="true">{levels.map((value, i) => <span key={value}>{axisLabels[i]} тыс.</span>)}</div>
      <div className="price-trend-canvas" ref={canvas} role="group" tabIndex={0} aria-label="Выбрать день на графике цены"
        aria-describedby="price-trend-instructions"
        onClick={chooseFromPointer} onPointerMove={event => { if (event.pointerType === 'mouse') chooseFromPointer(event); }}
        onKeyDown={event => {
          const key = event.key;
          if (!['ArrowLeft','ArrowRight','Home','End'].includes(key) || event.altKey || event.ctrlKey || event.metaKey) return;
          event.preventDefault();
          setChosen(key === 'Home' ? start : key === 'End' ? end : Math.min(end, Math.max(start, selected+(key === 'ArrowRight' ? DAY_MS : -DAY_MS))));
        }}>
        <svg ref={plot} viewBox={`0 0 ${box.width} ${box.height}`} role="img" aria-label="Дневная медиана цены предложения за квадратный метр"
          data-testid="market-trend-chart" className="price-trend-plot">
          {levels.map(value => <path key={value} d={`M${left} ${y(value)}H${right}`} stroke="var(--line)" />)}
          <line x1={x(selected)} y1={top} x2={x(selected)} y2={bottom} stroke="var(--secondary)" strokeDasharray="3 4" aria-hidden="true" />
          {cities.map(city => <g key={city.city} fill={CITY_COLORS[city.city]}>
            {city.segments.map(segment => <g key={segment[0].day}>
              {segment.length > 1 && <path d={segment.map((point,index) => `${index ? 'L' : 'M'}${x(trendDayMs(point.day))} ${y(point.median_ppm2!)}`).join(' ')}
                fill="none" stroke={CITY_COLORS[city.city]} strokeWidth="1.85" data-testid="trend-segment" />}
              {segment.map(point => <circle key={point.day} cx={x(trendDayMs(point.day))} cy={y(point.median_ppm2!)}
                r={point.day === currentDay ? 5.5 : 3.2} stroke={point.day === currentDay ? 'var(--surface)' : undefined}
                strokeWidth={point.day === currentDay ? 1.65 : undefined} data-day={point.day} data-city={city.city} />)}
            </g>)}
          </g>)}
        </svg>
      </div>
      <div className="price-trend-x"><span>{axisDate.format(start)}</span><span>₽ за м²</span><span>{start !== end && axisDate.format(end)}</span></div>
    </div>
    <div className="price-trend-day-actions">
      <button type="button" className="theme-control" aria-label="Предыдущий день" disabled={selected <= start}
        onClick={() => setChosen(selected - DAY_MS)}><ChevronLeft size={18} aria-hidden="true" /></button>
      <strong>{radarDayLabel(currentDay)}</strong>
      <button type="button" className="theme-control" aria-label="Следующий день" disabled={selected >= end}
        onClick={() => setChosen(selected + DAY_MS)}><ChevronRight size={18} aria-hidden="true" /></button>
    </div>
    <div className="price-trend-values" role="status" aria-live="polite" aria-atomic="true" data-testid="trend-day-summary">
      <span className="sr-only">{spokenDate}: </span>
      {cities.map(city => {
        const point = city.byDay.get(currentDay);
        return <div key={city.city}><b>{CITY_NAMES[city.city] ?? city.city}</b>
          <strong>{trendHasPrice(point) ? marketPrice(point!.median_ppm2!) : '—'}</strong>
          <small>{!city.available ? 'Нет выгрузки' : `N = ${formatNum(point?.count ?? 0)} ${trendHasPrice(point) ? 'наблюд.' : '· нет медианы'}`}</small>
        </div>;
      })}
    </div>
    <div className="price-trend-window">
      <p className="market-note" id="price-trend-instructions">Выберите день на графике или стрелками.</p>
      {calendar.clipped && <button type="button" className="link-action" onClick={() => setFull(value => !value)}>{full ? 'Даты с ценами' : 'Весь период'}</button>}
    </div>
  </div>;
}
