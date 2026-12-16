"""Retention of over_time history records that no current run writes.

The history cache keys a record by the bench inputs and constants. A change to
an input, a constant or the bench name gives a new key, and the record under the
old key stays. The reachability GC keeps every file a record names, so the media
and blobs of the old record stay too, for ever.

The series index (``__history_last_seen__:<series>``) names the key each series
wrote last, and diskcache stamps every write with a store time. A record that no
index entry names, and that no run wrote for a long time, is an old record. A
record that an index entry names is the one its series reads next, so it stays
however old it is.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np
import pytest
import xarray as xr
from diskcache import Cache
from PIL import Image

import bencher as bn
from bencher.cache_management import (
    clean_unreferenced,
    expire_records,
    record_retention,
)
from bencher.history import last_seen_key

if TYPE_CHECKING:
    from pathlib import Path

DAY = 24 * 3600.0


def _media(cachedir: Path, rel: str, size: int = 10) -> Path:
    path = cachedir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _record(cells: list[str], columns: dict | None = None, retired: dict | None = None) -> dict:
    dataset = xr.Dataset(
        {"picture": (("over_time",), np.array(cells, dtype=object))},
        coords={"over_time": list(range(len(cells)))},
    )
    return {"format": 1, "dataset": dataset, "columns": columns or {}, "retired": retired or {}}


def _age(cachedir: Path, cache_name: str, key: str | tuple, days: float) -> None:
    """Move the diskcache store time of *key* back by *days*."""
    with Cache(str(cachedir / cache_name)) as cache:
        db_key, raw = cache.disk.put(key)
    con = sqlite3.connect(cachedir / cache_name / "cache.db")
    with con:
        changed = con.execute(
            "UPDATE Cache SET store_time = store_time - ? WHERE key = ? AND raw = ?",
            (days * DAY, db_key, raw),
        ).rowcount
    con.close()
    assert changed == 1, key


def _counts(report, cache: str) -> tuple[int, int]:
    """(current, superseded) records of one cache."""
    mine = [r for r in report.records if r.cache == cache]
    current = sum(1 for r in mine if r.current)
    return current, len(mine) - current


def _two_configs(cachedir: Path) -> dict[str, Path]:
    """One series moved from key ``old`` to key ``new``; each names its own file
    and both name a shared one."""
    files = {
        "old": _media(cachedir, "img/picture/k_old/picture.png", 100),
        "new": _media(cachedir, "img/picture/k_new/picture.png", 10),
        "shared": _media(cachedir, "img/picture/k_shared/picture.png", 1),
    }
    with Cache(str(cachedir / "history")) as cache:
        cache["old"] = _record([str(files["old"]), str(files["shared"])])
        cache["new"] = _record([str(files["new"]), str(files["shared"])])
        cache[last_seen_key("bench:tag")] = {"key": "new", "summary": None, "events": 2}
    return files


def test_a_superseded_record_that_no_run_wrote_for_long_expires(tmp_path):
    cachedir = tmp_path / "cachedir"
    files = _two_configs(cachedir)
    _age(cachedir, "history", "old", days=40)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert report.complete, report.unreadable
    assert [r.key for r in report.expired] == ["old"]
    assert report.expired[0].idle_seconds == pytest.approx(40 * DAY, abs=60)
    # Only the file the old record alone names: the shared file stays live.
    assert (report.expired_files, report.expired_bytes) == (1, 100)
    assert _counts(report, "history") == (1, 1)
    assert files["old"].exists()


def test_a_superseded_record_written_recently_stays(tmp_path):
    """Two configs of one series that run in turn: the index names only the
    last one, but the other is still in use."""
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    _age(cachedir, "history", "old", days=1)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert report.expired == ()
    assert _counts(report, "history") == (1, 1)
    # The bytes it would free at any idle time, for the measurement.
    assert report.superseded_bytes == 100


def test_a_record_the_index_names_never_expires(tmp_path):
    """A bench that has not run for months (a manual one) still reads it next."""
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    with Cache(str(cachedir / "history")) as cache:
        cache["other"] = _record([])
        cache[last_seen_key("other:tag")] = {"key": "other", "summary": None, "events": 0}
    _age(cachedir, "history", "new", days=400)
    _age(cachedir, "history", last_seen_key("bench:tag"), days=400)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert "new" not in [r.key for r in report.expired]


def test_idle_time_counts_from_the_newest_write_in_the_cache(tmp_path):
    """A cache dir restored after a long pause loses nothing: the clock is the
    cache's own newest write, not the wall clock."""
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    for key in ("old", "new", last_seen_key("bench:tag")):
        _age(cachedir, "history", key, days=100)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert report.expired == ()


def test_namespaced_records_use_the_index_of_their_namespace(tmp_path):
    cachedir = tmp_path / "cachedir"
    with Cache(str(cachedir / "history")) as cache:
        cache[("m1", "rec")] = _record([])
        cache[("m1", last_seen_key("s"))] = {"key": "rec", "summary": None, "events": 0}
        # Same inner key in another namespace, with no index entry there.
        cache[("m2", "rec")] = _record([])
        cache["fresh"] = _record([])
    _age(cachedir, "history", ("m1", "rec"), days=90)
    _age(cachedir, "history", ("m2", "rec"), days=90)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert [r.key for r in report.expired] == [("m2", "rec")]


def test_files_only_dormant_or_retired_columns_name_are_measured(tmp_path):
    """Measured, not deleted: the record stays, so its columns stay."""
    cachedir = tmp_path / "cachedir"
    live = _media(cachedir, "img/picture/k1/picture.png", 1)
    dormant = _media(cachedir, "img/gone/k1/gone.png", 20)
    retired = _media(cachedir, "img/old_meaning/k1/old.png", 300)
    record = _record([str(live)])
    record["dataset"]["gone"] = ("over_time",), np.array([str(dormant)], dtype=object)
    record["dataset"]["picture__r1"] = ("over_time",), np.array([str(retired)], dtype=object)
    record["columns"] = {"picture": {"dormant": False}, "gone": {"dormant": True}}
    record["retired"] = {"picture__r1": {"retired_from": "picture"}}
    with Cache(str(cachedir / "history")) as cache:
        cache["rec"] = record
        cache[last_seen_key("s")] = {"key": "rec", "summary": None, "events": 1}

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert (report.inactive_column_files, report.inactive_column_bytes) == (2, 320)
    assert report.expired == ()


def test_a_cached_result_nothing_names_expires_with_its_files(tmp_path):
    """A result entry for an old config names its files too; the entry under
    the bench name lists only the keys of the last sweeps."""
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    old_blob = _media(cachedir, "blobs/" + "a" * 64 + ".pkl", 7)
    new_blob = _media(cachedir, "blobs/" + "b" * 64 + ".pkl", 3)
    with Cache(str(cachedir / "benchmark_inputs")) as cache:
        cache["hash_old"] = {"cell": str(old_blob)}
        cache["hash_new"] = {"cell": str(new_blob)}
        cache["bench"] = ["hash_new"]
    _age(cachedir, "benchmark_inputs", "hash_old", days=40)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)

    assert _counts(report, "benchmark_inputs") == (1, 1)
    assert [(r.cache, r.key) for r in report.expired] == [("benchmark_inputs", "hash_old")]
    assert (report.expired_files, report.expired_bytes) == (1, 7)
    assert "benchmark_inputs: 2 records, 1 superseded" in report.summary_line()

    expire_records(str(cachedir), max_idle_seconds=30 * DAY, dry_run=False)
    assert clean_unreferenced(str(cachedir), dry_run=False) == ([str(old_blob)], 7)
    with Cache(str(cachedir / "benchmark_inputs")) as cache:
        assert sorted(cache) == ["bench", "hash_new"]


def test_an_unreadable_index_entry_expires_nothing(tmp_path):
    """Without every index entry, a record that looks superseded may be current."""
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    with Cache(str(cachedir / "history")) as cache:
        cache[last_seen_key("big")] = {"key": "new", "pad": b"x" * 200_000}
    for val in (cachedir / "history").rglob("*.val"):
        val.write_bytes(b"not a pickle")
    _age(cachedir, "history", "old", days=40)

    report = record_retention(str(cachedir), max_idle_seconds=30 * DAY)
    assert not report.complete
    assert report.expired == ()
    assert expire_records(str(cachedir), max_idle_seconds=30 * DAY, dry_run=False) == []
    with Cache(str(cachedir / "history")) as cache:
        assert "old" in cache


def test_expire_is_a_dry_run_by_default(tmp_path):
    cachedir = tmp_path / "cachedir"
    _two_configs(cachedir)
    _age(cachedir, "history", "old", days=40)

    expired = expire_records(str(cachedir), max_idle_seconds=30 * DAY)

    assert [r.key for r in expired] == ["old"]
    with Cache(str(cachedir / "history")) as cache:
        assert "old" in cache


def test_expire_then_gc_drops_only_the_old_record_and_its_own_files(tmp_path):
    cachedir = tmp_path / "cachedir"
    files = _two_configs(cachedir)
    _age(cachedir, "history", "old", days=40)

    expired = expire_records(str(cachedir), max_idle_seconds=30 * DAY, dry_run=False)
    orphans, freed = clean_unreferenced(str(cachedir), dry_run=False)

    assert [r.key for r in expired] == ["old"]
    assert orphans == [str(files["old"])]
    assert freed == 100
    assert files["new"].exists()
    assert files["shared"].exists()
    with Cache(str(cachedir / "history")) as cache:
        assert "old" not in cache
        assert "new" in cache
        assert last_seen_key("bench:tag") in cache


def test_max_idle_must_be_positive(tmp_path):
    with pytest.raises(ValueError, match="max_idle_seconds"):
        record_retention(str(tmp_path), max_idle_seconds=0)
    with pytest.raises(ValueError, match="max_idle_seconds"):
        expire_records(str(tmp_path), max_idle_seconds=-1)


def test_no_history_cache_is_an_empty_report(tmp_path):
    report = record_retention(str(tmp_path / "cachedir"), max_idle_seconds=DAY)
    assert report.complete
    assert report.records == ()
    assert "0 records" in report.summary_line()


# --- End to end: a real bench whose input set changes ----------------------------


class Pictures(bn.ParametrizedSweep):
    """Writes one small picture per sample."""

    side = bn.IntSweep(default=2, bounds=(2, 3))
    colour = bn.IntSweep(default=0, bounds=(0, 1))
    picture = bn.ResultImage()

    def benchmark(self):
        path = bn.gen_image_path("picture")
        Image.fromarray(np.full((self.side, self.side, 3), self.colour * 100, dtype="uint8")).save(
            path
        )
        self.picture = path


def test_a_real_constant_change_leaves_a_record_that_expires(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def run(colour: int, hour: int) -> None:
        run_cfg = bn.BenchRunCfg(over_time=True, max_time_events=2, auto_plot=False)
        bench = Pictures().to_bench(run_cfg)
        bench.plot_sweep(
            "pictures",
            input_vars=["side"],
            const_vars={"colour": colour},
            result_vars=["picture"],
            run_cfg=run_cfg,
            time_src=datetime(2026, 1, 1, hour),
        )
        bench.close()

    # A new constant value is a new history key, and new pictures.
    run(1, 0)
    run(0, 1)
    cachedir = tmp_path / "cachedir"
    with Cache(str(cachedir / "history")) as cache:
        keys = [k for k in cache if not str(k).startswith("__history_last_seen__")]
    assert len(keys) == 2
    before = record_retention(str(cachedir), max_idle_seconds=30 * DAY)
    assert _counts(before, "history") == (1, 1)
    # The result cache keeps an entry per config too, written on every run.
    assert _counts(before, "benchmark_inputs") == (1, 1)
    assert before.expired == ()
    assert before.superseded_bytes > 0
    for record in before.records:
        if not record.current:
            _age(cachedir, record.cache, record.key, days=40)

    aged = record_retention(str(cachedir), max_idle_seconds=30 * DAY)
    expired = expire_records(str(cachedir), max_idle_seconds=30 * DAY, dry_run=False)
    orphans, freed = clean_unreferenced(str(cachedir), dry_run=False)

    assert len(expired) == 2
    # The old constant's two pictures, one per side; the measurement said so.
    assert len(orphans) == 2
    assert all("/img/picture/" in path for path in orphans)
    assert (aged.expired_files, aged.expired_bytes) == (2, freed)
    # The current config still reads its history: the next run has two events.
    run(0, 2)
    with Cache(str(cachedir / "history")) as cache:
        (current,) = [k for k in cache if not str(k).startswith("__history_last_seen__")]
        assert cache[current]["dataset"].sizes["over_time"] == 2
