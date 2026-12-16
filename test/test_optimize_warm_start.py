"""Warm start seeds a study only with samples that the study itself would have measured.

Each test checks the study's reported best against the known truth of its worker.
"""

from __future__ import annotations

import logging
import uuid

import optuna
import pandas as pd
import pytest

import bencher as bn
from bencher.bencher import WARM_STARTED


class OffsetLoss(bn.ParametrizedSweep):
    """``loss = 0.2 + x**2 + offset``: under a constant offset the minimum is ``0.2 + offset``."""

    x = bn.FloatSweep(default=0, bounds=[-1, 1], samples=5)
    offset = bn.FloatSweep(default=0.0, bounds=[0, 100], samples=3)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(0.2 + self.x**2 + self.offset)


class OffsetTwoObjectives(bn.ParametrizedSweep):
    """Two objectives that both carry the constant offset."""

    x = bn.FloatSweep(default=0, bounds=[0, 2], samples=5)
    offset = bn.FloatSweep(default=0.0, bounds=[0, 100], samples=3)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.obj1 = float(self.x**2 + self.offset)
        self.obj2 = float((self.x - 2) ** 2 + self.offset)


class SeedLoss(bn.ParametrizedSweep):
    """``loss = x**2 + 10 * (seed - 1)``: one seed reads -10, the mean over seeds is ``x**2``."""

    x = bn.FloatSweep(default=0, bounds=[-2, 2], samples=5)
    seed = bn.IntSweep(default=0, bounds=[0, 2], samples=3)

    loss = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.loss = float(self.x**2 + 10 * (self.seed - 1))


class SeedTwoObjectives(bn.ParametrizedSweep):
    """Two objectives; over the seeds the means are ``x**2`` and ``(x - 2)**2``."""

    x = bn.FloatSweep(default=0, bounds=[0, 2], samples=5)
    seed = bn.IntSweep(default=0, bounds=[0, 2], samples=3)

    obj1 = bn.ResultFloat("ul", bn.OptDir.minimize)
    obj2 = bn.ResultFloat("ul", bn.OptDir.minimize)

    def benchmark(self):
        self.obj1 = float(self.x**2 + 10 * (self.seed - 1))
        self.obj2 = float((self.x - 2) ** 2 - 10 * (self.seed - 1))


def _run_cfg(cache: bool = False) -> bn.BenchRunCfg:
    cfg = bn.BenchRunCfg()
    cfg.repeats = 1
    cfg.cache_samples = cache
    if cache:
        # A private tag keeps this test's samples apart from every other run's.
        cfg.run_tag = uuid.uuid4().hex
    return cfg


def _sampler(seed: int = 0) -> optuna.samplers.TPESampler:
    return optuna.samplers.TPESampler(seed=seed)


def _warm(result) -> list:
    return [t for t in result.study.trials if t.user_attrs.get(WARM_STARTED)]


def _left_out_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]


# ---------------------------------------------------------------------------
# Defect 1: a seed must be measured under the study's constants and tag
# ---------------------------------------------------------------------------


class TestWarmStartConstants:
    def test_a_study_under_another_constant_takes_no_seed_from_an_earlier_study(self, caplog):
        """Reproduced: a study at offset=50 took the samples of a study at offset=0 and
        reported 0.2 as its best, where every design it can measure reads 50.2 or more."""
        bench = bn.Bench("warm_const_study", OffsetLoss(), run_cfg=_run_cfg())
        bench.optimize(
            input_vars=["x"], result_vars=["loss"], n_trials=6, sampler=_sampler(), plot=False
        )
        with caplog.at_level(logging.INFO, logger="bencher"):
            second = bench.optimize(
                input_vars=["x"],
                result_vars=["loss"],
                const_vars={"offset": 50.0},
                n_trials=2,
                sampler=_sampler(1),
                plot=False,
            )
        assert second.best_value >= 50.2 - 1e-9
        assert second.n_warm_start_trials == 0
        lines = _left_out_lines(caplog)
        assert len(lines) == 1
        assert "6" in lines[0]
        assert "offset" in lines[0]

    def test_a_grid_sweep_under_another_constant_gives_no_seed(self):
        bench = bn.Bench("warm_const_grid", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], const_vars={"offset": 0.0}, auto_plot=False)
        result = bench.optimize(
            input_vars=["x"],
            result_vars=["loss"],
            const_vars={"offset": 50.0},
            n_trials=1,
            sampler=_sampler(),
            plot=False,
        )
        assert result.best_value >= 50.2 - 1e-9
        assert result.n_warm_start_trials == 0

    def test_a_sweep_over_the_constant_seeds_only_its_matching_samples(self, caplog):
        """A sweep that swept ``offset`` measured some samples at the study's constant:
        those are seeds, the others are not."""
        bench = bn.Bench("warm_const_swept", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x", "offset"], auto_plot=False)
        with caplog.at_level(logging.INFO, logger="bencher"):
            result = bench.optimize(
                input_vars=["x"],
                result_vars=["loss"],
                const_vars={"offset": 50.0},
                n_trials=1,
                sampler=_sampler(),
                plot=False,
            )
        warm = _warm(result)
        assert len(warm) == 5
        assert sorted(t.value for t in warm) == pytest.approx([50.2, 50.45, 50.45, 51.2, 51.2])
        assert result.best_value == pytest.approx(50.2)
        assert set(result.best_params) == {"x"}
        lines = _left_out_lines(caplog)
        assert len(lines) == 1
        assert "10" in lines[0]

    def test_a_study_that_searches_a_sweeps_constant_takes_its_value(self):
        """The other way round: the sweep held ``offset`` at 50 and the study searches
        it, so each seed is the design ``(x, offset=50)``."""
        bench = bn.Bench("warm_const_searched", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], const_vars={"offset": 50.0}, auto_plot=False)
        result = bench.optimize(
            input_vars=["x", "offset"],
            result_vars=["loss"],
            const_vars={},
            n_trials=1,
            sampler=_sampler(),
            plot=False,
        )
        warm = _warm(result)
        assert len(warm) == 5
        assert {t.params["offset"] for t in warm} == {50.0}
        for trial in warm:
            assert trial.value == pytest.approx(0.2 + trial.params["x"] ** 2 + 50.0)

    def test_three_studies_under_three_constants_seed_only_their_own(self):
        bench = bn.Bench("warm_const_three", OffsetLoss(), run_cfg=_run_cfg())
        by_offset = {}
        for i, offset in enumerate([0.0, 50.0, 100.0]):
            by_offset[offset] = bench.optimize(
                input_vars=["x"],
                result_vars=["loss"],
                const_vars={"offset": offset},
                n_trials=3,
                sampler=_sampler(i),
                plot=False,
            )
        result = bench.optimize(
            input_vars=["x"],
            result_vars=["loss"],
            const_vars={"offset": 50.0},
            n_trials=1,
            sampler=_sampler(9),
            plot=False,
        )
        # The second study at offset=50 was seeded by nothing (the first is at 0), so
        # only its own three samples are seeds now.
        assert by_offset[50.0].n_warm_start_trials == 0
        assert by_offset[100.0].n_warm_start_trials == 0
        assert sorted(t.value for t in _warm(result)) == pytest.approx(
            sorted(t.value for t in by_offset[50.0].study.trials)
        )
        assert result.best_value >= 50.2 - 1e-9

    def test_another_tag_gives_no_seed(self):
        bench = bn.Bench("warm_tag", OffsetLoss(), run_cfg=_run_cfg())
        bench.optimize(input_vars=["x"], result_vars=["loss"], n_trials=3, tag="a", plot=False)
        other = bench.optimize(
            input_vars=["x"], result_vars=["loss"], n_trials=1, tag="b", plot=False
        )
        same = bench.optimize(
            input_vars=["x"], result_vars=["loss"], n_trials=1, tag="a", plot=False
        )
        assert other.n_warm_start_trials == 0
        assert same.n_warm_start_trials == 3

    def test_a_table_that_does_not_record_the_constant_gives_no_seed(self, caplog):
        """A table measured outside bencher says nothing of ``offset``: its samples are
        not known to be at the study's constant, so they are no seed."""
        bench = bn.Bench("warm_const_table", OffsetLoss(), run_cfg=_run_cfg())
        loss = bn.ResultFloat("ul", bn.OptDir.minimize)
        loss.name = "loss"
        df = pd.DataFrame({"x": [0.0, 0.5], "loss": [0.2, 0.45]})
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x"], [loss]))
        with caplog.at_level(logging.INFO, logger="bencher"):
            result = bench.optimize(
                input_vars=["x"],
                result_vars=["loss"],
                const_vars={"offset": 50.0},
                n_trials=1,
                plot=False,
            )
        assert result.n_warm_start_trials == 0
        assert result.best_value >= 50.2 - 1e-9
        assert len(_left_out_lines(caplog)) == 1

    def test_a_table_with_the_constant_as_a_column_seeds_its_matching_rows(self):
        bench = bn.Bench("warm_const_table_col", OffsetLoss(), run_cfg=_run_cfg())
        loss = bn.ResultFloat("ul", bn.OptDir.minimize)
        loss.name = "loss"
        df = pd.DataFrame(
            {"x": [0.0, 0.5, 0.0], "offset": [0.0, 50.0, 50.0], "loss": [0.2, 50.45, 50.2]}
        )
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x", "offset"], [loss]))
        result = bench.optimize(
            input_vars=["x"],
            result_vars=["loss"],
            const_vars={"offset": 50.0},
            n_trials=1,
            sampler=_sampler(),
            plot=False,
        )
        assert sorted(t.value for t in _warm(result)) == pytest.approx([50.2, 50.45])
        assert set(result.best_params) == {"x"}

    def test_two_objectives_under_another_constant_take_no_seed(self):
        bench = bn.Bench("warm_const_multi", OffsetTwoObjectives(), run_cfg=_run_cfg())
        bench.optimize(input_vars=["x"], n_trials=4, sampler=_sampler(), plot=False)
        result = bench.optimize(
            input_vars=["x"],
            const_vars={"offset": 50.0},
            n_trials=2,
            sampler=_sampler(1),
            plot=False,
        )
        assert result.n_warm_start_trials == 0
        for trial in result.best_trials:
            assert min(trial.values) >= 50.0

    def test_the_sample_cache_keeps_a_study_under_another_constant_apart(self):
        bench = bn.Bench("warm_const_cache", OffsetLoss(), run_cfg=_run_cfg(cache=True))
        bench.optimize(
            input_vars=["x"], result_vars=["loss"], n_trials=4, sampler=_sampler(), plot=False
        )
        result = bench.optimize(
            input_vars=["x"],
            result_vars=["loss"],
            const_vars={"offset": 50.0},
            n_trials=1,
            sampler=_sampler(1),
            plot=False,
        )
        assert result.best_value >= 50.2 - 1e-9

    def test_best_params_hold_only_the_searched_inputs(self):
        """A seed from a sweep carried ``repeat`` as a param, so a seeded best did too."""
        bench = bn.Bench("warm_params", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], auto_plot=False)
        result = bench.optimize(
            input_vars=["x"], result_vars=["loss"], n_trials=1, sampler=_sampler(), plot=False
        )
        assert result.best_value == pytest.approx(0.2)
        assert set(result.best_params) == {"x"}


# ---------------------------------------------------------------------------
# Defect 2: an aggregate study is seeded only with values aggregated its own way
# ---------------------------------------------------------------------------


class TestWarmStartAggregate:
    def test_an_aggregate_study_is_seeded_with_the_mean_over_a_sweeps_seeds(self):
        """Reproduced: each per-seed sample became a trial, so the study reported -10
        (one seed of x=0) where the best mean over the seeds is 0."""
        bench = bn.Bench("warm_agg_grid", SeedLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x", "seed"], auto_plot=False)
        result = bench.optimize(aggregate=["seed"], n_trials=1, sampler=_sampler(), plot=False)
        assert result.best_value >= -1e-9
        assert set(result.best_params) == {"x"}
        warm = _warm(result)
        assert len(warm) == 5  # one trial per design, not one per sample
        for trial in warm:
            assert trial.value == pytest.approx(trial.params["x"] ** 2)

    def test_an_aggregate_study_is_seeded_from_an_earlier_aggregate_study(self):
        bench = bn.Bench("warm_agg_study", SeedLoss(), run_cfg=_run_cfg())
        first = bench.optimize(aggregate=["seed"], n_trials=4, sampler=_sampler(), plot=False)
        second = bench.optimize(aggregate=["seed"], n_trials=1, sampler=_sampler(1), plot=False)
        assert second.best_value >= -1e-9
        assert set(second.best_params) == {"x"}
        warm = _warm(second)
        assert len(warm) == len({t.params["x"] for t in first.study.trials})
        for trial in warm:
            assert trial.value == pytest.approx(trial.params["x"] ** 2)

    def test_an_incomplete_group_gives_no_seed(self, caplog):
        """A design measured at two of the three seeds has no mean the study would read."""
        bench = bn.Bench("warm_agg_partial", SeedLoss(), run_cfg=_run_cfg())
        loss = bn.ResultFloat("ul", bn.OptDir.minimize)
        loss.name = "loss"
        df = pd.DataFrame({"x": [0.0, 0.0], "seed": [0, 1], "loss": [-10.0, 0.0]})
        bench.results.append(bn.BenchResult.from_dataframe(df, ["x", "seed"], [loss]))
        with caplog.at_level(logging.INFO, logger="bencher"):
            result = bench.optimize(
                input_vars=["x", "seed"], aggregate=["seed"], n_trials=1, plot=False
            )
        assert result.n_warm_start_trials == 0
        assert result.best_value >= -1e-9
        lines = _left_out_lines(caplog)
        assert len(lines) == 1
        assert "2" in lines[0]

    def test_a_study_with_more_repeats_than_the_sweep_takes_no_seed(self):
        bench = bn.Bench("warm_agg_repeats", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], auto_plot=False)
        result = bench.optimize(
            input_vars=["x"], result_vars=["loss"], repeats=2, n_trials=1, plot=False
        )
        assert result.n_warm_start_trials == 0

    def test_a_study_with_repeats_is_seeded_once_per_design(self):
        cfg = _run_cfg()
        cfg.repeats = 3
        bench = bn.Bench("warm_agg_repeats_ok", OffsetLoss(), run_cfg=cfg)
        bench.plot_sweep(input_vars=["x"], auto_plot=False)
        result = bench.optimize(
            input_vars=["x"], result_vars=["loss"], repeats=2, n_trials=1, plot=False
        )
        warm = _warm(result)
        assert len(warm) == 5
        assert set(result.best_params) == {"x"}
        for trial in warm:
            assert trial.value == pytest.approx(0.2 + trial.params["x"] ** 2)

    def test_the_sample_cache_seeds_an_aggregate_study_with_the_mean(self):
        """The same defect in the sample-cache warm start: it read each seed's sample
        as one trial, with ``seed`` as a param."""
        bench = bn.Bench("warm_agg_cache", SeedLoss(), run_cfg=_run_cfg(cache=True))
        bench.plot_sweep(input_vars=["x", "seed"], auto_plot=False)
        bench.results.clear()  # leave the sample cache as the only seed
        result = bench.optimize(
            input_vars=["x", "seed"],
            aggregate=["seed"],
            n_trials=1,
            sampler=_sampler(),
            plot=False,
        )
        assert result.best_value >= -1e-9
        assert set(result.best_params) == {"x"}
        warm = _warm(result)
        assert len(warm) == 5
        for trial in warm:
            assert trial.value == pytest.approx(trial.params["x"] ** 2)

    def test_two_objectives_are_seeded_with_their_means(self):
        bench = bn.Bench("warm_agg_multi", SeedTwoObjectives(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x", "seed"], auto_plot=False)
        result = bench.optimize(aggregate=["seed"], n_trials=1, sampler=_sampler(), plot=False)
        warm = _warm(result)
        assert len(warm) == 5
        for trial in warm:
            x = trial.params["x"]
            assert trial.values == pytest.approx([x**2, (x - 2) ** 2])
            assert set(trial.params) == {"x"}


# ---------------------------------------------------------------------------
# A sample outside the study's search space is no seed; the others still are
# ---------------------------------------------------------------------------


class TestWarmStartSearchSpace:
    def test_a_float_sample_outside_the_bounds_does_not_drop_the_samples_inside(self, caplog):
        """Reproduced: x=-1 outside [0.25, 1] failed the whole result, so the study took
        no seed at all, where the samples at x=0.5 and x=1 are designs it measures."""
        bench = bn.Bench("warm_space_float", OffsetLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["x"], auto_plot=False)
        with caplog.at_level(logging.INFO, logger="bencher"):
            result = bench.optimize(
                input_vars=[OffsetLoss.param.x.with_bounds(0.25, 1)],
                result_vars=["loss"],
                n_trials=1,
                sampler=_sampler(),
                plot=False,
            )
        assert sorted(t.params["x"] for t in _warm(result)) == pytest.approx([0.5, 1.0])
        assert result.n_warm_start_trials == 2
        assert result.best_value == pytest.approx(0.45)
        lines = _left_out_lines(caplog)
        assert len(lines) == 1
        assert "3 outside the study's search space (x)" in lines[0]

    def test_an_int_sample_outside_the_bounds_is_no_seed(self):
        bench = bn.Bench("warm_space_int", SeedLoss(), run_cfg=_run_cfg())
        bench.plot_sweep(input_vars=["seed"], auto_plot=False)
        result = bench.optimize(
            input_vars=[SeedLoss.param.seed.with_bounds(1, 2)],
            result_vars=["loss"],
            n_trials=1,
            sampler=_sampler(),
            plot=False,
        )
        assert sorted(t.params["seed"] for t in _warm(result)) == [1, 2]
        assert result.best_value == pytest.approx(0.0)
