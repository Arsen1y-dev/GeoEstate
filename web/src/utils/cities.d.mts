import type { ModelInfo } from '../types';

export const CITY_NAMES: Readonly<Record<string, string>>;
export const CITY_IDS: ReadonlySet<string>;
export const ENGELS_CENTER: [number, number];
export function cityId(value: unknown): string | undefined;
export function cityMarketAvailable(city: string, info?: Pick<ModelInfo, 'cities'> | null): boolean;
export function cityLiveMarketAvailable(city: string, info?: Pick<ModelInfo, 'cities'> | null): boolean;
export function cityArchiveAvailable(city: string, info?: Pick<ModelInfo, 'cities'> | null): boolean;
export function cityMapAvailable(city: string, info?: Pick<ModelInfo, 'cities'> | null): boolean;
export function cityForecastAvailable(city: string, info?: Pick<ModelInfo, 'cities'> | null): boolean;
export function hasMetro(city: string): boolean;
export function cityAddressVerdict(city: string, label: unknown): 'match' | 'foreign' | 'conflict' | 'unknown';
export function isEngelsAddress(label: string): boolean;
export function addressMatchesMarket(city: string, label: string): boolean;
