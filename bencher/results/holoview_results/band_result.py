from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

from bencher.optional_deps import hv
from bencher.plotting.plot_filter import VarRange
from bencher.results.bench_result_base import ReduceType
from bencher.results.holoview_results.holoview_result import HoloviewResult
from bencher.variables.results import SCALAR_RESULT_TYPES

if TYPE_CHECKING:
    import panel as pn
    import xarray as xr
    from param import Parameter


class BandResult(HoloviewResult):
    """Percentile band plot showing distribution spread over a continuous axis.

    Displays nested shaded bands (e.g. 10th-90th and 25th-75th percentiles)
    with a median line and individual scatter points, giving a richer view of
    the distribution than mean +/- std.  Particularly useful with
    ``agg_over_dims`` to show how a high-dimensional sweep's distribution
    evolves over time.
    """

    def to_plot(
        self, result_var: Parameter | None = None, override: bool = True, **kwargs: Any
    ) -> pn.panel | None:
        return self.to_band(result_var=result_var, override=override, **kwargs)

    def to_band(
        self,
        result_var: Parameter | None = None,
        override: bool = True,
        **kwargs: Any,
    ) -> pn.panel | None:
        # Extract agg_over_dims so filter() doesn't pre-aggregate the dataset.
        # BandResult computes its own percentiles from the raw data.
        band_agg_dims = kwargs.pop("agg_over_dims", None)
        kwargs.pop("agg_fn", None)
        return self.filter(
            self.to_band_ds,
            float_range=VarRange.unbounded(),
            cat_range=VarRange.unbounded(),
            repeats_range=VarRange.at_least(1),
            input_range=VarRange.unbounded(),
            reduce=ReduceType.NONE,
            target_dimension=None,
            result_var=result_var,
            result_types=SCALAR_RESULT_TYPES,
            override=override,
            agg_over_dims=None,
            band_agg_dims=band_agg_dims,
            **kwargs,
        )

    def to_band_ds(
        self, dataset: xr.Dataset, result_var: Parameter, **kwargs: Any
    ) -> hv.Overlay | None:
        """Create a percentile band plot from the provided dataset.

        Flattens all dimensions except the continuous axis (typically over_time)
        into a sample pool and computes percentiles across those samples.
        """
        var = result_var.name

        # Suppress the over_time band when the regression overlay for this
        # variable is already being rendered — both show the same history.
        # regression_overlay_vars() is the shared predicate, so a band is never
        # hidden under an overlay that will not actually be drawn.
        if var in self.regression_overlay_vars():
            return None

        # band_agg_dims is passed through from to_band to avoid filter pre-aggregation
        agg_over_dims = kwargs.pop("band_agg_dims", None)

        # Preserve explicit title if provided; otherwise defer to _band_* methods
        # which build a title reflecting only the x-axis (not aggregated dims).
        explicit_title = kwargs.pop("title", None)

        units = getattr(result_var, "units", "") or ""

        use_holomap = self._use_holomap_for_time(dataset)

        if use_holomap:
            return self._band_over_time(dataset, var, explicit_title, units=units, **kwargs)

        # Without over_time: find a continuous x-axis from remaining dims
        return self._band_static(dataset, var, explicit_title, agg_over_dims, units=units, **kwargs)

    def _band_over_time(
        self,
        dataset: xr.Dataset,
        var: str,
        title: str | None,
        units: str = "",
        **kwargs: Any,
    ) -> hv.Overlay | None:
        """Build percentile bands with time on x-axis."""
        da = dataset[var]

        # Collapse every dim except over_time into the sample pool.
        # The band plot has over_time as its sole x-axis, so all other
        # dimensions (input vars, repeat) become samples whose distribution
        # is shown via percentile bands + scatter.
        # str(): xarray types dim names as `Hashable`, and these are joined into a title.
        sample_dims = [str(d) for d in da.dims if d != "over_time"]

        if title is None:
            agg_names = [d for d in sample_dims if d != "repeat"]
            agg_str = ", ".join(agg_names) if agg_names else "repeat"
            title = f"{var} vs over_time (aggregated over {agg_str})"
        if not sample_dims:
            return None

        # Reshape to (n_time, n_samples) using numpy directly.
        # Avoids xarray .stack() which fails on Arrow-backed string coords.
        time_axis = list(da.dims).index("over_time")
        raw = np.asarray(da.values, dtype=float)
        values = np.moveaxis(raw, time_axis, 0).reshape(da.sizes["over_time"], -1)

        time_coords = da.coords["over_time"].values
        p10 = np.nanpercentile(values, 10, axis=1)
        p25 = np.nanpercentile(values, 25, axis=1)
        p50 = np.nanpercentile(values, 50, axis=1)
        p75 = np.nanpercentile(values, 75, axis=1)
        p90 = np.nanpercentile(values, 90, axis=1)

        scatter_x, scatter_y = self._build_scatter_data(time_coords, values, **kwargs)

        return self._build_band_overlay(
            time_coords,
            p10,
            p25,
            p50,
            p75,
            p90,
            scatter_x,
            scatter_y,
            var,
            title,
            x_dim="over_time",
            units=units,
            **kwargs,
        )

    def _band_static(
        self,
        dataset: xr.Dataset,
        var: str,
        title: str | None,
        agg_over_dims: list[str] | None,
        units: str = "",
        **kwargs: Any,
    ) -> hv.Overlay | None:
        """Build percentile bands over a non-time continuous axis."""
        da = dataset[var]
        all_dims = list(da.dims)

        # The x-axis is the first dimension that is neither being aggregated
        # nor the repeat dim (which always represents independent trials).
        agg_set = set(agg_over_dims) if agg_over_dims else set()
        candidate_x = [d for d in all_dims if d not in agg_set and d != "repeat"]

        if not candidate_x:
            return None

        x_dim = candidate_x[0]
        # str(): xarray types dim names as `Hashable`. Unlike the title-only coercion in
        # `_band_over_time`, these also feed `da.transpose(...)` below, so this is a
        # coercion on a *lookup* key, not just a display string. It is identity on every
        # dim bencher builds (all str); a non-str Hashable dim would turn a working transpose
        # into an error rather than silently mis-rendering, which is the failure mode to
        # prefer if that ever becomes reachable.
        sample_dims = [str(d) for d in all_dims if d != x_dim]
        if title is None:
            agg_names = [d for d in sample_dims if d != "repeat"]
            agg_str = ", ".join(agg_names) if agg_names else "repeat"
            title = f"{var} vs {x_dim} (aggregated over {agg_str})"
        if not sample_dims:
            return None

        # Reshape to (n_x, n_samples) with numpy: xarray before 2025.8 cannot stack a
        # pandas 3 (Arrow-backed) string coordinate over a dimension of length 1.
        values = np.asarray(da.transpose(x_dim, *sample_dims).values).reshape(da.sizes[x_dim], -1)

        x_coords = da.coords[x_dim].values
        p10 = np.nanpercentile(values, 10, axis=1)
        p25 = np.nanpercentile(values, 25, axis=1)
        p50 = np.nanpercentile(values, 50, axis=1)
        p75 = np.nanpercentile(values, 75, axis=1)
        p90 = np.nanpercentile(values, 90, axis=1)

        scatter_x, scatter_y = self._build_scatter_data(x_coords, values, **kwargs)

        return self._build_band_overlay(
            x_coords,
            p10,
            p25,
            p50,
            p75,
            p90,
            scatter_x,
            scatter_y,
            var,
            title,
            x_dim=x_dim,
            units=units,
            **kwargs,
        )

    @staticmethod
    def _build_scatter_data(
        x_coords: np.ndarray,
        values: np.ndarray,
        **kwargs: Any,
    ) -> tuple[np.ndarray | None, np.ndarray | None]:
        """Build scatter arrays from the 2-D values grid, with optional downsampling.

        Args:
            x_coords: 1-D array of x-axis coordinates.
            values: 2-D array of shape (n_x, n_samples).
            **kwargs: Optional ``max_scatter_points`` (int, default 50_000) to cap
                the number of scatter points, and ``enable_scatter`` (bool, default
                True) to disable the scatter layer entirely.

        Returns:
            (scatter_x, scatter_y) arrays, or (None, None) when scatter is disabled.
        """
        max_scatter_points: int = kwargs.pop("max_scatter_points", 50_000)
        enable_scatter: bool = kwargs.pop("enable_scatter", True)

        n_x, n_samples = values.shape
        total_points = n_x * n_samples

        if not enable_scatter or total_points == 0:
            return None, None

        full_x = np.repeat(x_coords, n_samples)
        full_y = values.ravel()

        if total_points <= max_scatter_points:
            return full_x, full_y

        # Uniform downsampling to keep plots responsive on large sweeps
        idx = np.linspace(0, total_points - 1, max_scatter_points, dtype=int)
        return full_x[idx], full_y[idx]

    @staticmethod
    def _build_band_overlay(
        x_coords: np.ndarray,
        p10: np.ndarray,
        p25: np.ndarray,
        p50: np.ndarray,
        p75: np.ndarray,
        p90: np.ndarray,
        scatter_x: np.ndarray | None,
        scatter_y: np.ndarray | None,
        var: str,
        title: str,
        x_dim: str = "x",
        units: str = "",
        **_kwargs: Any,
    ) -> hv.Overlay:
        """Construct the overlay of Area bands + median Curve + scatter points.

        Args:
            x_coords: 1-D array of x-axis coordinates.
            p10: 10th percentile at each x coordinate.
            p25: 25th percentile at each x coordinate.
            p50: Median at each x coordinate.
            p75: 75th percentile at each x coordinate.
            p90: 90th percentile at each x coordinate.
            scatter_x: X values of the individual samples, or None to skip the scatter.
            scatter_y: Y values of the individual samples, or None to skip the scatter.
            var: Name of the result variable, used for the value dimensions.
            title: Plot title.
            x_dim: Name of the x-axis dimension, used as the kdim label so that
                axis labels reflect the original coordinate (e.g. ``over_time``).
            units: Units of the result variable, appended to the y-axis label.
        """
        # Outer band: 10th-90th percentile
        band_outer = hv.Area(
            (x_coords, p10, p90),
            kdims=[x_dim],
            vdims=[f"{var}_p10", f"{var}_p90"],
            label="10th\u201390th pctl",
        ).opts(alpha=0.2, color="steelblue", line_alpha=0)

        # Inner band: 25th-75th percentile
        band_inner = hv.Area(
            (x_coords, p25, p75),
            kdims=[x_dim],
            vdims=[f"{var}_p25", f"{var}_p75"],
            label="25th\u201375th pctl",
        ).opts(alpha=0.4, color="steelblue", line_alpha=0)

        # Median line
        median_line = hv.Curve(
            (x_coords, p50),
            kdims=[x_dim],
            vdims=[var],
            label="median",
        ).opts(color="steelblue", line_width=2)

        overlay = band_outer * band_inner * median_line

        # Scatter overlay: individual data points (skip when disabled)
        if scatter_x is not None and scatter_y is not None:
            mask = ~np.isnan(scatter_y)
            scatter = hv.Scatter(
                (scatter_x[mask], scatter_y[mask]),
                kdims=[x_dim],
                vdims=[var],
                label="samples",
            ).opts(color="grey", alpha=0.3, size=3)
            overlay = overlay * scatter

        ylabel = f"{var} [{units}]" if units else var
        return overlay.opts(title=title, xrotation=30, ylabel=ylabel, legend_position="right")
