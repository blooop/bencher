"""Tests for the first-class optimization API (Bench.optimize / to_optimize)."""

from __future__ import annotations

import logging
import uuid
from enum import auto
from typing import ClassVar

import numpy as np
import optuna
import pandas as pd
import pytest

import bencher as bn
from bencher.bencher import WARM_STARTED
from bencher.report_export import compare_results
from bencher.results.optimize_result import Aggregation
from bencher.utils import AggFn

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class Sphere(bn.ParametrizedSweep):
    """Simple sphere function: minimum at origin."""

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)
    y = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(self.x**2 + self.y**2)


class MultiObjective(bn.ParametrizedSweep):
    """Two conflicting objectives."""

    x = bn.FloatSweep(default=0, bounds=[0, 5], samples=5)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.maximize)

    def benchmark(self):
        self.obj1 = float(self.x**2)
        self.obj2 = float(-((self.x - 3) ** 2))


class Color(bn.ClassEnum):
    red = auto()
    green = auto()
    blue = auto()

    @classmethod
    def to_class(cls, enum_val):
        return enum_val


class CategoricalProblem(bn.ParametrizedSweep):
    """Problem with categorical + boolean inputs."""

    flag = bn.BoolSweep(default=False)
    color = bn.EnumSweep(Color, default=Color.red)

    score = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        lookup = {Color.red: 1.0, Color.green: 0.5, Color.blue: 2.0}
        self.score = lookup[self.color] + (0.0 if self.flag else 0.3)


class BoolDesign(bn.ParametrizedSweep):
    """Two objectives searched over a float and a boolean."""

    x = bn.FloatSweep(default=0, bounds=[0, 5], samples=5)
    boost = bn.BoolSweep(default=False)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.maximize)

    def benchmark(self):
        gain = 1.5 if self.boost else 1.0
        self.obj1 = float(self.x**2 * gain)
        self.obj2 = float(-((self.x - 3) ** 2) * gain)


class ArrayLike(bn.ParametrizedSweep):
    """Two objectives plus a result the study cannot rank on."""

    x = bn.FloatSweep(default=0, bounds=[0, 5], samples=5)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.maximize)
    note = bn.ResultString()

    def benchmark(self):
        self.obj1 = float(self.x**2)
        self.obj2 = float(-((self.x - 3) ** 2))
        self.note = f"x={self.x:.3f}"


class MultiObjectiveWithSeed(bn.ParametrizedSweep):
    """Two conflicting objectives judged across a nuisance dimension."""

    x = bn.FloatSweep(default=0, bounds=[0, 5], samples=5)
    seed = bn.IntSweep(default=0, bounds=[0, 2], samples=3)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.maximize)

    def benchmark(self):
        self.obj1 = float(self.x**2 + self.seed * 0.1)
        self.obj2 = float(-((self.x - 3) ** 2) - self.seed * 0.1)


class FlakySphere(bn.ParametrizedSweep):
    """Sphere whose worker raises on its first invocation, then succeeds.

    Models a flaky expensive worker (e.g. a simulator cold-start failure).
    Tests must reset ``FlakySphere.calls = 0`` before use.
    """

    calls = 0  # class-level so the counter survives however the worker is invoked

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        FlakySphere.calls += 1
        if FlakySphere.calls == 1:
            raise RuntimeError("infra flake")
        self.loss = float(self.x**2)


def _run_cfg():
    """Minimal run config (single repeat, default caching off)."""
    cfg = bn.BenchRunCfg()
    cfg.repeats = 1
    return cfg


def _pane_texts(pane) -> list[str]:
    """Every text object in *pane* and in the layouts nested in it."""
    texts = [pane.object] if isinstance(getattr(pane, "object", None), str) else []
    for child in getattr(pane, "objects", []):
        texts += _pane_texts(child)
    return texts


def _seeded_sampler(seed: int = 0) -> optuna.samplers.TPESampler:
    """A TPE sampler that suggests the same trials on every run.

    ``optimize`` defaults to an unseeded ``TPESampler``, so a test that reads the
    shape of the front reads a different front each run. ``MultiObjective`` trades
    its two objectives off only for ``x`` in ``[0, 3]``: when every random start-up
    trial lands above 3, one trial dominates the rest, the front is one design, and
    ``ReduceType.SQUEEZE`` drops ``pareto_rank`` -- about one run in a thousand at
    eight trials.
    """
    return optuna.samplers.TPESampler(seed=seed)


def _collect_markdown(panel):
    """Recursively collect all Markdown text from a nested panel layout."""
    import panel as pn

    texts = []
    if isinstance(panel, pn.pane.Markdown):
        texts.append(panel.object)
    elif hasattr(panel, "objects"):
        texts.extend(_collect_markdown(obj) for obj in panel.objects)
    return " ".join(texts)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSingleObjective:
    def test_basic_optimize(self):
        cfg = Sphere()
        bench = bn.Bench("test_opt_single", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=20, plot=False)

        assert result.best_params is not None
        assert "x" in result.best_params
        assert "y" in result.best_params
        assert result.best_value >= 0
        assert result.n_new_trials == 20
        assert result.best_value < 10  # should find something reasonable

    def test_summary(self):
        cfg = Sphere()
        bench = bn.Bench("test_opt_summary", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=10, plot=False)
        text = result.summary()
        assert "best value" in text
        assert "warm-start trials" in text


class TestMultiObjective:
    def test_pareto_front(self):
        cfg = MultiObjective()
        bench = bn.Bench("test_opt_multi", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=20, plot=False)

        assert len(result.best_trials) > 0
        assert result.n_new_trials == 20
        # Multi-objective: best_value should raise
        with pytest.raises(RuntimeError):
            _ = result.best_value


class TestWarmStart:
    def test_warm_start_from_sweep(self):
        cfg = Sphere()
        run_cfg = _run_cfg()
        bench = bn.Bench("test_opt_warm", cfg, run_cfg=run_cfg)

        # Run a grid sweep first to populate cache
        bench.plot_sweep(
            input_vars=[cfg.param.x, cfg.param.y],
            result_vars=[cfg.param.loss],
            run_cfg=run_cfg,
        )

        result = bench.optimize(n_trials=10, warm_start=True, plot=False)
        assert result.n_warm_start_trials > 0

    def test_no_warm_start(self):
        cfg = Sphere()
        bench = bn.Bench("test_opt_no_warm", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=10, warm_start=False, plot=False)
        assert result.n_warm_start_trials == 0


class TestAutoDetection:
    def test_auto_detect_vars(self):
        """optimize() should auto-detect input/result vars from the worker class."""
        cfg = Sphere()
        bench = bn.Bench("test_opt_auto", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=10, plot=False)
        assert "x" in result.best_params
        assert "y" in result.best_params


class SphereWithSeed(bn.ParametrizedSweep):
    """Sphere with a nuisance dimension to aggregate over."""

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)
    seed = bn.IntSweep(default=0, bounds=[0, 2], samples=3)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(self.x**2 + self.seed * 0.1)


class NoisySphere(bn.ParametrizedSweep):
    """Sphere with stochastic noise — benefits from repeat aggregation."""

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        import random

        self.loss = float(self.x**2 + random.gauss(0, 0.1))


class TestAggregateOptimize:
    def test_optimize_with_aggregate(self):
        bench = bn.Bench("agg_optim", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            n_trials=15,
            aggregate=["seed"],
            agg_fn="mean",
            plot=False,
        )
        assert result is not None
        assert result.study.best_value is not None
        assert "seed" not in result.study.best_params
        assert "x" in result.study.best_params

    def test_optimize_with_repeats(self):
        bench = bn.Bench("rep_optim", NoisySphere(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=15, repeats=3, agg_fn="mean", plot=False)
        assert result is not None
        assert result.study.best_value is not None

    def test_optimize_with_aggregate_and_repeats(self):
        bench = bn.Bench("agg_rep_optim", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            n_trials=10,
            aggregate=["seed"],
            repeats=2,
            agg_fn="mean",
            plot=False,
        )
        assert result is not None
        assert "seed" not in result.study.best_params

    def test_optimize_no_aggregate_unchanged(self):
        """Default behavior (no aggregate, repeats=1) still works."""
        bench = bn.Bench("no_agg_optim", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=10, plot=False)
        assert result is not None
        assert "x" in result.study.best_params
        assert "seed" in result.study.best_params
        assert result.aggregation is None
        assert result.searched == ["x", "seed"]

    def test_the_result_records_what_was_aggregated_and_how(self):
        """What a trial's value means -- the mean over which dimensions -- is part of
        the result, so a later reading of the front does not have to guess it."""
        bench = bn.Bench("agg_recorded", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=4, aggregate=["seed"], agg_fn="max", plot=False)
        assert result.aggregation == Aggregation(fn=AggFn.MAX, dims=("seed",))
        assert result.searched == ["x"]

    @pytest.mark.parametrize("agg_fn", ["mean", "sum", "max", "min", "median"])
    def test_optimize_all_agg_fns(self, agg_fn):
        bench = bn.Bench(f"agg_fn_{agg_fn}", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            n_trials=10,
            aggregate=["seed"],
            agg_fn=agg_fn,
            plot=False,
        )
        assert result is not None
        assert result.study.best_value is not None

    def test_optimize_invalid_agg_fn(self):
        bench = bn.Bench("bad_agg_fn", SphereWithSeed(), run_cfg=_run_cfg())
        with pytest.raises(ValueError, match="Unknown agg_fn"):
            bench.optimize(n_trials=5, aggregate=["seed"], agg_fn="bogus", plot=False)


class OffsetSphere(bn.ParametrizedSweep):
    """Sphere with a constant offset; records what the worker actually received."""

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)
    offset = bn.FloatSweep(default=0.0, bounds=[0, 100], samples=3)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    observed_offsets: ClassVar[list[float]] = []
    observed_x: ClassVar[list[float]] = []

    def benchmark(self):
        type(self).observed_offsets.append(float(self.offset))
        type(self).observed_x.append(float(self.x))
        self.loss = float(self.x**2 + self.offset)


class TestConstVars:
    def setup_method(self):
        OffsetSphere.observed_offsets.clear()
        OffsetSphere.observed_x.clear()

    def test_const_vars_reach_worker(self):
        """const_vars must be passed to the worker, not just hashed into the cache key."""
        cfg = OffsetSphere()
        bench = bn.Bench("test_opt_const_vars", cfg, run_cfg=_run_cfg())
        result = bench.optimize(
            input_vars=["x"],
            const_vars={"offset": 50.0},
            n_trials=5,
            warm_start=False,
            plot=False,
        )

        # Every trial must see the non-default constant, not the class default of 0.0.
        assert OffsetSphere.observed_offsets == [50.0] * 5
        # loss = x**2 + offset, so with offset delivered the best value is >= 50.
        assert result.best_value >= 50.0
        # Constants must not override the trial-suggested values for optimized vars.
        suggested_x = [t.params["x"] for t in result.study.trials]
        assert sorted(OffsetSphere.observed_x) == sorted(suggested_x)

    def test_const_vars_reach_worker_with_repeats(self):
        """The aggregate/repeats branch must also deliver const_vars to the worker."""
        cfg = OffsetSphere()
        bench = bn.Bench("test_opt_const_vars_rep", cfg, run_cfg=_run_cfg())
        result = bench.optimize(
            input_vars=["x"],
            const_vars={"offset": 50.0},
            n_trials=3,
            repeats=2,
            agg_fn="mean",
            warm_start=False,
            plot=False,
        )

        assert OffsetSphere.observed_offsets == [50.0] * 6
        assert result.best_value >= 50.0


class TestConvenience:
    def test_to_optimize(self):
        result = Sphere().to_optimize(n_trials=15, plot=False)
        assert result.best_params is not None
        assert result.best_value >= 0
        assert result.n_new_trials == 15


class TestCatch:
    def test_optimize_without_catch_aborts_study(self):
        FlakySphere.calls = 0
        bench = bn.Bench("test_opt_no_catch", FlakySphere(), run_cfg=_run_cfg())
        with pytest.raises(RuntimeError, match="infra flake"):
            bench.optimize(n_trials=5, plot=False, warm_start=False)

    def test_optimize_with_catch_continues_after_failed_trial(self):
        from optuna.trial import TrialState

        FlakySphere.calls = 0
        bench = bn.Bench("test_opt_catch", FlakySphere(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=5, plot=False, warm_start=False, catch=(RuntimeError,))

        assert result is not None
        states = [t.state for t in result.study.trials]
        assert len(states) == 5
        assert states.count(TrialState.FAIL) == 1
        assert states.count(TrialState.COMPLETE) == 4
        assert result.best_value >= 0  # surviving trials still produce a best value

    def test_to_optimize_forwards_catch(self):
        FlakySphere.calls = 0
        result = FlakySphere().to_optimize(
            n_trials=3, plot=False, warm_start=False, catch=(RuntimeError,)
        )
        assert result is not None
        assert len(result.study.trials) == 3


class TestCategoricalInputs:
    def test_enum_and_bool(self):
        cfg = CategoricalProblem()
        bench = bn.Bench("test_opt_cat", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=15, plot=False)
        assert "flag" in result.best_params
        assert "color" in result.best_params
        assert result.best_value <= 1.0  # best is green + flag=True → 0.5


class TestOptimizeResult:
    def test_target_names(self):
        cfg = Sphere()
        bench = bn.Bench("test_opt_targets", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=5, plot=False)
        assert result.target_names == ["loss"]

    def test_summary_text(self):
        cfg = Sphere()
        bench = bn.Bench("test_opt_summary_text", cfg, run_cfg=_run_cfg())
        result = bench.optimize(n_trials=5, plot=False)
        text = result.summary()
        assert "best value" in text
        assert "new trials" in text


# ---------------------------------------------------------------------------
# Sweeping along the Pareto front
# ---------------------------------------------------------------------------


class TestPlotParetoFront:
    def test_every_result_var_the_worker_declares_is_evaluated_on_the_front(self):
        """The objectives are what a study can rank; what makes a front worth walking
        is usually what it cannot. Defaulting to the objectives left that out."""
        bench = bn.Bench("pareto_rv_default", ArrayLike(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(),
            result_vars=["obj1", "obj2"],
            n_trials=6,
            warm_start=False,
            plot=False,
        )
        assert result.target_names == ["obj1", "obj2"]
        res = bench.plot_pareto_front(result, auto_plot=False)
        assert set(res.ds.data_vars) >= {"obj1", "obj2", "note"}

    def test_the_front_becomes_a_sweep_over_its_rank(self):
        """Each rank re-evaluates one trial's own design, in the order the walk takes."""
        bench = bn.Bench("pareto_sweep", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=12, warm_start=False, plot=False
        )
        front = result.pareto_trials()
        res = bench.plot_pareto_front(result)
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        assert list(ds.sizes) == ["pareto_rank"]
        assert list(ds.coords["pareto_rank"].values) == list(range(len(front)))
        assert list(ds.coords["x"].values) == pytest.approx([t.params["x"] for t in front])
        assert list(ds["obj1"].values) == pytest.approx([t.values[0] for t in front])
        assert list(ds["obj2"].values) == pytest.approx([t.values[1] for t in front])
        # obj1 is minimised, so the walk starts where it is smallest.
        assert list(ds["obj1"].values) == sorted(ds["obj1"].values)
        # Nothing was aggregated, so the trial's values are the samples themselves
        # and there is no separate aggregated reading to carry.
        assert not [name for name in ds.coords if name.startswith("obj")]
        assert "Pareto front of obj1 vs obj2" in [pane.name for pane in bench.report.pane]
        # A later optimize() takes its defaults from bench.results, and the rank
        # is not an input the worker accepts.
        assert res not in bench.results

    def test_two_objectives_put_optunas_pareto_plot_in_the_front_tab(self):
        """The walk along the front and optuna's picture of it belong together: the
        scatter says where each rank sits among every trial, dominated ones included."""
        import panel as pn

        bench = bn.Bench("pareto_plotly", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(sampler=_seeded_sampler(), n_trials=6, warm_start=False, plot=False)
        bench.plot_pareto_front(result)
        tab = bench.report.pane[-1]
        assert tab.name == "Pareto front of obj1 vs obj2"
        plots = [pane for pane in tab.objects if isinstance(pane, pn.pane.Plotly)]
        assert len(plots) == 1
        assert "Pareto" in plots[0].object.layout.title.text
        assert plots[0].object.layout.xaxis.title.text == "obj1"
        assert plots[0].object.layout.yaxis.title.text == "obj2"

    def test_a_single_objective_front_has_no_pareto_plot_to_add(self):
        import panel as pn

        bench = bn.Bench("pareto_plotly_one", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=4, aggregate=["seed"], agg_fn="mean", plot=False
        )
        bench.plot_pareto_front(result)
        tab = bench.report.pane[-1]
        assert not [pane for pane in tab.objects if isinstance(pane, pn.pane.Plotly)]

    def test_aggregated_dimensions_are_swept_beside_the_rank(self):
        """A design is shown under every condition it was judged across, and the
        study's own reading of it -- the aggregate -- rides on the rank."""
        bench = bn.Bench("pareto_agg", MultiObjectiveWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(),
            n_trials=8,
            aggregate=["seed"],
            agg_fn="mean",
            warm_start=False,
            plot=False,
        )
        front = result.pareto_trials()
        res = bench.plot_pareto_front(result, auto_plot=False)
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        assert dict(ds.sizes) == {"pareto_rank": len(front), "seed": 3}
        assert list(ds.coords["seed"].values) == [0, 1, 2]
        assert list(ds.coords["x"].values) == pytest.approx([t.params["x"] for t in front])
        for index, target in enumerate(("obj1", "obj2")):
            aggregated = ds.coords[f"{target}_mean"]
            assert list(aggregated.values) == pytest.approx([t.values[index] for t in front])
            # The study's number really is the mean of the samples now beside it.
            assert list(ds[target].mean("seed").values) == pytest.approx(list(aggregated.values))
        assert ds.coords["obj1_mean"].attrs["units"] == "ul"

    def test_a_single_objective_front_is_the_winner_as_one_rank(self):
        bench = bn.Bench("pareto_one", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=6, aggregate=["seed"], agg_fn="mean", plot=False
        )
        (best,) = result.pareto_trials()
        res = bench.plot_pareto_front(result, auto_plot=False)
        assert res.ds.sizes["pareto_rank"] == 1
        assert res.ds.coords["x"].item() == pytest.approx(best.params["x"])
        assert res.ds.coords["loss_mean"].item() == pytest.approx(best.values[0])
        assert res.ds["loss"].mean().item() == pytest.approx(best.values[0])

    def test_the_front_is_never_thinned(self):
        """A rank is a design; subsampling would silently drop designs off the front."""
        run_cfg = _run_cfg()
        run_cfg.subsampling_divisions = 1
        bench = bn.Bench("pareto_thin", MultiObjective(), run_cfg=run_cfg)
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=20, warm_start=False, plot=False
        )
        assert len(result.pareto_trials()) > 2, "the front is too short for thinning to bite"
        res = bench.plot_pareto_front(result, auto_plot=False)
        assert res.ds.sizes["pareto_rank"] == len(result.pareto_trials())

    def test_result_vars_are_named_against_the_worker(self):
        bench = bn.Bench("pareto_rv", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(sampler=_seeded_sampler(), n_trials=4, warm_start=False, plot=False)
        res = bench.plot_pareto_front(result, result_vars=["obj2"], auto_plot=False)
        assert list(res.ds.data_vars) == ["obj2"]

    def test_the_walk_can_follow_the_other_objective(self):
        bench = bn.Bench("pareto_along", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=12, warm_start=False, plot=False
        )
        res = bench.plot_pareto_front(result, objective="obj2", auto_plot=False)
        obj2 = list(res.to_dataset(bn.ReduceType.SQUEEZE)["obj2"].values)
        # obj2 is maximised, so its walk starts where it is largest.
        assert obj2 == sorted(obj2, reverse=True)
        with pytest.raises(ValueError, match="not an objective"):
            bench.plot_pareto_front(result, objective="loss")

    def test_a_study_that_finished_no_trial_has_no_front(self):
        bench = bn.Bench("pareto_empty", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(sampler=_seeded_sampler(), n_trials=1, warm_start=False, plot=False)
        result.study = optuna.create_study(directions=["minimize", "maximize"])
        with pytest.raises(ValueError, match="no front"):
            bench.plot_pareto_front(result)

    def test_a_front_runs_on_a_bench_configured_for_multiprocessing(self):
        """The front's worker was a closure over the designs, which a process pool
        cannot look up: `AttributeError: Can't get local object
        'Bench.plot_pareto_front.<locals>.pareto_front_worker'` took down every front
        on a bench whose run_cfg asked for parallel samples."""
        cfg = bn.BenchRunCfg()
        cfg.repeats = 1
        cfg.executor = bn.Executors.MULTIPROCESSING
        bench = bn.Bench("pareto_multiprocessing", MultiObjective(), run_cfg=cfg)
        result = bench.optimize(sampler=_seeded_sampler(), n_trials=8, warm_start=False, plot=False)
        res = bench.plot_pareto_front(result, auto_plot=False)
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        front = result.pareto_trials()
        # A front of one squeezes the rank away, which would hide the sweep this test
        # is about; the seeded sampler is what keeps the front wider than that.
        assert len(front) > 1
        assert ds.sizes["pareto_rank"] == len(front)
        assert [float(v) for v in ds["obj1"].values] == pytest.approx(
            [trial.params["x"] ** 2 for trial in front]
        )

    def test_a_second_front_is_not_served_the_first_ones_data(self):
        """``pareto_rank`` is a position, not an identity: nothing in either cache key
        -- ``hash_persistent`` or ``hash_sha1(sorted(job_args))`` -- can see which
        designs the ranks stand for. With caching on, a second front over the same
        bench replayed the first front's samples under the second's coordinates, so
        every value and every picture belonged to a different design than the
        read-out named."""
        cfg = bn.BenchRunCfg()
        cfg.repeats = 1
        cfg.cache_results = True
        cfg.cache_samples = True
        cfg.clear_cache = True
        cfg.clear_sample_cache = True

        def walk(sampler_seed: int):
            bench = bn.Bench("pareto_cache_blind", MultiObjective(), run_cfg=cfg)
            result = bench.optimize(
                n_trials=12,
                warm_start=False,
                plot=False,
                sampler=optuna.samplers.TPESampler(seed=sampler_seed),
            )
            res = bench.plot_pareto_front(result, auto_plot=False)
            ds = res.to_dataset(bn.ReduceType.SQUEEZE)
            return [float(v) for v in ds.coords["x"].values], [float(v) for v in ds["obj1"].values]

        first_x, _ = walk(3)
        cfg.clear_cache = False
        cfg.clear_sample_cache = False
        second_x, second_obj1 = walk(5)

        # Two different fronts, or the replay would be indistinguishable from a hit.
        assert first_x != second_x
        # MultiObjective scores obj1 = x**2, so every rank's value is checkable
        # against the design the coordinate says is there.
        assert second_obj1 == pytest.approx([x**2 for x in second_x])

    def test_a_boolean_design_input_still_rides_on_the_rank(self):
        """``convert_dataset_bool_dims_to_str`` rebuilt every bool coordinate from a
        bare list, which xarray reads as a new dimension of that name. That is right
        for a bool that *is* a dimension and wrong for one riding on another, which
        is the only shape a searched input takes here: ``boost`` became an axis of
        its own, as wide as the front and every label the same, so it no longer
        travelled with the rank and the read-out could not name it."""
        bench = bn.Bench("pareto_bool_rank", BoolDesign(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=12, warm_start=False, plot=False
        )
        res = bench.plot_pareto_front(result, auto_plot=False)
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        assert "boost" not in ds.sizes
        assert ds.coords["boost"].dims == ("pareto_rank",)
        assert list(ds.coords["boost"].values) == [
            str(trial.params["boost"]) for trial in result.pareto_trials()
        ]


class TestParetoScrubExample:
    def test_the_example_walks_a_real_front(self, monkeypatch):
        """The gallery example is the documented shape of this feature, so it has to
        actually produce a front with something on it to scrub."""
        from bencher.example.optuna.example_optimize_pareto_scrub import (
            example_optimize_pareto_scrub,
        )

        fronts = []
        original = bn.Bench.plot_pareto_front

        def spy(self, result, *args, **kwargs):
            res = original(self, result, *args, **kwargs)
            fronts.append((result, res))
            return res

        monkeypatch.setattr(bn.Bench, "plot_pareto_front", spy)
        bench = example_optimize_pareto_scrub(_run_cfg())
        assert len(fronts) == 1
        result, res = fronts[0]
        # A front of one would make the slider pointless, which is what the example
        # exists to show -- the two objectives really do have to conflict.
        assert res.ds.sizes["pareto_rank"] > 1
        assert res.ds.sizes["steer"] == 2
        assert {"spacing", "taper", "beam_width_max", "side_lobe_max"} <= set(res.ds.coords)
        assert result.searched == ["spacing", "taper"]
        # The point of the whole thing: one rerun viewer scrubbed by the rank.
        assert res.to_rerun_timeline() is not None
        titles = [pane.name for pane in bench.report.pane]
        assert any(title.startswith("Pareto front of") for title in titles), titles

    def test_every_heat_sink_on_the_front_draws_a_different_picture(self):
        """The example exists to show every design on the front *drawn*, so two
        designs that differ must not render the same picture. The fins were scaled
        past the top of the canvas: every height from 17.4mm up (of a 8-40mm range)
        clipped to the same image."""
        import hashlib
        from pathlib import Path

        from bencher.example.optuna.example_optimize_pareto_scrub_3d import HeatSink

        digests = set()
        for height in (8.0, 12.0, 18.0, 24.0, 32.0, 40.0):
            sink = HeatSink()
            sink.fin_height = height
            sink.fin_pitch = 4.0
            sink.benchmark()
            digests.add(
                hashlib.md5(Path(sink.profile).read_bytes(), usedforsecurity=False).hexdigest()
            )
        assert len(digests) == 6, "fin height is not visible across its whole range"

    def test_a_choked_heat_sink_is_beaten_on_every_objective(self):
        """A front that is every trial is not a front. Packing the fins tighter used
        to buy surface area at no thermal cost, so nothing was ever dominated and the
        example reported "60 designs of 60 trials are Pareto optimal". Below a couple
        of millimetres the channel stops flowing, so a too-tight design is now beaten
        outright -- worse heat, worse back-pressure and more metal at once."""
        from bencher.example.optuna.example_optimize_pareto_scrub_3d import HeatSink

        def score(height: float, pitch: float) -> tuple[float, float, float]:
            sink = HeatSink()
            sink.fin_height = height
            sink.fin_pitch = pitch
            sink.benchmark()
            return sink.resistance, sink.pressure_drop, sink.material

        choked = score(30.0, 1.6)
        looser = score(20.0, 4.0)
        assert all(a < b for a, b in zip(looser, choked, strict=True)), (looser, choked)

    def test_the_3d_example_walks_a_three_objective_front(self, monkeypatch):
        """The three-objective gallery example, which is the documented shape of the
        3-D front: three axes stamped on the dataset and a front with more than one
        design on it, or there is nothing to turn."""
        from bencher.example.optuna.example_optimize_pareto_scrub_3d import (
            example_optimize_pareto_scrub_3d,
        )
        from bencher.results.rerun_timeline import READOUT_SCATTER_ATTR

        fronts = []
        original = bn.Bench.plot_pareto_front

        def spy(self, result, *args, **kwargs):
            res = original(self, result, *args, **kwargs)
            fronts.append((result, res))
            return res

        monkeypatch.setattr(bn.Bench, "plot_pareto_front", spy)
        bench = example_optimize_pareto_scrub_3d(_run_cfg())
        assert len(fronts) == 1
        result, res = fronts[0]
        assert len(result.target_names) == 3
        assert res.ds.sizes["pareto_rank"] > 1
        assert res.ds.attrs[READOUT_SCATTER_ATTR] == [
            "resistance",
            "pressure_drop",
            "material",
        ]
        assert result.searched == ["fin_height", "fin_pitch"]
        assert res.to_rerun_timeline() is not None
        titles = [pane.name for pane in bench.report.pane]
        assert any(title.startswith("Pareto front of") for title in titles), titles

    def test_the_nd_example_walks_a_five_objective_front(self, monkeypatch):
        """The five-objective gallery example, which is the documented shape of the
        parallel-coordinates front: five axes and their directions stamped on the
        dataset, a front with more than one design, and a 3-D model per design."""
        from bencher.example.optuna.example_optimize_pareto_scrub_nd import (
            example_optimize_pareto_scrub_nd,
        )
        from bencher.results.rerun_timeline import (
            READOUT_SCATTER_ATTR,
            READOUT_SCATTER_DIRECTIONS_ATTR,
        )

        fronts = []
        original = bn.Bench.plot_pareto_front

        def spy(self, result, *args, **kwargs):
            res = original(self, result, *args, **kwargs)
            fronts.append((result, res))
            return res

        monkeypatch.setattr(bn.Bench, "plot_pareto_front", spy)
        bench = example_optimize_pareto_scrub_nd(_run_cfg())
        assert len(fronts) == 1
        result, res = fronts[0]
        assert len(result.target_names) == 5
        assert 1 < res.ds.sizes["pareto_rank"] < len(result.study.trials)
        assert res.ds.attrs[READOUT_SCATTER_ATTR] == [
            "hover_time",
            "thrust_to_weight",
            "mass",
            "span",
            "noise",
        ]
        assert res.ds.attrs[READOUT_SCATTER_DIRECTIONS_ATTR] == [
            "maximize",
            "maximize",
            "minimize",
            "minimize",
            "minimize",
        ]
        assert result.searched == ["arm_length", "prop_diameter", "battery"]
        assert res.to_rerun_timeline() is not None
        titles = [pane.name for pane in bench.report.pane]
        assert any(title.startswith("Pareto front of") for title in titles), titles

    def test_overlapping_propellers_cost_lift(self):
        """Without a cost for overlap a bigger propeller is free, and the front is
        every design that maxes it out. With one, a propeller that reaches into its
        neighbour does worse on hover time, agility and noise than one that fits."""
        from bencher.example.optuna.example_optimize_pareto_scrub_nd import Quadcopter

        def score(prop: float) -> Quadcopter:
            quad = Quadcopter()
            quad.arm_length = 100.0
            quad.prop_diameter = prop
            quad.battery = 3000.0
            quad.benchmark()
            return quad

        fits, overlaps = score(140.0), score(200.0)
        assert overlaps.hover_time < fits.hover_time
        assert overlaps.thrust_to_weight < fits.thrust_to_weight
        assert overlaps.noise > fits.noise


class Dominated(bn.ParametrizedSweep):
    """Two objectives that agree, so the best design dominates every other one.

    Judged across a pose and a scenario, as a robot policy is: the front is one
    design, swept beside two categorical looped dimensions.
    """

    x = bn.FloatSweep(default=0, bounds=[0, 5], samples=5)
    pose = bn.StringSweep(["a", "b", "c"])
    scenario = bn.StringSweep(["s1", "s2"])

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        offset = len(self.pose) * 0.1 + len(self.scenario) * 0.01
        self.obj1 = float(self.x + offset)
        self.obj2 = float(2 * self.x + offset)


class PoseSphere(bn.ParametrizedSweep):
    """One objective judged across a pose and a scenario."""

    x = bn.FloatSweep(default=0, bounds=[-5, 5], samples=5)
    pose = bn.StringSweep(["a", "b", "c"])
    scenario = bn.StringSweep(["s1", "s2"])

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(self.x**2 + len(self.pose) * 0.1 + len(self.scenario) * 0.01)


class TestParetoFrontOfOne:
    """A front of one squeezes ``pareto_rank`` away, and the report must still save.

    The line plot was chosen for the rank axis, and the squeezed dataset it was
    handed no longer had one: ``report.save`` raised DataError naming
    ``pareto_rank``.
    """

    @staticmethod
    def _plot_and_save(bench, result):
        """Lay the front out and save the report, with any plot that fails to render
        an error rather than a warning."""
        import tempfile
        import warnings

        from bencher.results.render_failure import RenderFailedWarning

        with warnings.catch_warnings(), tempfile.TemporaryDirectory() as directory:
            warnings.simplefilter("error", RenderFailedWarning)
            res = bench.plot_pareto_front(result)
            bench.report.save(directory=directory)
        return res

    def test_a_front_of_one_dominating_design_saves(self):
        bench = bn.Bench("pareto_dominated", Dominated(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(),
            n_trials=6,
            aggregate=["pose", "scenario"],
            agg_fn="mean",
            warm_start=False,
            plot=False,
        )
        assert len(result.pareto_trials()) == 1
        res = self._plot_and_save(bench, result)
        assert res.ds.sizes["pareto_rank"] == 1

    def test_a_single_objective_front_saves(self):
        bench = bn.Bench("pareto_single_pose", PoseSphere(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(),
            n_trials=4,
            aggregate=["pose", "scenario"],
            agg_fn="mean",
            warm_start=False,
            plot=False,
        )
        self._plot_and_save(bench, result)

    def test_a_single_objective_front_over_a_numeric_looped_dim_saves(self):
        bench = bn.Bench("pareto_single_seed", SphereWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            sampler=_seeded_sampler(), n_trials=4, aggregate=["seed"], agg_fn="mean", plot=False
        )
        self._plot_and_save(bench, result)


class TestParetoFrontAggregation:
    def test_a_study_that_reduced_only_its_repeats_still_carries_its_score(self):
        """``repeats > 1`` aggregates as surely as ``aggregate=`` does: the trial's
        value is a mean over the repeats and is a different number from any one
        sample. Reading "did it aggregate" off the aggregated *dimensions* answered
        no, so the front carried no reading of its own and the scatter was stamped
        with the sweep's fresh re-evaluation in place of what the study ranked on."""
        bench = bn.Bench("pareto_repeats", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=6, repeats=3, warm_start=False, plot=False)
        assert result.aggregation is not None
        assert result.aggregation.dims == ()
        assert result.aggregation.fn is AggFn.MEAN
        assert result.searched == ["x"]
        front = result.pareto_trials()
        res = bench.plot_pareto_front(result, auto_plot=False)
        assert list(res.ds.coords["obj1_mean"].values) == pytest.approx(
            [t.values[0] for t in front]
        )
        assert list(res.ds.coords["obj2_mean"].values) == pytest.approx(
            [t.values[1] for t in front]
        )
        assert res.ds.attrs["bencher_readout_scatter"] == ["obj1_mean", "obj2_mean"]

    def test_a_study_that_reduced_nothing_has_no_aggregation(self):
        """One repeat and nothing looped: a trial's value *is* the sample, so there
        is no separate reading for the front to carry."""
        bench = bn.Bench("pareto_plain", MultiObjective(), run_cfg=_run_cfg())
        result = bench.optimize(n_trials=6, warm_start=False, plot=False)
        assert result.aggregation is None
        res = bench.plot_pareto_front(result, auto_plot=False)
        assert res.ds.attrs["bencher_readout_scatter"] == ["obj1", "obj2"]


class TestParetoFrontWarmStartedTrials:
    """A warm-started trial's params are the seeding sweep's vars, not a design."""

    def test_the_aggregated_dimension_is_swept_and_not_also_passed(self):
        """A warm-started trial once carried the aggregated dims and ``repeat`` as
        params, and handing those to the worker collided with the dims the front
        sweeps beside the rank. Warm start now seeds the searched inputs only."""
        bench = bn.Bench("pareto_warm_agg", MultiObjectiveWithSeed(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x", "seed"], auto_plot=False)
        result = bench.optimize(n_trials=4, aggregate=["seed"], agg_fn="mean", plot=False)
        assert result.n_warm_start_trials > 0
        assert all(set(t.params) == {"x"} for t in result.study.trials)
        front = result.pareto_trials()
        res = bench.plot_pareto_front(result, auto_plot=False)
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        assert set(ds.sizes) <= {"pareto_rank", "seed"}
        assert "seed" in ds.sizes
        assert list(np.atleast_1d(ds.coords["x"].values)) == pytest.approx(
            [t.params["x"] for t in front]
        )

    def test_a_warm_seeded_score_is_the_aggregate_it_is_stamped_as(self, caplog):
        """Warm start once seeded one trial per raw sample, so the front stamped a
        single evaluation `obj1_mean` (0.0 at a rank whose mean over `seed` is 0.1).
        A seed is now the mean over a complete group, so the stamp is true."""
        bench = bn.Bench("pareto_warm_score", MultiObjectiveWithSeed(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x", "seed"], auto_plot=False)
        result = bench.optimize(
            n_trials=4,
            aggregate=["seed"],
            agg_fn="mean",
            plot=False,
            sampler=optuna.samplers.TPESampler(seed=0),
        )
        front = result.pareto_trials()
        assert len(front) > 1
        assert any(trial.user_attrs.get(WARM_STARTED) for trial in front)
        with caplog.at_level("WARNING", logger="bencher.bencher"):
            res = bench.plot_pareto_front(result, auto_plot=False)
        assert "seeded from cache" not in caplog.text
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        stamped = [float(v) for v in ds.coords["obj1_mean"].values]
        actual = [float(v) for v in ds["obj1"].mean(dim="seed").values]
        assert stamped == pytest.approx(actual)

    def test_a_front_with_no_warm_trial_on_it_is_stamped_without_complaint(self, caplog):
        """The warning is about provenance, not about aggregating: a study that
        aggregated and searched every trial itself stamps a score that is the
        aggregate, and says nothing."""
        bench = bn.Bench("pareto_warm_clean", MultiObjectiveWithSeed(), run_cfg=_run_cfg())
        result = bench.optimize(
            n_trials=4,
            aggregate=["seed"],
            agg_fn="mean",
            warm_start=False,
            plot=False,
            sampler=optuna.samplers.TPESampler(seed=0),
        )
        front = result.pareto_trials()
        # As above: without more than one design on it there is no score coordinate.
        assert len(front) > 1
        assert not any(trial.user_attrs.get(WARM_STARTED) for trial in front)
        with caplog.at_level("WARNING", logger="bencher.bencher"):
            res = bench.plot_pareto_front(result, auto_plot=False)
        assert "seeded from cache" not in caplog.text
        ds = res.to_dataset(bn.ReduceType.SQUEEZE)
        stamped = [float(v) for v in ds.coords["obj1_mean"].values]
        actual = [float(v) for v in ds["obj1"].mean(dim="seed").values]
        assert stamped == pytest.approx(actual)

    def test_a_narrower_sweep_seeds_the_design_at_its_constant(self):
        """A sweep over ``x`` alone held ``seed`` at its default, so each of its
        samples is the design ``(x, seed=0)`` for a study that searches both. Such a
        seed once named no ``seed`` and the front could not re-evaluate it."""
        bench = bn.Bench("pareto_warm_narrow", MultiObjectiveWithSeed(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], auto_plot=False)
        result = bench.optimize(input_vars=["x", "seed"], n_trials=4, plot=False)
        warm = [t for t in result.study.trials if t.user_attrs.get(WARM_STARTED)]
        assert len(warm) == 5
        assert {t.params["seed"] for t in warm} == {0}
        bench.plot_pareto_front(result, auto_plot=False)


class TestWarmStartTargets:
    """A sweep's objectives need not be the study's."""

    def test_a_narrower_study_still_takes_the_sweeps_seeds(self):
        """`optimize(result_vars=[one])` on a worker declaring two directional
        results used to warm-start from nothing: the trials were built with both
        values, the study had one direction, and the rejection was swallowed."""
        cfg = MultiObjective()
        run_cfg = _run_cfg()
        bench = bn.Bench("warm_narrow", cfg, run_cfg=run_cfg)
        bench.plot_sweep(
            input_vars=[cfg.param.x],
            result_vars=[cfg.param.obj1, cfg.param.obj2],
            run_cfg=run_cfg,
        )
        result = bench.optimize(
            result_vars=[cfg.param.obj1], n_trials=3, warm_start=True, plot=False
        )
        assert len(result.study.directions) == 1
        assert result.n_warm_start_trials > 0
        for trial in result.study.trials:
            assert len(trial.values) == 1

    def test_the_values_land_in_the_studys_own_order(self):
        """Trial values are positional against the study's directions, so seeding
        a reordered study must reorder the values and not just their count."""
        cfg = MultiObjective()
        run_cfg = _run_cfg()
        bench = bn.Bench("warm_order", cfg, run_cfg=run_cfg)
        sweep = bench.plot_sweep(
            input_vars=[cfg.param.x],
            result_vars=[cfg.param.obj1, cfg.param.obj2],
            run_cfg=run_cfg,
        )
        trials = sweep.bench_results_to_optuna_trials(True, ["obj2", "obj1"])
        forward = sweep.bench_results_to_optuna_trials(True, ["obj1", "obj2"])
        assert [t.values for t in trials] == [list(reversed(v.values)) for v in forward]

    def test_an_objective_the_sweep_never_recorded_is_refused(self):
        cfg = MultiObjective()
        run_cfg = _run_cfg()
        bench = bn.Bench("warm_missing", cfg, run_cfg=run_cfg)
        sweep = bench.plot_sweep(
            input_vars=[cfg.param.x], result_vars=[cfg.param.obj1], run_cfg=run_cfg
        )
        with pytest.raises(ValueError, match="cannot build trials"):
            sweep.bench_results_to_optuna_trials(True, ["obj1", "obj2"])


# ---------------------------------------------------------------------------
# OptimizeResult.result: the samples of the search as a points result
# ---------------------------------------------------------------------------


class SmallIntDesign(bn.ParametrizedSweep):
    """A design space so small that a study must try some designs twice."""

    x = bn.IntSweep(default=0, bounds=[0, 1])

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(self.x)


def _no_cache_run_cfg() -> bn.BenchRunCfg:
    cfg = _run_cfg()
    cfg.cache_samples = False
    return cfg


class TestOptimizeResultSamples:
    def test_warm_start_from_a_previous_study_uses_its_off_grid_points(self):
        bench = bn.Bench("opt_points_warm", Sphere(), run_cfg=_no_cache_run_cfg())
        first = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        second = bench.optimize(n_trials=2, sampler=_seeded_sampler(1), plot=False)
        # No sample cache: the only seeds are the samples in the first result.
        assert second.n_warm_start_trials == 6
        seeded = [t for t in second.study.trials if t.user_attrs.get(WARM_STARTED)]
        seeded_xy = sorted((t.params["x"], t.params["y"]) for t in seeded)
        first_xy = sorted((t.params["x"], t.params["y"]) for t in first.study.trials)
        # approx takes a flat list: it raises on nested tuples once a value differs.
        assert [v for xy in seeded_xy for v in xy] == pytest.approx(
            [v for xy in first_xy for v in xy]
        )

    def test_warm_start_says_so_when_a_points_result_gives_no_trial(self, caplog):
        bench = bn.Bench("opt_points_warm_none", Sphere(), run_cfg=_no_cache_run_cfg())
        outside = bn.ResultFloat("ul", bn.OptDir.minimize)
        outside.name = "loss"
        df = pd.DataFrame({"x": [9.0, 8.0], "y": [9.0, 8.0], "loss": [162.0, 128.0]})
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x", "y"], [outside]))
        with caplog.at_level(logging.WARNING, logger="bencher"):
            opt = bench.optimize(input_vars=["x", "y"], n_trials=2, plot=False)
        assert opt.n_warm_start_trials == 0
        assert "outside" in caplog.text
        assert "2 of 2" in caplog.text

    def test_warm_start_says_how_many_samples_a_nan_kept_out(self, caplog):
        """A NaN in a result the study does not search still drops that sample: say so."""
        bench = bn.Bench("opt_points_warm_nan", Sphere(), run_cfg=_no_cache_run_cfg())
        loss = bn.ResultFloat("ul", bn.OptDir.minimize)
        loss.name = "loss"
        other = bn.ResultFloat("ul", bn.OptDir.none)
        other.name = "other"
        df = pd.DataFrame(
            {
                "x": [1.0, 2.0, 3.0],
                "y": [0.0, 0.0, 0.0],
                "loss": [1.0, 4.0, 9.0],
                "other": [1.0, float("nan"), 3.0],
            }
        )
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x", "y"], [loss, other]))
        with caplog.at_level(logging.WARNING, logger="bencher"):
            opt = bench.optimize(input_vars=["x", "y"], n_trials=1, plot=False)
        assert opt.n_warm_start_trials == 2
        nan_lines = [r.getMessage() for r in caplog.records if "NaN" in r.getMessage()]
        assert len(nan_lines) == 1
        assert "1 of 3" in nan_lines[0]
        assert "other" in nan_lines[0]

    def test_warm_start_from_a_one_point_result(self):
        """One point squeezes the point dim away; its inputs must still reach the trial."""
        bench = bn.Bench("opt_points_warm_one", Sphere(), run_cfg=_no_cache_run_cfg())
        loss = bn.ResultFloat("ul", bn.OptDir.minimize)
        loss.name = "loss"
        df = pd.DataFrame({"x": [1.5, 1.5], "y": [0.5, 0.5], "loss": [2.5, 2.5]})
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x", "y"], [loss]))
        opt = bench.optimize(input_vars=["x", "y"], n_trials=1, plot=False)
        assert opt.n_warm_start_trials == 2
        seeded = [t for t in opt.study.trials if t.user_attrs.get(WARM_STARTED)]
        assert {(t.params["x"], t.params["y"]) for t in seeded} == {(1.5, 0.5)}

    def test_aggregated_dims_are_point_coords(self):
        bench = bn.Bench("opt_points_agg", SphereWithSeed(), run_cfg=_no_cache_run_cfg())
        opt = bench.optimize(n_trials=3, aggregate=["seed"], sampler=_seeded_sampler(), plot=False)
        ds = opt.result.to_xarray()
        # Each trial ran its design once per seed: 3 trials x 3 seeds.
        assert ds.sizes["point"] == 9
        assert sorted(set(ds["seed"].values.tolist())) == [0, 1, 2]
        assert opt.aggregation.dims == ("seed",)

    def test_a_design_tried_twice_gets_more_repeats(self):
        bench = bn.Bench("opt_points_dup", SmallIntDesign(), run_cfg=_no_cache_run_cfg())
        opt = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        ds = opt.result.to_xarray()
        assert ds.sizes["point"] <= 2
        assert ds.sizes["repeat"] >= 3
        assert int(ds["loss"].notnull().sum()) == 6

    def test_repeat_padding_is_not_a_nan_sample(self, caplog):
        """A point with fewer repeats is padded with NaN: the padding is not a sample."""
        bench = bn.Bench("opt_points_pad", SmallIntDesign(), run_cfg=_no_cache_run_cfg())
        first = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        ds = first.result.to_xarray()
        assert ds.sizes["point"] * ds.sizes["repeat"] > 6  # the result holds padding
        with caplog.at_level(logging.WARNING, logger="bencher"):
            second = bench.optimize(n_trials=1, plot=False)
        assert second.n_warm_start_trials == 6
        assert "NaN" not in caplog.text

    def test_save_and_compare_two_studies(self, tmp_path):
        bench = bn.Bench("opt_points_cmp", SmallIntDesign(), run_cfg=_no_cache_run_cfg())
        first = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        second = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        loaded = bn.load_result(bn.save_result(first.result, tmp_path / "first.pkl"))
        comparison = compare_results(loaded, second.result)
        (metric,) = comparison["metrics"]
        assert metric["variable"] == "loss"
        assert metric["verdict"] is not None

    def test_a_cached_sample_is_kept_once(self):
        """A design tried twice with the sample cache on reads the first sample back."""
        calls = []

        class Noisy(bn.ParametrizedSweep):
            x = bn.IntSweep(default=0, bounds=[0, 1])
            loss = bn.ResultFloat("ul", bn.OptDir.minimize)

            def benchmark(self):
                calls.append(self.x)
                self.loss = float(self.x) + 0.01 * len(calls)

        cfg = _run_cfg()
        cfg.cache_samples = True
        cfg.run_tag = uuid.uuid4().hex
        bench = bn.Bench("opt_points_cached", Noisy(), run_cfg=cfg)
        opt = bench.optimize(n_trials=6, sampler=_seeded_sampler(), plot=False)
        ds = opt.result.to_xarray()
        assert int(ds["loss"].notnull().sum()) == len(calls)

    def test_a_bool_result_is_kept_as_0_or_1(self):
        class WithBool(bn.ParametrizedSweep):
            x = bn.FloatSweep(default=0, bounds=[0, 2])
            loss = bn.ResultFloat("ul", bn.OptDir.minimize)
            small = bn.ResultBool(direction=bn.OptDir.none)

            def benchmark(self):
                self.loss = self.x
                self.small = self.x < 1

        bench = bn.Bench("opt_points_bool", WithBool(), run_cfg=_no_cache_run_cfg())
        opt = bench.optimize(n_trials=4, sampler=_seeded_sampler(), plot=False)
        assert opt.result is not None
        ds = opt.result.to_xarray()
        assert (ds["small"] == (ds["x"] < 1)).all()

    def test_no_trial_gives_no_result(self):
        bench = bn.Bench("opt_points_empty", Sphere(), run_cfg=_no_cache_run_cfg())
        opt = bench.optimize(n_trials=0, plot=False)
        assert opt.result is None

    def test_plot_true_draws_the_result(self):
        bench = bn.Bench("opt_points_plot", Sphere(), run_cfg=_no_cache_run_cfg())
        opt = bench.optimize(n_trials=3, sampler=_seeded_sampler(), plot=True)
        assert opt.result in bench.results
        tab = bench.report._tab_for_result(opt.result)
        assert tab is not None
        assert not any("Optuna study creation failed" in t for t in _pane_texts(bench.report.pane))


def test_optimize_plots_every_result_when_render_warnings_are_errors(monkeypatch):
    """Under `-W error` a failed optuna plot still raises, but only after every result's turn."""
    import warnings

    import optuna.visualization

    from bencher.results.bench_result import BenchResult
    from bencher.results.render_failure import RenderFailedWarning

    def _failing_history(*_args, **_kwargs):
        raise ValueError("synthetic history failure")

    calls = []
    real_optuna_plots = BenchResult.to_optuna_plots

    def _spy(self, *args, **kwargs):
        calls.append(self)
        return real_optuna_plots(self, *args, **kwargs)

    monkeypatch.setattr(optuna.visualization, "plot_optimization_history", _failing_history)
    monkeypatch.setattr(BenchResult, "to_optuna_plots", _spy)

    bench = Sphere().to_bench(bn.BenchRunCfg(cache_samples=False))
    bench.plot_sweep("first", input_vars=["x"])
    bench.plot_sweep("second", input_vars=["x"])
    sweeps = list(bench.results)
    with (
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning, match="synthetic history failure"),
    ):
        bench.optimize(n_trials=2)
    assert len(sweeps) == 2
    assert calls == sweeps, "every result must still get its optuna plots"
