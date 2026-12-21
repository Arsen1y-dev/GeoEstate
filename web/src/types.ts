export interface ApartmentInput {
  city?: string;
  is_studio?: boolean;
  housing_class?: string;
  is_newbuilding?: boolean;
  is_apartments?: boolean;
  rooms: number;
  area_total: number;
  area_living?: number;
  area_kitchen?: number;
  latitude: number;
  longitude: number;
  floor?: number;
  floors_total?: number;
  building_year?: number;
  ceiling_height?: number;
  renovation?: string;
  building_type?: string;
  bathroom_type?: string;
  windows?: string;
  has_furniture?: boolean;
  has_appliances?: boolean;
  has_passenger_elevator?: boolean;
  has_freight_elevator?: boolean;
  parking_underground?: boolean;
  deal_direct?: boolean;
  description?: string;
  nlp_tags?: string[];
}

export interface HouseFields {
  building_year?: number | null;
  floors_total?: number | null;
  building_type?: string | null;
}

export type Availability = "active" | "stale" | "unchecked" | "withdrawn";
export interface AvailabilityFields { availability?: Availability; checked_at?: string | null; last_recheck_at?: string | null; status_observed_at?: string | null; }
export interface CalculationProvenance { model_version?: string; preprocessing_version?: string; snapshot_version?: string; calculation_id?: string; comparable_count?: number; }

export interface ListingReference extends AvailabilityFields {
  offerId: string;
  source?: string;
  observedAt?: string | null;
  status?: 'observed' | 'withdrawn' | 'unknown';
}

export interface ListingSnapshot extends AvailabilityFields {
  valuation_fields?: Partial<ApartmentInput>;
  offer_id: string;
  source: string;
  city: string;
  address: string;
  url: string;
  status: 'observed' | 'withdrawn' | 'unknown';
  observed_at?: string | null;
  price?: number | null;
  latitude?: number | null;
  longitude?: number | null;
  rooms?: number | null;
  area_total?: number | null;
  floor?: number | null;
  house?: HouseFields;
  distance_km?: number | null;
}

export interface RadarEstimate {
  city: string;
  source?: string;
  offerId: string;
  predictedPrice: number;
  askingPrice: number;
  forecastBasis?: 'versioned' | 'historical_unverified';
  modelVersion?: string;
  calculationId?: string;
  historicalPrice?: number;
  calculatedAt?: string;
  forecastRange?: PredictionResult["confidence_interval"];
  comparableCount?: number;
}

export interface Estimate {
  submittedInput?: ApartmentInput;
  input: ApartmentInput;
  label: string;
  price?: number;
  prediction: PredictionResult;
  explanation: ExplanationResult | null;
  savedAt: number;
  listingReference?: ListingReference;
  radarEstimate?: RadarEstimate;
}

export type ValuationPrefill = Partial<ApartmentInput> & {
  restoredEstimate?: Estimate;
  listingImport?: boolean;
  locationLabel?: string;
  listingPrice?: number;
  radarEstimate?: RadarEstimate;
  listingReference?: ListingReference;
};

export interface SpatialMetrics {
  dist_center_km: number;
  dist_metro_m: number;
  count_metro_1000m: number;
  dist_schools_m: number;
  count_schools_1000m: number;
  dist_parks_m: number;
  count_parks_1000m: number;
  dist_malls_m: number;
  count_malls_1000m: number;
  dist_healthcare_m: number;
  count_healthcare_1000m: number;
  urban_quality_index: number;
}

export interface PredictionResult extends CalculationProvenance {
  input_mode?: 'quick' | 'detailed';
  predicted_price: number;
  predicted_price_per_m2: number;
  confidence_interval: {
    lower_bound: number;
    upper_bound: number;
    confidence_level_pct: number;
    relative_margin_pct?: number;
  };
  h3_res8: string;
  h3_res9: string;
  spatial_metrics: SpatialMetrics;
  nlp_extracted_tags?: string[];
  nlp_price_adjustment_rub?: number;
  status: string;
}

export interface ShapContribution {
  feature_name: string;
  feature_label_ru: string;
  feature_value: any;
  shap_value_rub: number;
  impact_direction: 'increase' | 'decrease' | 'neutral';
}

export interface ExplanationResult extends CalculationProvenance {
  predicted_price: number;
  base_value_rub: number;
  shap_contributions: ShapContribution[];
  top_positive_factors: ShapFactorContribution[];
  top_negative_factors: ShapFactorContribution[];
}

export interface ShapFactorContribution {
  feature_name: string;
  feature_label_ru: string;
  feature_value: any;
  shap_value_rub: number;
  impact_direction: 'increase' | 'decrease' | 'neutral';
}

export interface PriceHistoryPoint {
  price: number;
  checked_at: string;
  is_closed: boolean;
}

export interface AnomalyItem {
  offer_id: string;
  city?: string;
  source?: string;
  address: string;
  rooms: number;
  area_total: number;
  floor?: number;
  floors_total?: number;
  actual_price: number;
  predicted_price: number;
  undervalued_rub?: number;
  undervalued_pct: number;
  anomaly_z_score: number;
  h3_res8: string;
  dist_metro_m: number;
  urban_quality_index: number;
  latitude?: number;
  longitude?: number;
  url?: string;
  is_closed: boolean;
  first_seen_at?: string;
  last_checked_at?: string;
  closed_at?: string | null;
  days_on_market?: number;
  price_old?: number | null;
  price_change_pct?: number | null;
  price_history?: PriceHistoryPoint[];
}

export interface AnomaliesResult {
  total_found: number;
  active_count?: number;
  closed_count?: number;
  limit: number;
  min_undervalued_pct: number;
  items: AnomalyItem[];
}

export interface ActualityCheckResult {
  offer_id: string;
  city: string;
  source?: string;
  is_closed: boolean;
  status: string;
  actual_price?: number | null;
  price_old?: number | null;
  price_change_pct?: number | null;
  first_seen_at?: string | null;
  last_checked_at: string;
  closed_at?: string | null;
  days_on_market: number;
  price_changed: boolean;
  price_history: PriceHistoryPoint[];
  message: string;
}

export interface PriceHistoryResponse {
  offer_id: string;
  city: string;
  history: PriceHistoryPoint[];
}

export type H3SliceType = 'all' | 'active' | 'closed';

export interface H3FeatureProperties {
  h3_index: string;
  city?: string;
  resolution?: number;
  slice?: H3SliceType;
  listings_count: number;
  active_count?: number;
  closed_count?: number;
  liquidity_pct?: number;
  median_days_on_market?: number;
  median_price_per_m2: number;
  mean_price_per_m2: number;
  price_per_m2_median?: number;
  price_per_m2_mean?: number;
  urban_quality_index: number;
  urban_quality_index_mean?: number;
  centroid_lat: number;
  centroid_lon: number;
}

export interface H3Feature {
  type: "Feature";
  id: string;
  properties: H3FeatureProperties;
  geometry: {
    type: "Polygon";
    coordinates: number[][][];
  };
}

export interface H3LayerResult {
  type: "FeatureCollection";
  resolution: number;
  slice?: H3SliceType;
  city?: string;
  total_hexagons: number;
  features: H3Feature[];
}

export interface SliceMetricItem {
  count: number;
  MAPE_pct: number;
}

export interface ModelMetricEntry {
  MAE_mean: number;
  RMSE_mean?: number;
  MAPE_mean_pct: number;
  R2_mean: number;
  MAPE_ci95?: [number, number];
  features_label?: string;
}

export interface TopFeatureEntry {
  feature: string;
  importance: number;
  category?: string;
}

export interface CityModelSummary {
  trained_city?: string | null;
  market_supported?: boolean;
  live_market_supported?: boolean;
  archival_market_supported?: boolean;
  market_observation_scope?: 'historical_only' | null;
  archival_price_observations?: number;
  archival_first_day?: string | null;
  archival_last_day?: string | null;
  map_supported?: boolean;
  districts_supported?: boolean;
  forecast_supported?: boolean;
  model_type?: string | null;
  n_train_samples?: number;
  n_total_samples?: number;
  active_count?: number;
  closed_count?: number;
  features_count?: number;
  validation_strategy?: string;
  nlp_total_importance_pct?: number;
  metrics?: Record<string, ModelMetricEntry>;
  lightgbm_comparison?: ModelMetricEntry & { model_name?: string };
  slice_error_analysis?: {
    by_rooms?: Record<string, SliceMetricItem>;
    by_distance_belt?: Record<string, SliceMetricItem>;
  };
  top_features?: TopFeatureEntry[];
  [key: string]: any;
}

export interface ModelInfo {
  model_type: string;
  trained_city: string;
  n_train_samples: number;
  validation_strategy: string;
  metrics: {
    [key: string]: ModelMetricEntry;
  };
  features_count: number;
  h3_resolutions: number[];
  nlp_total_importance_pct?: number;
  slice_error_analysis?: {
    by_rooms?: Record<string, SliceMetricItem>;
    by_distance_belt?: Record<string, SliceMetricItem>;
  };
  top_features?: TopFeatureEntry[];
  cities?: Record<string, CityModelSummary>;
}

export interface MarketMapQuery {
  city: string;
  resolution: number;
  slice: H3SliceType;
  min_price?: number;
  max_price?: number;
  min_area?: number;
  max_area?: number;
  rooms?: number;
}

export interface MarketProperties extends H3FeatureProperties {
  observed_at?: string | null;
  paired_count: number;
  change_pct: number | null;
  infrastructure_available: boolean;
  unknown_count: number;
}

export interface MarketFeature extends H3Feature { properties: MarketProperties }

export interface MarketMapResult extends H3LayerResult {
  features: MarketFeature[];
  listings_count: number;
  observed_at?: string | null;
  catalog_observed_at?: string | null;
  period_start?: string | null;
  period_end?: string | null;
  min_pairs: number;
}

export interface MarketAreaResult {
  items: ListingSnapshot[];
  total: number;
  observed_at?: string | null;
}

export type VersionedRadarForecast = {state:'stale'|'missing'|'ineligible'} | {
  state:'matched'; predicted_price:number; predicted_price_per_m2:number; undervalued_pct:number; calculated_at:string;
  model_version:string; preprocessing_version:string; snapshot_version:string; calculation_id:string; feature_sha256:string;
  confidence_interval:PredictionResult['confidence_interval']; comparable_count:number; input_mode:'quick'|'detailed';
};
export type VersionedRadarSummary = {scope:'saved_forecast_shortlist'; basis:'legacy_saved_forecast'; market_complete:false;
  state:'available'|'stale'|'unavailable'; source_snapshot_matches:boolean; captured_at?:string;
  batch_source_count?:number; batch_recalculated?:number; shortlist_count?:number; matched_count?:number; stale_count?:number; missing_count?:number; ineligible_count?:number;};
export interface RadarOffer extends Omit<AnomalyItem, 'rooms'>, AvailabilityFields {
  rooms: number | null;
  observed_fields?: boolean;
  observed_area?: number | null;
  floor_conflict?: boolean;
  forecast_basis?: 'versioned' | 'historical_unverified';
  legacy_saved_estimate?: {predicted_price:number;undervalued_pct:number};
  versioned_forecast?: VersionedRadarForecast;
  valuation_fields?: Partial<ApartmentInput>;
  published_on?: string | null;
  publication_precision?: 'reported' | 'reconstructed' | null;
  publication_label?: string | null;
  snapshot_at?: string | null;
  snapshot_status?: 'observed' | 'withdrawn' | 'unknown';
  last_recheck_at?: string | null;
  price_observed_at?: string | null;
  price_drop_pct?: number | null;
}

export interface OfferRadarResult {
  versioned_forecasts?: VersionedRadarSummary;
  items: RadarOffer[];
  total_found: number;
  active_count: number;
  closed_count: number;
  unknown_count?: number;
  invalid_count?: number;
  observed_at?: string | null;
}

export interface RadarObservation extends PriceHistoryPoint { day?: string }

export type MarketListingTarget = Pick<RadarOffer, 'offer_id' | 'source' | 'city' | 'address' | 'actual_price' | 'is_closed' | 'last_recheck_at' | 'latitude' | 'longitude' | 'url'>;

export interface MarketMonitoringCounts {
  cycles: number;
  observed_days?: number;
  new_links: number | null;
  new_cards: number | null;
  rechecked: number | null;
  confirmed_active: number | null;
  confirmed_removed: number | null;
  newly_removed: number | null;
  price_changes: number | null;
  unknown: number | null;
  new_links_reported_cycles: number;
  new_cards_reported_cycles: number;
  rechecked_reported_cycles: number;
}
export interface MarketAnalyticsDay {
  day: string;
  covered?: boolean;
  partial_day?: boolean;
  paired_previous_day_count?: number | null;
  paired_previous_day_median_pct?: number | null;
  monitoring?: MarketMonitoringCounts | null;
  count: number;
  median_ppm2: number | null;
  appeared: number | null;
  withdrawn: number | null;
}
export interface MarketAnalyticsCity {
  city: string;
  available: boolean;
  first_day: string | null;
  last_day: string | null;
  unique_offers: number;
  observed_days?: number;
  price_observations: number;
  median_ppm2: number | null;
  latest_offer_count?: number | null;
  appeared: number | null;
  withdrawn: number | null;
  paired_count: number | null;
  decreased_count: number | null;
  complete_paired_count?: number;
  complete_paired_median_pct?: number | null;
  last_complete_price_day?: string | null;
  monitoring?: MarketMonitoringCounts | null;
  monitoring_latest_at?: string | null;
  catalog_file_updated_at?: string | null;
  monitoring_truncated?: boolean;
  observation_scope?: 'live' | 'historical_only';
  availability_evaluated?: boolean;
  decrease_pct: number | null;
  median_decrease_pct: number | null;
  series: MarketAnalyticsDay[];
}
export interface MarketAnalyticsResult {
  observation_scope?: 'historical_only' | 'live';
  availability_evaluated?: boolean;
  start: string | null;
  end: string | null;
  period: number;
  cities: MarketAnalyticsCity[];
  selected: {
    city: string;
    distribution_count: number;
    distribution: { from: number; to: number | null; count: number }[];
    zones: { h3_index: string; latitude: number; longitude: number; count: number; median_ppm2: number | null; last_day: string }[];
  } | null;
}
export interface ResearchCityEvidence {
  city: string;
  available: boolean;
  n_samples: number | null;
  validation: string | null;
  target: string | null;
  period_start: string | null;
  period_end: string | null;
  methods: { key: string; mae: number | null; rmse: number | null; mape: number | null; r2: number | null }[];
}
export interface SavedOfferObservation extends AvailabilityFields {
  source: string;
  offer_id: string;
  latest_price: number | null;
  price_observed_at: string | null;
  last_recheck_at: string | null;
  status_observed_at?: string | null;
  status: 'observed' | 'withdrawn' | 'unknown';
}
