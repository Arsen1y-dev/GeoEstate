import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { List, X } from 'lucide-react';
import { createPortal } from 'react-dom';

// The key lives in the map's own controls rather than the scrolling inspector,
// so a collapsed mobile sheet never hides the meaning of the colors.
export function MapLegend({ title, children, mobileMount }: { title: string; children: ReactNode; mobileMount: HTMLSpanElement | null }) {
  const [open, setOpen] = useState(false);
  const control = useRef<HTMLDivElement>(null);
  const desktopTrigger = useRef<HTMLButtonElement>(null);
  const mobileTrigger = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const id = useId();
  const close = () => {
    setOpen(false);
    const trigger = mobileTrigger.current?.getClientRects().length ? mobileTrigger.current : desktopTrigger.current;
    trigger?.focus({ preventScroll: true });
  };

  useEffect(() => {
    if (!open) return;
    // In the mobile layout the trigger is portalled into the sheet, while
    // the panel remains outside its clip. Move focus into the opened panel.
    closeButton.current?.focus({ preventScroll: true });
    const dismissOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !control.current?.contains(event.target) && !mobileMount?.contains(event.target)) setOpen(false);
    };
    const dismissKeyboard = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      close();
    };
    document.addEventListener('pointerdown', dismissOutside);
    document.addEventListener('keydown', dismissKeyboard);
    return () => {
      document.removeEventListener('pointerdown', dismissOutside);
      document.removeEventListener('keydown', dismissKeyboard);
    };
  }, [open, mobileMount]);

  const button = (mobile = false) => <button ref={mobile ? mobileTrigger : desktopTrigger} className={mobile ? "theme-control market-legend-toggle" : "market-float market-center market-legend-toggle market-legend-desktop"} type="button"
      aria-label="Легенда карты" title="Легенда карты" aria-controls={id} aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <List size={17} aria-hidden="true" /><span aria-hidden="true">Шкала</span>
    </button>;

  return <div ref={control} className="market-legend-control">
    {button()}
    {mobileMount && createPortal(button(true), mobileMount)}
    <section id={id} hidden={!open} className="market-legend-popover market-float" data-map-occluder aria-label="Легенда карты">
      <header><h2>{title}</h2><button ref={closeButton} className="theme-control" type="button" aria-label="Закрыть легенду" onClick={close}><X size={17} aria-hidden="true"/></button></header>
      {children}
    </section>
  </div>;
}
