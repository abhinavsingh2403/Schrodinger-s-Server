"""Guard the dashboard's data-source labels and independent refresh paths."""
from pathlib import Path


def template(name):
    return (Path(__file__).parent / "templates" / name).read_text(encoding="utf-8")


def test_research_budgets_do_not_reuse_report_verdicts():
    view = template("page_shell.html").split("async function initMl()", 1)[1].split("async function initCost()", 1)[0]
    assert "const atReport = key === official" in view
    assert "if (atReport && stage?.verdict)" in view
    assert "metrics?.[id]?.budgets?.[key]?.recall" in view
    assert "value === null ? 'NO DATA' : percent(value)" in view
    assert "'/evidence?id=' + encodeURIComponent(st.id)" in view


def test_sensor_card_reads_recorded_benchmark_separately_from_session_stats():
    html = template("index.html")
    assert "readPanel('/api/evidence/cost_model')" in html
    assert "data?.sampling !== 'during_run'" in html
    assert "Number.isFinite(data.mean_memory_mb)" in html
    assert "Mixed tiers · recorded lab run" in html
    assert "memory.textContent = 'NOT MEASURED'" in html


def test_profile_and_engine_mode_are_distinct():
    html = template("index.html")
    assert "k.active_decision_mode || 'UNKNOWN', ai.policy_profile || 'UNKNOWN'" in html
    assert "decData.source === 'SYNTHETIC'" in html
    assert "LAB_DEMO_NOT_ML" in html
    assert "P95 engine latency" in html
    assert "ds.base_rate_pct * 10" not in html


def test_refresh_handles_http_failures_and_recovers():
    html = template("index.html")
    assert "if (!response.ok) throw" in html
    for key in ("ai", "arms", "dec"):
        assert f"snapshots.delete('{key}')" in html
    assert "updateTrace([])" in html
    assert "getElementById('refresh-warning').hidden = ok" in html
    poll = template("live.html").split("async function poll()", 1)[1].split("function renderSummary", 1)[0]
    assert 'return gkStatus === "ONLINE"' not in poll
    assert "return true;" in poll
    assert "updateReadinessChecklist(available, gkStatus" in poll


def test_late_evidence_responses_cannot_replace_newer_selection():
    inspect = template("page_shell.html").split("async function inspectItem", 1)[1].split("function renderList", 1)[0]
    success, failure = inspect.split("catch (e)")
    assert success.index("await fetchJson") < success.index("request !== inspection") < success.index("const payload")
    assert "request !== inspection" in failure


def test_mission_flow_has_a_connector_per_transition_and_manual_controls():
    html = template("live.html")
    flow = html.split('<section id="sec-pipeline"', 1)[1].split("</section>", 1)[0]
    assert "body .mb-bento-mission > #sec-pipeline{grid-column:1 / -1}" in html
    assert flow.count("data-note=") == 5
    assert flow.count('class="flow-link"') == 4
    assert 'aria-controls="session-flow"' in flow
    assert "flowVisible && !flowStarted && !reduceMotion.matches" in html
    assert "flowPlaying && flowVisible && !document.hidden" in html


def test_replay_connects_observed_decisions_without_filling_missing_tiers():
    shell = template("page_shell.html")
    assert "const tierOf = d => d.tier_decided || d.tier || 'UNKNOWN'" in shell
    assert "if (idx) node.appendChild(drawHop(prevTier, tier))" in shell
    assert "Number.isFinite(d.latency_ms)" in shell
    assert "Playback uses equal steps" in shell
    assert "slider.disabled = playBtn.disabled = speedBtn.disabled = !last" in shell
    assert "if (scrubberIndex === currentDecisions.length - 1) setScrubberIndex(0)" in shell
    assert "scrubberTrackHoriz.children[scrubberIndex].focus" in shell


def test_replay_arrows_leave_completed_connectors_solid():
    shell = template("page_shell.html")
    hop = shell.split("function drawHop(from, to)", 1)[1].split("function setScrubberIndex", 1)[0]
    assert "hop.append(svg, arrow)" in hop
    assert "pathLength" not in hop
    assert ".advancing .replay-arrow" in shell
    assert ".advancing .replay-arc path{stroke-dasharray" not in shell
