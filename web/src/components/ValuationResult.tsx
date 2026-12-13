import { useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ChevronDown, Landmark, TrainFront, Trees, ChartNoAxesColumn, Minus } from 'lucide-react';
import type { ApartmentInput, ExplanationResult, PredictionResult, ShapContribution } from '../types';
import { formatRub, formatNum, formatDecimal } from '../utils/format';

export interface Estimate {
  input: ApartmentInput;
  label: string;
  price?: number;
  prediction: PredictionResult;
  explanation: ExplanationResult | null;
}

function factorLabel(factor: ShapContribution) {
  switch (factor.feature_name) {
    case 'h3_res8': return 'Район';
    case 'h3_res9': return 'Квартал';
    case 'dist_center_km': return 'Расстояние до центра';
    case 'urban_quality_index': return 'Инфраструктура поблизости';
    case 'count_healthcare_1000m': return 'Медучреждения в радиусе 1 км';
    default: return factor.feature_label_ru.replace(/^NLP:\s*/, '');
  }
}

function Factors({ explanation }: { explanation: ExplanationResult }) {
  const [expanded, setExpanded] = useState(false);
  const factors = explanation.shap_contributions;
  const max = Math.max(1, ...factors.map(item => Math.abs(item.shap_value_rub)));
  return (
    <section className="panel factors">
      <div className="flex items-center justify-between gap-2">
        <h2>Что влияет на цену</h2>
        {factors.length > 3 && (
          <button type="button" className="link-action" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {expanded ? 'Свернуть' : 'Все факторы'} <ChevronDown size={16} className={expanded ? 'rotate-180' : ''} />
          </button>
        )}
      </div>
      {(expanded ? factors : factors.slice(0, 3)).map(factor => {
        const value = factor.shap_value_rub;
        const Icon = value === 0 ? Minus : value > 0 ? ArrowUpRight : ArrowDownRight;
        return (
          <div className="factor" key={factor.feature_name}>
            <div className="flex justify-between gap-2 items-start">
              <span>{factorLabel(factor)}</span>
              <strong className={value < 0 ? 'negative' : value > 0 ? 'positive' : ''}>
                <Icon size={16} aria-hidden="true" />{value > 0 ? '+' : ''}{formatRub(value)}
              </strong>
            </div>
            <div className="factor-track" aria-hidden="true">
              <div className={value < 0 ? 'bg-rose-500' : 'bg-brand-500'} style={{ width: Math.abs(value) / max * 100 + '%' }} />
            </div>
          </div>
        );
      })}
      {expanded && <p className="text-sm text-slate-600 dark:text-slate-400">Базовый уровень модели — {formatRub(explanation.base_value_rub)}. Полосы показывают размер вклада относительно самого сильного фактора. Для незаполненных полей модель может использовать значения по умолчанию.</p>}
    </section>
  );
}

interface ResultProps {
  city: string;
  result: Estimate | null;
  price?: number;
  loading: boolean;
  error: boolean;
}

export function ValuationResult({ city, result, price, loading, error }: ResultProps) {
  const prediction = result?.prediction;
  const spatial = prediction?.spatial_metrics;
  const range = prediction?.confidence_interval;
  const difference = price && prediction ? price - prediction.predicted_price : 0;
  return (
    <>
      <div className="panel overflow-hidden">
        <div className="price-scene" data-city={city}>
          <h2>{prediction?.input_mode === 'quick' ? 'Быстрая оценка' : 'Оценка стоимости'}</h2>
          {prediction && range ? (
            <>
              <p className="price-value">{formatRub(prediction.predicted_price)}</p>
              <p className="unit-value">{formatRub(prediction.predicted_price_per_m2)} за м²</p>
              <div className="price-range">
                <p>Ориентировочный диапазон</p>
                <strong title={range.relative_margin_pct != null ? '±' + range.relative_margin_pct + '%' : undefined}>
                  {formatRub(range.lower_bound)} – {formatRub(range.upper_bound)}
                </strong>
              </div>
            </>
          ) : (
            <p className="estimate-prompt">
              {loading ? 'Рассчитываем стоимость…' : error ? 'Оценка пока недоступна' : 'Уточните параметры и нажмите «Оценить квартиру».'}
            </p>
          )}
        </div>
        {!!price && (
          <div className="comparison">
            <b>В объявлении — {formatRub(price)}</b>
            {prediction && <p>{difference === 0 ? 'Цена совпадает с оценкой' :
              `На ${formatRub(Math.abs(difference))} ${difference > 0 ? 'выше' : 'ниже'} оценки модели`}</p>}
          </div>
        )}
        {spatial && (
          <dl className="neighborhood">
            <div>
              <Landmark aria-hidden="true" className="text-brand-600 dark:text-brand-400" />
              <dt>До центра</dt><dd>{formatDecimal(spatial.dist_center_km)} км</dd>
            </div>
            {result?.input.city !== 'saratov' && spatial.dist_metro_m >= 0 && (
              <div>
                <TrainFront aria-hidden="true" className="text-violet-500 dark:text-violet-400" />
                <dt>До метро</dt><dd>{formatNum(spatial.dist_metro_m)} м</dd>
              </div>
            )}
            <div>
              <Trees aria-hidden="true" className="text-emerald-600 dark:text-emerald-400" />
              <dt>Индекс среды</dt><dd>{formatDecimal(spatial.urban_quality_index)} <span>/ 100</span></dd>
            </div>
          </dl>
        )}
      </div>
      {!!prediction?.nlp_price_adjustment_rub && (
        <p className="comparison panel">Вклад описания — {formatRub(prediction.nlp_price_adjustment_rub)}</p>
      )}
      {result?.explanation
        ? <Factors explanation={result.explanation} />
        : <div className="panel waiting-factors">
            <ChartNoAxesColumn size={28} aria-hidden="true" />
            <h2>Что влияет на цену</h2>
            <p>{result ? 'Факторы недоступны. Повторите оценку позже.' : 'После расчёта здесь появится вклад каждого параметра в стоимость.'}</p>
          </div>}
    </>
  );
}
