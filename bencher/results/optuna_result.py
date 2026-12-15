from __future__ import annotations

import logging
from copy import deepcopy
from itertools import product as iter_product
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from bencher.optional_deps import full_install_required, optuna, pn
from bencher.optuna_conversions import (
    _append_safe,
    _append_safe_sized,
    optuna_grid_search,
    param_importance,
    summarise_trial,
    sweep_var_to_optuna_dist,
    sweep_var_to_suggest,
)
from bencher.results.bench_result_base import BenchResultBase, ReduceType
from bencher.results.render_failure import HeldRenderFailures, enclosing_render_failures

# NOTE: `optuna.visualization` pulls in sklearn's fANOVA evaluator (~3s at
# import). It is only used inside collect_optuna_plots(), so import it lazily there.
from bencher.utils import hmap_canonical_input
from bencher.variables.inputs import BoolSweep, PointsSweep, _point_keys
from bencher.variables.time import TimeEvent, TimeSnapshot

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from optuna.trial import FrozenTrial, Trial
    from param import Parameter

    from bencher.variables.sweep_base import SweepBase

logger = logging.getLogger(__name__)

# optuna's plot_pareto_front draws at most three objectives.
MAX_PARETO_OBJECTIVES = 3
# Above this many lines the best-parameters summary gets a scrolling fixed-height box.
SCROLL_PARAM_LINES = 30


def _evaluate_over_non_optimized(
    worker: Callable[..., dict[str, Any]],
    opt_kwargs: dict[str, Any],
    non_opt_vars: Sequence[SweepBase],
    result_vars: Sequence[Parameter],
) -> tuple[float, ...]:
    """Evaluate worker across all combinations of non-optimized vars and return mean results."""
    non_opt_value_lists = [iv.values() for iv in non_opt_vars]
    all_results = []
    for combo in iter_product(*non_opt_value_lists):
        call_kwargs = dict(opt_kwargs)
        for iv, val in zip(non_opt_vars, combo, strict=True):
            call_kwargs[iv.name] = val
        all_results.append(worker(**call_kwargs))

    aggregated = []
    for rv in result_vars:
        values = [res[rv.name] for res in all_results]
        arr = np.asarray(values)
        if not np.issubdtype(arr.dtype, np.number):
            raise TypeError(
                f"Result variable '{rv.name}' must be numeric to aggregate over "
                f"non-optimized variable combinations, but got dtype {arr.dtype}"
            )
        aggregated.append(float(np.nanmean(arr)))
    return tuple(aggregated)


def _with_point_columns(df: pd.DataFrame, trial_vars: list[Parameter]) -> pd.DataFrame:
    """Give *df* a column per point input, for the points sweeps in *trial_vars*.

    The inputs are coordinates along the point dim, so they are already columns,
    except when a one-point result was squeezed: then they are scalar coords, which
    ``to_dataframe`` drops.
    """
    for var in trial_vars:
        if not isinstance(var, PointsSweep):
            continue
        pts = var.values()
        by_label = {str(p): p.inputs for p in pts}
        for key in _point_keys(var):
            if key in df.columns:
                continue
            if var.name in df.columns:
                df[key] = [by_label[str(label)][key] for label in df[var.name]]
            elif len(pts) == 1:
                df[key] = pts[0].inputs[key]
    return df


def _expand_points_sweeps(
    trial_vars: list[Parameter], point_vars: Mapping[str, Parameter]
) -> list[Parameter]:
    """Replace each points sweep in *trial_vars* by the sweep vars of its inputs."""
    out: list[Parameter] = []
    for var in trial_vars:
        if not isinstance(var, PointsSweep):
            out.append(var)
            continue
        missing = [k for k in _point_keys(var) if k not in point_vars]
        if missing:
            raise ValueError(f"the points of '{var.name}' set {missing}, which the study lacks")
        out.extend(point_vars[k] for k in _point_keys(var))
    return out


def _aggregate_non_optimized(
    df: pd.DataFrame,
    opt_vars: Sequence[SweepBase],
    non_opt_vars: Sequence[SweepBase],
    target_names: Sequence[str],
) -> pd.DataFrame:
    """Group DataFrame by optimized vars and average target columns over non-optimized vars."""
    if not (non_opt_vars and opt_vars and target_names):
        return df
    group_cols = [v.name for v in opt_vars if v.name in df.columns]
    if not group_cols:
        return df
    agg_cols = [t for t in target_names if t in df.columns]
    if not agg_cols:
        return df
    return df.groupby(group_cols, as_index=False)[agg_cols].mean()


def _study_has_multiple_params(study: optuna.Study) -> bool:
    """True when the study has >1 trial parameter, making importance meaningful."""
    return bool(study.trials) and len(study.trials[0].params) > 1


def _time_snapshot_to_float(val: Any) -> float | None:
    """Convert a TimeSnapshot value to a POSIX timestamp, or None to skip it."""
    # df.dropna() already removes NaT rows; this keeps a missing time out of optuna
    # if that ever changes (pd.NaT has .timestamp(), which raises).
    if pd.isna(val):
        return None
    if hasattr(val, "timestamp"):
        return val.timestamp()
    if isinstance(val, np.datetime64):
        return val.astype("datetime64[s]").astype(float)
    return None


class OptunaResult(BenchResultBase):
    def to_optuna_plots(self, **kwargs: Any) -> list[pn.pane.panel]:
        """Create an optuna summary from the benchmark results.

        Returns:
            list[pn.pane.panel]: A list of optuna plot summarising the benchmark process
        """
        return self.collect_optuna_plots(**kwargs)

    def to_optuna_from_results(
        self,
        worker: Callable[..., dict[str, Any]],
        n_trials: int = 100,
        extra_results: list[OptunaResult] | None = None,
        sampler: optuna.samplers.BaseSampler | None = None,
    ) -> optuna.Study:
        directions = [rv.direction for rv in self.bench_cfg.optuna_targets(True)]

        if sampler is None:
            sampler = optuna.samplers.TPESampler()

        study = optuna.create_study(
            sampler=sampler, directions=directions, study_name=self.bench_cfg.title
        )

        # add already calculated results
        results_list = extra_results if extra_results is not None else [self]
        for res in results_list:
            if len(res.ds.sizes) > 0:
                study.add_trials(res.bench_results_to_optuna_trials(False))

        opt_vars, non_opt_vars = self.bench_cfg.partition_input_vars(self.bench_cfg.input_vars)

        if not opt_vars:
            raise ValueError(
                "At least one input variable must have optimize=True for Optuna optimization."
            )

        def wrapped(trial: Trial) -> tuple:
            kwargs = {iv.name: sweep_var_to_suggest(iv, trial) for iv in opt_vars}

            if not non_opt_vars:
                result = worker(**kwargs)
                return tuple(result[rv.name] for rv in self.bench_cfg.result_vars)

            return _evaluate_over_non_optimized(
                worker, kwargs, non_opt_vars, self.bench_cfg.result_vars
            )

        study.optimize(wrapped, n_trials=n_trials)
        return study

    def bench_results_to_optuna_trials(
        self, include_meta: bool = True, target_names: list[str] | None = None
    ) -> list:
        """Convert an xarray dataset to optuna trials so optuna can further optimise or plot.

        Args:
            include_meta (bool): When True, include all variables (inputs + meta like repeat
                and over_time) as trial parameters for importance analysis. When False, use
                only input variables with partition/aggregation via the optimize flag.
            target_names: The objectives each trial should carry values for, in order.
                Defaults to every directional result var of this result's own config.
                A caller seeding a *study* must pass that study's targets: a trial's
                values are positional against the study's directions, so a sweep that
                records more objectives than the study searches would seed values in
                the wrong slots -- or, with a differing count, be rejected outright.

        Returns:
            list[optuna.trial.FrozenTrial]: Optuna trials derived from benchmark results.

        Raises:
            ValueError: if *target_names* names a result this sweep did not record, or
                the sweep has a points sweep (it has no distribution).
        """
        return self._optuna_trials(include_meta, target_names)

    def _optuna_trials(
        self,
        include_meta: bool = True,
        target_names: list[str] | None = None,
        *,
        point_vars: Mapping[str, Parameter] | None = None,
    ) -> list:
        """:meth:`bench_results_to_optuna_trials`, for a study that this result seeds.

        Args:
            include_meta (bool): When True, include all variables (inputs + meta like repeat
                and over_time) as trial parameters for importance analysis. When False, use
                only input variables with partition/aggregation via the optimize flag.
            target_names: The objectives each trial should carry values for, in order.
                Defaults to every directional result var of this result's own config.
                A caller seeding a *study* must pass that study's targets: a trial's
                values are positional against the study's directions, so a sweep that
                records more objectives than the study searches would seed values in
                the wrong slots -- or, with a differing count, be rejected outright.
            point_vars: The sweep variables of a study that this result seeds, by name.
                When given (with *include_meta*), a points sweep becomes the real
                inputs of its points, with the study's distributions, and a sample
                outside them is skipped with a warning. A points sweep itself has no
                distribution, so without *point_vars* it raises ``ValueError``.

        Returns:
            list[optuna.trial.FrozenTrial]: Optuna trials derived from benchmark results.

        Raises:
            ValueError: if *target_names* names a result this sweep did not record, or
                a point input that is not in *point_vars*.
        """
        if target_names is None:
            target_names = self.bench_cfg.optuna_targets()
        else:
            recorded = set(self.bench_cfg.optuna_targets())
            missing = [name for name in target_names if name not in recorded]
            if missing:
                raise ValueError(
                    f"cannot build trials for {missing}: this sweep recorded {sorted(recorded)}"
                )

        if include_meta:
            # Importance analysis: every raw data point becomes a trial with all vars
            df = self.to_dataset(reduce=ReduceType.NONE, deep=False).to_dataframe().reset_index()
            trial_vars = list(self.bench_cfg.all_vars)
            if point_vars is not None:
                df = _with_point_columns(df, trial_vars)
                trial_vars = _expand_points_sweeps(trial_vars, point_vars)
        else:
            # Optimization mode: partition by optimize flag, aggregate non-optimized
            input_vars = self.bench_cfg.input_vars
            df = self.to_dataset(reduce=ReduceType.AUTO, deep=False).to_dataframe().reset_index()
            opt_vars, non_opt_vars = self.bench_cfg.partition_input_vars(input_vars)

            if not opt_vars:
                raise ValueError(
                    "At least one input variable must have optimize=True for Optuna optimization."
                )

            df = _aggregate_non_optimized(df, opt_vars, non_opt_vars, target_names)
            trial_vars = opt_vars

        if any(isinstance(iv, PointsSweep) for iv in self.bench_cfg.input_vars):
            # A points result pads a point that has fewer repeats than the largest
            # with rows that hold no result at all: those rows are not samples.
            result_cols = [rv.name for rv in self.bench_cfg.result_vars if rv.name in df.columns]
            if result_cols:
                df = df[~df[result_cols].isna().all(axis=1)]
        rows_before = len(df)
        has_nan = df.isna().any(axis=1)
        nan_columns = [str(c) for c in df.columns if df.loc[has_nan, c].isna().any()]
        df = df.dropna()
        rows_after = len(df)
        if rows_after < rows_before:
            # A NaN in any column, a result the study does not search included,
            # keeps the sample out. Say how many, so a short warm start is explained.
            logger.warning(
                "%d of %d samples give no Optuna trial: they hold NaN in %s",
                rows_before - rows_after,
                rows_before,
                nan_columns,
            )

        distributions = {}
        for i in trial_vars:
            distributions[i.name] = sweep_var_to_optuna_dist(i)

        trials = []
        for row in df.iterrows():
            params = {}
            values = []
            for i in trial_vars:
                if isinstance(i, TimeSnapshot):
                    ts = _time_snapshot_to_float(row[1][i.name])
                    if ts is None:
                        continue
                    params[i.name] = ts
                elif isinstance(i, TimeEvent):
                    params[i.name] = str(row[1][i.name])
                elif isinstance(i, BoolSweep):
                    val = row[1][i.name]
                    if isinstance(val, str):
                        params[i.name] = val.lower() == "true"
                    else:
                        params[i.name] = bool(val)
                else:
                    params[i.name] = row[1][i.name]

            values.extend(row[1][r] for r in target_names)

            try:
                trial = optuna.trial.create_trial(
                    params=params,
                    distributions=distributions,
                    values=values,
                )
            except ValueError:
                if point_vars is None:
                    raise
                # A chosen point need not lie inside the study's search space.
                continue
            trials.append(trial)
        if point_vars is not None and len(trials) < len(df):
            logger.warning(
                "Warm start skipped %d of %d samples of '%s': their inputs are outside "
                "the study's search space",
                len(df) - len(trials),
                len(df),
                self.bench_cfg.title,
            )
        return trials

    def bench_result_to_study(self, include_meta: bool) -> optuna.Study:
        trials = self.bench_results_to_optuna_trials(include_meta)
        trial_vars = list(self.bench_cfg.all_vars) if include_meta else None
        study = optuna_grid_search(self.bench_cfg, trial_vars=trial_vars)
        optuna.logging.set_verbosity(optuna.logging.CRITICAL)
        import warnings

        # /usr/local/lib/python3.10/dist-packages/optuna/samplers/_grid.py:224: UserWarning: over_time contains a value with the type of <class 'pandas._libs.tslibs.timestamps.Timestamp'>, which is not supported by `GridSampler`. Please make sure a value is `str`, `int`, `float`, `bool` or `None` for persistent storage.
        # remove optuna gridsearch warning as we are not using their gridsearch because it has the most inexplicably terrible performance I have ever seen in my life. How can a for loop of 400 iterations start out with 100ms per loop and increase to greater than a 1000ms after 250ish iterations!?!?!??!!??!
        # Ignored only inside this block: a process-wide filter dropped every later
        # UserWarning, RenderFailedWarning included, also under `-W error`.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            study.add_trials(trials)
        return study

    def get_best_trial_params(self, canonical: bool = False) -> dict[str, Any] | tuple:
        studies = self.bench_result_to_study(False)
        out = studies.best_trials[0].params
        if canonical:
            return hmap_canonical_input(out)
        return out

    def get_pareto_front_params(self) -> list[dict[str, Any]]:
        return [p.params for p in self.studies[0].trials]

    def collect_optuna_plots(
        self,
        pareto_width: float | None = None,
        pareto_height: float | None = None,
    ) -> pn.pane.panel:
        """Use optuna to plot various summaries of the optimisation.

        Args:
            pareto_width: Optional width for the pareto front plot.
            pareto_height: Optional height for the pareto front plot.

        Returns:
            pn.pane.panel: A panel with optuna visualisations.
        """
        with full_install_required():
            from optuna.visualization import (
                plot_optimization_history,
                plot_param_importances,
                plot_pareto_front,
            )

        try:
            self.studies = [self.bench_result_to_study(True)]
        except Exception as e:
            logger.exception("Optuna study creation failed")
            return pn.Column(pn.pane.Markdown(f"**Optuna study creation failed**: {e}"))
        tab_names = ["Analysis"]
        if self.bench_cfg.repeats > 1:
            try:
                self.studies.append(self.bench_result_to_study(False))
                tab_names = ["With Repeats", "Without Repeats"]
            except Exception:
                logger.exception("Optuna without-repeats study creation failed")
                tab_names = ["Analysis (without-repeats study failed)"]

        plot_w = self.bench_cfg.plot_width or self.bench_cfg.plot_size or 600
        target_names = self.bench_cfg.optuna_targets()
        study_panes = []
        # Held, so that under `-W error` a failed plot does not stop the later ones.
        # Inside an enclosing rendering loop, that loop's holder releases them.
        enclosing = enclosing_render_failures()
        failures = enclosing if enclosing is not None else HeldRenderFailures()
        try:
            for study, tab_name in zip(self.studies, tab_names, strict=True):
                study_pane = pn.Column()
                param_str = []

                if len(target_names) > 1:
                    # --- Per-objective columns: optimization history ---
                    history_row = pn.Row()
                    for idx, tgt in enumerate(target_names):

                        def _target_hist(t: FrozenTrial, i: int = idx) -> float:
                            return t.values[i]

                        col = pn.Column(pn.pane.Markdown(f"## {tgt}"))
                        _append_safe_sized(
                            col,
                            plot_optimization_history,
                            plot_w,
                            study,
                            target=_target_hist,
                            target_name=tgt,
                            failures=failures,
                        )
                        history_row.append(col)
                    study_pane.append(history_row)

                    # --- Parameter importance (all inputs, per objective target) ---
                    if _study_has_multiple_params(study):
                        try:
                            study_pane.append(param_importance(self.bench_cfg, study, plot_w))
                        except RuntimeError as e:
                            study_pane.append(f"Error generating parameter importance: {e!s}")

                    # --- Pareto Front ---
                    if self.bench_cfg.post_description:
                        study_pane.append(pn.pane.Markdown(self.bench_cfg.post_description))
                    if len(target_names) <= MAX_PARETO_OBJECTIVES:
                        _append_safe(
                            study_pane,
                            plot_pareto_front,
                            study,
                            target_names=target_names,
                            include_dominated_trials=False,
                            failures=failures,
                        )
                    else:
                        logger.info("plotting pareto front of first 3 result variables")
                        _append_safe(
                            study_pane,
                            plot_pareto_front,
                            study,
                            targets=lambda t: (t.values[0], t.values[1], t.values[2]),
                            target_names=target_names[:3],
                            include_dominated_trials=False,
                            failures=failures,
                        )
                        if pareto_width is not None and hasattr(study_pane[-1], "width"):
                            study_pane[-1].width = pareto_width
                        if pareto_height is not None and hasattr(study_pane[-1], "height"):
                            study_pane[-1].height = pareto_height

                    param_str.append(
                        f"    Number of trials on the Pareto front: {len(study.best_trials)}"
                    )
                    for t in study.best_trials:
                        param_str.extend(summarise_trial(t, self.bench_cfg))

                else:
                    _append_safe_sized(
                        study_pane,
                        plot_optimization_history,
                        plot_w,
                        study,
                        failures=failures,
                    )

                    if _study_has_multiple_params(study):
                        try:
                            study_pane.append(
                                plot_param_importances(study, target_name=target_names[0])
                            )
                        except RuntimeError as e:
                            study_pane.append(
                                pn.pane.Markdown(f"**Parameter importance unavailable**: {e}")
                            )

                    param_str.extend(summarise_trial(study.best_trial, self.bench_cfg))

                kwargs = (
                    {"height": 500, "scroll": True} if len(param_str) > SCROLL_PARAM_LINES else {}
                )

                param_str = "\n".join(param_str)
                study_pane.append(
                    pn.Row(
                        pn.pane.Markdown(f"## Best Parameters\n```text\n{param_str}"),
                        **kwargs,
                    ),
                )

                study_panes.append((tab_name, study_pane))
        except BaseException:
            if enclosing is None:
                failures.release_on_error()
            raise
        if enclosing is None:
            failures.release()

        if len(study_panes) == 1:
            return study_panes[0][1]
        return pn.Tabs(*study_panes)

    def deep(self) -> OptunaResult:  # pragma: no cover
        """Return a deep copy of these results."""
        return deepcopy(self)

    def get_best_holomap(self, name: str | None = None) -> Any:
        return self.get_hmap(name)[self.get_best_trial_params(True)]
