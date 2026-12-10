# bencher: guide for AI agents

bencher (PyPI `holobench`) is the run layer for measurements: typed sweep parameters,
repeats, a sample cache, history over time, regression detection and a report layout
that people already know. Read this before you choose bencher for a task, or choose
another tool. The full docs are at https://bencher.readthedocs.io/en/latest/.

## Choose the tool

Use a bencher benchmark when the result will be run again, compared over time, or shown
to other people. The reader then gets the report layout they know, and the next run
reuses the cache and the history.

Use your own tools for a one-off exploratory question. Read the xarray dataset that a
bencher result holds, and analyse it with pandas, xarray or plain Python:

```python
import bencher as bn
res = bn.load_result("candidate.pkl")    # or the return value of bench.plot_sweep(...)
ds = res.to_xarray()                     # xr.Dataset: one dim per input, plus "repeat"
ds["cost"].mean("repeat").to_dataframe()
```

`bn.save_result(res, "run.pkl")` writes a result; `bencher ab` writes `base.pkl` and
`candidate.pkl` for you.

When a custom analysis is asked for a second time, move it into a bencher benchmark.

## Match the shape of the question

bencher sweeps a Cartesian grid of inputs. Keep the grid for questions that are a grid.
For other shapes:

- Search for the best inputs (adaptive search): `bench.optimize(n_trials=50, repeats=3)`
  runs an Optuna study with no grid and returns an `OptimizeResult` (`best_params`,
  `best_value`). It needs `pip install "holobench[full]"` and a result variable with
  `direction=bn.OptDir.minimize` or `maximize`.
- Decide whether a test is flaky (a sequential test): `bn.sprt(run_once, bn.SprtCfg(...))`
  runs until the evidence decides and returns `PASS`, `FLAKY` or `INCONCLUSIVE`.
- Bisection over commits, per-step logs and trajectories: use `git bisect`, a logger or a
  trajectory tool. Record only the per-run summary (a final error, a success flag) as a
  bencher result variable.

## Get text output

Read text, not the HTML report. These work on the light install (`pip install holobench`):

- `bencher ab -- python my_bench.py` runs the bench on the base revision and on the
  working tree, and writes `evidence.md` and `comparison.json`. The first line of
  `evidence.md` is the verdict:
  ``**bencher A/B:** 0 improved, 1 regressed (1 of 20 cells), 0 unchanged, margin ±10% — baseline `7d1bc11` → candidate `7d1bc11+dirty` ``
- `bencher compare base.pkl candidate.pkl --markdown evidence.md --json comparison.json`
  diffs two saved results with the same output.
- The verdict is per cell of the input grid: one regressed cell makes the metric
  regressed. Each metric has a line for its worst cell, with the change, its interval
  (corrected for the number of cells) and the samples on each side:
  `worst cell: obj=mug, speed=2 +15.2%, 99.75% CI [+12.9%, +17.4%], n=20/20 → regressed (1 of 20 cells regressed)`
- The margin is `regression_percentage` (default 10%). A change wholly inside the margin
  counts as unchanged. Set the margin to the smallest change that matters to you.
- A claim on a result variable states what must be true, judged on the worst sample:
  `cost = bn.ResultFloat(units="s", claim="< 5")`. The evidence then has a line such as
  `` `cost` `< 5`: candidate holds (worst 2.495 at size=3, repeat=4) ``.
- `bn.result_to_json(res, "result.json")` writes the metrics, claims and regressions of
  one run. With `include_series=True` it writes the `*.summary.json` that the scorecard
  (`bencher.scorecard.generate_scorecard`) renders into a health page for people; read
  the JSON yourself.

## Rules for every benchmark

- Set `repeats` for a function with noise: `bn.run(example_fn, repeats=5)`. One sample is
  not a result.
- Make each independent parameter its own sweep variable; bencher builds the grid.
- For history and regression checks, keep each run on the same history:
  `bn.run(example_fn, repeats=5, over_time=True, run_cfg=bn.BenchRunCfg(regression_detection=True))`.
- Regression detection checks the mean over the grid and each cell of the grid. A cell
  counts only when its move also clears the noise at a 5% false-alarm rate for the whole
  grid, so give each cell 3 or more repeats. A cell with one sample on each side is not
  judged, and the summary says so. The summary names a regressed cell:
  `cost @ obj=mug, speed=2.0: +14.72% change (baseline=12.01, current=13.78, method=percentage, threshold=±10%)`.
  With `regression_fail=True`, one regressed cell fails the run.

`bencher guide` prints this file.
