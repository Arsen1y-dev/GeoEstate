import type { H3FeatureProperties } from '../types';

type MetricValues = Pick<H3FeatureProperties, 'listings_count'> & Partial<H3FeatureProperties>;

export type MetricType = 'price' | 'urban_quality' | 'density' | 'liquidity';

export function getMedianPrice(p: MetricValues) {
  return p.median_price_per_m2 ?? p.price_per_m2_median ?? 0;
}

export function getUrbanQuality(p: MetricValues) {
  return p.urban_quality_index ?? p.urban_quality_index_mean ?? 0;
}

export function getLiquidityPct(p: MetricValues) {
  const closed = p.closed_count ?? 0;
  const total = (p.active_count ?? 0) + closed;
  return p.liquidity_pct ?? (total > 0 ? 100 * closed / total : 0);
}

export function median(values: number[]) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length ? (sorted[mid] + sorted[Math.floor((sorted.length - 1) / 2)]) / 2 : 0;
}

const metrics = {
  price: { title: 'Цена за м², ₽', read: getMedianPrice },
  density: { title: 'Объявлений в ячейке', read: (p: MetricValues) => p.listings_count },
  urban_quality: { title: 'Индекс инфраструктуры', read: getUrbanQuality },
  liquidity: { title: 'Доля снятых, %', read: getLiquidityPct },
};

export function marketScale(metric: MetricType, rows: MetricValues[]) {
  const { title, read } = metrics[metric];
  const colors = metric === 'liquidity' ? ['#35ad83', '#ecd05b', '#ef9142', '#ee5364']
    : metric === 'urban_quality' ? ['#c5ecdb', '#73ceae', '#38a788', '#157562']
    : ['#bfdfff', '#73bcff', '#328ef5', '#245fc5', '#382c91'];
  const values = rows.map(read).sort((a, b) => a - b);
  const quintiles = [1, 2, 3, 4].map(i => values[Math.floor(values.length * i / 5)]);
  const thresholds = metric === 'urban_quality' ? [25, 50, 75] : metric === 'liquidity' ? [20, 45, 70]
    : [...new Set(quintiles.filter(n => n > values[0]))];
  const swatches = colors.slice(0, thresholds.length + 1);
  const bands = swatches.map((color, i) => ({ color, from: i ? thresholds[i - 1] : null, to: thresholds[i] }));
  return {
    title, bands,
    colorOf(row: MetricValues) {
      const value = read(row);
      return swatches[thresholds.filter(limit => value >= limit).length];
    },
  };
}
