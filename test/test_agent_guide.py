"""The agent guide: `bencher guide` prints it, `bencher --help` points at it."""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import bencher as bn
from bencher.render import _agent_guide, _prog, main as render_main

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
    assert "bencher guide" in " ".join(capsys.readouterr().out.split())


def test_help_lists_every_command(capsys):
    # `bencher --help` is where a new user looks; each command must show there.
    with pytest.raises(SystemExit):
        render_main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    for command in ("guide", "compare", "ab", "evidence-rows", "publish", "stamp", "source-index"):
        assert f"{_prog()} {command} " in text, command


def test_module_docstring_points_at_guide():
    assert "bencher guide" in (bn.__doc__ or "")


def test_every_bn_name_in_guide_exists():
    names = set(re.findall(r"\bbn\.(\w+)", _agent_guide()))
    assert names, "the guide names no bn.* API"
    assert [n for n in sorted(names) if not hasattr(bn, n)] == []


def _load_docs_conf():
    path = Path(__file__).parent.parent / "docs" / "conf.py"
    spec = importlib.util.spec_from_file_location("bencher_docs_conf", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("exception", "fmt", "written"),
    [(None, "html", True), (RuntimeError(), "html", False), (None, "latex", False)],
)
def test_docs_hook_writes_llms_txt_only_on_html_success(tmp_path, exception, fmt, written):
    app = SimpleNamespace(builder=SimpleNamespace(format=fmt), outdir=tmp_path)
    _load_docs_conf()._write_llms_txt(app, exception)
    out = tmp_path / "llms.txt"
    assert out.exists() == written
    if written:
        assert out.read_bytes() == GUIDE.read_bytes()


class _Sized(bn.ParametrizedSweep):
    size = bn.IntSweep(default=1, bounds=(1, 3))
    cost = bn.ResultFloat(units="s", claim="< 5")
    offset = 0.0

    def benchmark(self):
        self.cost = self.size * 0.5 + self.offset


def _sized_result(offset: float):
    _Sized.offset = offset
    bench = _Sized().to_bench(bn.BenchRunCfg(cache_samples=False, repeats=5))
    return bench.plot_sweep("sized", input_vars=["size"], result_vars=["cost"])


def test_guide_claim_line_is_one_that_compare_writes(tmp_path):
    from bencher.evidence import write_evidence

    quoted = re.search(r"evidence then has a line such as\s+`` (.+?) ``", _agent_guide(), re.DOTALL)
    assert quoted, "the guide quotes no claim line"
    pattern = re.sub(r"\\?\d+(\\\.\d+)?", r"\\d+(?:\\.\\d+)?", re.escape(quoted.group(1)))
    md = tmp_path / "evidence.md"
    write_evidence(_sized_result(0.0), _sized_result(0.1), markdown_path=md)
    lines = [line.removeprefix("- ") for line in md.read_text(encoding="utf-8").splitlines()]
    assert any(re.fullmatch(pattern, line) for line in lines), (pattern, lines)


def test_scorecard_finds_each_summary_path_the_guide_names(tmp_path):
    # The guide names two ways to feed the scorecard; each must reach it.
    from bencher.report_export import result_to_json
    from bencher.scorecard.config import ScorecardConfig
    from bencher.scorecard.discover import discover_summaries

    guide = " ".join(_agent_guide().split())
    assert 'report_directory="<reports_dir>/<tag>"' in guide
    assert "`<reports_dir>/<tag>/<bench_name>.summary.json`" in guide

    _Sized.offset = 0.0
    bn.run(
        _Sized,
        show=False,
        report_directory=str(tmp_path / "exported"),
        run_cfg=bn.BenchRunCfg(cache_samples=False),
    )
    result_to_json(
        _sized_result(0.0), tmp_path / "written" / "sized.summary.json", include_series=True
    )
    found = {r["tag"] for r in discover_summaries(tmp_path, ScorecardConfig())}
    assert found == {"exported", "written"}


def _guide_one_line() -> str:
    return " ".join(_agent_guide().split())


def test_every_bn_run_in_guide_returns_in_a_script():
    """The default ``show=True`` waits for Enter, so a copied example must not use it."""
    calls = re.findall(r"`(bn\.run\(.*?\))`", _guide_one_line())
    calls = [c for c in calls if "..." not in c]  # an elided call is not an example
    assert calls, "the guide has no bn.run example"
    assert [c for c in calls if "show=False" not in c] == []


def test_guide_names_the_optimize_field_for_each_study_kind():
    """``best_params`` raises on a multi-objective study; the guide names ``best_trials``."""
    from bencher.results.optimize_result import OptimizeResult

    guide = _agent_guide()
    for field in ("best_params", "best_value", "best_trials"):
        assert f"`{field}`" in guide
        assert hasattr(OptimizeResult, field)


def test_guide_says_how_to_run_ab_on_a_new_bench_and_in_parallel():
    guide = _guide_one_line()
    assert "must exist on the base revision" in guide
    assert "its own `--out`" in guide


def test_guide_names_the_settings_that_keep_cache_and_history():
    """``bn.run`` keeps no sample cache and no history by default."""
    guide = _guide_one_line()
    assert "`cache_samples=True`" in guide
    assert "`over_time=True`" in guide


def test_guide_names_every_option_that_stops_a_light_install_run():
    """Each report export stops a light-install run; the guide lists each one."""
    guide = _guide_one_line()
    for option in (
        "`save`",
        "`publish`",
        "`report_directory`",
        "`publication`",
        "`BENCHER_REPORT_DIR`",
    ):
        assert option in guide
