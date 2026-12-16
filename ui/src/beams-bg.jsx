import { useEffect, useState } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import Beams from './Beams.jsx';

const mountedRoots = new WeakMap();

function getReducedMotion() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return Boolean(window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

function getDocumentHidden() {
  return typeof document !== 'undefined' ? Boolean(document.hidden) : false;
}

function ObservatoryBeams() {
  const [reducedMotion, setReducedMotion] = useState(getReducedMotion);
  const [docHidden, setDocHidden] = useState(getDocumentHidden);

  useEffect(() => {
    const mediaQuery =
      typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null;

    const onMotionChange = (event) => {
      setReducedMotion(Boolean(event ? event.matches : mediaQuery?.matches));
    };
    const onVisibilityChange = () => {
      setDocHidden(Boolean(document.hidden));
    };

    if (mediaQuery) {
      if (typeof mediaQuery.addEventListener === 'function') {
        mediaQuery.addEventListener('change', onMotionChange);
      } else if (typeof mediaQuery.addListener === 'function') {
        mediaQuery.addListener(onMotionChange);
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange);

    return () => {
      if (mediaQuery) {
        if (typeof mediaQuery.removeEventListener === 'function') {
          mediaQuery.removeEventListener('change', onMotionChange);
        } else if (typeof mediaQuery.removeListener === 'function') {
          mediaQuery.removeListener(onMotionChange);
        }
      }
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, []);

  return (
    <Beams
      color="#739EC9"
      backgroundColor="#040609"
      rotation={0}
      beamWidth={130}
      speed={1.4}
      waveLength={240}
      depth={0.9}
      sharpness={0.55}
      twist={0.35}
      fillLight={0.42}
      brightness={1.65}
      glow={0.85}
      grain={0.25}
      fade={0.12}
      opacity={1}
      mouseInteraction={false}
      intro={false}
      quality={0.6}
      dpr={1.25}
      paused={reducedMotion || docHidden}
      style={{ width: '100%', height: '100%' }}
    />
  );
}

export function mountSchrodingerBeams(container) {
  if (!container || typeof container.querySelector !== 'function') {
    return null;
  }
  const existing = mountedRoots.get(container);
  if (existing) {
    return existing;
  }
  if (container.dataset.beamsMounted === '1') {
    return null;
  }

  let root = null;
  let cleaned = false;

  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    window.removeEventListener('pagehide', onPageHide);
    mountedRoots.delete(container);
    delete container.dataset.beamsMounted;
    if (root) {
      try {
        root.unmount();
      } catch (_) {}
      root = null;
    }
  };

  const onPageHide = () => {
    cleanup();
  };

  try {
    root = createRoot(container);
    flushSync(() => {
      root.render(<ObservatoryBeams />);
    });
    if (!container.querySelector('.beams-canvas')) {
      throw new Error('Beams did not render canvas');
    }
    container.dataset.beamsMounted = '1';
    mountedRoots.set(container, cleanup);
    window.addEventListener('pagehide', onPageHide, { once: true });
    return cleanup;
  } catch (_) {
    cleanup();
    return null;
  }
}
