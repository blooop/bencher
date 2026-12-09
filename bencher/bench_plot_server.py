"""A server for display plots of benchmark results."""

from __future__ import annotations

import errno
import logging
import os
import random
import socket
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from diskcache import Cache

from bencher.bench_cfg import BenchCfg, BenchPlotSrvCfg, ShowMode, normalize_show
from bencher.optional_deps import full_install_required, pn

if TYPE_CHECKING:
    from threading import Thread

    from tornado.web import StaticFileHandler

logger = logging.getLogger(__name__)

logging.basicConfig(level=logging.INFO)

# IANA dynamic/private port range used by _find_free_port()
_PORT_RANGE_MIN = 49152
_PORT_RANGE_MAX = 65535
_PORT_PROBE_ATTEMPTS = 100


@cache
def _cors_static_handler() -> type[StaticFileHandler]:
    """The CORS static file handler, built on first use.

    Built here rather than at module scope because tornado comes with panel, and a
    light install has neither.
    """
    with full_install_required():
        from tornado.web import StaticFileHandler

    class _CorsStaticHandler(StaticFileHandler):
        """A Tornado static file handler that adds CORS headers.

        Required for rerun integration: the rerun web viewer fetches .rrd files
        from the Panel server.  Without Access-Control-Allow-Origin and OPTIONS
        preflight handling the browser silently blocks the cross-origin fetch
        and the viewer shows 0 B.

        Note: ``Allow-Origin: *`` is appropriate here because this server is
        intended for local development only, not public-facing deployments.
        """

        # Abstract in RequestHandler.
        def data_received(self, chunk: bytes) -> None:  # pragma: no cover
            pass

        def set_default_headers(self) -> None:
            self.set_header("Access-Control-Allow-Origin", "*")
            self.set_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.set_header("Access-Control-Allow-Headers", "*")

        # tornado 6.6 types RequestHandler.options as an assignable Callable attribute
        # (default _unimplemented_method), so ty reads a method override as narrowing
        # what may be written to it. Tornado dispatches to it as a method either way.
        def options(self, *_args: str, **_kwargs: str) -> None:  # ty: ignore[incompatible-mutable-override]
            self.set_status(204)
            self.finish()

    return _CorsStaticHandler


class BenchPlotServer:
    """A server for display plots of benchmark results."""

    def __init__(self) -> None:
        """Create a new BenchPlotServer object."""

    def plot_server(
        self,
        bench_name: str,
        plot_cfg: BenchPlotSrvCfg | None = None,
        plots_instance: pn.viewable.Viewable | None = None,
    ) -> Thread:
        """Load previously calculated benchmark data from the database and start a plot server to display it.

        Args:
            bench_name (str): The name of the benchmark and output folder for the figures
            plot_cfg (BenchPlotSrvCfg, optional): Options for the plot server. Defaults to None.
            plots_instance (pn.viewable.Viewable, optional): Panel to serve. Defaults to None,
                which loads them from the cache by ``bench_name``.

        Raises:
            FileNotFoundError: No data found was found in the database to plot
        """
        if plot_cfg is None:
            plot_cfg = BenchPlotSrvCfg()

        if plots_instance is None:
            plots_instance = self.load_data_from_cache(bench_name)
        if plot_cfg.port is not None and plot_cfg.allow_ws_origin:
            os.environ["BOKEH_ALLOW_WS_ORIGIN"] = f"localhost:{plot_cfg.port}"

        auto_open = normalize_show(plot_cfg.show) is ShowMode.LIVE
        return self.serve(bench_name, plots_instance, port=plot_cfg.port, show=auto_open)

    def load_data_from_cache(self, bench_name: str) -> tuple[BenchCfg, list[pn.panel]] | None:
        """Load previously calculated benchmark data from the database and start a plot server to display it.

        Args:
            bench_name (str): The name of the benchmark and output folder for the figures

        Returns:
            tuple[BenchCfg, list[pn.panel]] | None: benchmark result data and any additional panels

        Raises:
            FileNotFoundError: No data found was found in the database to plot
        """
        with Cache("cachedir/benchmark_inputs") as cache:
            if bench_name in cache:
                logger.info(f"loading benchmarks: {bench_name}")
                # use the benchmark name to look up the hash of the results
                bench_cfg_hashes = cache[bench_name]
                plots_instance = None
                for bench_cfg_hash in bench_cfg_hashes:
                    # load the results based on the hash retrieved from the benchmark name
                    if bench_cfg_hash in cache:
                        logger.info(f"loading cached results from key: {bench_cfg_hash}")
                        bench_res = cache[bench_cfg_hash]
                        logger.info(f"loaded: {bench_res.bench_cfg.title}")

                        plots_instance = bench_res.to_auto_plots()
                    else:
                        raise FileNotFoundError(
                            "The benchmarks have been run and saved, but the specific results you are trying to load do not exist.  This should not happen and could be because the cache was cleared."
                        )
                return plots_instance
        raise FileNotFoundError(
            "This benchmark name does not exist in the results cache. Was not able to load the results to plot!  Make sure to run the bencher to generate and save results to the cache"
        )

    @staticmethod
    def _find_free_port() -> int:
        """Find a free port by testing random ports in the dynamic/private range.

        Using ``port=0`` with Tornado/Bokeh can fail on some Linux kernels
        (notably 6.x) because the kernel deterministically assigns the same
        ephemeral port, causing ``EADDRINUSE`` when a previous server is
        still running.  Picking a random port from the IANA dynamic range
        avoids this.

        Note: there is an inherent TOCTOU race between probing the port here
        and the actual ``bind()`` inside Panel/Bokeh.  In practice the window
        is very small and the random selection makes collisions unlikely, but
        callers should be prepared for a rare ``OSError`` on server start.
        """
        for _ in range(_PORT_PROBE_ATTEMPTS):
            port = random.randint(_PORT_RANGE_MIN, _PORT_RANGE_MAX)  # noqa: S311 - port choice, not crypto
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("0.0.0.0", port))  # noqa: S104 - probes the interface serve() binds
                    return port
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    continue
                raise
        raise RuntimeError(f"Could not find a free port after {_PORT_PROBE_ATTEMPTS} attempts")

    def serve(
        self,
        bench_name: str,
        plots_instance: pn.viewable.Viewable,
        port: int | None = None,
        show: bool = True,
    ) -> Thread:
        """Launch a panel server to view results.

        Args:
            bench_name (str): title of the served page
            plots_instance (pn.viewable.Viewable): panel object to display
            port (int): use a fixed port to launch the server
            show (bool): open the page in a browser
        """
        # suppress verbose tornado and bokeh output
        for noisy_logger in ["tornado", "bokeh"]:
            logging.getLogger(noisy_logger).setLevel(logging.WARNING)

        extra = self._rrd_extra_patterns()

        if port is None:
            port = self._find_free_port()

        serve_kwargs = {
            "title": bench_name,
            "threaded": True,
            "show": show,
            "address": "0.0.0.0",  # noqa: S104 - local dev server, reachable from containers
            "websocket_origin": ["*"],
            "extra_patterns": extra,
            "port": port,
        }

        # pn.serve returns a StoppableThread when threaded=True and a bokeh Server
        # otherwise; `threading.Thread` named only the first (plan 23 P12).
        return pn.serve(plots_instance, **serve_kwargs)  # ty: ignore[invalid-explicit-return]

    @staticmethod
    def _rrd_extra_patterns() -> list:
        """Return Tornado route patterns for serving .rrd files with CORS headers.

        Mounts ``cachedir/rrd/`` at ``/rrd_static/`` so that the local rerun
        viewer can fetch ``.rrd`` files from the Panel server.  See the module
        docstring in ``utils_rerun.py`` for the full architecture explanation.
        """
        rrd_dir = Path("cachedir/rrd").resolve()
        if rrd_dir.is_dir():
            return [
                (
                    r"/rrd_static/(.*)",
                    _cors_static_handler(),
                    {"path": str(rrd_dir)},
                )
            ]
        return []
