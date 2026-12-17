import gsap from 'gsap';
import './MagicBento.css';
import './bento-theme.css';

const INTERACTIVE_SELECTOR = 'a, button, input, select, textarea, canvas, summary, label, [role="button"]';
const NO_TILT_SELECTOR = 'table, input, select, textarea, canvas, details, svg.chart, .scroll, #trace-steps, .scrubber-track-horiz, .proof-tree, .flow-nodes, #latency-chart, .checklist-grid, .tour-stepper, .timeline, .constellation-wrap, #archive';

const PARTICLE_SPEC = [
  { x: 18, y: 24, dx: 14, dy: -18, color: '#FFE8DB' },
  { x: 78, y: 22, dx: -12, dy: -16, color: '#739EC9' },
  { x: 48, y: 36, dx: 10, dy: -22, color: '#FFE8DB' },
  { x: 26, y: 74, dx: -14, dy: -14, color: '#739EC9' },
  { x: 68, y: 72, dx: 16, dy: -15, color: '#FFE8DB' },
  { x: 88, y: 52, dx: -10, dy: -20, color: '#739EC9' }
];

function normalizePath(pathname) {
  const raw = String(pathname || '/').trim() || '/';
  if (raw.length > 1 && raw.endsWith('/')) {
    return raw.slice(0, -1);
  }
  return raw;
}

function makeLayer(className) {
  const el = document.createElement('span');
  el.className = className;
  el.setAttribute('aria-hidden', 'true');
  return el;
}

function attachCardLayers(card) {
  if (!card || card.dataset.mbCard === '1') return;
  card.dataset.mbCard = '1';
  card.classList.add('mb-bento-card');
  if (!card.querySelector(':scope > .magic-bento__light')) {
    card.appendChild(makeLayer('magic-bento__light'));
  }
  if (!card.querySelector(':scope > .magic-bento__border')) {
    card.appendChild(makeLayer('magic-bento__border'));
  }
  if (!card.querySelector(':scope > .mb-bento-fx')) {
    card.appendChild(makeLayer('mb-bento-fx'));
  }
}

function collectCards(pathname, stage) {
  if (!stage) return [];
  if (pathname === '/' || pathname === '/index.html' || pathname === '/research') {
    stage.classList.add('mb-bento-home');
    return Array.from(
      stage.querySelectorAll('.grid-12 > .cyber-card, section.trace, #aiIntelligenceSection, .page-stage > .cyber-card')
    ).filter(node => node.tagName !== 'HEADER' && !node.closest('.kpis-grid'));
  }
  if (pathname === '/mission') {
    stage.classList.add('mb-bento-mission');
    return Array.from(
      stage.querySelectorAll('#sec-galaxy.galaxy-card, #sec-pipeline.pipeline-card, #breakdown-card, #transitions-card, #latency-card, #readiness-card, #tour-section')
    );
  }
  const grid = stage.querySelector('.grid-forensics');
  if (grid) {
    grid.classList.add('mb-bento-forensics');
  }
  const cards = Array.from(
    stage.querySelectorAll('.grid-forensics > .card, .grid-forensics > .context-inspector-panel, .grid-forensics > .scrubber-card, .card, .scrubber-card, .context-inspector-panel')
  );
  return cards.filter(node => {
    if (node.closest('header, .kpis, .kpis-grid, .kpi-row, .summary-strip, footer, #banner, .takeaway-banner')) {
      return false;
    }
    const parentCard = node.parentElement ? node.parentElement.closest('.card, .scrubber-card, .context-inspector-panel') : null;
    return !parentCard;
  });
}

function spawnParticles(card) {
  const fx = card.querySelector(':scope > .mb-bento-fx');
  if (!fx) return;
  clearParticles(card);
  const nodes = [];
  for (let i = 0; i < PARTICLE_SPEC.length; i += 1) {
    const spec = PARTICLE_SPEC[i];
    const dot = document.createElement('span');
    dot.className = 'mb-bento-particle';
    dot.style.left = `${spec.x}%`;
    dot.style.top = `${spec.y}%`;
    dot.style.background = spec.color;
    fx.appendChild(dot);
    nodes.push(dot);
    gsap.fromTo(
      dot,
      { opacity: 0, scale: 0.4, x: 0, y: 0 },
      {
        opacity: 0.55,
        scale: 1,
        x: spec.dx,
        y: spec.dy,
        duration: 1.4,
        delay: i * 0.08,
        repeat: -1,
        yoyo: true,
        ease: 'sine.inOut'
      }
    );
  }
  card._mbParticles = nodes;
}

function clearParticles(card) {
  if (!card || !Array.isArray(card._mbParticles)) return;
  for (const dot of card._mbParticles) {
    gsap.killTweensOf(dot);
    dot.remove();
  }
  card._mbParticles = null;
}

function spawnRipple(card, clientX, clientY) {
  const fx = card.querySelector(':scope > .mb-bento-fx');
  if (!fx) return;
  const rect = card.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  const maxDist = Math.max(
    Math.hypot(x, y),
    Math.hypot(rect.width - x, y),
    Math.hypot(x, rect.height - y),
    Math.hypot(rect.width - x, rect.height - y)
  );
  const scale = Math.max(4, (maxDist * 2) / 24);
  const ripple = document.createElement('span');
  ripple.className = 'mb-bento-ripple';
  ripple.style.left = `${x.toFixed(1)}px`;
  ripple.style.top = `${y.toFixed(1)}px`;
  fx.appendChild(ripple);
  gsap.fromTo(
    ripple,
    { scale: 0.2, opacity: 0.7 },
    {
      scale,
      opacity: 0,
      duration: 0.65,
      ease: 'power2.out',
      onComplete: () => ripple.remove()
    }
  );
}

let activeCleanup = null;

export function mountSchrodingerMagicBento({ pathname } = {}) {
  if (typeof activeCleanup === 'function') {
    activeCleanup();
    activeCleanup = null;
  }

  const route = normalizePath(pathname || (typeof window !== 'undefined' ? window.location.pathname : '/'));
  const stage = document.querySelector('.page-stage');
  if (!stage) return null;

  document.body.dataset.magicBento = '1';

  const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
  const coarsePointer = window.matchMedia?.('(hover: none), (pointer: coarse)').matches ?? false;
  const enableFx = !reduceMotion && !coarsePointer;

  let cards = [];
  let hoveredCard = null;

  const spotlight = enableFx ? document.createElement('div') : null;
  if (spotlight) {
    spotlight.className = 'mb-global-spotlight';
    spotlight.setAttribute('aria-hidden', 'true');
    document.body.appendChild(spotlight);
  }

  const moveX = spotlight ? gsap.quickTo(spotlight, 'x', { duration: 0.22, ease: 'power2.out' }) : null;
  const moveY = spotlight ? gsap.quickTo(spotlight, 'y', { duration: 0.22, ease: 'power2.out' }) : null;

  function syncCards() {
    cards = Array.from(new Set(collectCards(route, stage)));
    for (const card of cards) {
      attachCardLayers(card);
    }
  }

  syncCards();

  let contentObserver = null;
  const contentRoot = document.getElementById('content');
  if (contentRoot || (route !== '/' && route !== '/index.html' && route !== '/research' && route !== '/mission')) {
    const observeTarget = contentRoot || stage;
    contentObserver = new MutationObserver(() => {
      syncCards();
    });
    contentObserver.observe(observeTarget, { childList: true, subtree: true });
  }

  let rafPending = false;
  let lastClientX = -9999;
  let lastClientY = -9999;
  let pointerActive = false;

  function resetCardGlow(card) {
    card.style.setProperty('--mb-near', '0');
    card.style.setProperty('--mb-hot', '0');
    card.style.setProperty('--glow-intensity', '0');
  }

  function updateFrame() {
    rafPending = false;
    if (!enableFx || !pointerActive) return;

    const spotRadius = 300;
    let anyNear = false;

    for (const card of cards) {
      const rect = card.getBoundingClientRect();
      if (!rect.width || !rect.height) continue;

      const lx = lastClientX - rect.left;
      const ly = lastClientY - rect.top;
      const pctX = (lx / rect.width) * 100;
      const pctY = (ly / rect.height) * 100;

      const dx = Math.max(rect.left - lastClientX, 0, lastClientX - rect.right);
      const dy = Math.max(rect.top - lastClientY, 0, lastClientY - rect.bottom);
      const dist = Math.hypot(dx, dy);

      const near = dist <= spotRadius ? Math.max(0, 1 - dist / spotRadius) : 0;
      const inside = lx >= 0 && ly >= 0 && lx <= rect.width && ly <= rect.height;

      if (near > 0) anyNear = true;

      card.style.setProperty('--mb-x', `${lx.toFixed(1)}px`);
      card.style.setProperty('--mb-y', `${ly.toFixed(1)}px`);
      card.style.setProperty('--mb-near', near.toFixed(3));
      card.style.setProperty('--mb-hot', inside ? '1' : '0');
      card.style.setProperty('--glow-x', `${pctX.toFixed(1)}%`);
      card.style.setProperty('--glow-y', `${pctY.toFixed(1)}%`);
      card.style.setProperty('--glow-intensity', near.toFixed(3));

      if (inside && hoveredCard !== card) {
        if (hoveredCard) {
          clearParticles(hoveredCard);
          if (!hoveredCard.querySelector(NO_TILT_SELECTOR)) {
            gsap.to(hoveredCard, { rotateX: 0, rotateY: 0, duration: 0.3, ease: 'power2.out', overwrite: 'auto' });
          }
        }
        hoveredCard = card;
        spawnParticles(card);
      }

      if (inside && !card.querySelector(NO_TILT_SELECTOR)) {
        const u = (lx / rect.width) - 0.5;
        const v = (ly / rect.height) - 0.5;
        gsap.to(card, {
          rotateX: -v * 3.2,
          rotateY: u * 3.2,
          duration: 0.25,
          ease: 'power2.out',
          overwrite: 'auto'
        });
      }
    }

    if (hoveredCard) {
      const hr = hoveredCard.getBoundingClientRect();
      if (lastClientX < hr.left || lastClientX > hr.right || lastClientY < hr.top || lastClientY > hr.bottom) {
        clearParticles(hoveredCard);
        if (!hoveredCard.querySelector(NO_TILT_SELECTOR)) {
          gsap.to(hoveredCard, { rotateX: 0, rotateY: 0, duration: 0.3, ease: 'power2.out', overwrite: 'auto' });
        }
        hoveredCard = null;
      }
    }

    if (spotlight) {
      moveX(lastClientX);
      moveY(lastClientY);
      gsap.to(spotlight, { opacity: anyNear ? 1 : 0, duration: 0.2, overwrite: 'auto' });
    }
  }

  function onPointerMove(event) {
    if (!enableFx) return;
    lastClientX = event.clientX;
    lastClientY = event.clientY;
    pointerActive = true;
    if (!rafPending) {
      rafPending = true;
      requestAnimationFrame(updateFrame);
    }
  }

  function onPointerLeave() {
    pointerActive = false;
    if (hoveredCard) {
      clearParticles(hoveredCard);
      if (!hoveredCard.querySelector(NO_TILT_SELECTOR)) {
        gsap.to(hoveredCard, { rotateX: 0, rotateY: 0, duration: 0.3, ease: 'power2.out', overwrite: 'auto' });
      }
      hoveredCard = null;
    }
    for (const card of cards) {
      resetCardGlow(card);
    }
    if (spotlight) {
      gsap.to(spotlight, { opacity: 0, duration: 0.25, overwrite: 'auto' });
    }
  }

  function onClick(event) {
    if (!enableFx) return;
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.closest(INTERACTIVE_SELECTOR)) return;
    const card = target.closest('.mb-bento-card');
    if (!card || !stage.contains(card)) return;
    spawnRipple(card, event.clientX, event.clientY);
  }

  if (enableFx) {
    document.addEventListener('pointermove', onPointerMove, { passive: true });
    document.addEventListener('pointerleave', onPointerLeave, { passive: true });
    window.addEventListener('blur', onPointerLeave, { passive: true });
    stage.addEventListener('click', onClick);
  }

  function cleanup() {
    contentObserver?.disconnect();
    contentObserver = null;
    if (enableFx) {
      document.removeEventListener('pointermove', onPointerMove);
      document.removeEventListener('pointerleave', onPointerLeave);
      window.removeEventListener('blur', onPointerLeave);
      stage.removeEventListener('click', onClick);
    }
    for (const card of cards) {
      clearParticles(card);
      gsap.killTweensOf(card);
      resetCardGlow(card);
    }
    if (spotlight) {
      gsap.killTweensOf(spotlight);
      spotlight.remove();
    }
  }

  window.addEventListener('pagehide', cleanup, { once: true });
  activeCleanup = cleanup;
  return cleanup;
}

window.mountSchrodingerMagicBento = mountSchrodingerMagicBento;
