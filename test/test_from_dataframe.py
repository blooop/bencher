"""BenchResult.from_dataframe: a table of samples measured outside bencher."""

import importlib.util
import json
import random

import numpy as np
import pandas as pd
import pytest
import xarray as xr

import bencher as bn
from bencher.report_export import compare_results, result_to_dict

POINTS = [
    {"inflation": 0.3, "speed": 0.5},
    {"inflation": 0.7, "speed": 0.2},
    {"inflation": 0.15, "speed": 0.9},
]


def _time_var(claim=None):
    rv = bn.ResultFloat(units="s", direction=bn.OptDir.minimize, claim=claim)
    rv.name = "time"  # a result var made outside a class has no name until you set one
    return rv


def _table(shift=0.0, n=20, short=0, seed=0):
    """3 points x n rows; the first point is *shift* slower; the last has *short* rows fewer."""
    rng = random.Random(seed)  # noqa: S311
    rows = []
    for p in POINTS:
        rows_here = n - (short if p is POINTS[2] else 0)
        for _ in range(rows_here):
            base = 1.0 + p["inflation"] * 2 + p["speed"]
            bump = shift if p is POINTS[0] else 0.0
            rows.append({**p, "time": base * (1 + bump) + rng.gauss(0, 0.01)})
    return pd.DataFrame(rows)


def _import(df, **kwargs):
    kwargs.setdefault("result_vars", [_time_var()])
    return bn.BenchResult.from_dataframe(df, input_vars=["inflation", "speed"], **kwargs)


def test_round_trip_through_compare():
    base = _import(_table(0.0, seed=0))
    cand = _import(_table(0.10, seed=1))
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert metric["change"]["n"] == 3  # the three points pair by their inputs
    mean_time = 1.0 + 0.3 * 2 + 0.5
    assert metric["change"]["mean_diff"] == pytest.approx(0.10 * mean_time / 3, abs=0.01)
    ds = cand.to_xarray()
    assert ds["time"].dims == ("point", "repeat")
    assert list(ds["inflation"].values) == [0.3, 0.7, 0.15]
    assert list(ds["speed"].values) == [0.5, 0.2, 0.9]


def test_unequal_repeat_counts_pad_with_nan_and_claims_count_real_samples():
    res = _import(_table(n=20, short=5), result_vars=[_time_var(claim="< 5")])
    ds = res.to_xarray()
    assert ds.sizes["repeat"] == 20
    assert int(np.isnan(ds["time"].values).sum()) == 5
    (metric,) = result_to_dict(res)["metrics"]
    assert metric["claim"]["holds"] is True
    assert metric["claim"]["samples"] == 55


def test_to_pandas_gives_back_the_table():
    df = _table(n=4)
    got = _import(df).to_pandas()
    got = got[["inflation", "speed", "time"]].sort_values(["inflation", "speed", "time"])
    want = df.sort_values(["inflation", "speed", "time"])
    pd.testing.assert_frame_equal(got.reset_index(drop=True), want.reset_index(drop=True))


class Grid(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0), samples=3)
    y = bn.ResultFloat(units="m")

    def benchmark(self):
        self.y = self.x * 2


def test_to_pandas_of_a_grid_sweep():
    res = (
        Grid()
        .to_bench(bn.BenchRunCfg(auto_plot=False, repeats=2))
        .plot_sweep("grid", input_vars=["x"], result_vars=["y"])
    )
    df = res.to_pandas()
    assert len(df) == 6
    assert (df["y"] == df["x"] * 2).all()


def test_an_imported_grid_against_its_grid_sweep_is_not_comparable():
    res = (
        Grid()
        .to_bench(bn.BenchRunCfg(auto_plot=False, repeats=2))
        .plot_sweep("grid", input_vars=["x"], result_vars=["y"])
    )
    imported = bn.BenchResult.from_dataframe(res.to_pandas(), input_vars=["x"], result_vars=["y"])
    (metric,) = compare_results(res, imported)["metrics"]
    assert metric["verdict"] == "not comparable"
    assert "points list" in metric["reason"]


def test_save_load_and_json(tmp_path):
    res = _import(_table(n=5), result_vars=[_time_var(claim="< 5")])
    loaded = bn.load_result(bn.save_result(res, tmp_path / "imported.pkl"))
    xr.testing.assert_identical(loaded.to_xarray(), res.to_xarray())
    bn.result_to_json(res, tmp_path / "imported.json")
    data = json.loads((tmp_path / "imported.json").read_text())
    assert data["metrics"][0]["claim"]["holds"] is True


def test_report_accepts_an_imported_result(tmp_path):
    pytest.importorskip("panel")
    res = _import(_table(n=3))
    report = bn.BenchReport()
    report.append_result(res)
    out = report.save(directory=tmp_path, filename="imported.html", in_html_folder=False)
    assert out.exists()


def test_numpy_keys_give_the_same_labels_as_python_scalars():
    df = _table(n=2)  # groupby gives numpy float64 keys
    res = _import(df)
    direct = bn.PointsSweep(POINTS)
    assert [str(p) for p in res.bench_cfg.input_vars[0].values()] == [
        str(p) for p in direct.values()
    ]


def test_a_string_result_name_becomes_a_result_float():
    res = _import(_table(n=2), result_vars=["time"])
    (rv,) = res.bench_cfg.result_vars
    assert isinstance(rv, bn.ResultFloat)
    assert rv.name == "time"


def test_rows_with_equal_inputs_become_repeats_in_row_order():
    df = pd.DataFrame({"inflation": [0.1, 0.2, 0.1], "speed": [1, 1, 1], "time": [1.0, 2.0, 3.0]})
    ds = _import(df).to_xarray()
    np.testing.assert_array_equal(ds["time"].values, [[1.0, 3.0], [2.0, np.nan]])


@pytest.mark.parametrize(
    ("df", "result_vars", "match"),
    [
        (pd.DataFrame({"inflation": [0.1], "time": [1.0]}), ["time"], "speed"),
        (pd.DataFrame({"inflation": [0.1], "speed": [1.0]}), ["time"], "time"),
        (pd.DataFrame({"inflation": [], "speed": [], "time": []}), ["time"], "no rows"),
        (
            pd.DataFrame({"inflation": [0.1], "speed": [1.0], "time": ["slow"]}),
            ["time"],
            "time",
        ),
        (
            pd.DataFrame({"inflation": [np.nan], "speed": [1.0], "time": [1.0]}),
            ["time"],
            "inflation",
        ),
    ],
)
def test_bad_tables_raise_and_name_the_column(df, result_vars, match):
    with pytest.raises(ValueError, match=match):
        _import(df, result_vars=result_vars)


def test_auto_plots_do_not_raise():
    if importlib.util.find_spec("panel") is None:
        pytest.skip("plotting is not installed")
    assert _import(_table(n=3)).to_auto_plots() is not None


def test_the_result_units_reach_the_dataset_as_in_a_real_sweep():
    da = _import(_table(n=2)).to_xarray()["time"]
    assert da.attrs["units"] == "s"
    assert da.attrs["long_name"] == "time"


@pytest.mark.parametrize(
    ("input_vars", "result_vars", "match"),
    [
        (["repeat"], ["time"], "repeat"),  # to_pandas() raised: repeat was dim and coord
        (["over_time"], ["time"], "over_time"),
        (["inflation"], ["inflation"], "inflation"),  # was a RuntimeError on dims
        (["inflation"], ["repeat"], "repeat"),
    ],
)
def test_a_column_name_that_clashes_raises_and_names_it(input_vars, result_vars, match):
    df = pd.DataFrame({"inflation": [0.1, 0.2], "repeat": [1, 2], "over_time": [1, 2]})
    df["time"] = [1.0, 2.0]
    with pytest.raises(ValueError, match=match):
        bn.BenchResult.from_dataframe(df, input_vars=input_vars, result_vars=result_vars)


@pytest.mark.parametrize(
    "make", [bn.ResultString, bn.ResultImage, lambda: bn.ResultVec(3), bn.FloatSweep]
)
def test_a_result_var_that_is_not_a_scalar_number_raises(make):
    rv = make()
    rv.name = "time"  # was: object array of floats, or a KeyError deep in the builder
    with pytest.raises(TypeError, match="time"):
        _import(_table(n=2), result_vars=[rv])


def test_a_result_bool_is_accepted():
    rv = bn.ResultBool()
    rv.name = "time"
    df = pd.DataFrame({"inflation": [0.1, 0.2], "speed": [1, 1], "time": [1.0, 0.0]})
    assert _import(df, result_vars=[rv]).to_xarray()["time"].dtype == np.float64


def test_a_result_bool_accepts_a_column_of_bools():
    rv = bn.ResultBool()
    rv.name = "passed"
    df = pd.DataFrame({"inflation": [0.1, 0.2], "speed": [1, 1], "passed": [True, False]})
    res = _import(df, result_vars=[rv])
    assert res.to_xarray()["passed"].values.tolist() == [[1.0], [0.0]]


def test_a_result_float_still_rejects_a_column_of_bools():
    df = pd.DataFrame({"inflation": [0.1, 0.2], "speed": [1, 1], "time": [True, False]})
    with pytest.raises(ValueError, match="time"):
        _import(df)


class Tyre(bn.ParametrizedSweep):
    inflation = bn.FloatSweep(default=0.3, bounds=(0.0, 1.0))
    surface = bn.StringSweep(["dry", "wet"])
    time = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    def benchmark(self):
        self.time = 1.0 + self.inflation + (0.5 if self.surface == "wet" else 0.0)


def test_an_imported_table_pairs_with_a_real_points_sweep_in_compare():
    points = [{"inflation": 0.3, "surface": "wet"}, {"inflation": 0.7, "surface": "dry"}]
    real = (
        Tyre()
        .to_bench(bn.BenchRunCfg(auto_plot=False, repeats=3, cache_results=False))
        .plot_sweep("real", input_vars=[bn.PointsSweep(points)], result_vars=["time"])
    )
    df = real.to_pandas()
    df["time"] = df["time"] * 1.1
    imported = bn.BenchResult.from_dataframe(
        df, input_vars=["inflation", "surface"], result_vars=[Tyre.param.time]
    )
    assert list(imported.to_xarray()["point"].values) == list(real.to_xarray()["point"].values)
    (metric,) = compare_results(real, imported)["metrics"]
    assert metric["change"]["n"] == 2
    assert metric["change_percent"] == pytest.approx(10.0)


def test_a_table_imported_with_its_inputs_in_another_order_pairs_every_point():
    """The label sorts the inputs by name, so input_vars order does not matter."""
    points = [{"inflation": 0.3, "surface": "wet"}, {"inflation": 0.7, "surface": "dry"}]
    real = (
        Tyre()
        .to_bench(bn.BenchRunCfg(auto_plot=False, repeats=3, cache_results=False))
        .plot_sweep("real", input_vars=[bn.PointsSweep(points)], result_vars=["time"])
    )
    imported = bn.BenchResult.from_dataframe(
        real.to_pandas(), input_vars=["surface", "inflation"], result_vars=[Tyre.param.time]
    )
    assert list(imported.to_xarray()["point"].values) == list(real.to_xarray()["point"].values)
    (metric,) = compare_results(real, imported)["metrics"]
    assert metric["change"]["n"] == len(points)
    assert "points" not in compare_results(real, imported)["unpaired"]


class Studded(bn.ParametrizedSweep):
    inflation = bn.FloatSweep(default=0.3, bounds=(0.0, 1.0))
    studded = bn.BoolSweep()
    time = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    def benchmark(self):
        self.time = 1.0 + self.inflation + (0.2 if self.studded else 0.0)


def test_a_bool_input_round_trips_through_to_pandas_and_pairs_every_point():
    """A bool input came back from to_pandas() as 'True'/'False', so the imported
    label read studded='True' and compare paired no point."""
    points = [{"inflation": 0.3, "studded": True}, {"inflation": 0.3, "studded": False}]
    real = (
        Studded()
        .to_bench(bn.BenchRunCfg(auto_plot=False, repeats=3, cache_results=False))
        .plot_sweep("real", input_vars=[bn.PointsSweep(points)], result_vars=["time"])
    )
    imported = bn.BenchResult.from_dataframe(
        real.to_pandas(), input_vars=["inflation", "studded"], result_vars=[Studded.param.time]
    )
    assert list(imported.to_xarray()["point"].values) == [
        "inflation=0.3, studded=True",
        "inflation=0.3, studded=False",
    ]
    comparison = compare_results(real, imported)
    (metric,) = comparison["metrics"]
    assert metric["change"]["n"] == len(points)
    assert "points" not in comparison["unpaired"]
