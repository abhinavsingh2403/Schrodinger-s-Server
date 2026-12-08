"""Parse inline dashboard scripts before a broken template reaches the browser."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


def scripts():
    for template in Path(__file__).with_name("templates").glob("*.html"):
        for source in re.findall(r"<script\b[^>]*>(.*?)</script>", template.read_text(encoding="utf-8"), re.S | re.I):
            yield template.name, source


@pytest.mark.parametrize("name,source", list(scripts()), ids=lambda x: x if len(x)<50 else "script")
def test_inline_syntax(name, source, tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is unavailable on PATH")
    script = tmp_path / (name + ".js")
    script.write_text(source, encoding="utf-8")
    result = subprocess.run(["node", "--check", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_interpolation_in_template_literals():
    for name, source in scripts():
        outside = re.sub(r"`(?:\\.|[^`\\])*`", "", source)
        assert "${" not in outside, name
