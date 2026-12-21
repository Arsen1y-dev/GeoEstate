import { useEffect, useId, useMemo, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import type { MarketAnalyticsResult } from '../types';
import { formatDecimal, formatNum, formatRubPerSquareMeter } from '../utils/format';
import { radarDayLabel } from '../utils/radar';
import { CITY_NAMES } from '../utils/marketSections';
import { DAY_MS, trendCalendar, trendDay, trendDayMs, trendHasPrice, trendSegments } from '../utils/marketTrend';

const CITY_COLORS: Record<string, string> = { moscow: 'var(--chart-moscow)', spb: 'var(--chart-spb)', saratov: 'var(--chart-saratov)', engels: 'var(--chart-engels)' };
const CITY_DASH: Record<string, string> = { spb: '6 3', saratov: '2 3', engels: '9 3 2 3' };
const axisDate = new Intl.DateTimeFormat('ru-RU', { timeZone:'UTC', day:'numeric', month:'short' });

export function MarketTrend({ data, minDailySample = 3 }: { data: MarketAnalyticsResult; minDailySample?: number }) {
  const instructions = useId();
  const [full, setFull] = useState(false);
  const [chosen, setChosen] = useState<number>();
  const [box, setBox] = useState({ width: 400, height: 172 });
  const canvas = useRef<HTMLDivElement>(null);
  const plot = useRef<SVGSVGElement>(null);
  const cities = useMemo(() => data.cities.map(city => {
    const points = city.available ? city.series.filter(point =>
      (!data.start || point.day >= data.start) && (!data.end || point.day <= data.end)) : [];
    return {...city, segments: [...trendSegments(points.filter(point=>!point.partial_day),minDailySample),
      ...points.filter(point=>point.partial_day && trendHasPrice(point,minDailySample)).map(point=>[point])],
      byDay: new Map(city.series.map(day => [day.day, day]))};
  }), [data.cities, data.start, data.end, minDailySample]);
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
  const lastComplete = points.filter(d=>!d.partial_day).map(d=>trendDayMs(d.day)).filter(d=>d>=start && d<=end).sort((a,b)=>b-a)[0];
  const selected = chosen != null && chosen >= start && chosen <= end ? chosen : (lastComplete ?? last);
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
    {cities.length > 1 && <div className="price-trend-coverage">
      {cities.map(city => <div key={city.city} className="price-trend-city">
        <b><svg width="23" height="10" aria-hidden="true"><line x1="0" x2="22" y1="5" y2="5"
          stroke={CITY_COLORS[city.city]} strokeWidth="2" strokeDasharray={CITY_DASH[city.city]}/></svg>{CITY_NAMES[city.city] ?? city.city}</b>
      </div>)}
    </div>}
    {points.some(point=>point.partial_day) && <p className="market-note">Пустая точка — неполный день; не соединяем с завершёнными днями.</p>}
    {points.length === 1 &&
      <p className="market-note">Медиана есть только за один день. Этого недостаточно, чтобы определить тренд.</p>}
    <div className="price-trend-body">
      <div className="price-trend-y" aria-hidden="true">{levels.map((value, i) => <span key={value}>{axisLabels[i]} тыс.</span>)}</div>
      <div className="price-trend-canvas" ref={canvas} role="group" tabIndex={0} aria-label="Выбрать день на графике цены"
        aria-describedby={instructions}
        onClick={chooseFromPointer} onPointerMove={event => {
          if (event.pointerType === 'mouse' || event.buttons === 1) chooseFromPointer(event);
        }}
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
                fill="none" stroke={CITY_COLORS[city.city]} strokeDasharray={cities.length > 1 ? CITY_DASH[city.city] : undefined} strokeWidth="2" data-testid="trend-segment" />}
              {segment.map(point => <circle key={point.day} cx={x(trendDayMs(point.day))} cy={y(point.median_ppm2!)}
                r={point.day === currentDay ? 5.5 : 3.2} fill={point.partial_day ? 'var(--surface)' : undefined}
                stroke={point.partial_day ? CITY_COLORS[city.city] : point.day === currentDay ? 'var(--surface)' : undefined}
                strokeWidth={point.partial_day ? 2 : point.day === currentDay ? 1.65 : undefined} data-day={point.day} data-city={city.city} />)}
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
        const valid = city.available && trendHasPrice(point,minDailySample);
        return <div key={city.city} data-city={city.city}>
          {cities.length > 1 && <b>{CITY_NAMES[city.city] ?? city.city}</b>}
          {valid && <strong>{formatRubPerSquareMeter(point!.median_ppm2!)}</strong>}
          <small>{!city.available ? 'Нет выгрузки' : !point || point.covered === false || !point.count ?
            'Нет наблюдений цены' : `N = ${formatNum(point.count)} ${valid ? 'наблюд.' : '· нет медианы'}`}{point?.partial_day && ' · неполный день'}</small>
        </div>;
      })}
    </div>
    <div className="price-trend-window">
      <p className="market-note" id={instructions}>Выберите день на графике или стрелками.</p>
      {calendar.clipped && <button type="button" className="link-action" onClick={() => setFull(value => !value)}>{full ? 'Даты с ценами' : 'Весь период'}</button>}
    </div>
  </div>;
}
