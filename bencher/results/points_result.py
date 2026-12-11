"""Build a points-sweep :class:`BenchResult` from a table of samples measured elsewhere."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import param

from bencher.variables.results import ResultBool, ResultFloat

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd

    from bencher.results.bench_result import BenchResult


_RESERVED_NAMES = ("point", "repeat", "over_time")


def _result_var(rv: str | param.Parameter) -> param.Parameter:
    if isinstance(rv, str):
        out = ResultFloat()
        out.name = rv
        return out
    if not isinstance(rv, param.Parameter):
        raise TypeError(f"A result var must be a column name or a result variable, got {rv!r}")
    if not rv.name:
        raise ValueError(
            "A result variable made outside a class has no name: set rv.name to its column"
        )
    if not isinstance(rv, ResultFloat):
        raise TypeError(
            f"Result var '{rv.name}' is a {type(rv).__name__}; a table column holds one "
            "number per sample, so use ResultFloat or ResultBool"
        )
    return rv


def _check_columns(
    df: pd.DataFrame, input_names: list[str], rvs: list[param.Parameter]
) -> None:
    import pandas as pd

    result_names = [rv.name for rv in rvs]

    for col in [*input_names, *result_names]:
        if col in _RESERVED_NAMES:
            raise ValueError(f"Column '{col}' has the name of a bencher dim; rename it")
        if col not in df.columns:
            raise ValueError(f"The table has no column '{col}'")
    for col in set(input_names) & set(result_names):
        raise ValueError(f"Column '{col}' is both an input and a result")
    if len(df) == 0:
        raise ValueError("The table has no rows")
    for col in input_names:
        if df[col].isna().any():
            raise ValueError(f"Input column '{col}' has an empty (NaN) value")
    for rv in rvs:
        col = rv.name
        is_bool = pd.api.types.is_bool_dtype(df[col])
        if is_bool and isinstance(rv, ResultBool):
            continue
        if not pd.api.types.is_numeric_dtype(df[col]) or is_bool:
            raise ValueError(f"Result column '{col}' is not numeric ({df[col].dtype})")


def _points_result(
    samples: pd.DataFrame,
    input_names: Sequence[str],
    result_vars: Sequence[str | param.Parameter],
    *,
    bench_name: str = "imported",
    title: str | None = None,
) -> BenchResult:
    """Make a points-sweep result from a table with one row per sample.

    Rows with equal inputs become repeats of one point, in row order. A point with
    fewer rows than the largest group is padded with NaN.
    """
    from bencher.bench_cfg import BenchCfg
    from bencher.result_collector import ResultCollector
    from bencher.variables.inputs import PointsSweep

    input_names = list(input_names)
    if not input_names:
        raise ValueError("from_dataframe needs at least one input column")
    rvs = [_result_var(rv) for rv in result_vars]
    if not rvs:
        raise ValueError("from_dataframe needs at least one result column")
    _check_columns(samples, input_names, rvs)

    groups = list(samples.groupby(input_names, sort=False))
    points = [dict(zip(input_names, key, strict=True)) for key, _ in groups]
    repeats = max(len(g) for _, g in groups)
    cfg = BenchCfg(
        input_vars=[PointsSweep(points)],
        result_vars=rvs,
        const_vars=[],
        bench_name=bench_name,
        title=title or bench_name,
        repeats=repeats,
    )
    collector = ResultCollector()
    res, _, _, _ = collector.setup_dataset(cfg, datetime.now())
    for rv in rvs:
        da = res.ds[rv.name]
        if da.dims != ("point", "repeat"):  # no over_time: nothing joins a history
            raise RuntimeError(f"Unexpected dims {da.dims} for '{rv.name}'")
        values = da.values
        for i, (_, g) in enumerate(groups):
            values[i, : len(g)] = g[rv.name].to_numpy(dtype=float)
    for var in cfg.all_vars:
        collector.add_metadata_to_dataset(res, var)
    res.post_setup()
    return res
