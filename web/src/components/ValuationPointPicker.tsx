import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import { X } from 'lucide-react';

type Point = [number, number];
const centres: Record<string, Point> = { moscow: [55.75124, 37.61842], spb: [59.93428, 30.33510], saratov: [51.53356, 46.03426] };
const limits: Record<string, [Point, Point]> = {
  moscow: [[55.22, 36.77], [56.19, 38.62]],
  spb: [[59.50, 29.42], [60.40, 31.18]],
  saratov: [[51.24, 45.55], [51.83, 46.56]],
};

type Props = {
  city: string;
  initialPoint?: Point;
  onClose: () => void;
  onApply: (point: Point) => void;
  onBrowseMarket: () => void;
};

export function ValuationPointPicker({ city, initialPoint, onClose, onApply, onBrowseMarket }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map>(null);
  const startRef = useRef<L.LatLng>(null);
  const viewportMoved = useRef(false);
  const [picked, setPicked] = useState<Point>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const modal = dialog.current;
    const container = canvas.current;
    if (!modal || !container) return;
    if (!modal.open) modal.showModal();
    let map: L.Map | undefined;
    let frame = 0;
    const focusWithoutScroll = (event: MouseEvent) => {
      if (event.button === 0 && !(event.target instanceof Element && event.target.closest('button,a,input')) && document.activeElement !== container) {
        container.focus({ preventScroll: true });
      }
    };
    try {
      const [southWest, northEast] = limits[city] ?? limits.moscow;
      const area = L.latLngBounds(southWest, northEast);
      const start = initialPoint && area.contains(initialPoint) ? initialPoint : undefined;
      map = L.map(container, { center: start ?? centres[city] ?? centres.moscow, zoom: start ? 15 : 12, zoomControl: false, minZoom: 9, maxBounds: area, maxBoundsViscosity: 1 });
      L.control.zoom({ zoomInTitle: 'Приблизить', zoomOutTitle: 'Отдалить' }).addTo(map);
      mapRef.current = map;
      startRef.current = start ? L.latLng(start) : null;
      viewportMoved.current = false;
      map.on('movestart zoomstart', () => { viewportMoved.current = true; });
      const marker = L.circleMarker(start ?? map.getCenter(), {
        radius: 8, weight: 3, color: 'white', fillColor: '#005fbe', fillOpacity: 1, interactive: false,
      });
      if (start) marker.addTo(map);
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        className: 'geoestate-basemap', referrerPolicy: 'strict-origin-when-cross-origin', maxZoom: 19,
      }).addTo(map);
      map.on('click', ({ latlng }: L.LeafletMouseEvent) => {
        if (!area.contains(latlng)) return;
        if (!map?.hasLayer(marker)) marker.addTo(map!);
        marker.setLatLng(latlng);
        setPicked([latlng.lat, latlng.lng]);
      });
      container.addEventListener('mousedown', focusWithoutScroll, true);
      frame = requestAnimationFrame(() => map?.invalidateSize({ pan: false }));
    } catch {
      setFailed(true);
    }
    return () => {
      cancelAnimationFrame(frame);
      container.removeEventListener('mousedown', focusWithoutScroll, true);
      map?.remove();
      mapRef.current = null;
      startRef.current = null;
      modal.close();
    };
  }, [city, initialPoint]);

  function chooseCentre() {
    const map = mapRef.current;
    if (!map) return;
    const centre = map.getCenter();
    const start = startRef.current;
    // Leaflet rounds the visual viewport to pixels. Choosing that unchanged
    // centre should keep the exact saved position, not create a new property.
    map.fire('click', { latlng: start && !viewportMoved.current ? start : centre });
  }

  return (
    <dialog ref={dialog} aria-labelledby="point-picker-title" className="point-picker surface" onCancel={event => { event.preventDefault(); onClose(); }}>
      <header className="point-picker-header">
        <div><h2 id="point-picker-title">Точка на карте</h2><p>Выберите место, затем подтвердите. Карта не определяет характеристики дома.</p></div>
        <button type="button" className="theme-control" aria-label="Закрыть карту" onClick={onClose}><X size={20} aria-hidden="true" /></button>
      </header>
      {failed && <p role="alert" className="point-picker-message">Карта недоступна. Закройте её и выберите адрес из подсказок.</p>}
      <div className="point-picker-map" ref={canvas} data-testid="valuation-map" aria-label="Карта для выбора точки" />
      <div className="point-picker-actions">
        <p aria-live="polite">{picked ? `${picked[0].toFixed(5)}, ${picked[1].toFixed(5)}` : 'Точку ещё не выбрали'}</p>
        <button type="button" className="control-button" disabled={failed} onClick={chooseCentre}>Выбрать центр</button>
        <button type="button" className="link-action" onClick={onBrowseMarket}>Открыть карту рынка</button>
        <button type="button" className="control-button" onClick={onClose}>Отмена</button>
        <button type="button" className="estimate-button" disabled={!picked || failed} onClick={() => { if (picked) onApply(picked); }}>Применить точку</button>
      </div>
    </dialog>
  );
}
