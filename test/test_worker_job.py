"""Tests for bencher/worker_job.py — WorkerJob input preparation and hashing.

WorkerJob pickling is covered in test/test_multiprocessing_executor.py and the
JobCache machinery in test/test_job.py, so they are not duplicated here.
"""

from enum import Enum

import numpy as np
import pytest

import bencher as bn
from bencher.worker_job import WorkerJob


def make_job(
    function_input_vars=(1, 2),
    dims_name=("x", "y"),
    constant_inputs=None,
    bench_cfg_sample_hash="sample_hash",
    tag="",
) -> WorkerJob:
    """Construct a WorkerJob."""
    return WorkerJob(
        function_input_vars=list(function_input_vars),
        index_tuple=(0, 0),
        dims_name=list(dims_name),
        constant_inputs=constant_inputs,
        bench_cfg_sample_hash=bench_cfg_sample_hash,
        tag=tag,
    )


# ── construction ─────────────────────────────────────────────────────────────


class TestWorkerJobConstruction:
    def test_hashes_exist_from_construction(self):
        """C8 (plan 23 P5): no WorkerJob with unset hashes can exist.

        These four used to be ``None``-default fields filled by a
        ``setup_hashes()`` call every constructor site had to remember,
        so nothing prevented caching under a ``None`` job key.
        """
        job = WorkerJob(
            function_input_vars=[1],
            index_tuple=(0,),
            dims_name=["x"],
            constant_inputs=None,
            bench_cfg_sample_hash="h",
            tag="",
        )
        assert job.function_input == {"x": 1}
        assert job.canonical_input == (1,)
        assert job.fn_inputs_sorted == [("x", 1)]
        assert isinstance(job.function_input_signature_pure, str)


# ── derived inputs: function input construction ──────────────────────────────


class TestFunctionInputConstruction:
    def test_function_input_zips_dims_with_values(self):
        job = make_job(function_input_vars=(1, 2), dims_name=("x", "y"))
        assert job.function_input == {"x": 1, "y": 2}

    def test_canonical_input_sorted_by_dim_name(self):
        # dims given in non-alphabetical order: canonical form sorts by key
        job = make_job(function_input_vars=(2, 1), dims_name=("y", "x"))
        assert job.function_input == {"y": 2, "x": 1}
        assert job.canonical_input == (1, 2)

    def test_constant_inputs_merged_into_function_input(self):
        job = make_job(constant_inputs={"c": 5})
        assert job.function_input == {"x": 1, "y": 2, "c": 5}

    def test_constant_inputs_excluded_from_canonical_input(self):
        # canonical_input is computed before constants are merged
        job = make_job(constant_inputs={"c": 5})
        assert job.canonical_input == (1, 2)

    def test_constant_inputs_override_dim_values(self):
        job = make_job(function_input_vars=(1, 2), dims_name=("x", "y"), constant_inputs={"y": 9})
        assert job.function_input == {"x": 1, "y": 9}

    def test_fn_inputs_sorted_is_sorted_key_value_pairs(self):
        job = make_job(function_input_vars=(2, 1), dims_name=("y", "x"), constant_inputs={"a": 3})
        assert job.fn_inputs_sorted == [("a", 3), ("x", 1), ("y", 2)]


# ── derived hashes: hash behavior ─────────────────────────────────────────────


class TestFunctionInputSignature:
    def test_same_inputs_same_hash(self):
        assert make_job().function_input_signature_pure == make_job().function_input_signature_pure

    def test_signature_is_sha1_hex_string(self):
        sig = make_job().function_input_signature_pure
        assert isinstance(sig, str)
        assert len(sig) == 40
        int(sig, 16)  # valid hexadecimal

    def test_different_values_different_hash(self):
        job_a = make_job(function_input_vars=(1, 2))
        job_b = make_job(function_input_vars=(1, 3))
        assert job_a.function_input_signature_pure != job_b.function_input_signature_pure

    def test_different_dim_names_different_hash(self):
        job_a = make_job(dims_name=("x", "y"))
        job_b = make_job(dims_name=("x", "z"))
        assert job_a.function_input_signature_pure != job_b.function_input_signature_pure

    def test_different_tag_different_hash(self):
        job_a = make_job(tag="tag_a")
        job_b = make_job(tag="tag_b")
        assert job_a.function_input_signature_pure != job_b.function_input_signature_pure

    def test_constant_inputs_affect_hash(self):
        job_a = make_job(constant_inputs={"c": 5})
        job_b = make_job(constant_inputs={"c": 6})
        assert job_a.function_input_signature_pure != job_b.function_input_signature_pure

    def test_dim_order_does_not_affect_hash(self):
        # the signature is built from sorted inputs, so dim ordering is irrelevant
        job_a = make_job(function_input_vars=(1, 2), dims_name=("x", "y"))
        job_b = make_job(function_input_vars=(2, 1), dims_name=("y", "x"))
        assert job_a.function_input_signature_pure == job_b.function_input_signature_pure

    def test_bench_cfg_sample_hash_does_not_affect_pure_signature(self):
        # the "pure" signature covers only the function inputs and tag
        job_a = make_job(bench_cfg_sample_hash="hash_a")
        job_b = make_job(bench_cfg_sample_hash="hash_b")
        assert job_a.function_input_signature_pure == job_b.function_input_signature_pure


# ── numpy scalars in the sample-cache key ───────────────────────────────────


class Colour(Enum):
    red = "r"


def _key(inputs: dict, tag: str = "t") -> str:
    return make_job(tuple(inputs.values()), tuple(inputs), tag=tag).function_input_signature_pure


_PLAIN = {
    "a": 0.3,
    "b": 2,
    "flag": True,
    "mode": "x",
    "colour": Colour.red,
    "none": None,
    "repeat": 1,
}


class TestScalarNormalisation:
    def test_key_of_plain_python_inputs_is_unchanged(self):
        """A cache written before numpy scalars were normalised keeps its key.

        The literal is the key that the code before the change gave for these inputs.
        """
        assert _key(_PLAIN) == "b7663584994ff8b1274f997e3840949c4bca0dcd"

    @pytest.mark.parametrize(
        ("name", "numpy_value"),
        [
            ("a", np.float64(0.3)),
            ("b", np.int64(2)),
            ("flag", np.bool_(True)),
            ("mode", np.str_("x")),
        ],
    )
    def test_numpy_scalar_gives_the_key_of_its_python_twin(self, name, numpy_value):
        assert _key(_PLAIN | {name: numpy_value}) == _key(_PLAIN)

    def test_one_and_one_point_zero_and_true_keep_separate_keys(self):
        """As before: 1, 1.0 and True are three keys; numpy does not merge them."""
        # 1, 1.0 and True are equal in Python, so a dict of them would hold one entry.
        assert [_key({"m": 1}), _key({"m": 1.0}), _key({"m": True})] == [
            "908a4ac703b5f83bf596bc9880a68791f09b1e0e",
            "7e3537b87f96123c862cea00d1b4f9ff95511f86",
            "e52b664593b1f99bb22c48328178035108f3c839",
        ]
        assert _key({"m": np.int64(1)}) == _key({"m": 1})
        assert _key({"m": np.float64(1.0)}) == _key({"m": 1.0})
        assert _key({"m": np.bool_(True)}) == _key({"m": True})

    def test_timedelta64_keeps_its_unit_in_the_key(self):
        """np.timedelta64 is an np.number, but its .item() drops the unit for ns and ps."""
        assert _key({"d": np.timedelta64(5, "ns")}) != _key({"d": np.timedelta64(5, "ps")})
        assert _key({"d": np.timedelta64(5, "ns")}) != _key({"d": 5})

    def test_worker_still_gets_the_numpy_value(self):
        job = make_job((np.float64(0.3),), ("a",))
        assert type(job.function_input["a"]) is np.float64

    def test_optimizer_key_matches_the_sweep_key(self):
        """An optimizer trial (Python floats) and a grid (numpy) share one entry."""
        from bencher.bencher import Bench

        grid = _key(_PLAIN | {"a": np.float64(0.3)})
        assert Bench._build_cache_key(_PLAIN, "t") == grid


# ── non-ASCII values in the sample-cache key ────────────────────────────────


class NonAscii(bn.ParametrizedSweep):
    drink = bn.StringSweep(["café", "温度"])
    out = bn.ResultFloat(units="°C")

    def benchmark(self):
        self.out = float(len(self.drink))


class TestNonAsciiKey:
    """The key hashes a non-ASCII input as UTF-8, as hash_sha1 does for any value."""

    @pytest.mark.parametrize("value", ["café", np.str_("café"), "温度"])
    def test_key_is_the_utf8_hash_of_the_inputs(self, value):
        import hashlib

        expected = hashlib.sha1(
            str(([("drink", str(value))], "t")).encode("utf-8"), usedforsecurity=False
        ).hexdigest()
        assert _key({"drink": value}) == expected

    def test_non_ascii_values_keep_separate_keys(self):
        assert _key({"drink": "café"}) != _key({"drink": "cafe"})

    def test_cached_sweep_with_non_ascii_values_hits_the_cache(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        run_cfg = bn.BenchRunCfg(cache_samples=True, auto_plot=False)
        bench = NonAscii().to_bench(run_cfg)
        bench.plot_sweep("non_ascii_key")
        assert bench.sample_cache.worker_fn_call_count == 2
        res = bench.plot_sweep("non_ascii_key")
        # The counts add up over the two sweeps: the second sweep calls no worker.
        assert bench.sample_cache.worker_fn_call_count == 2
        assert bench.sample_cache.worker_cache_call_count == 2
        assert res.ds["out"].values.ravel().tolist() == [4.0, 2.0]
        bench.close()
