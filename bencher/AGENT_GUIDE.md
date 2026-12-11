# bencher: guide for AI agents

bencher (PyPI `holobench`) runs measurements: typed sweeps, repeats, a sample cache,
history, regression detection and a report people know. `bencher guide` prints this
file; the full docs are at https://bencher.readthedocs.io/en/latest/.

## Choose the tool

Use a bencher benchmark when the result will be run again, compared over time, or shown
to other people. Use your own tools for a one-off question; when a custom analysis is
asked for a second time, move it into a bencher benchmark.

## Define a benchmark

```python
# sort_bench.py
import time

import bencher as bn


class SortBench(bn.ParametrizedSweep):
    size = bn.IntSweep(default=1000, bounds=(1000, 5000), samples=3)  # an input
    time = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)   # a result

    def benchmark(self):
        start = time.perf_counter()
        sorted(range(self.size, 0, -1))
        self.time = time.perf_counter() - start


if __name__ == "__main__":
    bn.run(SortBench, repeats=5, show=False)
```

Make each independent input its own sweep variable; bencher builds the grid and calls
`benchmark()` `repeats` times in each cell. Always pass `show=False` in a script: the
default `show=True` starts a report server and waits for Enter. `bn.load_result("bencher-ab/candidate.pkl")` (or the
return value of `bench.plot_sweep(...)`) gives a result: `res.to_xarray()` has one dim
per input plus `repeat`, and `res.to_pandas()` one row per sample. Do not write a CSV
from inside `benchmark()`; `bn.save_result(res, "run.pkl")` saves a result.

## Match the shape of the question

- Every combination of the inputs is a question: a grid of sweep variables.
- You already know which combinations to run (a refine step around the best cell, a
  re-measure of candidates, points from another optimiser), or the full grid is too
  large: `bn.PointsSweep` runs a list of points instead of a grid.

  ```python
  pts = [{"inflation": 0.30, "speed": 0.5}, {"inflation": 0.45, "speed": 0.8}]
  res = bench.plot_sweep("confirm", input_vars=[bn.PointsSweep(pts)], result_vars=["time"],
                         run_cfg=bn.BenchRunCfg(repeats=35))
  ds = res.to_xarray()   # dims: point, repeat; coords: inflation(point), speed(point)
  ```

  Plots show each point as one category (the chart type depends on the result type and
  the repeats). With `over_time=True`, keep the same list for each run.
- Samples measured outside bencher: `bn.BenchResult.from_dataframe(df,
  input_vars=[...], result_vars=[...])` makes a points result that `bencher compare`,
  claims and the report accept. Compare it with an import or a points sweep, not a grid.
- Search for the best inputs: `opt = bench.optimize(n_trials=50, repeats=3)` (needs
  `holobench[full]` and a result with `direction=`) gives an `OptimizeResult`:
  `best_params` and `best_value` for one objective, `best_trials` for two or more, and
  `opt.result`: every sample as a points result. The best of many
  noisy trials is optimistic: re-measure the best few with `bn.PointsSweep`.
- Is a test flaky: `bn.sprt(run_once, bn.SprtCfg(...)).verdict` is `bn.SprtVerdict.PASS`,
  `FLAKY` or `INCONCLUSIVE`.
- Bisection or per-step logs: use `git bisect` or a logger; record only a per-run summary.

## Get text output

Read text, not the HTML report. These work on the light install (`pip install holobench`):

- `bencher ab -- python my_bench.py` runs the bench on the base revision and on the
  working tree, and writes `base.pkl`, `candidate.pkl`, `evidence.md` and
  `comparison.json` into `--out` (default `./bencher-ab/`). The first line of
  `evidence.md` is the verdict. The bench file must exist on the base revision: commit a
  new bench first and pass that commit as `--base`. Give each concurrent run its own
  `--out`. The first line reads:
  ``**bencher A/B:** metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 20 regressed; margin ±10% — baseline `7d1bc11` → candidate `7d1bc11+dirty` ``
- `bencher compare base.pkl candidate.pkl --markdown evidence.md --json comparison.json`
  diffs two saved results with the same output.
- A benchmark class in its own module: run `bencher ab` and `bencher compare` with
  `PYTHONPATH=.` from its directory, or loading a result stops with `ModuleNotFoundError`.
- A claim on a result variable states what must be true, judged on the worst sample:
  `cost = bn.ResultFloat(units="s", claim="< 5")`. The evidence then has a line such as
  `` `cost` `< 5`: candidate holds (worst 1.6 at size=3, repeat=1) · baseline holds (worst 1.5 at size=3, repeat=1) ``.
- `bn.result_to_json(res, "result.json")` writes the metrics, claims, regressions and
  precision of one run. For the health page that people read, the scorecard
  (`bencher.scorecard.generate_scorecard(reports_dir)`) reads each tag folder below
  `reports_dir`. Run with `bn.run(..., report_directory="<reports_dir>/<tag>")`, or write
  the JSON with `include_series=True` to `<reports_dir>/<tag>/<bench_name>.summary.json`.
- A light install has no HTML report. `bn.run` skips the show with one log line and
  returns the results. `save`, `publish`, `report_directory`, `publication` and
  `BENCHER_REPORT_DIR` stop the run with an error before the first sample. The `adaptive`
  regression method skips its drift test (it needs scipy) and still runs its step test.

## Noise, repeats and margin

- After a sweep, bencher logs one line for each result:
  `y: 30 samples per cell, 3 cells; in the median cell a change under about ±0.312 or ±3.1% cannot be told from repeat noise; plan for about twice that to find a change (worst cell ±0.361 or ±3.6% at x=1; 95% Welch t interval, Bonferroni over 3 cells; repeat noise only, an offset between runs adds to this)`.
  A true change of the printed size is found only about half the time, so plan repeats
  for twice it. `result_to_dict` gives the same numbers under `precision`.
- History: `bn.run(SortBench, repeats=5, over_time=True, show=False,
  run_cfg=bn.BenchRunCfg(regression_detection=True))` adds one run to the history.
- Regression detection and compare judge the mean over the grid and each cell (or
  point). One regressed cell makes the metric regressed; with `regression_fail=True` it
  fails the run. A cell counts only when its check fires and its move also clears the
  cell's noise, at a Bonferroni level over the cells. The summary names the cell
  (`cost @ obj=mug, speed=2: +14.72% change (...)`), and `evidence.md` gives the worst:
  `worst cell: obj=mug, speed=2 +15.2%, 99.75% CI [+12.9%, +17.4%], repeat noise only, n=20/20 → regressed (1 of 20 cells regressed)`
- The noise is the larger of the repeat noise and the noise between runs. The noise
  between runs needs 3 or more earlier runs that hold the cell (`over_time=True`); with
  fewer, and in every compare (one run on each side), the text says `repeat noise only`,
  and an offset between runs (warm-up, machine load) can read as a change.
- The margin is `regression_percentage` (default 10%). Set it to the smallest change that
  matters to you, well above the offset between runs.
- `changed, size not clear`: the interval clears 0 on the bad side and reaches past the
  margin, but the mean does not clear the margin. Add repeats to pin the size. It is not
  a regression and never fails a run. A cell whose whole interval lies between 0 and the
  margin is not listed.
- `not judged`: a cell with one sample on each side has no noise estimate. Give each cell
  3 or more repeats on each side; in a compare, both sides must measure the cell.
- `not comparable`: the two sides share no point, or one is a grid and the other a points
  list. Sweep both sides the same way. A points compare uses only the points that both
  sides measured and lists the others in `unpaired.points`.

## The sample cache

- `cache_samples=True` keys each sample on its inputs, not on your code. After a code
  change it returns the old samples: never compare or check regressions with it on.
  `bencher ab` turns it off for you.
- A points sweep reuses the samples of a grid only when that grid ran with
  `cache_samples=True` and gave the worker Python scalars (a `bn.sweep` list, `IntSweep`,
  `StringSweep`, `BoolSweep`); a `FloatSweep` from bounds gives numpy floats that key apart.
