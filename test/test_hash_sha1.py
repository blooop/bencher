"""hash_sha1 builds cache keys, so it must accept any string and keep old keys stable."""

import hashlib

import pytest

import bencher as bn
from bencher.utils import hash_sha1


def test_ascii_hash_is_unchanged() -> None:
    # Pinned values: a change here invalidates every existing on-disk cache key.
    assert hash_sha1("abc") == "a9993e364706816aba3e25717850c26c9cd0d89d"
    assert hash_sha1(("x", 1.5, None)) == "5aed6b200d2e4453b3af2f2f4831588ecce7dc6e"


@pytest.mark.parametrize("value", ["°C", "µs", "café", ("café", 1), "温度"])
def test_non_ascii_value_hashes_as_utf8(value) -> None:
    expected = hashlib.sha1(str(value).encode("utf-8"), usedforsecurity=False).hexdigest()
    assert hash_sha1(value) == expected


def test_non_ascii_values_give_distinct_hashes() -> None:
    assert hash_sha1("café") != hash_sha1("cafe")
    assert hash_sha1("°C") != hash_sha1("°F")


def test_lone_surrogate_hashes() -> None:
    # On POSIX, os.listdir/os.fsdecode turn the undecodable filename byte 0xff into
    # the lone surrogate U+DCFF. Build it directly so the test runs on every platform.
    name = "run_\udcff.csv"
    expected = hashlib.sha1(name.encode("utf-8", "surrogatepass"), usedforsecurity=False)
    assert hash_sha1(name) == expected.hexdigest()
    # A lossy encoder would map the surrogate to U+FFFD and share this file's cache key.
    assert hash_sha1(name) != hash_sha1("run_\ufffd.csv")
    assert hash_sha1(name) != hash_sha1("run_?.csv")


class NonAsciiSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=2, units="°")
    drink = bn.StringSweep(["café", "tea"])
    temp = bn.ResultFloat(units="°C")

    def benchmark(self):
        self.temp = self.x + len(self.drink)


def test_plot_sweep_with_non_ascii_units_and_values() -> None:
    bench = NonAsciiSweep().to_bench(bn.BenchRunCfg(cache_results=False, auto_plot=False))
    res = bench.plot_sweep("non_ascii")
    ds = res.ds
    assert ds["temp"].sizes["drink"] == 2
    bench.close()
