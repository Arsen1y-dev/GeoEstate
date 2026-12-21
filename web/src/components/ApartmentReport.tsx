import { availabilityLabel } from '../utils/availability';
import { useId, useRef, useState } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { FileText, Printer, X } from 'lucide-react';
import { formatDecimal, formatNum, formatRub } from '../utils/format';
import { sameListingAddress } from '../utils/addressSearch';
import { observationDate, presentationPrice } from '../utils/valuationPresentation';
import { localMarketDay, radarDayLabel, SOURCE_NAMES } from '../utils/radar';
import type { ApartmentInput, Estimate, ListingSnapshot, RadarEstimate } from '../types';
import './apartment-report.css';

export type ReportComparable = ListingSnapshot & {
  price: number;
  distance_km: number;
  observed_at: string;
};

interface ReportProps {
  city: string;
  cityLabel: string;
  label: string;
  result: Estimate | null;
  radarEstimate?: RadarEstimate;
  previousRadar?: RadarEstimate;
  input?: ApartmentInput;
  price?: number;
  priceLabel: string;
  comparables: ReportComparable[];
  loading: boolean;
}

const money = (value: number | undefined): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value > 0;
const clean = (value: string) => value.replace(/\s+/g, ' ').trim();
// Reports are optional snapshots. Bound individual sections so even unusual
// externally sourced addresses cannot push a normal report to a second page.
const short = (value: string, limit: number) => value.length <= limit ? value : `${value.slice(0, limit - 1).trimEnd()}…`;

function reportLocation(value: string, city: string) {
  const cleanLabel = clean(value);
  if (!cleanLabel || /^точка на карте(?:\s|$)/i.test(cleanLabel)) {
    return { title: city, kind: 'Территория · точка на карте, без точного адреса' };
  }
  const withoutCity = cleanLabel.startsWith(city + ',') ? cleanLabel.slice(city.length + 1).trim() : cleanLabel;
  const exact = !/^(?:мкр\.?|микрорайон|район|метро|территория)\s/i.test(withoutCity)
    && sameListingAddress(cleanLabel, cleanLabel);
  return { title: short(cleanLabel, 240), kind: exact ? 'Адрес' : 'Территория · без точного адреса' };
}

function snapshot({ city, cityLabel, label, result, radarEstimate, previousRadar, input, price, priceLabel, comparables }: ReportProps) {
  const prediction = result?.input.city === city ? result.prediction : undefined;
  const radar = radarEstimate?.city === city ? radarEstimate : undefined;
  const current = prediction?.predicted_price ?? radar?.predictedPrice;
  if (!money(current)) return null;
  const details = prediction ? result?.input : input;
  const interval = prediction?.confidence_interval ?? radar?.forecastRange;
  const range = interval && Number.isFinite(interval.lower_bound) && interval.lower_bound >= 0 && money(interval.upper_bound)
    && interval.lower_bound <= current && current <= interval.upper_bound
    ? presentationPrice(current, interval.lower_bound, interval.upper_bound) : undefined;
  const previous = prediction && previousRadar?.city === city && money(previousRadar.predictedPrice)
    ? formatRub(previousRadar.predictedPrice) : radar?.historicalPrice!=null && radar.historicalPrice!==current && money(radar.historicalPrice) ? formatRub(radar.historicalPrice) : undefined;
  return {
    ...reportLocation(prediction ? result!.label : label, cityLabel),
    headline: prediction ? 'Прогноз модели' : 'Оценка из радара',
    forecast: prediction ? `≈ ${formatRub(range?.price ?? presentationPrice(current, current, current).price)}` : formatRub(current),
    calculatedAt: prediction ? observationDate(result?.savedAt) : observationDate(radar?.calculatedAt),
    version: (prediction?.model_version ?? radar?.modelVersion)?.slice(0,10), calculation: (prediction?.calculation_id ?? radar?.calculationId)?.slice(0,10),
    availabilityLabel: result?.listingReference?availabilityLabel(result.listingReference):null,
    asking: money(price) ? formatRub(price) : undefined,
    priceLabel,
    previous,
    range: range ? `${formatRub(range.lower)} – ${formatRub(range.upper)}` : undefined,
    size: details?.city === city && money(details.area_total)
      ? `${formatDecimal(details.area_total)} м²${Number.isInteger(details.rooms) && details.rooms >= 0
        ? ` · ${details.rooms === 0 ? 'студия' : `${details.rooms} комн.`}` : ''}` : '',
    rows: comparables.filter(item => item.city === city).slice(0, 3).map(item => ({
      key: `${item.source}:${item.offer_id}`,
      address: short(clean(item.address), 112),
      price: formatRub(item.price),
      date: radarDayLabel(localMarketDay(item.observed_at, city)),
      distance: item.distance_km < .01 ? 'Менее 10 м по прямой' : `${formatNum(item.distance_km * 1000)} м по прямой`,
      source: SOURCE_NAMES[item.source],
    })),
  };
}

export function ApartmentReport(props: ReportProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const [report, setReport] = useState<ReturnType<typeof snapshot>>(null);
  if (props.loading || !(money(props.result?.prediction.predicted_price) || money(props.radarEstimate?.predictedPrice))) return null;

  return <>
    <button ref={trigger} type="button" className="control-button apartment-report-trigger" onClick={() => {
      const current = snapshot(props);
      if (!current) return;
      flushSync(() => setReport(current));
      dialog.current?.showModal();
    }}>
      <FileText size={17} aria-hidden="true" /> Отчёт по квартире
    </button>
    {createPortal(<dialog ref={dialog} className="apartment-report" aria-labelledby={titleId} onClose={() => {
      setReport(null);
      trigger.current?.focus({ preventScroll: true });
    }}>
      <header className="apartment-report-toolbar">
        <p>Предпросмотр отчёта</p>
        <div>
          <button type="button" className="control-button" onClick={() => window.print()} aria-label="Печать или сохранение в PDF">
            <Printer size={16} aria-hidden="true" /> Печать / PDF
          </button>
          <button autoFocus type="button" className="control-button apartment-report-close" aria-label="Закрыть отчёт" onClick={() => dialog.current?.close()}>
            <X size={20} aria-hidden="true" />
          </button>
        </div>
      </header>
      {report && <article className="apartment-report-sheet">
        <p className="apartment-report-brand">GeoEstate</p>
        <h2 id={titleId}>Отчёт по квартире</h2>
        <div className="apartment-report-object">
          <p>{report.kind}</p>
          <h3>{report.title}</h3>
          {report.size && <p>{report.size}</p>}
        </div>
        <dl className="apartment-report-prices">
          <div className="apartment-report-forecast">
            <dt>{report.headline}</dt>
            <dd>{report.forecast}</dd>
            {report.calculatedAt && <dd className="apartment-report-sub">Расчёт от {report.calculatedAt}{report.version && ` · Модель ${report.version} · Расчёт ${report.calculation??"—"}`}</dd>}
          </div>
          {report.asking && <div><dt>{report.priceLabel}</dt><dd>{report.asking}</dd>{report.availabilityLabel && <dd className="apartment-report-sub">{report.availabilityLabel}</dd>}</div>}
          {report.range && <div><dt>Диапазон оценки</dt><dd>{report.range}</dd></div>}
          {report.previous && <div><dt>Прежняя оценка из радара</dt><dd>{report.previous}</dd></div>}
        </dl>
        {report.rows.length > 0 && <section>
          <h3>Похожие предложения</h3>
          <ul className="apartment-report-rows">{report.rows.map(row => <li key={row.key}>
            <strong>{row.address}</strong><strong>{row.price}</strong>
            <small>{row.distance} · {row.source} · Наблюдение {row.date}</small>
          </li>)}</ul>
        </section>}
        <section>
          <h3>Что спросить на просмотре</h3>
          <ul className="apartment-report-questions">
            <li>Кто собственник и есть ли обременения?</li>
            <li>Что требует ремонта и были ли перепланировки?</li>
            <li>Что входит в цену и возможен ли торг?</li>
          </ul>
        </section>
        <footer>Модель опирается на цены объявлений, не сделок. Цены и статусы могут измениться. Перед просмотром уточните условия у продавца.</footer>
      </article>}
    </dialog>, window.document.body)}
  </>;
}
