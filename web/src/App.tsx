import React, { Suspense, lazy } from 'react';
import { Navbar } from './components/Navbar';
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
const AboutThesis = lazy(() =>
  import('./components/AboutThesis').then((m) => ({ default: m.AboutThesis }))
);

const TabSkeleton: React.FC = () => (
  <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6 animate-pulse">
    <div className="h-9 w-80 max-w-full bg-slate-200 dark:bg-slate-800 rounded-xl" />
    <div className="h-4 w-2/3 bg-slate-200 dark:bg-slate-800 rounded-lg" />
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 pt-2">
      <div className="lg:col-span-5 h-[520px] bg-slate-200/80 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl" />
      <div className="lg:col-span-7 h-[520px] bg-slate-200/80 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl" />
    </div>
  </div>
);

const DashboardShell: React.FC = () => {
  const { state, actions } = useGeoEstate();
  const { activeTab, selectedCity, prefillData } = state;
  const { openInCalculator, clearPrefill } = actions;

  const [mapPoint, setMapPoint] = React.useState<[number, number]>();
  React.useEffect(() => {
    if (activeTab !== 'map') setMapPoint(undefined);
    window.scrollTo(0, 0);
  }, [activeTab]);
  React.useEffect(() => setMapPoint(undefined), [selectedCity]);

  return (
    <div className="min-h-screen text-slate-900 dark:text-slate-100 flex flex-col font-sans transition-colors duration-200">
      <Navbar />

      <main id="main-content" tabIndex={-1} className="flex-1 scroll-mt-24">
        <Suspense fallback={<TabSkeleton />}>
          <div hidden={activeTab !== 'calculator'}>
            <ValuationCalculator
              selectedCity={selectedCity}
              prefillData={prefillData}
              onClearPrefill={clearPrefill}
              onOpenMap={point => {
                setMapPoint(point);
                actions.setActiveTab('map');
              }}
            />
          </div>
          {activeTab === 'map' ? (
            <H3Map
              initialPoint={mapPoint}
              selectedCity={selectedCity}
              onEvaluateHexagon={(lat, lon) =>
                openInCalculator({
                  city: selectedCity,
                  latitude: lat,
                  longitude: lon,
                })
              }
            />
          ) : null}
          {activeTab === 'anomalies' ? (
            <AnomaliesRadar
              selectedCity={selectedCity}
              onEvaluateAnomaly={(item) =>
                openInCalculator({
                  city: selectedCity,
                  listingPrice: item.actual_price,
                  rooms: item.rooms,
                  area_total: item.area_total,
                  floor: item.floor,
                  floors_total: item.floors_total,
                  ...(item.latitude && item.longitude
                    ? {
                        latitude: item.latitude,
                        longitude: item.longitude,
                        locationLabel: item.address || 'Место из объявления',
                      }
                    : {}),
                })
              }
            />
          ) : null}
          {activeTab === 'about' ? <AboutThesis /> : null}
        </Suspense>
      </main>

    </div>
  );
};

export const App: React.FC = () => (
  <GeoEstateProvider>
    <DashboardShell />
  </GeoEstateProvider>
);

export default App;
