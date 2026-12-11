"""A points result gets both behaviours: only the shared points, and a verdict per point.

The points stack makes regression detection and compare use only the points that
every run (or both sides) measured. The per-cell stack checks each cell of the
input grid as well as the grid mean. For a points sweep the cells are the points,
so a move on one shared point must give a per-point verdict, and a point that only
one run or side has must never give one.
"""

from __future__ import annotations

import random

import numpy as np
import pytest
import xarray as xr

import bencher as bn
from bencher.regression import detect_regressions
from bencher.report_export import compare_results
from bencher.variables.results import OptDir, ResultFloat

POINTS = [{"a": 0.1, "b": 0.2}, {"a": 0.3, "b": 0.4}, {"a": 0.5, "b": 0.6}, {"a": 0.7, "b": 0.8}]
NEW = {"a": 0.9, "b": 0.9}


def _label(p: dict) -> str:
    return f"a={p['a']}, b={p['b']}"


class Bumped(bn.ParametrizedSweep):
    a = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    b = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    bump: dict = {}  # noqa: RUF012 - set by each test

    def benchmark(self):
        extra = Bumped.bump.get(self.a, 0.0)
        self.cost = 1.0 + self.a + self.b + extra + 0.01 * random.gauss(0, 1)


def _run(points, bump):
    Bumped.bump = bump
    bench = Bumped().to_bench(bn.BenchRunCfg(repeats=10, auto_plot=False))
    return bench.plot_sweep("pts", input_vars=[bn.PointsSweep(points)], result_vars=["cost"])


def test_compare_gives_a_verdict_to_the_shared_point_that_moved():
    random.seed(11)
    base = _run(POINTS, {})
    cand = _run([*POINTS[:3], NEW], {0.3: 5.0})  # a=0.3 is 5 s slower; a=0.7 left out
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert metric["verdict"] == "regressed"
    cells = {c["inputs"]["point"]: c["verdict"] for c in metric["cells"]}
    assert cells[_label(POINTS[1])] == "regressed"
    assert cells[_label(POINTS[0])] != "regressed"
    assert cells[_label(POINTS[2])] != "regressed"
    # A point only one side has gets no cell and is not counted as "not judged": it is
    # listed once, as left out.
    assert _label(POINTS[3]) not in cells
    assert _label(NEW) not in cells
    assert metric["cells_not_judged"] == 0
    assert comparison["unpaired"]["points"] == {
        "baseline_only": [_label(POINTS[3])],
        "candidate_only": [_label(NEW)],
    }


def test_compare_ignores_a_large_value_on_a_point_only_the_candidate_has():
    random.seed(12)
    base = _run(POINTS[:3], {})
    cand = _run([*POINTS[:3], NEW], {0.9: 50.0})
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert metric["verdict"] == "unchanged"
    assert metric["cells_regressed"] == 0


def test_compare_judges_each_point_at_the_level_of_the_shared_points():
    # Detection decides at 1 - 0.05/m over the shared points; the interval shown with
    # each cell is at the same level, so the interval is the one behind the verdict.
    random.seed(13)
    base = _run(POINTS[:2], {})
    cand = _run([*POINTS, NEW], {0.3: 5.0})  # three candidate-only points
    (metric,) = compare_results(base, cand)["metrics"]
    assert [c["inputs"]["point"] for c in metric["cells"]] == [_label(p) for p in POINTS[:2]]
    assert [c["ci_level"] for c in metric["cells"]] == pytest.approx([1 - 0.05 / 2] * 2)
    moved = next(c for c in metric["cells"] if c["verdict"] == "regressed")
    assert moved["ci_low"] > 0


def test_compare_with_no_shared_point_is_not_comparable():
    random.seed(14)
    base = _run(POINTS[:2], {})
    cand = _run(POINTS[2:], {0.5: 50.0})
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert (metric["verdict"], metric["regressed"]) == ("not comparable", False)
    assert metric["reason"] == "no shared point"
    assert comparison["summary"]["not comparable"] == 1
    first = bn.evidence_markdown(base, cand, comparison=comparison).splitlines()[0]
    assert "1 not comparable (no shared point)" in first


def _cost() -> ResultFloat:
    rv = ResultFloat(units="s", direction=OptDir.minimize)
    rv.name = "cost"
    return rv


class _Cfg:
    result_vars = [_cost()]  # noqa: RUF012


class _RunCfg:
    regression_method = "percentage"
    regression_percentage = 5.0
    regression_mad = regression_delta = regression_absolute = None
    regression_overrides = regression_min_history = None


def _history(*, shift: float, new_value: float) -> xr.Dataset:
    """Four runs of four points; the last run adds a fifth point and moves the second."""
    rng = np.random.default_rng(0)
    pts = [*POINTS, NEW]
    values = np.full((4, len(pts), 5), np.nan)
    values[:, :4, :] = 10.0 * (1.0 + 0.01 * rng.standard_normal((4, 4, 5)))
    values[-1, 1, :] *= 1.0 + shift
    values[-1, 4, :] = new_value
    return xr.Dataset(
        {"cost": (["over_time", "point", "repeat"], values)},
        coords={
            "over_time": np.arange(4),
            "point": [_label(p) for p in pts],
            "a": ("point", [p["a"] for p in pts]),
            "b": ("point", [p["b"] for p in pts]),
            "repeat": np.arange(5),
        },
    )


@pytest.mark.parametrize("new_value", [10.0, 1000.0])
def test_detection_flags_the_shared_point_and_never_the_new_one(new_value):
    report = detect_regressions(_history(shift=0.3, new_value=new_value), _Cfg(), _RunCfg())
    cells = [r.cell for r in report.results if r.cell is not None and r.regressed]
    assert cells == [{"point": _label(POINTS[1])}]


def test_detection_of_a_new_point_alone_is_clean():
    report = detect_regressions(_history(shift=0.0, new_value=1000.0), _Cfg(), _RunCfg())
    assert not any(r.regressed for r in report.results)


def test_a_point_one_earlier_run_left_out_is_still_judged():
    # Six runs; the fifth left out the last point, and the sixth has it back 3x slower.
    # The point has four other earlier runs, so it has a history of its own.
    rng = np.random.default_rng(1)
    values = 10.0 * (1.0 + 0.01 * rng.standard_normal((6, len(POINTS), 5)))
    values[4, 3, :] = np.nan
    values[5, 3, :] *= 3.0
    ds = xr.Dataset(
        {"cost": (["over_time", "point", "repeat"], values)},
        coords={
            "over_time": np.arange(6),
            "point": [_label(p) for p in POINTS],
            "a": ("point", [p["a"] for p in POINTS]),
            "b": ("point", [p["b"] for p in POINTS]),
            "repeat": np.arange(5),
        },
    )
    report = detect_regressions(ds, _Cfg(), _RunCfg())
    cells = [r.cell for r in report.results if r.cell is not None and r.regressed]
    assert cells == [{"point": _label(POINTS[3])}]


def test_compare_of_a_grid_against_a_points_list_is_not_comparable():
    # A grid stores its inputs as dims, a points list as coords along one dim: the
    # two cannot be stacked, so compare says so instead of stopping with an
    # xarray error.
    random.seed(15)
    Bumped.bump = {}
    bench = Bumped().to_bench(bn.BenchRunCfg(repeats=5, auto_plot=False))
    grid = bench.plot_sweep(
        "grid",
        input_vars=[Bumped.param.a.with_samples(2), Bumped.param.b.with_samples(2)],
        result_vars=["cost"],
    )
    points = _run([{"a": 0.0, "b": 0.0}, {"a": 1.0, "b": 1.0}], {})
    for base, cand in [(grid, points), (points, grid)]:
        comparison = compare_results(base, cand)
        (metric,) = comparison["metrics"]
        assert (metric["verdict"], metric["regressed"]) == ("not comparable", False)
        assert "grid" in metric["reason"]
        assert "points list" in metric["reason"]
        assert comparison["summary"]["not comparable"] == 1
        first = bn.evidence_markdown(base, cand, comparison=comparison).splitlines()[0]
        assert f"1 not comparable ({metric['reason']})" in first


def test_a_point_after_a_new_points_list_is_still_judged():
    # The second run swapped in a new points list, so no point has a value in every
    # run and the grid mean has no point to cover. The third run has the first new
    # point 3x slower: the check of each point must still run.
    rng = np.random.default_rng(2)
    values = 10.0 * (1.0 + 0.01 * rng.standard_normal((3, len(POINTS), 5)))
    values[0, 2:, :] = np.nan
    values[1:, :2, :] = np.nan
    values[2, 2, :] *= 3.0
    ds = xr.Dataset(
        {"cost": (["over_time", "point", "repeat"], values)},
        coords={
            "over_time": np.arange(3),
            "point": [_label(p) for p in POINTS],
            "a": ("point", [p["a"] for p in POINTS]),
            "b": ("point", [p["b"] for p in POINTS]),
            "repeat": np.arange(5),
        },
    )
    report = detect_regressions(ds, _Cfg(), _RunCfg())
    cells = [r.cell for r in report.results if r.cell is not None and r.regressed]
    assert cells == [{"point": _label(POINTS[2])}]


def test_compare_of_points_lists_over_other_inputs_is_not_comparable():
    # One side sets only a, the other a and b: the labels name other inputs, so no
    # point is shared, and the compare must not pass with no metric at all.
    random.seed(16)
    base = _run([{"a": 0.1}, {"a": 0.3}], {})
    cand = _run(POINTS[:2], {})
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert (metric["verdict"], metric["regressed"]) == ("not comparable", False)
    assert metric["reason"] == "no shared point"
    assert comparison["summary"]["not comparable"] == 1
