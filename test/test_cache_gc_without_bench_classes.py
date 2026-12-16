"""Cache GC works on a cache dir whose bench classes do not import.

A CI job often saves a cache dir, restores it on a fresh machine, and cleans it
there before the next save. That machine may not have the module that defined
the bench classes on its import path. The stored records pickle instances of
those classes (the worker config in ``benchmark_inputs``, user enum values in a
history coordinate), so a plain unpickle fails, the scan marks the root as
unreadable, and GC deletes nothing: the cache dir grows on every run.

The other half is media. The history names the media files of the events it
keeps, by an absolute path from the machine that ran the bench. A media file a
kept event names must stay, even when the sample cache does not hold its job
key and the cache dir now sits at another absolute path.
"""

from __future__ import annotations

import importlib
import sys
import textwrap
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import numpy as np
import pytest
import xarray as xr
from diskcache import Cache

from bencher.cache_management import (
    blob_reachability,
    cache_reachability,
    clean_orphaned_blobs,
    clean_orphaned_media,
    clean_unreferenced,
)

if TYPE_CHECKING:
    from pathlib import Path

_BENCH_MODULE = """
from enum import auto

import numpy as np
import pandas as pd
from PIL import Image

import bencher as bn
from bencher.variables.parametrised_sweep import ParametrizedSweep
from strenum import StrEnum


class Shape(StrEnum):
    box = auto()
    ball = auto()


class GcBench(ParametrizedSweep):
    shape = bn.EnumSweep(Shape)
    picture = bn.ResultImage()
    table = bn.ResultDataSet()
    value = bn.ResultFloat("u")

    def benchmark(self):
        path = bn.gen_image_path("picture")
        Image.fromarray(np.zeros((4, 4, 3), dtype="uint8")).save(path)
        self.picture = path
        self.table = bn.ResultDataSet(pd.DataFrame({"shape": [str(self.shape)]}))
        self.value = 1.0
"""

_MODULE_NAME = "gc_bench_module_that_goes_away"


def _run_bench_then_lose_its_module(tmp_path: Path, monkeypatch, runs: int) -> Path:
    """Run an over_time bench from a throwaway module, then make it unimportable."""
    import bencher as bn

    src = tmp_path / "src"
    src.mkdir()
    (src / f"{_MODULE_NAME}.py").write_text(textwrap.dedent(_BENCH_MODULE))
    monkeypatch.syspath_prepend(str(src))
    importlib.invalidate_caches()
    module = importlib.import_module(_MODULE_NAME)

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    start = datetime(2026, 1, 1)
    for run in range(runs):
        run_cfg = bn.BenchRunCfg(
            over_time=True, max_time_events=2, auto_plot=False, cache_results=True
        )
        bench = module.GcBench().to_bench(run_cfg)
        bench.plot_sweep(
            "gc",
            input_vars=["shape"],
            result_vars=["picture", "table", "value"],
            run_cfg=run_cfg,
            time_src=start + timedelta(hours=run),
        )
        bench.close()

    # The machine that cleans the cache dir does not have the module. The file
    # stays on disk (coverage reads it at the end), but off the import path.
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(src)])
    monkeypatch.delitem(sys.modules, _MODULE_NAME)
    importlib.invalidate_caches()
    with pytest.raises(ImportError):
        importlib.import_module(_MODULE_NAME)
    return work / "cachedir"


def _files(folder: Path) -> set[Path]:
    return {p for p in folder.rglob("*") if p.is_file()} if folder.is_dir() else set()


def _leave_files_an_old_run_left(cachedir: Path) -> tuple[Path, Path]:
    """Files no record names, as an older bencher left them after a trim."""
    stray_media = cachedir / "img" / "picture" / "deadbeefjobkey" / "picture.png"
    stray_media.parent.mkdir(parents=True)
    stray_media.write_bytes(b"old event image")
    stray_blob = cachedir / "blobs" / ("f" * 64 + ".pkl")
    stray_blob.write_bytes(b"old event table")
    return stray_media, stray_blob


def test_blob_gc_collects_when_the_bench_classes_do_not_import(tmp_path, monkeypatch):
    cachedir = _run_bench_then_lose_its_module(tmp_path, monkeypatch, runs=2)
    _, stray_blob = _leave_files_an_old_run_left(cachedir)
    live_blobs = _files(cachedir / "blobs") - {stray_blob}
    assert live_blobs

    reach = blob_reachability(str(cachedir))
    assert reach.complete, reach.unreadable

    orphans, _ = clean_orphaned_blobs(str(cachedir), dry_run=False)

    assert orphans == [str(stray_blob)]
    assert _files(cachedir / "blobs") == live_blobs


def test_clean_unreferenced_keeps_what_the_history_names_without_the_bench_classes(
    tmp_path, monkeypatch
):
    cachedir = _run_bench_then_lose_its_module(tmp_path, monkeypatch, runs=3)
    stray_media, stray_blob = _leave_files_an_old_run_left(cachedir)
    live_media = _files(cachedir / "img") - {stray_media}
    live_blobs = _files(cachedir / "blobs") - {stray_blob}
    # One file per shape: a run with the same inputs writes over its job key's file.
    assert len(live_media) == 2

    orphans, freed = clean_unreferenced(str(cachedir), dry_run=False)

    assert sorted(orphans) == sorted([str(stray_media), str(stray_blob)])
    assert freed == len(b"old event image") + len(b"old event table")
    assert _files(cachedir / "img") == live_media
    assert _files(cachedir / "blobs") == live_blobs


def test_clean_unreferenced_dry_run_is_the_default(tmp_path, monkeypatch):
    cachedir = _run_bench_then_lose_its_module(tmp_path, monkeypatch, runs=1)
    stray_media, stray_blob = _leave_files_an_old_run_left(cachedir)

    orphans, _ = clean_unreferenced(str(cachedir))

    assert sorted(orphans) == sorted([str(stray_media), str(stray_blob)])
    assert stray_media.exists()
    assert stray_blob.exists()


# --- Unit level: hand-built roots -------------------------------------------------


def _history(cachedir: Path, cells: list[str]) -> None:
    dataset = xr.Dataset(
        {"picture": (("over_time",), np.array(cells, dtype=object))},
        coords={"over_time": list(range(len(cells)))},
    )
    with Cache(str(cachedir / "history")) as cache:
        cache["key"] = {"format": 1, "dataset": dataset, "columns": {}, "retired": {}}


def _media(cachedir: Path, rel: str, content: bytes = b"x" * 10) -> Path:
    path = cachedir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_a_media_file_the_history_names_stays_after_the_cachedir_moves(tmp_path):
    """The history holds the absolute path of the machine that ran the bench.
    The match is on the part from the media folder down, so the file stays
    here; ``clean_orphaned_media`` keys on the sample cache and would delete it."""
    cachedir = tmp_path / "cachedir"
    kept = _media(cachedir, "img/picture/key1/picture.png")
    dropped = _media(cachedir, "img/picture/key2/picture.png")
    _history(cachedir, ["/some/other/machine/cachedir/img/picture/key1/picture.png"])

    sample_keyed, _ = clean_orphaned_media(str(cachedir), dry_run=True)
    assert sorted(sample_keyed) == sorted([str(kept.parent), str(dropped.parent)])

    orphans, _ = clean_unreferenced(str(cachedir), dry_run=False)

    assert orphans == [str(dropped)]
    assert kept.exists()
    assert not dropped.exists()


def test_a_media_file_the_sample_cache_names_stays(tmp_path):
    """A sample-cache hit hands back the worker's path, so that file is live."""
    cachedir = tmp_path / "cachedir"
    kept = _media(cachedir, "vid/clip/key1/clip.mp4")
    _history(cachedir, [])
    with Cache(str(cachedir / "sample_cache")) as cache:
        cache["key1"] = {"clip": str(tmp_path / "elsewhere/cachedir/vid/clip/key1/clip.mp4")}

    assert clean_unreferenced(str(cachedir), dry_run=False) == ([], 0)
    assert kept.exists()


def test_files_that_are_not_media_stay(tmp_path):
    """Only media extensions are candidates: a viewer page or a partial write stays."""
    cachedir = tmp_path / "cachedir"
    _history(cachedir, [])
    page = _media(cachedir, "rrd/run/key1/index.html")
    partial = _media(cachedir, "vid/clip/key1/clip.mp4.tmp")
    dropped = _media(cachedir, "rrd/run/key1/run.rrd")

    orphans, _ = clean_unreferenced(str(cachedir), dry_run=False)

    assert orphans == [str(dropped)]
    assert page.exists()
    assert partial.exists()


def test_an_unreadable_root_deletes_no_media_and_no_blob(tmp_path):
    cachedir = tmp_path / "cachedir"
    media = _media(cachedir, "img/picture/key1/picture.png")
    blob = _media(cachedir, "blobs/" + "a" * 64 + ".pkl")
    with Cache(str(cachedir / "history")) as cache:
        cache["key"] = {"payload": b"x" * 200_000}
    for val in (cachedir / "history").rglob("*.val"):
        val.write_bytes(b"not a pickle")

    reach = cache_reachability(str(cachedir))
    assert not reach.complete

    assert clean_unreferenced(str(cachedir), dry_run=False) == ([], 0)
    assert media.exists()
    assert blob.exists()


class _GoesAway:
    """A class that will not import when the scan runs."""

    def __init__(self, path: str):
        self.path = path
        self.nested = {"paths": [path]}


def test_the_stub_keeps_the_state_of_a_class_that_does_not_import(tmp_path, monkeypatch):
    """The scan reaches a path held only inside an object of a missing class."""
    cachedir = tmp_path / "cachedir"
    kept = _media(cachedir, "generic/data/key1/data.dat")
    dropped = _media(cachedir, "generic/data/key2/data.dat")
    with Cache(str(cachedir / "history")) as cache:
        cache["key"] = _GoesAway(str(kept))
    with Cache(str(cachedir / "benchmark_inputs")) as cache:
        cache["key"] = [_GoesAway("/x/cachedir/blobs/" + "b" * 64 + ".nc")]
    # Unpickling now looks up a name that does not exist.
    monkeypatch.delattr(sys.modules[__name__], "_GoesAway")
    with Cache(str(cachedir / "history")) as cache, pytest.raises(AttributeError):
        cache["key"]

    reach = cache_reachability(str(cachedir))

    assert reach.complete, reach.unreadable
    assert "generic/data/key1/data.dat" in reach.media
    assert "b" * 64 + ".nc" in reach.blobs
    orphans, _ = clean_unreferenced(str(cachedir), dry_run=False)
    assert orphans == [str(dropped)]
