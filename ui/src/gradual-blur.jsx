import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import GradualBlur from './GradualBlur.jsx';

const ROOT_ID = 'gradual-blur-root';
const RAMP_PX = 160;
let activeCleanup = null;

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const smoothstep = (t) => t * t * (3 - 2 * t);
const fmtOpacity = (n) => (n <= 0 ? '0' : n >= 1 ? '1' : n.toFixed(4));

function isPresentationMode() {
  return typeof document !== 'undefined' && document.body
    ? document.body.classList.contains('presentation-mode')
    : false;
}

function applyEdgeBlurState(el, opacityNum) {
  if (!el) return;
  const opStr = fmtOpacity(opacityNum);
  const visible = opacityNum > 0.001;
  el.dataset.blurOpacity = opStr;
  el.style.setProperty('--gradual-blur-reveal', opStr);
  el.style.visibility = visible ? 'visible' : 'hidden';
  // Apply opacity on leaf backdrop-filter step layers (not parent container) so Blink never isolates a Backdrop Root.
  for (let i = 0; i < el.children.length; i += 1) {
    el.children[i].style.opacity = opStr;
  }
}

function ObservatoryGradualBlur() {
  const [hidden, setHidden] = useState(isPresentationMode);
  const hostRef = useRef(null);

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
    if (hidden || typeof window === 'undefined' || typeof document === 'undefined') {
      return undefined;
    }

    let rafId = 0;
    let settleTimerId = 0;

    const measure = () => {
      rafId = 0;
      const doc = document.documentElement;
      const scrollY = window.scrollY || window.pageYOffset || doc.scrollTop || 0;
      const viewH = window.innerHeight || doc.clientHeight || 0;
      const scrollH = Math.max(doc.scrollHeight || 0, document.body ? document.body.scrollHeight || 0 : 0);
      const maxScroll = Math.max(0, scrollH - viewH);

      let topOpacity = 0;
      let bottomOpacity = 0;
      if (maxScroll > 4) {
        topOpacity = smoothstep(clamp01(scrollY / RAMP_PX));
        const distFromBottom = Math.max(0, maxScroll - scrollY);
        bottomOpacity = smoothstep(clamp01(distFromBottom / RAMP_PX));
      }

      const scope = hostRef.current || document.getElementById(ROOT_ID);
      if (scope) {
        applyEdgeBlurState(scope.querySelector('.observatory-blur--top'), topOpacity);
        applyEdgeBlurState(scope.querySelector('.observatory-blur--bottom'), bottomOpacity);
      }
    };

    const scheduleMeasure = () => {
      if (!rafId) {
        rafId = window.requestAnimationFrame(measure);
      }
    };

    measure();
    settleTimerId = window.setTimeout(measure, 120);

    window.addEventListener('scroll', scheduleMeasure, { passive: true });
    window.addEventListener('resize', scheduleMeasure, { passive: true });
    window.addEventListener('load', scheduleMeasure, { passive: true });

    const resizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scheduleMeasure) : null;
    if (resizeObserver) {
      if (document.documentElement) resizeObserver.observe(document.documentElement);
      if (document.body) resizeObserver.observe(document.body);
    }

    const contentEl = document.getElementById('content') || document.querySelector('.page-stage');
    const contentObserver =
      contentEl && typeof MutationObserver !== 'undefined'
        ? new MutationObserver(scheduleMeasure)
        : null;
    if (contentObserver && contentEl) {
      contentObserver.observe(contentEl, { childList: true, subtree: true });
    }

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      if (settleTimerId) window.clearTimeout(settleTimerId);
      window.removeEventListener('scroll', scheduleMeasure);
      window.removeEventListener('resize', scheduleMeasure);
      window.removeEventListener('load', scheduleMeasure);
      resizeObserver?.disconnect();
      contentObserver?.disconnect();
    };
  }, [hidden]);

  if (hidden) {
    return null;
  }

  return (
    <div ref={hostRef} style={{ pointerEvents: 'none' }}>
      <GradualBlur
        target="page"
        position="top"
        height="5.5rem"
        strength={2.2}
        layers={5}
        curve="bezier"
        exponential={true}
        opacity={1}
        zIndex={40}
        className="observatory-blur observatory-blur--top"
        style={{ pointerEvents: 'none' }}
      />
      <GradualBlur
        target="page"
        position="bottom"
        height="5.5rem"
        strength={2.2}
        layers={5}
        curve="bezier"
        exponential={true}
        opacity={1}
        zIndex={40}
        className="observatory-blur observatory-blur--bottom"
        style={{ pointerEvents: 'none' }}
      />
    </div>
  );
}

export function mountSchrodingerGradualBlur() {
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
      root.render(<ObservatoryGradualBlur />);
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
