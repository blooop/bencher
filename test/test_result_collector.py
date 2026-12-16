"""Tests for ResultCollector extracted from Bench."""

import inspect
import shutil
import tempfile
import unittest
import uuid
import warnings
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import xarray as xr
from hypothesis import given, settings, strategies as st

import bencher as bn
from bencher.bench_cfg import BenchCfg
from bencher.example.benchmark_data import ExampleBenchCfg
from bencher.result_collector import ResultCollector, set_xarray_multidim
from bencher.variables.time import TimeSnapshot
from test.helpers import run_cfg_with


class TestResultCollector(unittest.TestCase):
    """Tests for ResultCollector extracted from Bench."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def test_init_default_cache_size(self):
        """Test default cache size is set."""
        collector = ResultCollector()
        assert collector.cache_size == int(100000000000.0)

    def test_init_custom_cache_size(self):
        """Test custom cache size is set."""
        collector = ResultCollector(cache_size=int(50e9))
        assert collector.cache_size == int(50000000000.0)

    def test_setup_dataset_creates_bench_result(self):
        """Test xarray dataset has correct structure."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=2,
        )

        bench_res, _, dims_name, total_jobs = self.collector.setup_dataset(
            bench_cfg, datetime(2024, 1, 1)
        )

        assert bench_res is not None
        assert bench_res.ds is not None
        assert "theta" in dims_name
        assert "repeat" in dims_name
        assert total_jobs > 0

    def test_setup_dataset_result_vars_scalar(self):
        """Test ResultFloat creates float data_vars."""
        instance = ExampleBenchCfg()
        instance.param.theta.samples = 3

        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
        )

        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        assert "out_sin" in bench_res.ds.data_vars
        assert bench_res.ds["out_sin"].dtype == np.float64

    def test_define_extra_vars_repeat(self):
        """Test repeat meta variable creation."""
        bench_cfg = BenchCfg(
            input_vars=[],
            result_vars=[],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=5,
            over_time=False,
        )

        extra_vars = self.collector.define_extra_vars(bench_cfg, 5, datetime(2024, 1, 1))

        assert len(extra_vars) == 1
        assert extra_vars[0].name == "repeat"
        assert len(extra_vars[0].values()) == 5

    def test_define_extra_vars_time_snapshot(self):
        """Test TimeSnapshot creation for datetime."""
        bench_cfg = BenchCfg(
            input_vars=[],
            result_vars=[],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
            over_time=True,
        )

        extra_vars = self.collector.define_extra_vars(bench_cfg, 1, datetime(2024, 1, 1))

        assert len(extra_vars) == 2
        assert extra_vars[1].name == "over_time"

    def test_define_extra_vars_time_event(self):
        """Test TimeEvent creation for string."""
        bench_cfg = BenchCfg(
            input_vars=[],
            result_vars=[],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
            over_time=True,
        )

        extra_vars = self.collector.define_extra_vars(bench_cfg, 1, "event_123")

        assert len(extra_vars) == 2
        assert extra_vars[1].name == "over_time"

    def _over_time_dataset(self, time_src):
        """Build an over_time dataset from a time source, and return it."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
            over_time=True,
        )
        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, time_src)
        return bench_res.ds

    def test_over_time_coord_naive_datetime_is_datetime64(self):
        """A naive time_src gives a real datetime64 over_time coordinate."""
        ds = self._over_time_dataset(datetime(2024, 1, 1))
        assert np.issubdtype(ds["over_time"].dtype, np.datetime64)

    def test_over_time_coord_aware_datetime_is_object(self):
        """A tz-aware time_src degrades over_time to an object coordinate.

        xarray has no datetime64 representation for a tz-aware timestamp, so
        the coordinate falls back to object. That degradation is deliberate,
        not an oversight: see TestOverTimeDtypeGuard in
        test/test_history_reconciliation.py before changing it.
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            ds = self._over_time_dataset(datetime(2024, 1, 1, tzinfo=UTC))
        assert ds["over_time"].dtype == object

    def _aware_over_time_warning(self):
        """Run the over_time integration point with an aware time_src, return its warning."""
        bench_cfg = BenchCfg(
            input_vars=[],
            result_vars=[],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
            over_time=True,
        )
        with self.assertWarns(UserWarning) as caught:
            self.collector.define_extra_vars(bench_cfg, 1, datetime(2024, 1, 1, tzinfo=UTC))
        return str(caught.warning)

    def test_time_snapshot_warns_on_aware_datetime(self):
        """A tz-aware datetime warns, naming the coordinate dtype it degrades to."""
        with self.assertWarns(UserWarning) as caught:
            TimeSnapshot(datetime(2024, 1, 1, tzinfo=UTC))
        message = str(caught.warning)
        assert "timezone-aware" in message
        assert "object" in message

    def test_plain_input_var_warning_does_not_claim_history_loss(self):
        """An aware TimeSnapshot that is not the history axis must not claim history loss.

        TimeSnapshot is a supported input-var type in its own right -- PltCntCfg
        classifies it as a float axis and sets has_time from input_vars alone --
        and history is loaded and reconciled only under over_time=True. The
        object coordinate is real either way; the discarded-history consequence
        is not, so claiming it here is a false alarm for a sweep that has no
        history to lose.
        """
        with self.assertWarns(UserWarning) as caught:
            TimeSnapshot(datetime(2024, 1, 1, tzinfo=UTC))
        message = str(caught.warning)
        assert "object" in message
        assert "history" not in message

    def test_over_time_snapshot_warning_names_the_history_loss(self):
        """The over_time axis is the one place history is at stake, so that is where it is said."""
        message = self._aware_over_time_warning()
        assert "timezone-aware" in message
        assert "object" in message
        assert "history" in message

    def test_time_snapshot_warning_does_not_prescribe_switching_to_naive(self):
        """The warning must not tell an aware-history caller to do the destructive thing.

        Always-aware history is object dtype throughout and merges fine; the one
        naive run that "fixes" the warning is what trips the guard. See
        TestOverTimeDtypeGuard in test/test_history_reconciliation.py for both
        transitions.
        """
        message = self._aware_over_time_warning()
        assert "either direction" in message
        assert "Pass a naive datetime" not in message

    def test_time_snapshot_does_not_warn_on_naive_datetime(self):
        """The ordinary naive case stays quiet."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            TimeSnapshot(datetime(2024, 1, 1))
        assert [w for w in caught if issubclass(w.category, UserWarning)] == []

    def _assert_tz_warning_at(self, caught, expected_line):
        """Assert the one tz warning blames this file's expected_line, not a bencher frame."""
        tz = [w for w in caught if "timezone-aware" in str(w.message)]
        assert len(tz) == 1, "one bad time_src must produce exactly one warning"
        assert Path(tz[0].filename).resolve() == Path(__file__).resolve()
        assert tz[0].lineno == expected_line

    def test_aware_time_src_warning_is_attributed_to_the_users_call(self):
        """The warning names the caller's plot_sweep line, not a file under bencher/.

        TimeSnapshot is built about five frames below the public API, so a fixed
        stacklevel pins the warning to bencher's own source: the user cannot find
        the time_src they have to change, ``once`` de-duplicates every sweep in
        the process against that one internal line, and a ``module=`` filter has
        to name bencher rather than the caller.
        """
        bench = bn.Bench("tz-attribution", ExampleBenchCfg())
        run_cfg = run_cfg_with(1, over_time=True)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            expected_line = inspect.currentframe().f_lineno + 1
            bench.plot_sweep(
                input_vars=[ExampleBenchCfg.param.theta],
                result_vars=[ExampleBenchCfg.param.out_sin],
                run_cfg=run_cfg,
                time_src=datetime(2024, 1, 1, tzinfo=UTC),
            )
        self._assert_tz_warning_at(caught, expected_line)

    def test_direct_time_snapshot_warning_is_attributed_to_the_caller(self):
        """Constructing TimeSnapshot directly still points at the construction site."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            expected_line = inspect.currentframe().f_lineno + 1
            TimeSnapshot(datetime(2024, 1, 1, tzinfo=UTC))
        self._assert_tz_warning_at(caught, expected_line)

    def test_report_results_no_print(self):
        """Test report_results with printing disabled."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=1,
        )

        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        # Should not raise any errors
        self.collector.report_results(bench_res, print_xarray=False, print_pandas=False)

    # Hypothesis property-based tests
    @settings(deadline=10000)
    @given(
        repeats=st.integers(min_value=1, max_value=5),
        over_time=st.booleans(),
    )
    def test_define_extra_vars_combinations(self, repeats, over_time):
        """Property: extra vars created correctly for all combinations."""
        bench_cfg = BenchCfg(
            input_vars=[],
            result_vars=[],
            const_vars=[],
            bench_name="test",
            title="test",
            repeats=repeats,
            over_time=over_time,
        )

        extra_vars = self.collector.define_extra_vars(bench_cfg, repeats, datetime(2024, 1, 1))

        # Always has repeat
        assert len(extra_vars) >= 1
        assert extra_vars[0].name == "repeat"

        # Has time if over_time
        if over_time:
            assert len(extra_vars) == 2
            assert extra_vars[1].name == "over_time"
        else:
            assert len(extra_vars) == 1


class TestCacheReuse(unittest.TestCase):
    """Tests for reusing diskcache.Cache instances across calls."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def test_benchmark_cache_reused_across_cache_results_calls(self):
        """The same Cache instance should be returned on repeated access."""
        cache1 = self.collector.get_benchmark_cache()
        cache2 = self.collector.get_benchmark_cache()
        assert cache1 is cache2

    def test_history_cache_reused_across_calls(self):
        """The same history Cache instance should be returned on repeated access."""
        cache1 = self.collector.get_history_cache()
        cache2 = self.collector.get_history_cache()
        assert cache1 is cache2

    def test_benchmark_and_history_caches_are_distinct(self):
        """Benchmark and history caches should be different instances."""
        bc = self.collector.get_benchmark_cache()
        hc = self.collector.get_history_cache()
        assert bc is not hc

    def test_close_caches_allows_reopen(self):
        """After close_caches(), new instances should be created on next access."""
        cache1 = self.collector.get_benchmark_cache()
        self.collector.close_caches()
        cache2 = self.collector.get_benchmark_cache()
        assert cache1 is not cache2

    def test_close_caches_idempotent(self):
        """Calling close_caches() multiple times should not raise."""
        self.collector.close_caches()
        self.collector.close_caches()

    def test_cache_results_uses_persistent_cache(self):
        """cache_results should use the persistent benchmark cache, not open a new one."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_reuse",
            title="test",
            repeats=1,
        )
        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        hashes = []
        self.collector.cache_results(bench_res, "hash-a", hashes)
        self.collector.cache_results(bench_res, "hash-b", hashes)

        # Both writes should have gone to the same cache instance
        cache = self.collector.get_benchmark_cache()
        assert "hash-a" in cache
        assert "hash-b" in cache

    def test_sequential_plot_sweep_calls_reuse_cache(self):
        """Multiple sequential cache operations should reuse the same Cache instance.

        This is the core regression test: verify identical cache behavior
        across multiple sequential operations (simulating plot_sweep() calls).
        """
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_sequential",
            title="test",
            repeats=1,
        )

        all_hashes = []
        for i in range(3):
            bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))
            self.collector.cache_results(bench_res, f"seq-hash-{i}", all_hashes)

        assert all_hashes == ["seq-hash-0", "seq-hash-1", "seq-hash-2"]

        # All results retrievable from the single persistent cache
        cache = self.collector.get_benchmark_cache()
        for i in range(3):
            assert f"seq-hash-{i}" in cache


class TestCacheOperations(unittest.TestCase):
    """Tests for cache_results and load_history_cache."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)
        # Use temp directories for cache to avoid polluting real cache
        self.temp_dir = tempfile.mkdtemp()
        self.original_cache_dir = "cachedir/benchmark_inputs"
        self.original_history_dir = "cachedir/history"

    def tearDown(self):
        # Clean up temp directory
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_cache_results_appends_hash_to_list(self):
        """cache_results should append hash to the provided list."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_cache_append",
            title="test",
            repeats=1,
        )

        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        # Start with empty list
        bench_cfg_hashes = []

        # Cache first result
        self.collector.cache_results(bench_res, "hash-1", bench_cfg_hashes)
        assert bench_cfg_hashes == ["hash-1"]

        # Cache second result - should append, not replace
        self.collector.cache_results(bench_res, "hash-2", bench_cfg_hashes)
        assert bench_cfg_hashes == ["hash-1", "hash-2"]

    def test_cache_results_preserves_object_index_in_memory(self):
        """cache_results should restore object_index after caching."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_cache_object_index",
            title="test",
            repeats=1,
        )

        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        # Set object_index to something non-empty
        bench_res.object_index = ["obj-1", "obj-2"]

        bench_cfg_hashes = []
        self.collector.cache_results(bench_res, "hash-1", bench_cfg_hashes)

        # object_index should be restored in memory
        assert bench_res.object_index == ["obj-1", "obj-2"]

    def test_load_history_cache_no_existing_history(self):
        """load_history_cache should return dataset unchanged when no history exists."""
        # Create a simple dataset
        dataset = xr.Dataset({"var": (["x"], [1, 2, 3])})

        # Use a truly unique hash that won't exist in any cache
        unique_hash = f"nonexistent-hash-{uuid.uuid4()}"
        result = self.collector.load_history_cache(dataset, unique_hash, False)

        # Should return the same dataset (no concat)
        assert result.equals(dataset)

    def test_load_history_cache_clear_history_flag(self):
        """load_history_cache with clear_history=True should not concat."""
        dataset = xr.Dataset({"var": (["x"], [1, 2, 3])})

        # Even with existing history, clear_history=True should skip concat
        with mock.patch.object(xr, "concat") as mock_concat:
            self.collector.load_history_cache(dataset, "some-hash", clear_history=True)
            mock_concat.assert_not_called()

    def test_add_metadata_to_dataset_scalar_result(self):
        """add_metadata_to_dataset should set attrs for scalar ResultFloat."""
        instance = ExampleBenchCfg()
        bench_cfg = BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_metadata",
            title="test",
            repeats=1,
        )

        bench_res, _, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))

        # Add metadata for theta input
        self.collector.add_metadata_to_dataset(bench_res, instance.param.theta)

        # Check result var has units and long_name
        assert bench_res.ds["out_sin"].attrs.get("units") == "v"
        assert bench_res.ds["out_sin"].attrs.get("long_name") == "out_sin"

        # Check input var coordinate has metadata
        assert bench_res.ds["theta"].attrs.get("long_name") == "theta"
        assert bench_res.ds["theta"].attrs.get("units") == "rad"


class TestMaxTimeEvents(unittest.TestCase):
    """Tests for max_time_events trimming in load_history_cache."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def _make_over_time_dataset(self, n_slices):
        """Create a dataset with n over_time slices."""
        slices = []
        for i in range(n_slices):
            ds = xr.Dataset({"var": (["x", "over_time"], [[float(i)]])})
            slices.append(ds)
        return xr.concat(slices, "over_time")

    def test_max_time_events_trims_oldest(self):
        """max_time_events should keep only the N most recent slices."""
        dataset = self._make_over_time_dataset(5)
        unique_hash = f"trim-test-{uuid.uuid4()}"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, max_time_events=3
        )

        assert result.sizes["over_time"] == 3
        # Should keep the last 3 slices (values 2, 3, 4)
        expected = [2.0, 3.0, 4.0]
        actual = list(result["var"].values[0])
        assert actual == expected

    def test_max_time_events_none_unlimited(self):
        """max_time_events=None should not trim anything."""
        dataset = self._make_over_time_dataset(5)
        unique_hash = f"unlimited-test-{uuid.uuid4()}"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, max_time_events=None
        )

        assert result.sizes["over_time"] == 5

    def test_max_time_events_exact_count_no_trim(self):
        """When over_time count equals max_time_events, no trimming occurs."""
        dataset = self._make_over_time_dataset(3)
        unique_hash = f"exact-test-{uuid.uuid4()}"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, max_time_events=3
        )

        assert result.sizes["over_time"] == 3
        expected = [0.0, 1.0, 2.0]
        actual = list(result["var"].values[0])
        assert actual == expected

    def test_max_time_events_with_clear_history(self):
        """clear_history + max_time_events: in practice clear_history yields a single slice,
        but trimming is still correct if the incoming dataset has multiple over_time slices."""
        dataset = self._make_over_time_dataset(5)
        unique_hash = f"clear-trim-test-{uuid.uuid4()}"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=True, max_time_events=2
        )

        assert result.sizes["over_time"] == 2
        expected = [3.0, 4.0]
        actual = list(result["var"].values[0])
        assert actual == expected

    def test_max_time_events_incremental_accumulation(self):
        """Simulates repeated plot_sweep() calls: cache should stay bounded."""
        unique_hash = f"incremental-test-{uuid.uuid4()}"

        for i in range(10):
            single_slice = xr.Dataset({"var": (["x", "over_time"], [[float(i)]])})
            result = self.collector.load_history_cache(
                single_slice, unique_hash, clear_history=False, max_time_events=3
            )

        # After 10 incremental calls with max_time_events=3, only the last 3 should remain
        assert result.sizes["over_time"] == 3
        expected = [7.0, 8.0, 9.0]
        actual = list(result["var"].values[0])
        assert actual == expected

    def test_max_time_events_no_over_time_dim(self):
        """max_time_events should be a no-op when dataset has no over_time dim."""
        dataset = xr.Dataset({"var": (["x"], [1, 2, 3])})
        unique_hash = f"nodim-test-{uuid.uuid4()}"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, max_time_events=2
        )

        assert result.equals(dataset)


class TestPerVariableMaxTimeEvents(unittest.TestCase):
    """Tests for per-variable max_time_events nulling in load_history_cache."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)
        # Nulling a media entry deletes the file it names, so the fake media paths
        # point into a private directory rather than the shared /tmp.
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)

    def _make_mixed_dataset(self, n_slices):
        """Create a dataset with a float var and an object (path) var."""
        slices = []
        for i in range(n_slices):
            ds = xr.Dataset(
                {
                    "metric": (["x", "over_time"], [[float(i)]]),
                    "media": (
                        ["x", "over_time"],
                        np.array([[f"{self.media_dir}/file_{i}.rrd"]], dtype=object),
                    ),
                }
            )
            slices.append(ds)
        return xr.concat(slices, "over_time")

    def test_per_variable_nulls_older_entries(self):
        """A result var with max_time_events=2 should null older entries to sentinel."""
        from bencher.variables.results import ResultFloat, ResultImage

        dataset = self._make_mixed_dataset(5)
        unique_hash = f"pervar-null-{uuid.uuid4()}"

        rv_metric = ResultFloat(doc="metric")
        rv_metric.name = "metric"
        rv_media = ResultImage(max_time_events=2, doc="media")
        rv_media.name = "media"

        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, result_vars=[rv_metric, rv_media]
        )

        # Full over_time dimension preserved (5 slices)
        assert result.sizes["over_time"] == 5

        # metric (no per-variable limit) should be untouched
        assert list(result["metric"].values[0]) == [0.0, 1.0, 2.0, 3.0, 4.0]

        # media: oldest 3 entries should be sentinel "NAN", last 2 kept
        media_vals = list(result["media"].values[0])
        assert media_vals[:3] == ["NAN", "NAN", "NAN"]
        assert media_vals[3] == f"{self.media_dir}/file_3.rrd"
        assert media_vals[4] == f"{self.media_dir}/file_4.rrd"

    def test_per_variable_deletes_media_files(self):
        """Nulling a media entry should delete the referenced file from disk."""

        from bencher.variables.results import ResultImage

        # Create real temp files
        tmpdir = tempfile.mkdtemp()
        try:
            paths = []
            for i in range(4):
                p = str(Path(tmpdir, f"img_{i}.png"))
                with Path(p).open("wb") as f:
                    f.write(b"data")
                paths.append(p)

            slices = []
            for i in range(4):
                ds = xr.Dataset(
                    {"shot": (["x", "over_time"], np.array([[paths[i]]], dtype=object))}
                )
                slices.append(ds)
            dataset = xr.concat(slices, "over_time")

            rv = ResultImage(max_time_events=2, doc="shot")
            rv.name = "shot"

            unique_hash = f"pervar-delete-{uuid.uuid4()}"
            self.collector.load_history_cache(
                dataset, unique_hash, clear_history=False, result_vars=[rv]
            )

            # Oldest 2 files should be deleted, newest 2 should still exist
            assert not Path(paths[0]).exists()
            assert not Path(paths[1]).exists()
            assert Path(paths[2]).exists()
            assert Path(paths[3]).exists()
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_per_variable_never_deletes_dataset_blobs(self):
        """Aging a ResultDataSet cell nulls it but must NEVER delete its blob.

        Blobs are content-addressed, so identical payloads at different time points
        deduplicate to one file: here the aged-out event at index 0 and the still-live
        event at index 3 carry the same payload and therefore the same path. Deleting
        the file when the old cell ages out would break the live one, which is why
        ResultDataSet is excluded from ``_MEDIA_RESULT_TYPES``.
        """

        from bencher.blob_store import materialize_blob
        from bencher.variables.results import ResultDataSet

        tmpdir = tempfile.mkdtemp()
        try:
            # Payload of event 3 repeats event 0's, so both cells hold one shared blob.
            payloads = [
                pd.DataFrame({"v": [0.0]}),
                pd.DataFrame({"v": [1.0]}),
                pd.DataFrame({"v": [2.0]}),
                pd.DataFrame({"v": [0.0]}),
            ]
            names = [materialize_blob(p, tmpdir) for p in payloads]
            assert names[0] == names[3], "content addressing should dedup these"

            slices = [
                xr.Dataset({"table": (["x", "over_time"], np.array([[n]], dtype=object))})
                for n in names
            ]
            dataset = xr.concat(slices, "over_time")

            rv = ResultDataSet(max_time_events=2, doc="table")
            rv.name = "table"

            unique_hash = f"pervar-blob-{uuid.uuid4()}"
            result = self.collector.load_history_cache(
                dataset, unique_hash, clear_history=False, result_vars=[rv]
            )

            # The cells age exactly like any other reference-valued result...
            cells = list(result["table"].values[0])
            assert cells[:2] == ["NAN", "NAN"]
            assert cells[2:] == [names[2], names[3]]

            # ...but every blob survives, including the one the aged cell shared with
            # the live event at index 3, and the one no live cell references at all.
            for name in names:
                blob = Path(tmpdir) / "blobs" / name
                assert Path(blob).exists(), f"aging deleted blob {blob}"
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_per_variable_with_global_trim(self):
        """Global max_time_events trims first, then per-variable nulling applies."""
        from bencher.variables.results import ResultFloat, ResultImage

        dataset = self._make_mixed_dataset(10)
        unique_hash = f"pervar-global-{uuid.uuid4()}"

        rv_metric = ResultFloat(doc="metric")
        rv_metric.name = "metric"
        rv_media = ResultImage(max_time_events=2, doc="media")
        rv_media.name = "media"

        result = self.collector.load_history_cache(
            dataset,
            unique_hash,
            clear_history=False,
            max_time_events=5,
            result_vars=[rv_metric, rv_media],
        )

        # Global trim to 5 slices first (keeps indices 5-9)
        assert result.sizes["over_time"] == 5
        assert list(result["metric"].values[0]) == [5.0, 6.0, 7.0, 8.0, 9.0]

        # Per-variable: media keeps only last 2 of those 5
        media_vals = list(result["media"].values[0])
        assert media_vals[:3] == ["NAN", "NAN", "NAN"]
        assert media_vals[3] == f"{self.media_dir}/file_8.rrd"
        assert media_vals[4] == f"{self.media_dir}/file_9.rrd"

    def test_global_trim_deletes_media_of_dropped_events(self):
        """The run-level max_time_events trim deletes the media files it drops.

        Before, only the per-variable limit deleted files. A media var with no
        limit of its own, or a limit at or above the run-level one, kept every
        file the trim dropped, so the cache dir grew on every run.
        """
        from bencher.variables.results import ResultFloat, ResultImage

        paths = []
        for i in range(5):
            p = Path(self.media_dir, f"file_{i}.rrd")
            p.write_bytes(b"data")
            paths.append(p)
        dataset = self._make_mixed_dataset(5)

        rv_metric = ResultFloat(doc="metric")
        rv_metric.name = "metric"
        rv_media = ResultImage(doc="media")
        rv_media.name = "media"

        result = self.collector.load_history_cache(
            dataset,
            f"global-delete-{uuid.uuid4()}",
            clear_history=False,
            max_time_events=2,
            result_vars=[rv_metric, rv_media],
        )

        assert list(result["media"].values[0]) == [str(paths[3]), str(paths[4])]
        assert [p.exists() for p in paths] == [False, False, False, True, True]

    def test_global_trim_keeps_a_file_a_kept_event_still_names(self):
        """A dropped event's file stays when a kept event names the same file."""
        from bencher.variables.results import ResultImage

        shared = Path(self.media_dir, "shared.png")
        shared.write_bytes(b"data")
        dropped = Path(self.media_dir, "dropped.png")
        dropped.write_bytes(b"data")
        cells = [str(dropped), str(shared), str(shared)]
        dataset = xr.concat(
            [
                xr.Dataset({"media": (["x", "over_time"], np.array([[c]], dtype=object))})
                for c in cells
            ],
            "over_time",
        )
        rv_media = ResultImage(doc="media")
        rv_media.name = "media"

        self.collector.load_history_cache(
            dataset,
            f"global-shared-{uuid.uuid4()}",
            clear_history=False,
            max_time_events=1,
            result_vars=[rv_media],
        )

        assert shared.exists()
        assert not dropped.exists()

    def test_per_variable_no_limit_unaffected(self):
        """Variables without max_time_events should not be touched."""
        from bencher.variables.results import ResultFloat

        slices = []
        for i in range(5):
            ds = xr.Dataset({"val": (["x", "over_time"], [[float(i)]])})
            slices.append(ds)
        dataset = xr.concat(slices, "over_time")

        rv = ResultFloat(doc="val")
        rv.name = "val"
        # rv.max_time_events is None by default

        unique_hash = f"pervar-nolimit-{uuid.uuid4()}"
        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, result_vars=[rv]
        )

        assert list(result["val"].values[0]) == [0.0, 1.0, 2.0, 3.0, 4.0]

    def test_per_variable_result_vec(self):
        """ResultVec with max_time_events should null all component columns."""
        from bencher.variables.results import ResultVec

        n_slices = 5
        slices = []
        for i in range(n_slices):
            ds = xr.Dataset(
                {
                    "pos_x": (["x", "over_time"], [[float(i)]]),
                    "pos_y": (["x", "over_time"], [[float(i * 10)]]),
                }
            )
            slices.append(ds)
        dataset = xr.concat(slices, "over_time")

        rv = ResultVec(size=2, max_time_events=2, doc="pos")
        rv.name = "pos"

        unique_hash = f"pervar-vec-{uuid.uuid4()}"
        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=False, result_vars=[rv]
        )

        assert result.sizes["over_time"] == 5
        # Oldest 3 entries should be NaN, last 2 kept
        x_vals = list(result["pos_x"].values[0])
        y_vals = list(result["pos_y"].values[0])
        for v in x_vals[:3]:
            assert np.isnan(v)
        assert x_vals[3] == 3.0
        assert x_vals[4] == 4.0
        for v in y_vals[:3]:
            assert np.isnan(v)
        assert y_vals[3] == 30.0
        assert y_vals[4] == 40.0

    def test_per_variable_skips_already_nulled(self):
        """Re-nulling sentinel entries should not crash (idempotent)."""
        from bencher.variables.results import ResultImage

        dataset = self._make_mixed_dataset(5)
        unique_hash = f"pervar-idem-{uuid.uuid4()}"

        rv = ResultImage(max_time_events=2, doc="media")
        rv.name = "media"

        # First pass: nulls oldest 3
        result = self.collector.load_history_cache(
            dataset, unique_hash, clear_history=True, result_vars=[rv]
        )
        # Second pass: should not crash on "NAN" sentinel values
        result = self.collector.load_history_cache(
            result, unique_hash, clear_history=True, result_vars=[rv]
        )
        media_vals = list(result["media"].values[0])
        assert media_vals[:3] == ["NAN", "NAN", "NAN"]


class TestDTypeIncompatibleHistory(unittest.TestCase):
    """Test that load_history_cache handles dtype changes in over_time coords."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def test_datetime_then_string_over_time_no_crash(self):
        """Switching from datetime to string over_time coords should not crash."""
        unique_hash = f"dtype-compat-{uuid.uuid4()}"

        # First run: datetime over_time coord (TimeSnapshot style)
        ds_datetime = xr.Dataset(
            {"var": (["x", "over_time"], [[1.0]])},
            coords={"over_time": [np.datetime64("2024-01-01")]},
        )
        self.collector.load_history_cache(ds_datetime, unique_hash, clear_history=False)

        # Second run: string over_time coord (TimeEvent style)
        ds_string = xr.Dataset(
            {"var": (["x", "over_time"], [[2.0]])},
            coords={"over_time": ["v1.0"]},
        )
        with self.assertLogs(level="WARNING") as captured_logs:
            result = self.collector.load_history_cache(ds_string, unique_hash, clear_history=False)

        # Should warn about discarded history
        assert any("Discarding incompatible historical data" in msg for msg in captured_logs.output)
        # Old data discarded, result matches the new dataset exactly
        assert result.equals(ds_string)

    def test_string_then_datetime_over_time_no_crash(self):
        """Switching from string to datetime over_time coords should not crash."""
        unique_hash = f"dtype-compat-reverse-{uuid.uuid4()}"

        # First run: string over_time coord (TimeEvent style)
        ds_string = xr.Dataset(
            {"var": (["x", "over_time"], [[1.0]])},
            coords={"over_time": ["v1.0"]},
        )
        self.collector.load_history_cache(ds_string, unique_hash, clear_history=False)

        # Second run: datetime over_time coord (TimeSnapshot style)
        ds_datetime = xr.Dataset(
            {"var": (["x", "over_time"], [[2.0]])},
            coords={"over_time": [np.datetime64("2024-06-15")]},
        )
        with self.assertLogs(level="WARNING") as captured_logs:
            result = self.collector.load_history_cache(
                ds_datetime, unique_hash, clear_history=False
            )

        assert any("Discarding incompatible historical data" in msg for msg in captured_logs.output)
        assert result.equals(ds_datetime)


class TestStaleCacheRecovery(unittest.TestCase):
    """Test that load_history_cache recovers from stale/corrupt cache entries."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def test_attribute_error_on_deserialize_discards_entry(self):
        """A stale cache entry that raises AttributeError should be discarded gracefully."""
        unique_hash = f"stale-cache-{uuid.uuid4()}"
        dataset = xr.Dataset(
            {"var": (["x", "over_time"], [[1.0]])},
            coords={"over_time": ["v1"]},
        )

        # Seed the cache with a value, then make __getitem__ raise AttributeError
        # to simulate a pickle deserialization failure from an upgraded dependency.
        c = self.collector.get_history_cache()
        c[unique_hash] = dataset

        with (
            mock.patch.object(
                type(c),
                "__getitem__",
                side_effect=AttributeError("'List' object has no attribute 'class_'"),
            ),
            self.assertLogs("bencher.result_collector", level="WARNING") as captured_logs,
        ):
            result = self.collector.load_history_cache(dataset, unique_hash, clear_history=False)

        assert any("Failed to deserialize cached history" in msg for msg in captured_logs.output)
        # Should return the fresh dataset without crashing
        assert result.equals(dataset)

    def test_module_not_found_error_on_deserialize_discards_entry(self):
        """A cache entry referencing a removed module should be discarded gracefully."""
        unique_hash = f"stale-module-{uuid.uuid4()}"
        dataset = xr.Dataset({"var": (["x"], [1, 2, 3])})

        c = self.collector.get_history_cache()
        c[unique_hash] = dataset

        with (
            mock.patch.object(
                type(c),
                "__getitem__",
                side_effect=ModuleNotFoundError("No module named 'old_dep'"),
            ),
            self.assertLogs("bencher.result_collector", level="WARNING") as captured_logs,
        ):
            result = self.collector.load_history_cache(dataset, unique_hash, clear_history=False)

        assert any("Failed to deserialize cached history" in msg for msg in captured_logs.output)
        assert result.equals(dataset)


class TestLazyCartesianProduct(unittest.TestCase):
    """Tests for lazy Cartesian product in setup_dataset (plan item 1.3)."""

    def setUp(self):
        self.collector = ResultCollector()
        # Close the caches a test opens, so no sqlite connection outlives the test.
        self.addCleanup(self.collector.close_caches)

    def _make_bench_cfg(self, n_theta_samples=3, repeats=2):
        instance = ExampleBenchCfg()
        instance.param.theta.samples = n_theta_samples
        return BenchCfg(
            input_vars=[instance.param.theta],
            result_vars=[instance.param.out_sin],
            const_vars=[],
            bench_name="test_lazy",
            title="test_lazy",
            repeats=repeats,
        )

    def test_setup_dataset_returns_lazy_iterator(self):
        """function_inputs should be a lazy zip, not a list."""
        bench_cfg = self._make_bench_cfg()
        _, func_inputs, _, total_jobs = self.collector.setup_dataset(
            bench_cfg, datetime(2024, 1, 1)
        )
        assert not isinstance(func_inputs, list)
        assert isinstance(func_inputs, zip)
        assert total_jobs == 3 * 2  # theta_samples * repeats

    def test_total_jobs_matches_iterator_length(self):
        """total_jobs count must match the number of items yielded by the iterator."""
        bench_cfg = self._make_bench_cfg(n_theta_samples=5, repeats=3)
        _, func_inputs, _, total_jobs = self.collector.setup_dataset(
            bench_cfg, datetime(2024, 1, 1)
        )
        items = list(func_inputs)
        assert len(items) == total_jobs

    def test_iterator_yields_correct_values(self):
        """Materialized iterator should match the expected Cartesian product."""
        bench_cfg = self._make_bench_cfg(n_theta_samples=3, repeats=2)
        _, func_inputs, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))
        items = list(func_inputs)
        # Each item is (index_tuple, value_tuple)
        # With 3 theta samples and 2 repeats, expect 6 items
        assert len(items) == 6
        # First element should be indices, second should be values
        for idx_tuple, val_tuple in items:
            assert isinstance(idx_tuple, tuple)
            assert isinstance(val_tuple, tuple)
            assert len(idx_tuple) == 2  # theta dim + repeat dim
            assert len(val_tuple) == 2

    def test_iteration_does_not_mutate_bench_cfg(self):
        """Consuming the iterator must not change bench_cfg."""
        bench_cfg = self._make_bench_cfg()
        input_vars_before = list(bench_cfg.input_vars)
        all_vars_before = list(bench_cfg.all_vars) if bench_cfg.all_vars else None

        _, func_inputs, _, _ = self.collector.setup_dataset(bench_cfg, datetime(2024, 1, 1))
        # Consume the iterator fully
        _ = list(func_inputs)

        assert bench_cfg.input_vars == input_vars_before
        if all_vars_before is not None:
            assert list(bench_cfg.all_vars) == all_vars_before


class TestSetXarrayMultidim(unittest.TestCase):
    """Tests for set_xarray_multidim utility function."""

    def test_set_value_2d(self):
        """Test setting value in 2D array."""
        data = xr.DataArray(np.zeros((3, 3)), dims=["x", "y"])
        set_xarray_multidim(data, (1, 2), 5.0)
        assert data[1, 2].item() == 5.0

    def test_set_value_3d(self):
        """Test setting value in 3D array."""
        data = xr.DataArray(np.zeros((2, 2, 2)), dims=["x", "y", "z"])
        set_xarray_multidim(data, (1, 0, 1), 7.5)
        assert data[1, 0, 1].item() == 7.5

    def test_set_value_preserves_other_values(self):
        """Test setting one value doesn't affect others."""
        data = xr.DataArray(np.ones((3, 3)), dims=["x", "y"])
        set_xarray_multidim(data, (0, 0), 99.0)

        assert data[0, 0].item() == 99.0
        assert data[1, 1].item() == 1.0
        assert data[2, 2].item() == 1.0

    @settings(deadline=10000)
    @given(
        value=st.floats(allow_nan=False, allow_infinity=False, min_value=-1e10, max_value=1e10),
    )
    def test_set_xarray_multidim_values(self, value):
        """Property: set_xarray_multidim works for various values."""
        data = xr.DataArray(np.zeros((3, 3)), dims=["x", "y"])
        set_xarray_multidim(data, (1, 1), value)
        assert data[1, 1].item() == value


if __name__ == "__main__":
    unittest.main()
