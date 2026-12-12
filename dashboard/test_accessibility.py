"""Browser-free regression checks for the dashboard's accessibility controls."""
from pathlib import Path


def template(name):
    return (Path(__file__).parent / 'templates' / (name + '.html')).read_text(encoding='utf8')


def test_reduced_motion_draws_final_positions_without_scheduling_frames():
    live = template('live')
    assert "reduceMotion.addEventListener('change', runGalaxyLoop)" in live
    assert 'if (reduceMotion.matches) p.x = p.targetX;' in live
    assert 'reduceMotion.matches ? null : requestAnimationFrame(draw)' in live


def test_stage_and_visitor_controls_support_keyboard_activation():
    shell = template('page_shell')
    for node in ('node', 'step', 'circle', 'sBox'):
        assert f'keyboardAction({node}, () =>' in shell
    helper = shell.split('function keyboardAction')[1].split('const statusClass')[0]
    assert "setAttribute('tabindex', '0')" in helper
    assert "e.key === 'Enter' || e.key === ' '" in helper
    assert 'e.stopPropagation()' in helper
    assert 'if (restoreFocus)' in shell


def test_visitor_and_cpu_charts_have_accessible_names():
    shell = template('page_shell')
    for name in ('Visitors and their recorded sessions', 'Mean and maximum CPU by run'):
        assert f"svg.setAttribute('aria-label', '{name}')" in shell


def test_trajectory_arrows_use_readable_text_color():
    assert 'color: var(--text-secondary)' in template('live').split('.traj-arrow {')[1].split('}')[0]


def test_detector_note_uses_readable_text_color():
    assert '#94a3b8;" class="font-mono">harness/detector_runner.py' in template('index')


def test_research_alias_has_distinct_title():
    index = template('index')
    assert '<title>Dashboard</title>' in index
    assert "if (location.pathname === '/research') document.title = 'Research Dashboard';" in index
