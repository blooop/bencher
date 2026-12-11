from __future__ import annotations

import inspect
import logging
import os
import shutil
import tempfile
import warnings
import webbrowser
from collections.abc import Callable
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from bencher.bench_cfg import BenchCfg, BenchRunCfg, ShowMode, normalize_show
from bencher.bench_report import BenchReport, GithubPagesCfg, Publisher
from bencher.bencher import Bench
from bencher.execution import execution_scope
from bencher.launch_env import show_disabled_by_env
from bencher.optional_deps import (
    FULL_INSTALL_COMMAND,
    PLOTTING_INSTALLED,
    FullInstallRequiredError,
)
from bencher.publication_target import PublicationTarget, commit_frozen_report
from bencher.utils import UNSET

if TYPE_CHECKING:
    from bencher.publishing import CompleteReportPublisher, Published
    from bencher.utils import _Unset
    from bencher.variables.parametrised_sweep import ParametrizedSweep

logger = logging.getLogger(__name__)

# A BenchableV1 callable takes (run_cfg, report); a BenchableV2 one takes only run_cfg.
_BENCHABLE_V1_ARITY = 2


def _resolve_cache_samples(
    cache_samples: bool | None, kwargs: dict[str, Any], stacklevel: int = 2
) -> bool | None:
    """Handle deprecated ``cache_results`` kwarg, returning resolved *cache_samples*.

    Pops ``cache_results`` from *kwargs*, emits a ``DeprecationWarning``, and
    raises ``TypeError`` on conflicts or unexpected kwargs.
    """
    if "cache_results" in kwargs:
        if cache_samples is not None:
            raise TypeError(
                "Cannot pass both 'cache_samples' and deprecated 'cache_results'. "
                "Use 'cache_samples' only."
            )
        warnings.warn(
            "cache_results parameter is deprecated. Use 'cache_samples' instead.",
            DeprecationWarning,
            stacklevel=stacklevel + 1,
        )
        cache_samples = kwargs.pop("cache_results")
    if kwargs:
        raise TypeError(f"Unexpected keyword arguments: {', '.join(kwargs)}")
    return cache_samples


@runtime_checkable
class BenchableV1(Protocol):
    """Legacy two-argument bench callable: bench(run_cfg, report)."""

    def __call__(
        self, run_cfg: BenchRunCfg, report: BenchReport
    ) -> BenchCfg:  # pragma: no cover - typing only
        ...


@runtime_checkable
class BenchableV2(Protocol):
    """New one-argument bench callable: bench(run_cfg)."""

    def __call__(self, run_cfg: BenchRunCfg) -> BenchCfg:  # pragma: no cover - typing only
        ...


# Accept both versions during transition
Benchable = BenchableV1 | BenchableV2


# bn.run with a sampling_context shows the report only after BenchRunner.run returns.
# It sets this to that show, so the light-install check in BenchRunner.run sees it too.
# BenchRunner.run takes the value and clears it, so a nested run judges its own show.
_show_after_run: ContextVar[bool | str | ShowMode | None] = ContextVar(
    "_show_after_run", default=None
)

# What each request is, and the option that runs without it.
_REPORT_REQUESTS = {
    "save": "save=False",
    "show": "show=False",
    "publish": "publish=False",
    "export": "no report_directory, BENCHER_REPORT_DIR or publication",
}


_TEXT_OUTPUT = "Text output works without it: bn.result_to_json() and `bencher compare`."


def _light_install_skips_show(
    *, save: bool, show: bool | str | ShowMode, export: bool = False, publish: bool = False
) -> bool:
    """Decide, before the sweep, what a light install does with the report a run asks for.

    The HTML report needs panel. Showing it is display only, so a light install logs
    one line and the run returns its results: returns True, and the caller drops the
    show. Saving, publishing or exporting it (``report_directory`` and ``publication``
    export the complete report) is output the caller asked to keep, so that raises
    ``FullInstallRequiredError`` here, before any sample is taken -- never after the
    sweep, where the samples would be lost.
    """
    if PLOTTING_INSTALLED:
        return False
    show_mode = ShowMode.NONE if show_disabled_by_env() else normalize_show(show)
    wanted = {
        "save": save,
        "show": show_mode is not ShowMode.NONE,
        "publish": publish,
        "export": export,
    }
    asked = [verb for verb, is_wanted in wanted.items() if is_wanted]
    if asked == ["show"]:
        logger.warning(
            "bencher: the HTML report needs `%s`, so this light install does not show it; "
            "the run returns its results. %s",
            FULL_INSTALL_COMMAND,
            _TEXT_OUTPUT,
        )
        return True
    if asked:
        raise FullInstallRequiredError(
            f"bencher: this run asks to {' and '.join(asked)} the HTML report, and the "
            f"report needs `{FULL_INSTALL_COMMAND}`. Nothing was sampled. To run on this "
            f"light install without the report, use "
            f"{'; '.join(_REPORT_REQUESTS[verb] for verb in asked)}. {_TEXT_OUTPUT}",
            name="panel",
        )
    return False


class BenchRunner:
    """A class to manage running multiple benchmarks in groups, or running the same benchmark but at multiple resolutions.

    BenchRunner provides a framework for organizing, configuring, and executing multiple
    benchmark runs with different parameters. It supports progressive refinement of benchmark
    resolution, caching of results, and publication of results to various formats.
    """

    def __init__(
        self,
        name: str | Benchable | None = None,
        bench_class: ParametrizedSweep | None = None,
        run_cfg: BenchRunCfg | None = None,
        publisher: Callable | None = None,
        run_tag: str | None = None,
    ) -> None:
        """Initialize a BenchRunner instance.

        Args:
            name (str, optional): The name of the benchmark runner, used for reports and caching.
                If None, auto-generates a unique name. Defaults to None.
            bench_class (ParametrizedSweep, optional): An initial benchmark class to add. Defaults to None.
            run_cfg (BenchRunCfg, optional): Configuration for benchmark execution. Defaults to None.
            publisher (Callable, optional): Function to publish results. Defaults to None.
            run_tag (str, optional): Tag for the run, used in naming and caching. If provided,
                overrides the run_tag in run_cfg. Defaults to None.
        """
        self.bench_fns = []

        # Handle name parameter - can be None, string, or Benchable
        if name is None:
            self.name = self._generate_name()
        elif isinstance(name, str):
            self.name = name
        elif isinstance(name, Callable):
            self.name = name.__name__
            self.bench_fns.append(name)
        else:
            # Fallback - treat as name
            self.name = str(name)

        self.run_cfg = BenchRunner.setup_run_cfg(run_cfg)
        # Override run_tag if provided as parameter
        if run_tag is not None:
            self.run_cfg.run_tag = run_tag
        self.publisher = publisher
        if bench_class is not None:
            self.add_bench(bench_class)
        self.results = []
        self.servers = []
        # The receipt of the last inline publication, for a caller that wants the
        # URL rather than the file the target may have been told to write it to.
        self.publication: Published | None = None

    def _generate_name(self) -> str:
        """Generate a unique name for the BenchRunner instance.

        Returns:
            str: A unique name based on timestamp, object id, and random value
        """
        import hashlib
        import random
        import time

        # Create a unique name based on timestamp, object id, and random value
        timestamp = int(time.time() * 1000)  # millisecond precision
        obj_id = id(self)
        random_val = random.randint(0, 999999)  # noqa: S311 - name uniqueness, not crypto

        # Create a hash from these values
        unique_string = f"{timestamp}_{obj_id}_{random_val}"
        hash_obj = hashlib.md5(unique_string.encode(), usedforsecurity=False)
        hash_hex = hash_obj.hexdigest()[:8]  # Use first 8 characters

        return f"bench_runner_{hash_hex}"

    @staticmethod
    def setup_run_cfg(
        run_cfg: BenchRunCfg | None = None,
        subsampling_divisions: int | _Unset = UNSET,
        cache_samples: bool = False,
        over_time: bool | None = None,
        level: int | None = None,
    ) -> BenchRunCfg:
        """Configure benchmark run settings with reasonable defaults.

        Creates a copy of the provided configuration with the specified subsampling_divisions and
        caching behavior settings applied.

        Args:
            run_cfg (BenchRunCfg, optional): Base configuration to modify. Defaults to None.
            subsampling_divisions (int, optional): Benchmark sampling resolution subsampling_divisions. Defaults to 2.
            cache_samples (bool, optional): Whether to enable sample caching. Defaults to False.
            over_time (bool, optional): Enable time-series benchmarking. None preserves run_cfg value.
            level (int, optional): Deprecated. Use ``subsampling_divisions`` instead.

        Returns:
            BenchRunCfg: A new configuration object with the specified settings
        """
        if level is not None:
            if subsampling_divisions is not UNSET:
                raise TypeError(
                    "Cannot pass both 'level' and 'subsampling_divisions'; use 'subsampling_divisions' only."
                )
            warnings.warn(
                "The 'level' parameter is deprecated; use 'subsampling_divisions' instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            subsampling_divisions = level
        if subsampling_divisions is UNSET:
            subsampling_divisions = 2
        run_cfg_out = BenchRunCfg() if run_cfg is None else deepcopy(run_cfg)
        run_cfg_out.cache_samples = cache_samples
        run_cfg_out.only_hash_tag = cache_samples
        run_cfg_out.subsampling_divisions = subsampling_divisions
        if over_time is not None:
            run_cfg_out.over_time = over_time
        return run_cfg_out

    @staticmethod
    def from_parametrized_sweep(
        class_instance: ParametrizedSweep,
        run_cfg: BenchRunCfg | None = None,
        report: BenchReport | None = None,
    ) -> Bench:
        """Create a Bench instance from a ParametrizedSweep class.

        Args:
            class_instance (ParametrizedSweep): The parametrized sweep class instance to benchmark
            run_cfg (BenchRunCfg, optional): Configuration for benchmark execution. Defaults to None.
            report (BenchReport, optional): Report to store benchmark results. Defaults to None.

        Returns:
            Bench: A configured Bench instance ready to run the benchmark
        """
        if run_cfg is None:
            run_cfg = BenchRunCfg()
        if report is None:
            report = BenchReport()
        return Bench(
            f"bench_{class_instance.name}",
            class_instance,
            run_cfg=run_cfg,
            report=report,
        )

    def add(self, bench_fn: Benchable) -> BenchRunner:
        """Add a benchmark function to be executed by this runner.

        Args:
            bench_fn (Benchable): A callable that implements the Benchable protocol

        Returns:
            BenchRunner: Self for method chaining
        """
        self.bench_fns.append(bench_fn)
        return self

    def add_run(self, bench_fn: Benchable) -> None:
        """Add a benchmark function to be executed by this runner.

        .. deprecated::
            Use :meth:`add` instead.

        Args:
            bench_fn (Benchable): A callable that implements the Benchable protocol
        """
        warnings.warn(
            "add_run() is deprecated, use add() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.bench_fns.append(bench_fn)

    def add_bench(self, class_instance: ParametrizedSweep) -> None:
        """Add a parametrized sweep class instance as a benchmark.

        Creates and adds a function that will create a Bench instance from the
        provided parametrized sweep class when executed.

        Args:
            class_instance (ParametrizedSweep): The parametrized sweep to benchmark
        """

        def cb(run_cfg: BenchRunCfg, report: BenchReport) -> BenchCfg:
            bench = BenchRunner.from_parametrized_sweep(
                class_instance, run_cfg=run_cfg, report=report
            )
            result = bench.plot_sweep(f"bench_{class_instance.name}")
            # Attach the report to the result for access later
            result.report = report
            return result

        self.bench_fns.append(cb)

    def _merge_reports(self, target: BenchReport, source: BenchReport | None) -> None:
        """Append all tabs from source report into the target report."""
        if source is None or target is source:
            return
        if target.bench_name is None:
            target.bench_name = source.bench_name
        target.extend_report(source)

    def _execute_bench_fn(
        self,
        bench_fn: Benchable,
        run_cfg: BenchRunCfg,
        report: BenchReport | None,
    ) -> tuple[BenchCfg, BenchReport | None]:
        """Execute a bench function handling legacy and new signatures."""
        # Check function signature to determine version
        sig = inspect.signature(bench_fn)
        if len(sig.parameters) == _BENCHABLE_V1_ARITY:
            # A BenchableV1 takes the run config and a report.
            report = report or BenchReport()
            # The signature check above is the discriminator for the Benchable union; no
            # type checker can narrow on it, so state the established arm explicitly.
            result = cast("BenchableV1", bench_fn)(run_cfg, report)
            if getattr(result, "report", None) is None:
                result.report = report
            return result, report

        # A BenchableV2 takes only the run config.
        result = cast("BenchableV2", bench_fn)(run_cfg)
        result_report = getattr(result, "report", None)

        if report is not None:
            if result_report is None:
                result.report = report
                result_report = report
            elif result_report is not report:
                self._merge_reports(report, result_report)
                result.report = report
                result_report = report

        return result, result_report

    @execution_scope()
    def run(
        self,
        # New unified parameters (subsampling_divisions and repeats are starting values)
        subsampling_divisions: int | _Unset = UNSET,
        repeats: int = 1,
        max_subsampling_divisions: int | None = None,
        max_repeats: int | None = None,
        # Legacy parameters for backward compatibility (deprecated)
        min_level: int | None = None,
        start_repeats: int | None = None,
        # Other parameters
        run_cfg: BenchRunCfg | None = None,
        publish: bool = False,
        debug: bool = False,
        show: bool | str | ShowMode = False,
        save: bool = False,
        grouped: bool = False,
        cache_samples: bool | None = None,
        over_time: bool | None = None,
        backend: str | None = None,
        report_directory: str | Path | None = None,
        publication: PublicationTarget | None = None,
        **kwargs: Any,
    ) -> list[Bench]:
        """Unified interface for running benchmarks.

        ``report_directory`` (or ``BENCHER_REPORT_DIR``) exports every requested
        sweep together as one complete, frozen execution report. ``publication``
        (or ``BENCHER_PUBLISH_STORE`` and its siblings) commits that report to an
        object store and leaves its URL on ``self.publication``; it is unrelated
        to ``publish``, which calls the in-process publisher during the run.

        This function provides a single entry point for benchmark runs:
        - Single runs: Use subsampling_divisions and repeats parameters only
        - Progressive runs: Set max_subsampling_divisions and/or max_repeats for automatic progression

        Args:
            # Primary parameters (starting values)
            subsampling_divisions (int): Starting benchmark subsampling_divisions. Defaults to 2.
            repeats (int): Starting number of repeats. Defaults to 1.
            max_subsampling_divisions (int, optional): Maximum subsampling_divisions for progression. If None, uses single subsampling_divisions.
            max_repeats (int, optional): Maximum repeats for progression. If None, uses single repeat count.

            # Legacy parameters (deprecated - use subsampling_divisions/max_subsampling_divisions instead)
            min_level (int, optional): DEPRECATED - use 'subsampling_divisions' parameter instead.
            start_repeats (int, optional): DEPRECATED - use 'repeats' parameter instead.

            run_cfg (BenchRunCfg, optional): benchmark run configuration. Defaults to None.
            publish (bool, optional): Publish the results to git, requires a publish url to be set up. Defaults to False.
            debug (bool, optional): Enable debug output during publishing. Defaults to False.
            show (bool | str | ShowMode, optional): How to display results.
                ``True``/``ShowMode.LIVE`` starts a Panel server (blocks);
                ``ShowMode.HTML`` saves HTML and opens it in the browser (returns);
                ``ShowMode.PUBLISHED`` opens the published URL (requires ``publish=True``);
                ``False``/``ShowMode.NONE`` displays nothing. Defaults to False.
            save (bool, optional): save the results to disk in index.html. Defaults to False.
            grouped (bool, optional): Produce a single html page with all the benchmarks included. Defaults to False.
            cache_samples (bool | None, optional): Use the sample cache to reuse previous results.
                None (default) auto-enables for progressive runs. Pass False to disable even
                for progressive runs.
            over_time (bool, optional): Enable time-series benchmarking. None preserves run_cfg value.
            backend (str, optional): Visualization backend ('panel' or 'rerun'). None preserves run_cfg value.
            report_directory (str | Path, optional): Export the complete report here.
            publication (PublicationTarget, optional): Commit the complete report to this store.
            **kwargs: Deprecated ``level`` and ``cache_results`` aliases.

        Returns:
            list[Bench]: The Bench of each benchmark that ran; ``bench.results`` holds
            its results
        """
        from bencher.utils import normalize_subsampling_divisions_kwargs

        subsampling_divisions, max_subsampling_divisions, subsampling_divisions_was_set = (
            normalize_subsampling_divisions_kwargs(
                subsampling_divisions=subsampling_divisions,
                max_subsampling_divisions=max_subsampling_divisions,
                kwargs=kwargs,
                stacklevel=2,
            )
        )

        cache_samples = _resolve_cache_samples(cache_samples, kwargs, stacklevel=1)

        # Handle deprecation warnings for legacy parameters
        if min_level is not None:
            warnings.warn(
                "min_level parameter is deprecated. Use 'subsampling_divisions' parameter instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            if not subsampling_divisions_was_set:
                subsampling_divisions = min_level

        if start_repeats is not None:
            warnings.warn(
                "start_repeats parameter is deprecated. Use 'repeats' parameter instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            if repeats == 1:  # Only override if repeats is still default
                repeats = start_repeats

        # deepcopy once to protect self.run_cfg / caller's object, then apply
        # settings directly — no second copy via setup_run_cfg needed.
        run_cfg = deepcopy(self.run_cfg if run_cfg is None else run_cfg)

        # Set up subsampling_divisions and repeat ranges
        min_subsampling_divisions = subsampling_divisions
        final_max_subsampling_divisions = (
            max_subsampling_divisions
            if max_subsampling_divisions is not None
            else subsampling_divisions
        )
        min_repeats = repeats
        final_max_repeats = max_repeats if max_repeats is not None else repeats

        # Auto-enable sample caching for progressive runs when not explicitly set
        if cache_samples is None:
            is_progressive = (
                final_max_subsampling_divisions > min_subsampling_divisions
                or final_max_repeats > min_repeats
            )
            if is_progressive:
                logger.info(
                    "Automatically enabling cache_samples for progressive run "
                    "(max_subsampling_divisions=%s, max_repeats=%s). Pass cache_samples=False to disable.",
                    final_max_subsampling_divisions,
                    final_max_repeats,
                )
                cache_samples = True
            else:
                cache_samples = False

        run_cfg.cache_samples = cache_samples
        run_cfg.only_hash_tag = cache_samples
        if over_time is not None:
            run_cfg.over_time = over_time
        if backend is not None:
            run_cfg.backend = backend

        report_directory = report_directory or os.environ.get("BENCHER_REPORT_DIR")
        publication = PublicationTarget.from_env() if publication is None else publication
        self.publication = None
        # Built before the first measurement: a prefix or serving root the
        # publisher refuses would otherwise cost the whole sweep to discover.
        report_publisher = None if publication is None else publication.publisher()
        complete_report = (
            BenchReport(self.name)
            if report_directory is not None or publication is not None
            else None
        )
        show_after_run = _show_after_run.get()
        _show_after_run.set(None)
        requested_show = show if show_after_run is None else show_after_run
        if (
            not show_disabled_by_env()
            and normalize_show(requested_show) == "published"
            and not publish
        ):
            # Checked before the sweep, so a light install that drops the show checks it too.
            raise ValueError("show='published' requires publish=True")
        if _light_install_skips_show(
            save=save,
            show=requested_show,
            export=complete_report is not None,
            # A Publisher's errors are logged and the run goes on (show_publish), so
            # only the other publishers stop the run.
            publish=publish
            and self.publisher is not None
            and not isinstance(self.publisher, Publisher),
        ):
            show = False
        if not PLOTTING_INSTALLED:
            # grouped only lays out the HTML report, which a light install does not build.
            grouped = False
        for r in range(min_repeats, final_max_repeats + 1):
            for lvl in range(min_subsampling_divisions, final_max_subsampling_divisions + 1):
                report_level = None
                if grouped:
                    report_level = BenchReport(f"{run_cfg.run_tag}_{self.name}")
                for bch_fn in self.bench_fns:
                    run_lvl = deepcopy(run_cfg)
                    run_lvl.subsampling_divisions = lvl
                    run_lvl.repeats = r
                    logger.info(
                        f"Running {bch_fn} at subsampling_divisions: {lvl} with repeats:{r}"
                    )
                    res, active_report = self._execute_bench_fn(bch_fn, run_lvl, report_level)
                    if grouped:
                        if report_level is not None and active_report is not report_level:
                            self._merge_reports(report_level, active_report)
                        if (
                            getattr(res, "report", None) is not report_level
                            and report_level is not None
                        ):
                            res.report = report_level
                    else:
                        report_to_publish = active_report or BenchReport()
                        if active_report is None:
                            res.report = report_to_publish
                        if run_cfg.run_tag:
                            tag_suffix = f"_{run_cfg.run_tag}"
                        else:
                            current_date = datetime.now().strftime("%Y-%m-%d")
                            tag_suffix = f"_{current_date}"
                        bench_fn_name = getattr(bch_fn, "__name__", bch_fn.__class__.__name__)
                        if hasattr(res, "bench_cfg") and hasattr(res.bench_cfg, "bench_name"):
                            original_name = res.bench_cfg.bench_name or bench_fn_name
                            new_name = f"{original_name}_{bench_fn_name}{tag_suffix}"
                            res.bench_cfg.bench_name = new_name
                            report_to_publish.bench_name = new_name
                        elif hasattr(res, "report") and getattr(res, "report", None) is not None:
                            original_name = res.report.bench_name or bench_fn_name
                            new_name = f"{original_name}_{bench_fn_name}{tag_suffix}"
                            res.report.bench_name = new_name
                            report_to_publish.bench_name = new_name
                        else:
                            new_name = f"{bench_fn_name}{tag_suffix}"
                            report_to_publish.bench_name = new_name
                        if complete_report is not None:
                            complete_report.extend_report(report_to_publish)
                        self.show_publish(report_to_publish, show, publish, save, debug)
                    self.results.append(res)
                if grouped:
                    assert report_level is not None  # noqa: S101 - type narrowing; set when grouped
                    if complete_report is not None:
                        complete_report.extend_report(report_level)
                    self.show_publish(report_level, show, publish, save, debug)
        if complete_report is not None:
            self._export(complete_report, report_directory, publication, report_publisher)
        return self.results

    def _export(
        self,
        report: BenchReport,
        directory: str | Path | None,
        publication: PublicationTarget | None,
        publisher: CompleteReportPublisher | None = None,
    ) -> None:
        """Freeze the run's complete report, and publish it if a target is configured.

        Without a report directory the freeze exists only to be published, so it
        is staging: removed once the report is committed, and kept when it is
        not. Rendering is cheap next to the measurements it describes, but the
        measurements are gone either way, so nothing kept goes unnamed.
        """
        if directory is not None:
            entry = report.save_report(directory)
            if publication is not None:
                self._publish(entry.parent, publication, publisher)
            return
        assert publication is not None  # noqa: S101 - type narrowing; caller checks one is set
        staging = Path(tempfile.mkdtemp(prefix="bencher-publication-"))
        published = False
        try:
            self._publish(report.save_report(staging).parent, publication, publisher)
            published = True
        finally:
            if published:
                shutil.rmtree(staging, ignore_errors=True)
            else:
                logger.error("keeping the report that was not published in %s", staging)

    def _publish(
        self,
        directory: Path,
        publication: PublicationTarget,
        publisher: CompleteReportPublisher | None = None,
    ) -> None:
        """Commit one frozen execution directory, recording its receipt."""
        self.publication = commit_frozen_report(directory, publication, publisher)
        logger.info("Benchmark report published at %s", self.publication.url)

    def show_publish(
        self,
        report: BenchReport,
        show: bool | str | ShowMode,
        publish: bool,
        save: bool,
        debug: bool,
    ) -> None:
        """Handle publishing, saving, and displaying of a benchmark report.

        Args:
            report (BenchReport): The benchmark report to process
            show (bool | str | ShowMode): How to display the report. See
                :func:`bencher.bench_cfg.normalize_show` for accepted values.
            publish (bool): Whether to publish the report
            save (bool): Whether to save the report to disk
            debug (bool): Whether to enable debug mode for publishing
        """
        show_mode = ShowMode.NONE if show_disabled_by_env() else normalize_show(show)

        if show_mode == "published" and not publish:
            raise ValueError("show='published' requires publish=True")

        if save:
            report.save(
                directory="reports", filename=f"{report.bench_name}.html", in_html_folder=False
            )

        published_url: str | None = None
        if publish and self.publisher is not None:
            if isinstance(self.publisher, GithubPagesCfg):
                p = self.publisher
                published_url = report.publish_gh_pages(
                    p.github_user, p.repo_name, p.folder_name, p.branch_name
                )
            elif isinstance(self.publisher, Publisher):
                try:
                    published_url = self.publisher.publish(report)
                    if published_url:
                        logger.info("Benchmark report published at %s", published_url)
                except Exception:
                    logger.exception("Publisher.publish() failed — continuing benchmark")
            else:
                published_url = report.publish(remote_callback=self.publisher, debug=debug)

        if show_mode is ShowMode.LIVE:
            self.servers.append(report.show(self.run_cfg))
        elif show_mode is ShowMode.HTML:
            path = report.save(portable=True)  # file:// needs inline .rrd data
            try:
                webbrowser.open(path.resolve().as_uri())
            except Exception:
                logger.exception("Failed to open browser for %s", path)
        elif show_mode is ShowMode.PUBLISHED:
            if published_url:
                try:
                    webbrowser.open(published_url)
                except Exception:
                    logger.exception("Failed to open %s", published_url)
            else:
                logger.warning(
                    "show='published' but no publish URL is available "
                    "(publish=False or the publisher returned None) — nothing to open"
                )

    def show(
        self,
        report: BenchReport | None = None,
        show: bool | str | ShowMode = True,
        publish: bool = False,
        save: bool = False,
        debug: bool = False,
    ) -> None:
        """Display or publish a specific benchmark report.

        This is a convenience method to show, publish, or save a specific report.
        If no report is provided, it will use the most recent result.

        Args:
            report (BenchReport, optional): The report to process. Defaults to None (most recent).
            show (bool | str | ShowMode, optional): How to display. See :meth:`run` for
                accepted values. Defaults to True.
            publish (bool, optional): Whether to publish the report. Defaults to False.
            save (bool, optional): Whether to save to disk. Defaults to False.
            debug (bool, optional): Enable debug mode for publishing. Defaults to False.

        Raises:
            RuntimeError: If no report is specified and no results are available
        """
        if report is None:
            if len(self.results) > 0:
                report = self.results[-1].report
            else:
                raise RuntimeError("no reports to show")
        self.show_publish(report=report, show=show, publish=publish, save=save, debug=debug)

    def shutdown(self) -> None:
        """Stop all running panel servers launched by this benchmark runner.

        This method ensures that any web servers started to display benchmark results
        are properly shut down.
        """
        while self.servers:
            self.servers.pop().stop()

    def __del__(self) -> None:
        """Destructor that ensures proper cleanup of resources.

        Automatically calls shutdown() to stop any running servers when the
        BenchRunner instance is garbage collected.
        """
        self.shutdown()
