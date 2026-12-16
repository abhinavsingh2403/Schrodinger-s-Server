import { useEffect, useState } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import GradualBlur from './GradualBlur.jsx';

const ROOT_ID = 'gradual-blur-root';
let activeCleanup = null;

function normalizePath(pathname) {
  const raw = String(pathname || '/').trim() || '/';
  if (raw.length > 1 && raw.endsWith('/')) {
    return raw.slice(0, -1);
  }
  return raw;
}

function isPresentationMode() {
  return typeof document !== 'undefined' && document.body
    ? document.body.classList.contains('presentation-mode')
    : false;
}

const SCROLL_THRESHOLD = 8;
const BLUR_TRANSITION = 'opacity 220ms ease';

function computeScrollEdges() {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return { showTop: false, showBottom: false };
  }
  const doc = document.documentElement;
  const scrollY = window.scrollY || window.pageYOffset || doc.scrollTop || 0;
  const viewH = window.innerHeight || doc.clientHeight || 0;
  const scrollH = doc.scrollHeight || 0;
  if (scrollH <= viewH + SCROLL_THRESHOLD) {
    return { showTop: false, showBottom: false };
  }
  return {
    showTop: scrollY > SCROLL_THRESHOLD,
    showBottom: scrollY + viewH < scrollH - SCROLL_THRESHOLD
  };
}

function MissionGradualBlur() {
  const [hidden, setHidden] = useState(isPresentationMode);
  const [edges, setEdges] = useState({ showTop: false, showBottom: false });

  useEffect(() => {
    if (typeof document === 'undefined' || !document.body) return undefined;
    const sync = () => {
      setHidden(document.body.classList.contains('presentation-mode'));
    };
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return undefined;

    let rafId = 0;

    const measure = () => {
      rafId = 0;
      const next = computeScrollEdges();
      setEdges((prev) =>
        prev.showTop === next.showTop && prev.showBottom === next.showBottom ? prev : next
      );
    };

    const scheduleMeasure = () => {
      if (!rafId) {
        rafId = window.requestAnimationFrame(measure);
      }
    };

    measure();
    window.addEventListener('scroll', scheduleMeasure, { passive: true });
    window.addEventListener('resize', scheduleMeasure, { passive: true });
    const resizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scheduleMeasure) : null;
    if (resizeObserver && document.documentElement) {
      resizeObserver.observe(document.documentElement);
    }

    return () => {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
      }
      window.removeEventListener('scroll', scheduleMeasure);
      window.removeEventListener('resize', scheduleMeasure);
      resizeObserver?.disconnect();
    };
  }, []);

  if (hidden) {
    return null;
  }

  return (
    <>
      <div
        data-blur-edge="top"
        style={{
          position: 'fixed',
          top: 0,
          left: 0,
          right: 0,
          height: '5.5rem',
          zIndex: 40,
          pointerEvents: 'none',
          opacity: edges.showTop ? 1 : 0,
          transition: BLUR_TRANSITION
        }}
      >
        <GradualBlur
          target="page"
          position="top"
          height="5.5rem"
          strength={2}
          layers={5}
          curve="bezier"
          exponential={true}
          opacity={1}
          zIndex={40}
          style={{ pointerEvents: 'none' }}
        />
      </div>
      <div
        data-blur-edge="bottom"
        style={{
          position: 'fixed',
          bottom: 0,
          left: 0,
          right: 0,
          height: '5.5rem',
          zIndex: 40,
          pointerEvents: 'none',
          opacity: edges.showBottom ? 1 : 0,
          transition: BLUR_TRANSITION
        }}
      >
        <GradualBlur
          target="page"
          position="bottom"
          height="5.5rem"
          strength={2}
          layers={5}
          curve="bezier"
          exponential={true}
          opacity={1}
          zIndex={40}
          style={{ pointerEvents: 'none' }}
        />
      </div>
    </>
  );
}

export function mountSchrodingerGradualBlur({ pathname } = {}) {
  const route = normalizePath(
    pathname || (typeof window !== 'undefined' ? window.location.pathname : '/')
  );

  if (route !== '/mission') {
    if (typeof activeCleanup === 'function') {
      activeCleanup();
      activeCleanup = null;
    }
    return null;
  }

  const existingHost = typeof document !== 'undefined' ? document.getElementById(ROOT_ID) : null;
  if (activeCleanup && existingHost && existingHost.dataset.gradualBlurMounted === '1') {
    return activeCleanup;
  }

  if (typeof activeCleanup === 'function') {
    activeCleanup();
    activeCleanup = null;
  }

  if (typeof document === 'undefined' || !document.body) {
    return null;
  }

  let host = document.getElementById(ROOT_ID);
  if (!host) {
    host = document.createElement('div');
    host.id = ROOT_ID;
    host.setAttribute('aria-hidden', 'true');
    host.style.pointerEvents = 'none';
    document.body.appendChild(host);
  }

  let root = null;
  let cleaned = false;

  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    window.removeEventListener('pagehide', onPageHide);
    if (activeCleanup === cleanup) {
      activeCleanup = null;
    }
    if (host) {
      delete host.dataset.gradualBlurMounted;
    }
    if (root) {
      try {
        root.unmount();
      } catch (_) {}
      root = null;
    }
    if (host && host.parentNode) {
      host.remove();
    }
  };

  const onPageHide = () => {
    cleanup();
  };

  try {
    root = createRoot(host);
    flushSync(() => {
      root.render(<MissionGradualBlur />);
    });
    host.dataset.gradualBlurMounted = '1';
    activeCleanup = cleanup;
    window.addEventListener('pagehide', onPageHide, { once: true });
    return cleanup;
  } catch (_) {
    cleanup();
    return null;
  }
}
