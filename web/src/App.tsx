import { valuationFields } from './utils/availability';
import { verifiedForecast } from './utils/versionedRadar';
import React, { Suspense, lazy } from 'react';
import type { MarketListingTarget, RadarOffer, ValuationPrefill } from './types';
import { isRadarOffer, mapCoordinates, offerKey } from './utils/radar';
import { addressMatchesMarket, cityArchiveAvailable, cityForecastAvailable, cityLiveMarketAvailable, cityMapAvailable } from './utils/cities.mjs';
import { fetchOfferRadar } from './api';
import { isSameOffer, offerIdentity, type OfferTrail } from './utils/dashboardRoute';
import { useFavoriteOffers, type SavedListing } from './utils/favoriteOffers';
import { useViewport } from './utils/useViewport';
import { Navbar } from './components/Navbar';
import { AppNotice } from './components/AppNotice';
import { ScreenErrorBoundary } from './components/ScreenErrorBoundary';
import { GeoEstateProvider, useGeoEstate } from './context/GeoEstateContext';

// Dynamic imports for code-splitting per /vercel-react-best-practices (bundle-dynamic-imports)
const ValuationCalculator = lazy(() =>
  import('./components/ValuationCalculator').then((m) => ({ default: m.ValuationCalculator }))
);
const H3Map = lazy(() =>
  import('./components/H3Map').then((m) => ({ default: m.H3Map }))
);
const AnomaliesRadar = lazy(() =>
  import('./components/AnomaliesRadar').then((m) => ({ default: m.AnomaliesRadar }))
);
const MarketAnalytics = lazy(() => import('./components/MarketAnalytics').then(m => ({ default: m.MarketAnalytics })));
const EngelsOverview = lazy(() => import('./components/EngelsOverview').then(m => ({ default: m.EngelsOverview })));
const EngelsObservations = lazy(() => import('./components/EngelsObservations').then(m => ({ default: m.EngelsObservations })));
const Favorites = lazy(() => import('./components/Favorites').then(m => ({ default: m.Favorites })));
const AboutThesis = lazy(() =>
  import('./components/AboutThesis').then((m) => ({ default: m.AboutThesis }))
);

const TabSkeleton: React.FC = () => (
  <div className="workspace-width screen skeleton-screen grid-cols-1 space-y-6" role="status" aria-label="Открываем раздел">
    <div className="h-9 w-full max-w-xs bg-slate-200 dark:bg-slate-800 rounded-xl" />
    <div className="h-4 w-2/3 bg-slate-200 dark:bg-slate-800 rounded-lg" />
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 pt-2">
      <div className="lg:col-span-5 h-[520px] bg-slate-200/80 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl" />
      <div className="lg:col-span-7 h-[520px] bg-slate-200/80 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl" />
    </div>
  </div>
);

function valuationFromOffer(item: RadarOffer, city: string): ValuationPrefill {
  const coords = mapCoordinates(item, city);
  const forecast = item.forecast_basis==='versioned' ? verifiedForecast(item) : undefined;
  return {
    city: item.city || city,
    listingPrice: item.actual_price,
    listingReference: { offerId: item.offer_id, source: item.source, availability: item.availability, checked_at: item.last_recheck_at, status_observed_at: item.status_observed_at, observedAt: item.price_observed_at ?? item.last_recheck_at ?? item.snapshot_at,
      status: item.is_closed ? 'withdrawn' : item.snapshot_status === 'unknown' ? 'unknown' : 'observed' },
    ...valuationFields(item.valuation_fields), rooms: item.rooms ?? -1, area_total: item.observed_fields && item.observed_area==null ? 0 : item.area_total, floor: item.floor ?? valuationFields(item.valuation_fields).floor, floors_total: item.floors_total ?? valuationFields(item.valuation_fields).floors_total,
    locationLabel: item.address || undefined,
    ...(coords ? { latitude: coords[0], longitude: coords[1] } : {}),
    radarEstimate: { city: item.city || city, source: item.source, offerId: item.offer_id,
      predictedPrice: item.predicted_price, askingPrice: item.actual_price,
      forecastBasis:forecast?'versioned':'historical_unverified', modelVersion:forecast?.model_version,
      calculationId:forecast?.calculation_id, forecastRange:forecast?.confidence_interval, calculatedAt:forecast?.calculated_at, comparableCount:forecast?.comparable_count,
      historicalPrice:item.legacy_saved_estimate?.predicted_price },
  };
}

const DashboardShell: React.FC = () => {
  useViewport();
  const { state, actions, meta } = useGeoEstate();
  const { activeTab, selectedCity, prefillData, route } = state;
  const engels = selectedCity === 'engels';
  const liveMarketAvailable = cityLiveMarketAvailable(selectedCity, meta.modelInfo);
  const engelsServerArchive = engels && cityArchiveAvailable(selectedCity, meta.modelInfo);
  const hasArchive = engels && (!!meta.engelsArchive || engelsServerArchive);
  // Keep the previous live calculator mounted while viewing an archive.
  const previousLiveCalculator = React.useRef<string>(null);
  React.useEffect(() => {
    if (liveMarketAvailable) previousLiveCalculator.current = selectedCity;
  }, [liveMarketAvailable, selectedCity]);
  const calculatorCity = liveMarketAvailable ? selectedCity : previousLiveCalculator.current;
  const marketMapAvailable = cityMapAvailable(selectedCity, meta.modelInfo);
  const forecastAvailable = cityForecastAvailable(selectedCity, meta.modelInfo);
  const { openInCalculator, clearPrefill, openInMap, returnToOffer, clearMapTarget, setFavoriteTrail, setActiveTab } = actions;

  const mapIntents = React.useRef(new Map<string, { city: string; point?: [number, number]; label?: string }>());
  const intentId = React.useRef(0);
  const knownOffers = React.useRef(new Map<string, SavedListing>());
  const favoriteOffers = useFavoriteOffers();
  const showFavorites = liveMarketAvailable || favoriteOffers.some(entry => entry.offer.city === 'engels');
  const mapTrail = activeTab === 'map' ? route.details.map : undefined;
  const assessmentTrail = activeTab === 'calculator' ? route.details.assessment : undefined;
  const identity = (mapTrail ?? assessmentTrail)?.offer;
  const activeOfferKey = identity ? `${identity.city}:${identity.source}:${identity.offerId}` : '';
  const appliedAssessment = React.useRef<string>(null);
  const [recovered, setRecovered] = React.useState<{ key: string; offer?: RadarOffer }>();
  const canLoadRadar = !!identity && cityForecastAvailable(identity.city, meta.modelInfo);
  const cachedOffer = identity && (knownOffers.current.get(activeOfferKey)
    ?? favoriteOffers.find(entry => isSameOffer(entry.offer, identity, selectedCity))?.offer);
  const candidateOffer = cachedOffer ?? (recovered?.key === activeOfferKey ? recovered?.offer : undefined);
  const activeOffer = candidateOffer && identity && isSameOffer(candidateOffer, identity, selectedCity)
    && addressMatchesMarket(selectedCity, candidateOffer.address) ? candidateOffer : undefined;
  const mapOffer = mapTrail ? activeOffer : undefined;
  const assessmentLoading = !!assessmentTrail && canLoadRadar && !activeOffer && recovered?.key !== activeOfferKey;
  const assessmentUnavailable = !!assessmentTrail && (!canLoadRadar || (!activeOffer && recovered?.key === activeOfferKey));
  const savedIntent = activeTab === 'map' && route.details.mapIntent ? mapIntents.current.get(route.details.mapIntent) : undefined;
  const mapIntent = savedIntent?.city === selectedCity ? savedIntent : undefined;
  const mapPoint = React.useMemo(() => mapOffer ? mapCoordinates(mapOffer, selectedCity) : mapIntent?.point,
    [mapOffer, selectedCity, mapIntent]);
  const mapListing: MarketListingTarget | undefined = mapOffer && mapPoint ? mapOffer : undefined;

  React.useEffect(() => {
    if (!identity || !canLoadRadar || cachedOffer || recovered?.key === activeOfferKey) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      controller.abort();
      setRecovered({ key: activeOfferKey });
    }, 25000);
    void fetchOfferRadar(identity.city, 0, controller.signal, true, true).then(result => {
      if (!controller.signal.aborted) setRecovered({ key: activeOfferKey, offer: result.items.find(row =>
        isRadarOffer(row, identity.city) && isSameOffer(row, identity, identity.city)) });
    }).catch(() => {
      if (!controller.signal.aborted) setRecovered({ key: activeOfferKey });
    }).finally(() => window.clearTimeout(timeout));
    return () => { controller.abort(); window.clearTimeout(timeout); };
  }, [identity, cachedOffer, recovered?.key, activeOfferKey, canLoadRadar]);

  // Back/Forward or a refresh keeps only the offer identity, never an address or price in the URL.
  React.useEffect(() => {
    if (!assessmentTrail) { appliedAssessment.current = null; return; }
    if (!forecastAvailable || !isRadarOffer(activeOffer, selectedCity) || appliedAssessment.current === activeOfferKey) return;
    appliedAssessment.current = activeOfferKey;
    openInCalculator(valuationFromOffer(activeOffer, assessmentTrail.offer.city), assessmentTrail);
  }, [assessmentTrail, activeOffer, activeOfferKey, forecastAvailable, selectedCity, openInCalculator]);

  function evaluateListing(item: RadarOffer, trail?: OfferTrail) {
    const city = item.city || selectedCity;
    if (!cityForecastAvailable(city, meta.modelInfo) || !addressMatchesMarket(city, item.address)) return;
    if (trail && isSameOffer(item, trail.offer, city)) {
      const key = offerKey(item, city);
      knownOffers.current.set(key, item);
      appliedAssessment.current = key;
      openInCalculator(valuationFromOffer(item, city), trail);
    } else openInCalculator(valuationFromOffer(item, city));
  }

  function openPointOnMap(point?: [number, number], label?: string) {
    const id = `${Date.now()}${String(++intentId.current).padStart(4, '0')}`;
    mapIntents.current.set(id, { city: selectedCity, point, label });
    openInMap(selectedCity, { mapIntent: id });
  }

  function showListingOnMap(item: SavedListing, origin?: OfferTrail) {
    const identity = offerIdentity(item, selectedCity);
    if (!identity || !cityMapAvailable(identity.city, meta.modelInfo) || !addressMatchesMarket(identity.city, item.address) || !mapCoordinates(item, identity.city)) return;
    knownOffers.current.set(offerKey(item, identity.city), item);
    const trail = origin ?? { offer: identity, origin: 'favorites', scroll: window.scrollY };
    if (!origin) setFavoriteTrail(trail);
    openInMap(identity.city, { map: trail });
  }
  const [visited, setVisited] = React.useState(() => new Set([activeTab]));
  React.useEffect(() => {
    setVisited(previous => previous.has(activeTab) ? previous : new Set([...previous, activeTab]));
  }, [activeTab]);

  return (
    <div className="app-shell">
      <Navbar />

      <main id="main-content" tabIndex={-1} className="app-main">
        {calculatorCity && (activeTab === 'calculator' || visited.has('calculator')) && <div hidden={!liveMarketAvailable || activeTab !== 'calculator'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <ValuationCalculator
              selectedCity={calculatorCity}
              prefillData={liveMarketAvailable ? prefillData : null}
              onClearPrefill={clearPrefill}
              onOpenMap={point => openPointOnMap(point)}
              onReturnToOffer={liveMarketAvailable && assessmentTrail ? () => returnToOffer(assessmentTrail) : undefined}
              offerRestoreStatus={!liveMarketAvailable ? undefined : assessmentLoading ? 'loading' : assessmentUnavailable ? 'unavailable' : undefined}
            />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {engels && !liveMarketAvailable && activeTab === 'calculator' && <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
          <EngelsOverview tab="calculator" hasArchive={hasArchive} />
        </Suspense></ScreenErrorBoundary>}
        {(activeTab === 'map' || visited.has('map')) && <div hidden={activeTab !== 'map'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <H3Map
              key={marketMapAvailable ? 'market' : 'base'}
              visible={activeTab === 'map'}
              marketLayerAvailable={marketMapAvailable}
              onOpenArchive={hasArchive && !liveMarketAvailable ? () => setActiveTab('analytics') : undefined}
              onOpenObservations={engels && liveMarketAvailable ? () => setActiveTab('anomalies') : undefined}
              initialPoint={marketMapAvailable ? mapPoint : undefined}
              initialListing={marketMapAvailable ? mapListing : undefined}
              initialListingOrigin={mapTrail?.origin}
              initialLabel={mapIntent?.label}
              onReturnToOffer={mapTrail ? () => returnToOffer(mapTrail) : undefined}
              onDismissTarget={clearMapTarget}
              onEvaluateListing={forecastAvailable && isRadarOffer(mapOffer, selectedCity) && mapTrail ? () => evaluateListing(mapOffer, mapTrail) : undefined}
              targetUnavailable={!!mapTrail && !mapPoint && (!canLoadRadar || !!candidateOffer || recovered?.key === activeOfferKey)}
              selectedCity={selectedCity}
              onEvaluateHexagon={forecastAvailable ? (lat, lon) =>
                openInCalculator({ city: selectedCity, latitude: lat, longitude: lon }) : undefined
              }
            />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {!forecastAvailable && liveMarketAvailable && (activeTab === 'anomalies' || visited.has('anomalies')) && <div hidden={activeTab !== 'anomalies'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <EngelsObservations visible={activeTab === 'anomalies'} canPlacePins={marketMapAvailable}
              returnTrail={activeTab === 'anomalies' ? route.details.radar : undefined} onOpenAnalytics={() => setActiveTab('analytics')}
              onShowMap={offer => {
                const identity = offerIdentity(offer, 'engels');
                if (identity) showListingOnMap(offer, { offer: identity, origin: 'anomalies', scroll: window.scrollY });
              }} />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {!liveMarketAvailable && activeTab === 'anomalies' && <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
          <EngelsOverview tab="anomalies" hasArchive={hasArchive} />
        </Suspense></ScreenErrorBoundary>}
        {forecastAvailable && (activeTab === 'anomalies' || visited.has('anomalies')) && <div hidden={activeTab !== 'anomalies'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <AnomaliesRadar
              visible={activeTab === 'anomalies'}
              selectedCity={selectedCity}
              onShowMap={showListingOnMap}
              onEvaluateAnomaly={evaluateListing}
            />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {(liveMarketAvailable || hasArchive) && (activeTab === 'analytics' || visited.has('analytics')) && <div hidden={activeTab !== 'analytics'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <MarketAnalytics selectedCity={selectedCity} visible={activeTab === 'analytics'}
              archive={engels ? meta.engelsArchive : undefined} engelsLive={engels && liveMarketAvailable} engelsServerArchive={engelsServerArchive}
              onOpenZone={marketMapAvailable ? point => openPointOnMap(point, 'Область из аналитики') : undefined} />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {!liveMarketAvailable && !hasArchive && activeTab === 'analytics' && <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
          <EngelsOverview tab="analytics" hasArchive={false} />
        </Suspense></ScreenErrorBoundary>}
        {showFavorites && (activeTab === 'favorites' || visited.has('favorites')) && <div hidden={activeTab !== 'favorites'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <Favorites visible={activeTab === 'favorites'} returnTrail={activeTab === 'favorites' ? route.details.favorites : undefined}
              onMap={showListingOnMap}
              onRestore={estimate => openInCalculator({ city: estimate.input.city, restoredEstimate: estimate })} />
          </Suspense></ScreenErrorBoundary>
        </div>}
        {!showFavorites && activeTab === 'favorites' && <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
          <EngelsOverview tab="favorites" hasArchive={hasArchive} />
        </Suspense></ScreenErrorBoundary>}
        {(activeTab === 'about' || visited.has('about')) && <div hidden={activeTab !== 'about'}>
          <ScreenErrorBoundary><Suspense fallback={<TabSkeleton />}>
            <AboutThesis selectedCity={selectedCity} visible={activeTab === 'about'} />
          </Suspense></ScreenErrorBoundary>
        </div>}
      </main>
      <AppNotice />
    </div>
  );
};

export const App: React.FC = () => (
  <GeoEstateProvider>
    <DashboardShell />
  </GeoEstateProvider>
);

export default App;
