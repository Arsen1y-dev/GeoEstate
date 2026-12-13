export interface ApartmentInput {
  city?: string;
  is_studio?: boolean;
  housing_class?: string;
  is_newbuilding?: boolean;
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

export type ValuationPrefill = Partial<ApartmentInput> & { locationLabel?: string; listingPrice?: number };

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

export interface PredictionResult {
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

export interface ExplanationResult {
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
  trained_city?: string;
  model_type?: string;
  n_train_samples: number;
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
