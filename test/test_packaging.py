"""``pip install holobench`` is the light install; ``holobench[full]`` adds the heavy packages.

Two kinds of check. The static ones read ``pyproject.toml`` and keep it in step with
:data:`bencher.optional_deps.HEAVY_PACKAGES`, the pixi environments and the Read the
Docs environment. The wheel ones build the wheel, install it into a fresh venv with
plain ``pip install`` -- no extras -- and run the light features there for real, then
check that a heavy feature fails with the ``[full]`` hint. They download about 300 MB
on a cold pip cache, so they run only with ``BENCHER_TEST_WHEEL=1`` (``pixi run
test-wheel``, its own CI job).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

from bencher.optional_deps import FULL_INSTALL_COMMAND, HEAVY_PACKAGES

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PROJECT = PYPROJECT["project"]

# Distribution name -> top-level import name, where they differ.
IMPORT_NAME = {"scikit-learn": "sklearn", "pyyaml": "yaml"}
# What `full` must install, spelled out here so that dropping a package from both
# pyproject's `full` and HEAVY_PACKAGES still fails a test.
EXPECTED_FULL = {"holoviews", "hvplot", "panel", "optuna", "plotly", "sklearn", "moviepy"}
# In `full` only to cap a version that breaks panel. bencher never imports these, so they
# need no `[full]` hint and are not in HEAVY_PACKAGES.
CAP_ONLY = {"linkify-it-py"}
# Declared by `full` only; the other HEAVY_PACKAGES come in with them.
TRANSITIVE_HEAVY = {"bokeh", "scipy", "tornado"}


def _dist_name(requirement: str) -> str:
    """The distribution name of *requirement*, normalized as pip reads it."""
    # PEP 508: a name is letters, digits, "-", "_" and "."; anything else ends it.
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement.strip())
    name = match.group() if match else ""
    # PEP 503: pip treats runs of "-", "_" and "." as one "-", case ignored.
    return re.sub(r"[-_.]+", "-", name).lower()


def _import_name(requirement: str) -> str:
    name = _dist_name(requirement)
    return IMPORT_NAME.get(name, name)


def test_the_full_extra_is_exactly_what_a_light_install_lacks() -> None:
    """HEAVY_PACKAGES turns a missing import into the `[full]` hint, and the tests block it.

    A package in `full` but not in HEAVY_PACKAGES fails with a bare ModuleNotFoundError
    on a light install; a light dependency in HEAVY_PACKAGES is reported missing when it
    is not.
    """
    full = {_import_name(r) for r in PROJECT["optional-dependencies"]["full"]}
    light = {_import_name(r) for r in PROJECT["dependencies"]}
    assert full == EXPECTED_FULL | CAP_ONLY
    assert full - CAP_ONLY == HEAVY_PACKAGES - TRANSITIVE_HEAVY
    assert not light & HEAVY_PACKAGES


def test_dunder_version_matches_metadata() -> None:
    import importlib.metadata

    import bencher

    assert bencher.__version__ == importlib.metadata.version("holobench")
    assert bencher.__version__ == PROJECT["version"]


class _OtherInstall:
    """A holobench install whose ``bencher`` package is not the imported one."""

    version = "9.9.9"

    def __init__(self, site: Path) -> None:
        import importlib.metadata

        self._site = site
        self.files = [importlib.metadata.PackagePath("bencher/__init__.py")]

    def locate_file(self, path: object) -> Path:
        return self._site / str(path)


def test_a_checkout_does_not_report_the_version_of_another_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib.metadata

    import bencher

    monkeypatch.delitem(vars(bencher), "__version__", raising=False)
    monkeypatch.setattr(importlib.metadata, "distribution", lambda _: _OtherInstall(tmp_path))
    assert bencher.__version__ == "0+unknown"


def test_every_dev_environment_installs_the_full_extra() -> None:
    """The test suite and the examples need the plotting stack."""
    for name, env in PYPROJECT["tool"]["pixi"]["environments"].items():
        features = env["features"] if isinstance(env, dict) else env
        assert "full" in features, name


def test_the_docs_build_installs_the_full_extra() -> None:
    """Read the Docs installs the repo from docs/conda-environment.yml, then runs every example.

    A bare ``-e ../`` is now the light install, with no Panel or HoloViews, and the
    gallery fails to render. The rerun and seaborn extras come from pyproject too, so the
    docs build uses the same version window as a user install.
    """
    env = (ROOT / "docs" / "conda-environment.yml").read_text(encoding="utf-8")
    editable = [line.strip() for line in env.splitlines() if line.strip().startswith("- -e ")]
    assert editable == ["- -e ../[full,rerun,seaborn]"], editable


def _repeated_pins(lines: list[str]) -> set[str]:
    """The names in *lines* that the full, rerun or seaborn extra already declares."""
    extras = PROJECT["optional-dependencies"]
    declared = {_dist_name(r) for name in ("full", "rerun", "seaborn") for r in extras[name]}
    pinned = {
        _dist_name(line) for line in lines if line.strip() and not line.lstrip().startswith("#")
    }
    return pinned & declared


def test_docs_requirements_repeat_no_extra() -> None:
    """A second pin in docs/requirements.txt drifts from the extra it repeats."""
    lines = (ROOT / "docs" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert not _repeated_pins(lines)


@pytest.mark.parametrize(
    "spelling",
    [
        "rerun_sdk>=0.33,<0.45",
        "Rerun.SDK",
        "rerun-sdk",
        "  rerun-sdk>=0.33",
        "rerun-sdk\t>=0.33",
        "rerun-sdk(>=0.33)",
        "rerun-sdk@ https://example.invalid/rerun_sdk.whl",
    ],
)
def test_a_repeated_pin_is_caught_in_any_pip_spelling(spelling: str) -> None:
    """pip reads ``rerun_sdk`` and ``Rerun.SDK`` as ``rerun-sdk`` (PEP 503), so the check must too."""
    assert _repeated_pins([spelling]) == {"rerun-sdk"}


def test_a_pin_is_compared_by_distribution_not_import_name() -> None:
    """``sklearn`` is its own distribution on PyPI, not a second pin of ``scikit-learn``."""
    assert _repeated_pins(["sklearn", "# scikit-learn", ""]) == set()
    assert _repeated_pins(["scikit_learn"]) == {"scikit-learn"}


def test_the_classifiers_name_every_supported_python() -> None:
    """PyPI shows the supported Pythons from the classifiers, not from requires-python."""
    low, high = re.fullmatch(r">=3\.(\d+),<3\.(\d+)", PROJECT["requires-python"]).groups()
    expected = {f"Programming Language :: Python :: 3.{m}" for m in range(int(low), int(high))}
    listed = {c for c in PROJECT["classifiers"] if re.fullmatch(r".* :: 3\.\d+", c)}
    assert listed == expected
    assert f"License :: OSI Approved :: {PROJECT['license']} License" in PROJECT["classifiers"]


def test_the_classifiers_name_only_the_tested_operating_system() -> None:
    """``bencher.complete_report`` imports ``fcntl``, so ``save_report`` fails on Windows.

    CI runs on Linux only, so Linux is the one operating system the package claims.
    """
    listed = {c for c in PROJECT["classifiers"] if c.startswith("Operating System ::")}
    assert listed == {"Operating System :: POSIX :: Linux"}


# ---------------------------------------------------------------- the built wheel

wheel_only = pytest.mark.skipif(
    os.environ.get("BENCHER_TEST_WHEEL") != "1",
    reason="downloads the light dependencies; run with BENCHER_TEST_WHEEL=1 (pixi run test-wheel)",
)

BENCH = textwrap.dedent(
    """
    import bencher as bn
    from gain import GAIN


    class Braking(bn.ParametrizedSweep):
        speed = bn.FloatSweep(default=1.0, bounds=(1.0, 3.0), samples=3)
        stop_distance = bn.ResultFloat(units="m", claim="< 0.7")

        def benchmark(self):
            self.stop_distance = GAIN * self.speed


    def example_braking(run_cfg=None):
        bench = bn.Bench("braking", Braking(), run_cfg=run_cfg)
        bench.plot_sweep("Stop distance", input_vars=["speed"], result_vars=["stop_distance"])
        return bench


    if __name__ == "__main__":
        bn.run(example_braking, repeats=3)
    """
)


@pytest.fixture(scope="module", name="light_venv")
def light_venv_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A venv with the built wheel installed by plain ``pip install`` (no extras)."""
    root = tmp_path_factory.mktemp("light")
    dist = root / "dist"
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", "-w", str(dist), str(ROOT)],
        check=True,
    )
    (wheel,) = dist.glob("holobench-*.whl")
    venv = root / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    subprocess.run([venv / "bin" / "pip", "install", "-q", str(wheel)], check=True)
    return venv


def _run(
    venv: Path, args: list[str], cwd: Path, no_show: str = "1"
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATH": f"{venv / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "BENCHER_NO_SHOW": no_show,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("PYTHONPATH", None)
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)


@wheel_only
def test_the_light_install_has_no_heavy_package(light_venv: Path, tmp_path: Path) -> None:
    probe = (
        "import importlib.util, json; "
        f"print(json.dumps(sorted(m for m in {sorted(HEAVY_PACKAGES | EXPECTED_FULL)!r} "
        "if importlib.util.find_spec(m))))"
    )
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []


@wheel_only
def test_the_light_install_reports_the_project_version(light_venv: Path, tmp_path: Path) -> None:
    probe = "import bencher; print(bencher.__version__)"
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == PROJECT["version"]


@wheel_only
def test_bencher_guide_prints_the_packaged_guide(light_venv: Path, tmp_path: Path) -> None:
    proc = _run(light_venv, [str(light_venv / "bin" / "bencher"), "guide"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    guide = (ROOT / "bencher" / "AGENT_GUIDE.md").read_text(encoding="utf-8")
    assert proc.stdout == guide


@wheel_only
def test_the_scorecard_renders_on_the_light_install(light_venv: Path, tmp_path: Path) -> None:
    probe = (
        "import json, sys\n"
        "from bencher.example.example_scorecard import example_scorecard\n"
        f"page = example_scorecard({str(tmp_path)!r})\n"
        "heavy = ('numpy', 'pandas', 'xarray', 'param', 'holoviews', 'panel', 'bokeh')\n"
        "print(json.dumps([page.stat().st_size, [m for m in heavy if m in sys.modules]]))\n"
    )
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path)
    assert proc.returncode == 0, proc.stderr
    size, loaded = json.loads(proc.stdout.strip().splitlines()[-1])
    assert size > 0
    assert loaded == []


@wheel_only
def test_ab_and_compare_work_and_a_heavy_feature_gives_the_full_hint(
    light_venv: Path, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "light@example.test"],
        ["config", "user.name", "light"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)  # noqa: S607 - git from PATH
    (repo / "bench.py").write_text(BENCH, encoding="utf-8")
    (repo / "gain.py").write_text("GAIN = 0.3\n", encoding="utf-8")
    (repo / ".gitignore").write_text("cachedir/\nbencher-ab/\n*.pkl\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)  # noqa: S607
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)  # noqa: S607
    (repo / "gain.py").write_text("GAIN = 0.2\n", encoding="utf-8")

    ab = _run(light_venv, ["bencher", "ab", "--base", "HEAD", "--", "python", "bench.py"], repo)
    assert ab.returncode == 0, ab.stderr
    metric = json.loads((repo / "bencher-ab" / "comparison.json").read_text())["metrics"][0]
    assert metric["verdict"] == "improved"

    pkls = [str(repo / "bencher-ab" / f"{side}.pkl") for side in ("base", "candidate")]
    compare = _run(light_venv, ["bencher", "compare", *pkls, "--report", "report"], repo)
    assert compare.returncode == 0, compare.stderr
    assert (repo / "report" / "evidence.md").exists()

    # An HTML report needs panel: the CLI says how to get it.
    render = _run(light_venv, ["bencher", pkls[1], "html"], repo)
    assert render.returncode != 0
    assert FULL_INSTALL_COMMAND in render.stderr, render.stderr

    # In Python, the first use of a heavy package raises FullInstallRequiredError.
    probe = (
        "from bencher.optional_deps import FullInstallRequiredError, hv\n"
        "try:\n"
        "    hv.Curve\n"
        "except FullInstallRequiredError as exc:\n"
        "    print(exc)\n"
    )
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], repo)
    assert proc.returncode == 0, proc.stderr
    assert FULL_INSTALL_COMMAND in proc.stdout, proc.stdout


_LIGHT_RUN = textwrap.dedent(
    """
    import sys

    import bencher as bn


    class Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0, bounds=(0, 1), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            print("SAMPLE", file=sys.stderr, flush=True)
            self.y = self.x


    def example(run_cfg=None):
        bench = bn.Bench("light", Cfg(), run_cfg=run_cfg)
        bench.plot_sweep(input_vars=["x"], result_vars=["y"])
        return bench


    results = bn.run(example, {kwargs})
    print(f"RESULTS={{len(results)}}", file=sys.stderr)
    """
)


@wheel_only
def test_a_plain_run_on_a_light_install_skips_the_show_and_returns_the_results(
    light_venv: Path, tmp_path: Path
) -> None:
    """bn.run shows the report by default; a light install logs one line and goes on."""
    probe = _LIGHT_RUN.format(kwargs="")
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path, no_show="")
    assert proc.returncode == 0, proc.stderr
    assert "RESULTS=1" in proc.stderr, proc.stderr
    assert proc.stderr.count(f"report needs `{FULL_INSTALL_COMMAND}`") == 1, proc.stderr
    assert "FullInstallRequiredError" not in proc.stderr, proc.stderr


@wheel_only
def test_a_light_install_stops_a_saving_run_before_the_first_sample(
    light_venv: Path, tmp_path: Path
) -> None:
    """Saving the report needs the full install; the error comes before any sample."""
    probe = _LIGHT_RUN.format(kwargs="save=True, show=False")
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path, no_show="")
    assert proc.returncode != 0
    assert "FullInstallRequiredError" in proc.stderr, proc.stderr
    assert "save=False" in proc.stderr, proc.stderr
    assert "SAMPLE" not in proc.stderr, proc.stderr


@wheel_only
def test_a_light_install_stops_an_optimise_run_before_the_first_sample(
    light_venv: Path, tmp_path: Path
) -> None:
    """optimise needs optuna, a full-install package: the error comes before any sample."""
    probe = _LIGHT_RUN.format(kwargs="optimise=3, show=False")
    proc = _run(light_venv, [str(light_venv / "bin" / "python"), "-c", probe], tmp_path, no_show="")
    assert proc.returncode != 0
    assert "FullInstallRequiredError" in proc.stderr, proc.stderr
    assert "optimise=0" in proc.stderr, proc.stderr
    assert "SAMPLE" not in proc.stderr, proc.stderr
