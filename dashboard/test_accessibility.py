"""Browser-free regression checks for the dashboard's accessibility controls."""
from pathlib import Path


def template(name):
    return (Path(__file__).parent / 'templates' / (name + '.html')).read_text(encoding='utf8')


def test_reduced_motion_draws_final_positions_without_scheduling_frames():
    live = template('live')
    assert "reduceMotion.addEventListener('change', runGalaxyLoop)" in live
    assert 'if (reduceMotion.matches) p.x = p.targetX;' in live
    assert 'reduceMotion.matches ? null : requestAnimationFrame(draw)' in live
