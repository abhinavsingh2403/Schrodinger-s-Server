/**
 * Interactive horizontal split comparison controller (pointer, touch, click, keyboard, magnetic snap).
 */
export function createComparisonController({
  stageEl,
  handleEl,
  dragPillEl,
  leftLabelEl,
  rightLabelEl,
  initialSplit = 0.5,
  reducedMotion = false,
  onUserInteract,
}) {
  let current = clampSplit(initialSplit);
  let target = current;
  let dragging = false;
  let reduce = Boolean(reducedMotion);
  let cachedRect = null;
  let lastPct = -1;
  let lastSplitPx = -1;
  let lastLeftOpacity = '';
  let lastRightOpacity = '';

  function clampSplit(val) {
    return Math.min(0.98, Math.max(0.02, Number.isFinite(val) ? val : 0.5));
  }

  function applyMagneticSnap(val, activeDrag) {
    if (activeDrag && Math.abs(val - 0.5) < 0.014) return 0.5;
    return clampSplit(val);
  }

  function syncDom(stageWidth) {
    const w = stageWidth || stageEl.clientWidth || 0;
    if (w > 0) {
      const splitPx = Math.max(0, Math.min(w, Math.round(current * w)));
      if (splitPx !== lastSplitPx) {
        lastSplitPx = splitPx;
        stageEl.style.setProperty('--tr-split-px', `${splitPx}px`);
      }
    } else {
      stageEl.style.setProperty('--tr-split', current.toFixed(4));
    }
    const pct = Math.round(current * 100);
    if (handleEl && pct !== lastPct) {
      lastPct = pct;
      handleEl.setAttribute('aria-valuenow', String(pct));
      handleEl.setAttribute(
        'aria-valuetext',
        `${pct}% T1 Lite, ${100 - pct}% T2 Hardened`
      );
    }
    if (leftLabelEl) {
      const lo = current < 0.12 ? '0.32' : '1';
      if (lo !== lastLeftOpacity) { lastLeftOpacity = lo; leftLabelEl.style.opacity = lo; }
    }
    if (rightLabelEl) {
      const ro = current > 0.88 ? '0.32' : '1';
      if (ro !== lastRightOpacity) { lastRightOpacity = ro; rightLabelEl.style.opacity = ro; }
    }
  }

  function clientXToRatio(clientX) {
    const rect = cachedRect || stageEl.getBoundingClientRect();
    if (!rect.width) return 0.5;
    return (clientX - rect.left) / rect.width;
  }

  function setImmediate(ratio) {
    current = target = clampSplit(ratio);
    syncDom();
  }

  function animateTo(ratio) {
    target = clampSplit(ratio);
    if (reduce) setImmediate(target);
  }

  function step(dt, stageWidth) {
    if (reduce) {
      if (Math.abs(current - target) > 0.0002) {
        current = target;
        syncDom(stageWidth);
      }
      return false;
    }
    const diff = target - current;
    if (Math.abs(diff) < 0.0003) {
      if (current !== target) {
        current = target;
        syncDom(stageWidth);
      }
      return false;
    }
    // Instant-feeling micro-smoothed follow while dragging eliminates mouse-polling jitter
    // while keeping divider locked to the exact WebGL scissor pixel in the same rAF frame.
    const rate = dragging ? 26 : 4.2;
    current += diff * (1 - Math.exp(-dt * rate));
    syncDom(stageWidth);
    return true;
  }

  function bindDragTrigger(triggerEl) {
    if (!triggerEl) return;
    triggerEl.addEventListener('pointerdown', (e) => {
      if (e.button !== undefined && e.button !== 0 && e.pointerType === 'mouse') return;
      e.preventDefault();
      e.stopPropagation();
      dragging = true;
      cachedRect = stageEl.getBoundingClientRect();
      stageEl.classList.add('is-dragging');
      if (triggerEl.setPointerCapture && e.pointerId !== undefined) {
        try {
          triggerEl.setPointerCapture(e.pointerId);
        } catch (_) {}
      }
      target = applyMagneticSnap(clientXToRatio(e.clientX), true);
      if (reduce) setImmediate(target);
      if (typeof onUserInteract === 'function') onUserInteract();
    });

    triggerEl.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      e.preventDefault();
      e.stopPropagation();
      target = applyMagneticSnap(clientXToRatio(e.clientX), true);
      if (reduce) setImmediate(target);
      if (typeof onUserInteract === 'function') onUserInteract();
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      cachedRect = null;
      stageEl.classList.remove('is-dragging');
      if (triggerEl.releasePointerCapture && e && e.pointerId !== undefined) {
        try {
          triggerEl.releasePointerCapture(e.pointerId);
        } catch (_) {}
      }
      if (typeof onUserInteract === 'function') onUserInteract();
    };
    triggerEl.addEventListener('pointerup', endDrag);
    triggerEl.addEventListener('pointercancel', endDrag);
    triggerEl.addEventListener('dblclick', (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (typeof onUserInteract === 'function') onUserInteract();
      animateTo(0.5);
    });
  }

  bindDragTrigger(handleEl);
  bindDragTrigger(dragPillEl);

  if (handleEl) {
    handleEl.addEventListener('keydown', (e) => {
      const stepDelta = e.shiftKey ? 0.1 : 0.03;
      let handled = true;
      if (e.key === 'ArrowLeft') animateTo(target - stepDelta);
      else if (e.key === 'ArrowRight') animateTo(target + stepDelta);
      else if (e.key === 'Home') animateTo(0.04);
      else if (e.key === 'End') animateTo(0.96);
      else if (e.key === 'Enter' || e.key === ' ' || e.key === '0') animateTo(0.5);
      else handled = false;
      if (handled) {
        e.preventDefault();
        if (typeof onUserInteract === 'function') onUserInteract();
      }
    });
  }

  syncDom();

  return {
    get split() {
      return current;
    },
    get targetSplit() {
      return target;
    },
    get isDragging() {
      return dragging;
    },
    setReducedMotion(val) {
      reduce = Boolean(val);
      if (reduce) setImmediate(target);
    },
    setFromStageClick(clientX) {
      if (typeof onUserInteract === 'function') onUserInteract();
      animateTo(applyMagneticSnap(clientXToRatio(clientX), true));
    },
    setImmediate,
    animateTo,
    step,
  };
}
