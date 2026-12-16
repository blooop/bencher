"""The evidence tools work on a light install, without the plotting stack.

A light install is plain ``pip install holobench`` (see ``pyproject.toml`` and
``docs/how_to_use_bencher.md``); ``pip install "holobench[full]"`` adds the rest.
test/test_packaging.py installs the built wheel for real; the tests here are faster and
block the heavy packages in the full pixi environment instead. A repo that only wants to *gate* a
change -- run a sweep, check its claims, compare two runs, ``bencher ab`` -- gets that
without Panel, Bokeh, HoloViews, hvplot, Optuna, moviepy, scikit-learn or plotly.

The pixi environment has all of them installed, so each test runs its probe in a
subprocess whose ``sitecustomize`` puts a ``sys.meta_path`` finder in front of the real
ones: importing a package in ``HEAVY_PACKAGES`` there fails the way it does when the
package is absent. ``sitecustomize`` rather than a ``-c`` prelude because ``bencher ab``
starts the bench in processes of its own, and those must be light-only too.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import pickle
import re
import subprocess
import sys
import textwrap
import tomllib
from importlib import metadata
from pathlib import Path

import holoviews as hv
import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

import bencher as bn
from bencher.optional_deps import FULL_INSTALL_COMMAND, HEAVY_PACKAGES

HEAVY = tuple(sorted(HEAVY_PACKAGES))
REPO = Path(__file__).resolve().parents[1]
PACKAGE_DISTS = metadata.packages_distributions()
# Extras a light install may add without pulling in the plotting stack.
CORE_EXTRAS = ("rerun",)

SITECUSTOMIZE = f"""
import sys

HEAVY = {HEAVY!r}


class _BlockHeavy:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in HEAVY:
            raise ModuleNotFoundError(f"No module named {{name!r}}", name=name)
        return None


sys.meta_path.insert(0, _BlockHeavy())
"""

# Same shape as the ab-demo: the claim fails on the base side and holds on the
# candidate. Run through bn.run, the entry point a bench script normally uses.
BENCH = """
import bencher as bn
from gain import GAIN


class Braking(bn.ParametrizedSweep):
    speed = bn.FloatSweep(default=1.0, bounds=(1.0, 3.0), samples=3)
    stop_distance = bn.ResultFloat(units="m", claim="< 0.7")

    def benchmark(self):
        self.stop_distance = GAIN * self.speed


def example_braking(run_cfg=None):
    bench = bn.Bench("core_braking", Braking(), run_cfg=run_cfg)
    bench.plot_sweep("Stop distance", input_vars=["speed"], result_vars=["stop_distance"])
    return bench


if __name__ == "__main__":
    bn.run(example_braking, repeats=2)
"""


@pytest.fixture(name="core_env")
def core_only_env(tmp_path) -> dict[str, str]:
    """Environment for a child process that cannot import the heavy packages."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(site), env.get("PYTHONPATH")) if p)
    env["BENCHER_NO_SHOW"] = "1"
    # gain.py is rewritten to a file of the same size within the second, which a
    # cached .pyc (keyed by mtime and size) would answer with the old value.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


# The `bencher` console script, spelled so it runs this interpreter.
BENCHER_CLI = (sys.executable, "-m", "bencher.render")


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # noqa: S607 - git from PATH


def test_the_blocker_works(tmp_path, core_env):
    """The probe environment really is light-only; otherwise every test below is vacuous."""
    proc = _run([sys.executable, "-c", "import holoviews"], tmp_path, core_env)
    assert proc.returncode != 0
    assert "No module named 'holoviews'" in proc.stderr


def test_import_bencher_loads_no_heavy_package(tmp_path, core_env):
    probe = "import bencher, sys; print(sorted(m for m in sys.modules if m.startswith('bencher')))"
    proc = _run([sys.executable, "-c", probe], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr


def test_run_compare_and_ab_work_without_the_plotting_stack(tmp_path, core_env):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "core@example.test")
    _git(repo, "config", "user.name", "core")
    (repo / "bench.py").write_text(BENCH, encoding="utf-8")
    (repo / "gain.py").write_text("GAIN = 0.3\n", encoding="utf-8")
    (repo / ".gitignore").write_text("cachedir/\nbencher-ab/\n*.pkl\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")

    # bn.run saves the result where a launcher asks for it.
    base_pkl = repo / "base.pkl"
    proc = _run(
        [sys.executable, "bench.py"],
        repo,
        {**core_env, "BENCHER_RESULT_PATH": str(base_pkl), "BENCHER_NO_CACHE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert base_pkl.exists()

    (repo / "gain.py").write_text("GAIN = 0.2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "lower gain")
    cand_pkl = repo / "cand.pkl"
    proc = _run(
        [sys.executable, "bench.py"],
        repo,
        {**core_env, "BENCHER_RESULT_PATH": str(cand_pkl), "BENCHER_NO_CACHE": "1"},
    )
    assert proc.returncode == 0, proc.stderr

    out = tmp_path / "compare"
    proc = _run(
        [
            *BENCHER_CLI,
            "compare",
            str(base_pkl),
            str(cand_pkl),
            "--json",
            str(out / "cmp.json"),
            "--markdown",
            str(out / "cmp.md"),
            "--png",
            str(out / "png"),
        ],
        repo,
        core_env,
    )
    assert proc.returncode == 0, proc.stderr
    metric = json.loads((out / "cmp.json").read_text(encoding="utf-8"))["metrics"][0]
    assert metric["baseline_value"] == pytest.approx(0.6)
    assert metric["current_value"] == pytest.approx(0.4)
    assert "improved" in (out / "cmp.md").read_text(encoding="utf-8")
    assert (out / "png" / "stop_distance.png").exists()

    proc = _run(
        [
            *BENCHER_CLI,
            "ab",
            "--base",
            "HEAD~1",
            "--png-dir",
            "pngs",
            "--",
            sys.executable,
            "bench.py",
        ],
        repo,
        core_env,
    )
    assert proc.returncode == 0, proc.stderr
    ab = repo / "bencher-ab"
    metric = json.loads((ab / "comparison.json").read_text(encoding="utf-8"))["metrics"][0]
    assert metric["verdict"] == "improved"
    assert metric["claim"]["baseline"]["holds"] is False
    assert metric["claim"]["candidate"]["holds"] is True
    # The bootstrap CI is numpy only: it is there on a light install too.
    assert metric["change"]["method"] == "paired_bootstrap"
    assert metric["change"]["stat_verdict"] == "improved"
    evidence = (ab / "evidence.md").read_text(encoding="utf-8")
    assert "1 improved" in evidence
    assert "95% CI [" in evidence
    # Evidence is text only; the PNG is opt-in and still draws on a light install.
    assert "![" not in evidence
    assert (repo / "pngs" / "stop_distance.png").exists()


HEAVY_FEATURE_PROBE = textwrap.dedent(
    """
    import bencher as bn


    class Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0, bounds=(0, 1), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            self.y = self.x


    bench = bn.Bench("core_heavy", Cfg())
    res = bench.collect(input_vars=["x"], result_vars=["y"])
    try:
        {call}
    except ImportError as exc:
        print("IMPORT-ERROR:", exc)
    """
)


REGRESSION = "bn.RegressionResult('y', 'percentage', True, 2.0, 1.0, 100.0, 5.0, 'minimize', '')"


@pytest.mark.parametrize(
    "call",
    [
        "res.to_auto_plots()",  # plotting a report
        "bench.report.show()",  # the panel server
        "bench.optimize(n_trials=1)",  # optuna
        "vw = bn.VideoWriter(); vw.append(__import__('numpy').zeros((2, 2, 3))); vw.write()",
        f"{REGRESSION}.render_png()",  # holoviews draws the regression diagnostic
        f"{REGRESSION}.render_overlay()",
    ],
)
def test_a_heavy_feature_says_how_to_get_it(tmp_path, core_env, call):
    proc = _run([sys.executable, "-c", HEAVY_FEATURE_PROBE.format(call=call)], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    assert "IMPORT-ERROR:" in proc.stdout, proc.stdout
    assert FULL_INSTALL_COMMAND in proc.stdout, proc.stdout


def test_loading_a_result_that_holds_a_plot_says_how_to_get_it(tmp_path, core_env):
    """A full install can save a result whose dataset holds HoloViews objects."""
    pkl = tmp_path / "plot.pkl"
    pkl.write_bytes(pickle.dumps(hv.Curve([(0, 1), (1, 2)])))
    probe = f"""
import bencher as bn
try:
    bn.load_result({str(pkl)!r})
except ImportError as exc:
    print("IMPORT-ERROR:", exc)
"""
    proc = _run([sys.executable, "-c", probe], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    assert FULL_INSTALL_COMMAND in proc.stdout, proc.stdout


def test_the_cli_names_the_missing_install_without_a_traceback(tmp_path, core_env):
    saved = tmp_path / "core.pkl"
    probe = HEAVY_FEATURE_PROBE.format(call=f"bn.save_result(res, {str(saved)!r})")
    assert _run([sys.executable, "-c", probe], tmp_path, core_env).returncode == 0
    holds_plot = tmp_path / "plot.pkl"
    holds_plot.write_bytes(pickle.dumps(hv.Curve([(0, 1), (1, 2)])))

    for args in (
        [str(saved), str(tmp_path / "html")],  # rendering needs panel
        [str(holds_plot), str(tmp_path / "html")],  # loading needs holoviews
        ["compare", str(holds_plot), str(holds_plot), "--json", str(tmp_path / "c.json")],
    ):
        proc = _run([*BENCHER_CLI, *args], tmp_path, core_env)
        assert proc.returncode == 1, proc.stderr
        assert FULL_INSTALL_COMMAND in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr, proc.stderr


def test_the_cli_still_writes_json_without_the_plotting_stack(tmp_path, core_env):
    """--json needs no plotting package, so a light install writes it before the render stops."""
    saved = tmp_path / "core.pkl"
    probe = HEAVY_FEATURE_PROBE.format(call=f"bn.save_result(res, {str(saved)!r})")
    assert _run([sys.executable, "-c", probe], tmp_path, core_env).returncode == 0
    json_path = tmp_path / "r.json"

    proc = _run(
        [*BENCHER_CLI, str(saved), str(tmp_path / "html"), "--json", str(json_path)],
        tmp_path,
        core_env,
    )
    assert proc.returncode == 1, proc.stderr
    assert FULL_INSTALL_COMMAND in proc.stderr, proc.stderr
    assert "schema_version" in json.loads(json_path.read_text(encoding="utf-8"))


def test_evidence_rows_report_works_without_scipy_or_the_plotting_stack(tmp_path, core_env):
    """The statistical evidence report needs numpy and matplotlib only; scipy is optional."""
    rows = {
        name: [
            {"metric": "planning_time", "units": "s", "repeat": i, "value": 1.0 + 0.01 * i + shift}
            for i in range(12)
        ]
        + [
            {
                "metric": "task_success",
                "direction": "maximize",
                "repeat": i,
                "value": float(i != 3 or shift == 0),
            }
            for i in range(12)
        ]
        for name, shift in (("base", 0.0), ("cand", -0.2))
    }
    for name, data in rows.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "report"
    proc = _run(
        [*BENCHER_CLI, "evidence-rows", "base.json", "cand.json", "--report", str(out)],
        tmp_path,
        core_env,
    )
    assert proc.returncode == 0, proc.stderr
    evidence = (out / "evidence.md").read_text(encoding="utf-8")
    assert "<picture>" in evidence
    # Without scipy the exact two-proportion test falls back to Fisher's, and says so.
    assert "Fisher exact (Barnard needs scipy)" in evidence
    assert (out / "scorecard-dark.png").exists()


def test_a_sweep_that_asks_for_plots_warns_once_and_still_collects(tmp_path, core_env):
    probe = HEAVY_FEATURE_PROBE.replace("res = bench.collect(", "res = bench.plot_sweep(").format(
        call="bench.plot_sweep(input_vars=['x'], result_vars=['y']); print(res.to_dataset()['y'].size)"
    )
    proc = _run([sys.executable, "-c", probe], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "2", proc.stdout
    assert proc.stderr.count("collected without plots") == 1, proc.stderr


def _core_closure() -> set[str]:
    """Distributions a light install gets: its light dependencies, extras, and theirs.

    The heavy packages are left out, because a light install does not have them; in the
    pixi environment they are installed and would hide a light dependency that only
    arrives through one of them (PyYAML through bokeh).
    """
    root = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    heavy = {canonicalize_name(d) for m in HEAVY for d in PACKAGE_DISTS.get(m, [m])}
    wanted = [Requirement(r) for r in root["dependencies"]]
    wanted += [Requirement(r) for name in CORE_EXTRAS for r in root["optional-dependencies"][name]]
    seen: set[str] = set()
    while wanted:
        req = wanted.pop()
        name = canonicalize_name(req.name)
        if name in seen or name in heavy:
            continue
        seen.add(name)
        try:
            requires = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            continue
        for spec in requires:
            sub = Requirement(spec)
            if sub.marker is None or sub.marker.evaluate({"extra": ""}):
                wanted.append(sub)
    return seen


def _directly_imported_by_bencher() -> set[str]:
    top: set[str] = set()
    for path in (REPO / "bencher").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                top.update(alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top.add(node.module.partition(".")[0])
    return top


def test_every_package_a_core_import_needs_is_declared(tmp_path, core_env):
    """``import bencher`` on a light install must not lean on a heavy package's dependencies.

    ``bencher/variables/inputs.py`` imports ``yaml``; PyYAML reached a full install only
    through bokeh, so a light install without it could not import bencher at all.
    """
    probe = "import bencher, json, sys; print(json.dumps(sorted(sys.modules)))"
    proc = _run([sys.executable, "-c", probe], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    loaded = {m.partition(".")[0] for m in json.loads(proc.stdout)}
    loaded &= _directly_imported_by_bencher()
    closure = _core_closure()
    undeclared = {
        module: dists
        for module in loaded
        if (dists := PACKAGE_DISTS.get(module)) and module != "bencher"
        if not {canonicalize_name(d) for d in dists} & closure
    }
    assert not undeclared, f"declare these in [project].dependencies: {undeclared}"


REPORT_PROBE = textwrap.dedent(
    """
    import sys

    import bencher as bn


    class Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0, bounds=(0, 1), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            print("WORKER-CALL", file=sys.stderr, flush=True)
            self.y = self.x


    def example(run_cfg=None):
        bench = bn.Bench("core_report", Cfg(), run_cfg=run_cfg)
        bench.plot_sweep(input_vars=["x"], result_vars=["y"])
        return bench


    results = bn.run(example, {kwargs})
    print(f"RESULTS={{len(results)}}", file=sys.stderr)
    """
)

# A run that only shows the report: the display is skipped, and the results come back.
SHOW_ONLY = [
    "save=False, show='html'",
    # bn.run shows by default.
    "",
    # bn.run shows after the sampling context exits, outside BenchRunner.run.
    "show='html', sampling_context=__import__('contextlib').nullcontext()",
    # A progressive run shows once per level; it still logs one line.
    "repeats=1, max_repeats=2, subsampling_divisions=1, max_subsampling_divisions=2",
    # grouped lays the benchmarks out on one report page.
    "grouped=True",
]

# A run that asks to keep the report: the error comes before the first sample.
KEEP_REPORT = [
    ("save=True, show=False", "save=False"),
    ("save=True, show='html', sampling_context=__import__('contextlib').nullcontext()", "save"),
    # The complete report for report_directory or publication is an HTML report too.
    ("save=False, show=False, report_directory='complete'", "report_directory"),
    # publish renders the report too, for a publisher callback and for GitHub Pages.
    (
        "save=False, show=False, publish=True, publisher=lambda branch: ('remote', 'url')",
        "publish=False",
    ),
]


@pytest.mark.parametrize("kwargs", SHOW_ONLY)
def test_a_light_install_skips_the_show_with_one_line_and_returns_the_results(
    tmp_path, core_env, kwargs
):
    """The show is display only: one log line, no error, and the samples come back."""
    # BROWSER=true: should the run get as far as opening a browser, it opens none.
    env = {**core_env, "BENCHER_NO_SHOW": "", "BROWSER": "true"}
    proc = _run([sys.executable, "-c", REPORT_PROBE.format(kwargs=kwargs)], tmp_path, env)
    assert proc.returncode == 0, proc.stderr
    (count,) = re.findall(r"RESULTS=(\d+)", proc.stderr)
    assert int(count) > 0, proc.stderr
    assert proc.stderr.count(f"report needs `{FULL_INSTALL_COMMAND}`") == 1, proc.stderr
    assert proc.stderr.index("report needs") < proc.stderr.index("WORKER-CALL"), proc.stderr


@pytest.mark.parametrize(("kwargs", "option"), KEEP_REPORT)
def test_a_light_install_stops_a_run_that_keeps_the_report_before_the_sweep(
    tmp_path, core_env, kwargs, option
):
    """Save, publish and export keep their error, but it comes before any sample."""
    env = {**core_env, "BENCHER_NO_SHOW": "", "BROWSER": "true"}
    proc = _run([sys.executable, "-c", REPORT_PROBE.format(kwargs=kwargs)], tmp_path, env)
    assert proc.returncode != 0, proc.stderr
    assert "WORKER-CALL" not in proc.stderr, proc.stderr
    (error,) = [line for line in proc.stderr.splitlines() if ".FullInstallRequiredError: " in line]
    assert f"report needs `{FULL_INSTALL_COMMAND}`" in error, error
    assert "Nothing was sampled" in error, error
    assert option in error, error


def test_a_publisher_object_does_not_stop_a_light_install_run(tmp_path, core_env):
    """A Publisher's errors are logged and the run goes on, so it is no reason to stop."""
    kwargs = (
        "save=False, show=False, publish=True, "
        "publisher=type('P', (), {'publish': lambda self, report: None})()"
    )
    proc = _run([sys.executable, "-c", REPORT_PROBE.format(kwargs=kwargs)], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    assert "RESULTS=1" in proc.stderr, proc.stderr


@pytest.mark.parametrize(
    ("kwargs", "no_show"),
    [
        ("save=False, show=False", ""),
        # bn.run shows by default; BENCHER_NO_SHOW=1 turns that off.
        ("", "1"),
        ("grouped=True, show=False", ""),
    ],
)
def test_a_run_that_asks_for_no_report_does_not_warn_about_it(tmp_path, core_env, kwargs, no_show):
    probe = REPORT_PROBE.format(kwargs=kwargs)
    proc = _run([sys.executable, "-c", probe], tmp_path, {**core_env, "BENCHER_NO_SHOW": no_show})
    assert proc.returncode == 0, proc.stderr
    assert "report needs" not in proc.stderr, proc.stderr


def test_a_full_install_neither_skips_the_show_nor_stops_the_run(caplog):
    from bencher.bench_runner import _light_install_skips_show

    with caplog.at_level(logging.WARNING):
        assert not _light_install_skips_show(save=True, show=True, export=True, publish=True)
        assert not _light_install_skips_show(save=False, show=True)
    assert "report needs" not in caplog.text


OVER_TIME_PROBE = textwrap.dedent(
    """
    import sys

    import bencher as bn


    OFFSET = 0.0


    class Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0, bounds=(0, 1), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            print("WORKER-CALL", file=sys.stderr, flush=True)
            self.y = self.x + OFFSET


    bench = Cfg().to_bench()
    for i in range(6):
        # The last run steps up, so the step test must fire on it.
        OFFSET = 10.0 if i == 5 else 0.0
        run_cfg = bn.BenchRunCfg(
            over_time=True, regression_detection=True, clear_history=i == 0, auto_plot=False
        )
        res = bench.plot_sweep(run_cfg=run_cfg)
        for r in res.regression_report.results:
            print(f"RUN={i + 1} {r.method} {r.details}", file=sys.stderr)
    print("DONE", file=sys.stderr)
    """
)


def test_a_light_install_checks_over_time_regressions_without_scipy(tmp_path, core_env):
    """The adaptive method needs scipy only for its drift test: the step test still runs.

    From the fifth run the history is long enough for the adaptive method, which used to
    import scipy after the sweep and raise, so the run's samples were lost.
    """
    proc = _run([sys.executable, "-c", OVER_TIME_PROBE], tmp_path, core_env)
    assert proc.returncode == 0, proc.stderr
    assert "DONE" in proc.stderr, proc.stderr
    adaptive = [line for line in proc.stderr.splitlines() if " adaptive " in line]
    assert adaptive, proc.stderr
    assert all("drift=not checked" in line and "z_step=" in line for line in adaptive), adaptive
    # The step test still judges the run: it fires on the step in the last run.
    assert any(line.startswith("RUN=6 ") and "fired=step" in line for line in adaptive), adaptive
    assert not any("fired=step" in line for line in adaptive if not line.startswith("RUN=6 "))
    warning = "drift test only with scipy"
    assert proc.stderr.count(warning) == 1, proc.stderr
    assert proc.stderr.index(warning) < proc.stderr.index("WORKER-CALL"), proc.stderr


def test_a_full_install_runs_the_adaptive_drift_test(caplog):
    import numpy as np

    import bencher as bn
    from bencher.regression import detect_adaptive, warn_if_drift_test_unavailable

    result = detect_adaptive("y", np.array([1.0, 1.1, 0.9, 1.0, 1.05]), np.array([1.0]))
    assert result is not None
    assert "z_drift=" in result.details
    assert "not checked" not in result.details
    with caplog.at_level(logging.WARNING):
        warn_if_drift_test_unavailable(bn.BenchRunCfg(over_time=True, regression_detection=True))
    assert "scipy" not in caplog.text


def test_the_drift_check_adds_no_override_warning_on_a_full_install(caplog):
    """The run already warns once about a bad override; the drift check must not repeat it."""
    import bencher as bn
    from bencher.regression import warn_if_drift_test_unavailable

    run_cfg = bn.BenchRunCfg(
        over_time=True,
        regression_detection=True,
        regression_method="percentage",
        regression_overrides={"y": {"bogus": 1}},
    )
    with caplog.at_level(logging.WARNING):
        warn_if_drift_test_unavailable(run_cfg)
    assert caplog.text == ""


@pytest.fixture(name="light_runner")
def light_install_runner(monkeypatch):
    """BenchRunner in this process, with the report packages marked as absent."""
    from bencher import bench_runner

    monkeypatch.setattr(bench_runner, "PLOTTING_INSTALLED", False)
    monkeypatch.delenv("BENCHER_NO_SHOW", raising=False)
    return bench_runner


class _LightCfg(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=(0, 1), samples=2)
    y = bn.ResultFloat()

    def benchmark(self):
        self.y = self.x


def _light_bench(name, nested=None):
    import bencher as bn

    def example(run_cfg=None):
        if nested is not None:
            nested()
        bench = bn.Bench(name, _LightCfg(), run_cfg=run_cfg)
        bench.plot_sweep(input_vars=["x"], result_vars=["y"])
        return bench

    return example


def test_a_nested_run_judges_its_own_show_not_the_outer_one(light_runner, caplog):
    """An outer bn.run's show must not make a nested show=False run warn or stop."""
    import contextlib

    import bencher as bn

    def inner():
        bn.BenchRunner(_light_bench("inner_bench")).run(show=False, save=False)

    outer = _light_bench("outer_bench", nested=inner)
    with caplog.at_level(logging.WARNING):
        bn.run(outer, show="html", sampling_context=contextlib.nullcontext(), cache_samples=False)
    assert caplog.text.count("report needs") == 1, caplog.text


def test_a_light_install_still_rejects_published_without_publish(light_runner):
    """show='published' needs publish=True on every install, before the first sample."""
    import bencher as bn

    sampled = []

    def example(run_cfg=None):
        sampled.append(run_cfg)
        return _light_bench("published_bench")(run_cfg)

    with pytest.raises(ValueError, match="requires publish=True"):
        bn.BenchRunner(example).run(show="published", publish=False, save=False)
    assert sampled == []


def _fail_scipy_import(monkeypatch, error):
    import builtins

    real_import = builtins.__import__

    def _import(name, *args, **kwargs):
        if name == "scipy" or name.startswith("scipy."):
            raise error
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _import)


def test_a_missing_scipy_only_skips_the_drift_test(monkeypatch):
    from bencher.regression import drift_test_available

    _fail_scipy_import(monkeypatch, ModuleNotFoundError("No module named 'scipy'", name="scipy"))
    assert drift_test_available() is False


def test_a_broken_scipy_raises_rather_than_skip_the_drift_test(monkeypatch):
    """A scipy that is installed but fails to import is an error to show, not a light install."""
    from bencher.regression import drift_test_available

    _fail_scipy_import(monkeypatch, ImportError("libgfortran.so.5: cannot open shared object"))
    with pytest.raises(ImportError, match="libgfortran"):
        drift_test_available()
