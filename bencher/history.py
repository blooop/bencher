"""Schema-evolving over_time history: column identity, reconciliation, projection.

The over_time history cache is keyed by the benchmark identity *excluding*
result variables (``BenchCfg.hash_persistent(True, include_result_vars=False)``),
so changing the set of measured metrics does not orphan the whole history.
Result-variable differences are instead reconciled per column at load time
under a retain + projection model:

- The stored record keeps a **superset** dataset holding every column ever
  measured. Columns are never deleted: a column whose variable left the config
  goes *dormant* (retained, excluded from what consumers see) and resumes if
  the variable returns with the same identity; a column whose identity changed
  (units, class, or ``meaning_version``) is *retired* under a mangled name and
  a fresh column starts.
- Consumers are served a **projection** onto exactly the current config's
  columns, so every downstream reader (plots, regression detection, export)
  sees a dataset congruent with the current benchmark definition — the same
  invariant a destructive prune would give, without the ability to lose data
  to a typo'd variable name or a partial run.
- A column's identity is ``(name, class, units, meaning_version)``. The
  explicit ``meaning_version`` field on result variables is the sanctioned way
  to declare "same name, new semantics"; bumping it restarts just that
  column's history instead of silently splicing two different quantities into
  one trend line.
- Newly added columns are NaN-backfilled by the merge; each live column
  carries its birth ``over_time`` coordinate (the ``history_birth`` DataArray
  attr on the served dataset) so consumers can tell "did not exist yet" from
  "sample failed" and regression gating can hold fire while a baseline is
  young.

Input variables and constants stay in the history key: changing the input
space is a different experiment and yields a clean, *reported* full reset
(never a cross-dimension merge). The ``on_history_reset`` policy on
``BenchRunCfg`` controls how loss-y events (full reset, dormant, retired,
discarded) surface: warn (default), error, or ignore.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, assert_never

import numpy as np
import xarray as xr
from strenum import StrEnum

from bencher.utils import hash_sha1
from bencher.variables.results import (
    DATA_VAR_RESULT_TYPES,
    ResultVec,
    result_missing_fill,
)

if TYPE_CHECKING:
    from collections.abc import Hashable

logger = logging.getLogger(__name__)

# Version of the on-disk history record layout (independent of CACHE_VERSION,
# which invalidates keys; this describes the value stored under a key).
HISTORY_FORMAT = 1

# DataArray attr on served datasets: the over_time coordinate value at which
# this column first appeared (or was last restarted by an identity change).
# Absent for columns as old as the history itself.
BIRTH_ATTR = "history_birth"


class HistoryEventKind(StrEnum):
    """Kind of schema-affecting event detected while loading over_time history.

    Runtime-only: kinds are produced inside :mod:`bencher.history` and
    ``ResultCollector`` and consumed by ``apply_policy`` in the same run; no
    kind string is ever persisted into a history record. Explicit lowercase
    values rather than ``auto()``: ``strenum``'s ``auto()`` yields the member
    *name* verbatim, which would change these to uppercase (plan 23 D4).
    """

    FULL_RESET = "full_reset"
    HISTORY_RENAMED = "history_renamed"
    COLUMN_BORN = "column_born"
    COLUMN_DORMANT = "column_dormant"
    COLUMN_RETIRED = "column_retired"
    COLUMN_RESUMED = "column_resumed"
    HISTORY_DISCARDED = "history_discarded"


class OnHistoryReset(StrEnum):
    """Policy for surfacing lossy history events (``BenchRunCfg.on_history_reset``)."""

    WARN = "warn"
    ERROR = "error"
    IGNORE = "ignore"


class HistoryResetError(Exception):
    """Raised when history is reset or loses a column and on_history_reset='error'."""


@dataclass
class HistoryEvent:
    """One schema-affecting event detected while loading over_time history."""

    kind: HistoryEventKind
    detail: str
    column: str | None = None

    def __post_init__(self) -> None:
        """Coerce ``kind`` to a ``HistoryEventKind``, raising on an unknown value.

        ``HistoryEvent`` is exported public API, so ``kind`` can arrive as a raw
        string from outside this module. Parsing here is what makes ``lossy``'s
        ``assert_never`` arm *provably* dead rather than merely unreached: a bad
        kind raises a ``ValueError`` naming it, instead of the misdirecting
        "Expected code to be unreachable" that plan 24 A1 warns about. Valid
        raw strings (``"full_reset"``) keep working and become members.

        Raises:
            ValueError: If ``kind`` is not a ``HistoryEventKind`` member or value.
        """
        self.kind = HistoryEventKind(self.kind)

    @property
    def lossy(self) -> bool:
        """True when the event removes data from what consumers will see.

        Exhaustive over ``HistoryEventKind``: a new kind must be classified
        here before it can exist, where the old ``_LOSSY_KINDS`` set silently
        treated an unlisted (or typo'd) kind as non-lossy, defeating the
        ``on_history_reset='error'`` CI gate. ``__post_init__`` guarantees the
        subject is a member, so the final arm is dead by construction.
        """
        match self.kind:
            case (
                HistoryEventKind.FULL_RESET
                | HistoryEventKind.COLUMN_DORMANT
                | HistoryEventKind.COLUMN_RETIRED
                | HistoryEventKind.HISTORY_DISCARDED
            ):
                return True
            case (
                HistoryEventKind.HISTORY_RENAMED
                | HistoryEventKind.COLUMN_BORN
                | HistoryEventKind.COLUMN_RESUMED
            ):
                return False
            case _ as unreachable:
                assert_never(unreachable)


def data_var_columns(result_vars: list | None) -> dict[str, Any]:
    """Map history column name -> owning result variable.

    Mirrors ``ResultCollector.setup_dataset``: ``ResultVec`` expands to one
    column per element; only ``DATA_VAR_RESULT_TYPES`` get a data variable.
    Result types stored out-of-band (hmaps, volumes) have no history column.
    """
    cols: dict[str, Any] = {}
    for rv in result_vars or []:
        if type(rv) is ResultVec:
            for i in range(rv.size):
                cols[rv.index_name(i)] = rv
        elif isinstance(rv, DATA_VAR_RESULT_TYPES):
            cols[rv.name] = rv
    return cols


def column_identity(rv: Any, col_name: str) -> str:
    """Persistent identity of one history column.

    ``(name, class, units, meaning_version)`` — a change to any of these means
    the column is a different measurement and must not continue the old trend.
    ``meaning_version`` is read with getattr so result types that do not carry
    the field participate with None.
    """
    return hash_sha1(
        (
            col_name,
            type(rv).__name__,
            getattr(rv, "units", None),
            getattr(rv, "meaning_version", None),
        )
    )


def column_meta(rv: Any, col_name: str, birth: Any) -> dict:
    """Metadata stored per live column in the history record."""
    return {
        "identity": column_identity(rv, col_name),
        "class": type(rv).__name__,
        "units": getattr(rv, "units", None),
        "meaning_version": getattr(rv, "meaning_version", None),
        "birth": birth,
        "dormant": False,
        "max_time_events": getattr(rv, "max_time_events", None),
    }


def config_summary(bench_cfg: Any) -> dict:
    """Compact identity summary of a BenchCfg, stored in the last-seen index.

    Diffed against the current config when the history key moves, so the reset
    warning can name what changed instead of just reporting a missing key.
    """

    def row(v: Any) -> tuple:
        return (str(v.name), type(v).__name__, str(getattr(v, "units", None)))

    return {
        "inputs": [row(v) for v in bench_cfg.input_vars or []],
        "consts": sorted((*row(v), str(hash_sha1(val))) for v, val in bench_cfg.const_vars or []),
        "results": sorted(
            (*row(v), str(getattr(v, "meaning_version", None))) for v in bench_cfg.result_vars or []
        ),
        "repeats": int(bench_cfg.repeats),
    }


def diff_summaries(old: dict | None, new: dict | None) -> list[str]:
    """Human-readable lines describing how *new* differs from *old*."""
    if not old or not new:
        return []
    lines = []
    for kind in ("inputs", "consts", "results"):
        o = [tuple(t) for t in old.get(kind, [])]
        n = [tuple(t) for t in new.get(kind, [])]
        if o == n:
            continue
        added = [t[0] for t in n if t not in o]
        removed = [t[0] for t in o if t not in n]
        parts = []
        if added:
            parts.append(f"added {added}")
        if removed:
            parts.append(f"removed {removed}")
        if not parts:
            parts.append("reordered")
        lines.append(f"{kind} changed: " + ", ".join(parts))
    if old.get("repeats") != new.get("repeats"):
        lines.append(f"repeats changed: {old.get('repeats')} -> {new.get('repeats')}")
    return lines


def default_series_id(bench_name: str, tag: str | None) -> str:
    """The series a benchmark belongs to when it does not declare one.

    Byte-identical to the pre-``series_id`` index key, so nothing moves on
    upgrade for a caller who declares nothing.
    """
    return f"{bench_name}:{tag}"


def last_seen_key(series_id: str) -> str:
    """History-cache key of the last-seen index entry for one *series*.

    Keyed on the series rather than on ``(bench_name, tag)`` because those two
    are themselves inputs to the history key: an index keyed on them moves
    together with the key it exists to watch, so a rename -- the most common way
    a key moves -- missed on both sides and silently orphaned the trend.
    """
    return f"__history_last_seen__:{series_id}"


def legacy_last_seen_key(bench_name: str, tag: str | None) -> str:
    """The pre-``series_id`` index key, read-only, for one upgrade.

    Identical to ``last_seen_key(default_series_id(bench_name, tag))``, so it only
    ever differs for a benchmark that declares a ``series_id``. Kept as its own
    function so the fallback lookup is explicit and easy to delete.
    """
    return last_seen_key(default_series_id(bench_name, tag))


def current_time_value(dataset: xr.Dataset) -> Any:
    """The over_time coordinate value of the (single) current run, or None.

    Only real coordinate values are usable as birth markers — a bare over_time
    dimension exposes an implicit positional index that shifts when history is
    trimmed, so no birth is recorded for coordinate-less datasets.
    """
    if "over_time" in dataset.coords and dataset.sizes.get("over_time"):
        return dataset["over_time"].values[-1]
    return None


def incompatible_reason(ds_old: xr.Dataset, fresh: xr.Dataset) -> str | None:
    """Why stored history cannot be merged with the fresh dataset, or None.

    Mismatched non-over_time dimension layouts must never reach ``xr.concat``:
    an outer join across different dims broadcasts both, fabricating points at
    coordinate combinations that were never measured (with no NaNs to betray
    it). For a grid the history key makes this unreachable in normal operation;
    this is the defense in depth for hand-seeded or corrupted records. A points
    dim is the exception: it may change size when the points list changes,
    because each label is one point and the outer join leaves the other run empty.
    """
    if "over_time" in ds_old.dims and "over_time" in fresh.dims:
        try:
            if ds_old["over_time"].dtype != fresh["over_time"].dtype:
                return (
                    "over_time dtype changed: "
                    f"{ds_old['over_time'].dtype} -> {fresh['over_time'].dtype}"
                )
        except KeyError:
            pass
    old_dims = {d: s for d, s in ds_old.sizes.items() if d != "over_time"}
    new_dims = {d: s for d, s in fresh.sizes.items() if d != "over_time"}
    # A points dim may change size: each label is one point, so the outer join
    # keeps the union of points and leaves a point a run did not measure empty.
    points_dims = _shared_points_dims(ds_old, fresh)
    if set(old_dims) != set(new_dims) or any(
        old_dims[d] != new_dims[d] for d in old_dims if d not in points_dims
    ):
        return f"dimension layout changed: {old_dims} -> {new_dims}"
    return None


def _points_dims(ds: xr.Dataset) -> set[tuple[Hashable, frozenset[Hashable]]]:
    """Each dim of a points sweep, with the real-input coords that lie along it.

    Two runs share a points dim only when the same input coords lie along it.
    """
    by_dim: dict[Hashable, set[Hashable]] = {}
    for name, coord in _dim_coords(ds).items():
        by_dim.setdefault(coord.dims[0], set()).add(name)
    return {(dim, frozenset(names)) for dim, names in by_dim.items()}


def _grid_against_points(a: xr.Dataset, b: xr.Dataset) -> bool:
    """True when one side swept a points list and the other swept the same inputs as a grid.

    A grid holds each input as a dim; a points list holds them as coords along one
    dim. The two cannot be stacked on one axis, so they cannot be compared cell by cell.
    """
    a_points, b_points = _points_dims(a), _points_dims(b)
    if a_points == b_points:
        return False
    inputs_on_points = {n for _, names in a_points ^ b_points for n in names}
    return bool(inputs_on_points & (set(a.dims) | set(b.dims)))


def _is_nan(value: Any) -> bool:
    return isinstance(value, float) and math.isnan(value)


def _collapse_over_time_coords(ds_old: xr.Dataset, fresh: xr.Dataset) -> xr.Dataset:
    """*ds_old* with each input coord of a points dim back to one value per point.

    A plain concat (the code before points histories kept their coords) gave an
    input coord an ``over_time`` dim, filled with NaN where a run did not have the
    point. The label of a point fixes its value, so keep the first value of each.
    """
    for name, coord in _dim_coords(fresh).items():
        dim = coord.dims[0]
        if name not in ds_old.coords or set(ds_old[name].dims) != {"over_time", dim}:
            continue
        old = ds_old[name].transpose(dim, "over_time")
        values = []
        for row in old.values.tolist():
            present = [v for v in row if not _is_nan(v)]
            values.append(present[0] if present else np.nan)
        # Infer the dtype from the values: a str coord filled with NaN is an object
        # array, and the newest run's dtype may be too narrow for an older value.
        ds_old = ds_old.drop_vars([name]).assign_coords(
            {name: (dim, np.asarray(values), dict(old.attrs))}
        )
    return ds_old


def _shared_points_dims(a: xr.Dataset, b: xr.Dataset) -> set[Hashable]:
    """Points dims that *a* and *b* share, with the same input coords along each."""
    return {dim for dim, _ in _points_dims(a) & _points_dims(b)}


def _points_cells_of_every_run(da: xr.DataArray, ds: xr.Dataset) -> xr.DataArray:
    """*da* with only the points that have a value in every ``over_time`` run that has data.

    A points list can change between runs, so a point that a run did not measure is
    empty there. A mean over all points then moves when the list changes, with no
    change in any point. Keep the points of every run so each run's mean covers the
    same points. Grid dims are not changed.
    """
    if "over_time" not in da.dims:
        return da
    for dim, _ in _points_dims(ds):
        if dim not in da.dims:
            continue
        other = [d for d in da.dims if d not in (dim, "over_time")]
        has_value = da.notnull().any(dim=other) if other else da.notnull()
        # A run with no value at all (before the column was born) does not count.
        run_has_data = has_value.any(dim=[dim])
        keep = (has_value | ~run_has_data).all(dim="over_time")
        if not bool(keep.all()):
            da = da.isel({dim: keep.values})
    return da


def _held_points(ds: xr.Dataset, dim: Hashable, names: list[str]) -> set:
    """The labels along *dim* where any of the variables *names* has a value."""
    labels: set = set()
    for name in names:
        if name in ds and dim in ds[name].dims:
            da = ds[name]
            other = [d for d in da.dims if d != dim]
            has = da.notnull().any(dim=other) if other else da.notnull()
            labels |= set(da[dim].values[has.values].tolist())
    return labels


def _points_only_one_side_holds(
    base: xr.Dataset, cand: xr.Dataset, names: list[str]
) -> dict[str, list]:
    """The labels of each shared points dim that only one side has a value for.

    A label counts as held when any of the variables *names* has a value there.
    Returns ``{"baseline_only": [...], "candidate_only": [...]}``, empty lists when
    both sides hold the same points.
    """
    out: dict[str, list] = {"baseline_only": [], "candidate_only": []}
    for dim in sorted(_shared_points_dims(base, cand), key=str):
        held = [_held_points(ds, dim, names) for ds in (base, cand)]
        out["baseline_only"] += sorted(held[0] - held[1], key=str)
        out["candidate_only"] += sorted(held[1] - held[0], key=str)
    return out


def _keep_shared_points(
    base: xr.Dataset, cand: xr.Dataset, names: list[str]
) -> tuple[xr.Dataset, xr.Dataset, bool]:
    """*base* and *cand* with only the points both hold, on each shared points dim.

    One filter for every part of a compare, so the cells counted for the
    family-wise level, the cells judged and the cells shown are the same. Returns
    ``(base, cand, no_shared_point)``; *no_shared_point* is True when a shared
    points dim has no point that both sides hold, or when both sides have a points
    dim of one name whose points set other inputs (each label names its inputs).
    """
    shared = _shared_points_dims(base, cand)
    on_both = {d for d, _ in _points_dims(base)} & {d for d, _ in _points_dims(cand)}
    no_shared_point = bool(on_both - shared)
    for dim in sorted(shared, key=str):
        both = _held_points(base, dim, names) & _held_points(cand, dim, names)
        no_shared_point |= not both
        base = base.isel({dim: np.array([v in both for v in base[dim].values.tolist()])})
        cand = cand.isel({dim: np.array([v in both for v in cand[dim].values.tolist()])})
    return base, cand, no_shared_point


def _mangled_name(name: str, meta: dict, taken: set[str]) -> str:
    """Stable, collision-free storage name for a retired column."""
    base = f"{name}__retired_{str(meta.get('identity'))[:8]}"
    candidate = base
    suffix = 1
    while candidate in taken:
        suffix += 1
        candidate = f"{base}_{suffix}"
    return candidate


def reconcile(
    record: dict, fresh: xr.Dataset, current_cols: dict[str, Any]
) -> tuple[xr.Dataset, dict, dict, list[HistoryEvent]]:
    """Merge stored history with the fresh run, classifying column mutations.

    Returns ``(merged_superset, columns_meta, retired, events)``. Never raises
    on schema differences — the caller applies the on_history_reset policy to
    the returned events *before* persisting anything.
    """
    ds_old = record["dataset"]
    columns: dict = {k: dict(v) for k, v in (record.get("columns") or {}).items()}
    retired: dict = dict(record.get("retired") or {})
    events: list[HistoryEvent] = []
    birth_val = current_time_value(fresh)
    n_history = int(ds_old.sizes.get("over_time", 0))

    renames: dict[str, str] = {}
    for name, rv in current_cols.items():
        ident = column_identity(rv, name)
        meta = columns.get(name)
        if meta is None:
            columns[name] = column_meta(rv, name, birth_val)
            if name in ds_old.data_vars:
                # Data exists under this name but carries no metadata (record
                # predates column tracking): adopt it as the same column
                # rather than fabricating a birth mid-history.
                columns[name]["birth"] = None
            else:
                events.append(
                    HistoryEvent(
                        HistoryEventKind.COLUMN_BORN,
                        f"result column '{name}' added; earlier history is backfilled "
                        f"as missing and its regression baseline starts now",
                        column=name,
                    )
                )
        elif meta.get("identity") is None:
            # Stub meta for a column from a record predating column tracking:
            # its identity was never recorded, so adopt it in place rather than
            # retiring (a retire would mangle real continuous history under a
            # dormant stub identity). Birth stays None: data as old as tracking.
            was_dormant = meta.get("dormant")
            columns[name] = column_meta(rv, name, birth=None)
            if was_dormant:
                events.append(
                    HistoryEvent(
                        HistoryEventKind.COLUMN_RESUMED,
                        f"result column '{name}' returned with the same identity; "
                        f"its earlier history resumes",
                        column=name,
                    )
                )
        elif meta.get("identity") != ident:
            taken = set(ds_old.data_vars) | set(retired)
            mangled = _mangled_name(name, meta, taken)
            if name in ds_old.data_vars:
                renames[name] = mangled
            retired[mangled] = {**meta, "retired_from": name}
            columns[name] = column_meta(rv, name, birth_val)
            events.append(
                HistoryEvent(
                    HistoryEventKind.COLUMN_RETIRED,
                    f"result column '{name}' changed identity "
                    f"(class/units/meaning_version); {n_history} historical events "
                    f"retired to '{mangled}' and the column restarts",
                    column=name,
                )
            )
        elif meta.get("dormant"):
            meta["dormant"] = False
            events.append(
                HistoryEvent(
                    HistoryEventKind.COLUMN_RESUMED,
                    f"result column '{name}' returned with the same identity; "
                    f"its earlier history resumes",
                    column=name,
                )
            )

    # Data variables from a record predating column tracking carry no metadata.
    # Any such column absent from the current config must still go dormant, so
    # on_history_reset='error' fires and a later return resumes (via the
    # identity-None branch above) instead of silently re-adopting. Retired
    # mangled names are data_vars too and are skipped.
    for name in ds_old.data_vars:
        if name in columns or name in current_cols or name in retired:
            continue
        columns[name] = {
            "identity": None,
            "class": None,
            "units": None,
            "meaning_version": None,
            "birth": None,
            "dormant": True,
        }
        events.append(
            HistoryEvent(
                HistoryEventKind.COLUMN_DORMANT,
                f"result column '{name}' from a record predating column tracking is "
                f"absent from the config; {n_history} historical events retained "
                f"(dormant) and will resume if it returns",
                column=name,
            )
        )

    for name, meta in columns.items():
        if name not in current_cols and not meta.get("dormant"):
            meta["dormant"] = True
            events.append(
                HistoryEvent(
                    HistoryEventKind.COLUMN_DORMANT,
                    f"result column '{name}' removed from the config; {n_history} "
                    f"historical events retained (dormant) and will resume if it "
                    f"returns with the same identity",
                    column=name,
                )
            )

    if renames:
        ds_old = ds_old.rename(renames)

    merged = _concat_keep_dim_coords(ds_old, fresh)
    _restore_sentinel_fill(merged, current_cols)
    return merged, columns, retired, events


def _dim_coords(ds: xr.Dataset) -> dict[Hashable, xr.DataArray]:
    """Non-index coords that lie along one dim other than ``over_time``.

    A points sweep stores each real input as such a coord (``a(point)``): the
    label on ``point`` fixes its value, so it does not change over time.
    """
    return {
        name: coord
        for name, coord in ds.coords.items()
        if name not in ds.indexes and coord.ndim == 1 and coord.dims[0] != "over_time"
    }


def _common_dtype(parts: list[xr.DataArray]) -> np.dtype:
    """A dtype that holds the values of every run.

    An older run may hold a wider value (``1.5`` before ``2``, a longer str) than the
    newest run's dtype. Values of different kinds (a str and a number, a bool and a
    float) stay as they are.
    """
    kinds = {p.dtype.kind for p in parts}
    if len(kinds) == 1 or kinds <= {"i", "u", "f"}:
        try:
            return np.result_type(*(p.dtype for p in parts))
        except TypeError:
            pass
    return np.dtype(object)


def _concat_keep_dim_coords(ds_old: xr.Dataset, fresh: xr.Dataset) -> xr.Dataset:
    """Concat two runs along ``over_time`` and keep per-label coords one-dimensional.

    A plain concat gives a per-label coord an ``over_time`` dim, filled with NaN
    where a run did not have the label (a points list that changed). Drop those
    coords from both sides, concat with an outer join (a label that a run did not
    measure is empty there), then assign the union of the label -> value maps back.
    """
    old_coords, fresh_coords = _dim_coords(ds_old), _dim_coords(fresh)
    merged = xr.concat(
        [
            ds_old.drop_vars(list(old_coords)),
            fresh.drop_vars(list(fresh_coords)),
        ],
        "over_time",
        join="outer",
    )
    for name in {**old_coords, **fresh_coords}:
        parts = [c[name] for c in (old_coords, fresh_coords) if name in c]
        dim = parts[-1].dims[0]
        if dim not in merged.dims or any(p.dims[0] != dim for p in parts):
            continue
        by_label: dict[Any, Any] = {}
        for part in parts:
            by_label.update(zip(part[dim].values.tolist(), part.values.tolist(), strict=True))
        labels = merged[dim].values.tolist()
        if not all(label in by_label for label in labels):
            continue
        values = np.asarray([by_label[label] for label in labels], dtype=_common_dtype(parts))
        merged = merged.assign_coords({name: (dim, values, dict(parts[-1].attrs))})
    return merged


def _restore_sentinel_fill(merged: xr.Dataset, current_cols: dict[str, Any]) -> None:
    """Repair concat's NaN fill for columns whose missing sentinel is not NaN.

    ``xr.concat`` fills variables absent from one side with float NaN. For
    NaN-sentinel (numeric) columns that IS the missing marker; for object
    columns ("NAN" sentinel) and index-backed reference columns (-1 sentinel,
    int dtype promoted to float by the fill) the gap cells must be rewritten
    so ``result_is_missing`` still recognises them.
    """
    for name, rv in current_cols.items():
        if name not in merged.data_vars:
            continue
        fill, dtype = result_missing_fill(rv)
        if isinstance(fill, float) and math.isnan(fill):
            continue
        da = merged[name]
        if da.dtype == object:
            arr = da.values
            mask = np.array(
                [val is None or (isinstance(val, float) and math.isnan(val)) for val in arr.flat],
                dtype=bool,
            ).reshape(arr.shape)
            if mask.any():
                arr[mask] = fill
        elif np.issubdtype(da.dtype, np.floating):
            merged[name] = da.fillna(fill).astype(dtype)


def project(merged: xr.Dataset, current_cols: dict[str, Any], columns_meta: dict) -> xr.Dataset:
    """Serve exactly the current config's columns, with birth annotations.

    The returned dataset shares variables with *merged*; only the set of data
    variables narrows. Dormant and retired columns stay in the stored record
    but are invisible to every consumer.
    """
    keep = [n for n in current_cols if n in merged.data_vars]
    served = merged if len(keep) == len(merged.data_vars) else merged[keep]
    for name in keep:
        birth = (columns_meta.get(name) or {}).get("birth")
        if birth is not None:
            served[name].attrs[BIRTH_ATTR] = birth
        else:
            served[name].attrs.pop(BIRTH_ATTR, None)
    # `merged[keep]` with a list key returns a Dataset at runtime; xarray's stub
    # types __getitem__ as `Dataset | DataArray` for the str case, which ty cannot
    # narrow by key type. Stub imprecision, not a defect here (plan 23 P12).
    return served  # ty: ignore[invalid-explicit-return]


def apply_policy(events: list[HistoryEvent], policy: OnHistoryReset | str) -> None:
    """Surface history events according to on_history_reset.

    Informational events (born, resumed) always log at INFO. Lossy events
    (full reset, dormant, retired, discarded) warn by default; with
    policy='error' they raise HistoryResetError — callers must apply the
    policy *before* persisting the merged record so an erroring CI run does
    not advance history state; policy='ignore' logs at DEBUG.

    Raises:
        ValueError: If ``policy`` is not an ``OnHistoryReset`` member or one of
            its values. The policy string is a trust boundary (it arrives from
            user config), so an unknown value must raise rather than silently
            meaning "ignore" as it used to (plan 24 §3).
    """
    # Parse first, so the match below is over a value whose type is established
    # rather than over a raw string (plan 24 A1/A2).
    normalized = OnHistoryReset(policy)
    for event in events:
        if not event.lossy:
            logger.info("history: %s", event.detail)
    lossy = [e for e in events if e.lossy]
    if not lossy:
        return
    match normalized:
        case OnHistoryReset.ERROR:
            raise HistoryResetError("; ".join(e.detail for e in lossy))
        case OnHistoryReset.WARN:
            log = logger.warning
        case OnHistoryReset.IGNORE:
            log = logger.debug
        case _ as unreachable:
            assert_never(unreachable)
    for event in lossy:
        log("history: %s", event.detail)
