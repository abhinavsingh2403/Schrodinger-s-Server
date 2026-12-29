/**
 * Dynamic recorded-session timeline and T1->T2 tier switch replay controller.
 * Reads recorded decisions directly from evidence data without hardcoding switch stages.
 */
export function createReplayController({
  decisions = [],
  provenanceLabel = 'Recorded lab demo',
  sourceLabel = 'LAB_DEMO_NOT_ML',
  stageButtonsContainer,
  replayButtonEl,
  resetButtonEl,
  statusEl,
  bannerEl,
  stageEl,
  onStep,
  onReset,
}) {
  const sequence = Array.isArray(decisions) ? decisions.filter((d) => d && typeof d === 'object') : [];
  const uniqueStages = [];
  const stageIndices = new Map();

  sequence.forEach((d, idx) => {
    const st = String(d.stage || 'UNKNOWN');
    if (!stageIndices.has(st)) {
      stageIndices.set(st, []);
      uniqueStages.push(st);
    }
    stageIndices.get(st).push(idx);
  });

  // Identify transition indices dynamically from recorded tier progression
  const switchIndex = sequence.findIndex(
    (d, i) => i > 0 && d.tier === 'T2' && sequence[i - 1]?.tier === 'T1'
  );
  const switchStage = switchIndex >= 0 ? String(sequence[switchIndex].stage || '') : '';

  let playing = false;
  let timerId = 0;
  let currentStep = -1;
  const stageButtons = new Map();

  function describeSource(scoreSource) {
    if (scoreSource === 'LAB_DEMO_NOT_ML_s5_command_count') {
      return 'Command-count threshold triggered escalation (LAB_DEMO_NOT_ML · non-ML rule).';
    }
    if (scoreSource === 'lab_pty_mechanism') {
      return 'LAB PTY check evaluated session state (LAB_DEMO_NOT_ML · non-ML rule).';
    }
    return `Recorded rule: ${scoreSource || 'UNKNOWN'}.`;
  }

  function buildBannerNodes(decision, idx, switched) {
    if (!bannerEl) return;
    bannerEl.hidden = false;

    const left = document.createElement('div');
    const pill = document.createElement('span');
    pill.className = `tr-replay-pill${decision.tier === 'T2' ? ' is-t2' : ''}`;
    pill.textContent = `${decision.stage || 'UNKNOWN'} · ${decision.tier || 'UNKNOWN'}`;
    left.appendChild(pill);

    const summary = document.createElement('span');
    summary.style.marginLeft = '10px';
    summary.textContent =
      (switched ? 'Switched T1 → T2 · ' : '') + describeSource(decision.score_source);
    left.appendChild(summary);

    const right = document.createElement('span');
    right.className = 'mono';
    right.style.color = '#8FA7BF';
    right.textContent = `Decision ${idx + 1}/${sequence.length} · ${sourceLabel}`;

    bannerEl.replaceChildren(left, right);
  }

  function updateStageButtons(activeStageName) {
    for (const [st, btn] of stageButtons.entries()) {
      const isCurrent = st === activeStageName;
      btn.classList.toggle('is-active', isCurrent);
      if (isCurrent) btn.setAttribute('aria-current', 'step');
      else btn.removeAttribute('aria-current');
    }
  }

  function syncPlayButton() {
    if (!replayButtonEl) return;
    replayButtonEl.setAttribute('aria-pressed', String(playing));
    replayButtonEl.textContent = '';
    const icon = document.createElement('span');
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = playing ? '⏸' : '▶';
    const txt = document.createElement('span');
    txt.textContent = playing ? 'Pause replay' : 'Replay switch';
    replayButtonEl.append(icon, ' ', txt);
  }

  function clearTimer() {
    if (timerId) {
      window.clearTimeout(timerId);
      timerId = 0;
    }
  }

  function applyStep(idx, fromPlayback = false) {
    if (idx < 0 || idx >= sequence.length) return;
    currentStep = idx;
    const d = sequence[idx];
    const prev = idx > 0 ? sequence[idx - 1] : null;
    const switched = Boolean(prev && prev.tier === 'T1' && d.tier === 'T2');
    const tier = d.tier === 'T2' ? 'T2' : 'T1';
    const recommendedSplit = tier === 'T2' ? 0.14 : 0.84;

    updateStageButtons(String(d.stage || ''));
    if (statusEl) {
      statusEl.textContent = `Step ${idx + 1}/${sequence.length} · ${d.stage} → ${d.tier}${switched ? ' (switch)' : ''}`;
    }
    buildBannerNodes(d, idx, switched);

    if (typeof onStep === 'function') {
      onStep({
        index: idx,
        total: sequence.length,
        decision: d,
        switched,
        tier,
        recommendedSplit,
        fromPlayback,
      });
    }
  }

  function scheduleNext() {
    clearTimer();
    if (!playing) return;
    const nextIdx = currentStep + 1;
    if (nextIdx >= sequence.length) {
      playing = false;
      if (stageEl) stageEl.classList.remove('is-replaying');
      syncPlayButton();
      if (statusEl) {
        statusEl.textContent = switchStage
          ? `Replay complete · Switched T1 → T2 at ${switchStage}`
          : 'Replay complete';
      }
      return;
    }
    const isNextSwitch = nextIdx === switchIndex;
    const delay = isNextSwitch ? 2600 : 1650;
    timerId = window.setTimeout(() => {
      if (!playing) return;
      applyStep(nextIdx, true);
      scheduleNext();
    }, delay);
  }

  function play() {
    if (!sequence.length) return;
    playing = true;
    if (stageEl) stageEl.classList.add('is-replaying');
    syncPlayButton();
    if (currentStep < 0 || currentStep >= sequence.length - 1) {
      applyStep(0, true);
    }
    scheduleNext();
  }

  function pause() {
    playing = false;
    clearTimer();
    if (stageEl) stageEl.classList.remove('is-replaying');
    syncPlayButton();
  }

  function reset() {
    pause();
    currentStep = -1;
    // Highlight the switch stage lightly if present, else neutral
    updateStageButtons(switchStage || (uniqueStages[uniqueStages.length - 1] || ''));
    if (statusEl) {
      statusEl.textContent = switchStage
        ? `${sourceLabel} · T1 → T2 switch at ${switchStage} (${sequence.length} decisions)`
        : `${sourceLabel} · ${sequence.length} recorded decisions`;
    }
    if (bannerEl) bannerEl.hidden = true;
    if (typeof onReset === 'function') onReset();
  }

  // Render stage timeline buttons (grouped cleanly per stage while preserving full replay list)
  if (stageButtonsContainer) {
    stageButtonsContainer.replaceChildren();
    const displayStages = uniqueStages.length ? uniqueStages : ['S1', 'S2', 'S3', 'S4', 'S5'];
    for (const st of displayStages) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tr-stage-btn';
      btn.textContent = st;
      const list = stageIndices.get(st) || [];
      const hasSwitch = switchStage === st;
      if (hasSwitch) btn.classList.add('is-switched');
      btn.disabled = list.length === 0;
      btn.setAttribute(
        'aria-label',
        hasSwitch
          ? `Inspect stage ${st} (${list.length} recorded decisions, T1 to T2 switch)`
          : `Inspect stage ${st} (${list.length} recorded decisions)`
      );
      btn.addEventListener('click', () => {
        pause();
        if (!list.length) return;
        // Cycle through repeated decisions at this stage if clicked again
        const curPosInStage = list.indexOf(currentStep);
        let nextIdx;
        if (curPosInStage >= 0) {
          nextIdx = list[(curPosInStage + 1) % list.length];
        } else if (hasSwitch && switchIndex >= 0) {
          nextIdx = switchIndex;
        } else {
          nextIdx = list[0];
        }
        applyStep(nextIdx, false);
      });
      stageButtons.set(st, btn);
      stageButtonsContainer.appendChild(btn);
    }
  }

  if (replayButtonEl) {
    if (!sequence.length) replayButtonEl.disabled = true;
    replayButtonEl.addEventListener('click', () => {
      if (playing) pause();
      else play();
    });
  }

  if (resetButtonEl) {
    resetButtonEl.addEventListener('click', reset);
  }

  // Initialize label & non-playing visual cue (highlight switch stage matching preview S5 look)
  syncPlayButton();
  reset();

  return {
    get state() {
      return {
        playing,
        currentStep,
        totalSteps: sequence.length,
        switchStage,
        provenanceLabel,
      };
    },
    play,
    pause,
    reset,
    seekToStep(idx) {
      pause();
      applyStep(idx, false);
    },
    dispose() {
      clearTimer();
    },
  };
}
