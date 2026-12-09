import React, { startTransition } from 'react';

export type TransitionKind = 'tab-fade' | 'nav-forward' | 'panel-toggle';

/**
 * Executes a state update inside the browser's View Transition API (if supported)
 * and React's startTransition, following /vercel-react-view-transitions.
 */
export function runWithViewTransition(
  kind: TransitionKind,
  updateCallback: () => void
): void {
  const doc = document as Document & {
    startViewTransition?: (cb: () => void) => { finished: Promise<void> };
  };

  const prefersReducedMotion =
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (!doc.startViewTransition || prefersReducedMotion) {
    startTransition(() => {
      updateCallback();
    });
    return;
  }

  document.documentElement.dataset.vtKind = kind;
  const vt = doc.startViewTransition(() => {
    startTransition(() => {
      updateCallback();
    });
  });

  vt.finished.finally(() => {
    delete document.documentElement.dataset.vtKind;
  });
}

interface ViewTransitionBoxProps {
  name?: string;
  className?: string;
  children: React.ReactNode;
}

export const ViewTransitionBox: React.FC<ViewTransitionBoxProps> = ({
  name,
  className,
  children,
}) => {
  return (
    <div
      className={className}
      style={name ? ({ viewTransitionName: name } as React.CSSProperties) : undefined}
    >
      {children}
    </div>
  );
};
