import { useId, useRef, type KeyboardEvent, type PointerEvent, type ReactNode, type Ref } from 'react';
import { ChevronDown, ChevronUp, Maximize, Minimize } from 'lucide-react';

export type MapDetent = 'peek' | 'middle' | 'full';
const detents: MapDetent[] = ['peek', 'middle', 'full'];
export const mobileMap = () => window.matchMedia('(max-width: 767px), (max-width: 970px) and (max-height: 500px)').matches;
const shortLandscapeMap = () => window.matchMedia('(max-width: 767px) and (max-height: 550px) and (orientation: landscape), (max-width: 970px) and (max-height: 500px) and (orientation: landscape)').matches;

// Synchronized with --map-peek-height in market-map.css. On short screens
// save vertical space while retaining the 44px controls and text enlargement.
const peekHeight = () => shortLandscapeMap()
  ? Math.max(52, 3.25 * parseFloat(getComputedStyle(document.documentElement).fontSize)) : 72;

export function mapSheetHeight(detent: MapDetent, containerHeight: number) {
  const peek = peekHeight();
  const full = Math.max(peek, Math.min(containerHeight * .88, containerHeight - 76));
  if (detent === 'peek') return peek;
  return detent === 'full' ? full : Math.min(full, Math.max(104, containerHeight * .42));
}

type Gesture = {
  id: number; y: number; height: number; moved: boolean;
  samples: Array<{ y: number; time: number }>;
};

export function MapSheet({ detent, onDetent, description, actions, handleRef, children }: {
  detent: MapDetent; onDetent: (value: MapDetent) => void; description: ReactNode;
  actions?: ReactNode; handleRef: Ref<HTMLButtonElement>; children: ReactNode;
}) {
  const sheet = useRef<HTMLDivElement>(null);
  const gesture = useRef<Gesture>(null);
  const suppressClick = useRef(false);
  const frame = useRef(0);
  const id = useId();

  function move(event: PointerEvent<HTMLButtonElement>) {
    const drag = gesture.current;
    if (!drag || drag.id !== event.pointerId || !sheet.current) return;
    drag.moved ||= Math.abs(event.clientY - drag.y) > 5;
    if (!drag.moved) return;
    const container = sheet.current.parentElement!.clientHeight;
    const max = mapSheetHeight('full', container);
    const height = Math.min(max, Math.max(mapSheetHeight('peek', container), drag.height + drag.y - event.clientY));
    drag.samples = [...drag.samples.filter(sample => event.timeStamp - sample.time < 120), { y: event.clientY, time: event.timeStamp }];
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => sheet.current?.style.setProperty('--map-drag-height', `${height}px`));
  }

  function finish(event: PointerEvent<HTMLButtonElement>, cancelled = false) {
    const drag = gesture.current;
    if (!drag || drag.id !== event.pointerId || !sheet.current) return;
    gesture.current = null;
    cancelAnimationFrame(frame.current);
    suppressClick.current = drag.moved || cancelled;
    if (drag.moved && !cancelled) {
      const elapsed = event.timeStamp - (drag.samples[0]?.time ?? event.timeStamp);
      const velocity = elapsed > 0 && elapsed < 125 ? Math.max(-1.15, Math.min(1.15, (drag.samples[0].y - event.clientY) / elapsed)) : 0;
      const projected = drag.height + drag.y - event.clientY + velocity * 125;
      const container = sheet.current.parentElement!.clientHeight;
      const closest = detents.reduce((best, value) =>
        Math.abs(mapSheetHeight(value, container) - projected) < Math.abs(mapSheetHeight(best, container) - projected) ? value : best, detent);
      onDetent(closest);
    }
    sheet.current.removeAttribute('data-dragging');
    sheet.current.style.removeProperty('--map-drag-height');
  }

  function key(event: KeyboardEvent<HTMLButtonElement>) {
    if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? 2
      : Math.max(0, Math.min(2, detents.indexOf(detent) + (event.key === 'ArrowUp' ? 1 : -1)));
    onDetent(detents[next]);
  }

  return <div ref={sheet} className="map-sheet" data-map-occluder data-detent={detent}>
    <div className="map-sheet-head">
      <button ref={handleRef} type="button" className="map-sheet-handle"
        aria-label={detent === 'peek' ? 'Развернуть панель карты' : 'Свернуть панель карты'}
        aria-keyshortcuts="ArrowUp ArrowDown Home End" aria-describedby={`${id}-summary`} aria-expanded={detent !== 'peek'} aria-controls={id}
        onKeyDown={key}
        onPointerDown={event => {
          if (!event.isPrimary || event.button !== 0 || !sheet.current) return;
          suppressClick.current = false;
          const height = sheet.current.getBoundingClientRect().height;
          gesture.current = { id: event.pointerId, y: event.clientY, height, moved: false,
            samples: [{ y: event.clientY, time: event.timeStamp }] };
          sheet.current.style.setProperty('--map-drag-height', `${height}px`);
          sheet.current.setAttribute('data-dragging', '');
          event.currentTarget.setPointerCapture(event.pointerId);
        }} onPointerMove={move} onPointerUp={event => finish(event)} onPointerCancel={event => finish(event, true)}
        onLostPointerCapture={event => finish(event, true)}
        onClick={event => {
          if (suppressClick.current && event.detail !== 0) { suppressClick.current = false; return; }
          onDetent(detent === 'peek' ? 'middle' : detent === 'full' ? 'middle' : 'peek');
        }}>
        <span className="map-grabbar" aria-hidden="true" />
        <span className="map-sheet-label" id={`${id}-summary`}>{description}</span>
        {detent === 'peek' ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
      </button>
      {actions}
      {detent !== 'peek' && <button type="button" className="theme-control"
        aria-label={detent === 'full' ? 'Уменьшить панель карты' : 'Раскрыть панель карты полностью'}
        onClick={() => onDetent(detent === 'full' ? 'middle' : 'full')}>
        {detent === 'full' ? <Minimize size={16} aria-hidden="true" /> : <Maximize size={16} aria-hidden="true" />}
      </button>}
    </div>
    <div id={id} className="map-sheet-content">{children}</div>
  </div>;
}
