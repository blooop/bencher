"""Convenience entry point for running benchmarks."""

from __future__ import annotations

import atexit
import logging
import signal
import sys
import time
from contextlib import AbstractContextManager, suppress
from typing import TYPE_CHECKING, Any

from bencher.bench_cfg import BenchRunCfg, ShowMode, normalize_show
from bencher.launch_env import show_disabled_by_env
from bencher.optional_deps import PLOTTING_INSTALLED
from bencher.results.render_failure import HeldRenderFailures
from bencher.utils import UNSET
from bencher.variables.parametrised_sweep import ParametrizedSweep

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

    from bencher.bench_report import GithubPagesCfg, Publisher
    from bencher.bencher import Bench
    from bencher.publication_target import PublicationTarget
    from bencher.utils import _Unset

# Keep references to BenchRunners with active servers so that __del__ doesn't
# kill the panel servers while the process is still running.
# NOTE: only mutated from the main thread (signal handlers also run there in
# CPython), so no additional synchronisation is needed.
_active_runners: list = []
_sigterm_installed: bool = False


def _shutdown_all_servers() -> None:
    """Stop all active panel servers during interpreter exit."""
    while _active_runners:
        try:
            _active_runners.pop().shutdown()
        except Exception:  # noqa: BLE001 - exit cleanup must stop every server
            print(  # noqa: T201 - runs at exit, when logging may already be shut down
                "bencher: error shutting down panel server, continuing cleanup",
                file=sys.stderr,
            )


atexit.register(_shutdown_all_servers)

_prev_sigterm_handler = None


def _sigterm_handler(signum: int, frame: FrameType | None) -> None:
    """Handle SIGTERM so servers are stopped even when the process is killed."""
    _shutdown_all_servers()
    if _prev_sigterm_handler not in (signal.SIG_DFL, signal.SIG_IGN, None):
        _prev_sigterm_handler(signum, frame)  # type: ignore[misc]  # ty: ignore[not-callable]
    else:
        sys.exit(128 + signum)


def _install_sigterm_handler() -> None:
    """Install SIGTERM handler lazily, only when servers are actually running."""
    global _sigterm_installed, _prev_sigterm_handler  # noqa: PLW0603 - process-wide signal state
    if not _sigterm_installed:
        _sigterm_installed = True
        _prev_sigterm_handler = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _sigterm_handler)


def run(
    target: Callable | type | ParametrizedSweep,
    *,
    subsampling_divisions: int | _Unset = UNSET,
    repeats: int = 1,
    max_subsampling_divisions: int | None = None,
    max_repeats: int | None = None,
    run_cfg: BenchRunCfg | None = None,
    show: bool | str | ShowMode = True,
    save: bool = False,
    publish: bool = False,
    publisher: Publisher | GithubPagesCfg | Callable | None = None,
    grouped: bool = False,
    cache_samples: bool | None = None,
    over_time: bool | None = None,
    backend: str | None = None,
    optimise: int | bool = 0,
    sampling_context: AbstractContextManager[Any] | None = None,
    report_directory: str | None = None,
    publication: PublicationTarget | None = None,
    **kwargs: Any,
) -> list[Bench]:
    """Run a benchmark target with sensible defaults.

    ``report_directory`` opts into complete execution export below that root;
    ``BENCHER_REPORT_DIR`` is its environment equivalent. Ordinary ``save=True``
    retains its existing layout. ``publication`` commits that frozen report to an
    object store, freezing to a temporary directory when no ``report_directory``
    asked to keep one; ``BENCHER_PUBLISH_STORE`` and its siblings are its
    environment equivalent. It is unrelated to ``publish``/``publisher``, which
    are the in-process seam.

    Handles three cases:

    1. Callable (e.g. ``bn.run(example_fn)``) — wraps in BenchRunner.
    2. ParametrizedSweep subclass (e.g. ``bn.run(SimpleFloat)``) — instantiates, calls
       ``to_bench()`` + ``plot_sweep()``.
    3. ParametrizedSweep instance (e.g. ``bn.run(SimpleFloat())``) — same as above
       without instantiation.

    Args:
        target: A benchmark function, ParametrizedSweep class, or ParametrizedSweep instance.
        subsampling_divisions: Benchmark sampling resolution subsampling_divisions. Defaults to 2.
        repeats: Number of repeats. Defaults to 1.
        max_subsampling_divisions: Maximum subsampling_divisions for progressive runs. Defaults to None (single subsampling_divisions).
        max_repeats: Maximum repeats for progressive runs. Defaults to None (single repeat count).
        run_cfg: Optional explicit BenchRunCfg. Defaults to None.
        show: Where to view the report. Accepts ``True``/``ShowMode.LIVE`` (default — start
            a Panel server and block on ``input()`` until the user presses Enter),
            ``ShowMode.HTML`` (save an embedded HTML file and open it in the browser, then
            return), ``ShowMode.PUBLISHED`` (open the URL returned by publish — requires
            ``publish=True``), or ``False``/``ShowMode.NONE`` (display nothing).
        save: Save results to disk. Defaults to False.
        publish: Publish results. Defaults to False.
        publisher: An object conforming to the :class:`Publisher` protocol (i.e. has a
            ``publish(report)`` method).  Passed to :class:`BenchRunner` and called
            after each progressive iteration when *publish* is ``True``.
        grouped: Produce a single HTML page with all benchmarks. Defaults to False.
        cache_samples: Use sample cache for previous results. None (default) auto-enables
            for progressive runs. Pass False to disable even for progressive runs.
        over_time: Enable time-series benchmarking. None preserves run_cfg value.
        backend: Visualization backend ('panel' or 'rerun'). None preserves run_cfg value.
        optimise: When > 0, appends optuna analysis plots (parameter importance,
            with/without repeats comparison, best parameters) from the sweep results
            to the report. Defaults to 0 (no optimisation analysis).
        sampling_context: An optional context manager that wraps only the sampling
            phase (``br.run(...)``).  Its ``__exit__`` is guaranteed to run *before*
            the Panel/Bokeh server starts, so resources held by the context (DB
            pools, GPU handles, simulators, etc.) are released while nothing blocks.
            ``save`` and ``publish`` still execute inside the context (they happen
            during ``br.run(show=False, ...)``).  Defaults to ``None`` (no wrapper,
            fully backward-compatible).

            **Anti-pattern** — wrapping the whole call keeps resources held during
            the interactive viewing session::

                with gpu_context():          # held for the entire viewing session!
                    bn.run(target, show=True)

            **Recommended** — use ``sampling_context`` so the context exits before
            the server starts::

                bn.run(target, show=True, sampling_context=gpu_context())

        report_directory: Export the complete execution report below this root.
        publication: Commit the frozen report to this object store (see above).
        **kwargs: Deprecated ``level`` and ``cache_results`` aliases.

    Returns:
        list[Bench]: The Bench of each benchmark that ran; ``bench.results`` holds its
        results.
    """
    from bencher.bench_runner import (
        BenchRunner,
        _resolve_cache_samples,
        _show_after_run,
    )
    from bencher.utils import normalize_subsampling_divisions_kwargs

    subsampling_divisions, max_subsampling_divisions, _ = normalize_subsampling_divisions_kwargs(
        subsampling_divisions=subsampling_divisions,
        max_subsampling_divisions=max_subsampling_divisions,
        kwargs=kwargs,
        stacklevel=2,
    )

    if show_disabled_by_env():
        show = False
    show_mode = normalize_show(show)
    if show_mode is ShowMode.PUBLISHED and not publish:
        raise ValueError("show='published' requires publish=True")

    cache_samples = _resolve_cache_samples(cache_samples, kwargs, stacklevel=1)

    # Case 2: ParametrizedSweep class (not instance) — instantiate it
    if isinstance(target, type) and issubclass(target, ParametrizedSweep):
        target = target()

    # Case 3: ParametrizedSweep instance — wrap in a bench function
    bench_to_close = None
    if isinstance(target, ParametrizedSweep):
        instance = target
        bench = instance.to_bench()

        def _sweep_fn(run_cfg: BenchRunCfg | None = None) -> Bench:
            bench.run_cfg = run_cfg
            bench.report.clear()
            bench.plot_sweep()
            return bench

        _sweep_fn.__name__ = f"bench_{instance.name}"
        target = _sweep_fn
        bench_to_close = bench

    # Wrap target to add optimisation analysis from sweep results
    if optimise > 0:
        from bencher import optional_deps

        # The optimise step adds its plots to the report, so it needs panel too.
        if not (optional_deps.OPTUNA_INSTALLED and optional_deps.PLOTTING_INSTALLED):
            # Raise here, before any sample: after the sweep the samples would be lost.
            if bench_to_close is not None:
                bench_to_close.close()
            raise optional_deps.FullInstallRequiredError(
                f"bencher: optimise={optimise} needs optuna and the report packages, and "
                f"they need `{optional_deps.FULL_INSTALL_COMMAND}`. Nothing was sampled. "
                "To run on this light install, use optimise=0.",
                name="optuna" if not optional_deps.OPTUNA_INSTALLED else "panel",
            )
        _original_target = target

        def _with_optimise(run_cfg: BenchRunCfg | None = None) -> Bench:
            from bencher.optional_deps import pn

            bench = _original_target(run_cfg)
            result = bench.optimize(n_trials=optimise, plot=False)
            if result is None:
                bench.report.append(
                    pn.pane.Markdown(
                        "**Optimisation skipped**: no result variables have an optimization "
                        "direction. Set `direction=OptDir.minimize` or `OptDir.maximize` "
                        "on your `ResultFloat`."
                    )
                )
            elif bench.results:
                # Held, so that under `-W error` a failed result does not stop the later ones.
                failures = HeldRenderFailures()
                with failures.active():
                    for res in bench.results:
                        try:
                            bench.report.append_to_result(res, res.to_optuna_plots())
                        except Exception as exc:  # noqa: BLE001 - a failed plot shows as a pane, not a crash
                            bench.report.append(failures.report("Optuna plot generation", exc))
                failures.release()
            return bench

        _with_optimise.__name__ = getattr(_original_target, "__name__", "optimised")
        target = _with_optimise

    # Case 1: Callable — wrap in BenchRunner
    br = BenchRunner(target, publisher=publisher)
    _run_kwargs = {
        "subsampling_divisions": subsampling_divisions,
        "repeats": repeats,
        "max_subsampling_divisions": max_subsampling_divisions,
        "max_repeats": max_repeats,
        "run_cfg": run_cfg,
        "save": save,
        "publish": publish,
        "grouped": grouped,
        "cache_samples": cache_samples,
        "over_time": over_time,
        "backend": backend,
        "report_directory": report_directory,
        "publication": publication,
    }

    try:
        if sampling_context is None:
            # Default path — behavior is identical to the original implementation.
            results = br.run(show=show, **_run_kwargs)
        else:
            # Wrap only the sampling phase so __exit__ runs before the server starts.
            # save/publish happen inside br.run(show=False, ...) and therefore execute
            # while the context is still active.
            show_token = _show_after_run.set(show)
            try:
                with sampling_context:
                    results = br.run(show=False, **_run_kwargs)
            finally:
                _show_after_run.reset(show_token)
            # Context has exited — resources are released. Now display the report.
            # A light install has no report to show: br.run logged that and went on.
            if show_mode is not ShowMode.NONE and PLOTTING_INSTALLED:
                br.show(show=show, publish=publish)
    finally:
        if bench_to_close is not None:
            try:
                bench_to_close.close()
            except Exception:
                logger.exception("Error closing bench")

    if show_mode is ShowMode.LIVE and br.servers:
        # Always register so atexit/SIGTERM can clean up as a safety net.
        _active_runners.append(br)
        _install_sigterm_handler()
        if sys.stdin.isatty():
            # Best-effort delay so Bokeh/Tornado startup logs finish before the
            # prompt is printed (not a guarantee on very slow machines).
            time.sleep(1)
            sys.stdout.flush()
            sys.stderr.flush()
            # Interactive terminal: block until the user is done viewing results.
            with suppress(EOFError, KeyboardInterrupt):
                input("Press Enter to stop the server(s) and exit...")
            br.shutdown()
            # Remove so atexit/SIGTERM doesn't double-stop.
            with suppress(ValueError):
                _active_runners.remove(br)
    return results
