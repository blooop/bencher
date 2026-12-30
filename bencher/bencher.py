from __future__ import annotations

import logging
import os
import tempfile
import warnings
from collections.abc import Mapping
from concurrent.futures import as_completed
from contextlib import suppress
from copy import deepcopy
from functools import cache, partial
from itertools import combinations, product
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bencher.bench_cfg import BenchCfg, BenchRunCfg, DimsCfg
from bencher.bench_plot_server import BenchPlotServer
from bencher.bench_report import BenchReport
from bencher.blob_store import collect_cache_dir, record_blob_cache_dir
from bencher.cache_management import DEFAULT_CACHE_SIZE_BYTES, ensure_cache_version
from bencher.execution import current_execution
from bencher.history import OnHistoryReset, config_summary as history_config_summary
from bencher.job import (
    Executors,
    FutureCache,
    Job,
    JobFuture,
    Pending,
    normalize_catch,
    normalize_executor,
)
from bencher.launch_env import (
    caches_disabled_by_env,
    check_no_forbidden_code,
    result_path_from_env,
)
from bencher.optional_deps import (
    FULL_INSTALL_COMMAND,
    PLOTTING_INSTALLED,
    full_install_required,
    optuna,
    pn,
)
from bencher.optuna_conversions import sweep_var_to_suggest
from bencher.regression import (
    RegressionError,
    detect_regressions,
    warn_if_drift_test_unavailable,
)
from bencher.result_collector import ResultCollector
from bencher.results.bench_result import BenchResult
from bencher.results.optimize_result import Aggregation, OptimizeResult
from bencher.results.render_failure import held_render_failures
from bencher.results.rerun_timeline import (
    READOUT_SCATTER_ATTR,
    READOUT_SCATTER_DIRECTIONS_ATTR,
    READOUT_SCATTER_TITLE_ATTR,
)
from bencher.sample_order import SampleOrder
from bencher.source_link import source_of
from bencher.sweep_executor import (
    SweepExecutor,
    _resolve_point_inputs,
    validate_declared_vars,
    worker_kwargs_wrapper,
)
from bencher.sweep_timings import SweepTimings, phase_timer
from bencher.utils import (
    AGG_FN_MAP,
    AggFn,
    normalize_agg_fn,
    params_to_str,
    resolve_aggregate,
    sample_cache_key,
)
from bencher.variables.inputs import IntSweep, PointsSweep, _point_keys
from bencher.variables.parametrised_sweep import ParametrizedSweep
from bencher.variables.results import SCALAR_RESULT_TYPES, ResultFloat, ResultHmap
from bencher.warm_start import (
    OTHER_TAG,
    WARM_STARTED,  # noqa: F401 - re-exported: tests and callers read it here
    LeftOut,
    SeedSpec,
    samples_of_result,
    seeds_from_samples,
)
from bencher.worker_job import WorkerJob

# Import helper classes
from bencher.worker_manager import WorkerManager

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    import numpy as np
    import param
    import xarray as xr
    from param import Parameter

    from bencher.variables.time import TimeBase

logger = logging.getLogger(__name__)

# Customize the formatter
formatter = logging.Formatter("%(levelname)s: %(message)s")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")


for handler in logging.root.handlers:
    handler.setFormatter(formatter)


# The dimension plot_pareto_front sweeps: a design's position along the front.
PARETO_RANK = "pareto_rank"


def _log_precision(bench_res: BenchResult) -> None:
    """Log, per scalar metric, the per-cell n and the change one cell can tell from noise."""
    if not logger.isEnabledFor(logging.INFO):
        return
    from bencher.report_export import _metric_precision, _precision_line, _snapshot_ds

    ds = _snapshot_ds(bench_res)
    for rv in bench_res.bench_cfg.result_vars:
        if not isinstance(rv, SCALAR_RESULT_TYPES) or rv.name not in ds:
            continue
        precision = _metric_precision(ds[rv.name])
        if precision is not None and precision["cells"]:
            logger.info(_precision_line(rv.name, precision, getattr(rv, "units", None)))


@cache
def _warn_collected_without_plots() -> None:
    # Cached, not left to the warnings registry: any warnings.catch_warnings() block
    # that runs between two sweeps resets the registry, and the warning repeats.
    warnings.warn(
        "bencher: the plotting packages are not installed (a light install), so "
        f"the sweep was collected without plots. `{FULL_INSTALL_COMMAND}` adds them.",
        stacklevel=4,
    )


def _pareto_design(trial: optuna.trial.FrozenTrial, searched: list) -> dict:
    """The searched inputs of *trial*, which is the design it stands for.

    Only the searched inputs, never other params a trial may carry: the aggregated
    dims are swept beside the rank, and handing them to the worker as well collides
    with that. (Warm start seeds a trial with the searched inputs only; this keeps
    the front safe from a trial that a caller added to the study by hand.)

    Raises:
        ValueError: if *trial* carries no value for one of the *searched* inputs,
            which a trial seeded by a narrower sweep does not.
    """
    missing = [iv.name for iv in searched if iv.name not in trial.params]
    if missing:
        raise ValueError(
            f"trial {trial.number} is on the front but names no {missing}, so the "
            "design it stands for cannot be re-evaluated; it was seeded from a sweep "
            "that did not search those inputs (see optimize(warm_start=...))"
        )
    return {iv.name: trial.params[iv.name] for iv in searched}


class _ParetoFrontWorker:
    """Evaluate the design at a rank, as :meth:`Bench.plot_pareto_front` sweeps them.

    A class and not a closure so that it pickles: ``Executors.MULTIPROCESSING`` sends
    the worker to its pool, and a function defined inside a method cannot be looked up
    there ("Can't get local object"), which took the whole front down on any bench
    configured for it.

    Attributes:
        worker: The bench's own worker, called with the design and whatever the front
            sweeps beside the rank.
        designs: One design per rank, in front order.
    """

    # callable_name() falls back to str() for an object with no __name__, which for an
    # instance is its address -- and that reaches plot-filter keys.
    __name__ = "pareto_front_worker"

    def __init__(self, worker: Callable, designs: list[dict]) -> None:
        self.worker = worker
        self.designs = designs

    def __call__(self, **kwargs: Any) -> dict:
        return self.worker(**self.designs[kwargs.pop(PARETO_RANK)], **kwargs)


def _agg_job_args(kwargs: dict, agg_vars: list | None, combo: tuple) -> dict:
    """Build job_args dict by merging Optuna-suggested kwargs with aggregate combo values."""
    job_args = dict(kwargs)
    if agg_vars:
        for v, val in zip(agg_vars, combo, strict=True):
            job_args[v.name] = val
    return job_args


class SampleErrorPolicyError(Exception):
    """Raised after a sweep completes when too many samples were caught.

    Deliberately raised *after* the dataset and report are assembled, so the
    partial results are still on disk when it fires; losing the artifact would
    defeat the point of catching in the first place.
    """


def validate_sample_error_policy(policy: bool | float) -> float | None:
    """Validate ``fail_on_sample_error`` and return its threshold, if it has one.

    Returns ``None`` for the two policies that are not a fraction: off (falsy) and
    ``True`` (fail on any failure). Called both from ``plot_sweep``, so a typo'd
    threshold costs milliseconds rather than a whole sweep, and from
    :func:`_enforce_sample_error_policy`, so the enforcement stays self-contained
    for callers that reach it directly.
    """
    if not policy:  # False, None, 0, 0.0 -- the policy is simply off
        return None
    if policy is True:
        return None
    # bool is a subclass of int, so a bare 1 is truthy, is *not* True, and would
    # otherwise silently become the 1.0 threshold -- "raise only if every sample
    # failed", the near-opposite of the "raise if any failed" the caller almost
    # certainly meant by writing 1. Both readings are defensible, which is why
    # this refuses to pick one. Floats are unambiguous and stay allowed, so
    # 1.0 still means 100%.
    if isinstance(policy, int):
        # ValueError, not the TypeError ruff's TRY004 suggests: int is inside this
        # field's bool | float contract, so the type is fine and the *value* is what
        # cannot be resolved to one meaning.
        raise ValueError(  # noqa: TRY004
            "fail_on_sample_error must be True/False or a float in (0, 1]; got the "
            f"integer {policy!r}, which is ambiguous -- use True to fail on any "
            f"failed sample, or {float(policy)!r} to fail at that failed fraction"
        )
    threshold = float(policy)
    if not 0.0 < threshold <= 1.0:
        raise ValueError(
            f"fail_on_sample_error must be True/False or a float in (0, 1], got {policy!r}"
        )
    return threshold


def _enforce_sample_error_policy(bench_res: BenchResult, policy: bool | float) -> None:
    """Fail the run if ``fail_on_sample_error`` says the failures are the story.

    ``True`` fails on any caught sample; a float in (0, 1] fails when the failed
    fraction reaches it, which is what lets a project tolerate a flake and still
    fail a run made of flakes. This is the half of plan 21 that makes ``catch=``
    safe to use unattended.

    Only called for a run that actually sampled: on a benchmark-result cache hit
    the loaded result carries the *previous* run's failure counts, and failing the
    current run on them would raise for a run whose worker never executed -- see
    ``run_sweep``.
    """
    # The threshold is validated before the "did anything fail?" early return.
    # Checking it afterwards means a typo'd threshold is inert on every clean run
    # and only surfaces once a sample happens to fail -- reporting a *config*
    # error at the one moment the caller is trying to read a *sample* failure.
    threshold = validate_sample_error_policy(policy)
    if not policy or not bench_res.n_failed:
        return
    n, frac = bench_res.n_failed, bench_res.failed_fraction
    # Branch on the *parsed* policy rather than re-testing `policy is True`: the two
    # produce the same partition (the falsy policies already returned above, so True is
    # the only remaining policy without a threshold), but only this spelling tells a
    # reader -- or a type checker -- that `threshold` is a float below.
    if threshold is None:
        raise SampleErrorPolicyError(
            f"{n} sample(s) failed and were caught; fail_on_sample_error=True"
        )
    if frac >= threshold:
        raise SampleErrorPolicyError(
            f"{n} sample(s) failed ({frac:.0%} of those executed), which meets "
            f"fail_on_sample_error={threshold}"
        )


class Bench(BenchPlotServer):
    def __init__(
        self,
        bench_name: str | None = None,
        worker: Callable | ParametrizedSweep | None = None,
        worker_input_cfg: ParametrizedSweep | None = None,
        run_cfg: BenchRunCfg | None = None,
        report: BenchReport | None = None,
    ) -> None:
        """Create a new Bench object for benchmarking a worker function with parametrized inputs.

        This initializes a benchmarking environment that can execute and visualize the performance
        of a worker function across different parameter combinations. The worker can be either a
        callable function or a ParametrizedSweep instance with a __call__ method.

        Args:
            bench_name (str): The name of the benchmark and output folder for the figures.
                Must be a string.
            worker (Callable | ParametrizedSweep, optional): Either a function that accepts a
                ParametrizedSweep instance, or a ParametrizedSweep instance with a __call__ method.
                Defaults to None.
            worker_input_cfg (ParametrizedSweep, optional): A class defining the parameters expected
                by the worker function. Only needed if worker is a function rather than a
                ParametrizedSweep instance. Defaults to None.
            run_cfg (BenchRunCfg, optional): Configuration parameters for the benchmark run,
                such as caching settings, execution mode, etc. Defaults to None.
            report (BenchReport, optional): An existing report to append benchmark results to.
                If None, a new report will be created. Defaults to None.

        Raises:
            TypeError: If bench_name is not a string.
            RuntimeError: If worker is a class type instead of an instance.
        """
        if not isinstance(bench_name, str):
            raise TypeError(f"bench_name must be a string, got {type(bench_name).__name__}")
        self.bench_name = bench_name

        # Ensure the cache layout matches the current version.
        ensure_cache_version()

        # Initialize helper classes
        self.cache_size = DEFAULT_CACHE_SIZE_BYTES
        self._worker_mgr = WorkerManager()
        self._executor = SweepExecutor(cache_size=self.cache_size)
        self._collector = ResultCollector(cache_size=self.cache_size)

        # The worker manager owns this state; these mirror it for backward
        # compatibility and are refreshed by _expose_worker_attrs().
        self.worker: Callable | None = None
        # A *class* when attached via set_worker_class for declaration only.
        self.worker_class_instance: ParametrizedSweep | type[ParametrizedSweep] | None = None
        self.worker_input_cfg: ParametrizedSweep | None = None

        # Set worker using the manager
        self.set_worker(worker, worker_input_cfg)

        self.run_cfg = run_cfg
        if report is None:
            self.report = BenchReport(self.bench_name)
        else:
            self.report = report
            if self.report.bench_name is None:
                self.report.bench_name = self.bench_name
        self.results = []
        # The samples results of optimize() calls: in self.results, but not sweeps
        # whose variables a later optimize() should default to.
        self._optimize_sample_results: list[BenchResult] = []

        self.bench_cfg_hashes = []  # a list of hashes that point to benchmark results
        self.last_run_cfg = None  # cached run_cfg used to pass to the plotting function

        # Maybe put this in SweepCfg
        self.input_vars = None
        self.result_vars = None
        self.const_vars = None
        self.plot_callbacks = []
        self.plot = True

    def close(self) -> None:
        """Close sample and collector caches so on-disk resources are released.

        Every cache closes even when an earlier close raises. The first error then
        propagates; a later one is attached to it as a note, so it is not lost.
        """
        try:
            self._executor.close_cache()
        except BaseException as first:
            try:
                self._collector.close_caches()
            except Exception as second:  # noqa: BLE001 - kept as a note on the first error
                first.add_note(f"Closing the result-collector caches also failed: {second!r}")
            raise
        self._collector.close_caches()

    @property
    def sample_cache(self) -> FutureCache | None:
        """Access the sample cache from the executor (for backward compatibility)."""
        return self._executor.sample_cache

    @sample_cache.setter
    def sample_cache(self, value: FutureCache | None) -> None:
        """Set the sample cache on the executor (for backward compatibility)."""
        self._executor.sample_cache = value

    @property
    def ds_dynamic(self) -> dict:
        """Access the dynamic dataset from the collector (for backward compatibility)."""
        return self._collector.ds_dynamic

    @ds_dynamic.setter
    def ds_dynamic(self, value: dict) -> None:
        """Set the dynamic dataset on the collector (for backward compatibility)."""
        self._collector.ds_dynamic = value

    def add_plot_callback(self, callback: Callable[[BenchResult], pn.panel], **kwargs: Any) -> None:
        """Add a plotting callback to be called on benchmark results.

        This method registers a plotting function that will be automatically called on any
        BenchResult produced when running a sweep. You can pass additional arguments to
        the plotting function using keyword arguments.

        Args:
            callback (Callable[[BenchResult], pn.panel]): A function that takes a BenchResult
                and returns a panel object. For example: BenchResult.to_video_grid
            **kwargs: Additional keyword arguments to pass to the callback function

        Examples:
            >>> bench.add_plot_callback(BenchResult.to_video_grid, width=800)
        """
        self.plot_callbacks.append(partial(callback, **kwargs))

    def set_worker(
        self,
        worker: Callable | ParametrizedSweep,
        worker_input_cfg: ParametrizedSweep | None = None,
    ) -> None:
        """Set the benchmark worker function and its input configuration.

        This method sets up the worker function to be benchmarked. The worker can be either a
        callable function that takes a ParametrizedSweep instance or a ParametrizedSweep
        instance with a __call__ method. In the latter case, worker_input_cfg is not needed.

        Args:
            worker (Callable | ParametrizedSweep): Either a function that will be benchmarked or a
                ParametrizedSweep instance with a __call__ method. When a ParametrizedSweep is provided,
                its __call__ method becomes the worker function.
            worker_input_cfg (ParametrizedSweep, optional): The class defining the input parameters
                for the worker function. Only needed if worker is a function rather than a
                ParametrizedSweep instance. Defaults to None.

        Raises:
            RuntimeError: If worker is a class type instead of an instance.
        """
        self._worker_mgr.set_worker(worker, worker_input_cfg)
        self._expose_worker_attrs()

    def _expose_worker_attrs(self) -> None:
        """Mirror the worker manager's state onto self, for backward compatibility."""
        self.worker = self._worker_mgr.worker
        self.worker_class_instance = self._worker_mgr.worker_class_instance
        self.worker_input_cfg = self._worker_mgr.worker_input_cfg

    def set_worker_class(self, worker_class: type[ParametrizedSweep]) -> None:
        """Attach a worker class for declaration only, without a callable worker.

        Delegates to :meth:`bencher.worker_manager.WorkerManager.set_worker_class`,
        whose docstring explains why a class is enough to declare and hash a sweep but
        not to run one. Used by :func:`bencher.identity.sweep_identity`.

        Args:
            worker_class: A ParametrizedSweep subclass. Never instantiated, never
                called.

        Raises:
            RuntimeError: If given an instance rather than a class.
        """
        self._worker_mgr.set_worker_class(worker_class)
        self._expose_worker_attrs()

    def sweep_sequential(
        self,
        title: str = "",
        input_vars: Sequence[param.Parameter | str | dict[str, Any] | tuple] | None = None,
        result_vars: Sequence[param.Parameter | str | dict[str, Any] | tuple] | None = None,
        const_vars: Sequence[tuple]
        | Mapping[param.Parameter, Any]
        | Mapping[str, Any]
        | None = None,
        optimise_var: ParametrizedSweep | None = None,
        run_cfg: BenchRunCfg | None = None,
        group_size: int = 1,
        iterations: int = 1,
        relationship_cb: Callable | None = None,
        plot_callbacks: list[Callable] | bool | None = None,
        aggregate: bool | int | list[str] | None = None,
        agg_fn: AggFn | str = AggFn.MEAN.value,
    ) -> list[BenchResult]:
        """Run a sequence of benchmarks by sweeping through groups of input variables.

        This method performs sweeps on combinations of input variables, potentially
        using the optimal value from each sweep as constants for the next iteration.

        Args:
            title (str, optional): Base title for all the benchmark sweeps. Defaults to "".
            input_vars (list, optional): Input variables to sweep through.
                If None, defaults to all input variables from the worker class instance.
            result_vars (list, optional): Result variables to collect. Defaults to None.
            const_vars (list[tuple] | dict, optional): Variables to keep constant. Defaults to None.
            optimise_var (ParametrizedSweep, optional): Variable to optimize on each sweep iteration.
                The optimal value will be used as constant input for subsequent sweeps. Defaults to None.
            run_cfg (BenchRunCfg, optional): Run configuration. Defaults to None.
            group_size (int, optional): Number of input variables to sweep together in each run. Defaults to 1.
            iterations (int, optional): Number of optimization iterations to perform. Defaults to 1.
            relationship_cb (Callable, optional): Function to determine how to group variables for sweeping.
                Defaults to itertools.combinations if None.
            plot_callbacks (list[Callable] | bool, optional): Callbacks for plotting or bool to enable/disable.
                Defaults to None.
            aggregate (bool | int | list[str], optional): Input dimensions to aggregate over,
                see :func:`bencher.utils.resolve_aggregate`. Defaults to None.
            agg_fn (AggFn | str, optional): Function that aggregates the dimensions.
                Defaults to the mean.

        Returns:
            list[BenchResult]: A list of results from all the sweep runs
        """
        # Bound to a fresh local rather than reassigning the parameter: rebinding a
        # `Callable | None` to `combinations` leaves the union in place, so the call
        # below reads as "call either an unknown callable or the combinations class".
        group_cb: Callable = combinations if relationship_cb is None else relationship_cb
        if input_vars is None:
            input_vars = self.worker_class_instance.get_inputs_only()
        for iv in input_vars:
            if isinstance(iv, PointsSweep):
                raise ValueError(  # noqa: TRY004
                    f"sweep_sequential() cannot sweep the points sweep '{iv.name}': its points "
                    "are not one input to group with others. Pass the sweep variables of its "
                    f"inputs ({', '.join(_point_keys(iv))}) as input_vars instead."
                )
        results = []
        for it in range(iterations):
            for input_group in group_cb(input_vars, group_size):
                title_gen = title + "Sweeping " + " vs ".join(params_to_str(input_group))
                if iterations > 1:
                    title_gen += f" iteration:{it}"
                res = self.plot_sweep(
                    title=title_gen,
                    input_vars=list(input_group),
                    result_vars=result_vars,
                    const_vars=const_vars,
                    run_cfg=run_cfg,
                    plot_callbacks=plot_callbacks,
                    aggregate=aggregate,
                    agg_fn=agg_fn,
                )

                if optimise_var is not None:
                    const_vars = res.get_optimal_inputs(optimise_var, True)
                results.append(res)
        return results

    def plot_sweep(
        self,
        title: str | None = None,
        input_vars: Sequence[param.Parameter | str | dict[str, Any] | tuple] | None = None,
        result_vars: Sequence[param.Parameter | str | dict[str, Any] | tuple] | None = None,
        const_vars: Sequence[tuple]
        | Mapping[param.Parameter, Any]
        | Mapping[str, Any]
        | None = None,
        time_src: datetime | None = None,
        description: str | None = None,
        post_description: str | None = None,
        pass_repeat: bool = False,
        tag: str = "",
        series_id: str | None = None,
        run_cfg: BenchRunCfg | None = None,
        plot_callbacks: list[Callable] | bool | None = None,
        sample_order: SampleOrder = SampleOrder.INORDER,
        aggregate: bool | int | list[str] | None = None,
        agg_fn: AggFn | str = AggFn.MEAN.value,
        auto_plot: bool | None = None,
        repeats: int | None = None,
    ) -> BenchResult:
        """The all-in-one function for benchmarking and results plotting.

        This is the main function for performing benchmark sweeps. It handles all the setup,
        execution, and visualization of benchmarks based on the input parameters.

        When ``input_vars``, ``result_vars``, and ``const_vars`` are all ``None`` (the default),
        bencher **auto-discovers** all sweep inputs and result variables from the
        ``ParametrizedSweep`` class definition. This means a bare ``bench.plot_sweep()`` call
        with no arguments will sweep every input and collect every result.

        Args:
            title (str, optional): The title of the benchmark. If None, a title will be
                generated based on the input variables. Defaults to None.
            input_vars (list, optional): Variables to sweep through in the benchmark.
                If None and worker_class_instance exists, auto-discovers all input sweep
                variables from the class. Defaults to None.
            result_vars (list, optional): Variables to collect results for.
                If None and worker_class_instance exists, auto-discovers all result
                variables from the class. Defaults to None.
            const_vars (list[tuple] | dict, optional): Variables to keep constant with specified values.
                If None and worker_class_instance exists, uses default input values. Defaults to None.
            time_src (datetime, optional): The timestamp for the benchmark. Used for time-series benchmarks.
                Defaults to None, which will use the current time.
            description (str, optional): A description displayed before the benchmark plots. Defaults to None.
            post_description (str, optional): A description displayed after the benchmark plots.
                Defaults to a generic message recommending to set a custom description.
            pass_repeat (bool, optional): If True, passes the 'repeat' parameter to the worker function.
                Defaults to False.
            tag (str, optional): Tag to group different benchmarks together. Defaults to "".
            series_id (str, optional): The over_time series this run appends to
                (``BenchCfg.series``). Defaults to None.
            run_cfg (BenchRunCfg, optional): Configuration for how the benchmarks are run.
                If None, uses the instance's run_cfg or creates a default one. Defaults to None.
            plot_callbacks (list[Callable] | bool, optional): Callbacks for plotting results.
                If True, uses default plotting. If False, disables plotting.
                If a list, uses the provided callbacks. Defaults to None.
            aggregate (bool | int | list[str], optional): Input dimensions to aggregate over,
                see :func:`bencher.utils.resolve_aggregate`. Defaults to None.
            agg_fn (AggFn | str, optional): Function that aggregates the dimensions.
                Defaults to the mean.
            sample_order (SampleOrder, optional): Controls the traversal order of sampling only.
                Defaults to SampleOrder.INORDER. Plotting and dataset dimension order are unchanged.
            auto_plot (bool, optional): Whether to build the holoviews/panel report
                immediately after the sweep. ``None`` (default) respects ``run_cfg.auto_plot``
                (itself ``True`` by default), so behaviour is unchanged unless a caller opts
                out. ``False`` collects samples and computes regression detection WITHOUT
                constructing any plotting objects — the returned BenchResult is fully populated
                (dataset + regression_report) and can be rendered later, in a separate process,
                via :func:`bencher.render_report`. Useful when the collecting process holds
                foreign C-extension state (e.g. ROS/rclpy) that makes in-process holoviews/bokeh
                garbage collection unsafe. See also :meth:`Bench.collect`. Because ``None``
                defers to ``run_cfg``, setting ``run_cfg.auto_plot = False`` once disables
                plotting for every ``plot_sweep`` call that uses that config — including calls
                nested inside benchmark functions you don't control.
            repeats (int, optional): Number of times to evaluate each parameter combination.
                ``None`` (default) uses ``run_cfg.repeats``. When set, it overrides
                ``run_cfg.repeats``, including the count that ``bn.run`` or ``BenchRunner`` set
                for each level, so leave it ``None`` inside a benchmark function a runner calls.
                Bencher applies it to a copy of ``run_cfg``; the caller's object keeps its own
                value.

        Returns:
            BenchResult: An object containing all the benchmark data and results

        Raises:
            RuntimeError: If an unsupported input variable type is provided
            TypeError: If variable parameters are not of the correct type
            FileNotFoundError: If only_plot=True and no cached results exist
        """
        if self.worker_class_instance is not None:
            if input_vars is not None:
                input_vars_in = deepcopy(input_vars)
            else:
                logger.info(
                    "No input variables passed, using all param variables in bench class as inputs"
                )
                if self.input_vars is None:
                    input_vars_in = self.worker_class_instance.get_inputs_only()
                else:
                    input_vars_in = deepcopy(self.input_vars)
                for i in input_vars_in:
                    logger.info(f"input var: {i.name}")

            if result_vars is not None:
                result_vars_in = deepcopy(result_vars)
            else:
                logger.info(
                    "No results variables passed, using all result variables in bench class:"
                )
                if self.result_vars is None:
                    result_vars_in = self.get_result_vars(as_str=False)
                else:
                    result_vars_in = deepcopy(self.result_vars)

            if const_vars is not None:
                const_vars_in = deepcopy(const_vars)
            elif self.const_vars is None:
                const_vars_in = self.worker_class_instance.get_input_defaults()
            else:
                const_vars_in = deepcopy(self.const_vars)
        else:
            input_vars_in = deepcopy(input_vars) if input_vars is not None else []
            result_vars_in = deepcopy(result_vars) if result_vars is not None else []
            const_vars_in = deepcopy(const_vars) if const_vars is not None else []

        if run_cfg is None:
            if self.run_cfg is None:
                run_cfg = BenchRunCfg()
                logger.info("Generate default run cfg")
            else:
                run_cfg = deepcopy(self.run_cfg)
                logger.info("Copy run cfg from bench class")
        if repeats is not None:
            # Copy so that the caller's run_cfg (or self.run_cfg) keeps its own repeats.
            run_cfg = deepcopy(run_cfg)
            run_cfg.repeats = repeats

        # Normalize and validate both fault-tolerance knobs here, before any
        # sampling happens. Deferring either check to the end of the run means a
        # typo costs the whole sweep before it is reported -- and for a sweep whose
        # samples are individually expensive, that is exactly the cost this feature
        # exists to avoid paying. Both knobs live on run_cfg only -- run
        # configuration already reaches plot_sweep as an object, and a second
        # kwarg spelling would give each knob two homes to reconcile.
        run_cfg.catch = normalize_catch(run_cfg.catch)
        validate_sample_error_policy(run_cfg.fail_on_sample_error)
        # Same reasoning for `executor` (C13): `param.Selector` accepts the bare
        # string "SERIAL" because Executors is a StrEnum, and the field is then
        # compared with both `==` and `is` further down. Assigning the member back
        # makes the field's type true for every reader.
        run_cfg.executor = normalize_executor(run_cfg.executor)
        # Same reasoning again for `on_history_reset` (plan 23 P7): the policy is
        # only consumed by load_history_cache, which runs *after*
        # calculate_benchmark_results and before cache_results -- so parsing it
        # there would raise on a bad value only once every sample had already been
        # collected and (with cache_samples off by default) thrown away. Parsing
        # here moves that config error ahead of all sampling. Assigning the member
        # back also makes the field's type true for every downstream reader.
        run_cfg.on_history_reset = OnHistoryReset(run_cfg.on_history_reset)

        if run_cfg.only_plot:
            run_cfg.cache_results = True

        # auto_plot lives on BenchRunCfg (BenchCfg inherits it), so run_cfg
        # values override the BenchCfg constructor via param.update in
        # run_sweep. Apply an explicit plot_sweep(auto_plot=...) here so it
        # survives that merge. auto_plot=None defers to run_cfg.auto_plot
        # (default True) — this is what lets a caller set run_cfg.auto_plot
        # once and have nested plot_sweep calls honour it.
        if auto_plot is not None:
            run_cfg.auto_plot = auto_plot

        self.last_run_cfg = run_cfg

        if isinstance(input_vars_in, dict):
            warnings.warn(
                "Passing input_vars as a dict is deprecated. "
                "Use a list of bn.sweep() specs instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            input_vars_in = [
                {"name": k, "values": v if isinstance(v, list) else None}
                for k, v in input_vars_in.items()
            ]

        input_vars_in = list(input_vars_in)
        result_vars_in = list(result_vars_in)
        for i in range(len(input_vars_in)):
            input_vars_in[i] = self.convert_vars_to_params(input_vars_in[i], "input", run_cfg)
        for i in range(len(result_vars_in)):
            result_vars_in[i] = self.convert_vars_to_params(result_vars_in[i], "result", run_cfg)

        if not result_vars_in:
            warnings.warn(
                f"No result variables found for '{self.bench_name}'. "
                "Define at least one result variable on your class "
                "(e.g., output = bn.ResultFloat()).",
                UserWarning,
                stacklevel=2,
            )

        for r in result_vars_in:
            r_name = getattr(r, "name", str(r))
            logger.info("result var: %s", r_name)

        if isinstance(const_vars_in, Mapping):
            const_vars_in = list(const_vars_in.items())
        const_vars_in = list(const_vars_in)

        for i in range(len(const_vars_in)):
            # consts come as tuple pairs
            cv_list = list(const_vars_in[i])
            cv_list[0] = self.convert_vars_to_params(cv_list[0], "const", run_cfg)
            const_vars_in[i] = cv_list

        # One validation site, after conversion so comparison is on resolved names
        # rather than the mixed bag of strings, dicts and objects the caller passed.
        input_vars_in, result_vars_in, const_vars_in = validate_declared_vars(
            input_vars_in, result_vars_in, const_vars_in
        )
        const_vars_in = _resolve_point_inputs(
            input_vars_in,
            const_vars_in,
            # Constants that the caller set on the bench are explicit too.
            explicit_const=const_vars is not None
            or (self.worker_class_instance is not None and self.const_vars is not None),
            input_cfg=(
                self.worker_class_instance
                if self.worker_class_instance is not None
                else self.worker_input_cfg
            ),
        )

        if title is None:
            if len(input_vars_in) > 0:
                title = "Sweeping " + " vs ".join(params_to_str(input_vars_in))
            elif len(const_vars_in) > 0:
                title = "Constant Value"
                if len(const_vars_in) > 1:
                    title += "s"
                title += ": " + ", ".join([f"{c[0].name}={c[1]}" for c in const_vars_in])
            else:
                title = "Recording: " + ", ".join(
                    [getattr(i, "name", str(i)) for i in result_vars_in]
                )

        if run_cfg.samples_per_var is not None:
            if len(input_vars_in) > 0:
                input_vars_in = [i.with_samples(run_cfg.samples_per_var) for i in input_vars_in]
                logger.info(
                    "samples_per_var=%d applied to %d input variable(s)",
                    run_cfg.samples_per_var,
                    len(input_vars_in),
                )
        elif run_cfg.subsampling_divisions > 0:
            inputs = []
            logger.debug("Input vars prior to subsampling_divisions adjustment: %s", input_vars_in)
            if len(input_vars_in) > 0:
                inputs.extend(
                    i.with_subsampling_divisions(run_cfg.subsampling_divisions)
                    for i in input_vars_in
                )
                input_vars_in = inputs
                logger.info(
                    "subsampling_divisions=%d → %d samples per variable",
                    run_cfg.subsampling_divisions,
                    BenchRunCfg.subsampling_divisions_to_samples(run_cfg.subsampling_divisions),
                )

        # if any of the inputs have been include as constants, remove those variables from the list of constants
        with suppress(ValueError, AttributeError):
            for i in input_vars_in:
                for c in const_vars_in:
                    if i.name == c[0].name:
                        const_vars_in.remove(c)
                        logger.info(f"removing {i.name} from constants")

        result_hmaps = []
        result_vars_only = []
        for i in result_vars_in:
            if isinstance(i, ResultHmap):
                result_hmaps.append(i)
            else:
                result_vars_only.append(i)

        if post_description is None:
            post_description = ""

        if plot_callbacks is None:
            # `backend` is not a different report: it is a per-chart-type *preference*,
            # applied during plot selection by `to_auto_plots`. Swapping the whole
            # callback list for a rerun-only report here meant the flag took effect on
            # sweeps with no callbacks of their own and was silently ignored on every
            # other one -- which is the opposite of a backend switch. The all-rerun
            # entity-tree report is still available as
            # `plot_callbacks=[BenchResult.to_rerun_plots]`.
            if self.plot_callbacks is not None and len(self.plot_callbacks) == 0:
                plot_callbacks = [BenchResult.to_auto_plots]
            else:
                plot_callbacks = self.plot_callbacks
        elif isinstance(plot_callbacks, bool):
            plot_callbacks = [BenchResult.to_auto_plots] if plot_callbacks else []

        input_var_names = [i.name for i in input_vars_in]
        agg_over_dims = resolve_aggregate(aggregate, input_var_names)

        bench_cfg = BenchCfg(
            input_vars=input_vars_in,
            result_vars=result_vars_only,
            result_hmaps=result_hmaps,
            const_vars=const_vars_in,
            bench_name=self.bench_name,
            description=description,
            post_description=post_description,
            title=title,
            pass_repeat=pass_repeat,
            tag=run_cfg.run_tag + tag,
            series_id=series_id,
            plot_callbacks=plot_callbacks,
            agg_over_dims=agg_over_dims,
            agg_fn=agg_fn,
            # auto_plot is applied via run_cfg (above) so it survives the
            # run_cfg -> bench_cfg param merge in run_sweep.
        )
        if run_cfg.dry_run:
            total = 1
            summary_parts = []
            for iv in input_vars_in:
                vals = iv.values()
                n = len(vals)
                total *= n
                if n > 0:
                    summary_parts.append(f"  {iv.name}: {n} values [{vals[0]} .. {vals[-1]}]")
                else:
                    summary_parts.append(f"  {iv.name}: 0 values")
            evals = total * run_cfg.repeats
            logger.info(
                "Dry run for '%s':\n%s\n  Total: %d combinations x %d repeats = %d evaluations",
                title,
                "\n".join(summary_parts) if summary_parts else "  (no input vars)",
                total,
                run_cfg.repeats,
                evals,
            )
            return BenchResult(bench_cfg)

        return self.run_sweep(bench_cfg, run_cfg, time_src, sample_order)

    def collect(self, *args: Any, **kwargs: Any) -> BenchResult:
        """Run a sweep and collect results WITHOUT building any plots.

        Equivalent to :meth:`plot_sweep` with ``auto_plot=False``: it executes the sweep,
        merges over-time history, and computes regression detection, but constructs **no**
        holoviews/panel/bokeh objects. The returned :class:`BenchResult` is fully populated
        (dataset + ``regression_report``) and is the safe artifact to persist
        (:func:`bencher.save_result`) and render later — in a separate, clean process —
        via :func:`bencher.render_report`.

        This is the collection half of a collect/render split, intended for callers whose
        process holds foreign C-extension state (e.g. ROS/rclpy/DDS) where in-process
        holoviews/bokeh allocation and the resulting garbage collection can segfault. Accepts
        the same arguments as :meth:`plot_sweep` (``auto_plot`` is forced to ``False``).

        Returns:
            BenchResult: Fully-populated result with no plots built.
        """
        if "auto_plot" in kwargs:
            raise TypeError("collect() forces auto_plot=False; do not pass auto_plot")
        return self.plot_sweep(*args, auto_plot=False, **kwargs)

    @staticmethod
    def filter_overridable_params(
        bench_cfg: BenchCfg, run_cfg: BenchRunCfg
    ) -> tuple[dict, list[str], list[str]]:
        """Filter run_cfg parameters to only those that can override bench_cfg.

        Param 2.3 enforces constant Parameters (e.g. the implicit `name`), which cannot
        be overridden. This helper identifies which parameters from run_cfg can be applied
        to bench_cfg and reports any that must be skipped.

        Args:
            bench_cfg: The benchmark configuration to be updated
            run_cfg: The run configuration providing override values

        Returns:
            A tuple of (valid_params, missing_keys, constant_keys) where:
            - valid_params: dict of parameters that can be applied
            - missing_keys: list of run_cfg keys not found on bench_cfg
            - constant_keys: list of run_cfg keys that are constant on bench_cfg
        """
        bench_params = bench_cfg.param.objects()
        run_cfg_param_values = run_cfg.param.values()

        missing_keys = []
        constant_keys = []
        valid_params = {}

        for key, value in run_cfg_param_values.items():
            if key not in bench_params:
                missing_keys.append(key)
                continue

            if bench_params[key].constant:
                constant_keys.append(key)
                continue

            valid_params[key] = value

        return valid_params, missing_keys, constant_keys

    def run_sweep(
        self,
        bench_cfg: BenchCfg,
        run_cfg: BenchRunCfg,
        time_src: datetime | None = None,
        sample_order: SampleOrder = SampleOrder.INORDER,
    ) -> BenchResult:
        """Execute a benchmark sweep based on the provided configuration.

        This method handles the caching, execution, and post-processing of a benchmark sweep
        according to the provided configurations. It's typically called by `plot_sweep` rather
        than directly by users.

        Args:
            bench_cfg (BenchCfg): Configuration defining inputs, results, and other benchmark parameters
            run_cfg (BenchRunCfg): Configuration for how the benchmark should be executed
            time_src (datetime, optional): The timestamp for the benchmark. Used for time-series benchmarks.
                Defaults to None, which will use the current time.
            sample_order (SampleOrder, optional): Controls the traversal order of sampling only.
                Defaults to SampleOrder.INORDER.

        Returns:
            BenchResult: An object containing all benchmark data, results, and visualization

        Raises:
            FileNotFoundError: If only_plot=True and no cached results exist
        """
        try:
            return self._run_sweep(bench_cfg, run_cfg, time_src, sample_order)
        finally:
            # The benchmark_inputs, history and sample caches each hold an open
            # sqlite connection. Close them when the sweep ends, also when it
            # raises; the next sweep on this Bench opens them again on first access.
            # The nested finally closes the sample cache also when a collector
            # cache fails to close.
            try:
                self._collector.close_caches()
            finally:
                if self.sample_cache is not None:
                    self.sample_cache.close_db()

    def _run_sweep(
        self,
        bench_cfg: BenchCfg,
        run_cfg: BenchRunCfg,
        time_src: datetime | None,
        sample_order: SampleOrder,
    ) -> BenchResult:
        """Body of :meth:`run_sweep`; the caller closes the collector and sample caches."""
        timings = SweepTimings()

        if self.sample_cache is not None and self.sample_cache.database_missing():
            # clear_all() deleted the cache directory under this live Bench. diskcache
            # would reconnect to the deleted file and fail, so close the old cache (a
            # failed sweep can leave its executor running) and let the code below open
            # a new one.
            self.sample_cache.close()
            self.sample_cache = None

        if caches_disabled_by_env():
            # A launcher comparing two revisions (bencher ab) needs samples from this
            # code: the caches are keyed by inputs, so they would answer for the other.
            run_cfg = deepcopy(run_cfg)
            run_cfg.cache_results = False
            run_cfg.cache_samples = False

        if run_cfg.cache_size is not None:
            cache_size_bytes = run_cfg.cache_size * 1_000_000
            self.cache_size = cache_size_bytes
            self._executor.cache_size = cache_size_bytes
            self._collector.cache_size = cache_size_bytes
            self._collector.close_caches()
            # Invalidate existing sample cache so it gets recreated with the new size
            if self.sample_cache is not None:
                self.sample_cache.close()
                self._executor.sample_cache = None

        # Filter run_cfg parameters to only those that can override bench_cfg
        # (param 2.3 enforces constant parameters that cannot be overridden)
        run_cfg_values, missing_keys, constant_keys = self.filter_overridable_params(
            bench_cfg, run_cfg
        )

        if missing_keys:
            logger.warning(
                "Run configuration contains parameters that do not exist on "
                "the bench configuration and were ignored: %s",
                sorted(missing_keys),
            )

        if constant_keys:
            logger.warning(
                "Attempted to override constant bench parameters from run "
                "configuration; these were ignored: %s",
                sorted(constant_keys),
            )

        bench_cfg.param.update(run_cfg_values)
        # Before the first sample, so a light install learns what it skips up front.
        warn_if_drift_test_unavailable(run_cfg)
        # Not part of any cache key: the file that defines the benchmark, for the
        # by-src and by-path report index (bencher.source_link).
        bench_cfg.source = source_of(
            self.worker_class_instance if self.worker_class_instance is not None else self.worker
        )
        bench_cfg_hash = bench_cfg.hash_persistent(True)
        bench_cfg.hash_value = bench_cfg_hash

        # The over_time history is keyed WITHOUT result vars so metric-set
        # changes reconcile per column instead of orphaning the whole history
        # (see bencher.history). The benchmark-level result cache above stays
        # strict: a cached single result must match the exact result-var set.
        bench_cfg_history_hash = bench_cfg.hash_persistent(True, include_result_vars=False)

        # does not include repeats in hash as sample_hash already includes repeat as part of the per sample hash
        bench_cfg_sample_hash = bench_cfg.hash_persistent(False)

        with phase_timer() as elapsed:
            sample_cache = self.sample_cache
            if sample_cache is None:
                sample_cache = self.sample_cache = self.init_sample_cache(run_cfg)
            if bench_cfg.clear_sample_cache:
                self.clear_tag_from_sample_cache(bench_cfg.tag, run_cfg)
        timings.sample_cache_init_ms = elapsed()

        calculate_results = True
        with phase_timer() as elapsed:
            c = self._collector.get_benchmark_cache()
            if run_cfg.clear_cache:
                c.delete(bench_cfg_hash)
                logger.info("cleared cache")
            elif run_cfg.cache_results:
                logger.info(
                    f"checking for previously calculated results with key: {bench_cfg_hash}"
                )
                if bench_cfg_hash in c:
                    logger.info(f"loading cached results from key: {bench_cfg_hash}")
                    bench_res = c[bench_cfg_hash]
                    # if not over_time:  # if over time we always want to calculate results
                    calculate_results = False
                else:
                    logger.info("did not detect results in cache")
                    if run_cfg.only_plot:
                        raise FileNotFoundError("Was not able to load the results to plot!")
        timings.cache_check_ms = elapsed()

        if run_cfg.time_event is not None:
            time_src = run_cfg.time_event
        elif isinstance(time_src, str):
            bench_cfg.time_event = time_src

        if calculate_results:
            bench_cfg.execution = current_execution()
            bench_cfg.time_event_metadata = {
                **(run_cfg.time_event_metadata or {}),
                **bench_cfg.execution.to_dict(),
            }
            if run_cfg.uuid_events and time_src is None:
                time_src = bench_cfg.execution.uuid
                bench_cfg.time_event = time_src
            bench_res = self.calculate_benchmark_results(
                bench_cfg, time_src, bench_cfg_sample_hash, run_cfg, sample_order, timings
            )
            bench_res.collected_identity = bench_res.identity
            bench_res.collected_series = bench_cfg.series

            # use the hash of the inputs to look up historical values in the cache
            if run_cfg.over_time:
                with phase_timer() as elapsed:
                    bench_res.ds = self.load_history_cache(
                        bench_res.ds,
                        bench_cfg_history_hash,
                        run_cfg.clear_history,
                        run_cfg.max_time_events,
                        bench_cfg.result_vars,
                        on_history_reset=run_cfg.on_history_reset,
                        bench_name=bench_cfg.bench_name,
                        series_id=bench_cfg.series,
                        tag=bench_cfg.tag,
                        config_summary=history_config_summary(bench_cfg),
                        namespace=run_cfg.history_namespace,
                        event_metadata=bench_cfg.time_event_metadata,
                    )
                    # sync the over_time meta variable with the actual accumulated values
                    if bench_cfg.iv_time and "over_time" in bench_res.ds.coords:
                        bench_cfg.iv_time[0].objects = list(bench_res.ds.coords["over_time"].values)
                        bench_cfg.iv_time[0].samples = len(bench_cfg.iv_time[0].objects)
                timings.history_merge_ms = elapsed()

            # Re-apply the hint the collector already stamped at dataset setup:
            # the history merge concats, and concat takes attrs from the older
            # side, so the merged dataset may be carrying a previous run's value.
            # Before cache_results, so a result later served from the cache
            # carries it too.
            #
            # The `calculate_results` guard around this block is load-bearing and
            # must stay: stamping means "this process wrote these blobs, here".
            # On a cache hit no blob was written, and re-stamping would overwrite
            # a valid recorded dir with the reader's own cwd.
            record_blob_cache_dir(bench_res.ds, collect_cache_dir())

            # Regression detection runs after load_history_cache (which merges the current
            # run into the dataset) but before cache_results. The dataset already contains
            # the current run as the last over_time entry, so detect_regressions splits at
            # isel(over_time=-1) for current vs all prior entries for historical.
            if run_cfg.over_time and run_cfg.regression_detection:
                bench_res.regression_report = detect_regressions(bench_res.ds, bench_cfg, run_cfg)
                if bench_res.regression_report.has_regressions:
                    logger.warning(bench_res.regression_report.summary())
                    # young_baseline regressions (fewer than regression_min_history
                    # points since the column's birth) warn but never fail the run.
                    if (
                        run_cfg.regression_fail
                        and bench_res.regression_report.has_blocking_regressions
                    ):
                        raise RegressionError(bench_res.regression_report.summary())

            self.report_results(bench_res, run_cfg.print_xarray, run_cfg.print_pandas)
            self.cache_results(bench_res, bench_cfg_hash)

        logger.info(sample_cache.stats())
        sample_cache.close()

        with phase_timer() as elapsed:
            bench_res.post_setup()
        timings.post_setup_ms = elapsed()
        _log_precision(bench_res)

        if bench_cfg.auto_plot and not PLOTTING_INSTALLED:
            # A light install collects, checks claims and compares, but
            # draws nothing. Say so once rather than fail a sweep that asked for plots
            # by default; showing or saving the report still raises and says what to
            # install.
            _warn_collected_without_plots()
        if bench_cfg.auto_plot and PLOTTING_INSTALLED:
            with phase_timer() as elapsed:
                self._append_to_report(bench_res)
            timings.render_ms = elapsed()
        else:
            self.report.record_result(bench_res)

        timings.total_ms = timings.compute_total()
        bench_res.timings = timings

        self.results.append(bench_res)
        # Only for a run that actually sampled. On a benchmark-result cache hit
        # bench_res is a *previous* run's result, unpickled with that run's
        # failed_samples and n_attempted still on it -- enforcing there raises for
        # a run whose worker never executed at all (and, since only_plot forces
        # cache_results, for a pure re-plot). fail_on_sample_error is about errors
        # this run hit; a caller who wants "does this artifact have holes" reads
        # bench_res.n_failed, which is a different question.
        if calculate_results:
            _enforce_sample_error_policy(bench_res, run_cfg.fail_on_sample_error)
        if (result_path := result_path_from_env()) is not None:
            # Local import, as in _append_result_via_split: render pulls in panel.
            from bencher.render import save_result

            check_no_forbidden_code()
            save_result(bench_res, result_path)
        return bench_res

    def _append_result_via_split(self, bench_res: BenchResult) -> None:
        """Append a result to the report through the collect/render split.

        Used only when the ``BENCHER_FORCE_SPLIT_RENDER`` env var is set. Instead
        of rendering ``bench_res`` in-process, it round-trips the result through
        pickle (:func:`bencher.save_result` / :func:`bencher.load_result`) and
        rebuilds the report tab from the *deserialized* copy — the same serialize
        then render-from-loaded steps that :func:`bencher.render_report` performs
        out of process.

        This lets a dedicated CI job re-run the entire existing test/example suite
        with the split pipeline forced on, so any divergence between in-process and
        split rendering (unpicklable result types, render paths that relied on live
        state) surfaces in the existing assertions. The round-trip stays in-process
        here so the full suite remains fast; a separate test covers the subprocess
        boundary.
        """
        # Local import keeps render (and its holoviews/panel imports) out of the
        # hot path when the switch is off.
        from bencher.render import load_result, save_result

        with tempfile.TemporaryDirectory(prefix="bencher_force_split_") as tmp:
            path = save_result(bench_res, Path(tmp) / "result.pkl")
            loaded = load_result(path)
        # render_report runs post_setup on a freshly-loaded result; mirror that
        # so the forced path matches the real out-of-process render exactly.
        loaded.post_setup()
        # Register the live result for tab routing (so identity-based
        # append_to_result, e.g. optimize(plot=True), still works) but render the
        # tab pane from the deserialized copy — that copy is what we want to test.
        self.report.append_result(bench_res, render_from=loaded)

    # TODO: Remove thin wrapper methods in major version bump - callers can use helpers directly
    def convert_vars_to_params(
        self,
        variable: param.Parameter | str | dict | tuple,
        var_type: str,
        run_cfg: BenchRunCfg | None,
    ) -> param.Parameter:
        """Convert various input formats (str, dict, tuple) to param.Parameter objects."""
        return self._executor.convert_vars_to_params(
            variable, var_type, run_cfg, self.worker_class_instance, self.worker_input_cfg
        )

    def cache_results(self, bench_res: BenchResult, bench_cfg_hash: str) -> None:
        """Cache benchmark results to disk using the config hash as key."""
        self._collector.cache_results(bench_res, bench_cfg_hash, self.bench_cfg_hashes)

    def load_history_cache(
        self,
        dataset: xr.Dataset,
        bench_cfg_hash: str,
        clear_history: bool,
        max_time_events: int | None = None,
        result_vars: list | None = None,
        *,
        on_history_reset: OnHistoryReset | str = OnHistoryReset.WARN,
        bench_name: str | None = None,
        tag: str | None = None,
        series_id: str | None = None,
        config_summary: dict | None = None,
        namespace: str = "",
        event_metadata: dict | None = None,
    ) -> xr.Dataset:
        """Load, reconcile, and persist historical benchmark data from cache.

        Raises:
            ValueError: If ``on_history_reset`` is not an ``OnHistoryReset``
                member or one of its values.
        """
        return self._collector.load_history_cache(
            dataset,
            bench_cfg_hash,
            clear_history,
            max_time_events,
            result_vars,
            on_history_reset=on_history_reset,
            bench_name=bench_name,
            tag=tag,
            series_id=series_id,
            config_summary=config_summary,
            namespace=namespace,
            event_metadata=event_metadata,
        )

    def setup_dataset(
        self, bench_cfg: BenchCfg, time_src: datetime | str
    ) -> tuple[BenchResult, zip, list[str], int]:
        """Initialize n-dimensional xarray dataset for storing benchmark results."""
        return self._collector.setup_dataset(bench_cfg, time_src)

    def define_const_inputs(self, const_vars: list[tuple[param.Parameter, Any]]) -> dict | None:
        """Convert constant variable tuples into a name-value dictionary."""
        return self._executor.define_const_inputs(const_vars)

    def define_extra_vars(
        self, bench_cfg: BenchCfg, repeats: int, time_src: datetime | str
    ) -> list[IntSweep | TimeBase]:
        """Define meta variables (repeat count, timestamps) for benchmark tracking."""
        return self._collector.define_extra_vars(bench_cfg, repeats, time_src)

    def calculate_benchmark_results(
        self,
        bench_cfg: BenchCfg,
        time_src: datetime | str,
        bench_cfg_sample_hash: str,
        bench_run_cfg: BenchRunCfg,
        sample_order: SampleOrder = SampleOrder.INORDER,
        timings: SweepTimings | None = None,
    ) -> BenchResult:
        """Execute the benchmark runs and collect results into an n-dimensional array.

        This method handles the core benchmark execution process. It sets up the dataset,
        initializes worker jobs, submits them to the sample cache for execution or retrieval,
        and collects and stores the results.

        Args:
            bench_cfg (BenchCfg): Configuration defining the benchmark parameters
            time_src (datetime | str): Timestamp or event name for the benchmark run
            bench_cfg_sample_hash (str): Hash of the benchmark configuration without repeats
            bench_run_cfg (BenchRunCfg): Configuration for how the benchmark should be executed
            sample_order (SampleOrder, optional): Traversal order of the samples.
                Defaults to SampleOrder.INORDER.
            timings (SweepTimings, optional): Timing collector to populate. Defaults to None.

        Returns:
            BenchResult: An object containing all the benchmark data and results
        """
        sample_cache = self._open_sample_cache()
        if timings is None:
            timings = SweepTimings()

        with phase_timer() as elapsed:
            bench_res, func_inputs, dims_name, total_jobs = self.setup_dataset(bench_cfg, time_src)
            sample_order = SampleOrder(sample_order)
            # Adjust only the sampling traversal; leave dims/plotting unchanged
            if sample_order != SampleOrder.INORDER:
                total_dims = len(dims_name)
                num_input_dims = len(bench_res.bench_cfg.input_vars)

                dim_values = DimsCfg(bench_res.bench_cfg).dim_ranges
                dim_indices = [list(range(len(v))) for v in dim_values]

                inputs = list(range(num_input_dims))
                meta = list(range(num_input_dims, total_dims))
                if sample_order == SampleOrder.REVERSED:
                    # Reverse the input portion only
                    iter_order = inputs[::-1] + meta
                elif sample_order == SampleOrder.ROUND_ROBIN:
                    # Repeat outermost, everything else in natural order
                    repeat = dims_name.index("repeat")
                    iter_order = [repeat] + inputs + [m for m in meta if m != repeat]
                else:
                    raise ValueError(f"sample_order {sample_order!r} has no traversal")

                # Generate product in iter_order and map back to original order
                ordered = []
                for idx_ord, val_ord in zip(
                    product(*[dim_indices[i] for i in iter_order]),
                    product(*[dim_values[i] for i in iter_order]),
                    strict=True,
                ):
                    idx_orig = [None] * total_dims
                    val_orig = [None] * total_dims
                    for j, pos in enumerate(iter_order):
                        idx_orig[pos] = idx_ord[j]
                        val_orig[pos] = val_ord[j]
                    ordered.append((tuple(idx_orig), tuple(val_orig)))

                func_inputs = ordered
            bench_res.bench_cfg.hmap_kdims = sorted(dims_name)
            constant_inputs = self.define_const_inputs(bench_res.bench_cfg.const_vars)
        timings.dataset_setup_ms = elapsed()

        jobs = []
        cache_jobs = []

        # Hoist shared allocations out of the per-job loop
        bench_title = bench_res.bench_cfg.title
        bench_tag = bench_res.bench_cfg.tag
        worker = partial(worker_kwargs_wrapper, self.worker, bench_res.bench_cfg)

        with phase_timer() as elapsed:
            callcount = 1
            for idx_tuple, function_input_vars in func_inputs:
                job = WorkerJob(
                    function_input_vars,
                    idx_tuple,
                    dims_name,
                    constant_inputs,
                    bench_cfg_sample_hash,
                    bench_tag,
                )
                jobs.append(job)

                cache_jobs.append(
                    Job(
                        job_id=f"{bench_title}:call {callcount}/{total_jobs}",
                        function=worker,
                        job_args=job.function_input,
                        job_key=job.function_input_signature_pure,
                        tag=job.tag,
                    )
                )
                callcount += 1
        timings.job_submission_ms = elapsed()

        with phase_timer() as elapsed:
            prefetched = sample_cache.prefetch([cj.job_key for cj in cache_jobs])
        timings.cache_check_ms += elapsed()

        # Pre-cache numpy array references to avoid per-job xarray Dataset
        # lookups (~28ms/500 jobs). The arrays are views into the dataset so
        # writes go directly into bench_res.ds.
        rv_arrays = self._collector.precompute_result_arrays(bench_res)

        with phase_timer() as elapsed:
            catch = normalize_catch(bench_run_cfg.catch)
            # The denominator for failed_fraction is samples this run *executed*,
            # which is not len(jobs): a cache hit never reached the worker, so
            # counting it as an attempt makes the same fail_on_sample_error
            # threshold loosen as the cache warms -- 1 failure out of 1 executed
            # sample reads as 25% when the other 3 came from cache. FutureCache
            # increments worker_fn_call_count exactly once per job that reaches the
            # worker (before it runs, so a caught sample still counts), and a delta
            # rather than the raw counter keeps it per-sweep on a bench that runs
            # several.
            executed_before = sample_cache.worker_fn_call_count
            # Jobs that were actually submitted, paired with their futures. Kept
            # explicitly rather than zipping jobs against a results list: a caught
            # sample submits nothing, and a positional zip would then pair every
            # later job with the wrong future.
            submitted: list[tuple] = []
            for job, cache_job in zip(jobs, cache_jobs, strict=True):
                # No `if catch:` branch: `except ()` matches nothing, so the default
                # empty tuple is already fail-fast. One call site rather than two
                # identical ones that could drift apart.
                try:
                    result = sample_cache.submit(cache_job, prefetched=prefetched)
                except catch as exc:
                    # The serial executor runs the worker *inside* submit(), so on
                    # the default executor a raising sample never reaches
                    # store_results at all -- catching only there would leave the
                    # common path fail-fast while the pool path tolerated failures.
                    self._collector.record_caught_sample(
                        bench_res, cache_job.job_id, job.function_input, exc
                    )
                    continue
                submitted.append((job, result))
                # For serial execution, store results immediately so that
                # completed results are cached to disk before later jobs
                # may crash.
                if bench_run_cfg.executor == Executors.SERIAL:
                    self.store_results(result, bench_res, job, bench_run_cfg, rv_arrays)
            if bench_run_cfg.executor != Executors.SERIAL:
                # Separate cache hits (immediate) from pending futures so we
                # can use as_completed() to overlap result storage with
                # remaining computation.
                pending = {}  # concurrent.futures.Future -> (WorkerJob, JobFuture)
                for job, job_future in submitted:
                    # No assert_never arm: job_future arrives via an untyped tuple, so
                    # exhaustiveness would be an assertion, not a proof (plan 24 A1);
                    # the default arm is a real behavior anyway -- Ready (a cache hit)
                    # and Broken (a fallen-back-to-serial worker that returned None,
                    # recorded by store_results) are both stored immediately.
                    match job_future.state:
                        case Pending(future=future):
                            pending[future] = (job, job_future)
                        case _:
                            self.store_results(job_future, bench_res, job, bench_run_cfg, rv_arrays)
                for done in as_completed(pending):
                    worker_job, job_future = pending.pop(done)
                    self.store_results(job_future, bench_res, worker_job, bench_run_cfg, rv_arrays)
            bench_res.n_attempted = sample_cache.worker_fn_call_count - executed_before
        timings.job_execution_ms = elapsed()

        for inp in bench_res.bench_cfg.all_vars:
            self.add_metadata_to_dataset(bench_res, inp)

        return bench_res

    def store_results(
        self,
        job_result: JobFuture,
        bench_res: BenchResult,
        worker_job: WorkerJob,
        bench_run_cfg: BenchRunCfg,
        rv_arrays: dict[str, np.ndarray] | None = None,
    ) -> None:
        """Store worker job results into the n-dimensional result dataset."""
        self._collector.store_results(job_result, bench_res, worker_job, bench_run_cfg, rv_arrays)

    def _open_sample_cache(self) -> FutureCache:
        """Return the sample cache that the current run opened.

        A run opens the cache before it computes samples. Raise a clear error when
        a caller computes samples with no cache open, instead of failing later on
        an attribute of ``None``.
        """
        sample_cache = self.sample_cache
        if sample_cache is None:
            raise RuntimeError(
                "no sample cache is open: call init_sample_cache() or run_sweep() "
                "before calculate_benchmark_results()"
            )
        return sample_cache

    def init_sample_cache(self, run_cfg: BenchRunCfg) -> FutureCache:
        """Initialize the FutureCache for storing benchmark function results."""
        return self._executor.init_sample_cache(run_cfg)

    def clear_tag_from_sample_cache(self, tag: str, run_cfg: BenchRunCfg) -> None:
        """Clear all cached samples matching a specific tag."""
        self._executor.clear_tag_from_sample_cache(tag, run_cfg)

    def add_metadata_to_dataset(self, bench_res: BenchResult, input_var: ParametrizedSweep) -> None:
        """Add units, long names, and descriptions to xarray dataset attributes."""
        self._collector.add_metadata_to_dataset(bench_res, input_var)

    def report_results(
        self, bench_res: BenchResult, print_xarray: bool, print_pandas: bool
    ) -> None:
        """Log benchmark results as xarray or pandas DataFrame."""
        self._collector.report_results(bench_res, print_xarray, print_pandas)

    def clear_call_counts(self) -> None:
        """Clear the worker and cache call counts, to help debug and assert caching works."""
        self._executor.clear_call_counts()

    def get_result(self, index: int = -1) -> BenchResult:
        """Get a specific benchmark result from the results list.

        Args:
            index (int, optional): Index of the result to retrieve. Negative indices are supported,
                with -1 (default) returning the most recent result.

        Returns:
            BenchResult: The benchmark result at the specified index
        """
        return self.results[index]

    def get_ds(self, index: int = -1) -> xr.Dataset:
        """Get the xarray Dataset from a specific benchmark result.

        This is a convenience method that retrieves a result and returns its dataset.

        Args:
            index (int, optional): Index of the result to retrieve the dataset from.
                Negative indices are supported, with -1 (default) returning the most recent result.

        Returns:
            xr.Dataset: The xarray Dataset from the benchmark result
        """
        return self.get_result(index).to_xarray()

    def publish(self, remote_callback: Callable[[str], str]) -> str:
        """Publish the benchmark report to a remote location.

        Uses the provided callback to publish the benchmark report to a remote location
        such as a GitHub Pages site.

        Args:
            remote_callback (Callable[[str], str]): A function that takes a branch name
                and publishes the report, returning the URL where it's published

        Returns:
            str: The URL where the report has been published
        """
        branch_name = f"{self.bench_name}_{self.run_cfg.run_tag}"
        return self.report.publish(remote_callback, branch_name=branch_name)

    def get_result_vars(self, as_str: bool = True) -> list[str] | list[Parameter]:
        """Retrieve the result variables from the worker class instance.

        Args:
            as_str (bool): If True, the result variables are returned as strings.
                           If False, they are returned in their original form.
                           Default is True.

        Returns:
            list[str] | list[Parameter]: The result variables, as names or as the
                ``param.Parameter`` descriptors themselves.

        Raises:
            RuntimeError: If the worker class instance is not set.
        """
        if self.worker_class_instance is not None:
            if as_str:
                # str(): see WorkerManager.get_results_only -- param types `name` as
                # `str | None`, but a declared parameter always has one.
                return [str(i.name) for i in self.worker_class_instance.get_results_only()]
            return self.worker_class_instance.get_results_only()
        raise RuntimeError("Worker class instance not set")

    # ------------------------------------------------------------------
    # First-class optimization API
    # ------------------------------------------------------------------

    def optimize(
        self,
        title: str | None = None,
        input_vars: list | None = None,
        result_vars: list | None = None,
        const_vars: list | dict | None = None,
        n_trials: int = 100,
        sampler: optuna.samplers.BaseSampler | None = None,
        warm_start: bool = True,
        aggregate: bool | int | list[str] | None = None,
        agg_fn: AggFn | str = AggFn.MEAN.value,
        repeats: int = 1,
        tag: str = "",
        run_cfg: BenchRunCfg | None = None,
        plot: bool = True,
        catch: tuple[type[Exception], ...] = (),
    ) -> OptimizeResult | None:
        r"""Run optuna optimization directly — no full grid sweep required.

        **Objectives and direction.** The objectives are the result variables that declare
        an optimisation direction (``OptDir.minimize`` / ``OptDir.maximize``); variables
        left at ``OptDir.none`` are excluded. If no result variable declares a direction,
        a warning is logged and *None* is returned rather than running a study with
        nothing to optimise.

        **Single vs multi-objective.** One directional result variable creates a
        single-objective study, and :attr:`OptimizeResult.best_params` /
        :attr:`OptimizeResult.best_value` are available. Two or more create a
        multi-objective optuna study whose directions are those variables' ``OptDir``\ s
        in order; there is then no single best trial, so ``best_params``/``best_value``
        raise ``RuntimeError`` and :attr:`OptimizeResult.best_trials` returns the
        Pareto front instead. :meth:`OptimizeResult.summary` follows the same split,
        reporting the best value/params for one objective and the Pareto-front size for
        several.

        **Aggregation.** *aggregate* marks input dimensions that Optuna should not
        suggest. Those dimensions are looped over inside the objective function and their
        results combined with *agg_fn*, so Optuna sees one aggregated number per trial and
        never varies them. This finds the parameters that work best *across* the
        aggregated dimension rather than the best (aggregated-value, parameter) pair — the
        usual case being a nuisance dimension such as a random seed or a set of scenarios.
        *repeats* > 1 aggregates the same way, over repeated evaluations of one
        combination rather than over a dimension; the two compose, and each repeat gets
        its own cache key. An unrecognised *agg_fn* raises ``ValueError`` rather than
        silently falling back to the mean.

        **Warm start.** With *warm_start* (the default), evaluations already in the sample
        cache — including those from a preceding ``plot_sweep`` — are added to the study
        as completed trials before the new ones run, and counted in
        ``OptimizeResult.n_warm_start_trials``. Only samples measured under the study's
        constants and tag are used, and an aggregating study is seeded only with complete
        groups, reduced with *agg_fn*; one log line counts the samples left out. See
        :mod:`bencher.warm_start`.

        Args:
            title: Study name. Auto-generated when *None*.
            input_vars: Input variables to optimize over.  Detected from
                ``worker_class_instance`` when *None*.
            result_vars: Result variables (objectives).  Detected when *None*.
            const_vars: Constant variables.  Detected when *None*.
            n_trials: Number of new optuna trials to run.
            sampler: Optuna sampler.  Defaults to ``TPESampler``.
            warm_start: Seed the study with previously cached evaluations.
            aggregate: Dimensions to aggregate inside the objective function.
                Same semantics as ``plot_sweep``: *True* aggregates all but the
                first input dim, an *int N* aggregates the last N dims, or a
                *list[str]* names specific dims.  Aggregated dims are looped
                over internally so Optuna sees the aggregated value.
            agg_fn: Aggregation function name — one of the values of
                :class:`bencher.utils.AggFn` (``"mean"``, ``"sum"``, ``"max"``,
                ``"min"``, ``"median"``).  Applied when *aggregate* is set or
                *repeats* > 1.
            repeats: Number of times to evaluate each parameter combination.
                Each repeat uses a different ``repeat`` index and gets its own
                cache key.  Results are aggregated with *agg_fn*.
            tag: Cache tag (same semantics as ``plot_sweep``).
            run_cfg: Run configuration.  Defaults to ``BenchRunCfg()``.
            plot: If *True*, append visualisation to ``self.report``.
            catch: Exception types that should not abort the study.  Forwarded
                to ``optuna.Study.optimize``: a trial whose worker raises one
                of these is recorded as FAILED and the study continues with the
                remaining trials.  Use for flaky or expensive workers
                (simulator cold starts, network calls).  The default ``()``
                preserves fail-fast behaviour: any worker exception aborts the
                whole study.

        Returns:
            OptimizeResult wrapping the completed ``optuna.Study``.
        """
        if run_cfg is None:
            run_cfg = deepcopy(self.run_cfg) if self.run_cfg is not None else BenchRunCfg()

        # --- resolve variables (mirrors plot_sweep logic) ---------------
        input_vars_in, result_vars_in, const_vars_in = self._resolve_optimize_vars(
            input_vars, result_vars, const_vars, run_cfg
        )
        constant_inputs = self.define_const_inputs(const_vars_in) or {}

        # --- resolve aggregation ----------------------------------------
        optuna_vars, agg_vars = self._split_optuna_and_agg_vars(input_vars_in, aggregate)

        needs_agg = bool(agg_vars) or repeats > 1
        # normalize_agg_fn raises ValueError on an unknown value — the same
        # behaviour this site always had, now shared with the plotting path.
        agg_callable = AGG_FN_MAP[normalize_agg_fn(agg_fn)] if needs_agg else None

        if title is None:
            title = "Optimize " + " vs ".join(iv.name for iv in input_vars_in)

        # --- build lightweight BenchCfg for metadata --------------------
        result_hmaps = [r for r in result_vars_in if isinstance(r, ResultHmap)]
        result_vars_only = [r for r in result_vars_in if not isinstance(r, ResultHmap)]

        bench_cfg = BenchCfg(
            input_vars=input_vars_in,
            result_vars=result_vars_only,
            result_hmaps=result_hmaps,
            const_vars=const_vars_in,
            bench_name=self.bench_name,
            title=title,
            tag=run_cfg.run_tag + tag,
        )

        # --- (re)initialize sample cache for reading + writing -----------
        if self.sample_cache is not None:
            with suppress(Exception):
                self.sample_cache.close()
        run_cfg_for_cache = deepcopy(run_cfg)
        run_cfg_for_cache.overwrite_sample_cache = False
        sample_cache = self.sample_cache = self.init_sample_cache(run_cfg_for_cache)
        try:
            # --- determine optimisation directions --------------------------
            targets = bench_cfg.optuna_targets(as_var=True)
            if not targets:
                logger.warning(
                    "No result variables with an optimization direction found. "
                    "Skipping optimization. Set direction=OptDir.minimize or "
                    "OptDir.maximize on your ResultFloat to enable optimization."
                )
                return None
            directions = [t.direction for t in targets]
            target_names = [t.name for t in targets]

            # --- create study -----------------------------------------------
            if sampler is None:
                sampler = optuna.samplers.TPESampler()
            study = optuna.create_study(
                sampler=sampler,
                directions=directions,
                study_name=title,
            )

            # --- warm-start from cache / prior results ----------------------
            n_warm = 0
            if warm_start:
                spec = SeedSpec(
                    searched=optuna_vars,
                    agg_vars=agg_vars,
                    repeats=repeats,
                    agg_callable=agg_callable,
                    constants=constant_inputs,
                    tag=bench_cfg.tag,
                    target_names=target_names,
                )
                point_vars = {c[0].name: c[0] for c in const_vars_in}
                point_vars.update({iv.name: iv for iv in input_vars_in})
                n_warm = self._warm_start_from_cache(study, spec, point_vars, sample_cache)

            # --- run optimisation -------------------------------------------
            sample_vars = [r for r in result_vars_only if isinstance(r, ResultFloat)]
            samples: list[dict] = []
            objective = self._make_optuna_objective(
                sample_cache,
                optuna_vars,
                constant_inputs,
                target_names,
                bench_cfg.tag,
                agg_vars=agg_vars,
                agg_callable=agg_callable,
                repeats=repeats,
                samples=samples,
                sample_names=[r.name for r in sample_vars],
            )
            study.optimize(objective, n_trials=n_trials, catch=catch)

            # --- clean up cache -------------------------------------------------
            logger.info(sample_cache.stats())
            sample_cache.close()
        finally:
            # Close the sample cache also when the study raises or returns early,
            # as run_sweep does; the next call on this Bench opens it again.
            sample_cache.close_db()

        samples_res = self._optimize_samples_result(
            samples,
            [v.name for v in optuna_vars + agg_vars],
            sample_vars,
            title,
            plot,
            const_vars=const_vars_in,
            tag=bench_cfg.tag,
        )

        result = OptimizeResult(
            study=study,
            n_warm_start_trials=n_warm,
            n_new_trials=n_trials,
            target_names=target_names,
            bench_cfg=bench_cfg,
            aggregation=Aggregation(
                fn=normalize_agg_fn(agg_fn), dims=tuple(v.name for v in agg_vars)
            )
            if needs_agg
            else None,
            result=samples_res,
        )

        if plot and self.results:
            # Held, so that under `-W error` a failed result does not stop the later ones.
            with held_render_failures() as failures:
                for res in self.results:
                    # A samples result is a points result: it cannot become a study.
                    if any(res is o for o in self._optimize_sample_results):
                        continue
                    try:
                        self.report.append_to_result(res, res.to_optuna_plots())
                    except Exception as exc:  # noqa: BLE001 - a failed plot shows as a pane, not a crash
                        self.report.append(failures.report("Optuna plot generation", exc))

        return result

    def plot_pareto_front(
        self,
        result: OptimizeResult,
        title: str | None = None,
        result_vars: list | None = None,
        description: str | None = None,
        objective: str | None = None,
        run_cfg: BenchRunCfg | None = None,
        tag: str = "",
        plot_callbacks: list[Callable] | bool | None = None,
        auto_plot: bool | None = None,
    ) -> BenchResult:
        """Sweep along a study's Pareto front so every design on it gets the full report.

        A Pareto front is a *set* of trials, and optuna draws it as a scatter: one dot
        per design, legible only as its objective values. This lays the same trials out
        as a sweep dimension, ``pareto_rank`` — the front ordered along *objective* (the
        first target by default) best first, see :meth:`OptimizeResult.pareto_trials` —
        and evaluates every result var the worker produces at each rank. The front then
        gets whatever a sweep gets: the objectives as curves along the rank, and any media
        the worker records — an image, a rerun scene — tiled one pane per design or, under
        ``backend="rerun"``, on one timeline whose scrubber walks the front. A
        single-objective study has a front of one, so this is also how its winner is
        rendered.

        The dimensions the study looped inside each trial (``optimize(aggregate=...)``)
        are swept beside the rank, at the values the study looped, so a design is shown
        under every condition it was judged across rather than one of them.

        The searched inputs are not dimensions — a front is not a grid — so they travel
        as coordinates *on* ``pareto_rank`` (``ds.coords["x"]``, one value per rank), and
        so does each objective's aggregated value where the study aggregated at all --
        over looped dimensions or only over its repeats. The rerun
        timeline reads those out at the cursor, so scrubbing the front says which design
        is on screen.

        A warm-started trial carries the same reduction: warm start seeds an aggregating
        study only with complete groups, reduced the study's own way.

        The front is never thinned: a rank is a design, so ``subsampling_divisions`` and
        ``samples_per_var`` are ignored here, and the aggregated dimensions run at the
        study's own resolution. Nor is it cached: a rank is a *position* on this front
        and names no design, so neither cache key can tell one front from another, and
        both are turned off here. Every rank is evaluated afresh, against the trial's
        own inputs.

        Args:
            result: The study to lay out, as :meth:`optimize` returned it.
            title: Tab title. Defaults to ``"Pareto front of <objectives>"``.
            result_vars: Result variables to evaluate at each rank; names resolve
                against this bench's worker. Defaults to every result variable the
                worker declares, so the media that makes a front worth walking is
                there and not just the numbers it was ranked on; a bench built on a
                bare function falls back to the study's own result vars.
            description: Prose under the title.
            objective: The target to order the front along. Defaults to the first.
            run_cfg: Run configuration. Defaults to a copy of this bench's.
            tag: Cache tag, as for :meth:`plot_sweep`.
            plot_callbacks: As for :meth:`plot_sweep`.
            auto_plot: As for :meth:`plot_sweep`; ``None`` defers to ``run_cfg``.

        A front of one -- every single-objective study -- is a sweep of one sample, so
        the rank and everything riding on it squeeze away in the usual reductions. That
        is the winner rendered as a point, which is what there is to show.

        Returns:
            BenchResult: the sweep along the front. Appended to the report, not to
            ``self.results``: its inputs are the rank, which the worker does not take,
            so a later :meth:`optimize` must not inherit them as defaults.

        Raises:
            ValueError: if the study finished no trial, was run without a
                ``bench_cfg``, *objective* is not one of its targets, or a trial on
                the front names no value for one of the searched inputs.
            RuntimeError: if this bench has a worker *class* rather than a callable
                worker. Every rank here is a fresh evaluation, which a
                declaration-only bench cannot run.
        """
        if result.bench_cfg is None:
            raise ValueError("plot_pareto_front needs the study's bench_cfg to know its inputs")
        worker = self.worker
        if worker is None:
            # A declaration-only bench (set_worker_class) can describe a sweep but not
            # run one, and every rank here is a fresh evaluation.
            raise RuntimeError(
                "plot_pareto_front re-evaluates each design, so it needs a callable "
                "worker; this bench was attached a worker class for declaration only"
            )
        trials = result.pareto_trials(objective)
        if not trials:
            raise ValueError("the study finished no trial, so there is no front to lay out")
        if run_cfg is None:
            run_cfg = deepcopy(self.run_cfg) if self.run_cfg is not None else BenchRunCfg()
        else:
            run_cfg = deepcopy(run_cfg)
        # A rank is a design and the aggregated dims are what the study looped, so
        # neither may be thinned to a resolution the study never ran at.
        run_cfg.subsampling_divisions = 0
        run_cfg.samples_per_var = None
        # Neither cache can see the designs: they live in the closure below, while
        # `hash_persistent` is built from this sweep's vars and the per-sample key is
        # `sample_cache_key(job_args, tag)` -- and the only input here is a rank,
        # which is the same 0..n-1 for every front. So a second front over the same
        # bench was served the first one's samples under its own coordinates.
        run_cfg.cache_results = False
        run_cfg.cache_samples = False

        # Read before plot_sweep, which writes its own auto_plot argument back onto
        # the run_cfg it is handed -- so asking afterwards would always read False.
        append = run_cfg.auto_plot if auto_plot is None else auto_plot

        cfg = result.bench_cfg
        along = result.target_names[0] if objective is None else objective
        looped = result.aggregation.dims if result.aggregation else ()
        swept = [deepcopy(iv) for iv in cfg.input_vars if iv.name in looped]
        searched = [iv for iv in cfg.input_vars if iv.name not in looped]
        designs = [_pareto_design(trial, searched) for trial in trials]
        # Bounds rather than sample_values: an IntSweep over 0..n-1 yields every one
        # of them, and only the bounds form carries the range optuna-side readers and
        # the persistent hash both ask a sweep for.
        rank = IntSweep(
            default=0,
            bounds=(0, len(designs) - 1),
            doc=f"Position along the Pareto front, best {along} first",
        )
        rank.name = PARETO_RANK
        if result_vars is not None:
            result_vars_in = [
                self.convert_vars_to_params(rv, "result", run_cfg) for rv in result_vars
            ]
        elif self.worker_class_instance is not None:
            # Everything the worker produces, not the study's objectives. A study
            # searches on the numbers it can rank, and what makes a front worth
            # walking is usually the thing it cannot -- the scene, the pattern, the
            # picture of the design. Defaulting to the objectives left exactly that
            # out, so the sweep had no media to put on a timeline.
            result_vars_in = self.get_result_vars(as_str=False)
        else:
            result_vars_in = deepcopy(cfg.result_vars)

        front = Bench(
            self.bench_name,
            _ParetoFrontWorker(worker, designs),
            run_cfg=run_cfg,
            report=self.report,
        )
        front.plot_callbacks = self.plot_callbacks
        if title is None:
            title = "Pareto front of " + " vs ".join(result.target_names)
        res = front.plot_sweep(
            title=title,
            input_vars=[rank, *swept],
            result_vars=result_vars_in,
            const_vars=deepcopy(cfg.const_vars),
            description=description,
            tag=tag,
            run_cfg=run_cfg,
            plot_callbacks=plot_callbacks,
            auto_plot=False,
        )

        coords = {iv.name: (PARETO_RANK, [d[iv.name] for d in designs]) for iv in searched}
        by_name = {rv.name: rv for rv in cfg.result_vars}
        # What the study read for each design. Where it aggregated -- over looped
        # dimensions, over repeats, or both -- that is a different number from any one
        # of the samples beside the rank, so it gets a coordinate of its own; where it
        # did not, the result variable is already one value per rank and is the same
        # number.
        scored = {
            target: f"{target}_{result.aggregation.fn.value}" if result.aggregation else target
            for target in result.target_names
        }
        if result.aggregation:
            for index, target in enumerate(result.target_names):
                coords[scored[target]] = (
                    PARETO_RANK,
                    [trial.values[index] for trial in trials],
                )
        res.ds = res.ds.assign_coords(coords)
        for iv in searched:
            units = getattr(iv, "units", None)
            if units:
                res.ds.coords[iv.name].attrs["units"] = units
        if result.aggregation:
            for target in result.target_names:
                units = getattr(by_name.get(target), "units", None)
                if units:
                    res.ds.coords[scored[target]].attrs["units"] = units
        # Two or more objectives are a picture: the front in the space it was ranked
        # in, with the cursor's own design marked on it, which is what says where along
        # the trade a tick sits. Two are drawn on a flat frame, three go in a rerun 3-D
        # view the reader can orbit, and past three there is no space to put the front
        # in, so it is drawn as parallel coordinates. One objective has no trade to
        # show, so it does not ask for one.
        if len(result.target_names) > 1:
            res.ds.attrs[READOUT_SCATTER_ATTR] = [scored[target] for target in result.target_names]
            res.ds.attrs[READOUT_SCATTER_TITLE_ATTR] = "Pareto front"
            res.ds.attrs[READOUT_SCATTER_DIRECTIONS_ATTR] = [
                str(direction) for direction in result.target_directions
            ]
        # The coordinates went on after the dataset was set up, so its derived
        # views (plot counts, the to_dataset cache) are rebuilt to see them.
        res.post_setup()

        if append:
            self._append_to_report(res)
            if len(result.target_names) in (2, 3):
                # Optuna's own picture of the front, in the same tab as the walk
                # along it: every trial the study ran as a point in objective space,
                # dominated ones included, so the front is read against the search
                # that found it and not only against itself. Two and three objectives
                # are what optuna itself will draw.
                self.report.append(self._pareto_plot_pane(result))
        return res

    @staticmethod
    def _pareto_plot_pane(result: OptimizeResult) -> pn.viewable.Viewable:
        """Optuna's Pareto-front scatter of *result* as a panel pane."""
        # Function-scoped: optuna.visualization imports plotly, which is a slow
        # import nothing else on the path needs.
        with full_install_required():
            from optuna.visualization import plot_pareto_front

        figure = plot_pareto_front(result.study, target_names=list(result.target_names))
        return pn.pane.Plotly(figure)

    def _append_to_report(self, bench_res: BenchResult) -> None:
        """Render *bench_res* into the report, through the split path when forced."""
        if os.environ.get("BENCHER_FORCE_SPLIT_RENDER"):
            self._append_result_via_split(bench_res)
        else:
            self.report.append_result(bench_res)

    # ------------------------------------------------------------------
    # Private helpers for optimize()
    # ------------------------------------------------------------------

    def _resolve_optimize_vars(
        self,
        input_vars: list | None,
        result_vars: list | None,
        const_vars: list | dict | None,
        run_cfg: BenchRunCfg,
    ) -> tuple[list, list, list[tuple[param.Parameter, Any]]]:
        """Deep-copy and convert variable lists to param.Parameter objects."""
        input_vars_in = deepcopy(input_vars)
        result_vars_in = deepcopy(result_vars)
        const_vars_in = deepcopy(const_vars)

        # Prefer variables from the last plot_sweep result so that
        # optimize() matches the preceding sweep by default. The samples result of an
        # earlier optimize() is not a sweep: its points are what that study tried.
        sweeps = [r for r in self.results if not any(r is o for o in self._optimize_sample_results)]
        last_cfg = sweeps[-1].bench_cfg if sweeps else None
        if last_cfg is not None:
            if input_vars_in is None:
                input_vars_in = deepcopy(last_cfg.input_vars)
            if result_vars_in is None:
                result_vars_in = deepcopy(last_cfg.result_vars)
            if const_vars_in is None:
                const_vars_in = deepcopy(last_cfg.const_vars)

        # Use worker_class_instance if available; fall back to extracting
        # the ParametrizedSweep from a bound-method worker so that
        # optimize() can auto-detect variables even when the Bench was
        # created with e.g. ``Bench("name", explorer.some_method)``.
        instance = self.worker_class_instance
        if instance is None:
            bound_self = getattr(self.worker, "__self__", None)
            if bound_self is not None and isinstance(bound_self, ParametrizedSweep):
                instance = bound_self

        if instance is not None:
            if input_vars_in is None:
                input_vars_in = (
                    deepcopy(self.input_vars)
                    if self.input_vars is not None
                    else instance.get_inputs_only()
                )
            if result_vars_in is None:
                result_vars_in = (
                    deepcopy(self.result_vars)
                    if self.result_vars is not None
                    else instance.get_results_only()
                )
            if const_vars_in is None:
                const_vars_in = (
                    deepcopy(self.const_vars)
                    if self.const_vars is not None
                    else instance.get_input_defaults()
                )
        else:
            input_vars_in = input_vars_in or []
            result_vars_in = result_vars_in or []
            const_vars_in = const_vars_in or []

        def _convert_seq(seq: list, kind: str) -> list[param.Parameter]:
            return [self.convert_vars_to_params(v, kind, run_cfg) for v in seq]

        input_vars_in = _convert_seq(input_vars_in, "input")
        result_vars_in = _convert_seq(result_vars_in, "result")
        for iv in input_vars_in:
            if isinstance(iv, PointsSweep):
                # ValueError: the variable is valid; its use as a search space is not.
                raise ValueError(  # noqa: TRY004
                    f"optimize() cannot search over the points sweep '{iv.name}': a list of "
                    "chosen points is not a search space. Pass the sweep variables of its "
                    f"inputs ({', '.join(_point_keys(iv))}) as input_vars instead."
                )

        if isinstance(const_vars_in, dict):
            const_vars_in = list(const_vars_in.items())
        const_vars_in = [
            (self.convert_vars_to_params(k, "const", run_cfg), v) for k, v in const_vars_in
        ]

        # Remove inputs that appear in const_vars
        input_names = {iv.name for iv in input_vars_in}
        const_vars_in = [c for c in const_vars_in if c[0].name not in input_names]

        return input_vars_in, result_vars_in, const_vars_in

    @staticmethod
    def _build_cache_key(inputs: dict, tag: str) -> str:
        """Build the per-sample cache key, the same key as the sweep path."""
        return sample_cache_key(inputs, tag)

    def _warm_from_results(
        self,
        study: optuna.Study,
        spec: SeedSpec,
        point_vars: Mapping[str, param.Parameter],
        left_out: LeftOut,
    ) -> int:
        """Seed *study* from in-memory BenchResult objects. Returns count added.

        The study's objectives (``spec.target_names``) need not be the sweep's: a
        result variable gains a direction for the sake of one study and is then an
        optuna target of every sweep that records it. Building trials from the
        sweep's own targets therefore made a one-objective study reject every seed
        it was offered, since a trial's values are positional against the study's
        directions.

        ``self.results`` holds whatever sweeps this bench has run, so a result that
        records none of the study's objectives is not a mismatch to report -- it is
        simply not a seed, and it is skipped quietly. A result that does record them
        and still gives no trial is a seed that was lost: that is logged as a warning
        with the reason, not hidden.

        A sample seeds the study only when the study would have measured the same
        number itself: see :mod:`bencher.warm_start`. The samples left out for that
        are counted in *left_out*, which the caller logs once.

        *point_vars* are the study's input and constant variables by name: they turn
        the points of a points result (e.g. the samples of an earlier study) into
        recorded inputs.
        """
        added = 0
        for res in self.results:
            if len(res.ds.sizes) == 0:
                continue
            if not set(spec.target_names) <= set(res.bench_cfg.optuna_targets()):
                logger.debug("Result '%s' records no study target", res.bench_cfg.title)
                continue
            try:
                samples = samples_of_result(res, spec, point_vars)
                left_out.recorded += len(samples)
                if (res.bench_cfg.tag or "") != (spec.tag or ""):
                    left_out.add(OTHER_TAG, len(samples))
                    continue
                trials = seeds_from_samples(samples, spec, left_out)
                study.add_trials(trials)
                added += len(trials)
            except Exception as e:
                logger.warning("Warm start could not use result '%s': %s", res.bench_cfg.title, e)
                logger.debug("Failed to warm-start from result", exc_info=True)
        return added

    def _warm_from_sample_cache(
        self, study: optuna.Study, spec: SeedSpec, sample_cache: FutureCache
    ) -> int:
        """Seed *study* from the on-disk sample cache. Returns count added.

        The keys looked up are the ones the study's own objective writes: each
        searched design, at every aggregated combination and every repeat, under the
        study's constants and tag. A design seeds the study only when every one of
        those keys holds a sample, and then as one trial whose values are the study's
        own reduction of them.
        """
        cache = sample_cache.cache
        if cache is None or len(cache) == 0:
            return 0
        try:
            grids = [list(iv.values()) for iv in spec.searched]
        except Exception:
            # Not every sweep var can enumerate its values (e.g. dynamically
            # populated selectors); with no grid there is no key to look up.
            logger.debug("Warm start: a searched input cannot list its values", exc_info=True)
            return 0
        slots = spec.slots()
        if not grids or slots is None:
            return 0

        names = [iv.name for iv in spec.searched]
        added = 0
        for combo in product(*grids):
            design = dict(zip(names, combo, strict=True))
            group = []
            for agg_combo, rep in slots:
                key_inputs = _agg_job_args(design, list(spec.agg_vars), agg_combo)
                key_inputs.update(spec.constants)
                key_inputs["repeat"] = rep
                result_dict = cache.get(self._build_cache_key(key_inputs, spec.tag))
                if not isinstance(result_dict, dict) or not all(
                    tn in result_dict for tn in spec.target_names
                ):
                    break
                group.append([result_dict[tn] for tn in spec.target_names])
            else:
                if spec.agg_callable is None:
                    values = group[0]
                else:
                    values = [
                        spec.agg_callable([g[t] for g in group])
                        for t in range(len(spec.target_names))
                    ]
                try:
                    study.add_trial(spec.make_trial(design, values))
                    added += 1
                except Exception:
                    logger.debug("Failed to warm-start trial from cache", exc_info=True)
        return added

    def _warm_start_from_cache(
        self,
        study: optuna.Study,
        spec: SeedSpec,
        point_vars: Mapping[str, param.Parameter],
        sample_cache: FutureCache,
    ) -> int:
        """Seed *study* with earlier evaluations. Returns count of added trials.

        Logs one line that says how many recorded samples were left out, and why.
        """
        left_out = LeftOut()
        added = self._warm_from_results(study, spec, point_vars, left_out)
        added += self._warm_from_sample_cache(study, spec, sample_cache)
        left_out.log()
        return added

    def _optimize_samples_result(
        self,
        samples: list[dict],
        input_names: list[str],
        result_vars: list[ResultFloat],
        title: str,
        plot: bool,
        const_vars: list | None = None,
        tag: str = "",
    ) -> BenchResult | None:
        """Make the points result that ``OptimizeResult.result`` holds.

        Rows with equal inputs become repeats of one point, so a design the study
        tried twice gets more repeats. The result joins ``self.results`` (so a later
        study can warm-start from it) and the report, as a sweep result does. It
        records the study's *const_vars* and *tag*, so a later study takes its samples
        as seeds only when it runs under the same ones.
        """
        if not samples or not result_vars:
            return None
        import pandas as pd

        from bencher.results.points_result import _points_result

        try:
            res = _points_result(
                pd.DataFrame(samples),
                input_names,
                result_vars,
                bench_name=self.bench_name,
                title=title,
            )
        except (TypeError, ValueError) as e:
            # The study is done and is still a good answer; only the sample table
            # failed (e.g. an input a point cannot hold). Say so, do not lose the study.
            logger.warning("optimize: could not keep the samples as a result: %s", e)
            return None
        res.bench_cfg.const_vars = list(const_vars or [])
        res.bench_cfg.tag = tag
        res.bench_cfg.plot_callbacks = self.plot_callbacks or [BenchResult.to_auto_plots]
        if plot and PLOTTING_INSTALLED:
            self._append_to_report(res)
        else:
            self.report.record_result(res)
        self.results.append(res)
        self._optimize_sample_results.append(res)
        return res

    @staticmethod
    def _split_optuna_and_agg_vars(
        input_vars: list[param.Parameter], aggregate: bool | int | list[str] | None
    ) -> tuple[list[param.Parameter], list[param.Parameter]]:
        """Partition *input_vars* into Optuna-tuned and aggregated lists."""
        input_var_names = [iv.name for iv in input_vars]
        agg_over_dims = resolve_aggregate(aggregate, input_var_names)
        if agg_over_dims:
            agg_set = set(agg_over_dims)
            optuna_vars = [iv for iv in input_vars if iv.name not in agg_set]
            agg_vars = [iv for iv in input_vars if iv.name in agg_set]
        else:
            optuna_vars = input_vars
            agg_vars = []
        return optuna_vars, agg_vars

    def _run_optuna_job(
        self,
        sample_cache: FutureCache,
        trial: optuna.trial.Trial,
        job_args: dict,
        repeat: int,
        constant_inputs: dict,
        tag: str,
    ) -> dict:
        """Submit a single worker evaluation and return the result dict."""
        full_input = dict(job_args)
        full_input.update(constant_inputs)
        full_input["repeat"] = repeat

        cache_key = self._build_cache_key(full_input, tag)
        # Mirror the sweep path (WorkerJob.function_input): constants must reach the
        # worker, not just the cache key. Collisions with input_vars are already
        # stripped in _resolve_optimize_vars, so suggested values are never clobbered.
        # deepcopy for the same mutation safety worker_kwargs_wrapper gives the sweep
        # path: a worker mutating a mutable constant must not leak state across trials.
        job = Job(
            job_id=f"optimize:trial_{trial.number}",
            function=self.worker,
            job_args=deepcopy(dict(job_args) | constant_inputs),
            job_key=cache_key,
            tag=tag,
        )
        # Same boundary check as store_results: the optimize path consumes the result
        # dict directly, so a worker returning None must fail here by name rather than
        # as a downstream subscript error (B3, plan 23 P2). Since P5 the check lives
        # inside `result()` itself, which is total and raises WorkerContractError for
        # a worker that returned nothing -- on either executor path.
        #
        # Unlike the sweep path this one *is* inside a `catch=`, because the objective
        # runs under `study.optimize(..., catch=catch)`. That asymmetry is pre-existing
        # and not a behaviour change: with `catch=Exception` the old code was absorbed
        # here too, as an AssertionError on serial and a `None` subscript TypeError on
        # the pool. Only the message and the serial/parallel agreement improve. Making
        # optuna's catch selective is its own decision, not B3's.
        return sample_cache.submit(job).result()

    def _make_optuna_objective(
        self,
        sample_cache: FutureCache,
        input_vars: list[param.Parameter],
        constant_inputs: dict,
        target_names: list[str],
        tag: str,
        agg_vars: list[param.Parameter] | None = None,
        agg_callable: Callable | None = None,
        repeats: int = 1,
        samples: list[dict] | None = None,
        sample_names: Sequence[str] = (),
    ) -> Callable[[optuna.trial.Trial], Any]:
        """Return an objective function compatible with ``study.optimize()``.

        When *samples* is a list, every evaluation appends one row to it: the job's
        inputs and the values of *sample_names* that the worker returned. With the
        sample cache on, a job the study already ran reads that sample back, so it
        gives no second row.
        """
        import numpy as np

        recorded: set[str] = set()

        def run(trial: optuna.trial.Trial, job_args: dict, rep: int) -> dict:
            result_dict = self._run_optuna_job(
                sample_cache, trial, job_args, rep, constant_inputs, tag
            )
            if sample_cache.cache is not None:
                key = self._build_cache_key({**job_args, "repeat": rep}, tag)
                if key in recorded:
                    return result_dict
                recorded.add(key)
            if samples is not None:
                row = dict(job_args)
                # A table column of a ResultBool holds 0 or 1, as a sweep stores it.
                row.update(
                    {
                        n: float(v) if isinstance(v, bool | np.bool_) else v
                        for n in sample_names
                        for v in [result_dict.get(n)]
                    }
                )
                samples.append(row)
            return result_dict

        def objective(trial: optuna.trial.Trial) -> Any:
            kwargs = {iv.name: sweep_var_to_suggest(iv, trial) for iv in input_vars}

            # Non-None exactly when `needs_agg` held at the caller (agg_vars or repeats>1),
            # so testing it here narrows the type instead of duplicating that condition.
            if agg_callable is not None:
                agg_combos = list(product(*(v.values() for v in agg_vars))) if agg_vars else [()]
                all_results = [
                    run(trial, _agg_job_args(kwargs, agg_vars, combo), rep)
                    for combo in agg_combos
                    for rep in range(1, repeats + 1)
                ]
                output = [agg_callable([r[tn] for r in all_results]) for tn in target_names]
            else:
                result_dict = run(trial, kwargs, 1)
                output = [result_dict[tn] for tn in target_names]

            return tuple(output) if len(output) > 1 else output[0]

        return objective

    def to(
        self,
        result_type: BenchResult,
        result_var: Parameter | None = None,
        override: bool = True,
        **kwargs: Any,
    ) -> BenchResult:
        """Return the current instance of BenchResult.

        Returns:
            BenchResult: The current instance of the benchmark result
        """
        return self.get_result().to(
            result_type=result_type, result_var=result_var, override=override, **kwargs
        )

    def add(
        self,
        result_type: BenchResult,
        result_var: Parameter | None = None,
        override: bool = True,
        **kwargs: Any,
    ) -> None:
        self.report.append(self.to(result_type, result_var=result_var, override=override, **kwargs))
