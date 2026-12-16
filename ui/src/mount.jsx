import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import PillNav from './PillNav.jsx';
import './pillnav-theme.css';
import { mountSchrodingerMagicBento } from './bento.jsx';
import { mountSchrodingerBeams } from './beams-bg.jsx';
import { mountSchrodingerGradualBlur } from './gradual-blur.jsx';

const SEARCH_HREF = '#search';

function SearchIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="18"
      height="18"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="11" cy="11" r="7" />
      <line x1="16.5" y1="16.5" x2="21" y2="21" />
    </svg>
  );
}

function makeNavLinkComponent({ onSearchClick, onNavigate }) {
  return function SchrodingerNavLink({
    href,
    className = '',
    onClick,
    onPointerEnter,
    children,
    ...rest
  }) {
    if (href === SEARCH_HREF || className.includes('pill-nav__logo-link')) {
      return (
        <button
          type="button"
          className={className}
          aria-label="Jump to page (/)"
          aria-haspopup="dialog"
          title="Jump to page (/)"
          onPointerEnter={onPointerEnter}
          onClick={event => {
            event.preventDefault();
            onSearchClick?.();
          }}
        >
          {children}
        </button>
      );
    }

    return (
      <a
        href={href}
        className={className}
        {...rest}
        onClick={event => {
          onClick?.(event);
          if (
            event.defaultPrevented ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey ||
            event.button !== 0
          ) {
            return;
          }
          if (href && onNavigate) {
            event.preventDefault();
            onNavigate(href);
          }
        }}
      >
        {children}
      </a>
    );
  };
}

function mountSchrodingerPillNav({
  nav,
  items = [],
  activeHref,
  onSearchClick,
  onNavigate
} = {}) {
  if (!nav || !Array.isArray(items) || items.length === 0) return null;

  const originalNodes = Array.from(nav.childNodes);
  const host = document.createElement('div');
  host.className = 'pillnav-host';

  const LinkComponent = makeNavLinkComponent({ onSearchClick, onNavigate });
  const root = createRoot(host);

  try {
    nav.replaceChildren(host);
    flushSync(() => {
      root.render(
        <PillNav
          logo={<SearchIcon />}
          logoAlt="Jump to page (/)"
          logoHref={SEARCH_HREF}
          items={items}
          activeHref={activeHref}
          linkComponent={LinkComponent}
          theme="dark"
          layout="split"
          size="md"
          surface="glass"
          itemStyle="pill"
          hoverEffect="fill"
          indicator="dot"
          barColor="rgba(8, 10, 14, 0.74)"
          textColor="#D5DCE6"
          highlightColor="#FFFFFF"
          highlightTextColor="#040609"
          collapse="never"
          intro={false}
          ariaLabel="Dashboard"
          className="schrodinger-pillnav"
          style={{
            '--pn-surface': 'rgba(8, 10, 14, 0.74)',
            '--pn-solid': '#080a0e',
            '--pn-blur': 'blur(20px) saturate(140%)',
            '--pn-edge': 'rgba(255, 255, 255, 0.11)',
            '--pn-rim': 'transparent',
            '--pn-shadow': '0 10px 28px rgba(0, 0, 0, 0.5)',
            '--pn-text': '#D5DCE6',
            '--pn-strong': '#FFFFFF',
            '--pn-pill': '#FFFFFF',
            '--pn-pill-ink': '#040609',
            '--pn-pill-shadow': 'none',
            '--pn-dot': '#FFE8DB',
            '--pn-tile': 'rgba(255, 255, 255, 0.05)',
            '--pn-tile-rim': 'inset 0 0 0 1px rgba(255, 255, 255, 0.08)'
          }}
        />
      );
    });
    if (!host.querySelector('.pill-nav')) {
      throw new Error('PillNav did not produce rendered DOM');
    }
    nav.classList.add('enhanced');
  } catch (_) {
    try {
      root.unmount();
    } catch (_) {}
    nav.replaceChildren(...originalNodes);
    nav.classList.remove('enhanced');
    return null;
  }

  return () => root.unmount();
}

window.mountSchrodingerPillNav = mountSchrodingerPillNav;
window.mountSchrodingerMagicBento = mountSchrodingerMagicBento;
window.mountSchrodingerBeams = mountSchrodingerBeams;
window.mountSchrodingerGradualBlur = mountSchrodingerGradualBlur;
if (typeof window.__schrodingerPendingNav === 'function') {
  const flushPending = window.__schrodingerPendingNav;
  window.__schrodingerPendingNav = null;
  flushPending();
}
if (typeof window.__schrodingerPendingBento === 'function') {
  const flushBento = window.__schrodingerPendingBento;
  window.__schrodingerPendingBento = null;
  flushBento();
}
if (typeof window.__schrodingerPendingBeams === 'function') {
  const flushBeams = window.__schrodingerPendingBeams;
  window.__schrodingerPendingBeams = null;
  flushBeams();
}
if (typeof window.__schrodingerPendingGradualBlur === 'function') {
  const flushBlur = window.__schrodingerPendingGradualBlur;
  window.__schrodingerPendingGradualBlur = null;
  flushBlur();
}
