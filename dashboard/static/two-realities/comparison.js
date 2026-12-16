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

  function clampSplit(val) {
    return Math.min(0.98, Math.max(0.02, Number.isFinite(val) ? val : 0.5));
  }

  function applyMagneticSnap(val, activeDrag) {
    if (activeDrag && Math.abs(val - 0.5) < 0.016) return 0.5;
    return clampSplit(val);
  }

  function syncDom() {
    stageEl.style.setProperty('--tr-split', current.toFixed(4));
    const pct = Math.round(current * 100);
    if (handleEl) {
      handleEl.setAttribute('aria-valuenow', String(pct));
      handleEl.setAttribute(
        'aria-valuetext',
        `${pct}% T1 Lite, ${100 - pct}% T2 Hardened`
      );
    }
    if (leftLabelEl) {
      leftLabelEl.style.opacity = current < 0.12 ? '0.32' : '1';
    }
    if (rightLabelEl) {
      rightLabelEl.style.opacity = current > 0.88 ? '0.32' : '1';
    }
  }

  function clientXToRatio(clientX) {
    const rect = stageEl.getBoundingClientRect();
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

  function step(dt) {
    if (reduce || dragging) {
      if (Math.abs(current - target) > 0.0002) {
        current = target;
        syncDom();
      }
      return false;
    }
    const diff = target - current;
    if (Math.abs(diff) < 0.0005) {
      if (current !== target) {
        current = target;
        syncDom();
      }
      return false;
    }
    current += diff * Math.min(1, dt * 11);
    syncDom();
    return true;
  }

  function bindDragTrigger(triggerEl) {
    if (!triggerEl) return;
    triggerEl.addEventListener('pointerdown', (e) => {
      if (e.button !== undefined && e.button !== 0 && e.pointerType === 'mouse') return;
      e.preventDefault();
      e.stopPropagation();
      dragging = true;
      stageEl.classList.add('is-dragging');
      if (triggerEl.setPointerCapture && e.pointerId !== undefined) {
        try {
          triggerEl.setPointerCapture(e.pointerId);
        } catch (_) {}
      }
      if (typeof onUserInteract === 'function') onUserInteract();
      const ratio = applyMagneticSnap(clientXToRatio(e.clientX), true);
      setImmediate(ratio);
    });

    triggerEl.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      e.preventDefault();
      e.stopPropagation();
      const ratio = applyMagneticSnap(clientXToRatio(e.clientX), true);
      setImmediate(ratio);
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      stageEl.classList.remove('is-dragging');
      if (triggerEl.releasePointerCapture && e && e.pointerId !== undefined) {
        try {
          triggerEl.releasePointerCapture(e.pointerId);
        } catch (_) {}
      }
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
