# bencher: guide for AI agents

bencher (PyPI `holobench`) is the run layer for measurements: typed sweep parameters,
repeats, a sample cache, history over time, regression detection and a report layout
that people already know. Read this before you choose bencher for a task, or choose
another tool. The full docs are at https://bencher.readthedocs.io/en/latest/.

## Choose the tool

Use a bencher benchmark when the result will be run again, compared over time, or shown
to other people. The reader then gets the report layout they know, and the next run
reuses the sample cache (`cache_samples=True`) and the history (`over_time=True`).

Use your own tools for a one-off exploratory question. Read the xarray dataset that a
bencher result holds, and analyse it with pandas, xarray or plain Python:

```python
import bencher as bn
res = bn.load_result("bencher-ab/candidate.pkl")  # or the return value of bench.plot_sweep(...)
ds = res.to_xarray()                     # xr.Dataset: one dim per input, plus "repeat"
ds["cost"].mean("repeat").to_dataframe()
```

`bn.save_result(res, "run.pkl")` writes a result; `bencher ab` writes `base.pkl` and
`candidate.pkl` into its `--out` directory (default `./bencher-ab/`) for you.

Data that you measured outside bencher: `bn.BenchResult.from_dataframe(df,
input_vars=[...], result_vars=[...])` makes a result that `bencher compare`, claims and
the report accept. Do not write a CSV from inside the benchmark function:
`res.to_pandas()` gives one row per sample.

When a custom analysis is asked for a second time, move it into a bencher benchmark.

## Match the shape of the question

bencher sweeps a Cartesian grid of inputs. Keep the grid for questions that are a grid.
For other shapes:

- Search for the best inputs (adaptive search): `bench.optimize(n_trials=50, repeats=3)`
  runs an Optuna study with no grid and returns an `OptimizeResult`: `best_params` and
  `best_value` for one objective, `best_trials` for two or more. It needs
  `pip install "holobench[full]"` and a result variable with
  `direction=bn.OptDir.minimize` or `maximize`. `opt.result` is a normal bencher result
  that you can save, compare and report; `opt.result.to_pandas()` and
  `opt.result.to_xarray()` give every sample the search ran. Re-measure the best few
  candidates with `bn.PointsSweep` before you report a best value: the best of many noisy
  trials is optimistic.
- You chose the points yourself (a refine step, a re-measure of candidates, points from
  another optimiser): `bn.PointsSweep` runs a list of points instead of a grid.

  ```python
  candidates = [{"inflation": 0.30, "speed": 0.5}, {"inflation": 0.45, "speed": 0.8}]
  res = bench.plot_sweep(
      "confirm candidates",
      input_vars=[bn.PointsSweep(candidates)],
      result_vars=["time"],
      run_cfg=bn.BenchRunCfg(repeats=35, cache_samples=True),
  )
  ds = res.to_xarray()   # dims: point, repeat; coords: inflation(point), speed(point)
  ```

  Choose the points with your own tools, then run them through a points sweep to keep
  repeats, cache and history. Plots show each point as one category (the chart type
  depends on the result type and the repeats); for a custom plot read `res.to_xarray()`.
  With `over_time=True`, keep the same points list for each run. A
  point that a run does not measure is empty in that run. Regression detection judges
  each point on the runs that measured it, and `bencher compare` uses only the points
  that both sides measured; it lists the others in `unpaired.points`. No shared point,
  or a grid on one side, gives "not comparable": sweep both sides the same way.
- Decide whether a test is flaky (a sequential test): `bn.sprt(run_once, bn.SprtCfg(...))`
  runs until the evidence decides and returns an `SprtResult`. Its `.verdict` is
  `bn.SprtVerdict.PASS`, `FLAKY` or `INCONCLUSIVE`; `.runs` and `.failure_runs` say how it
  got there.
- Bisection over commits, per-step logs and trajectories: use `git bisect`, a logger or a
  trajectory tool. Record only the per-run summary (a final error, a success flag) as a
  bencher result variable.

## Get text output

Read text, not the HTML report. These work on the light install (`pip install holobench`):

- `bencher ab -- python my_bench.py` runs the bench on the base revision and on the
  working tree, and writes `evidence.md` and `comparison.json` into `--out` (default
  `./bencher-ab/`). The first line of `bencher-ab/evidence.md` is the verdict:
  ``**bencher A/B:** metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 20 regressed; margin ±10% — baseline `7d1bc11` → candidate `7d1bc11+dirty` ``
  The bench file must exist on the base revision: commit a new bench first and pass that
  commit as `--base`. Give each concurrent run its own `--out`.
- `bencher compare base.pkl candidate.pkl --markdown evidence.md --json comparison.json`
  diffs two saved results with the same output.
- The verdict is per cell of the input grid: one regressed cell makes the metric
  regressed. The first counts are metrics, the second are cells. With two or more
  metrics the line counts `cell results`, one for each metric in each cell. Each metric
  has a line for its worst cell, with the change, its interval (corrected for the
  number of cells) and the samples on each side:
  `worst cell: obj=mug, speed=2 +15.2%, 99.75% CI [+12.9%, +17.4%], repeat noise only, n=20/20 → regressed (1 of 20 cells regressed)`
- The margin is `regression_percentage` (default 10%). A cell whose mean moves by less
  than the margin counts as unchanged, unless its interval clears 0 on the bad side and
  reaches past the margin: then it reads `changed, size not clear` (run more repeats to pin the size).
  That word never fails a run. A compare has one run on each side, so the interval is
  from the repeat noise only (`repeat noise only`): it cannot tell a real change from
  an offset between the two runs (warm-up, machine load), and only the margin absorbs
  that offset. Set the margin to the smallest change that matters to you, and keep it
  well above the run-to-run offset.
- A claim on a result variable states what must be true, judged on the worst sample:
  `cost = bn.ResultFloat(units="s", claim="< 5")`. The evidence then has a line such as
  `` `cost` `< 5`: candidate holds (worst 1.6 at size=3, repeat=1) · baseline holds (worst 1.5 at size=3, repeat=1) ``.
- `bn.result_to_json(res, "result.json")` writes the metrics, claims and regressions of
  one run; read the JSON yourself. For the health page that people read, the scorecard
  (`bencher.scorecard.generate_scorecard(reports_dir)`) reads each tag folder below
  `reports_dir`. Run with `bn.run(..., report_directory="<reports_dir>/<tag>")`, or write
  the JSON with `include_series=True` to `<reports_dir>/<tag>/<bench_name>.summary.json`.
- A light install has no HTML report. `bn.run` skips the show with one log line and
  returns the results. `save`, `publish`, `report_directory`, `publication` and
  `BENCHER_REPORT_DIR` stop the run with an error before the first sample. The `adaptive` regression method skips its drift test
  (it needs scipy) and still runs its step test.

## Rules for every benchmark

- Pass `show=False` in a script: the default `show=True` starts a report server and
  waits for Enter.
- Set `repeats` for a function with noise: `bn.run(example_fn, repeats=5, show=False)`.
  One sample is not a result.
- Make each independent parameter its own sweep variable, unless you run a list of chosen
  points; bencher builds the grid.
- For history and regression checks, keep each run on the same history:
  `bn.run(example_fn, repeats=5, over_time=True, show=False,
  run_cfg=bn.BenchRunCfg(regression_detection=True))`.
- Regression detection checks the mean over the grid and each cell of the grid. A cell
  counts only when its move also clears the cell's noise, at a Bonferroni level over the
  cells, so give each cell 3 or more repeats. The noise is the larger of the repeat noise
  and the noise between runs once 3 or more earlier runs hold the cell; with fewer, the
  cell's `details` say "repeat noise only", and an offset between runs can then alarm.
  A cell with one sample on each side is not judged; the grid-mean result's `details`
  gives the count. The summary names a regressed cell:
  `cost @ obj=mug, speed=2: +14.72% change (baseline=12.01, current=13.78, method=percentage, threshold=±10%)`.
  A cell whose interval clears 0 and reaches past the margin, but whose mean does not
  clear the margin, reads "changed, size not clear": it is listed, and it is not a
  regression. A cell whose whole interval lies between 0 and the margin is not listed.
  With `regression_fail=True`, one regressed cell fails the run.

`bencher guide` prints this file.
