"""Tests for machine-readable result export (bencher.report_export)."""

import json
import logging
import math
import re
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from bencher import (
    Bench,
    BenchRunCfg,
    FloatSweep,
    ParametrizedSweep,
    ResultFloat,
    compare_results,
    comparison_to_json,
    result_to_dict,
    result_to_json,
    series_for_var,
)
from bencher.evidence_stats import t_ppf
from bencher.example.benchmark_data import ExampleBenchCfg
from bencher.regression import RegressionReport, RegressionResult
from bencher.report_export import _metric_precision, _precision_line


def _make_bench() -> Bench:
    return Bench("test_export", ExampleBenchCfg())


def _collect(offset: float = 0.0, result_vars=None):
    """Collect a deterministic theta sweep of out_sin at a constant offset."""
    if result_vars is None:
        result_vars = [ExampleBenchCfg.param.out_sin]
    return _make_bench().collect(
        input_vars=[ExampleBenchCfg.param.theta],
        result_vars=result_vars,
        const_vars=[(ExampleBenchCfg.param.offset, offset)],
        run_cfg=BenchRunCfg(repeats=1),
        title=f"export_offset_{offset}",
    )


def _is_jsonable(obj) -> bool:
    """True if the object round-trips through strict JSON (no NaN/inf/numpy)."""
    try:
        json.loads(json.dumps(obj, allow_nan=False))
    except (ValueError, TypeError):
        return False
    return True


class TestResultToDict(unittest.TestCase):
    def test_schema_and_metrics(self):
        res = _collect()
        data = result_to_dict(res)
        assert data["schema_version"] == 1
        assert data["bench_name"] == "test_export"
        assert not data["over_time"]
        names = {m["variable"] for m in data["metrics"]}
        assert "out_sin" in names
        out_sin = next(m for m in data["metrics"] if m["variable"] == "out_sin")
        assert out_sin["units"] == "v"
        assert out_sin["direction"] == "minimize"

    def test_no_regressions_without_over_time(self):
        data = result_to_dict(_collect())
        assert not data["regressions"]["has_regressions"]
        assert data["regressions"]["results"] == []

    def test_output_is_strict_json(self):
        # The whole contract (including any zero-baseline percent -> None) must
        # be strict JSON: no NaN/inf tokens, no numpy scalars.
        assert _is_jsonable(result_to_dict(_collect()))

    def test_result_to_json_writes_file(self):
        res = _collect()
        with tempfile.TemporaryDirectory() as tmp:
            path = result_to_json(res, Path(tmp) / "sub" / "result.json")
            assert path.exists()
            loaded = json.loads(path.read_text(encoding="utf-8"))
            assert loaded["bench_name"] == "test_export"


class TestRegressionDataclassToDict(unittest.TestCase):
    def test_regression_result_to_dict_fields(self):
        r = RegressionResult(
            variable="latency",
            method="percentage",
            regressed=True,
            current_value=12.0,
            baseline_value=10.0,
            change_percent=20.0,
            threshold=10.0,
            direction="minimize",
            details="…",
            band_lower=9.0,
            band_upper=11.0,
        )
        d = r.to_dict()
        assert d["variable"] == "latency"
        assert d["regressed"]
        assert d["change_percent"] == 20.0
        assert d["band_lower"] == 9.0
        # Numpy replay arrays must never leak into the dict.
        assert "historical" not in d
        assert "current_samples" not in d

    def test_non_finite_becomes_none(self):
        r = RegressionResult(
            variable="x",
            method="percentage",
            regressed=False,
            current_value=1.0,
            baseline_value=0.0,
            change_percent=float("inf"),  # zero-baseline division
            threshold=10.0,
            direction="minimize",
            details="",
        )
        assert r.to_dict()["change_percent"] is None

    def test_oversized_int_becomes_none(self):
        # JSON ints are arbitrary-precision; float(10**400) raises OverflowError,
        # which must not escape to_dict.
        r = RegressionResult(
            variable="x",
            method="percentage",
            regressed=False,
            current_value=10**400,
            baseline_value=1.0,
            change_percent=0.0,
            threshold=10.0,
            direction="minimize",
            details="",
        )
        assert r.to_dict()["current_value"] is None

    def test_report_to_dict_parity_with_markdown(self):
        regressed = RegressionResult(
            "a", "percentage", True, 12.0, 10.0, 20.0, 10.0, "minimize", ""
        )
        passed = RegressionResult("b", "percentage", False, 10.0, 10.0, 0.0, 10.0, "minimize", "")
        report = RegressionReport(results=[regressed, passed])
        d = report.to_dict()
        assert d["has_regressions"]
        assert len(d["results"]) == 2
        # Every variable named in the markdown table appears in the dict.
        md = report.to_markdown()
        for r in report.results:
            assert r.variable in md
            assert r.variable in {x["variable"] for x in d["results"]}


class TestVerdictMethodUnits(unittest.TestCase):
    """_verdict must measure improvements in each method's own threshold units
    (percent / absolute delta / MAD band), driven by real detector output."""

    def test_delta_verdict_uses_absolute_units(self):
        from bencher.regression import detect_delta
        from bencher.report_export import _verdict
        from bencher.variables.results import OptDir

        hist = np.full(6, 10.0)
        # Improvement of 3 absolute units (-30%): below max_delta=5 -> unchanged,
        # even though |change_percent| (30) dwarfs the threshold number (5).
        small = detect_delta("m", hist, np.array([7.0]), max_delta=5.0, direction=OptDir.minimize)
        assert not small.regressed
        assert _verdict(small.to_dict()) == "unchanged"
        # Improvement of 6 absolute units clears max_delta=5 -> improved.
        big = detect_delta("m", hist, np.array([4.0]), max_delta=5.0, direction=OptDir.minimize)
        assert _verdict(big.to_dict()) == "improved"

    def test_adaptive_verdict_uses_mad_band(self):
        from bencher.regression import detect_adaptive
        from bencher.report_export import _verdict
        from bencher.variables.results import OptDir

        rng = np.random.default_rng(42)
        hist = 100.0 + rng.normal(0.0, 0.01, size=20)
        # A -1% move is tiny in percent terms but far outside the MAD band of a
        # near-noiseless history -> improved despite |change| < the sigma number.
        improved = detect_adaptive(
            "m", hist, np.array([99.0]), regression_mad=3.5, direction=OptDir.minimize
        )
        assert not improved.regressed
        assert abs(improved.change_percent) < improved.threshold
        assert _verdict(improved.to_dict()) == "improved"
        # A beneficial move inside a wide MAD band must not be called improved
        # just because |change_percent| exceeds the sigma threshold number.
        noisy = 100.0 + rng.normal(0.0, 10.0, size=20)
        inside = detect_adaptive(
            "m", noisy, np.array([95.0]), regression_mad=3.5, direction=OptDir.minimize
        )
        assert not inside.regressed
        d = inside.to_dict()
        assert d["band_upper"] >= 95.0
        assert d["band_lower"] <= 95.0
        assert _verdict(d) == "unchanged"

    def test_absolute_verdict_abstains(self):
        from bencher.regression import detect_absolute
        from bencher.report_export import _verdict
        from bencher.variables.results import OptDir

        res = detect_absolute("m", np.array([40.0]), limit=50.0, direction=OptDir.minimize)
        assert not res.regressed
        assert _verdict(res.to_dict()) == "unchanged"


class TestCompareResults(unittest.TestCase):
    def test_regression_detected(self):
        # offset shifts out_sin upward; direction=minimize => increase regresses.
        cmp = compare_results(_collect(offset=0.0), _collect(offset=0.2))
        out_sin = next(m for m in cmp["metrics"] if m["variable"] == "out_sin")
        assert out_sin["verdict"] == "regressed"
        assert out_sin["regressed"]
        assert out_sin["change_percent"] > 0
        assert cmp["summary"]["regressed"] == 1

    def test_improvement_detected(self):
        cmp = compare_results(_collect(offset=0.2), _collect(offset=0.0))
        out_sin = next(m for m in cmp["metrics"] if m["variable"] == "out_sin")
        assert out_sin["verdict"] == "improved"
        assert not out_sin["regressed"]
        assert cmp["summary"]["improved"] == 1

    def test_unchanged(self):
        cmp = compare_results(_collect(offset=0.1), _collect(offset=0.1))
        out_sin = next(m for m in cmp["metrics"] if m["variable"] == "out_sin")
        assert out_sin["verdict"] == "unchanged"
        assert cmp["summary"]["unchanged"] == 1

    def test_no_shared_metric_raises(self):
        base = _collect(result_vars=[ExampleBenchCfg.param.out_sin])
        cand = _collect(result_vars=[ExampleBenchCfg.param.out_cos])
        with pytest.raises(ValueError, match="share no comparable scalar result variables"):
            compare_results(base, cand)

    def test_comparison_is_strict_json(self):
        cmp = compare_results(_collect(offset=0.0), _collect(offset=0.2))
        assert _is_jsonable(cmp)

    def test_comparison_to_json_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = comparison_to_json(
                _collect(offset=0.0), _collect(offset=0.2), Path(tmp) / "cmp.json"
            )
            assert path.exists()
            loaded = json.loads(path.read_text(encoding="utf-8"))
            assert loaded["schema_version"] == 1
            assert "summary" in loaded


def _over_time_ds(rows, labels) -> xr.Dataset:
    """Build a synthetic (over_time, repeat) dataset for one metric."""
    return xr.Dataset(
        {"m": (("over_time", "repeat"), np.array(rows, dtype=float))},
        coords={"over_time": labels, "repeat": list(range(len(rows[0])))},
    )


class TestSeriesForVar(unittest.TestCase):
    def test_mean_std_n_per_event(self):
        ds = _over_time_ds([[1.0, 1.0], [2.0, 4.0]], ["t0", "t1"])
        series = series_for_var(ds, "m")
        assert [p["time_event"] for p in series] == ["t0", "t1"]
        assert [p["mean"] for p in series] == [1.0, 3.0]
        assert series[0]["std"] == 0.0  # [1,1]
        assert series[1]["std"] == 1.0  # population std of [2,4]
        assert [p["n"] for p in series] == [2, 2]

    def test_strips_embedded_newlines_from_labels(self):
        ds = _over_time_ds([[1.0, 1.0]], ["2026-06-10\n09:00 abc"])
        assert series_for_var(ds, "m")[0]["time_event"] == "2026-06-10 09:00 abc"

    def test_all_nan_event_is_none_with_zero_n(self):
        ds = _over_time_ds([[np.nan, np.nan], [2.0, 4.0]], ["t0", "t1"])
        series = series_for_var(ds, "m")
        assert series[0]["mean"] is None
        assert series[0]["std"] is None
        assert series[0]["n"] == 0
        assert series[1]["mean"] == 3.0

    def test_single_event(self):
        ds = _over_time_ds([[5.0, 5.0]], ["only"])
        series = series_for_var(ds, "m")
        assert len(series) == 1
        assert series[0]["mean"] == 5.0

    def test_series_is_strict_json(self):
        ds = _over_time_ds([[np.nan, np.nan], [2.0, 4.0]], ["t0", "t1"])
        assert _is_jsonable(series_for_var(ds, "m"))


class TestResultToDictSeries(unittest.TestCase):
    def _collect_over_time(self):
        run_cfg = BenchRunCfg()
        run_cfg.over_time = True
        run_cfg.repeats = 2
        run_cfg.auto_plot = False
        run_cfg.headless = True
        bench = Bench("test_series_e2e", ExampleBenchCfg(), run_cfg=run_cfg)
        kwargs = {
            "input_vars": [ExampleBenchCfg.param.theta],
            "result_vars": [ExampleBenchCfg.param.out_sin],
            "plot_callbacks": False,
        }
        bench.plot_sweep(**kwargs)
        bench.sample_cache = None
        return bench.plot_sweep(**kwargs)

    def test_include_series_attaches_series(self):
        res = self._collect_over_time()
        data = result_to_dict(res, include_series=True)
        out_sin = next(m for m in data["metrics"] if m["variable"] == "out_sin")
        assert "series" in out_sin
        assert len(out_sin["series"]) >= 1
        assert set(out_sin["series"][0]) == {"time_event", "mean", "std", "n"}
        assert _is_jsonable(data)

    def test_default_omits_series(self):
        # A non-over_time result: include_series is a graceful no-op, and the
        # default keeps the base contract free of a series key.
        res = _collect(offset=0.0)
        assert "series" not in result_to_dict(res)["metrics"][0]
        assert "series" not in result_to_dict(res, include_series=True)["metrics"][0]

    def test_result_to_json_include_series_strict_json(self):
        # The include_series flag must wire through result_to_json to
        # result_to_dict, and the file it writes must be strict JSON (no
        # NaN/Inf) that reads back with a series on at least one metric.
        res = self._collect_over_time()
        with tempfile.TemporaryDirectory() as tmp:
            path = result_to_json(res, Path(tmp) / "result.json", include_series=True)
            loaded = json.loads(path.read_text(encoding="utf-8"))
        assert _is_jsonable(loaded)
        assert any("series" in m for m in loaded["metrics"])


if __name__ == "__main__":
    unittest.main()


class _Noisy(ParametrizedSweep):
    """Each sample is ``normal(10, SIGMA)``: the noise in a cell is known."""

    SIGMA = 0.5
    rng = np.random.default_rng(0)

    x = FloatSweep(default=0, bounds=(0, 1), samples=3)
    y = ResultFloat()

    def benchmark(self):
        self.y = float(self.rng.normal(10.0, self.SIGMA))


def _collect_noisy(repeats: int):
    _Noisy.rng = np.random.default_rng(0)
    return Bench("test_precision", _Noisy()).collect(
        input_vars=["x"],
        result_vars=["y"],
        run_cfg=BenchRunCfg(repeats=repeats),
        title=f"precision_{repeats}",
    )


def test_result_dict_reports_precision():
    """Each cell's n, and the change in a cell that its noise hides, match the theory."""
    precision = result_to_dict(_collect_noisy(repeats=30))["metrics"][0]["precision"]
    assert precision["n_per_cell"] == 30
    assert precision["n_per_cell_max"] == 30
    assert precision["cells"] == 3
    assert precision["cells_not_judged"] == 0
    assert precision["missing_samples"] == 0
    # A rerun of this design with the same n: Welch t, df n - 1, Bonferroni over 3 cells.
    theory = t_ppf(1 - 0.05 / (2 * 3), 29) * _Noisy.SIGMA * math.sqrt(2 / 30)
    assert precision["median_ci_half_width"] == pytest.approx(theory, rel=0.2)
    assert precision["median_ci_half_width_percent"] == pytest.approx(
        100 * precision["median_ci_half_width"] / 10.0, rel=0.05
    )
    worst = precision["worst_cell"]
    assert set(worst["inputs"]) == {"x"}
    assert worst["n"] == 30
    assert worst["ci_half_width"] >= precision["median_ci_half_width"]
    assert _is_jsonable(precision)


def test_one_sample_per_cell_has_no_half_width():
    precision = result_to_dict(_collect_noisy(repeats=1))["metrics"][0]["precision"]
    assert precision["n_per_cell"] == 1
    assert precision["cells_not_judged"] == 3
    assert precision["median_ci_half_width"] is None
    assert precision["worst_cell"] is None


def test_sweep_prints_what_its_design_can_detect(caplog):
    with caplog.at_level(logging.INFO, logger="bencher.bencher"):
        _collect_noisy(repeats=30)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("y: ")]
    assert len(lines) == 1, caplog.text
    assert "30 samples per cell" in lines[0]
    # The half-width covers the noise between repeats in this run, not an offset
    # between runs, so the line must not claim more.
    assert "cannot be told from repeat noise" in lines[0]
    assert "repeat noise only, an offset between runs adds to this" in lines[0]
    assert re.search(r"±\d+(\.\d+)? ?%", lines[0]), lines[0]


def test_sweep_with_one_sample_per_cell_prints_no_number(caplog):
    with caplog.at_level(logging.INFO, logger="bencher.bencher"):
        _collect_noisy(repeats=1)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("y: ")]
    assert len(lines) == 1, caplog.text
    assert "cannot be judged" in lines[0]
    assert "±" not in lines[0]


def test_precision_of_a_zero_mean_metric_is_in_its_units():
    """No percent for a cell whose mean is 0; a cell with one sample is not judged."""
    values = np.array([[-1.0, 1.0, -1.0, 1.0], [2.0, np.nan, np.nan, np.nan]])
    da = xr.DataArray(values, dims=("x", "repeat"), coords={"x": [0.0, 1.0]})
    precision = _metric_precision(da)
    assert precision["cells"] == 2
    assert precision["cells_not_judged"] == 1
    assert precision["missing_samples"] == 3
    assert precision["median_ci_half_width_percent"] is None
    assert precision["worst_cell"]["inputs"] == {"x": 0.0}
    line = _precision_line("y", precision, "m")
    assert "1 to 4 samples per cell" in line
    assert f"±{precision['median_ci_half_width']:.3g} m" in line
    assert "1 cell with fewer than 2 samples is not judged" in line


def _cells(values) -> xr.DataArray:
    values = np.asarray(values, dtype=float)
    return xr.DataArray(values, dims=("x", "repeat"), coords={"x": np.arange(len(values)) * 1.0})


def test_precision_line_has_no_exponent():
    """A half-width of 76000 ns or 0.00001% reads as a plain number, not 7.6e+04."""
    big = _metric_precision(_cells([[-10000.0, 20000.0, 5000.0], [-10000.0, 20000.0, 5000.0]]))
    line = _precision_line("y", big, "ns")
    assert "±76000 ns" in line, line
    tight = _metric_precision(_cells([[1.0, 1 + 1e-9, 1 - 1e-9]] * 2))
    line = _precision_line("y", tight)
    assert "e-" not in line, line
    assert re.search(r"±0\.0000\d+%", line), line


def test_precision_line_of_one_cell_says_cell():
    line = _precision_line("y", _metric_precision(_cells([[9.0, 10.0, 11.0]])))
    assert "1 cell;" in line, line
    assert "Bonferroni over 1 cell;" in line, line
    assert "1 cells" not in line, line


def test_precision_of_a_mean_near_zero_is_in_its_units():
    """A mean of 1e-12 with a spread of 1 is zero within its noise: no percent of it."""
    precision = _metric_precision(
        _cells([[1 + 1e-12, -1 + 1e-12, 1 + 1e-12, -1 + 1e-12], [9.0, 10.0, 11.0, 10.0]])
    )
    assert precision["median_ci_half_width_percent"] is None
    line = _precision_line("y", precision, "m")
    assert "%" not in line.split(";")[1], line


def test_precision_finds_t_once_per_sample_count(monkeypatch):
    """A t quantile costs ~0.3 ms, so 10000 cells with one n must not take 10000 of them."""
    from bencher import change_stats

    calls = []

    def counted(p, df):
        calls.append(df)
        return t_ppf(p, df)

    monkeypatch.setattr(change_stats, "t_ppf", counted)
    change_stats._t.cache_clear()
    rng = np.random.default_rng(0)
    values = rng.normal(10.0, 1.0, (200, 5))
    values[0, 4] = np.nan
    precision = _metric_precision(_cells(values))
    assert precision["cells"] == 200
    assert sorted(calls) == [3, 4]


def test_sweep_with_info_logging_off_skips_precision(monkeypatch, caplog):
    from bencher import report_export

    def fail(_da):
        raise AssertionError("precision computed with INFO logging off")

    monkeypatch.setattr(report_export, "_metric_precision", fail)
    with caplog.at_level(logging.WARNING, logger="bencher.bencher"):
        _collect_noisy(repeats=3)


def test_precision_half_width_is_exact():
    """s = 1, n = 3, k = 3 cells: t(1 - 0.05/6, 2) * sqrt(2/3), t from scipy.stats.t.ppf.

    Pins the two-sided level, the Bonferroni count and the degrees of freedom: each one
    off moves the half-width by more than 10%, which the 20% tolerance of the sweep test
    lets through.
    """
    precision = _metric_precision(_cells([[9.0, 10.0, 11.0]] * 3))
    assert precision["median_ci_half_width"] == pytest.approx(6.245222263494576, rel=1e-9)
    assert precision["worst_cell"]["ci_half_width"] == pytest.approx(6.245222263494576, rel=1e-9)
    assert precision["median_ci_half_width_percent"] == pytest.approx(62.45222263494576, rel=1e-9)


def test_precision_of_huge_values_does_not_crash_the_line():
    """Samples near 1e200 overflow a plain std (x**2 = inf); the sweep must still log."""
    precision = _metric_precision(_cells([[1e200, 2e200, 3e200]] * 2))
    assert precision["median_ci_half_width"] is not None
    assert "cannot be told from repeat noise" in _precision_line("y", precision)


def test_precision_line_of_a_half_width_past_the_float_range_does_not_crash():
    """A spread near the float max gives a half-width of inf, which the dict holds as None."""
    precision = _metric_precision(_cells([[1e307, -1e307]] * 2))
    assert precision["median_ci_half_width"] is None
    assert precision["worst_cell"]["ci_half_width"] is None
    line = _precision_line("y", precision, "s")
    assert "cannot be told from repeat noise" in line
    assert "±inf s" in line


def test_precision_line_keeps_one_unit_form():
    """Few and many repeats give the same form: the half-width in the units, then the percent.

    At 3 repeats a wide interval can hold 0, so there is no percent; the line must not
    switch from ms to % as repeats grow. It says the number is for the median cell and
    that a change of that size is found only about half the time.
    """
    rng = np.random.default_rng(3)
    few = _precision_line("y", _metric_precision(_cells(rng.normal(1.0, 1.0, (4, 3)))), "ms")
    many = _precision_line("y", _metric_precision(_cells(rng.normal(10.0, 1.0, (4, 30)))), "ms")
    for line in (few, many):
        assert re.search(r"median cell a change under about ±[\d.]+ ms", line), line
        assert "plan for about twice that" in line, line
    assert re.search(r"±[\d.]+ ms or ±[\d.]+%", many), many


def test_precision_line_writes_the_worst_cell_like_every_cell_label():
    from bencher.verdict import _cell_label

    precision = _metric_precision(_cells([[9.0, 10.0, 11.0], [1.0, 5.0, 9.0]]))
    assert precision["worst_cell"]["inputs"] == {"x": 1.0}
    line = _precision_line("y", precision)
    assert f"at {_cell_label({'x': 1.0})};" in line, line
    assert "at x=1;" in line, line


def test_precision_counts_missing_samples_only_in_measured_cells():
    """A cell that this run did not measure is padding: its NaN are no missing samples."""
    values = np.array(
        [[1.0, 2.0, np.nan], [3.0, 4.0, 5.0], [np.nan, np.nan, np.nan]]  # last: not run
    )
    da = xr.DataArray(values, dims=("x", "repeat"), coords={"x": [0.0, 1.0, 2.0]})
    precision = _metric_precision(da)
    assert precision is not None
    assert precision["cells"] == 2
    assert precision["missing_samples"] == 1
    assert "failed_samples" not in precision
    # The level is a constant of the package, not a property of this result.
    assert "family_alpha" not in precision
