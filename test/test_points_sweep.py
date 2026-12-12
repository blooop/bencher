"""PointsSweep: a sweep over points that the caller chooses."""

import pickle
import random
import re
import textwrap
import uuid
from enum import Enum, IntEnum, auto
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
import xarray as xr

import bencher as bn
from bencher.evidence import evidence_markdown, unpaired_warnings
from bencher.report_export import compare_results, result_to_dict
from bencher.variables.inputs import _point_keys
from bencher.variables.sweep_base import hash_sha1


class TwoInputs(bn.ParametrizedSweep):
    a = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0), units="m")
    b = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    mode = bn.StringSweep(["x", "y"])
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    calls: ClassVar[list] = []

    def benchmark(self):
        TwoInputs.calls.append((self.a, self.b, self.mode))
        self.cost = self.a * 10 + self.b + (0.5 if self.mode == "y" else 0.0)


POINTS = [{"a": 0.1, "b": 0.2}, {"a": 0.3, "b": 0.4}, {"a": 0.5, "b": 0.6}]


def _bench(**run_kwargs):
    run_kwargs.setdefault("auto_plot", False)
    return TwoInputs().to_bench(bn.BenchRunCfg(**run_kwargs))


def test_worker_gets_real_inputs_and_dataset_has_coords():
    TwoInputs.calls.clear()
    res = _bench(repeats=2).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    assert sorted(set(TwoInputs.calls)) == [(0.1, 0.2, "x"), (0.3, 0.4, "x"), (0.5, 0.6, "x")]
    assert len(TwoInputs.calls) == 6
    ds = res.to_xarray()
    assert dict(ds.sizes) == {"point": 3, "repeat": 2}
    assert ds["a"].dims == ("point",)
    assert list(ds["a"].values) == [0.1, 0.3, 0.5]
    assert list(ds["b"].values) == [0.2, 0.4, 0.6]
    assert ds["a"].attrs.get("units") == "m"
    assert list(ds["point"].values) == ["a=0.1, b=0.2", "a=0.3, b=0.4", "a=0.5, b=0.6"]
    assert ds["cost"].sel(point="a=0.3, b=0.4").values.tolist() == [3.4, 3.4]


def _cache_bench(tag, **run_kwargs):
    run_kwargs.setdefault("repeats", 2)
    return _bench(cache_samples=True, run_tag=tag, **run_kwargs)


def test_defaults_do_not_override_a_point_and_other_constants_still_apply():
    TwoInputs.calls.clear()
    _bench().plot_sweep(
        "pts",
        input_vars=[bn.PointsSweep(POINTS[:2])],
        result_vars=["cost"],
        const_vars={"mode": "y"},
    )
    assert TwoInputs.calls == [(0.1, 0.2, "y"), (0.3, 0.4, "y")]


def test_worker_defaults_of_point_keys_are_dropped_without_const_vars():
    TwoInputs.calls.clear()
    res = _bench().plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS[:2])], result_vars=["cost"])
    assert TwoInputs.calls == [(0.1, 0.2, "x"), (0.3, 0.4, "x")]
    assert res.to_xarray()["cost"].values.ravel().tolist() == pytest.approx([1.2, 3.4])


def test_a_point_key_in_explicit_const_vars_raises():
    with pytest.raises(ValueError, match="'a' is in const_vars"):
        _bench().plot_sweep(
            "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"], const_vars={"a": 0.9}
        )


def test_sample_cache_is_keyed_on_real_inputs():
    tag = f"points-{uuid.uuid4().hex}"
    TwoInputs.calls.clear()
    first = _cache_bench(tag, clear_sample_cache=True).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    assert len(TwoInputs.calls) == 6
    TwoInputs.calls.clear()
    second_list = [POINTS[2], {"a": 0.9, "b": 0.9}, POINTS[0]]
    second = _cache_bench(tag).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(second_list)], result_vars=["cost"]
    )
    # Only the new point runs; the two shared points come from the cache.
    assert TwoInputs.calls == [(0.9, 0.9, "x")] * 2
    label = "a=0.5, b=0.6"
    assert (
        first.to_xarray()["cost"].sel(point=label).values.tolist()
        == second.to_xarray()["cost"].sel(point=label).values.tolist()
    )
    # A grid of Python scalars over the same real inputs reuses the entries.
    TwoInputs.calls.clear()
    _cache_bench(tag).plot_sweep(
        "grid", input_vars=[bn.sweep("a", [0.1]), bn.sweep("b", [0.2])], result_vars=["cost"]
    )
    assert TwoInputs.calls == []


def test_a_float_sweep_grid_shares_cache_entries_with_a_points_sweep():
    # The grid gives the worker np.float64; the sample-cache key turns a numpy scalar
    # into its Python twin, so np.float64(0.5) and 0.5 are one key.
    tag = f"points-{uuid.uuid4().hex}"
    TwoInputs.calls.clear()
    _cache_bench(tag, clear_sample_cache=True, repeats=1).plot_sweep(
        "grid", input_vars=[TwoInputs.param.a.with_samples(3)], result_vars=["cost"]
    )
    assert [c[0] for c in TwoInputs.calls] == [0.0, 0.5, 1.0]
    assert type(TwoInputs.calls[1][0]) is np.float64
    TwoInputs.calls.clear()
    res = _cache_bench(tag, repeats=1).plot_sweep(
        "pts",
        input_vars=[bn.PointsSweep([{"a": 0.5}, {"a": 1.0}, {"a": 0.25}])],
        result_vars=["cost"],
    )
    # Only the point that is not on the grid runs.
    assert TwoInputs.calls == [(0.25, 0.0, "x")]
    assert res.to_xarray()["cost"].values.ravel().tolist() == [5.0, 10.0, 2.5]


class Level(IntEnum):
    low = 1


class Colour(Enum):
    red = "r"
    blue = "b"


class AllKinds(bn.ParametrizedSweep):
    f = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    i = bn.IntSweep(default=0, bounds=(0, 2))
    flag = bn.BoolSweep()
    colour = bn.EnumSweep(Colour)
    mode = bn.StringSweep(["x", "y"])
    out = bn.ResultFloat()

    calls: ClassVar[list] = []

    def benchmark(self):
        AllKinds.calls.append((self.f, self.i, self.flag, self.colour, self.mode))
        self.out = self.f + self.i


def test_a_grid_of_every_sweep_kind_shares_cache_entries_with_a_points_sweep():
    tag = f"points-{uuid.uuid4().hex}"

    def run_cfg(**kwargs):
        return bn.BenchRunCfg(auto_plot=False, cache_samples=True, run_tag=tag, **kwargs)

    AllKinds.calls.clear()
    AllKinds().to_bench(run_cfg(clear_sample_cache=True)).plot_sweep(
        "grid",
        input_vars=[AllKinds.param.f.with_samples(2), "i", "flag", "colour", "mode"],
        result_vars=["out"],
    )
    assert len(AllKinds.calls) == 2 * 3 * 2 * 2 * 2
    on_grid = [
        {"f": 1.0, "i": 2, "flag": False, "colour": Colour.blue, "mode": "y"},
        {"f": 0.0, "i": 1, "flag": True, "colour": Colour.red, "mode": "x"},
    ]
    off_grid = {"f": 0.5, "i": 1, "flag": True, "colour": Colour.red, "mode": "x"}
    AllKinds.calls.clear()
    AllKinds().to_bench(run_cfg()).plot_sweep(
        "pts", input_vars=[bn.PointsSweep([*on_grid, off_grid])], result_vars=["out"]
    )
    assert AllKinds.calls == [(0.5, 1, True, Colour.red, "x")]


def test_numpy_scalars_give_the_same_label_and_cache_key():
    plain = bn.PointsSweep([{"a": 0.1, "b": 2, "mode": "x", "flag": True}])
    numpy = bn.PointsSweep(
        [{"a": np.float64(0.1), "b": np.int64(2), "mode": np.str_("x"), "flag": np.bool_(True)}]
    )
    p, q = plain.values()[0], numpy.values()[0]
    assert str(p) == str(q) == "a=0.1, b=2, flag=True, mode='x'"
    assert type(q.inputs["a"]) is float
    assert type(q.inputs["b"]) is int
    assert hash_sha1(p.inputs) == hash_sha1(q.inputs)
    assert plain.hash_persistent() == numpy.hash_persistent()


@pytest.mark.parametrize(
    "points",
    [
        [{"m": "1"}, {"m": 1}],
        [{"m": "True"}, {"m": True}],
        [{"a": "x, b=1", "b": "2"}, {"a": "x", "b": "1, b=2"}],
    ],
)
def test_points_that_differ_get_different_labels(points):
    ps = bn.PointsSweep(points)
    labels = [str(v) for v in ps.values()]
    assert len(set(labels)) == len(points)


def test_an_int_enum_and_an_int_of_the_same_value_get_different_labels():
    ps = bn.PointsSweep([{"m": Level.low}, {"m": 1}, {"m": Colour.red}])
    assert [str(v) for v in ps.values()] == ["m=Level.low", "m=1", "m=Colour.red"]


def test_two_nan_points_are_duplicates():
    with pytest.raises(ValueError, match="duplicate"):
        bn.PointsSweep([{"a": float("nan")}, {"a": float("nan")}])


def test_key_order_of_a_point_does_not_change_its_label():
    ps = bn.PointsSweep([{"a": 0.1, "b": 0.2}, {"b": 0.4, "a": 0.3}])
    assert [str(v) for v in ps.values()] == ["a=0.1, b=0.2", "a=0.3, b=0.4"]


def test_the_label_and_sweep_hash_do_not_depend_on_the_key_order_of_the_first_point():
    """The label is the key that compare, history and regression detection pair points
    on, so two sweeps of the same points must give the same labels and the same hash
    whatever key order the caller wrote. The real inputs keep the caller's order."""
    ab = bn.PointsSweep([{"a": 0.1, "b": 0.2}, {"a": 0.3, "b": 0.4}])
    ba = bn.PointsSweep([{"b": 0.2, "a": 0.1}, {"b": 0.4, "a": 0.3}])
    assert [str(v) for v in ba.values()] == ["a=0.1, b=0.2", "a=0.3, b=0.4"]
    assert [str(v) for v in ab.values()] == [str(v) for v in ba.values()]
    assert ab.hash_persistent() == ba.hash_persistent()
    assert _point_keys(ba) == ["b", "a"]
    assert list(ba.values()[0].inputs) == ["b", "a"]


def test_a_key_order_swap_pairs_every_point_in_compare():
    random.seed(3)
    base = _shifted(POINTS, 0.0)
    cand = _shifted([{"b": p["b"], "a": p["a"]} for p in POINTS], 0.0)
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert metric["change"]["n"] == len(POINTS)


@pytest.mark.parametrize(
    ("points", "error", "match"),
    [
        ([], ValueError, "at least one point"),
        ([{"a": 0.1}, {"a": 0.1}], ValueError, "duplicate"),
        ([{"a": 0.1}, {"b": 0.1}], ValueError, "same keys"),
        ([{"a": [1, 2]}], TypeError, "must be a scalar"),
        ({"a": 0.1}, TypeError, "list of dicts"),
        ([{"point": 1}], ValueError, "sweep name"),
        ([{"a": 0.1}, 5], TypeError, "non-empty dict of inputs, got 5"),
        ([{}], TypeError, r"non-empty dict of inputs, got \{\}"),
    ],
)
def test_bad_points_raise(points, error, match):
    with pytest.raises(error, match=match):
        bn.PointsSweep(points)


def test_a_non_str_key_raises_a_type_error_that_names_it():
    with pytest.raises(TypeError, match="key 1 "):
        bn.PointsSweep([{1: 0.5}])


def test_unknown_key_raises():
    with pytest.raises(ValueError, match="'nope' is not an input of TwoInputs"):
        _bench().plot_sweep(
            "pts", input_vars=[bn.PointsSweep([{"a": 0.1, "nope": 1}])], result_vars=["cost"]
        )


def _two_inputs_fn(cfg):
    return {"cost": cfg.a + cfg.b}


def _fn_bench():
    return bn.Bench("fn", _two_inputs_fn, TwoInputs, run_cfg=bn.BenchRunCfg(auto_plot=False))


def test_function_worker_takes_units_from_its_input_cfg():
    res = _fn_bench().plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=[TwoInputs.param.cost]
    )
    assert res.to_xarray()["a"].attrs.get("units") == "m"


def test_function_worker_unknown_key_raises():
    with pytest.raises(ValueError, match="'nope' is not an input of TwoInputs"):
        _fn_bench().plot_sweep(
            "pts",
            input_vars=[bn.PointsSweep([{"a": 0.1, "nope": 1}])],
            result_vars=[TwoInputs.param.cost],
        )


def test_key_that_is_also_an_input_variable_raises():
    with pytest.raises(ValueError, match="'a' is also an input variable"):
        _bench().plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS), "a"], result_vars=["cost"])


def test_key_in_two_points_sweeps_raises():
    with pytest.raises(ValueError, match="set by two points sweeps"):
        _bench().plot_sweep(
            "pts",
            input_vars=[
                bn.PointsSweep([{"a": 0.1}]),
                bn.PointsSweep([{"a": 0.2, "b": 0.1}], name="other"),
            ],
            result_vars=["cost"],
        )


def test_a_name_that_is_a_worker_input_raises():
    with pytest.raises(ValueError, match="name 'mode' is also an input of TwoInputs"):
        _bench().plot_sweep(
            "pts",
            input_vars=[bn.PointsSweep([{"a": 0.1}, {"a": 0.3}], name="mode")],
            result_vars=["cost"],
            const_vars={"mode": "y"},
        )


def test_a_name_that_is_not_a_worker_input_runs():
    TwoInputs.calls.clear()
    _bench().plot_sweep(
        "pts",
        input_vars=[bn.PointsSweep([{"a": 0.1}, {"a": 0.3}], name="case")],
        result_vars=["cost"],
        const_vars={"mode": "y"},
    )
    assert TwoInputs.calls == [(0.1, 0.0, "y"), (0.3, 0.0, "y")]


def test_points_times_a_grid_dim():
    TwoInputs.calls.clear()
    res = _bench().plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS), "mode"], result_vars=["cost"]
    )
    ds = res.to_xarray()
    assert dict(ds.sizes) == {"point": 3, "mode": 2, "repeat": 1}
    assert ds["cost"].sel(point="a=0.1, b=0.2", mode="y").item() == pytest.approx(1.7)
    assert len(TwoInputs.calls) == 6


def test_samples_per_var_and_subsampling_do_not_thin_points():
    for kw in ({"samples_per_var": 1}, {"subsampling_divisions": 1}):
        res = _bench(**kw).plot_sweep(
            "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
        )
        assert res.to_xarray().sizes["point"] == 3, kw


def test_hash_persistent_differs_for_two_lists():
    assert bn.PointsSweep(POINTS).hash_persistent() != bn.PointsSweep(POINTS[:2]).hash_persistent()
    same_count = [*POINTS[:2], {"a": 0.5, "b": 0.7}]
    assert bn.PointsSweep(POINTS).hash_persistent() != bn.PointsSweep(same_count).hash_persistent()


def test_over_time_with_the_same_list_keeps_point_coords():
    tag = f"points-hist-{uuid.uuid4().hex}"
    for i in range(3):
        res = _bench(over_time=True, clear_history=(i == 0), run_tag=tag).plot_sweep(
            "hist",
            input_vars=[bn.PointsSweep(POINTS)],
            result_vars=["cost"],
            time_src=f"ev{i}",
        )
    ds = res.to_xarray()
    assert ds.sizes["over_time"] == 3
    assert ds["a"].dims == ("point",)
    assert list(ds["a"].values) == [0.1, 0.3, 0.5]


def test_history_pairs_points_whose_keys_come_in_another_order():
    tag = f"points-hist-{uuid.uuid4().hex}"
    orders = [POINTS, [{"b": p["b"], "a": p["a"]} for p in POINTS]]
    for i, points in enumerate(orders):
        res = _bench(over_time=True, clear_history=(i == 0), run_tag=tag).plot_sweep(
            "hist",
            input_vars=[bn.PointsSweep(points)],
            result_vars=["cost"],
            time_src=f"ev{i}",
        )
    ds = res.to_xarray()
    assert ds.sizes == {"point": 3, "over_time": 2, "repeat": 1}
    assert not np.isnan(ds["cost"].values).any()


class Shifted(bn.ParametrizedSweep):
    a = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    b = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize, claim="< 100")

    shift = 0.0

    def benchmark(self):
        bump = Shifted.shift if self.a == 0.3 else 0.0
        self.cost = 1.0 + self.a + self.b + bump + 0.01 * random.gauss(0, 1)


def _shifted(points, shift):
    Shifted.shift = shift
    bench = Shifted().to_bench(bn.BenchRunCfg(repeats=10, auto_plot=False))
    return bench.plot_sweep("cmp", input_vars=[bn.PointsSweep(points)], result_vars=["cost"])


def test_compare_pairs_points_by_inputs_and_lists_the_left_out_points():
    random.seed(1)
    base = _shifted(POINTS, 0.0)
    cand = _shifted([POINTS[1], POINTS[0], {"a": 0.9, "b": 0.9}], 0.5)
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    # The change is paired over the two points that both sides measured.
    assert metric["change"]["method"] == "paired_bootstrap"
    assert metric["change"]["n"] == 2
    assert metric["change"]["mean_diff"] == pytest.approx(0.25, abs=0.02)
    md = evidence_markdown(base, cand, comparison=comparison)
    rows = {line.split(" | ")[0].strip("| "): line for line in md.splitlines() if "| a=" in line}
    assert set(rows) == {"a=0.1, b=0.2", "a=0.3, b=0.4"}
    assert "Left out: point=a=0.5, b=0.6 (before only); point=a=0.9, b=0.9 (after only)." in md


def test_compare_of_other_points_lists_is_not_a_regression():
    # The shared point a=0.1 does not change; only the other point differs.
    base = _shifted([POINTS[0], POINTS[1]], 0.0)
    cand = _shifted([POINTS[0], POINTS[2]], 0.0)
    comparison = compare_results(base, cand)
    (metric,) = comparison["metrics"]
    assert metric["verdict"] == "unchanged"
    assert metric["change_percent"] == pytest.approx(0.0, abs=5.0)
    assert comparison["unpaired"]["points"] == {
        "baseline_only": ["a=0.3, b=0.4"],
        "candidate_only": ["a=0.5, b=0.6"],
    }
    assert unpaired_warnings(comparison) == [
        "point `a=0.3, b=0.4` is only in the baseline, so the verdict leaves it out",
        "point `a=0.5, b=0.6` is only in the candidate, so the verdict leaves it out",
    ]


def test_compare_of_other_points_lists_keeps_a_real_change_on_a_shared_point():
    base = _shifted([POINTS[1], POINTS[0]], 0.0)
    cand = _shifted([POINTS[1], POINTS[2]], 5.0)  # a=0.3 is 5 s slower
    (metric,) = compare_results(base, cand)["metrics"]
    assert metric["verdict"] == "regressed"


def test_compare_of_the_same_points_list_has_no_points_entry():
    comparison = compare_results(_shifted(POINTS, 0.0), _shifted(POINTS, 0.0))
    assert "points" not in comparison["unpaired"]


def test_claim_names_the_point():
    random.seed(2)
    res = _shifted(POINTS, 0.0)
    (metric,) = result_to_dict(res)["metrics"]
    claim = metric["claim"]
    assert claim["holds"] is True
    assert claim["worst_inputs"]["point"] == "a=0.5, b=0.6"


def test_save_and_load_round_trip(tmp_path):
    res = _shifted(POINTS, 0.0)
    path = bn.save_result(res, tmp_path / "pts.pkl")
    loaded = bn.load_result(path)
    xr.testing.assert_identical(loaded.to_xarray(), res.to_xarray())
    iv = loaded.bench_cfg.input_vars[0]
    assert isinstance(iv, bn.PointsSweep)
    assert iv.values()[0].inputs == POINTS[0]


def test_sweep_point_pickles_with_its_inputs():
    p = bn.PointsSweep(POINTS).values()[1]
    q = pickle.loads(pickle.dumps(p))
    assert q == p
    assert q.inputs == POINTS[1]


def test_multiprocessing_executor():
    res = _bench(repeats=2, executor=bn.Executors.MULTIPROCESSING).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    assert res.to_xarray()["cost"].sel(point="a=0.5, b=0.6").values.tolist() == [5.6, 5.6]


def test_optimize_refuses_a_points_sweep():
    pytest.importorskip("optuna")
    with pytest.raises(ValueError, match="not a search space"):
        _bench().optimize(input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"], n_trials=2)


def test_optimal_inputs_of_a_points_sweep_carry_the_real_inputs():
    res = _bench().plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    [(iv, best)] = res.get_optimal_inputs(TwoInputs.param.cost, keep_existing_consts=False)
    assert iv.name == "point"
    assert best.inputs == {"a": 0.1, "b": 0.2}


def test_sweep_sequential_refuses_a_points_sweep():
    with pytest.raises(ValueError, match="points sweep 'point'"):
        _bench().sweep_sequential(
            input_vars=[bn.PointsSweep(POINTS), TwoInputs.param.mode],
            result_vars=["cost"],
            optimise_var=TwoInputs.param.cost,
        )


def test_auto_plots_do_not_raise():
    pytest.importorskip("panel")
    res = _bench(repeats=2).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    assert res.to_auto_plots() is not None


def test_optuna_conversion_names_the_points_sweep():
    pytest.importorskip("optuna")
    res = _bench().plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    with pytest.raises(ValueError, match="points sweep 'point' cannot become an Optuna study"):
        res.bench_results_to_optuna_trials()


def test_optuna_plots_show_the_points_sweep_error():
    pytest.importorskip("optuna")
    pytest.importorskip("panel")
    res = _bench(repeats=2).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    text = res.to_optuna_plots()[0].object
    assert "cannot become an Optuna study" in text


def test_warm_start_seeds_a_study_from_a_points_result():
    pytest.importorskip("optuna")
    bench = _bench()
    bench.plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    opt = bench.optimize(input_vars=["a", "b"], result_vars=["cost"], n_trials=1, plot=False)
    assert opt.n_warm_start_trials == len(POINTS)


def test_warm_start_warns_when_a_points_result_sets_an_input_the_study_lacks(caplog):
    pytest.importorskip("optuna")
    bench = _bench()
    bench.plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    with caplog.at_level("WARNING", logger="bencher.bencher"):
        opt = bench.optimize(input_vars=["a"], result_vars=["cost"], n_trials=1, plot=False)
    assert opt.n_warm_start_trials == 0
    assert any(
        "Warm start could not use result 'pts'" in r.getMessage() and "'b'" in r.getMessage()
        for r in caplog.records
    )


class Color(Enum):
    red = auto()
    blue = auto()


class EdgeInputs(bn.ParametrizedSweep):
    color = bn.EnumSweep(Color)
    flag = bn.BoolSweep()
    x = bn.FloatSweep(default=1.0, bounds=(-1.0, 1.0))
    out = bn.ResultFloat()

    calls: ClassVar[list] = []

    def benchmark(self):
        EdgeInputs.calls.append((self.color, self.flag, repr(self.x)))
        self.out = (1.0 if self.flag else 0.0) + (2.0 if self.color == Color.blue else 0.0)


def _edge_bench(**run_kwargs):
    run_kwargs.setdefault("auto_plot", False)
    return EdgeInputs().to_bench(bn.BenchRunCfg(**run_kwargs))


def test_enum_point_label_and_save_load_round_trip(tmp_path):
    ps = bn.PointsSweep([{"color": Color.red, "x": 0.5}, {"color": Color.blue, "x": 0.5}])
    assert [str(v) for v in ps.values()] == ["color=Color.red, x=0.5", "color=Color.blue, x=0.5"]
    res = _edge_bench().plot_sweep("enum", input_vars=[ps], result_vars=["out"])
    loaded = bn.load_result(bn.save_result(res, tmp_path / "enum.pkl"))
    xr.testing.assert_identical(loaded.to_xarray(), res.to_xarray())
    assert list(loaded.to_xarray()["color"].values) == [Color.red, Color.blue]
    point = loaded.bench_cfg.input_vars[0].values()[1]
    assert str(point) == "color=Color.blue, x=0.5"
    assert point.inputs["color"] is Color.blue


def test_points_sweep_counts_as_one_categorical_var():
    res = _bench().plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    assert res.plt_cnt_cfg.cat_cnt == 1
    assert res.plt_cnt_cfg.float_cnt == 0


def test_bool_nan_and_negative_zero_points_run_and_stay_distinct():
    EdgeInputs.calls.clear()
    points = [
        {"flag": True, "x": float("nan")},
        {"flag": False, "x": -0.0},
        {"flag": False, "x": 0.0},
    ]
    res = _edge_bench(cache_samples=True, clear_sample_cache=True, run_tag=uuid.uuid4().hex)
    ds = res.plot_sweep("edge", input_vars=[bn.PointsSweep(points)], result_vars=["out"])
    ds = ds.to_xarray()
    assert [c[1:] for c in EdgeInputs.calls] == [(True, "nan"), (False, "-0.0"), (False, "0.0")]
    assert list(ds["point"].values) == [
        "flag=True, x=nan",
        "flag=False, x=-0.0",
        "flag=False, x=0.0",
    ]
    x = ds["x"].values
    assert np.isnan(x[0])
    assert np.signbit(x[1])
    assert not np.signbit(x[2])
    assert ds["out"].values.ravel().tolist() == [1.0, 0.0, 0.0]


def test_a_bool_input_stays_a_real_bool_on_the_point_dim(tmp_path):
    """``to_pandas()`` of a points result must give the real inputs back, so that the
    table imports to the same labels. A bool input became the strings 'True'/'False'."""
    points = [{"flag": True, "x": 0.5}, {"flag": False, "x": 0.5}]
    res = _edge_bench().plot_sweep("bool", input_vars=[bn.PointsSweep(points)], result_vars=["out"])
    ds = res.to_xarray()
    assert ds["flag"].dtype == bool
    assert ds["flag"].values.tolist() == [True, False]
    df = res.to_pandas()
    assert df["flag"].tolist() == [True, False]
    assert all(type(v) is bool for v in df["flag"].tolist())
    path = bn.save_result(res, tmp_path / "bool.pkl")
    loaded = bn.load_result(path)
    assert loaded.to_xarray()["flag"].values.tolist() == [True, False]


def test_plots_report_and_history_work_with_a_bool_point_input(tmp_path):
    pytest.importorskip("panel")
    points = [{"flag": True, "x": 0.5}, {"flag": False, "x": 0.5}]
    tag = f"points-bool-{uuid.uuid4().hex}"
    for i in range(2):
        res = _edge_bench(repeats=2, over_time=True, clear_history=(i == 0), run_tag=tag)
        res = res.plot_sweep(
            "bool", input_vars=[bn.PointsSweep(points)], result_vars=["out"], time_src=f"ev{i}"
        )
    ds = res.to_xarray()
    assert ds.sizes["over_time"] == 2
    assert ds["flag"].values.tolist() == [True, False]
    assert res.to_auto_plots() is not None
    out = bn.render_report(bn.save_result(res, tmp_path / "bool.pkl"), tmp_path / "report")
    assert out.stat().st_size > 0


def test_one_point_list_runs():
    res = _bench().plot_sweep("one", input_vars=[bn.PointsSweep(POINTS[:1])], result_vars=["cost"])
    ds = res.to_xarray()
    assert list(ds["point"].values) == ["a=0.1, b=0.2"]
    assert list(ds["a"].values) == [0.1]
    assert ds["cost"].values.ravel().tolist() == pytest.approx([1.2])


def test_save_load_render_keeps_point_coords(tmp_path):
    pytest.importorskip("panel")
    res = _bench(repeats=2).plot_sweep(
        "pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"]
    )
    path = bn.save_result(res, tmp_path / "pts.pkl")
    loaded = bn.load_result(path)
    ds = loaded.to_xarray()
    assert list(ds["a"].values) == [0.1, 0.3, 0.5]
    assert list(ds["b"].values) == [0.2, 0.4, 0.6]
    assert ds["a"].attrs.get("units") == "m"
    out = bn.render_report(path, tmp_path / "report")
    assert out.exists()
    assert out.stat().st_size > 0


class DocWorker(bn.ParametrizedSweep):
    inflation = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    speed = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    time = bn.ResultFloat(units="s")

    def benchmark(self):
        self.time = self.inflation + self.speed


DOC_FILES = [
    Path(__file__).parent.parent / "bencher" / "AGENT_GUIDE.md",
    Path(__file__).parent.parent / "docs" / "how_to_use_bencher.md",
]


@pytest.mark.parametrize("doc", DOC_FILES, ids=lambda p: p.name)
def test_points_sweep_doc_examples_run(doc):
    blocks = [
        textwrap.dedent(b)
        for b in re.findall(r"```python\n(.*?)```", doc.read_text(), flags=re.DOTALL)
        if "PointsSweep" in b
    ]
    assert blocks, f"no PointsSweep example in {doc}"
    for code in blocks:
        bench = DocWorker().to_bench(
            bn.BenchRunCfg(auto_plot=False, run_tag=f"doc-{uuid.uuid4().hex}")
        )
        namespace = {"bn": bn, "bench": bench}
        exec(code, namespace)  # noqa: S102
        ds = namespace["ds"]
        assert dict(ds.sizes) == {"point": 2, "repeat": 35}
        assert ds["inflation"].dims == ("point",)
        assert list(ds["inflation"].values) == [0.30, 0.45]
        assert list(ds["speed"].values) == [0.5, 0.8]
        assert ds["point"].values[0] == "inflation=0.3, speed=0.5"


def test_doc_claims_close_values_are_two_points():
    ps = bn.PointsSweep([{"a": 0.1 + 0.2}, {"a": 0.3}])
    assert len(ps.values()) == 2


def test_a_points_cell_is_written_as_its_label():
    # A cell that is one point shows the label of the point, not "point=" in front of
    # it. The label keeps the quotes on a string, so "1" and 1 stay two points.
    from bencher.verdict import _cell_label

    (p,) = bn.PointsSweep([{"obj": "mug", "speed": 2.0}]).values()
    assert _cell_label({"point": p}) == "obj='mug', speed=2.0"
    assert _cell_label({"point": p, "mode": "x"}) == "obj='mug', speed=2.0, mode=x"


def test_a_bench_const_var_that_a_point_sets_raises():
    bench = _bench()
    bench.const_vars = [(TwoInputs.param.a, 0.9)]
    with pytest.raises(ValueError, match="const_vars"):
        bench.plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])


def test_samples_cannot_thin_the_points():
    with pytest.raises(ValueError, match="samples"):
        bn.PointsSweep(POINTS, samples=2)


@pytest.mark.parametrize("name", ["repeat", "over_time", "time_event"])
def test_a_points_sweep_may_not_take_a_built_in_dim_name(name):
    with pytest.raises(ValueError, match="built-in"):
        bn.PointsSweep(POINTS, name=name)


def test_a_bool_point_and_an_int_point_have_two_sweep_hashes():
    assert (
        bn.PointsSweep([{"a": True}]).hash_persistent()
        != bn.PointsSweep([{"a": 1}]).hash_persistent()
    )
    assert (
        bn.PointsSweep([{"a": Level.low}]).hash_persistent()
        != bn.PointsSweep([{"a": int(Level.low)}]).hash_persistent()
    )


def test_optimal_point_as_a_constant_gives_the_worker_its_real_inputs():
    bench = _bench()
    res = bench.plot_sweep("pts", input_vars=[bn.PointsSweep(POINTS)], result_vars=["cost"])
    best = res.get_optimal_inputs(TwoInputs.param.cost, keep_existing_consts=False)
    TwoInputs.calls.clear()
    bench.plot_sweep(
        "refine", input_vars=[TwoInputs.param.mode], const_vars=best, result_vars=["cost"]
    )
    assert sorted(set(TwoInputs.calls)) == [(0.1, 0.2, "x"), (0.1, 0.2, "y")]


def test_plot_sweep_does_not_change_the_callers_points_sweep():
    ps = bn.PointsSweep(POINTS)
    _bench().plot_sweep("pts", input_vars=[ps], result_vars=["cost"])
    assert ps._point_units == {}


def test_two_points_sweeps_with_one_name_raise():
    with pytest.raises(ValueError, match="declared 2 times"):
        _bench().plot_sweep(
            "pts",
            input_vars=[bn.PointsSweep(POINTS), bn.PointsSweep([{"mode": "x"}])],
            result_vars=["cost"],
        )


def test_compare_pairs_points_by_label_when_the_order_changes():
    random.seed(4)
    base = _shifted(POINTS, 0.0)
    cand = _shifted(list(reversed(POINTS)), 0.0)
    (metric,) = compare_results(base, cand)["metrics"]
    assert metric["change"]["n"] == len(POINTS)
    # Paired by position, the first and last points would differ by about 4.
    assert metric["change"]["mean_diff"] == pytest.approx(0.0, abs=0.05)
