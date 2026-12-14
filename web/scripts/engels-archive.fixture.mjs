export function publishedEngelsArchive() {
  const end = '2026-11-09', dayMs = 86_400_000, last = Date.parse(end);
  const scope = { observation_scope: 'historical_only', availability_evaluated: false };
  const observations = new Map([
    ['2026-11-07', [3, null]], ['2026-11-08', [12, 118000]], [end, [13, 119000]],
  ]);
  const periods = Object.fromEntries([7, 14, 30, 60, 90].map(period => {
    const start = last - (period - 1) * dayMs;
    const series = Array.from({ length: period }, (_, i) => {
      const day = new Date(start + i * dayMs).toISOString().slice(0, 10);
      const [count, median_ppm2] = observations.get(day) ?? [0, null];
      return {day, covered: count > 0, count, median_ppm2, appeared: null, withdrawn: null};
    });
    const city = { ...scope, city: 'engels', available: true, first_day: '2026-11-07', last_day: end,
      unique_offers: 13, observed_days: 3, price_observations: 28, median_ppm2: 119000,
      latest_offer_count: null, appeared: null, withdrawn: null, paired_count: null, decreased_count: null,
      decrease_pct: null, median_decrease_pct: null, series };
    return [period, {...scope, period, start: series[0].day, end, cities: [city], selected: {
      ...scope, city: 'engels', distribution_count: 13,
      distribution: [{ from: 0, to: 7000000, count: 13 }, { from: 7000000, to: null, count: 0 }], zones: [],
    }}];
  }));
  return { schema_version: 1, city: 'engels', ...scope, periods };
}
