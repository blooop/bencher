"""Regression detection checks each cell of the input grid, not only the grid mean.

One cell that moves by 30% in a 20-cell grid moves the grid mean by 1.5%, so a check
on the mean alone reports nothing. Each cell is checked with the variable's own
method and threshold. A cell counts only when its move is also clear of the noise
at a 5% family-wise rate over the grid's cells (a Bonferroni-corrected Welch
interval), so a grid with many noisy cells and no change stays clean.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr

import bencher as bn
from bencher.change_stats import _t
from bencher.regression import RegressionResult, detect_regressions
from bencher.scorecard.discover import _by_variable
from bencher.variables.results import OptDir, ResultFloat

OBJECTS = ["mug", "box", "can", "cup", "pen"]
SPEEDS = [0.5, 1.0, 1.5, 2.0]


class _Cfg:
    def __init__(self, result_vars):
        self.result_vars = result_vars


class _RunCfg:
    def __init__(self, method="percentage", **thresholds):
        self.regression_method = method
        self.regression_percentage = thresholds.get("regression_percentage")
        self.regression_mad = thresholds.get("regression_mad")
        self.regression_delta = thresholds.get("regression_delta")
        self.regression_absolute = thresholds.get("regression_absolute")
        self.regression_overrides = thresholds.get("regression_overrides")
        self.regression_min_history = None


def _cost(direction=OptDir.minimize) -> ResultFloat:
    rv = ResultFloat(units="s", direction=direction)
    rv.name = "cost"
    return rv


def _grid(
    *,
    n_times=4,
    repeats=5,
    sigma=0.02,
    shift=0.0,
    cell=("mug", 2.0),
    seed=0,
    objects=None,
    speeds=None,
):
    """A (over_time, obj, speed, repeat) dataset; the last run moves *cell* by *shift*."""
    objects = OBJECTS if objects is None else objects
    speeds = SPEEDS if speeds is None else speeds
    rng = np.random.default_rng(seed)
    base = 10.0 + np.array(speeds)[None, :] + np.zeros((len(objects), 1))
    values = base[None, :, :, None] * (
        1.0 + sigma * rng.standard_normal((n_times, len(objects), len(speeds), repeats))
    )
    if shift:
        i, j = objects.index(cell[0]), speeds.index(cell[1])
        values[-1, i, j, :] *= 1.0 + shift
    return xr.Dataset(
        {"cost": (["over_time", "obj", "speed", "repeat"], values)},
        coords={
            "over_time": np.arange(n_times),
            "obj": objects,
            "speed": speeds,
            "repeat": np.arange(repeats),
        },
    )


def _detect(ds, method="percentage", **thresholds):
    return detect_regressions(ds, _Cfg([_cost()]), _RunCfg(method, **thresholds))


def test_single_cell_regression_is_reported():
    report = _detect(_grid(shift=0.30))
    pooled = [r for r in report.results if r.cell is None]
    cells = [r for r in report.results if r.cell is not None]
    assert len(pooled) == 1
    assert not pooled[0].regressed  # +30% on 1 of 20 cells moves the mean by 1.5%
    assert report.has_regressions
    assert report.has_blocking_regressions
    assert [r.cell for r in cells] == [{"obj": "mug", "speed": 2.0}]
    assert cells[0].regressed
    assert cells[0].change_percent == pytest.approx(30.0, abs=3.0)


def test_a_string_input_beside_an_input_with_one_value_still_checks_each_cell():
    # With pandas 3 a string coordinate is an Arrow-backed array. xarray before
    # 2025.8 cannot broadcast such a coordinate over a dimension of length 1, so
    # stacking the cells of this grid raised IndexError and the sweep failed.
    report = _detect(_grid(shift=0.30, speeds=[2.0]))
    cells = [r for r in report.results if r.cell is not None]
    assert [r.cell for r in cells] == [{"obj": "mug", "speed": 2.0}]
    assert cells[0].regressed


def test_the_cell_names_itself_in_the_summary_and_the_table():
    report = _detect(_grid(shift=0.30))
    assert "  cost @ obj=mug, speed=2: +" in report.summary()
    assert report.summary().startswith("Regressions detected in 1 variable(s):")
    markdown = report.to_markdown()
    assert "| cost @ obj=mug, speed=2 |" in markdown
    # The pooled result is not listed as "within threshold" while a cell regressed.
    assert "within threshold" not in markdown


def test_no_change_reports_no_cell():
    report = _detect(_grid())
    assert not report.has_regressions
    assert [r.cell for r in report.results] == [None]


@pytest.mark.parametrize("seed", range(5))
def test_a_noisy_grid_with_many_cells_and_no_change_stays_clean(seed):
    # 400 cells, 10% noise per sample, 3 repeats: the cell mean alone crosses the
    # 10% threshold in many cells by chance. The family-wise noise gate keeps them out.
    objects = [f"o{i}" for i in range(100)]
    ds = _grid(n_times=4, repeats=3, sigma=0.10, seed=seed, objects=objects)
    cur = ds["cost"].isel(over_time=-1).mean("repeat")
    hist = ds["cost"].isel(over_time=slice(None, -1)).mean("repeat").mean("over_time")
    assert int(((cur - hist) / hist > 0.10).sum()) > 5  # the threshold alone would alarm
    report = _detect(ds, regression_percentage=10.0)
    assert not report.has_regressions
    assert [r.cell for r in report.results] == [None]


def test_a_cell_move_inside_its_noise_is_not_reported():
    # One cell's mean crosses the threshold, but its own samples spread too wide to
    # tell the move from noise at the family-wise rate.
    ds = _grid(repeats=3, shift=0.12)
    ds["cost"][-1, 0, 3, :] = np.array([8.0, 13.4, 18.8]) * (1.12)
    report = _detect(ds)
    assert not report.has_regressions
    # Not listed either, not even as "changed, size not clear": only the grid mean.
    assert [r.cell for r in report.results] == [None]


def test_one_sample_on_each_side_is_not_judged():
    # repeats=1 and one history run: no estimate of the noise, so no cell is judged,
    # and the grid-mean record says so instead of a guess from the threshold alone.
    report = _detect(_grid(n_times=2, repeats=1, sigma=0.0, shift=0.30))
    assert [r.cell for r in report.results] == [None]
    assert "20 cell(s) not judged: too few samples" in report.results[0].details


def test_one_sample_now_uses_the_spread_of_the_history():
    # repeats=1 over time: the history runs give the noise estimate.
    ds = _grid(n_times=6, repeats=1, sigma=0.02, shift=0.30)
    report = _detect(ds)
    assert [r.cell for r in report.results if r.cell] == [{"obj": "mug", "speed": 2.0}]


def test_an_absolute_breach_on_a_cell_with_one_sample_is_counted_as_not_judged():
    # The percentage check can be judged from the history spread, the absolute check
    # cannot (one current sample). A cell over the limit must not vanish without a note.
    ds = _grid(n_times=6, repeats=1, sigma=0.02, shift=0.30)
    overrides = {"cost": {"absolute": 14.0, "percentage": 50.0}}
    report = _detect(ds, regression_overrides=overrides)
    pooled = [r for r in report.results if r.cell is None]
    assert pooled
    assert not [r for r in report.results if r.cell is not None]
    assert all("1 cell(s) not judged: too few samples" in r.details for r in pooled)


@pytest.mark.parametrize(
    ("method", "thresholds"),
    [
        ("delta", {"regression_delta": 1.0}),
        ("adaptive", {"regression_mad": 3.5}),
        ("absolute", {"regression_absolute": 14.0}),
    ],
)
def test_every_method_checks_each_cell(method, thresholds):
    report = _detect(_grid(n_times=6, shift=0.30), method, **thresholds)
    cells = [r.cell for r in report.results if r.cell is not None]
    assert cells == [{"obj": "mug", "speed": 2.0}]
    assert not next(r for r in report.results if r.cell is None).regressed


def test_an_improvement_in_one_cell_is_not_a_regression():
    report = _detect(_grid(shift=-0.30))
    assert not report.has_regressions


def test_absolute_with_no_direction_warns_once_per_variable(caplog):
    with caplog.at_level("WARNING", logger="bencher.regression"):
        detect_regressions(
            _grid(), _Cfg([_cost(OptDir.none)]), _RunCfg("absolute", regression_absolute=100.0)
        )
    warned = [r for r in caplog.records if "OptDir.none has no direction" in r.getMessage()]
    assert len(warned) == 1


def test_a_sweep_with_no_input_gives_the_same_report_as_before():
    rng = np.random.default_rng(0)
    values = 10.0 * (1.0 + 0.02 * rng.standard_normal((4, 5)))
    values[-1] *= 1.3
    ds = xr.Dataset(
        {"cost": (["over_time", "repeat"], values)},
        coords={"over_time": np.arange(4), "repeat": np.arange(5)},
    )
    report = _detect(ds)
    assert len(report.results) == 1
    assert report.results[0].cell is None
    assert report.results[0].regressed
    assert "cell" not in report.results[0].to_dict()


def test_to_dict_carries_the_cell_and_stays_json():
    report = _detect(_grid(shift=0.30))
    data = json.loads(json.dumps(report.to_dict()))
    assert data["has_regressions"] is True
    assert "cell" not in data["results"][0]
    assert data["results"][1]["cell"] == {"obj": "mug", "speed": 2.0}


def test_the_scorecard_shows_a_regressed_cell_over_a_clean_pooled_record():
    data = json.loads(json.dumps(_detect(_grid(shift=0.30)).to_dict()))
    record = _by_variable(data["results"])["cost"]
    assert record["regressed"] is True
    assert record["cell"] == {"obj": "mug", "speed": 2.0}
    clean = json.loads(json.dumps(_detect(_grid()).to_dict()))
    assert "cell" not in _by_variable(clean["results"])["cost"]


def test_the_scorecard_shows_a_blocking_regression_over_a_young_one():
    # A young-baseline percentage check and a hard limit on one variable: both fire.
    # The hard limit blocks, the young check only notifies; the scorecard must show
    # the block, whichever record comes first.
    from bencher.scorecard.model import cell_verdict

    ds = _grid(n_times=3)
    ds["cost"][-1] *= 1.3
    run_cfg = _RunCfg(
        "percentage",
        regression_overrides={"cost": {"percentage": 10, "absolute": 13.0, "min_history": 5}},
    )
    report = detect_regressions(ds, _Cfg([_cost()]), run_cfg)
    assert report.has_blocking_regressions
    data = json.loads(json.dumps(report.to_dict()))
    assert cell_verdict(_by_variable(data["results"])["cost"]) == "regressed"


@pytest.mark.parametrize(
    ("p", "df", "expected"),
    [
        (0.975, 1, 12.706),
        (0.975, 2, 4.303),
        (0.975, 3, 3.182),
        (0.975, 10, 2.228),
        (0.995, 5, 4.032),
        (0.9995, 4, 8.610),
        (0.975, 10_000, 1.960),
    ],
)
def test_t_quantile_matches_the_table(p, df, expected):
    assert _t(p, df) == pytest.approx(expected, abs=2e-3)


# --- end to end: regression_fail fails a run for one cell ---------------------

_state = {"run": 0}


class _CellBench(bn.ParametrizedSweep):
    x = bn.IntSweep(default=0, bounds=(0, 19))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    def benchmark(self):
        self.cost = 2.0 if (_state["run"] > 0 and self.x == 0) else 1.0


def test_regression_fail_raises_for_one_cell():
    _state["run"] = 0
    run_cfg = bn.BenchRunCfg(
        over_time=True,
        repeats=2,
        regression_detection=True,
        regression_method="percentage",
        regression_fail=True,
        auto_plot=False,
        headless=True,
    )
    run_cfg.clear_history = True  # history on disk from an earlier test run must not leak in
    run_cfg.clear_cache = True
    bench = bn.Bench("test_regression_fail_cell", _CellBench(), run_cfg=run_cfg)
    bench.plot_sweep(input_vars=["x"], result_vars=["cost"], plot_callbacks=False)
    bench.sample_cache = None
    run_cfg.clear_history = False
    _state["run"] = 1
    with pytest.raises(bn.RegressionError, match=r"cost @ x=0"):
        bench.plot_sweep(input_vars=["x"], result_vars=["cost"], plot_callbacks=False)


def test_a_result_built_by_hand_has_no_cell():
    r = RegressionResult("v", "percentage", False, 1.0, 1.0, 0.0, 10.0, "minimize", "")
    assert "cell" not in r.to_dict()
    r.cell = {"obj": "mug", "speed": 2.0}
    assert r.to_dict()["cell"] == {"obj": "mug", "speed": 2.0}


# --- compare: a regressed cell does not add a second metric (F2 uses the cells) --


class _AbGrid(bn.ParametrizedSweep):
    x = bn.IntSweep(default=0, bounds=(0, 9))
    shift = bn.FloatSweep(default=0.0)
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    def benchmark(self):
        self.cost = 1.0 + (self.shift if self.x == 0 else 0.0)


def _ab(shift: float):
    bench = bn.Bench(f"ab_grid_{shift}", _AbGrid())
    res = bench.collect(
        input_vars=["x"],
        result_vars=["cost"],
        const_vars=[("shift", shift)],
        run_cfg=bn.BenchRunCfg(repeats=2),
    )
    bench.close()
    return res


def test_compare_keeps_one_metric_per_variable_when_a_cell_regresses():
    cmp = bn.compare_results(_ab(0.0), _ab(1.0))
    assert [m["variable"] for m in cmp["metrics"]] == ["cost"]


# --- direction, young baseline, report subtitle, one-sided noise estimate ------


def test_maximize_reports_a_drop_in_one_cell():
    def detect(shift):
        return detect_regressions(
            _grid(shift=shift), _Cfg([_cost(OptDir.maximize)]), _RunCfg("percentage")
        )

    assert [r.cell for r in detect(-0.30).results if r.cell] == [{"obj": "mug", "speed": 2.0}]
    assert [r.cell for r in detect(0.30).results if r.cell] == []


@pytest.mark.parametrize("shift", [0.30, -0.30])
def test_direction_none_reports_a_move_either_way_in_one_cell(shift):
    report = detect_regressions(
        _grid(shift=shift), _Cfg([_cost(OptDir.none)]), _RunCfg("percentage")
    )
    assert [r.cell for r in report.results if r.cell] == [{"obj": "mug", "speed": 2.0}]


def test_a_cell_on_a_young_baseline_notifies_and_does_not_block():
    run_cfg = _RunCfg("percentage")
    run_cfg.regression_min_history = 5
    report = detect_regressions(_grid(n_times=3, shift=0.30), _Cfg([_cost()]), run_cfg)
    cells = [r for r in report.results if r.cell is not None]
    assert [r.cell for r in cells] == [{"obj": "mug", "speed": 2.0}]
    assert cells[0].young_baseline is True
    assert report.has_regressions
    assert not report.has_blocking_regressions
    rows = [line for line in report.to_markdown().splitlines() if "speed=2" in line]
    assert len(rows) == 1
    assert "†" in rows[0]


def test_the_report_subtitle_counts_metrics_not_cell_records():
    # 20 cells, one regressed: one pooled record and one cell record for one metric.
    from types import SimpleNamespace

    from bencher.results.bench_result import BenchResult
    from bencher.results.render_failure import held_render_failures

    report = _detect(_grid(shift=0.30))
    assert len(report.results) == 2
    stub = SimpleNamespace(regression_report=report, regression_overlay_vars=list)
    with held_render_failures() as failures:
        section = BenchResult._regression_section(stub, failures)
    assert "1 of 1 metric(s) regressed" in section[0].object


def test_one_sample_before_uses_the_spread_of_the_current_samples():
    from bencher.change_stats import _welch_interval

    before = np.array([10.0])
    after = np.array([11.0, 12.0, 13.0])  # mean 12, sample variance 1
    interval = _welch_interval(before, after, 0.05)
    assert interval is not None
    diff, low, high = interval
    half = _t(0.975, 2) * np.sqrt(1.0 * (1.0 / 3 + 1.0))  # df = 3 - 1
    assert diff == pytest.approx(2.0)
    assert (low, high) == pytest.approx((2.0 - half, 2.0 + half))
    assert half == pytest.approx(4.303 * np.sqrt(4.0 / 3.0), rel=1e-3)


def _offset_runs(offsets, *, repeats=5, sigma=0.005, seed=0):
    """A grid where each run moves every cell by one common offset (warm-up, load)."""
    ds = _grid(n_times=len(offsets), repeats=repeats, sigma=sigma, seed=seed)
    factor = 1.0 + np.asarray(offsets)[:, None, None, None]
    return ds.assign(cost=ds["cost"] * factor)


def test_a_run_offset_inside_the_run_to_run_noise_is_not_a_regression():
    # Earlier runs move the whole grid by up to 3%; the newest run by 6%. Repeat
    # noise is 0.5%, so the repeat-only interval calls 20 cells regressed. The
    # run-to-run noise of the history covers a 6% offset: no cell counts.
    offsets = [0.0, 0.03, -0.03, 0.02, -0.02, 0.06]
    report = _detect(_offset_runs(offsets), regression_percentage=5.0)
    assert [r.cell for r in report.results if r.cell is not None and r.regressed] == []


def test_a_real_move_past_the_run_to_run_noise_still_counts():
    ds = _offset_runs([0.0, 0.01, -0.01, 0.005, -0.005, 0.0])
    ds["cost"][-1, 0, 3, :] *= 1.5
    report = _detect(ds)
    cells = [r for r in report.results if r.cell is not None and r.regressed]
    assert [r.cell for r in cells] == [{"obj": "mug", "speed": 2.0}]
    assert "run-to-run noise" in cells[0].details
    assert "repeat noise only" not in cells[0].details


def test_fewer_than_three_history_runs_say_repeat_noise_only():
    report = _detect(_grid(n_times=3, shift=0.30))
    cells = [r for r in report.results if r.cell is not None]
    assert len(cells) == 1
    assert "repeat noise only" in cells[0].details


def _unclear_grid():
    # One history run, 20 repeats, 4% noise: a cell that moves +8% has an interval
    # that excludes 0 and reaches past the 10% margin, but its mean does not clear it.
    ds = _grid(n_times=2, repeats=20, sigma=0.0, seed=3)
    rng = np.random.default_rng(7)
    noise = 1.0 + 0.04 * rng.standard_normal(ds["cost"].shape)
    ds = ds.assign(cost=ds["cost"] * noise)
    cell = ds["cost"][:, 0, 3, :]
    target = float(cell[0].mean()) * 1.08
    ds["cost"][-1, 0, 3, :] = cell[1] - float(cell[1].mean()) + target
    return ds


def test_a_change_with_an_unclear_size_has_its_own_word():
    report = _detect(_unclear_grid(), regression_percentage=10.0)
    unclear = [r for r in report.results if r.cell is not None]
    assert [r.cell for r in unclear] == [{"obj": "mug", "speed": 2.0}]
    assert not unclear[0].regressed
    assert unclear[0].size_unclear
    assert not report.has_regressions
    assert not report.has_blocking_regressions
    assert unclear[0].to_dict()["verdict"] == "changed, size not clear"
    summary = report.summary()
    assert summary.startswith("No regressions detected.")
    assert "1 cell changed, size not clear: cost @ obj=mug, speed=2" in summary
    assert "changed, size not clear" in report.to_markdown()


def test_one_formatter_writes_every_cell_label():
    from bencher.evidence import _where
    from bencher.verdict import _cell_label

    cell = {"obj": np.str_("mug"), "speed": np.float64(2.0), "n": 3, "gain": 0.30000000000000004}
    assert _cell_label(cell) == "obj=mug, speed=2, n=3, gain=0.3"
    assert _where(cell) == _cell_label(cell)


@pytest.mark.parametrize("method", ["percentage", "adaptive"])
def test_a_cell_whose_interval_holds_no_bad_move_runs_no_check(monkeypatch, method):
    # A cell counts only when its interval lies on the bad side, so a check on a cell
    # whose interval does not is wasted work: the adaptive check costs about 3 ms a
    # cell, 30 s on a 100 x 100 grid. Only the moved cell runs its checks.
    from bencher import regression

    calls = []
    real = regression._run_check

    def counting(check_method, *args, **kwargs):
        calls.append(check_method)
        return real(check_method, *args, **kwargs)

    monkeypatch.setattr(regression, "_run_check", counting)
    thresholds = {"regression_percentage": 10.0} if method == "percentage" else {}
    report = _detect(_grid(shift=0.30, sigma=0.001), method, **thresholds)
    assert [r.cell for r in report.results if r.cell is not None] == [{"obj": "mug", "speed": 2.0}]
    assert calls.count(method) <= 2  # the pooled mean and the moved cell, of 20 cells


# Values of the old stdlib t quantile of change_stats (a closed form for integer df,
# a Cornish-Fisher series above 300 df), before it gave way to evidence_stats.t_ppf.
_OLD_T_QUANTILES = [
    (0.975, 1, 12.706204736174696),
    (0.975, 2, 4.302652729749458),
    (0.975, 9, 2.2621571627982044),
    (0.995, 29, 2.7563859036705955),
    (0.9999375, 4, 14.688754819918373),
    (0.9999375, 299, 3.887110035816139),
]


@pytest.mark.parametrize(("p", "df", "old"), _OLD_T_QUANTILES)
def test_every_cell_interval_uses_the_one_t_quantile(p, df, old):
    # One t quantile for the package: the cell intervals read evidence_stats.t_ppf,
    # which gives the old values at integer df, and an exact value above 300 df.
    from bencher import change_stats
    from bencher.evidence_stats import t_ppf

    assert not hasattr(change_stats, "_t_quantile")
    assert t_ppf(p, df) == pytest.approx(old, rel=1e-9)
    values = np.array([1.0, 2.0, 4.0] * 200)  # 600 samples: 599 df, past the old series
    interval = change_stats._mean_interval(values, 0.05)
    assert interval is not None
    mean, low, _ = interval
    half = t_ppf(0.975, 599) * values.std(ddof=1) / np.sqrt(600)
    assert mean - low == pytest.approx(half, rel=1e-12)


def test_the_welch_cell_interval_uses_the_one_t_quantile():
    # The cell interval against history is a Welch interval with Hsu's df; its
    # critical value must be evidence_stats.t_ppf too, also past the old 300 df.
    from bencher import change_stats
    from bencher.evidence_stats import t_ppf

    rng = np.random.default_rng(0)
    before = rng.normal(10.0, 1.0, 400)
    after = rng.normal(10.5, 2.0, 500)
    for alpha in (0.05, 0.05 / 400):
        interval = change_stats._welch_interval(before, after, alpha)
        assert interval is not None
        diff, low, high = interval
        se = np.sqrt(after.var(ddof=1) / 500 + before.var(ddof=1) / 400)
        half = t_ppf(1.0 - alpha / 2.0, 399) * se
        assert diff - low == pytest.approx(half, rel=1e-12)
        assert high - diff == pytest.approx(half, rel=1e-12)


def test_a_cell_dict_is_strict_json():
    import datetime as dt

    r = RegressionResult(
        variable="cost",
        method="percentage",
        regressed=True,
        current_value=2.0,
        baseline_value=1.0,
        change_percent=100.0,
        threshold=10.0,
        direction="minimize",
        details="",
        cell={
            "when": dt.datetime(2026, 1, 2, 3, 4, 5),
            "x": float("nan"),
            "y": float("inf"),
            "n": 2,
        },
    )
    cell = json.loads(json.dumps(r.to_dict(), allow_nan=False))["cell"]
    assert cell == {"when": "2026-01-02T03:04:05", "x": None, "y": None, "n": 2}
