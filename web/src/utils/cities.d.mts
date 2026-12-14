import type { ModelInfo } from '../types';

export const CITY_NAMES: Readonly<Record<string, string>>;
export const CITY_IDS: ReadonlySet<string>;
export const ENGELS_CENTER: [number, number];
export function cityId(value: unknown): string | undefined;
export function cityMarketAvailable(city: string, info?: ModelInfo | null): boolean;
export function cityArchiveOnly(city: string, info?: ModelInfo | null): boolean;
export function cityMapAvailable(city: string, info?: ModelInfo | null): boolean;
export function cityForecastAvailable(city: string, info?: ModelInfo | null): boolean;
export function hasMetro(city: string): boolean;
export function isEngelsAddress(label: string): boolean;
export function addressMatchesMarket(city: string, label: string): boolean;
