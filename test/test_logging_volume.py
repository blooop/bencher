"""A sweep logs a few INFO lines per sweep, not a few per sample.

Per-sample lines (the job id, each input, each result value, each cache hit or miss)
are DEBUG. At INFO a sweep of 800 samples wrote about 6,500 lines, which buries the
per-sweep summaries an operator or an agent reads.
"""

import logging

import bencher as bn
from bencher.job import FutureCache, Job


class _Noisy(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    y = bn.ResultFloat(units="m")

    def benchmark(self):
        self.y = self.x * 2.0


def _run(caplog, samples: int, cache_samples: bool) -> tuple[list[logging.LogRecord], int]:
    caplog.clear()
    bench = bn.Bench(f"log_volume_{samples}_{cache_samples}", _Noisy())
    run_cfg = bn.BenchRunCfg(repeats=2, auto_plot=False, cache_samples=cache_samples)
    with caplog.at_level(logging.INFO, logger="bencher"):
        bench.plot_sweep(
            input_vars=[bn.sweep("x", bounds=(0.0, 1.0), samples=samples)],
            result_vars=["y"],
            run_cfg=run_cfg,
        )
    info = [r for r in caplog.records if r.levelno == logging.INFO]
    return info, bench.sample_cache.worker_cache_call_count


def test_sweep_log_lines_do_not_scale_with_samples(caplog):
    few, _ = _run(caplog, samples=5, cache_samples=False)
    many, _ = _run(caplog, samples=50, cache_samples=False)
    assert len(many) == len(few), [r.getMessage() for r in many]


def test_cache_hits_do_not_scale_with_samples(caplog):
    for samples in (5, 50):
        _run(caplog, samples=samples, cache_samples=True)  # fill the cache
    few, few_hits = _run(caplog, samples=5, cache_samples=True)
    many, many_hits = _run(caplog, samples=50, cache_samples=True)
    assert (few_hits, many_hits) == (5 * 2, 50 * 2)
    assert len(many) == len(few), [r.getMessage() for r in many]


def _double(x: float) -> dict:
    return {"y": x * 2.0}


def test_cache_hit_without_prefetch_is_not_info(caplog, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cache = FutureCache(overwrite=False, cache_name="hit_log")
    job = Job(job_id="hit_log:1", function=_double, job_args={"x": 1.0})
    cache.submit(job).result()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="bencher"):
        res = cache.submit(job).result()
    cache.close()
    assert res == {"y": 2.0}
    assert cache.worker_cache_call_count == 1
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.INFO] == []
