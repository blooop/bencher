"""Cache management utilities for bencher.

Architecture
------------
Media files (images, videos, .rrd recordings) are stored in per-job-key
subdirectories under ``cachedir/{folder}/{filename}/{job_key}/``.  This
makes lifecycle management trivial:

* **Overwrite** — ``cleanup_job_media(job_key)`` deletes the directory
  before the new benchmark run writes fresh files.
* **LRU eviction** — ``clean_orphaned_media()`` walks the media tree,
  checks each job-key directory against the sample cache, and deletes
  directories whose entries are gone.
* **Full clear** — ``clear_all()`` removes the entire ``cachedir/``.

A ``CACHE_VERSION`` file inside ``cachedir/`` guards against stale data
from older formats.  ``ensure_cache_version()`` auto-clears on mismatch.

Blob store lifecycle
--------------------
``cachedir/blobs/`` (see :mod:`bencher.blob_store`) is content-addressed and
therefore has no owner: one file may back cells belonging to many job keys,
sweeps and ``over_time`` history events at once, because byte-identical
payloads deduplicate to a single name.  None of the per-job machinery above
applies to it, and deliberately so.  Its lifecycle is instead
**reachability-based**: :func:`clean_orphaned_blobs` builds the set of blob
names still referenced by anything the cache can see and deletes only the
files that no reference names.  See that function for the roots it scans, and
for the one it provably cannot see (results saved outside the cache with
``bencher.render.save_result``).

Reachability GC for media and blobs together
--------------------------------------------
:func:`clean_unreferenced` applies the same reachability rule to the media
folders as well: a media file stays while any record in the cache names it.
It is the one to use on a cache dir that a CI job saves and restores, because
it does not need the bench classes to import (see :func:`cache_reachability`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import logging
import pickle
import shutil
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Self

import numpy as np
import xarray as xr
from diskcache import Cache, Disk
from diskcache.core import MODE_PICKLE

from bencher.blob_store import DEFAULT_CACHE_DIR, blob_name

if TYPE_CHECKING:
    from collections.abc import Iterable

    from numpy.typing import ArrayLike

logger = logging.getLogger(__name__)

# Bump this when the cache layout changes in an incompatible way OR when
# anything that contributes to ``BenchCfg.hash_persistent()`` changes in a
# way that would otherwise silently collide with existing on-disk entries.
# The version is also folded directly into the hash (see
# ``BenchCfg.hash_persistent``) so bumping here atomically invalidates every
# benchmark-level and over_time history key in addition to wiping the on-disk
# tree via ``ensure_cache_version()``.
# v5: hash composition changed (variable names in per-var identity, unordered
# result/const var sets) and the history cache switched to schema-evolving
# records (see bencher/history.py).
CACHE_VERSION = "5"
# Before bumping this: read plans/27-cache-version-bump-ledger.md in full and land what it
# lists. A bump invalidates every on-disk benchmark-level and over_time entry, and that cost
# is the same whether one deferred fix rides along or ten -- the ledger exists so the ones
# already waiting are not left behind. The mechanical procedure (golden digests, changelog)
# is at test/test_hash_persistent.py's "Golden hash regression" block.

# Default cache size for benchmark results (100 GB).
# Used by ResultCollector, SweepExecutor, and Bench.
# FutureCache.__init__ uses a lower 20 GB default as a safety net for
# standalone usage; the 100 GB value is always passed through when
# FutureCache is created via SweepExecutor.init_sample_cache().
DEFAULT_CACHE_SIZE_BYTES = int(100e9)

# Managed diskcache directories (relative to cachedir root).
_MANAGED_CACHES = ("sample_cache", "benchmark_inputs", "history")

# Top-level media folders that contain per-job-key subdirectories.
_MEDIA_FOLDERS = ("img", "vid", "rrd", "generic")

# Content-addressed stores: flat, sha256-named files that any number of job keys
# may share, because identical payloads deduplicate to one file (see
# ``bencher.blob_store``).  Deliberately *not* part of ``_MEDIA_FOLDERS``, whose
# contract is "contains per-job-key subdirectories" — that layout is what makes
# ``cleanup_job_media`` and ``clean_orphaned_media`` safe, and neither is
# meaningful here: deleting the blob for one job key can strand a cell belonging
# to another. These folders are therefore counted by ``cache_stats`` and removed
# wholesale by ``clear_media``/``clear_all`` (a cleared blob renders as a
# placeholder, exactly like a cleared image), but never pruned per job.  What
# *can* reclaim them selectively is reachability GC — ``clean_orphaned_blobs``.
_BLOBS_FOLDER = "blobs"
_CONTENT_FOLDERS = (_BLOBS_FOLDER,)

# File extensions recognized as media when cleaning up legacy (pre-v2) files.
_MEDIA_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".svg",
        ".webp",
        ".mp4",
        ".avi",
        ".mov",
        ".webm",
        ".mkv",
        ".rrd",
        ".dat",
    }
)


# ---------------------------------------------------------------------------
# Cache versioning
# ---------------------------------------------------------------------------


def ensure_cache_version(cachedir: str = DEFAULT_CACHE_DIR) -> None:
    """Check the cache version file; clear everything on mismatch.

    Called automatically when a :class:`Bench` is instantiated.  If the
    version file is missing or doesn't match ``CACHE_VERSION``, the entire
    cache tree is deleted so stale data from incompatible layouts doesn't
    linger.
    """
    root = Path(cachedir)
    version_file = root / "CACHE_VERSION"
    if version_file.is_file():
        stored = version_file.read_text().strip()
        if stored == CACHE_VERSION:
            return
        logger.info(
            "Cache version mismatch (%s on disk, %s expected) — clearing %s",
            stored,
            CACHE_VERSION,
            root,
        )
    elif not root.exists():
        root.mkdir(parents=True, exist_ok=True)
        version_file.write_text(CACHE_VERSION)
        return
    else:
        logger.info(
            "No cache version file found — clearing %s for clean start",
            root,
        )
    # Wipe everything and write the new version marker.
    clear_all(cachedir)
    root.mkdir(parents=True, exist_ok=True)
    version_file.write_text(CACHE_VERSION)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


_KB = 1_000
_MB = 1_000_000
_GB = 1_000_000_000


def _fmt_size(n: int) -> str:
    """Format a byte count as a human-readable string."""
    for scale, unit in ((_GB, "GB"), (_MB, "MB"), (_KB, "KB")):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


@dataclasses.dataclass
class CacheDirStats:
    """Statistics for a single cache or media directory."""

    path: str
    entries: int
    size_bytes: int
    size_limit_bytes: int | None = None

    def summary_line(self) -> str:
        size = _fmt_size(self.size_bytes)
        limit = f" / {_fmt_size(self.size_limit_bytes)}" if self.size_limit_bytes else ""
        return f"  {self.path:<30} {self.entries:>6} entries  {size:>10}{limit}"


@dataclasses.dataclass
class CacheStats:
    """Aggregate cache statistics."""

    managed: list[CacheDirStats]
    media: list[CacheDirStats]
    total_bytes: int
    # Defaulted so existing three-argument construction keeps working.
    content: list[CacheDirStats] = dataclasses.field(default_factory=list)

    def summary(self) -> str:
        lines = ["Cache Statistics", "=" * 60]
        if self.managed:
            lines.append("Managed caches (diskcache):")
            lines.extend(s.summary_line() for s in self.managed)
        if self.media:
            lines.append("Media directories:")
            lines.extend(s.summary_line() for s in self.media)
        if self.content:
            lines.append("Content-addressed stores:")
            lines.extend(s.summary_line() for s in self.content)
        lines.append("-" * 60)
        lines.append(f"  Total: {_fmt_size(self.total_bytes)}")
        return "\n".join(lines)


def _dir_stats(path: Path) -> tuple[int, int]:
    """Return (file_count, total_bytes) for all files under *path*."""
    count = 0
    total = 0
    if path.is_dir():
        for f in path.rglob("*"):
            if f.is_file():
                count += 1
                total += f.stat().st_size
    return count, total


def cache_stats(cachedir: str = DEFAULT_CACHE_DIR) -> CacheStats:
    """Collect statistics for all managed caches and media directories."""
    root = Path(cachedir)
    managed: list[CacheDirStats] = []
    total = 0

    for name in _MANAGED_CACHES:
        cache_path = root / name
        if cache_path.is_dir():
            try:
                c = Cache(str(cache_path))
                vol = c.volume()
                entries = len(c)
                limit = getattr(c, "size_limit", None)
                c.close()
                managed.append(CacheDirStats(name, entries, vol, size_limit_bytes=limit))
                total += vol
            except (OSError, ValueError) as exc:
                logger.warning("Could not open cache %s: %s", cache_path, exc)
        else:
            managed.append(CacheDirStats(name, 0, 0, size_limit_bytes=None))

    media: list[CacheDirStats] = []
    for folder in _MEDIA_FOLDERS:
        media_path = root / folder
        count, size = _dir_stats(media_path)
        media.append(CacheDirStats(folder, count, size))
        total += size

    content: list[CacheDirStats] = []
    for folder in _CONTENT_FOLDERS:
        count, size = _dir_stats(root / folder)
        content.append(CacheDirStats(folder, count, size))
        total += size

    return CacheStats(managed=managed, media=media, total_bytes=total, content=content)


def print_cache_stats(cachedir: str = DEFAULT_CACHE_DIR) -> None:
    """Print a human-readable cache statistics summary."""
    print(cache_stats(cachedir).summary())  # noqa: T201 - CLI report output


# ---------------------------------------------------------------------------
# Per-job-key media cleanup
# ---------------------------------------------------------------------------


def cleanup_job_media(job_key: str, cachedir: str = DEFAULT_CACHE_DIR) -> int:
    """Delete the per-job-key media directories for *job_key*.

    Called automatically before a cache entry is overwritten so that
    stale media files from the previous run are removed.

    Returns the number of directories removed.
    """
    root = Path(cachedir)
    removed = 0
    for folder in _MEDIA_FOLDERS:
        # Media layout: cachedir/{folder}/{filename}/{job_key}/
        # We need to search one level down since {filename} varies.
        folder_root = root / folder
        if not folder_root.is_dir():
            continue
        for subfolder in folder_root.iterdir():
            if not subfolder.is_dir():
                continue
            job_dir = subfolder / job_key
            if job_dir.is_dir():
                try:
                    shutil.rmtree(job_dir)
                except OSError as exc:
                    logger.warning("Failed to remove job media directory %s: %s", job_dir, exc)
                else:
                    removed += 1
    return removed


# ---------------------------------------------------------------------------
# Bulk cleanup utilities
# ---------------------------------------------------------------------------


def clear_all(cachedir: str = DEFAULT_CACHE_DIR) -> None:
    """Remove the entire cache directory tree."""
    p = Path(cachedir)
    if p.is_dir():
        shutil.rmtree(p)
        logger.info("Removed %s", p)
    else:
        logger.info("Nothing to remove: %s does not exist", p)


def clear_media(cachedir: str = DEFAULT_CACHE_DIR) -> tuple[int, int]:
    """Delete all files in media and content-addressed store directories.

    Cells that referenced a deleted file (an image path, a blob name) render as
    a placeholder afterwards rather than raising — this reclaims space at the
    cost of the payloads, it does not corrupt a stored result.

    Returns (files_deleted, bytes_freed).
    """
    root = Path(cachedir)
    deleted = 0
    freed = 0
    for folder in _MEDIA_FOLDERS + _CONTENT_FOLDERS:
        media_path = root / folder
        if not media_path.is_dir():
            continue
        count, size = _dir_stats(media_path)
        try:
            shutil.rmtree(media_path)
        except OSError as exc:
            logger.warning("Failed to remove media directory %s: %s", media_path, exc)
            continue
        deleted += count
        freed += size
    logger.info("Deleted %d media files, freed %d bytes", deleted, freed)
    return deleted, freed


# ---------------------------------------------------------------------------
# Orphan reconciliation
# ---------------------------------------------------------------------------


def _collect_sample_cache_keys(cachedir: str) -> set[str]:
    """Return all keys currently in the sample cache."""
    cache_path = Path(cachedir) / "sample_cache"
    if not cache_path.is_dir():
        return set()
    try:
        c = Cache(str(cache_path))
        keys = set(c.iterkeys())
        c.close()
    except (OSError, ValueError) as exc:
        logger.warning("Could not open sample cache: %s", exc)
        return set()
    return keys


def clean_orphaned_media(
    cachedir: str = DEFAULT_CACHE_DIR, dry_run: bool = True
) -> tuple[list[str], int]:
    """Find and optionally delete per-job-key media dirs with no cache entry.

    Walks the media tree looking for job-key subdirectories.  If the key
    is not present in the sample cache, the directory is an orphan (its
    cache entry was evicted by LRU or cleared).

    Args:
        cachedir: Root cache directory.
        dry_run: If True, only report orphans without deleting.

    Returns:
        (orphan_dirs, total_bytes) — list of orphaned directory paths and
        their combined size.
    """
    live_keys = _collect_sample_cache_keys(cachedir)
    root = Path(cachedir)
    orphans: list[str] = []
    orphan_bytes = 0

    for folder in _MEDIA_FOLDERS:
        folder_root = root / folder
        if not folder_root.is_dir():
            continue
        for subfolder in folder_root.iterdir():
            if not subfolder.is_dir():
                continue
            for job_dir in subfolder.iterdir():
                if not job_dir.is_dir():
                    # Legacy UUID-named file — orphan in v2, but only
                    # touch files with recognized media extensions.
                    if job_dir.is_file() and job_dir.suffix.lower() in _MEDIA_EXTENSIONS:
                        size = job_dir.stat().st_size
                        orphans.append(str(job_dir))
                        orphan_bytes += size
                        if not dry_run:
                            try:
                                job_dir.unlink()
                            except OSError as exc:
                                logger.warning("Failed to remove orphan %s: %s", job_dir, exc)
                    continue
                job_key = job_dir.name
                if job_key not in live_keys:
                    _, size = _dir_stats(job_dir)
                    orphans.append(str(job_dir))
                    orphan_bytes += size
                    if not dry_run:
                        try:
                            shutil.rmtree(job_dir)
                        except OSError as exc:
                            logger.warning("Failed to remove orphan dir %s: %s", job_dir, exc)

    action = "Dry run: found" if dry_run else "Deleted"
    logger.info(
        "%s %d orphaned media entries (%d bytes)",
        action,
        len(orphans),
        orphan_bytes,
    )
    return orphans, orphan_bytes


# ---------------------------------------------------------------------------
# Blob store garbage collection (reachability)
# ---------------------------------------------------------------------------

# Diskcaches whose *values* can name a blob.
#
# ``sample_cache`` is deliberately absent.  It stores what the worker returned,
# which is the payload *before* materialization: blobs are written by
# ``ResultCollector._materialize_dataset_value`` at the moment the value is
# placed in the result dataset, so a sample-cache value holds a DataFrame or a
# ``ResultDataSet`` wrapper, never a blob reference.  A payload still in the
# sample cache also re-materializes to the *same* content-addressed name on the next
# cache hit, so collecting its blob is recoverable rather than lossy — the one
# place in this module where that is true (see the warning in
# ``clean_orphaned_blobs``).
#
# ``benchmark_inputs`` stores whole pickled ``BenchResult`` objects and
# ``history`` stores over_time records; both carry datasets whose cells are blob
# references — names now, absolute paths before that became the cell format — so
# both are roots.  ``blob_name`` accepts either, which is why one predicate covers
# a mixed-generation history.
_BLOB_REFERENCE_CACHES = ("benchmark_inputs", "history")

# Recursion bound for the reference walk.  Every real root is shallow (a history
# record is dict → Dataset; a cached result is BenchResult → Dataset), so this is
# a guard against pathological nesting, not a working limit.
_MAX_REF_WALK_DEPTH = 8


@dataclasses.dataclass(frozen=True)
class BlobReachability:
    """Which blob files are still named by something the cache can see.

    Attributes:
        names: Blob *filenames* (not full paths) reached from some root.
        unreadable: One human-readable line per root that could not be scanned.
            A single entry makes the whole scan untrustworthy — an unreadable
            record may name any blob — so :attr:`complete` gates deletion.
    """

    names: frozenset[str]
    unreadable: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """True when every root was scanned, so absence of a name proves garbage."""
        return not self.unreadable


@dataclasses.dataclass
class _References:
    """What the roots name: blob filenames, and media paths under the cache dir."""

    blobs: set[str] = dataclasses.field(default_factory=set)
    media: set[str] = dataclasses.field(default_factory=set)

    def add(self, value: str) -> None:
        """Record what the string *value* can name."""
        name = blob_name(value)
        if name is not None:
            self.blobs.add(name)
        parts = value.replace("\\", "/").split("/")
        for i, part in enumerate(parts):
            if part in _MEDIA_FOLDERS:
                self.media.add("/".join(parts[i:]))


def _is_leaf(value: object) -> bool:
    return isinstance(value, (bool, int, float, complex, bytes, bytearray, type(None))) or (
        isinstance(value, np.generic) and not isinstance(value, np.str_)
    )


def _collect_array_references(
    values: ArrayLike, refs: _References, seen: set[int], depth: int
) -> None:
    """Add every reference in a numpy array of dataset cells."""
    arr = np.asarray(values)
    # Cells holding paths are object or unicode dtype; numeric dtypes (including
    # the -1 legacy sentinel and NaN fills) cannot hold a reference.
    if arr.dtype.kind not in ("O", "U"):
        return
    for val in arr.flat:
        if isinstance(val, str):
            refs.add(val)
        elif not _is_leaf(val):
            # An object cell (a user enum value, a container) may hold a path.
            _walk_references(val, refs, seen, depth + 1)


def _collect_xarray_references(
    obj: xr.Dataset | xr.DataArray, refs: _References, seen: set[int], depth: int
) -> None:
    """Add every reference in *obj*, including coordinates.

    A ``Dataset`` is scanned through ``.variables``, which is every data
    variable **and** every coordinate.  For a history record that matters: the
    stored dataset is a superset holding dormant and retired columns as ordinary
    data variables alongside the live ones, and a projection onto the current
    config would hide exactly the references nothing else can see.
    """
    if isinstance(obj, xr.Dataset):
        for var in obj.variables.values():
            _collect_array_references(var.values, refs, seen, depth)
    else:
        _collect_array_references(obj.values, refs, seen, depth)
        for coord in obj.coords.values():
            _collect_array_references(coord.values, refs, seen, depth)


def _walk_references(value: object, refs: _References, seen: set[int], depth: int = 0) -> None:
    """Recursively add every blob name and media path reachable from *value*.

    Descends through the shapes that actually hold cached datasets: containers,
    xarray objects, numpy arrays, the instance dicts of bencher-owned objects
    (``BenchResult``, ``BenchCfg``, ...), and the stand-ins for objects whose
    class did not import (see :class:`_Unimportable`).  Other objects are
    leaves — walking param/numpy internals would cost far more than it could
    find, since a reference lives in a dataset cell or a worker's result.
    """
    if depth > _MAX_REF_WALK_DEPTH or _is_leaf(value):
        return
    if isinstance(value, str):
        refs.add(value)
    elif isinstance(value, (xr.Dataset, xr.DataArray)):
        _collect_xarray_references(value, refs, seen, depth)
    elif isinstance(value, np.ndarray):
        _collect_array_references(value, refs, seen, depth)
    elif id(value) not in seen:
        # Every object added here stays reachable from the root for the duration
        # of the walk, so an id() can never be recycled underneath us.
        seen.add(id(value))
        for item in _blob_reference_children(value):
            _walk_references(item, refs, seen, depth + 1)


def _blob_reference_children(value: object) -> Iterable:
    """The sub-values of *value* worth recursing into, empty for a leaf."""
    if isinstance(value, dict):
        return [*value.keys(), *value.values()]
    if isinstance(value, (list, tuple, set, frozenset)):
        return value
    if isinstance(value, _Unimportable):
        return [*value.unimportable_parts(), *vars(value).values()]
    if type(value).__module__.split(".")[0] == "bencher" and hasattr(value, "__dict__"):
        return vars(value).values()
    return ()


# ---------------------------------------------------------------------------
# Reading a root whose classes may not import
# ---------------------------------------------------------------------------


class _Unimportable:
    """Stand-in for an object whose class the scan cannot import.

    A cache dir that a CI job restores on a fresh machine pickles the bench's
    own classes (the worker config in ``benchmark_inputs``, user enum values in a
    history coordinate), and that machine may not have their module.  A plain
    unpickle then fails, the root reads as unreadable, and GC deletes nothing.

    The scan unpickles with :class:`_ScanUnpickler`, which puts a subclass of this
    in place of each class it cannot find.  The stand-in runs no code of the
    missing class: it only keeps what the pickle hands it — constructor
    arguments, the ``__setstate__`` state, and dict/list items — so the walk
    still reaches bencher's own objects, the datasets, and any path inside.
    """

    _unimportable_name = "?"

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        obj = super().__new__(cls)
        obj.unimportable_parts().extend((args, kwargs))
        return obj

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Do nothing: ``__new__`` kept the arguments."""

    def unimportable_parts(self) -> list:
        # Not set when pickle builds the object with ``object.__new__`` alone.
        return self.__dict__.setdefault("_unimportable_state", [])

    def __setstate__(self, state: object) -> None:
        self.unimportable_parts().append(state)

    def __setitem__(self, key: object, value: object) -> None:
        self.unimportable_parts().append((key, value))

    def append(self, value: object) -> None:
        self.unimportable_parts().append(value)

    def extend(self, values: Iterable) -> None:
        self.unimportable_parts().extend(values)

    def add(self, value: object) -> None:
        self.unimportable_parts().append(value)

    def __repr__(self) -> str:
        return f"<unimportable {self._unimportable_name}>"


# One stand-in class per missing (module, name), shared across scans.
_STAND_INS: dict[tuple[str, str], type[_Unimportable]] = {}


class _ScanUnpickler(pickle.Unpickler):
    """An unpickler that puts an :class:`_Unimportable` in place of a missing class.

    It imports every class it can, exactly as ``pickle.load`` does, so it is no
    safer than ``pickle.load``: unpickling can run code from the pickle.  It
    only stops a *missing* class from making the record unreadable.
    """

    def find_class(self, module: str, name: str) -> Any:
        try:
            return super().find_class(module, name)
        except Exception:  # noqa: BLE001 - any failure to import gets a stand-in
            key = (module, name)
            if key not in _STAND_INS:
                _STAND_INS[key] = type(
                    name, (_Unimportable,), {"_unimportable_name": f"{module}.{name}"}
                )
            return _STAND_INS[key]


def _scan_load(file: BinaryIO) -> object:
    return _ScanUnpickler(file).load()


class _ScanDisk(Disk):
    """A diskcache ``Disk`` that reads pickled keys and values with the scan unpickler."""

    def get(self, key: Any, raw: bool) -> Any:
        if raw:
            return super().get(key, raw)
        return _scan_load(io.BytesIO(key))

    def fetch(self, mode: int, filename: str | None, value: Any, read: bool) -> Any:
        if mode != MODE_PICKLE:
            return super().fetch(mode, filename, value, read)
        if value is None:
            with (Path(self._directory) / str(filename)).open("rb") as reader:
                return _scan_load(reader)
        return _scan_load(io.BytesIO(value))


def _scan_cache(cache_path: Path, refs: _References, unreadable: list[str]) -> None:
    """Walk every value in one diskcache, recording roots that cannot be read."""
    try:
        cache = Cache(str(cache_path), disk=_ScanDisk)
    except Exception as exc:  # noqa: BLE001 - unreadable root is reported, GC aborts
        unreadable.append(f"{cache_path}: cannot open ({type(exc).__name__}: {exc})")
        return
    try:
        keys = list(cache.iterkeys())
    except Exception as exc:  # noqa: BLE001 - unreadable root is reported, GC aborts
        unreadable.append(f"{cache_path}: cannot enumerate ({type(exc).__name__}: {exc})")
        cache.close()
        return
    try:
        for key in keys:
            if isinstance(key, str):
                refs.add(key)
            try:
                value = cache[key]
            except KeyError:
                # Evicted between listing and reading: it references nothing now.
                continue
            except Exception as exc:  # noqa: BLE001 - unreadable root is reported, GC aborts
                unreadable.append(
                    f"{cache_path}[{key!r}]: cannot deserialize ({type(exc).__name__}: {exc})"
                )
                continue
            _walk_references(value, refs, set())
    finally:
        cache.close()


def _extra_root_files(
    extra_roots: Iterable[str | Path] | None, unreadable: list[str]
) -> list[Path]:
    """Resolve *extra_roots* to pickle files, recording anything that is missing.

    A file is taken as-is; a directory contributes every ``*.pkl`` under it,
    recursively.  A path that does not exist is recorded as unreadable rather
    than skipped: a caller naming an archive to protect and getting a typo'd
    path must not silently get an unprotected GC run.
    """
    files: list[Path] = []
    for entry in extra_roots or ():
        path = Path(entry)
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(f for f in path.rglob("*.pkl") if f.is_file()))
        else:
            unreadable.append(f"{path}: extra root does not exist")
    return files


def blob_reachability(
    cachedir: str = DEFAULT_CACHE_DIR,
    extra_roots: Iterable[str | Path] | None = None,
) -> BlobReachability:
    """Collect every blob filename still referenced from the cache.

    Roots scanned: the ``benchmark_inputs`` and ``history`` diskcaches under
    *cachedir*, plus any saved-result pickles named by *extra_roots*.  A missing
    cache directory contributes no references (it is empty, not unreadable); a
    cache that exists but cannot be opened, listed, or deserialized is recorded
    in :attr:`BlobReachability.unreadable`.

    A record whose classes do not import (the bench module is not on this
    machine's path) still scans: each missing class becomes a stand-in that
    keeps its pickled state (see :class:`_Unimportable`).  **The scan still
    unpickles**, so it carries the same trust assumption as before: scan only a
    cache dir you trust.

    Args:
        cachedir: Root cache directory.
        extra_roots: Extra ``save_result`` pickles, or directories of them, to
            treat as live references.  **Unpickling runs arbitrary code**, the
            same trust assumption ``bencher.render.load_result`` already makes,
            so pass only paths you wrote.

    Returns:
        A :class:`BlobReachability` describing the live set and any root that
        could not be scanned.
    """
    refs, unreadable = _scan_roots(cachedir, _BLOB_REFERENCE_CACHES, extra_roots)
    return BlobReachability(names=frozenset(refs.blobs), unreadable=tuple(unreadable))


def _scan_roots(
    cachedir: str,
    cache_names: Iterable[str],
    extra_roots: Iterable[str | Path] | None,
) -> tuple[_References, list[str]]:
    """Walk the named diskcaches under *cachedir* and the *extra_roots* pickles."""
    refs = _References()
    unreadable: list[str] = []
    root = Path(cachedir)

    for cache_name in cache_names:
        cache_path = root / cache_name
        if cache_path.is_dir():
            _scan_cache(cache_path, refs, unreadable)

    for path in _extra_root_files(extra_roots, unreadable):
        try:
            with path.open("rb") as fh:
                value = _scan_load(fh)
        except Exception as exc:  # noqa: BLE001 - unreadable root is reported, GC aborts
            unreadable.append(f"{path}: cannot load ({type(exc).__name__}: {exc})")
            continue
        _walk_references(value, refs, set())

    return refs, unreadable


def _unreferenced_blobs(
    cachedir: str,
    reachability: BlobReachability,
    dry_run: bool,
    min_age_seconds: float,
) -> tuple[list[str], int]:
    """List (and optionally delete) blobs whose name is in no live reference."""
    blobs_dir = Path(cachedir) / _BLOBS_FOLDER
    if not blobs_dir.is_dir():
        return [], 0

    now = time.time()
    orphans: list[str] = []
    orphan_bytes = 0
    for blob in sorted(blobs_dir.iterdir()):
        if not blob.is_file():
            continue
        # Anything not shaped like a blob is not ours to delete: notably the
        # ``.tmp-<uuid>`` files materialize_blob renames from, which may belong
        # to a worker writing right now.
        if blob_name(blob.name) is None:
            continue
        if blob.name in reachability.names:
            continue
        try:
            stat = blob.stat()
        except OSError as exc:
            logger.warning("Could not stat blob %s: %s", blob, exc)
            continue
        if min_age_seconds > 0 and (now - stat.st_mtime) < min_age_seconds:
            continue
        orphans.append(str(blob))
        orphan_bytes += stat.st_size
        if not dry_run:
            try:
                blob.unlink()
            except OSError as exc:
                logger.warning("Failed to remove unreferenced blob %s: %s", blob, exc)

    action = "Dry run: found" if dry_run else "Deleted"
    logger.info("%s %d unreferenced blobs (%d bytes)", action, len(orphans), orphan_bytes)
    return orphans, orphan_bytes


def _report_incomplete(reachability: BlobReachability | CacheReachability) -> None:
    """Log why an incomplete reachability scan collected nothing."""
    logger.warning(
        "Cache GC collected nothing: %d cache root(s) could not be scanned, so no "
        "file can be proven unreferenced. Fix or delete the entries below (bencher "
        "discards unreadable history records itself on the next run) and retry:\n%s",
        len(reachability.unreadable),
        "\n".join(f"  {line}" for line in reachability.unreadable),
    )


def clean_orphaned_blobs(
    cachedir: str = DEFAULT_CACHE_DIR,
    dry_run: bool = True,
    extra_roots: Iterable[str | Path] | None = None,
    min_age_seconds: float = 0.0,
) -> tuple[list[str], int]:
    """Find and optionally delete blobs that no live reference names.

    ``cachedir/blobs/`` is content-addressed, so a file has no owner: one blob
    may back cells from many job keys, sweeps and ``over_time`` events at once,
    because byte-identical payloads deduplicate to a single name.  That rules
    out the per-job model used by :func:`cleanup_job_media` and
    :func:`clean_orphaned_media` — deleting "this job's blob" can strand another
    job's live cell — so collection is reachability-based instead: the union of
    every blob name referenced from any root is computed first (see
    :func:`blob_reachability`), and only files outside that set are deleted.

    .. warning::
        **A blob is primary storage, not a recomputable cache.**  Both
        ``cache_results`` and ``cache_samples`` default to False, and a stored
        ``over_time`` history holds paths rather than payload copies, so for
        historical events there is nothing anywhere to regenerate a deleted blob
        from.  Two consequences:

        * ``dry_run=True`` is the default.  Deleting a still-referenced blob
          silently degrades a cell to a render-time placeholder, so the safe
          direction has to be the one you get by accident.
        * This is GC, not eviction.  There is no size or age based reclamation
          of *referenced* blobs, because nothing could restore them.

    .. warning::
        **Results saved outside the cache are invisible.**  A result written
        with ``bencher.render.save_result`` is a pickle at a user-chosen path;
        nothing records where, so its blob references cannot be discovered and
        GC can strand it (the result still loads, and its dataset cells render
        as placeholders).  Pass such archives as *extra_roots* to protect them.
        The same applies to a result held only in memory by a sweep running
        concurrently with GC: with the default ``cache_results=False`` nothing
        on disk references its blobs yet.  ``min_age_seconds`` is the guard for
        that exposure, and it covers **both** ways a concurrent sweep can gain a
        reference: a blob it *wrote*, and an old blob it *deduplicated onto* —
        ``materialize_blob`` refreshes mtime on a content hit, so a blob's
        mtime means "last referenced", not "created"
        (``test_blob_store_races.py::test_min_age_protects_a_new_reference_to_an_old_deduplicated_blob``
        pins this).  The guard is exactly as strong as its window: choose
        ``min_age_seconds`` longer than the gap between a sweep materializing a
        payload and persisting the record that references it — in practice,
        longer than your longest sweep's runtime — and note the default ``0``
        gives no protection at all.  The deletion loop stats each blob
        immediately before its ``unlink``, so the only residual exposure is a
        reference landing in the instant between that stat and the unlink
        syscall, which no grace period can close.  Running GC with no sweep in
        flight — between sessions, as :func:`clean_orphaned_media` is already
        used — avoids relying on the window at all.

    An unreadable root makes the scan untrustworthy, since a record that cannot
    be deserialized may name any blob.  In that case **nothing** is reported or
    deleted in either mode (so a dry run stays an accurate preview of the real
    one) and a warning names the offending entries.

    Args:
        cachedir: Root cache directory.
        dry_run: If True (the default), only report unreferenced blobs.
        extra_roots: Saved-result pickles, or directories of them, whose
            references count as live.  See :func:`blob_reachability`.
        min_age_seconds: Skip blobs whose mtime is more recent than this.
            mtime means "last referenced" (a dedup content hit refreshes it),
            so a non-zero grace period protects every blob an in-flight sweep
            has written *or* deduplicated onto during the window (see the
            warning above for how to size it); 0 (the default) collects
            regardless of age.

    Returns:
        (orphan_blobs, total_bytes) — paths of unreferenced blob files and their
        combined size, matching :func:`clean_orphaned_media`'s convention.
    """
    reachability = blob_reachability(cachedir, extra_roots=extra_roots)
    if not reachability.complete:
        _report_incomplete(reachability)
        return [], 0
    return _unreferenced_blobs(cachedir, reachability, dry_run, min_age_seconds)


# The blob GC report lists this many orphan paths, then a count of the rest.
_MAX_ORPHANS_LISTED = 20


def print_orphaned_blobs(
    cachedir: str = DEFAULT_CACHE_DIR,
    dry_run: bool = True,
    extra_roots: Iterable[str | Path] | None = None,
    min_age_seconds: float = 0.0,
) -> None:
    """Print a human-readable :func:`clean_orphaned_blobs` report.

    The counterpart of :func:`print_cache_stats` for blob GC, and what the
    ``cache-blob-orphans`` / ``cache-blob-gc`` pixi tasks call.  Arguments are
    :func:`clean_orphaned_blobs`'s.
    """
    reachability = blob_reachability(cachedir, extra_roots=extra_roots)
    if not reachability.complete:
        print("Blob GC aborted: these cache roots could not be scanned, so no blob")  # noqa: T201 - CLI report output
        print("can be proven unreferenced. Nothing was deleted.")  # noqa: T201 - CLI report output
        for line in reachability.unreadable:
            print(f"  {line}")  # noqa: T201 - CLI report output
        return

    orphans, freed = _unreferenced_blobs(cachedir, reachability, dry_run, min_age_seconds)
    verb = "Would reclaim" if dry_run else "Reclaimed"
    print(f"Blob store: {Path(cachedir) / _BLOBS_FOLDER}")  # noqa: T201 - CLI report output
    print(f"  live references: {len(reachability.names)}")  # noqa: T201 - CLI report output
    print(f"  {verb} {len(orphans)} unreferenced blobs ({_fmt_size(freed)})")  # noqa: T201 - CLI report output
    for path in orphans[:_MAX_ORPHANS_LISTED]:
        print(f"    {path}")  # noqa: T201 - CLI report output
    if len(orphans) > _MAX_ORPHANS_LISTED:
        print(f"    ... and {len(orphans) - _MAX_ORPHANS_LISTED} more")  # noqa: T201 - CLI report output
    if dry_run and orphans:
        print("  Dry run: nothing deleted. Re-run with dry_run=False to reclaim.")  # noqa: T201 - CLI report output


# ---------------------------------------------------------------------------
# Reachability GC for media and blobs together
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class CacheReachability:
    """Which media and blob files are still named by a record in the cache.

    Attributes:
        media: Media paths relative to the cache dir (``img/<name>/<key>/<file>``),
            cut from each path a record holds at its media folder.  The cut makes
            the match independent of where the cache dir sat when the record was
            written, so a restored cache dir still protects its files.
        blobs: Blob *filenames* reached from some root.
        unreadable: One line per root that could not be scanned.  One entry makes
            the scan untrustworthy, so :attr:`complete` gates deletion.
    """

    media: frozenset[str]
    blobs: frozenset[str]
    unreadable: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """True when every root was scanned, so absence of a name proves garbage."""
        return not self.unreadable

    def names_media(self, relpath: str) -> bool:
        """True when a record names *relpath*, or a directory that holds it."""
        parts = relpath.split("/")
        return any("/".join(parts[:n]) in self.media for n in range(2, len(parts) + 1))


def cache_reachability(
    cachedir: str = DEFAULT_CACHE_DIR,
    extra_roots: Iterable[str | Path] | None = None,
) -> CacheReachability:
    """Collect every media path and blob name a record in the cache names.

    Roots scanned: every managed diskcache under *cachedir* (``history``,
    ``benchmark_inputs``, ``sample_cache``) and the *extra_roots* pickles.  The
    sample cache is a root here because a cache hit hands back the media path the
    worker returned.  A missing cache contributes nothing; a cache that cannot be
    opened, listed or read is recorded in :attr:`CacheReachability.unreadable`.

    The bench classes need not import: a missing class becomes a stand-in that
    keeps its pickled state, so the walk still reaches the datasets.  **The scan
    still unpickles every record**, with the same trust assumption as
    :func:`blob_reachability`: scan only a cache dir you trust.
    """
    refs, unreadable = _scan_roots(cachedir, _MANAGED_CACHES, extra_roots)
    return CacheReachability(
        media=frozenset(refs.media), blobs=frozenset(refs.blobs), unreadable=tuple(unreadable)
    )


def _unreferenced_media(
    cachedir: str,
    reachability: CacheReachability,
    dry_run: bool,
    min_age_seconds: float,
) -> tuple[list[str], int]:
    """List (and optionally delete) media files that no record names."""
    root = Path(cachedir)
    now = time.time()
    orphans: list[str] = []
    orphan_bytes = 0
    for folder in _MEDIA_FOLDERS:
        folder_root = root / folder
        if not folder_root.is_dir():
            continue
        for path in sorted(folder_root.rglob("*")):
            # Only media files: a viewer page next to a recording, or a partial
            # ``.tmp`` write, is not ours to delete.
            if path.suffix.lower() not in _MEDIA_EXTENSIONS or not path.is_file():
                continue
            if reachability.names_media(path.relative_to(root).as_posix()):
                continue
            try:
                stat = path.stat()
            except OSError as exc:
                logger.warning("Could not stat media file %s: %s", path, exc)
                continue
            if min_age_seconds > 0 and (now - stat.st_mtime) < min_age_seconds:
                continue
            orphans.append(str(path))
            orphan_bytes += stat.st_size
            if not dry_run:
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("Failed to remove unreferenced media file %s: %s", path, exc)
    return orphans, orphan_bytes


def clean_unreferenced(
    cachedir: str = DEFAULT_CACHE_DIR,
    dry_run: bool = True,
    extra_roots: Iterable[str | Path] | None = None,
    min_age_seconds: float = 0.0,
) -> tuple[list[str], int]:
    """Find and optionally delete the media and blob files that no record names.

    This is reachability GC over the whole cache dir: the media folders
    (``img``, ``vid``, ``rrd``, ``generic``) and ``blobs``.  A file stays while
    a record in the history, the cached results or the sample cache names it
    (see :func:`cache_reachability`).  Use it on a cache dir that a CI job saves
    and restores, so that the files of the events an ``over_time`` history no
    longer holds do not build up.

    Unlike :func:`clean_orphaned_media`, it does not key on the sample cache: a
    media file that only the history names (an older event of an ``over_time``
    run) stays.  The bench classes need not import on the machine that runs it.

    The safety rules of :func:`clean_orphaned_blobs` apply: ``dry_run`` is the
    default; an unreadable root deletes **nothing**, in either mode; only files
    with a media extension, and only blob-shaped names, are candidates; and
    *min_age_seconds* protects files a sweep running now may still name.  The
    scan unpickles every record, so run it only on a cache dir you trust.

    Args:
        cachedir: Root cache directory.
        dry_run: If True (the default), only report what would be deleted.
        extra_roots: Saved-result pickles, or directories of them, whose
            references count as live.
        min_age_seconds: Skip files whose mtime is more recent than this.

    Returns:
        (orphans, total_bytes) — paths of the unreferenced files and their size.
    """
    reachability = cache_reachability(cachedir, extra_roots=extra_roots)
    if not reachability.complete:
        _report_incomplete(reachability)
        return [], 0
    media, media_bytes = _unreferenced_media(cachedir, reachability, dry_run, min_age_seconds)
    blobs, blob_bytes = _unreferenced_blobs(
        cachedir,
        BlobReachability(names=reachability.blobs),
        dry_run,
        min_age_seconds,
    )
    action = "Dry run: found" if dry_run else "Deleted"
    logger.info(
        "%s %d unreferenced media files and %d blobs (%d bytes)",
        action,
        len(media),
        len(blobs),
        media_bytes + blob_bytes,
    )
    return media + blobs, media_bytes + blob_bytes


# ---------------------------------------------------------------------------
# Expiry of records that no current config reads
# ---------------------------------------------------------------------------

_HISTORY_CACHE = "history"
_RESULTS_CACHE = "benchmark_inputs"
_SAMPLE_CACHE = "sample_cache"
# A namespaced history key is ``(namespace, key)``; see ``NamespacedHistory``.
_NAMESPACED_KEY_LEN = 2


@dataclasses.dataclass(frozen=True)
class CacheRecord:
    """One record that a config change can leave behind, and when a run wrote it.

    Two caches hold such records.  ``history`` holds one over_time history per
    config (inputs, constants and bench name); a series index entry
    (``__history_last_seen__:<series>``) names the key each series wrote last.
    ``benchmark_inputs`` holds one result per config (result variables
    included); an entry under the bench name lists the keys of the bench's
    last sweeps.

    Attributes:
        cache: ``"history"`` or ``"benchmark_inputs"``.
        key: The raw cache key: a config hash, or ``(namespace, hash)`` in a
            namespaced history.
        stored: The unix time diskcache stamped when a run last wrote it.
        current: True when an index entry (history) or a bench-name list
            (benchmark_inputs) names it: the next run of that bench reads it.
        idle_seconds: Time from :attr:`stored` to the newest write anywhere in
            the same cache.
    """

    cache: str
    key: str | tuple
    stored: float
    current: bool
    idle_seconds: float

    def expired(self, max_idle_seconds: float) -> bool:
        """True when nothing names it and no run wrote it for *max_idle_seconds*."""
        return not self.current and self.idle_seconds > max_idle_seconds


@dataclasses.dataclass(frozen=True)
class RecordRetention:
    """What :func:`expire_records` would remove from a cache dir, measured.

    The byte counts are for the media and blob files that only the counted
    records name, so they are what :func:`clean_unreferenced` frees after the
    expiry.

    Attributes:
        max_idle_seconds: The idle time the report used.
        records: Every history record and ``benchmark_inputs`` entry.
        expired_files, expired_bytes: Files only expired records name.
        superseded_bytes: Bytes of the files only superseded records (the ones
            nothing names) name, at any idle time: what a shorter idle time
            could free at most.
        inactive_column_files, inactive_column_bytes: Files only the dormant
            and retired columns of the history records that stay name.
            Measured only: no function here drops a column.
        unreadable: One line per cache entry that could not be read.  One
            entry makes the report incomplete, and then nothing expires.
    """

    max_idle_seconds: float
    records: tuple[CacheRecord, ...] = ()
    expired_files: int = 0
    expired_bytes: int = 0
    superseded_bytes: int = 0
    inactive_column_files: int = 0
    inactive_column_bytes: int = 0
    unreadable: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """True when every entry was read, so the expired set can be trusted."""
        return not self.unreadable

    @property
    def expired(self) -> tuple[CacheRecord, ...]:
        """The records an expiry would delete; none when the report is incomplete."""
        if not self.complete:
            return ()
        return tuple(r for r in self.records if r.expired(self.max_idle_seconds))

    def summary_line(self) -> str:
        """One line for a CI log."""
        days = self.max_idle_seconds / 86400
        parts = []
        for cache in (_HISTORY_CACHE, _RESULTS_CACHE):
            mine = [r for r in self.records if r.cache == cache]
            old = [r for r in mine if not r.current]
            oldest = max((r.idle_seconds for r in old), default=0.0) / 86400
            expired = sum(1 for r in self.expired if r.cache == cache)
            parts.append(
                f"{cache}: {len(mine)} records, {len(old)} superseded "
                f"(oldest idle {oldest:.1f} d), {expired} idle > {days:g} d"
            )
        line = (
            "; ".join(parts) + f"; files only expired records name: {self.expired_files} "
            f"({_fmt_size(self.expired_bytes)}); "
            f"only superseded records: {_fmt_size(self.superseded_bytes)}; "
            f"only dormant/retired columns: {self.inactive_column_files} files "
            f"({_fmt_size(self.inactive_column_bytes)})"
        )
        if not self.complete:
            line += f"; INCOMPLETE, nothing expires: {len(self.unreadable)} entries unreadable"
        return line


def _check_max_idle(max_idle_seconds: float) -> None:
    if not max_idle_seconds > 0:
        msg = f"max_idle_seconds must be positive, got {max_idle_seconds!r}"
        raise ValueError(msg)


def _split_namespace(key: object) -> tuple[str, object]:
    if isinstance(key, tuple) and len(key) == _NAMESPACED_KEY_LEN and isinstance(key[0], str):
        return key[0], key[1]
    return "", key


def _is_name_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


@dataclasses.dataclass
class _CacheScan:
    """The keys and store times of one cache, and what its index entries name."""

    cache: str
    rows: list[tuple[object, float]] = dataclasses.field(default_factory=list)
    index_keys: set[object] = dataclasses.field(default_factory=set)
    current: set[tuple[str, object]] = dataclasses.field(default_factory=set)
    values: dict[object, object] = dataclasses.field(default_factory=dict)
    unreadable: list[str] = dataclasses.field(default_factory=list)

    def records(self) -> list[CacheRecord]:
        if not self.rows:
            return []
        newest = max(stored for _, stored in self.rows)
        return [
            CacheRecord(
                cache=self.cache,
                key=key,
                stored=stored,
                current=_split_namespace(key) in self.current,
                idle_seconds=newest - stored,
            )
            for key, stored in self.rows
            if key not in self.index_keys
        ]


def _scan_records(cache: Cache, name: str, *, keep_values: bool) -> _CacheScan:
    """Read every key and store time of one cache, and the entries that name keys.

    Keys and store times come from the cache's SQLite table.  In ``history``,
    an index entry is known by its key, so only those small entries are read
    unless *keep_values*.  In ``benchmark_inputs`` a bench-name list is known
    only by its value, so every value is read.
    """
    from bencher.history import last_seen_key

    prefix = last_seen_key("")
    scan = _CacheScan(cache=name)
    con = sqlite3.connect(f"file:{Path(cache.directory) / 'cache.db'}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT key, raw, store_time FROM Cache").fetchall()
    finally:
        con.close()
    for db_key, raw, stored in rows:
        try:
            key = cache.disk.get(db_key, raw)
        except Exception as exc:  # noqa: BLE001 - reported, nothing expires
            scan.unreadable.append(f"{name} key: cannot decode ({type(exc).__name__}: {exc})")
            continue
        scan.rows.append((key, float(stored)))
        namespace, inner = _split_namespace(key)
        is_index = name == _HISTORY_CACHE and isinstance(inner, str) and inner.startswith(prefix)
        if not (is_index or keep_values or name == _RESULTS_CACHE):
            continue
        try:
            value = cache[key]
        except KeyError:
            continue
        except Exception as exc:  # noqa: BLE001 - reported, nothing expires
            scan.unreadable.append(
                f"{name}[{key!r}]: cannot deserialize ({type(exc).__name__}: {exc})"
            )
            continue
        if is_index:
            scan.index_keys.add(key)
            if isinstance(value, dict) and value.get("key") is not None:
                scan.current.add((namespace, value["key"]))
        elif name == _RESULTS_CACHE and _is_name_list(value):
            scan.index_keys.add(key)
            scan.current.update(("", member) for member in value)
        if keep_values:
            scan.values[key] = value
    return scan


def _scan_both(cachedir: str, *, keep_values: bool) -> list[_CacheScan]:
    scans = []
    for name in (_HISTORY_CACHE, _RESULTS_CACHE):
        path = Path(cachedir) / name
        if path.is_dir():
            with Cache(str(path), disk=_ScanDisk) as cache:
                scans.append(_scan_records(cache, name, keep_values=keep_values))
    return scans


def _record_refs(value: object) -> tuple[_References, _References]:
    """What a record names, split in two.

    The first part is what the live columns and the rest of the record name;
    the second is what the dormant and retired columns of a history record name.
    """
    active, inactive = _References(), _References()
    if not (isinstance(value, dict) and isinstance(value.get("dataset"), xr.Dataset)):
        _walk_references(value, active, set())
        return active, inactive
    columns = value.get("columns") or {}
    retired = value.get("retired") or {}
    inactive_names = {
        name for name, meta in columns.items() if isinstance(meta, dict) and meta.get("dormant")
    } | set(retired)
    dataset = value["dataset"]
    for name, var in dataset.variables.items():
        target = inactive if name in inactive_names and name in dataset.data_vars else active
        _collect_array_references(var.values, target, set(), 0)
    _walk_references({k: v for k, v in value.items() if k != "dataset"}, active, set())
    return active, inactive


def _merge(parts: Iterable[_References]) -> CacheReachability:
    media: set[str] = set()
    blobs: set[str] = set()
    for part in parts:
        media |= part.media
        blobs |= part.blobs
    return CacheReachability(media=frozenset(media), blobs=frozenset(blobs))


def _cache_files(cachedir: str) -> list[tuple[str, bool, int]]:
    """Every GC candidate under *cachedir*: (relpath or blob name, is_blob, size)."""
    root = Path(cachedir)
    files: list[tuple[str, bool, int]] = []
    for folder in _MEDIA_FOLDERS:
        folder_root = root / folder
        if not folder_root.is_dir():
            continue
        for path in folder_root.rglob("*"):
            if path.suffix.lower() in _MEDIA_EXTENSIONS and path.is_file():
                with contextlib.suppress(OSError):
                    files.append((path.relative_to(root).as_posix(), False, path.stat().st_size))
    blobs_dir = root / _BLOBS_FOLDER
    if blobs_dir.is_dir():
        for blob in blobs_dir.iterdir():
            if blob.is_file() and blob_name(blob.name) is not None:
                with contextlib.suppress(OSError):
                    files.append((blob.name, True, blob.stat().st_size))
    return files


def _only_named_by(
    files: list[tuple[str, bool, int]], these: CacheReachability, others: CacheReachability
) -> tuple[int, int]:
    """Count and size of the files *these* name and *others* do not."""
    count = size = 0
    for name, is_blob, nbytes in files:
        if is_blob:
            only = name in these.blobs and name not in others.blobs
        else:
            only = these.names_media(name) and not others.names_media(name)
        if only:
            count += 1
            size += nbytes
    return count, size


def record_retention(
    cachedir: str = DEFAULT_CACHE_DIR,
    *,
    max_idle_seconds: float,
    extra_roots: Iterable[str | Path] | None = None,
) -> RecordRetention:
    """Measure what :func:`expire_records` would delete, and the files it frees.

    A dry run of :func:`expire_records` that also sizes the media and blob
    files that only the expired records name, and the files that only the
    dormant and retired columns of the history records that stay name.  It
    changes nothing on disk.  It unpickles every record, with the trust
    assumption of :func:`cache_reachability`.

    Args:
        cachedir: Root cache directory.
        max_idle_seconds: See :func:`expire_records`.
        extra_roots: Saved-result pickles whose references count as live.
    """
    _check_max_idle(max_idle_seconds)
    scans = _scan_both(cachedir, keep_values=True)
    unreadable = [line for scan in scans for line in scan.unreadable]
    records = [record for scan in scans for record in scan.records()]
    report = RecordRetention(max_idle_seconds=max_idle_seconds, records=tuple(records))

    base = _References()  # index entries, the sample cache, the extra roots
    for scan in scans:
        for key in scan.index_keys:
            _walk_references(scan.values.get(key), base, set())
    if (Path(cachedir) / _SAMPLE_CACHE).is_dir():
        _scan_cache(Path(cachedir) / _SAMPLE_CACHE, base, unreadable)
    for path in _extra_root_files(extra_roots, unreadable):
        try:
            with path.open("rb") as fh:
                _walk_references(_scan_load(fh), base, set())
        except Exception as exc:  # noqa: BLE001 - reported, nothing expires
            unreadable.append(f"{path}: cannot load ({type(exc).__name__}: {exc})")
    if unreadable:
        return dataclasses.replace(report, unreadable=tuple(unreadable))

    values = {(scan.cache, key): value for scan in scans for key, value in scan.values.items()}
    refs = {(r.cache, r.key): _record_refs(values.get((r.cache, r.key))) for r in records}

    def named_by(ids: Iterable, *, columns: bool = True) -> list[_References]:
        return [part for i in ids for part in (refs[i] if columns else refs[i][:1])]

    every = set(refs)
    expired = {(r.cache, r.key) for r in records if r.expired(max_idle_seconds)}
    superseded = {(r.cache, r.key) for r in records if not r.current}
    files = _cache_files(cachedir)
    expired_files, expired_bytes = _only_named_by(
        files, _merge(named_by(expired)), _merge([base, *named_by(every - expired)])
    )
    _, superseded_bytes = _only_named_by(
        files, _merge(named_by(superseded)), _merge([base, *named_by(every - superseded)])
    )
    kept = every - expired
    inactive_files, inactive_bytes = _only_named_by(
        files,
        _merge(refs[i][1] for i in kept),
        _merge([base, *named_by(kept, columns=False), *named_by(expired)]),
    )
    return dataclasses.replace(
        report,
        expired_files=expired_files,
        expired_bytes=expired_bytes,
        superseded_bytes=superseded_bytes,
        inactive_column_files=inactive_files,
        inactive_column_bytes=inactive_bytes,
    )


def expire_records(
    cachedir: str = DEFAULT_CACHE_DIR,
    *,
    max_idle_seconds: float,
    dry_run: bool = True,
) -> list[CacheRecord]:
    """Delete the history records and cached results that no current config reads.

    A config change (an input, a constant, the bench name; for cached results
    also a result variable) moves a bench to a new cache key.  The record under
    the old key stays, and so does every media and blob file it names, because
    :func:`clean_unreferenced` keeps every file a record names.  This deletes
    such a record when both hold:

    * nothing names it.  In ``history``, a series index entry names the key
      each series wrote last, so a record it names is the one the next run of
      that series reads, however long ago that run was: a bench that runs only
      on demand keeps its baseline.  In ``benchmark_inputs``, the entry under
      the bench name lists the keys of its last sweeps; and
    * no run wrote it for longer than *max_idle_seconds*.  Every run of an
      over_time bench writes its history record, so this protects a record
      that a config still in use reads, when two configs of one series run in
      turn and the index names only the last.

    The clock is the newest write in the same cache, not the wall clock, so a
    cache dir restored after a long pause loses nothing.  An entry that cannot
    be read expires nothing: it may be the one that names a record.

    A cached result is read on a cache hit without a write, so its store time
    can be old while it is in use.  Its loss only costs a new computation on
    the next run; a lost history record costs the baseline.  Choose
    *max_idle_seconds* longer than the longest gap between two runs of any
    config you want to keep.

    Run :func:`clean_unreferenced` afterwards to delete the files that only the
    expired records named, and run both with no bench in flight.
    :func:`record_retention` measures the same thing without a change.

    Args:
        cachedir: Root cache directory.
        max_idle_seconds: Idle time past which a record nothing names expires.
        dry_run: If True (the default), only return what would be deleted.

    Returns:
        The expired records (deleted unless *dry_run*).
    """
    _check_max_idle(max_idle_seconds)
    scans = _scan_both(cachedir, keep_values=False)
    unreadable = [line for scan in scans for line in scan.unreadable]
    if unreadable:
        _report_incomplete(BlobReachability(names=frozenset(), unreadable=tuple(unreadable)))
        return []
    expired = [r for scan in scans for r in scan.records() if r.expired(max_idle_seconds)]
    if not dry_run:
        for name in (_HISTORY_CACHE, _RESULTS_CACHE):
            keys = [r.key for r in expired if r.cache == name]
            if keys:
                with Cache(str(Path(cachedir) / name), disk=_ScanDisk) as cache:
                    for key in keys:
                        cache.delete(key)
    action = "Dry run: found" if dry_run else "Deleted"
    logger.info("%s %d expired cache records", action, len(expired))
    return expired
