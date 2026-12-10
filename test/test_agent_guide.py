"""The agent guide: `bencher guide` prints it, `bencher --help` points at it."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import bencher as bn
from bencher.render import agent_guide, main as render_main

GUIDE = Path(bn.__file__).parent / "AGENT_GUIDE.md"


def test_guide_prints_the_packaged_file(capsys):
    assert render_main(["guide"]) == 0
    assert capsys.readouterr().out == GUIDE.read_text(encoding="utf-8")


def test_guide_writes_utf8_to_a_non_utf8_stdout():
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    proc = subprocess.run(
        [sys.executable, "-m", "bencher.render", "guide"],
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout.decode("utf-8") == GUIDE.read_text(encoding="utf-8")


def test_help_points_at_guide(capsys):
    with pytest.raises(SystemExit):
        render_main(["--help"])
    assert "bencher guide" in capsys.readouterr().out


def test_module_docstring_points_at_guide():
    assert "bencher guide" in (bn.__doc__ or "")


def test_every_bn_name_in_guide_exists():
    names = set(re.findall(r"\bbn\.(\w+)", agent_guide()))
    assert names, "the guide names no bn.* API"
    assert [n for n in sorted(names) if not hasattr(bn, n)] == []
