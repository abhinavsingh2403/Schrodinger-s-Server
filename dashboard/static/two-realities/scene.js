import {
  ACESFilmicToneMapping,
  PCFSoftShadowMap,
  PerspectiveCamera,
  Raycaster,
  Scene,
  Vector2,
  Vector3,
  WebGLRenderer,
} from './assets/three.esm.min.js';
import { OrbitControls } from './assets/three.esm.min.js';
import { createDualServerSystem, FILESYSTEM_NODES } from './server-model.js';
import { createSceneEffects } from './effects.js';
import { createComparisonController } from './comparison.js';
import { createReplayController } from './replay.js';

const SVG_NS = 'http\x3a//www.w3.org/2000/svg';

function makeSvgIcon(pathD, viewBox = '0 0 24 24') {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', viewBox);
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2.1');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  for (const d of Array.isArray(pathD) ? pathD : [pathD]) {
    const p = document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  }
  return svg;
}

function buildFallbackSvg() {
  const wrap = document.createElement('div');
  wrap.className = 'tr-fallback';
  const note = document.createElement('p');
  note.className = 'muted mono';
  note.textContent = 'WebGL unavailable — displaying synchronized architectural vector comparison.';
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 640 360');
  svg.setAttribute('class', 'tr-fallback-svg');
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', 'Conceptual T1 Lite wireframe vs T2 Hardened server comparison');

  const rect = document.createElementNS(SVG_NS, 'rect');
  rect.setAttribute('x', '220');
  rect.setAttribute('y', '44');
  rect.setAttribute('width', '200');
  rect.setAttribute('height', '252');
  rect.setAttribute('rx', '12');
  rect.setAttribute('fill', 'rgba(12, 24, 38, 0.72)');
  rect.setAttribute('stroke', '#68C4FF');
  rect.setAttribute('stroke-width', '2');
  svg.appendChild(rect);

  for (let i = 0; i < 6; i++) {
    const bay = document.createElementNS(SVG_NS, 'rect');
    bay.setAttribute('x', '240');
    bay.setAttribute('y', String(68 + i * 36));
    bay.setAttribute('width', '160');
    bay.setAttribute('height', '24');
    bay.setAttribute('rx', '4');
    bay.setAttribute('fill', 'rgba(20, 44, 62, 0.8)');
    bay.setAttribute('stroke', '#3CE8DC');
    bay.setAttribute('stroke-width', '1.2');
    svg.appendChild(bay);
  }
  wrap.append(svg, note);
  return wrap;
}

/**
 * Mounts the interactive Two Realities 3D visualization into a host container.
 * @param {HTMLElement} hostEl
 * @param {{ decisions?: Array, sourceLabel?: string }} options
 */
export function mountTwoRealities(hostEl, options = {}) {
  const decisions = Array.isArray(options.decisions) ? options.decisions : [];
  const sourceLabel = options.sourceLabel || 'LAB_DEMO_NOT_ML';
  const reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  const lowHardware = (navigator.hardwareConcurrency || 8) <= 4;

  const root = document.createElement('div');
  root.className = 'tr-root';

  const subtitle = document.createElement('p');
  subtitle.className = 'tr-subtitle';
  subtitle.textContent = 'One SSH session. Two views of the same server.';

  // Interactive Stage
  const stageEl = document.createElement('div');
  stageEl.className = 'tr-stage';
  stageEl.style.setProperty('--tr-split', '0.5');

  const canvas = document.createElement('canvas');
  canvas.className = 'tr-canvas';
  canvas.setAttribute(
    'aria-label',
    'Interactive 3D comparison of T1 Lite memory-backed HoneyFS and T2 Hardened expanded command emulation on the same server tower'
  );

  // Left & Right Overlay Typography
  const leftLabel = document.createElement('div');
  leftLabel.className = 'tr-side-label tr-side-label--left';
  const leftTitle = document.createElement('h3');
  leftTitle.className = 'tr-side-title';
  leftTitle.textContent = 'T1 Lite';
  const leftDesc = document.createElement('p');
  leftDesc.className = 'tr-side-desc';
  leftDesc.textContent = 'Memory-backed HoneyFS';
  const leftChip = document.createElement('span');
  leftChip.className = 'tr-side-chip';
  leftChip.textContent = 'HOLOGRAPHIC · MINIMAL FS';
  leftLabel.append(leftTitle, leftDesc, leftChip);

  const rightLabel = document.createElement('div');
  rightLabel.className = 'tr-side-label tr-side-label--right';
  const rightTitle = document.createElement('h3');
  rightTitle.className = 'tr-side-title';
  rightTitle.textContent = 'T2 Hardened';
  const rightDesc = document.createElement('p');
  rightDesc.className = 'tr-side-desc';
  rightDesc.textContent = 'Expanded command emulation';
  const rightChip = document.createElement('span');
  rightChip.className = 'tr-side-chip';
  rightChip.textContent = 'HARDENED · EXTENDED FS';
  rightLabel.append(rightTitle, rightDesc, rightChip);

  // Vertical Luminous Comparison Divider + Handle
  const dividerEl = document.createElement('div');
  dividerEl.className = 'tr-divider';
  const beamEl = document.createElement('div');
  beamEl.className = 'tr-divider-beam';
  const handleEl = document.createElement('button');
  handleEl.type = 'button';
  handleEl.className = 'tr-handle';
  handleEl.setAttribute('role', 'slider');
  handleEl.setAttribute('aria-label', 'Compare T1 Lite and T2 Hardened views');
  handleEl.setAttribute('aria-valuemin', '2');
  handleEl.setAttribute('aria-valuemax', '98');
  handleEl.setAttribute('aria-valuenow', '50');
  handleEl.title = 'Drag to compare · Double-click to reset 50/50 · Arrow keys supported';
  handleEl.appendChild(makeSvgIcon(['M9 7l-5 5 5 5', 'M15 7l5 5-5 5']));
  dividerEl.append(beamEl, handleEl);

  // Bottom Affordance Pill
  const dragPillEl = document.createElement('div');
  dragPillEl.className = 'tr-drag-pill';
  dragPillEl.setAttribute('aria-hidden', 'true');
  dragPillEl.textContent = '↔ Drag to compare';

  // Camera & View Helper HUD (Reset Orbit)
  const hudEl = document.createElement('div');
  hudEl.className = 'tr-stage-hud';
  const resetCamBtn = document.createElement('button');
  resetCamBtn.type = 'button';
  resetCamBtn.className = 'tr-hud-btn';
  resetCamBtn.textContent = 'Reset camera';
  resetCamBtn.setAttribute('aria-label', 'Reset 3D camera perspective');
  hudEl.appendChild(resetCamBtn);

  // Hovered/Selected 3D Node Tooltip
  const tooltipEl = document.createElement('div');
  tooltipEl.className = 'tr-node-tooltip';
  tooltipEl.hidden = true;
  tooltipEl.setAttribute('role', 'status');
  const tipHead = document.createElement('div');
  tipHead.className = 'tr-node-tooltip-head';
  const tipPath = document.createElement('span');
  tipPath.className = 'tr-node-tooltip-path';
  const tipTier = document.createElement('span');
  tipTier.className = 'tr-node-tooltip-tier';
  tipHead.append(tipPath, tipTier);
  const tipDesc = document.createElement('p');
  tipDesc.className = 'tr-node-tooltip-desc';
  const tipNote = document.createElement('p');
  tipNote.className = 'tr-node-tooltip-note';
  tipNote.textContent = 'Conceptual emulation model · Shared single sensor process';
  tooltipEl.append(tipHead, tipDesc, tipNote);

  stageEl.append(canvas, leftLabel, rightLabel, dividerEl, dragPillEl, hudEl, tooltipEl);

  // Bottom Replay & Stage Timeline Strip
  const controlsEl = document.createElement('div');
  controlsEl.className = 'tr-controls';

  const demoMeta = document.createElement('div');
  demoMeta.className = 'tr-demo-meta';
  const demoLabel = document.createElement('span');
  demoLabel.className = 'tr-demo-label';
  demoLabel.textContent = 'Recorded lab demo';
  const demoStatus = document.createElement('span');
  demoStatus.className = 'tr-demo-status';
  demoMeta.append(demoLabel, demoStatus);

  const timelineEl = document.createElement('div');
  timelineEl.className = 'tr-timeline';
  timelineEl.setAttribute('role', 'group');
  timelineEl.setAttribute('aria-label', 'Recorded decision stages');

  const replayActions = document.createElement('div');
  replayActions.className = 'tr-replay-actions';
  const replayBtn = document.createElement('button');
  replayBtn.type = 'button';
  replayBtn.className = 'tr-replay-btn';
  replayBtn.setAttribute('aria-pressed', 'false');
  const resetBtn = document.createElement('button');
  resetBtn.type = 'button';
  resetBtn.className = 'tr-reset-btn';
  resetBtn.textContent = 'Reset';
  resetBtn.setAttribute('aria-label', 'Reset replay and divider to 50/50');
  replayActions.append(replayBtn, resetBtn);

  controlsEl.append(demoMeta, timelineEl, replayActions);

  const bannerEl = document.createElement('div');
  bannerEl.className = 'tr-replay-banner';
  bannerEl.hidden = true;
  bannerEl.setAttribute('aria-live', 'polite');

  root.append(subtitle, stageEl, controlsEl, bannerEl);
  hostEl.appendChild(root);

  // =========================================================================
  // Comparison & Replay Controllers (work identically with WebGL or fallback)
  // =========================================================================
  let activeTier = 'T1';
  let dualSystem = null;
  let needsRender = true;

  const comparison = createComparisonController({
    stageEl,
    handleEl,
    dragPillEl,
    leftLabelEl: leftLabel,
    rightLabelEl: rightLabel,
    initialSplit: 0.5,
    reducedMotion: reducedQuery.matches,
    onUserInteract() {
      needsRender = true;
    },
  });

  const replay = createReplayController({
    decisions,
    provenanceLabel: 'Recorded lab demo',
    sourceLabel,
    stageButtonsContainer: timelineEl,
    replayButtonEl: replayBtn,
    resetButtonEl: resetBtn,
    statusEl: demoStatus,
    bannerEl,
    stageEl,
    onStep({ switched, tier, recommendedSplit }) {
      activeTier = tier;
      if (switched && dualSystem) dualSystem.triggerTransitionPulse();
      comparison.animateTo(recommendedSplit);
      needsRender = true;
    },
    onReset() {
      activeTier = 'T1';
      comparison.animateTo(0.5);
      needsRender = true;
    },
  });

  // =========================================================================
  // Three.js WebGL Dual-Reality Scissor Renderer
  // =========================================================================
  let renderer = null;
  try {
    const context =
      canvas.getContext('webgl2', {
        alpha: true,
        antialias: !lowHardware,
        powerPreference: 'high-performance',
      }) ||
      canvas.getContext('webgl', {
        alpha: true,
        antialias: !lowHardware,
      });
    if (!context) throw new Error('WebGL context unavailable');
    renderer = new WebGLRenderer({
      canvas,
      context,
      alpha: true,
      antialias: !lowHardware,
      powerPreference: 'high-performance',
    });
  } catch (_) {
    canvas.remove();
    stageEl.prepend(buildFallbackSvg());
    resetCamBtn.hidden = true;
    return {
      comparison,
      replay,
      dispose() {
        replay.dispose();
      },
    };
  }

  renderer.toneMapping = ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.08;
  renderer.setClearColor(0x000000, 0);
  renderer.shadowMap.enabled = !lowHardware;
  renderer.shadowMap.type = PCFSoftShadowMap;
  renderer.shadowMap.autoUpdate = false;
  renderer.autoClear = false;

  const sceneT1 = new Scene();
  const sceneT2 = new Scene();

  const camera = new PerspectiveCamera(34, 16 / 9, 0.2, 45);
  const DEFAULT_TARGET = new Vector3(0, 1.56, 0);
  const DEFAULT_CAM_DIR = new Vector3(-5.05, 2.55, 6.05).normalize();

  function applyResponsiveCameraDistance(width, height, resetPosition = false) {
    const aspect = Math.max(0.55, width / Math.max(1, height));
    const idealDist = aspect < 0.85 ? 12.6 : aspect < 1.15 ? 9.8 : 8.55;
    if (resetPosition) {
      camera.position.copy(DEFAULT_TARGET).addScaledVector(DEFAULT_CAM_DIR, idealDist);
    }
    camera.aspect = width / Math.max(1, height);
    camera.updateProjectionMatrix();
  }

  const initialRect = stageEl.getBoundingClientRect();
  applyResponsiveCameraDistance(initialRect.width || 960, initialRect.height || 600, true);

  const controls = new OrbitControls(camera, canvas);
  controls.target.copy(DEFAULT_TARGET);
  controls.enableDamping = true;
  controls.dampingFactor = 0.045;
  controls.enablePan = false;
  controls.enableZoom = false; // Enabled only when expanded to keep normal page scroll smooth
  controls.rotateSpeed = 0.42;
  controls.minDistance = 6.2;
  controls.maxDistance = 14.5;
  controls.minPolarAngle = 0.58;
  controls.maxPolarAngle = 1.24;
  controls.minAzimuthAngle = -1.16;
  controls.maxAzimuthAngle = -0.18;
  controls.update();

  let userOrbited = false;
  controls.addEventListener('start', () => {
    userOrbited = true;
  });

  dualSystem = createDualServerSystem({ lowQuality: lowHardware });
  sceneT1.add(dualSystem.t1Root);
  sceneT2.add(dualSystem.t2Root);

  const sceneEffects = createSceneEffects(renderer, sceneT1, sceneT2, {
    lowQuality: lowHardware,
  });

  // Reset camera button
  resetCamBtn.addEventListener('click', () => {
    userOrbited = false;
    const r = stageEl.getBoundingClientRect();
    controls.target.copy(DEFAULT_TARGET);
    applyResponsiveCameraDistance(r.width || 960, r.height || 600, true);
    controls.update();
    needsRender = true;
  });

  // Pointer parallax & scoped filesystem node raycasting
  const raycaster = new Raycaster();
  const pointerNdc = new Vector2();
  const parallaxTarget = new Vector2(0, 0);
  const parallaxCurrent = new Vector2(0, 0);
  const projVec = new Vector3();

  let hoveredNodeId = null;
  let selectedNodeId = null;
  let pointerDownXY = null;
  let pointerHovering = false;
  let contextLost = false;
  const nodeMetaById = new Map(FILESYSTEM_NODES.map((n) => [n.id, n]));

  function showTooltipForNode(nodeId) {
    const meta = nodeMetaById.get(nodeId);
    const vis = dualSystem.nodeVisuals.find(
      (v) => v.meta.id === nodeId && (v.isT2 || meta?.side === 'shared')
    );
    if (!meta || !vis) {
      tooltipEl.hidden = true;
      return;
    }
    vis.holder.getWorldPosition(projVec);
    projVec.project(camera);
    const w = stageEl.clientWidth || 1;
    const h = stageEl.clientHeight || 1;
    const sx = (projVec.x * 0.5 + 0.5) * w;
    const sy = (-projVec.y * 0.5 + 0.5) * h;
    const clampedX = Math.max(155, Math.min(w - 155, sx));
    const clampedY = Math.max(115, Math.min(h - 32, sy - 16));

    tipPath.textContent = meta.path;
    tipTier.textContent = meta.tier;
    tipDesc.textContent = meta.desc;
    tooltipEl.style.left = `${clampedX.toFixed(1)}px`;
    tooltipEl.style.top = `${clampedY.toFixed(1)}px`;
    tooltipEl.hidden = false;
  }

  function pickNodeAtClientXY(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const xRatio = (clientX - rect.left) / rect.width;
    const yRatio = (clientY - rect.top) / rect.height;
    pointerNdc.set(xRatio * 2 - 1, -(yRatio * 2 - 1));
    raycaster.setFromCamera(pointerNdc, camera);

    const onT1Side = xRatio < comparison.split;
    const candidates = onT1Side ? dualSystem.interactiveMeshesT1 : dualSystem.interactiveMeshesT2;
    const hits = raycaster.intersectObjects(candidates, false);
    if (hits.length > 0 && hits[0].object?.userData?.nodeId) {
      return hits[0].object.userData.nodeId;
    }
    return null;
  }

  let canvasRect = null;
  let pickRaf = 0;
  let pendingPick = null;
  const invalidateCanvasRect = () => { canvasRect = null; };
  window.addEventListener('scroll', invalidateCanvasRect, { passive: true });
  function flushPick() {
    pickRaf = 0;
    const ev = pendingPick;
    pendingPick = null;
    if (!ev || comparison.isDragging) return;
    const hitId = pickNodeAtClientXY(ev.clientX, ev.clientY);
    hoveredNodeId = hitId;
    canvas.classList.toggle('is-hovering-node', Boolean(hitId));
    const activeId = hitId || selectedNodeId;
    if (activeId) showTooltipForNode(activeId);
    else tooltipEl.hidden = true;
  }

  canvas.addEventListener('pointerdown', (e) => {
    pointerDownXY = { x: e.clientX, y: e.clientY };
  });

  canvas.addEventListener('pointermove', (e) => {
    pointerHovering = true;
    if (!canvasRect) canvasRect = canvas.getBoundingClientRect();
    if (canvasRect.width > 0 && canvasRect.height > 0) {
      const nx = ((e.clientX - canvasRect.left) / canvasRect.width) * 2 - 1;
      const ny = ((e.clientY - canvasRect.top) / canvasRect.height) * 2 - 1;
      parallaxTarget.set(nx * 0.14, -ny * 0.08);
    }
    if (e.buttons === 0 && !comparison.isDragging) {
      pendingPick = e;
      if (!pickRaf) pickRaf = requestAnimationFrame(flushPick);
    }
  }, { passive: true });

  canvas.addEventListener('pointerleave', () => {
    pointerHovering = false;
    canvasRect = null;
    if (pickRaf) { cancelAnimationFrame(pickRaf); pickRaf = 0; }
    pendingPick = null;
    parallaxTarget.set(0, 0);
    hoveredNodeId = null;
    canvas.classList.remove('is-hovering-node');
    if (!selectedNodeId) tooltipEl.hidden = true;
  });

  canvas.addEventListener('pointerup', (e) => {
    if (!pointerDownXY) return;
    const dist = Math.hypot(e.clientX - pointerDownXY.x, e.clientY - pointerDownXY.y);
    pointerDownXY = null;
    if (dist > 4 || comparison.isDragging) return;

    const hitId = pickNodeAtClientXY(e.clientX, e.clientY);
    if (hitId) {
      selectedNodeId = selectedNodeId === hitId ? null : hitId;
      if (selectedNodeId) showTooltipForNode(selectedNodeId);
      else tooltipEl.hidden = true;
    } else if (selectedNodeId) {
      selectedNodeId = null;
      tooltipEl.hidden = true;
    } else {
      comparison.setFromStageClick(e.clientX);
    }
    needsRender = true;
  });

  canvas.addEventListener('webglcontextlost', (e) => {
    e.preventDefault();
    contextLost = true;
  });
  canvas.addEventListener('webglcontextrestored', () => {
    contextLost = false;
    needsRender = true;
  });

  // Resize & Fullscreen Support (zero scene recreation)
  function syncRendererSize() {
    const w = Math.max(1, stageEl.clientWidth);
    const h = Math.max(1, stageEl.clientHeight);
    // Limit total shaded pixels for smooth dual-pass rendering over the page background.
    const maxDpr = Math.min(lowHardware ? 1 : 1.15, Math.sqrt(600000 / (w * h)));
    const dpr = Math.min(window.devicePixelRatio || 1, maxDpr);
    renderer.setPixelRatio(dpr);
    renderer.setSize(w, h, false);
    applyResponsiveCameraDistance(w, h, !userOrbited);
    if (!userOrbited) controls.update();
    needsRender = true;
  }

  let resizeObserver = null;
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => syncRendererSize());
    resizeObserver.observe(stageEl);
  }
  window.addEventListener('resize', syncRendererSize, { passive: true });

  const onFullscreenChange = () => {
    const card = hostEl.closest('.tr-card');
    const expanded = Boolean(
      (document.fullscreenElement && document.fullscreenElement.contains(stageEl)) ||
      (card && card.classList.contains('is-expanded'))
    );
    controls.enableZoom = expanded;
    syncRendererSize();
  };
  document.addEventListener('fullscreenchange', onFullscreenChange);
  const trCardEl = hostEl.closest('.tr-card');
  if (trCardEl) trCardEl.addEventListener('tr-expand-change', onFullscreenChange);

  // Offscreen & Tab Visibility Throttling
  let inViewport = true;
  let intersectionObserver = null;
  if (typeof IntersectionObserver !== 'undefined') {
    intersectionObserver = new IntersectionObserver(
      (entries) => {
        inViewport = entries.some((entry) => entry.isIntersecting);
        if (inViewport) needsRender = true;
      },
      { threshold: 0.04 }
    );
    intersectionObserver.observe(stageEl);
  }

  // Render Loop with Split-Screen Scissor Compositing
  let rafId = 0;
  let lastTs = performance.now();
  let elapsed = 0;

  function renderFrame() {
    if (contextLost) return;
    const w = Math.max(1, stageEl.clientWidth);
    const h = Math.max(1, stageEl.clientHeight);
    const splitPx = Math.max(0, Math.min(w, Math.round(comparison.split * w)));

    renderer.setScissorTest(false);
    renderer.setViewport(0, 0, w, h);
    renderer.setClearColor(0x000000, 0);
    renderer.clear(true, true, true);

    renderer.setScissorTest(true);
    if (splitPx > 0) {
      renderer.setScissor(0, 0, splitPx, h);
      renderer.render(sceneT1, camera);
    }
    if (splitPx < w) {
      renderer.clearDepth();
      renderer.setScissor(splitPx, 0, w - splitPx, h);
      renderer.render(sceneT2, camera);
    }
    renderer.setScissorTest(false);
  }

  let scrollUntil = 0;
  let lastIdleDraw = 0;
  const pauseDuringScroll = () => { scrollUntil = performance.now() + 200; };
  window.addEventListener('scroll', pauseDuringScroll, { passive: true });

  function tick(now) {
    rafId = requestAnimationFrame(tick);
    const rawDt = Math.min(0.05, Math.max(0.001, (now - lastTs) * 0.001));
    lastTs = now;

    if (document.hidden || !inViewport || contextLost || (now < scrollUntil && !needsRender)) return;

    const reduced = reducedQuery.matches;
    comparison.setReducedMotion(reduced);

    if (!reduced) elapsed += rawDt;
    const stageW = Math.max(1, stageEl.clientWidth);
    const movingSlider = comparison.step(rawDt, stageW);
    controls.enabled = !comparison.isDragging;

    // Smooth pointer parallax applied identically to both server assemblies
    const lerpRate = 1 - Math.exp(-rawDt * 3.0);
    parallaxCurrent.x += (parallaxTarget.x - parallaxCurrent.x) * lerpRate;
    parallaxCurrent.y += (parallaxTarget.y - parallaxCurrent.y) * lerpRate;
    const parallaxYaw = parallaxCurrent.x * 0.24;
    const parallaxPitch = parallaxCurrent.y * 0.08;
    dualSystem.t1Root.rotation.set(parallaxPitch, parallaxYaw, 0);
    dualSystem.t2Root.rotation.set(parallaxPitch, parallaxYaw, 0);
    const orbitMoved = controls.update();
    const parallaxMoving = Math.abs(parallaxTarget.x - parallaxCurrent.x) > 0.001 || Math.abs(parallaxTarget.y - parallaxCurrent.y) > 0.001;
    const interactive = movingSlider || orbitMoved || needsRender || comparison.isDragging || parallaxMoving || replay.state.playing || Boolean(hoveredNodeId);

    // Run full 60+ fps while interacting; throttle ambient idle animation to ~24 fps to eliminate GPU lag.
    if (!interactive && now - lastIdleDraw < 42) return;

    if (!reduced || movingSlider || orbitMoved || needsRender) {
      const stepDt = interactive ? rawDt : Math.min(0.06, Math.max(rawDt, (now - lastIdleDraw) * 0.001));
      dualSystem.update({
        elapsed,
        dt: stepDt,
        hoveredId: hoveredNodeId,
        selectedId: selectedNodeId,
        activeTier,
      });
      sceneEffects.update({ elapsed, dt: stepDt, activeTier });
      renderFrame();
      lastIdleDraw = now;
      if (selectedNodeId && !pointerHovering) showTooltipForNode(selectedNodeId);
      needsRender = false;
    }
  }

  syncRendererSize();
  // Force an immediate crisp initial frame and bake static shadows once.
  dualSystem.update({ elapsed: 0, dt: 0.016, hoveredId: null, selectedId: null, activeTier });
  sceneEffects.update({ elapsed: 0, dt: 0.016, activeTier });
  if (renderer.shadowMap.enabled) renderer.shadowMap.needsUpdate = true;
  renderFrame();
  lastIdleDraw = performance.now();
  rafId = requestAnimationFrame(tick);

  const onEscSelection = (e) => {
    if (e.key === 'Escape' && selectedNodeId && !document.fullscreenElement) {
      selectedNodeId = null;
      tooltipEl.hidden = true;
      needsRender = true;
    }
  };
  document.addEventListener('keydown', onEscSelection);

  return {
    comparison,
    replay,
    dispose() {
      window.removeEventListener('scroll', pauseDuringScroll);
      window.removeEventListener('scroll', invalidateCanvasRect);
      if (pickRaf) cancelAnimationFrame(pickRaf);
      if (rafId) cancelAnimationFrame(rafId);
      if (resizeObserver) resizeObserver.disconnect();
      if (intersectionObserver) intersectionObserver.disconnect();
      window.removeEventListener('resize', syncRendererSize);
      document.removeEventListener('fullscreenchange', onFullscreenChange);
      if (trCardEl) trCardEl.removeEventListener('tr-expand-change', onFullscreenChange);
      document.removeEventListener('keydown', onEscSelection);
      replay.dispose();
      controls.dispose();
      dualSystem.dispose();
      sceneEffects.dispose();
      renderer.dispose();
    },
  };
}
