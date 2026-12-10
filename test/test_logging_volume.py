"""A sweep logs a few INFO lines per sweep, not a few per sample.

Per-sample lines (the job id, each input, each result value, each cache hit or miss)
are DEBUG. At INFO a sweep of 800 samples wrote about 6,500 lines, which buries the
per-sweep summaries an operator or an agent reads.
"""

import logging

import bencher as bn


class _Noisy(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0))
    y = bn.ResultFloat(units="m")

    def benchmark(self):
        self.y = self.x * 2.0


def _info_records(caplog, samples: int, cache_samples: bool) -> list[logging.LogRecord]:
    caplog.clear()
    bench = bn.Bench(f"log_volume_{samples}_{cache_samples}", _Noisy())
    run_cfg = bn.BenchRunCfg(repeats=2, auto_plot=False, cache_samples=cache_samples)
    with caplog.at_level(logging.INFO, logger="bencher"):
        bench.plot_sweep(
            input_vars=[bn.sweep("x", bounds=(0.0, 1.0), samples=samples)],
            result_vars=["y"],
            run_cfg=run_cfg,
        )
    return [r for r in caplog.records if r.levelno == logging.INFO]


def test_sweep_log_lines_do_not_scale_with_samples(caplog):
    few = _info_records(caplog, samples=5, cache_samples=False)
    many = _info_records(caplog, samples=50, cache_samples=False)
    assert len(many) == len(few), [r.getMessage() for r in many]


def test_cache_hits_do_not_scale_with_samples(caplog):
    for samples in (5, 50):
        _info_records(caplog, samples=samples, cache_samples=True)  # fill the cache
    few = _info_records(caplog, samples=5, cache_samples=True)
    many = _info_records(caplog, samples=50, cache_samples=True)
    assert len(many) == len(few), [r.getMessage() for r in many]
