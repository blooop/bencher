# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.6.0] - 2027-01-01

### Changed
- **bencher accepts param 2.6.0**, plotly 7.3.0, diskcache 5.6.4 and pyyaml 6.0.5.
  param 2.5 cannot load a result that param 2.6 wrote: clear the cache if you go back to
  an older param.
- **The `rerun` extra also accepts rerun-sdk and rerun-notebook 0.46 and 0.47**
  (`>=0.43.0,<0.48`; before: `>=0.43.0,<0.46`). No version that 2.5.1 accepted is dropped.
- The rerun window no longer has a limit of three minors. CI tests the oldest and the
  newest; the minors in between have no CI job. The oldest moves only when a test fails on
  it or bencher needs a newer rerun feature.

### Fixed
- A new `pip install "holobench[full]"` can save a report again. pip installed
  linkify-it-py 3.0.0, which breaks panel's Markdown panes, so the `full` extra now caps
  it below 3.
- `over_time` runs and points sweeps work on param 2.6, which raises an error for the unset
  doc of a variable that is named outside a class. Older param versions stored param's
  `Undefined` marker as the description of such a variable; now it has no description.
- `with_bounds()` and `as_dim()` work on param 2.6 for a sweep that is named outside a class
  and has no range or no default.
- A sweep with `sample_values` that is named outside a class works in `plot_sweep` on
  param 2.0 to 2.5.
- `cfg_from_optuna_trial` works on param 2.3 and later, which have no `set_param`.

## [2.5.1] - 2026-12-18

### Fixed
- bencher now requires xarray 2025.8 or newer. With pandas 3 and an older xarray, a
  sweep with a string input beside an input of one value (or one repeat) failed with
  `IndexError` in regression detection, compare and band charts.

## [2.5.0] - 2026-12-16

### Added
- **`bn.expire_records()`** deletes the `over_time` history records and the
  `benchmark_inputs` entries that a config change left behind: nothing names them and no
  run wrote them for longer than `max_idle_seconds`. Before, they stayed for ever, and
  `clean_unreferenced` kept every media and blob file they named. Dry run by default.
- **`bn.record_retention()`** measures the same without a change: the records, which of
  them nothing names, how long each was idle, and the bytes of the files that only the
  expired records, or only dormant and retired columns, name.

## [2.4.0] - 2026-12-16

### Added
- **`bencher guide`** prints a short guide for AI agents (`bencher/AGENT_GUIDE.md`):
  when to use bencher and how to read its text output. The docs serve it as `llms.txt`.
- **Regression detection checks each cell of the input grid**, as well as the grid mean.
  A large move in one cell barely moves the mean.
- The word **"changed, size not clear"**: the interval of a cell clears 0 on the bad
  side and reaches past the margin, but its mean does not clear the margin. (A cell
  whose whole interval lies between 0 and the margin is not listed.) The summary lists the cell, and
  `RegressionReport.size_unclear_cells` holds it (`size_unclear: true` in JSON). It is
  not a regression and never fails a run.
- **`bencher compare` and `bencher ab` judge each cell of the input grid.** Each metric
  gets `cells` (one record per cell: `inputs`, `n_baseline`, `n_candidate`,
  `baseline_mean`, `mean_diff`, `change_percent`, `ci_low`, `ci_high`, `ci_level`,
  `noise`, `verdict`) and the counts `cells_total`, `cells_regressed`, `cells_improved`,
  `cells_size_unclear` and `cells_not_judged`. `summary` gets the key
  `changed, size not clear`.
- `evidence.md` has a line for the worst cell of each metric, with its interval.
- **`bn.PointsSweep(points)`** sweeps a list of points that you choose (one dict of
  inputs per point), not a grid. It is one dimension, `point`; each input is a
  coordinate along it. The worker and the sample cache get the real inputs. A cell of a
  points sweep is written as its label (`inflation=0.3, speed=0.5`). Units come from the
  worker's inputs; there is no `units=` argument.
- `over_time` histories take points sweeps. A run with a changed points list joins the
  same history; a point that a run did not measure is empty (NaN) in that run.
  Regression detection takes the mean over the points that every run measured, and
  judges each point on the runs that hold it.
- `bencher compare` of two points results uses the points that both sides measured and
  lists the others in `unpaired.points`. With no shared point, or a grid on one side and
  a points list on the other, the metric's `verdict` is `not comparable`, with a
  `reason`; `summary` and the first line of `evidence.md` count it.
- **`bn.BenchResult.from_dataframe(df, input_vars, result_vars)`** makes a result from
  samples measured outside bencher. Rows with equal inputs are repeats of one point.
  `bencher compare`, claims and the report accept it. It compares with a points sweep,
  not with a grid sweep.
- **`OptimizeResult.result`** holds every sample that an `optimize` search ran, as a
  points result that you can save, compare and report.
- Warm start (`optimize(warm_start=True)`, the default) also seeds the study from
  points results, such as an earlier `opt.result`.
- **A precision line after each sweep.** bencher logs one INFO line per result variable:
  the samples per cell, and the change in the median cell that the repeat noise hides
  ("plan for about twice that to find a change"). `result_to_dict` and `result_to_json`
  give the same numbers under `precision`, with `missing_samples` (samples that are
  NaN in cells that ran).
- `bencher.__version__` gives the installed `holobench` version (`0+unknown` in a
  source tree that is not installed, or that shadows another installed copy). bencher
  reads it on first use, so
  `import bencher` stays fast.
- `Bench.plot_sweep(repeats=)` sets the repeats of one sweep. It overrides
  `run_cfg.repeats`, also the count that `bn.run` or `BenchRunner` set for a level;
  the caller's `run_cfg` keeps its own value.

### Changed
- `bencher --help` lists every command, `guide`, `ab` and `compare` included.
- The API docs no longer list private names (names that start with `_`).
- `RegressionReport.results` gets one more record for each cell that regressed or
  changed by a size that is not clear, with `cell` set to its inputs.
  `regressed_variables` includes the regressed cell records.
- `regression_fail=True` fails the run when one cell regresses, even when the grid mean
  does not.
- The summary names a regressed cell: `cost @ obj=mug, speed=2: +14.72% change (...)`.
- A cell counts only when its move clears the cell's noise, at a Bonferroni level over
  the cells. The noise is the larger of the repeat noise and the noise between runs once
  3 or more earlier runs hold the cell. With fewer runs, the cell's `details` say
  "repeat noise only", and an offset between runs can then alarm. A cell with one
  sample on each side is not judged; the grid-mean record's `details` give the count.
- Every cell label has one format: `name=value`, numbers to 6 significant digits
  (`speed=2`), strings with no quotes.
- The scorecard keeps one record per variable: the first regression that blocks, else
  the first on a young baseline, else the first record. So a regressed cell shows under a
  clean grid mean, and a regression that blocks shows over one that only notifies.
- **Per-sample log lines are DEBUG, not INFO.** The job id, each input, each result
  value and each sample-cache hit or miss now log at DEBUG. At INFO a sweep logs its
  per-sweep summaries only (sampling, call counts, cache size), so the line count no
  longer grows with the number of samples: one sweep of 800 samples wrote about 6,500
  lines. To see the per-sample lines again, set the `bencher` logger to DEBUG:
  `logging.getLogger("bencher").setLevel(logging.DEBUG)`. A handler with its own
  level (for example INFO) must also be set to DEBUG, or it drops those lines.
- `print_bench_inputs` and `print_bench_results` log at DEBUG too, so at INFO they
  show nothing.

### Removed
- **Breaking:** the `raise_duplicate_exception` parameter of `BenchRunCfg` and
  `BenchCfg`. No code read it, so it never changed what a run did. A call that passes
  it now raises `TypeError: BenchRunCfg.__init__() got an unexpected keyword argument
  'raise_duplicate_exception'` (or the same for `BenchCfg`). Remove the argument.
- The skipped test `test_unique_file_names`, which could not pass.
- A metric's `verdict` is `regressed` when its grid mean or any cell regressed; else
  `changed, size not clear`; else `improved` when the mean or any cell improved; else
  `unchanged`. `regressed` is `verdict == "regressed"`.
- The first line of `evidence.md` counts metrics and cells apart and names the margin:
  `**bencher A/B:** metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 20
  regressed; margin ±10% — baseline ... → candidate ...`.
- A compare has one run on each side, so a cell's interval uses the repeat noise only,
  and the cell says so (`noise: "repeat noise only"`).
- The per-category table in `evidence.md` says that its 95% interval is for one row
  alone. The `--report` page says that it runs its own tests, so a verdict there can
  differ from `--json`.
- Warm start logs a warning when a result that records the study targets gives no
  trial, and when it skips samples outside the search space. The NaN warning says how
  many samples it keeps out. `bench_results_to_optuna_trials` keeps its signature.

### Fixed
- **The run-level `max_time_events` trim deletes the media files of the events it
  drops**, unless a kept event still names them. Before, only the per-variable limit
  deleted files, so an `over_time` cache dir grew on every run.
- **Blob GC works when the bench classes do not import.** `clean_orphaned_blobs()`
  unpickled each stored result, and a class that did not import (a cache dir restored
  on a machine without the bench module) made the root unreadable, so GC deleted
  nothing. The scan now puts a stand-in in place of a missing class. The stand-in keeps
  the pickled state and runs no code of its own. The scan still unpickles, so use it
  only on a cache dir that you trust.
- **`bn.clean_unreferenced(cachedir, dry_run=...)`** deletes the media files (`img/`,
  `vid/`, `rrd/`, `generic/`) and the blobs that no record in the history, the cached
  results or the sample cache names. Use it on a cache dir that a CI job saves and
  restores. Unlike `clean_orphaned_media()`, it keeps a media file that only the
  history names. An unreadable record makes it delete nothing.
- **`Bench.close()` closes the result-collector caches when the sample-cache close
  raises.** Before, the error left both collector caches open. Now every cache closes,
  and the first error propagates, with a later error as a note on it.
- **An optuna study no longer silences every later `UserWarning`.** Building a study
  added a process-wide filter that ignored all `UserWarning`s, so after the first
  optuna plot or `optimize()` every `RenderFailedWarning` was dropped, also under
  `-W error`. The filter now covers only the call that needs it.
- **Under `-W error`, one failed plot no longer stops the later plots** in four more
  loops: the regression overlays, the optuna plots of each result in
  `bn.run(..., optimise=N)` and in `Bench.optimize()`, and the optuna plots of each study. Each loop now holds the
  `RenderFailedWarning`, finishes, and then emits it, as `plot()` and `to_auto()` do.
- **Under `-W error`, `to_auto_plots` reports every render failure.** A failed
  `extra_panels` entry and a failed plot plugin used to give only the plugin warning,
  and the report stopped there. The nested `to_auto` calls now hold their failures with
  the report's own, so the whole report builds first. Then the first failure raises,
  and each later one is a note on it. The same holds for rendering code that runs
  inside `plot()` callbacks and inside the optuna step of `bn.run(..., optimise=N)`:
  a failed plot there no longer costs the other plots of that callback or result. Without `-W error`, every failure warns, and the
  warning points at the caller's line.
- `bn.run` and `BenchRunner.run` say that they return `list[Bench]`, not `list[BenchCfg]`.
- **A grid and a points sweep share sample-cache entries.** The per-sample cache key
  is the hash of the text of the inputs, and a `FloatSweep` grid gives the worker
  `np.float64(0.3)` where a `PointsSweep` or an optimizer gives `0.3`. The two texts
  differ, so a points sweep over values that a grid had run missed the cache. The key
  now hashes a numpy scalar (float, int, bool, string) as its Python twin. `1`, `1.0`
  and `True` stay three keys, as before. A key of plain Python inputs does not change.
  **One cache miss:** samples cached by a `FloatSweep` grid, or by any grid with a
  numpy-typed input, run again one time, and their cached media move to the new key.
- **Warm start no longer seeds a study with samples measured under other constants or
  another tag.** A study at `offset=50` took the samples of a study at `offset=0` and
  reported a best value of 0.2, where every design it can measure reads 50.2 or more. A
  sample now seeds a study only when its constant inputs and its tag equal the study's.
  An input that one side holds constant and the other sweeps counts when the sample's
  value equals the constant. A constant that only one side records is unknown, so the
  sample is left out. One log line says how many samples were left out, and why. The
  samples result of an `optimize` records the study's constants and tag for this check.
- **Warm start into an aggregating study (`aggregate=` or `repeats > 1`) no longer seeds
  one trial per raw sample.** Each per-seed sample was a trial with `seed` and `repeat`
  as params, so `best_value` read one seed (-10) where the best mean over the seeds is
  0, and `best_params` held `seed` and `repeat`. A design now seeds the study only as a
  complete group (every aggregated value at every repeat, once each), as one trial with
  the study's own `agg_fn` over the group. The sample-cache warm start had the same
  defect, on `main` too, and gets the same rule. A seed's params are the searched inputs
  only, so `best_params` never holds `repeat`, a time value or an aggregated input. The
  `plot_pareto_front` warning about warm seeds stamped as aggregates is gone: the stamp
  is now true.
- **Warm start no longer drops every sample of a result when one sample is outside the
  study's search space.** A study over `x` in `[0.25, 1]` after a sweep over `[-1, 1]`
  failed on the sample at `x=-1` and took no seed, where the samples at `x=0.5` and
  `x=1` are designs it measures. A sample outside the study's bounds, off its integer
  grid or outside its choices is now left out alone, and the log line counts it.
- **A light install no longer loses a sweep's samples.** `bn.run` (default `show`)
  skips the HTML report with one log line and returns the results. A run that asks to
  save, publish or export the report (`save=True`, `publish=True`, `report_directory`,
  `publication`, `BENCHER_REPORT_DIR`) stops with `FullInstallRequiredError` before the
  first sample, not after the sweep. A `Publisher` object is not a reason to stop: its
  errors are logged and the run goes on, as before. `grouped=True` has no report to lay
  out on a light install, so it no longer stops the run.
- **`over_time` regression detection works on a light install.** From the fifth run the
  `adaptive` method imported scipy after the sweep and raised. Now, without scipy, it
  skips only its drift test (the details say `drift=not checked`) and still runs its
  step test, and a warning before the sweep says so.
- **An `optimise` run on a light install stops before the first sample**, with
  `FullInstallRequiredError` and a hint to use `optimise=0`; before, it sampled the
  whole sweep and then raised. This holds with `optuna` added to a light install too,
  because the optimise step also writes to the report.
- `RerunResult.to_rerun` no longer raises `FileNotFoundError` for a bench name with a
  `/`. The `.rrd` file name now comes from the bench name mapped the same way as the
  rerun application ID, so a `/` or `..` in the name can no longer nest the path or
  write outside `cachedir/rrd`.

## [2.3.0] - 2026-11-25

### Added
- **Path-keyed source report links.** `bencher stamp --key path` writes
  `# report: <root>/by-path/<repo-relative path>/index.html`. The line does not change
  when the file changes, so two branches that edit one file no longer merge into a
  stale line that fails `bencher stamp --check`. The mode comes from `--key`, then
  `[tool.bencher] report_key`, then `BENCHER_REPORT_KEY`, else `hash` (the 2.2.0
  behaviour). In path mode `--check` passes on exactly one line equal to the expected
  path line, so a renamed or copied file is stale.
- Publishing writes `by-path/<path>/index.html` beside `by-src/<hash>/index.html` for
  each run: every published run of every version of the file, newest first, with each
  run's source hash and revision. Same merge rules as `by-src/`. `SourceIndex.add_path`
  writes one; `SourceIndex.add_all` now writes both and keys a by-path outcome
  `"by-path/<path>"`.
- A run takes its source path from the file's by-path report line when it has a valid
  one, so a bench run from an install tree or Bazel runfiles (no `.git`) records its
  repository path. Otherwise the path is `repo_relative` as before.
- `bencher.source_link.safe_source_path` checks a path before it becomes a store key:
  relative POSIX, no empty, `.` or `..` segments, letters, digits and `._-/+@` only.
  An unsafe path writes no by-path page.
- `HASH_INDEX_DIR` (`by-src`) and `PATH_INDEX_DIR` (`by-path`); `INDEX_DIR` stays as
  the 2.2.0 name for `HASH_INDEX_DIR`. `IndexEntry` gains `source_hash`.

## [2.2.0] - 2026-11-24

### Added
- **Source report links (#1236).** A benchmark source file can carry a
  `# report: <root>/by-src/<hash>/index.html` line. The hash comes from the file's
  bytes with that line removed and line endings normalised, so the URL is known before
  any run. `bencher stamp [--check] [--only-stamped]` writes or checks the line; the
  root comes from `--root`, `BENCHER_REPORT_ROOT` or `[tool.bencher] report_root`.
- Each run records `source` (hash and repo-relative path) in each `report.json` result
  and in `result_to_dict` summaries.
- Publishing writes `by-src/<hash>/index.html`: links only, newest first, merged with a
  conditional write, dead links dropped on rewrite, no expiry.
  `BENCHER_PUBLISH_INDEX_HTTP_BASE` / `bencher publish --index-http-base` puts
  `by-src/` at the store root. `bencher source-index` and
  `bencher.source_index.index_tree` index a tree uploaded with other tooling;
  `report_entries` serves in-process `Publisher` implementations.

## [2.1.0] - 2026-11-06

### Changed
- **The `rerun` extra accepts rerun-sdk and rerun-notebook 0.40, 0.41 and 0.42**
  (`>=0.40.0,<0.43`; before: `>=0.39.0,<0.42`). The window moves up one minor at each
  end, so rerun 0.39 is no longer supported. The default environment resolves 0.42.0;
  `rerun-mid` pins 0.41 and `rerun-floor` pins 0.40. With no `rerun-sdk` installed,
  the RRD viewer falls back to the new floor, 0.40.0.

## [2.0.0] - 2026-11-02

### Changed
- **BREAKING: `pip install holobench` is now the light install; `pip install
  "holobench[full]"` installs everything.** The plotting stack (holoviews, panel, hvplot,
  plotly), optuna, scikit-learn and moviepy move from `dependencies` to the new `full`
  extra, with the same version bounds. The light install keeps numpy, param, diskcache,
  xarray, pandas, strenum, matplotlib, jinja2 and pyyaml: 21 packages and 292 MB of
  site-packages, against 61 packages and 951 MB for `[full]` (fresh venvs, Python 3.13).
  Sweeps, claims, `bencher compare`, `bencher ab`, `bencher evidence-rows`,
  `push_evidence` and `bencher.scorecard` work on it. **What to change:** if you plot,
  render HTML reports (`bencher <result.pkl> <dir>`, `save=True`), serve reports,
  optimise or write video, install `holobench[full]` -- in `requirements.txt`, write
  `holobench[full]`; in `pyproject.toml`, `"holobench[full]>=2"`. Without it, those
  features raise `FullInstallRequiredError`, which says the same. The old light recipe
  (`pip install --no-deps holobench` plus a hand-written list) still works but is no
  longer needed.
- **`import bencher` loads its public names on first use** (PEP 562 `__getattr__`), so
  `import bencher.scorecard` loads 159 modules in about 55 ms, down from 2325 modules in
  about 1.6 s on a full install. It no longer imports numpy, pandas, xarray, param,
  holoviews, panel or bokeh. `from bencher import X` and `bencher.X` work as before, and
  type checkers see the same names. The verdict and report-verification helpers that the
  scorecard needs moved to the stdlib-only `bencher.verdict` and
  `bencher.report_inventory`; `bencher.report_export` and `bencher.complete_report` still
  export them.

### Fixed
- **A cached `.rrd` opens in the viewer of the rerun release that wrote it.**
  `rrd_file_to_pane` used to pick the viewer from the installed `rerun-sdk`, or from
  the 0.39.0 fallback when none was installed. A recording cached under rerun 0.38
  then got a 0.39, 0.40 or 0.41 viewer. The viewer version now comes from the `.rrd`
  file header. An explicit `viewer_version` still wins. A header with no release
  version (a prerelease or dev build) falls back to the installed `rerun-sdk`.

## [1.152.0] - 2026-11-02

### Changed
- **The `rerun` extra accepts rerun-sdk and rerun-notebook 0.39, 0.40 and 0.41**
  (`>=0.39.0,<0.42`; before: `>=0.38.0,<0.41`). The window moves up one minor at each
  end, so rerun 0.38 is no longer supported. The default environment resolves 0.41.0;
  `rerun-mid` pins 0.40 and `rerun-floor` pins 0.39. With no `rerun-sdk` installed,
  the RRD viewer falls back to the new floor, 0.39.0.

## [1.151.1] - 2026-10-30

### Fixed
- **`to_scatter` draws `ResultFloat` results.** Its result-type filter still named
  `ResultVar`, which became a deprecated subclass of `ResultFloat` in the rename. A
  plain `ResultFloat` is not a `ResultVar`, so every scatter plot of a current sweep
  came back as `None` -- the "Plot Type: Scatter" gallery page included. The filter
  now takes `ResultFloat`, which still covers sweeps that use `ResultVar`.
- **A Pareto front of one design renders and saves.** When one trial dominated every
  other one -- and in every single-objective study -- `plot_pareto_front` chose a line
  plot along `pareto_rank`, but the squeeze had already dropped that one-value axis
  from the data, so `report.save()` raised `DataError: ... dimensions were not found:
  ['pareto_rank']`. The same fault hit any sweep with an input that took one value
  (`bounds=(x, x)`): its line plot failed to render, or, beside two categorical inputs,
  failed the save. Plot selection now counts only the inputs that took more than one
  value, so every plot is chosen for the axes its data has. Every reduction now drops
  those one-value inputs, not only the squeeze: with `repeats > 1` a one-value input
  beside two floats had raised `KeyError` from the heatmap. Under `over_time` the
  squeeze keeps `over_time`. The volume plot takes its axes from the counted floats.

## [1.151.0] - 2026-10-27

### Added
- **A Pareto front of four or more objectives is drawn as parallel coordinates.**
  `plot_pareto_front` used to draw a front only for two or three objectives, because
  past three there is no space to put one in. Now each objective gets a vertical axis
  of its own, side by side, and each design on the front is a faint line across them;
  the cursor's design is drawn thick on top, with its value written at each axis.
  Each axis is scaled from its own range, so unlike units share one height, and the
  true values go on as tick labels.

  Every axis is turned so its better end is at the bottom: a `maximize` axis runs
  larger values downward, a `minimize` one upward. Lines that run parallel between two
  axes are objectives that agree, and lines that cross are objectives that trade. The
  axis names say `(max)` or `(min)`, and the title says `(better is down)` when every
  axis has a direction; an axis whose direction is `none` or unknown is drawn bare,
  larger values upward. The directions come from the new
  `bencher_readout_scatter_directions` dataset attribute, which `plot_pareto_front`
  fills from the new `OptimizeResult.target_directions`; without it every axis runs
  larger values upward.
  `to_rerun_timeline(readout_scatter=...)` now takes any number of variables from two up.
- New gallery example `example_optimize_pareto_scrub_nd`: a quadcopter trading hover
  time, thrust-to-weight, mass, span and noise, with the five-objective front drawn as
  parallel coordinates and the cursor's design shown as a 3-D model.

## [1.150.0] - 2026-10-27

### Added
- **`bn.sprt` decides whether a test is flaky with Wald's sequential probability ratio
  test.** Give it a pass/fail callable and a `bn.SprtCfg(p0, p1, alpha, beta, max_runs)`;
  it runs until the evidence says `PASS` or `FLAKY` (or `INCONCLUSIVE` at the cap) and
  keeps the error rates within Wald's bounds `alpha/(1-beta)` and `beta/(1-alpha)`,
  unlike re-checking a Clopper-Pearson interval after every run. `bn.Sprt` takes one run
  at a time for callers that own the loop, and `Sprt.to_svg()` draws the walk as a
  standard-library-only scatter chart against the PASS and FLAKY lines. The result
  lists the run index of each failure, and `SprtCfg.runs_to_pass`, `flaky_window` and
  `expected_runs` give the run counts to budget for. `bencher/example/example_sprt.py`
  sweeps the true failure rate and plots the run count and the FLAKY rate (#1216).

## [1.149.0] - 2026-10-27

### Added
- **Self-host the rerun web viewer.** Set `BENCHER_RERUN_VIEWER_URL` to one or more base
  URLs with a `{version}` placeholder (for example
  `/_rerun/web-viewer@{version}/ https://unpkg.com/@rerun-io/web-viewer@{version}/`).
  The viewer page imports `index.js` from the first one that serves it, and the glue and
  the `.wasm` then come from that same place. The default is unpkg alone.
  `python -m bencher.rerun_web_viewer <version> <dir>` writes the npm package to
  `<dir>/web-viewer@<version>/`, checks it against the registry's sha512, and rewrites
  its one extensionless `./re_viewer` import so a plain file server can serve it (#1214).

## [1.148.2] - 2026-10-27

### Fixed
- **▲ and ▼ draw again in the evidence infographics on machines with Open Sans.** Open
  Sans has no triangles, and `font.family` was the generic `"sans-serif"`, which matplotlib
  expands to its first installed font only, so DejaVu Sans never filled them in and they
  rendered as an empty box. `font.family` is now the `FONT` list itself (#1213).

### Changed
- `pixi.lock` pins ty 0.0.91 to match `pyproject.toml`; 0.0.85 failed `pixi run lint` on
  an unknown rule (#1213).

## [1.148.1] - 2026-10-27

### Fixed
- **The embedded rerun viewer loads again on rerun 0.40.** Viewer pages import
  `@rerun-io/web-viewer` from unpkg instead of jsDelivr. The viewer fetches its `.wasm`
  from the same base URL, and jsDelivr refuses files over 50 MB; the 0.40.0 `.wasm` is
  54 MB, so every viewer failed with `Failed to fetch viewer Wasm: 403` (#1211).

## [1.148.0] - 2026-10-26

### Changed
- **The `rerun` extra accepts rerun-sdk and rerun-notebook 0.38, 0.39 and 0.40**
  (`>=0.38.0,<0.41`; before: `<0.40`). CI tests the floor and middle minors in the
  `rerun-floor` and `rerun-mid` environments and the ceiling in the default one.

## [1.147.0] - 2026-10-26

### Added
- **The run-order strip is optional.** `order="auto" | "always" | "never"` on
  `write_report`, `report_from_rows`, `report_from_results` and every `draw_*` that draws
  the strip, and `--order` on `bencher compare --report` and `bencher evidence-rows`. With
  `auto` (the default) the strip shows only for a design that is not simple (several
  shards, paired runs, an interleaved, ABBA or mixed order, several seeds, or a within-arm
  drift of at least the margin); otherwise the caption states the design in one line.
- **Each summary mark in an evidence graphic shows its value beside it**, in text ink:
  each arm's median bar (more digits when two medians would read the same), each forest
  row's change, each waffle arm's rate (`18/20 · 90 %`) and the difference, the sweep's
  change per point, the shift plot's medians and named deciles, the power bar's MDE and
  Δ, and each diagnostics trend's drift. No interval is drawn; the CI stays in the
  caption and the alt text.

### Changed
- **A view of one metric gives its change in the metric's unit** (scorecard panels,
  estimation, shift and power plots): base median × (ratio − 1), with the ratio CI
  converted the same way. A unitless positive metric stays in %, a binary one in pp, and
  views that share one axis across metrics (forest, sweep effect row, heatmap, table) keep %.
- **The estimation plot (G3) has no effect panel**: both arms, the ±Δ band and the median
  connector only.
- **Each evidence graphic is as wide as its content and its text matches GitHub's body
  text.** One metric is 490 px wide, several metrics or points 648 px (before: 800 px for
  all); the figure shows at 1.2 px per pt (ticks 13 px, labels 14 px, title 16 px, the big
  number 20 px, nothing under 12 px). A scorecard puts at most 3 arms panels in a row, in
  balanced rows.

## [1.146.0] - 2026-10-23

### Added
- **A statistical evidence report for a base/candidate comparison.** `bencher evidence-rows
  BASE.json CAND.json --report DIR` and `compare --report DIR` write `evidence.md` with
  infographics in light and dark: a scorecard, a forest plot, an estimation plot per moved
  metric, waffles for pass/fail metrics, sweeps, a raincloud + shift function when the tail
  moves, and power and diagnostics plots. Each decision reads the 90 % CI against a ±Δ
  margin (`bencher.evidence_stats`); the verdict glyph (▲ ▼ ≈ ?) and the big number carry
  it, and the caption and alt text give the CI exactly. `docs/statistical_evidence.md` is
  the spec; `bencher/example/example_evidence_gallery.py` writes a gallery of ten cases.
- **The evidence graphics show every run and draw no interval.** Every sample is a beeswarm
  dot, pairs are joined by still lines, each arm has a thick median bar, and the grey band
  is ±Δ on the metric's own axis. In the SVGs only three dashed lines flow, and only on
  ▲/▼: the median connector, the forest connector from 0, and the outline of the runs that
  changed outcome. Only `stroke-dashoffset` animates, `prefers-reduced-motion` stops it,
  and the PNGs are the still charts. The Markdown links the SVGs (GitHub serves a blob's
  `?raw=true` SVG as `image/svg+xml`); `--still-png` links the PNGs.
  `bencher.evidence_ref.push_evidence` publishes the images to `refs/bencher/evidence`.
- **`backend="svg"` draws charts a GitHub PR description can show.** The `line`, `curve`,
  `heatmap` and `bar` charts get svg twins drawn with matplotlib: self-contained SVGs with
  no script, font file or external link. Every swept dimension the chart does not show,
  `over_time` included, is drawn in the same SVG (see the small multiples entry below).
  Each twin declares its sweep shapes; other shapes fall back to the twin's own
  chart. `BenchResult.to_svgs()` and `BenchResult.to_svg_files(dir)` give the SVGs as
  strings or files. Any existing example draws with it unchanged:
  `example_x(bn.BenchRunCfg(backend="svg"))`. The docs gallery gets an "SVG Backend"
  section that runs existing examples this way when the docs build, and
  `test/test_svg_examples.py` runs every generated example with the svg backend.
- **The svg backend draws distributions, tables and `ResultDataSet` tables too.**
  `box_whisker` and `histogram` (auto-selected), and `violin`, `scatter_jitter`,
  `scatter`, `band`, `table`, `xy_scatter`, `xy_curve`, `xy_histogram` and `xy_hexbin`
  (by name in `plot_list`, or `to_svgs([...])`) get svg twins with their twins' shape
  rules. Distribution charts draw every repeat as a dot with a thick median line. The
  `xy_*` charts draw one frame per sample and take the twin's options (`x=`, `y=`,
  `column=`, `bins=`...) from the render keywords or the declared `container=` spec.
  `to_svgs()` with no chart list draws only the auto-selected charts.
- **The svg backend draws small multiples instead of an animation.** The dims a chart
  does not put on an axis now get one small panel per combination of values, all visible
  at once, with shared axes, colour scale, title and legend. A soft CSS highlight walks
  the panels in sweep order; it stops for `prefers-reduced-motion`, and no mark ever
  moves. Past `bn.MAX_SVG_PANELS` (12) panels the chart steps through them as frames, as
  before. `BenchRunCfg(svg_layout="grid" | "frames" | "auto")`, or `svg_layout=` on
  `to_svgs` / `to_svg_files`, forces either layout.
- **svg `volume` and `surface`.** `volume` (auto-selected, like its plotly twin) draws
  three float inputs as filled contour bands of the first two, one panel per value of the
  third, on one colour scale. `surface` (named-only) draws two float inputs as a 3D
  surface of the mean from a fixed camera, with every repeat as a dot, one panel per
  categorical value. Both keep their plotly twins' shape rules and fall back to them.
- **The svg backend draws with seaborn when it is installed.** A new optional extra,
  `holobench[seaborn]` (in the pixi dev environments), in a seaborn `svg_style` gives the
  svg charts one seaborn theme and draws the value and distribution panels with seaborn: a beeswarm of every
  repeat (a jitter strip when the dots would not fit), seaborn's boxes, violins, bars and
  lines, a density curve over the histogram, and heatmap cells with gaps and, when big
  enough, their values. The theme is applied per chart, never to global matplotlib state.
  In `"plain"`, or without seaborn, the svg backend draws exactly as before.
- **`svg_style` picks the look of the svg charts.** `BenchRunCfg.svg_style` and the
  `svg_style=` keyword of `to_svgs()` / `to_svg_files()` take `"seaborn-ticks"` (the
  default: seaborn's ticks style, white axes, no top or right spine, and its deep palette),
  `"seaborn"` (seaborn's darkgrid style) or `"plain"` (plain matplotlib, the same bytes as before). Every
  chart takes the style, the matplotlib-drawn table, `xy_*`, surface and volume included.
  Without seaborn every style draws `"plain"`, with one log warning. The docs gallery's
  "SVG Backend" section shows three existing examples in each style.

## [1.145.0] - 2026-10-22

### Added
- **`bn.ResultSVG`, a result type for SVG files.** The report draws each sample as a base64
  `<img>`, so an SMIL animation in the file plays. It is a sibling of `ResultImage`, not a
  subclass, and has the same storage spec. Rerun warns and skips it.

### Changed
- **The Cartesian sampling animation in each report is now an animated SVG, not an APNG.**
  `render_animation` writes `cartesian_*.svg`. Over 8 benchmark sweeps, the animation adds
  85% fewer bytes to a gzipped report and renders 87% faster. The gallery page
  `example_cartesian_animation` drops from 10315 KiB to 167 KiB gzipped. The PIL renderer
  functions `render_shape_to_image` and `TimelineShape.render_strip_image` are removed.
- A long stacked dimension (2 × 2 × 240) is 23% larger on disk than its APNG (3066 against
  2494 KiB), though 5× smaller gzipped. PR #1192 fixes this case.

## [1.144.0] - 2026-10-20

### Added
- **Python 3.14 support.** `requires-python` is now `>=3.11,<3.15`. A new `py314` pixi
  environment runs the full CI suite, and the CI matrix runs it next to `py311` and `py313`.

### Changed
- The conda `sqlite` pin is now `>=3.48.0,!=3.49.1` instead of `==3.48.0`. Python 3.14
  builds on conda-forge need a newer `libsqlite`, so the exact pin made `py314` unsolvable.
  The pin existed only to skip the broken 3.49.1 build, and it still skips that build.

## [1.143.0] - 2026-10-18

### Added
- **`bencher ab --images` links real charts in the PR body.** Opt-in; without it
  `evidence.md` stays text only. Each metric whose image shows more than its text chart
  gets a matplotlib PNG: every repeat with a box per swept point and the mean ± 1 std, or a
  heatmap of the percent change for two or more swept inputs. The PNGs and a CSV of every
  sample are pushed as one commit to `refs/bencher/evidence` on `origin`, a ref that no
  branch reaches, so `git clone` does not fetch them. Each run's commit sits on top of the
  last (re-made on the new tip when another run pushes first, never forced), so every run
  stays reachable. A throwaway repository makes and pushes the commit, so the local
  repository keeps no ref, no image and no unpushed commit. Only git plumbing builds the
  commit, so the work tree, index and `HEAD` do not change, and a `*.png filter=lfs` rule does not turn an image into a pointer.
  `evidence.md` links each image by its commit SHA
  (`https://github.com/<owner>/<repo>/blob/<sha>/<path>?raw=true`), which a PR page draws
  in public and private repositories, above the text chart and data block, which stay.
  With no GitHub `origin` or no push access, the images stay in `<out>/images/`,
  `evidence.md` stays text only, one line on stderr says so, and the exit status does not
  change. `write_evidence` takes the matching `images=ImageOutput(dir, publish)` argument
  (`ValueError` when `images.dir` is `png_dir`: the file names are the same),
  and `bencher.evidence_ref` holds the git side. `schema_version`, the existing keys,
  flags and exit codes do not change.

## [1.142.0] - 2026-10-17

### Added
- **Evidence is text only.** `evidence.md` never links an image: every chart is text that
  GitHub draws in the PR body, with no external resource. Each case that linked a PNG has a
  text form now. Two or more swept inputs get an emoji heatmap of the percent change,
  colored better or worse by the metric's direction, with one table per value of a third
  input (up to 6) or the mean over the rest. A repeat-to-repeat spread as large as the
  change gets the two lines with pale ±1 std lines (or ± std on text bars with no swept
  input). A negative value with no swept input, and swept values that do not print as
  distinct labels, get text bars in a `diff` fence. Any number of categories gets the
  category table. Points or inputs that only one side has get a table over the shared
  points and a "Left out:" line. Every metric ends with a `<details>` block holding a CSV
  of the points its chart shows.
- **Each compared metric carries the change with a 95% CI.** `compare_results` adds a
  `change` record to every entry in `metrics`: the mean difference (candidate − baseline),
  a bootstrap 95% CI, the method (`paired_bootstrap` over the per-point means when both
  sides swept the same inputs, `bootstrap` of the difference of means over repeats with no
  swept input), the sample counts and a `stat_verdict`: "improved" / "regressed" when the
  CI excludes 0, "equivalent within ±X%" when the whole CI lies inside
  `regression_percentage` of the baseline mean, "no significant change", "too few samples"
  (no CI) or "not comparable". The bootstrap uses a fixed seed, so the output is
  deterministic, and only numpy, so it works on a light install. `evidence.md` shows the
  change and its CI in each caption. The existing keys, `verdict` among them, and the exit
  status do not change; `schema_version` stays 1.
- **A radar chart for three or more metrics.** `evidence.md` draws one Mermaid
  `radar-beta` chart above the per-metric charts, each metric scaled so its baseline mean
  is 1. A metric with a zero, negative or non-finite baseline mean, or whose mean changes sign, is
  left off and named under the chart. The chart draws straight edges, no rings and thick
  strokes, so both curves read on GitHub's dark theme too.

### Changed
- **PNGs are opt-in.** `bencher ab` writes no PNG unless `--png-dir DIR` is given, and
  `write_evidence` and `bencher compare --markdown` write none without `png_dir` / `--png`
  (`--png-dir` is an alias of `--png`). `write_evidence_pngs`, `png_name`, the JSON schema
  (`schema_version` 1) and the exit codes do not change.
- **A numeric sweep is drawn as two lines.** The `evidence.md` chart for one numeric swept
  input draws the baseline as a grey "before" line and the candidate as a blue "after" line.
  The lines are named, so GitHub draws a legend, and the colors are fixed in the chart's
  front matter so both read on GitHub's light and dark themes. Before,
  the baseline was bars and the candidate a line in the default palette, which made the
  first series hard to see.
- **A categorical sweep is a table.** One string, enum or bool swept input gets a Markdown
  table, one row per category with before, after, the change and its 95% CI, instead of a
  chart that joined the categories with a line.
- **No negative bars.** With no swept input, a negative mean is drawn as text bars grown
  from 0 instead of an `xychart-beta` bar, which grows from the bottom of the axis.

### Deprecated
- **`--png-url-base` and `png_url_base`.** Still accepted, ignored, and warned about: the
  CLIs print a warning on stderr and the Python functions raise a `DeprecationWarning`,
  because there is no image to link.
- **`bencher.evidence.ImageOnly`.** The chart plan for "draw a PNG instead" still
  imports and builds, with a `DeprecationWarning`, but `plan_chart` never returns it.

## [1.141.0] - 2026-10-16

### Fixed
- **A claim on a metric the base does not have is judged.** `compare_results` kept only the
  metrics both sides measured, so a metric that a change adds, its chart and its claim
  vanished from `comparison.json` and `evidence.md` without a warning. The comparison now
  has a top-level `claims` list with one entry per claim the candidate declares, judged on
  the candidate, with the baseline's outcome or `null` where the baseline does not measure
  that metric. `evidence.md` lists the claims above the charts. A metric that only one side
  declares is named in `unpaired`, in a "Not compared" list in `evidence.md` and in a
  warning from `bencher compare` and `bencher ab`. `metrics` and the exit status do not
  change: a failed claim is reported, not enforced. When the two sides share no metric the
  compare still fails (exit 1) and no claim is judged; the error now names the metrics on
  each side. `schema_version` stays 1, because the new keys are additive.

## [1.140.0] - 2026-10-15

### Added
- **A result variable can declare a claim.** `bn.ResultFloat(units="m", claim="< 0.7")`
  says what a change is meant to make true; `<`, `<=`, `>`, `>=` and the range `low..high`
  are accepted, and an unreadable claim raises where the class is defined. The claim is
  judged on every sample, repeats included, so it holds only if the worst sample satisfies
  it. `result_to_dict` reports the outcome, the worst value and the inputs it came from;
  `compare_results` reports it for the baseline as well as the candidate. `schema_version`
  stays 1: the `claim` key is additive, and only a breaking change to the shape bumps it.
- **`bencher compare` writes evidence for a pull request.** `--markdown PATH` writes a block
  to paste as a PR's Evidence section: per metric, a Mermaid `xychart-beta` chart with the
  baseline as bars and the candidate as a line, and a caption with the verdict, the values,
  the claim outcome on each side and each side's revision. A metric that a Mermaid chart
  cannot show honestly (two swept inputs, a spread as large as the change) links a PNG
  instead. `--png DIR` writes one PNG per metric with a ±1 std band and the claim drawn in,
  and `--png-url-base URL` points the Markdown's image links at where the PNGs were pushed.
  `--json` is now optional when either is given. `bn.write_evidence` is the Python form.
- **`bencher ab -- <command>` measures a change before and after.** It runs the bench
  command on the base revision (the merge-base with `origin/HEAD` unless `--base` names
  one) in a temporary `git worktree`, then on the working tree as it is, and writes
  `base.pkl`, `candidate.pkl`, `comparison.json`, `evidence.md` and the PNGs into `--out`.
  Each side runs with the caches off, because the caches are keyed by inputs and would
  otherwise answer the candidate with the base's samples. A failed side exits 1, names
  itself and keeps its log.
- **`BENCHER_RESULT_PATH`, `BENCHER_NO_CACHE` and `BENCHER_NO_SHOW`.** A launcher can ask
  any bench process to save its collected result to a path, to run every sweep with the
  result and sample caches off, and to show no report, without editing the bench. The last
  matters because `bn.run`'s default live report server keeps a non-interactive process
  alive after the bench finishes.

### Fixed
- **`bn.load_result` loads a result saved by a script.** A sweep class defined in the
  script that ran it was pickled as `__main__.<Name>`, which no other process has, so
  `bencher compare` and `bencher <result.pkl>` failed on such results. A placeholder now
  stands in for the missing class; the data, result variables and claims load intact.

## [1.139.0] - 2026-10-13

### Added
- **The rerun backend draws a ±1σ band around a mean.** With `repeats > 1`, a numeric
  result var is logged as rerun's `Measurements` archetype: the mean across repeats
  with its variance, which a time series view draws as a line in a translucent band one
  standard deviation wide each side. This is the rerun counterpart of the `hv.Spread`
  band on a holoviews curve. A point with one valid repeat has no std, so it gets the
  line and no band. The result var's units go to the legend and tooltips.
- `example_rerun_repeats_band` in the Rerun Integration gallery: a noisy sine swept with
  `repeats=8` on the rerun backend, drawn as the mean line in its ±1σ band.
- **The rerun mapped viewer opens on the `log_tick` timeline.** rerun still records
  `log_time` on every row, and the viewer opened on it, so a line graph's points were
  spaced by logging time instead of by sweep index. The blueprint now pins `log_tick`.

### Fixed
- **The rerun backend logged nothing for a numeric result var when `repeats > 1`.** The
  squeezed dataset it mapped kept the `repeat` dim, so every one-value-per-cell read
  failed with "can only convert an array of size 1 to a Python scalar" and the line
  graph, scalar and bar chart came out empty. Numeric vars are now reduced to their mean
  and std across repeats first.

### Changed
- **The rerun window moves up a minor at each end, to 0.38 and 0.39: `rerun-sdk` and
  `rerun-notebook` are `>=0.38.0,<0.40`.** `Measurements` first shipped in 0.38. The
  default environment resolves 0.39.0 and `rerun-floor` pins 0.38 (0.38.1).
- **`bencher.utils_rerun.rerun_chunk_api()` is removed.** It chose between
  `rerun.chunk` and `rerun.experimental` for `Chunk` and `RrdReader`, because 0.37 had
  no `rerun.chunk`. Every rerun in the new window has it, so callers import from
  `rerun.chunk` directly.
## [1.138.0] - 2026-10-12

### Changed
- **Ruff replaces pylint.** `ruff.toml` selects `ALL` under `ruff>=0.16.10,<0.17`, each
  rule left off says why, and `pixi run lint` runs ruff and ty. The library is fully
  annotated; `plot_sweep` and `sweep_sequential` take any sequence for `input_vars` and
  `result_vars`, and a `Parameter`-keyed mapping for `const_vars`.
- **Input checks raise `TypeError`, not `AssertionError`**: a non-list
  `override_defaults`, and `ResultFloat(units=...)` with a non-`str` unit.
- **`bn.curve` raises `ValueError` when its x and y lengths differ.** It used to drop the
  extra points silently.
- The optuna Pareto message, the `zip_results1D*` output and the `file_server` messages
  go to `logging` instead of stdout. `Shape._deep_copy` is now `Shape.deep_copy`.

### Fixed
- **A loaded or cached result kept its `ResultReference` plot.** `save_result` and the
  result cache drop the referenced objects, so the `panes` plot raised `IndexError` and
  was removed from the report. It now shows a placeholder that says the object was not
  persisted. An over_time history cell shows the same placeholder instead of the latest
  run's object, and a run that did not record the reference leaves a gap.
- **`to_holomap_list` returned an empty column.** It built each HoloMap and dropped it.
- **The optuna NaT guard never fired.** It checked `isnull`, which `pd.NaT` lacks; it now
  uses `pd.isna`.

## [1.137.0] - 2026-10-08

### Fixed
- **`TimeSnapshot` and `TimeEvent` raised a `ParamDeprecationWarning` on every
  construction.** `TimeBase` forwarded `compute_default_fn=None` to `param.Selector`,
  and param warns whenever that argument is not `Undefined`, so an explicit `None`
  warned too. The argument is no longer declared or forwarded, and `TimeBase` options
  after `objects` are now keyword-only, so an old positional call raises `TypeError`.

## [1.136.0] - 2026-09-25

### Added
- **`SampleOrder.ROUND_ROBIN`.** Measures every point once per round, one round per
  repeat, instead of every repeat of a point back to back. A long sweep's drift over time
  is then spread across its points rather than confounded with whichever ran last. It
  changes only the sampling order: the dataset, plots and cache keys match `INORDER`.

## [1.135.0] - 2026-09-24

### Added
- **`example_rerun_over_time.py` is runnable.** It was only the support class for the
  generated rerun examples, so running it did nothing. It now tracks the controller over
  four runs under `PaneLayout.tabs` and launches the report.

### Changed
- **A rerun result's history follows `pane_layout`.** With `over_time` and more than one
  time point, a `ResultRerun` rendered its history as a row of labelled viewers whatever
  the layout, so a bench keeping ten runs laid ten live viewers side by side. Under
  `PaneLayout.tabs` (or `tabs_and_grid`, where over_time is the outermost dimension left)
  each time point is now a tab named by its time label, open on the latest run. `grid`
  keeps the row.
- **The shared `ControlSystemSweep` keeps the last three rerun recordings instead of two**,
  so the generated rerun examples that build on it show three.

## [1.134.0] - 2026-09-22

### Added
- **A run can publish its own frozen report.** `BENCHER_REPORT_DIR` let a launcher
  outside the process ask for a complete report, but nothing let it ask for that report
  to be *published*: `publish=True` calls the in-process `Publisher` protocol, which only
  a benchmark's own source can wire up, so every out-of-process launcher had to find the
  frozen directory afterwards and run `bencher publish` against it. `BENCHER_PUBLISH_STORE`,
  `BENCHER_PUBLISH_PREFIX`, `BENCHER_PUBLISH_HTTP_BASE` and the optional
  `BENCHER_PUBLISH_RECEIPT`, `BENCHER_PUBLISH_EXPIRY_DAYS` and
  `BENCHER_PUBLISH_MINIMUM_REMAINING_DAYS` configure the same target the CLI takes, and
  `bn.run(..., publication=PublicationTarget(...))` is the in-process form. Publication
  enables the complete export by itself, freezing to a temporary directory that is removed
  on success and kept, named in the raised `PublicationFailed`, on failure. A partially
  configured environment is an error rather than a silent skip.
- **Execution provenance can come from the environment.** `Execution` has carried
  `source_revision`, `workflow`, `workflow_run`, `lane` and `attempt` since complete
  reports existed, and `Execution.start` documents that the launcher is the thing that
  resolves them — but the only way to supply them was `execution_context(...)`, inside
  the benchmark process. A launcher that is a *different* process (a CI job, or a
  wrapper that runs `python bench.py`) knows the revision and had no way to say so, so
  every out-of-process run froze a `report.json` whose provenance was entirely `null`.
  `BENCHER_SOURCE_REVISION`, `BENCHER_WORKFLOW`, `BENCHER_WORKFLOW_RUN`,
  `BENCHER_LANE`, `BENCHER_ATTEMPT` and `BENCHER_DISPLAY_LABEL` fill exactly those
  fields. An explicit argument still wins, an empty variable is an absent one, and
  bencher still runs no subprocess and infers no revision of its own.

### Changed
- **`bencher.publishing.Publisher` is now `CompleteReportPublisher`.** Two public
  classes were called `Publisher`: the protocol in `bencher.bench_report`, exported as
  `bn.Publisher`, which a run calls in-process with a live report, and the concrete
  class that commits an already-frozen report directory to an object store. The two do
  different jobs at different seams, and sharing a name made every discussion of "the
  publisher" ambiguous and every `grep` useless. The protocol keeps its name, since it
  is the one downstream projects implement; the concrete class is renamed, with no
  alias left behind — a name that still resolves is a collision that still exists.

### Fixed
- **`GcloudStore` authenticated under whatever interpreter the caller had.** `env`
  defaulted to a copy of `os.environ`, which `_auth` passed to
  `gcloud auth print-access-token`. gcloud ships its own interpreter, so an inherited
  `PYTHONPATH` — a sourced ROS 2 workspace, a venv — put a foreign standard library
  ahead of its own and it failed to start, and the store reported "gcloud
  authentication failed", pointing at credentials that were fine. `PYTHONHOME` is
  dropped alongside it: gcloud's POSIX wrapper unsets that one itself, but neither
  variable is ever right for a subprocess that is not this Python.

## [1.133.0] - 2026-09-17

### Added
- `pane_repeat_subsampling_divisions` on `BenchRunCfg`, and a
  `repeat_subsampling_divisions` argument on `to_dataset`, `to_hv_dataset`,
  `map_sample_panes`, `to_panes` and `select_subsampling_divisions`. Display-side
  subsampling skipped the `repeat` dimension unconditionally, so a sweep that
  measured five repeats per cell had to render five panes per cell — there was no
  way to ask for fewer without dropping cells from the sweep or repeats from the
  statistics. The new resolution is independent of `subsampling_divisions`: every
  repeat is still sampled and still counted by the summary statistics, and only the
  panes are thinned. Defaults to None, which keeps a pane per repeat as before.
  The repeats are taken leading rather than spread across the range -- a swept
  variable's endpoints mean something, an interchangeable draw's do not -- via the new
  `leading_subsampling_divisions`, beside the existing `with_subsampling_divisions`.

### Changed
- **The rerun window moves up a minor at each end, to 0.37 and 0.38: `rerun-sdk` and
  `rerun-notebook` are `>=0.37.0,<0.39`.** The default environment resolves the newest
  release in it (0.38.1) and `rerun-floor` now pins 0.37 (0.37.2), so both jobs move
  together and 0.36 is no longer claimed. What bencher touches of the alpha surface —
  `RrdReader.recordings/stream`, `Chunk.to_record_batch/with_entity_path`, the blueprint
  types the timeline builds — is unchanged between the two, so they stay interchangeable
  here; `pixi run test-rerun` passes in both environments.
- **`Chunk` and `RrdReader` are imported from `rerun.chunk` when the installed rerun has
  it.** 0.38 moved both out of `rerun.experimental` and left aliases that warn on every
  access and are scheduled for removal; 0.37 has no `rerun.chunk` at all, so neither path
  alone spans the window. `bencher.utils_rerun.rerun_chunk_api()` asks the installed
  rerun which one it is and every caller goes through it — the rerun suite dropped from
  ~2770 warnings to 6, and the next minor bump is a one-line deletion rather than a hunt
  through five import sites.
- The no-metadata viewer fallback follows the floor up to 0.37.0. It only fires with no
  `rerun-sdk` installed to read a version off, where the window's floor is still the best
  guess available.

## [1.132.0] - 2026-09-13

### Added
- Conditional remote object operations, paginated listing and explicit renewal
  outcomes via `LocalStore` and `GcloudStore`. GCS reads bind bytes to generation
  and metadata version; renewal verifies rewritten bytes, metadata and storage age.
- Immutable complete-report publication with entry-page-last commit, verified
  create-only retries and stable JSON receipts, exposed through `bencher publish`.
- Single-object HTML pointers with bounded CAS retries, execution-time ordering
  and caller-supplied deployment ordering and eligibility.
- Manifest-aware local scorecard discovery with explicit frozen-page links,
  separate configuration and lane records, and labeled report-time trends.

## [1.131.0] - 2026-09-13

### Added
- Complete execution export with `BenchReport.save_report()`, bundled
  `save_results()` rendering and `bencher ... --report`. Frozen UUID directories
  inventory tabs, per-result summaries and referenced local media with byte sizes
  and SHA-256 digests. Retries verify and reuse existing output.
- Collection-time UTC provenance and opt-in UUID history events, with separate
  display labels and launcher-supplied workflow, revision, lane and attempt.
- Shared runner complete-report mode via `report_directory` or
  `BENCHER_REPORT_DIR`, preserving every requested sweep and its collection keys.

## [1.130.0] - 2026-09-11

### Added
- `HistorySnapshot` exports, merges and transactionally restores native history
  records for trusted transfers. Concurrent snapshots retain distinct executions;
  conflicting data and incompatible machines or configurations raise.
- `BenchRunCfg.history_namespace` isolates machine baselines without changing
  configuration keys. `time_event_metadata` records execution provenance and
  timestamps independently of categorical event IDs such as UUIDs.
- Scorecards accept an explicit `generated_at` timestamp for reproducible
  publication retries.

## [1.129.0] - 2026-09-11

### Changed
- **The pane group renders first in a report.** `panes` — the rerun viewer, images and
  videos — was the last of the auto plugins, so on a sweep whose subject is a per-sample
  recording the viewer you read the sweep off sat underneath every heatmap and bar chart
  the sweep drew. It now leads: the pane group shows the sample itself, and every chart
  below it is derived from those samples. `plot_list` was no help here, being an include
  filter rather than an order, and the workaround downstream was to re-render `panes`
  through `extra_panels` and `remove_plots` on every sweep that wanted it.

  Mechanically the two `("panes", ...)` specs move to the front of `_builtin_specs()` in
  `bencher/plugins/builtins.py`; priorities are positional, so panes take 100/95 and every
  chart type shifts down 10 keeping its relative order. The two stay adjacent with panel
  above rerun, because priority is also what arbitrates between two backends implementing
  the same chart type — that is what keeps `BenchRunCfg(backend="rerun")` a backend swap
  rather than a different report. No flag: a report layout default is not a compatibility
  surface, and the order is still overridable per sweep through `plot_callbacks`.

  The pane group is also lifted out of the final grid into its own report section,
  placed after `extra_panels` and **before** the Aggregated View and Over Time
  sections. Plugin priority cannot reach that: it orders one `to_auto` call, and
  `to_auto_plots` composes the tab a level up, so on a sweep with `aggregate=` set the
  viewer still landed below curves derived from the very samples it shows. Regression
  and `extra_panels` keep their place above it — regression is a warning and
  `extra_panels` is the caller's own injection, so both outrank a default layout — and
  the sweep summary stays at the top of the tab.

  The caller's own `to_auto` arguments still decide: `plot_list`, `remove_plots` and
  `numeric_only` are merged, not overwritten, so a caller who excludes the pane group
  gets it nowhere and one who restricts `plot_list` to a chart type does not get it
  back. A sweep with no pane-typed result var gets no section at all — no empty pane,
  no stray heading, and no "No Plotters are able to represent these results", which
  still appears on a report that genuinely has nothing to draw.

## [1.128.0] - 2026-09-10

### Added
- **A three-objective Pareto front is drawn in a rerun 3-D view.** Two objectives make
  a trade that can be drawn flat, and `plot_pareto_front` draws it on a frame this
  package logs as geometry, because rerun has no chart with two free axes. Three
  objectives have no such plane at all: any one projection hides a whole direction of
  the trade, and which pair you happen to plot decides which designs look good. So a
  three-objective front goes in the thing rerun *does* have — a real 3-D view, one
  point per design in a cube the reader can orbit, the cursor's own design picked out
  and labelled as the slider walks the front.

  Each axis is mapped onto the same edge length, so three unlike scales — degrees
  against decibels against a count — do not put the whole front in one sliver of the
  view, and the true values go on as tick labels. No grid and no wireframe cage:
  rerun's own view supplies depth, occlusion and an orbit camera, and a box in front
  of the points fights all three. The front is not joined into a curve either, the way
  the flat one is where its samples are ordered — a three-objective front is a
  surface, so a line through it in tick order would draw a path and not the shape.

  `to_rerun_timeline(readout_scatter=(x, y, z))` asks for one on any sweep whose
  samples carry three such values, and `bencher_readout_scatter` takes two or three
  names. A two-objective front is unchanged.
- New gallery example `example_optimize_pareto_scrub_3d`: a finned heat sink trading
  thermal resistance against back-pressure against metal, with every design on the
  resulting front drawn and the front itself turnable.

### Changed
- A read-out view now carries what *kind* of plot it is as one field rather than 2-D
  bounds beside a set of view kinds. The layout asks both "which view class" and "how
  much height", and with the two apart a view could answer them inconsistently — a
  plot rendered into the sliver of height meant for a legend.

### Fixed
- **An axis was labelled past its own end.** `_nice_ticks` documents that ticks
  outside the range are dropped and kept one up to half a step beyond it. The flat
  plot absorbed that inside its frame; the 3-D box has none, so the stray label
  projected past the end of the axis line and landed on the axis name.
- **`readout_scatter="xy"` was read as the axes `x` and `y`.** A string is a sequence
  of its own characters, so it passed the arity check, drew nothing, and silently
  suppressed the dataset's own request — the failure an empty request is already an
  error for. It is now a `TypeError`.
- **A second Pareto front was served the first one's samples.** `pareto_rank` is a
  position on one front, not the design at that position, and neither cache key can
  see which designs the ranks stand for — `hash_persistent` is built from the sweep's
  own vars and the per-sample key from its job args, whose only input here is the
  rank. So with `cache_results` or `cache_samples` on, a second front over the same
  bench replayed the first's data under the second's coordinates: every number, every
  image and every scene at rank *n* belonged to a different design than the read-out
  beside it named. Since the sample cache is on disk, the collision held across runs.
  Both caches are off for the front sweep now, beside the thinning already neutralised
  there for the same reason.
- **A readout-scatter axis that is not numbers took the whole report down.** A design's
  *name* is a per-sample value like any other, and `readout_scatter=` is a pair of
  names with nothing typing them, so naming one reached `astype(float)` and killed the
  benchmark run. It now warns and draws no scatter, which is what both sibling guards
  already did.
- **A boolean design input became an axis of its own on a front.** Bool coordinates
  were rebuilt from a bare list, which xarray reads as a new dimension — a no-op for a
  bool that *is* a dimension, and wrong for one riding on the rank. `boost` came out as
  an axis as wide as the front with every label the same, dropped out of the timeline
  read-out, and went into the plot-type deduction.
- **A Pareto front could not run at all under `Executors.MULTIPROCESSING`.** The front's
  worker was a closure, which a process pool cannot look up in the child.
- **A warm-seeded trial's single sample was stamped as the study's aggregate.** Warm
  start seeds one trial per recorded sample, and those compete on the front against
  aggregated ones, so `plot_pareto_front` labelled a raw value `{target}_{agg_fn}`.
  The value the study ranked genuinely is not the aggregate, so the front now says so:
  seeded trials are marked, and a front carrying one warns which ranks they are.
  Warm start seeding un-reduced samples into an aggregating study is a defect in
  `optimize` itself and is left for its own change.

## [1.127.0] - 2026-09-10

### Added
- **A Pareto front can be scrubbed, one design per tick.** `Bench.plot_pareto_front`
  lays a study's front out as a sweep over a new dimension, `pareto_rank` — the front
  ordered along one objective, best first — and re-evaluates the worker at each rank, so
  the front gets whatever a sweep gets: the objectives as curves along it, and any media
  the worker records tiled one pane per design or, under `backend="rerun"`, on one
  timeline whose cursor walks the front. Optuna's own drawing of a front is a scatter,
  which says what each design *scored* and nothing about what it *is*; for a design whose
  worth is a shape or a scene, that is the half the choice turns on.

  The dimensions the study aggregated over (`optimize(aggregate=...)`) are swept beside
  the rank at the values the study looped, so a design is shown under every condition it
  was judged across rather than one of them. The searched inputs are not dimensions — a
  front is not a grid — so they ride on `pareto_rank` as coordinates, one value per rank,
  and so does each objective's aggregated value. The front is never thinned: a rank is a
  design, so `subsampling_divisions` and `samples_per_var` are ignored there. Result vars
  default to everything the worker declares rather than the study's objectives, since
  what makes a front worth walking is usually the result the study could not rank on.

  A single-objective study has a front of one, so this is also how its winner is
  rendered.
- **The front plots itself under the slider.** A two-objective `plot_pareto_front`
  stamps its objectives on the dataset, and the rerun timeline draws them as a scatter
  in the read-out strip: every design a point, the cursor's own picked out and labelled.
  Dragging the slider then says both which design is on screen and where along the trade
  it sits, which the scene alone cannot. `to_rerun_timeline(readout_scatter=(x, y))`
  asks for one on any sweep whose samples carry two such values; the dataset attribute
  `bencher_readout_scatter` is the same request made by the sweep's producer.

  It is drawn as a plot, not dropped into a bare 2-D view: rerun has no chart with two
  free axes (its time series takes the timeline as x), so the values are mapped onto a
  fixed box and the title, axes, gridlines, round-number tick labels and axis names are
  logged as geometry around it, larger values upward. Each axis name sits with its own
  axis and the title above both, `bencher_readout_scatter_title` naming the plot —
  `plot_pareto_front` stamps "Pareto front" — since only the sweep's producer knows what
  the set of samples is. The cursor's point is labelled with its actual values, since
  hover on the box reports positions, and the front is joined into a curve where the
  samples are in order along x. The read-out strip grows to hold it.

  The cursor's reading is logged apart from its marker: rerun paints a label in its
  entity's colour, so the marker's colour cannot also be the text's without one of the
  two being wrong. The marker keeps the highlight colour, the text is black, and draw
  order keeps the marker above the set it is picked out of.

  The plot is coloured for a light ground, because rerun's *web* viewer — the one a
  published report embeds — renders light while its desktop viewer renders dark, and
  nothing in the data model is theme-aware. A pale label was invisible in a report.
- **A two-objective `plot_pareto_front` adds optuna's own Pareto plot to the front's
  tab**, every trial the study ran as a point, dominated ones included, so the walk along
  the front is read against the search that found it.
- **`OptimizeResult.pareto_trials(objective=None)`**, the front ordered along one
  objective rather than in the order optuna happened to find it, plus
  `OptimizeResult.searched` and the new `aggregation` field recording what a trial's
  value actually means — which dimensions were looped inside a trial and what combined
  them, with `None` for a study whose trial value is one sample.
- New gallery example `example_optimize_pareto_scrub`: an antenna array whose element
  spacing trades beam width against side lobes, searched on both, with every design on
  the resulting front drawn and walked by one slider.

### Fixed
- **A study narrower than the sweep that seeds it now warm-starts.** Trials were built
  with every objective the *sweep* recorded, so `optimize(result_vars=[one])` on a worker
  declaring two directional results offered the study trials carrying two values against
  its one direction. Optuna rejected them, the rejection was swallowed, and it read as a
  study with nothing cached rather than as a mismatch. `bench_results_to_optuna_trials`
  takes the study's targets and projects onto them, refusing an objective the sweep never
  recorded rather than seeding a wrong slot.

### Changed
- **The rerun timeline stores what a branch's samples have in common once.** Composing
  a sweep of recordings forwarded every sample's every chunk, re-indexed onto its tick,
  so a benchmark that draws a robot of a quarter-million triangles and then moves a
  sensor across it stored the robot once per tick: a nine-view, four-tick front of such
  recordings was 153 MB, of which the robot was nearly all. An entity whose content is
  identical in every sample of a branch (by digest, row ids aside) is now logged once,
  static, and the per-tick chunks carry only what changes. Static is the form the
  cursor-pinned views can see at every tick, and it is only used where it is exact: a
  branch missing a sample at any tick, or an entity with a timeline of the benchmark's
  own, keeps every tick separate. The recording's size then follows the number of views
  rather than the length of the sweep.
- **The rerun timeline's read-out also names the coordinates riding on the timeline
  dimension.** A sweep over a *set* of designs rather than a grid carries what makes each
  sample itself as coordinates on the swept dimension, and the ticks cannot show them:
  `#3` says nothing about the design at rank 3. Those dimensions now get a text read-out
  listing the dimension's own value and everything riding on it, so parking the cursor
  says which design is on screen. It is written as a markdown bullet per field rather
  than one line of them: a design carries its whole parameter set here, and run together
  with separators that is a paragraph to scan rather than a list to read. A plain sweep
  whose ticks already carry its values is unchanged — it still gets no read-out.

## [1.126.0] - 2026-09-08

### Added
- **A sweep can be scrubbed on a rerun timeline.** `to_rerun_timeline` writes every
  sample of a sweep into one recording at the same entity paths, indexed by a rerun
  timeline named after the swept variable, so dragging the cursor sweeps the parameter
  one sample per tick. Any result type goes on the axis, through the same archetype
  mapping the rerun backend already used for its entity tree — images as
  `rr.EncodedImage`, numbers as `rr.Scalars`, strings as `rr.TextDocument` — and a
  `ResultRerun` has its cached `.rrd` chunks re-indexed, keeping any timeline the
  benchmark recorded *inside* a sample so that can still be scrubbed within the tick it
  sits on. Each result variable gets its own view, so an image swept beside a metric
  reads as a picture and a time series of the sweep under one cursor.

  The axis is a tick counter, not a clock: rerun labels a sequence index `#3` with no
  unit, and where the coordinates are whole numbers the ticks *are* those numbers, so a
  polygon with three sides sits at `#3`. Where they are not — fractional floats,
  categories — the ticks count the samples and the parameter's real value is plotted
  against them in a read-out view of its own. `index=bn.TimelineIndex.duration` asks for
  the old time axis instead, the only encoding that shows a non-uniform sweep as
  non-uniform; `position` always counts.

  Only one dimension can be time. Rerun timelines are independent axes rather than a
  joint index — a latest-at query resolves on the timeline being viewed and ignores every
  other one — so a 2-D sweep cannot become two scrubbers. The remaining dimensions are
  peeled onto the entity tree, one branch and one view each, all advanced by the single
  shared cursor: one dimension animates, the rest tile. The timeline stays one sample per
  tick at any dimensionality; what grows is the view count. By default the timeline is
  the longest *numeric* dimension, since a three-value colour axis makes a poor
  continuum; `timeline_dim=` chooses.
- New gallery example `example_rerun_backend_choice`: the existing polygon sweep,
  unchanged, rendered by each backend in one report.

### Changed
- **`BenchRunCfg(backend=...)` is a rendering preference rather than a separate report,
  and now actually takes effect.** It swapped the whole plot-callback list for a
  rerun-only report, and only on sweeps that had no callbacks of their own — so any
  sweep that added its own (the polygon example, for one) ignored the flag silently, and
  where it did fire it produced a different report rather than the same one drawn
  differently. The flag is now threaded into plot selection by `to_auto_plots`, where the
  registry has always applied a preferred backend per chart type: a chart type the
  preferred backend implements renders through it, and every other chart type keeps its
  best other implementation.

  `panes` is the first chart type both backends implement — panel tiles a sweep's media
  samples one pane per sample, rerun lays them on the timeline described above — so the
  same sweep now renders either way with nothing but the flag changing.

  **Migration:** the all-rerun entity-tree report is unchanged but is no longer what
  `backend="rerun"` selects. Ask for it by callback:
  `plot_sweep(..., plot_callbacks=[bn.BenchResult.to_rerun_plots])`.

### Fixed
- **`log_time` no longer rides along into a composed timeline recording.** Rerun stamps
  it on every `log()` call and `set_time` cannot overwrite it, so a directly-logged
  result var arrived carrying a wall-clock axis on which the whole sweep is a
  sub-millisecond blip, offered to the viewer beside the sweep axis. Those logs are now
  staged in a recording of their own and forwarded through one rewrite pass, which costs
  a single extra file for the whole composition rather than a rewrite per sample.
- **A golden-hash render test no longer depends on which fonts the host has installed.**
  `test_cartesian_pil_renderer.py::TestDrawRegression::test_timeline` was the one
  pixel-hash test whose shape draws text, and `_get_font` picks DejaVu, then Liberation,
  then Pillow's built-in, whichever is present — so the hash recorded on a box with
  DejaVu failed on a box with only Liberation, with nothing in the failure to say the
  fonts were the difference. The hash now covers the film chrome with labels off, which
  is byte-identical under four different fonts, and a companion test asserts what the
  renderer is actually responsible for: that the labels change the reserved label band
  and nothing above it.

## [1.125.0] - 2026-09-05

### Changed
- **The default plot size is 550px square, down from 600px**, and the number lives in one
  place — `holoview_result.DEFAULT_PLOT_SIZE` — instead of being repeated by each plotter
  that sizes its own figure. A sweep that sets `plot_size`/`plot_width`/`plot_height` is
  unaffected; every report that did not is 50px narrower per plot.

### Fixed
- **Regression results are laid out as a report section instead of loose panes.** The
  overlays were appended straight into the report `Column`, one per variable, so a
  two-metric sweep opened with two full-width plots stacked above everything else and
  nothing marking where the block began or ended. It is now built like `Aggregated View`
  and `Over Time`: a `### Regression` heading and the summary table in one pane — with a
  line saying how many metrics regressed — then the per-variable overlays composed with
  the sweep's `pane_layout`, side by side under `grid` and a tab each under `tabs`, and
  sized from `plot_size`/`plot_width`/`plot_height` so they match the charts below them.
  `RegressionResult.render_overlay` passes `width`/`height`/`fig_inches` through to make
  that sizing possible.
- **The regression overlay lines up with the charts below it on a sweep that sets no plot
  size.** It draws its own `width`/`height`, so `hv.opts.defaults` — where every other
  plot picks up its size — never reaches it, and its own 700px default left it hanging
  over the right edge of the column. It now falls back to `DEFAULT_PLOT_SIZE`. Height
  keeps the overlay's shorter default: it is a time series, not a square. `SurfaceResult`
  and `VolumeResult` size their own plotly figures for the same reason and read the same
  constant.
- The **"Over Time" heading no longer strands itself over nothing.** It was appended
  before the bands were built, so a sweep where every band was suppressed — a regression
  overlay already draws that variable's history — got a heading with no plot under it.
  The bands are built first and the heading only goes in if there is something to head.
- **A band could vanish under an overlay that was never drawn.** `BandResult` and
  `to_auto_plots` each carried their own copy of the "does this variable get an overlay"
  test and the two disagreed: for a single-snapshot sweep `BandResult` dropped the band
  while `to_auto_plots` drew no overlay, leaving the variable with neither. Both now read
  `BenchResultBase.regression_overlay_vars()`, which is the one place that predicate lives.

## [1.124.1] - 2026-09-04

### Fixed
- **`backend="rerun"` renders `ResultRerun` recordings instead of dropping them.** `to_rerun`
  dispatched every result var through the scalar renderers — line graph, bar chart, tensor —
  none of which has a `ResultRerun` case, so a recording's `.rrd` *path string* reached the
  bar-chart renderer and died on `float(path)`. The run exited 0 and the report showed the
  scalar charts with none of the recordings; one `WARNING` per sample was the only signal.
  Result vars now split by family: everything scalar is mapped onto the entity tree exactly as
  before, and each `ResultRerun` has its per-sample recordings merged by
  `RerunSummaryResult.to_rerun_grid_ds` into a viewer of its own — the composition `rerun_grid`
  already performed, reused rather than reimplemented. A declared `container=` still wins over
  the viewer, and the pane keeps the result var's own `width`/`height`. Two viewers rather than
  one merged recording: composition re-roots entity paths and regenerates the blueprint from
  inferred archetypes, which would discard the grid-per-categorical-dimension layout
  `_build_blueprint` exists to produce.
- A result var asked for **by name** hit the same bug. `to_dataset` accepts a result var either
  way, so `to_rerun(result_var="rec")` arrived as a `str`, which no `isinstance` check can
  classify. Names now resolve to their declared `Parameter` before anything partitions them,
  and a name matching no result var raises there instead of surfacing as an xarray `KeyError`
  two frames later.
- A recordings-only sweep that recorded nothing no longer returns an empty `pn.Column`, which
  rendered as a hole in the report: the mapped viewer is skipped when there is nothing to map,
  and nothing replaced it. It now names the vars that came up empty, and the warning stopped
  claiming a cause it cannot know — a recording goes missing both when a sample was never taken
  and when its `.rrd` has left `cachedir`, and only the second is the reader's to act on.

### Added
- `example_rerun_backend` in the Rerun Integration gallery: a sweep whose scalar and whose
  recording come from the same sample, which is the combination that used to drop. The rerun
  backend is now documented in `docs/how_to_use_bencher.md`, including the two hooks for
  choosing a merged viewer by hand — `rerun_summary` and `rerun_grid` are named-only plot types
  and `BenchRunCfg` has no plot-selection knob, so `plot_callbacks=` is the only route to them,
  and the callback has to be defined at module scope because the list is pickled into the
  result cache.

## [1.124.0] - 2026-09-03

### Changed
- **The rerun extra supports two minors, 0.36 and 0.37: `rerun-sdk` and `rerun-notebook` are
  `>=0.36.0,<0.38`.** One minor at a time made every rerun minor a forced migration for
  everything downstream on the same day — a caller that cannot move yet and a caller that
  already has cannot both use one bencher. 0.37 is a rename plus a deprecation alias for the
  part bencher touches (`datatypes` -> `encodings`, which bencher never spelled), and its
  `rerun.experimental` surface — `RrdReader.recordings/stream`, `Chunk.to_record_batch/
  with_entity_path` — is identical to 0.36's, so the two really are interchangeable here.
- **Each supported minor is resolved by an environment, so the wider claim is tested rather
  than asserted.** The default environment takes the newest release in the window (0.37.0) and
  the new `rerun-floor` environment pins the floor minor (0.36.3); `pixi run test-rerun`
  (`pytest -k rerun`, so a new rerun test joins for free) runs the rerun suite in both, the
  second as its own CI job. `test_rerun_version_pin` enforces the pairing: the window must span
  contiguous minors, every minor below the top needs a feature pinning it *and* an environment
  including it, and no feature may pin outside the window — so widening to a third minor fails
  until a job exists for it.
- The no-metadata viewer fallback stays at the window's floor and says why it cannot do better:
  with no `rerun-sdk` to read, nothing knows which release wrote the file, and no viewer reads
  both minors. A caller that knows should pass `version`.

## [1.123.0] - 2026-09-03

### Changed
- **`import bencher` no longer pays for hvplot, colorcet, moviepy or IPython: ~3.2s down to
  ~1.1s.** Nine modules under `bencher/results/` carried a top-level `import hvplot.pandas` /
  `import hvplot.xarray`. Those two modules exist only to attach the `.hvplot` accessor to
  pandas and xarray objects, but reaching either imports `colorcet` — a 27,450-line module
  that builds ~200 matplotlib colormaps in its body — which was 2.3s of that on its own.
  Three of the nine never touched the accessor, which is what the
  `duplicate-code,unused-import` waivers on all nine were quietly recording. The eleven
  expressions that do use it now reach it through `hvplot_of(obj)` (new
  `bencher.results.hvplot_accessor`), which returns the accessor and imports hvplot as it
  goes; hvplot's patch functions already guard against re-patching, so a repeat call is a
  `sys.modules` hit. Returning the accessor rather than offering a "register it first" call
  is deliberate: it ties the import to the expression that needs it, so a plot path cannot
  use hvplot without importing it, cannot import it without using it, and no new plot type
  can forget to. `moviepy` moved into the methods that encode video, which drops `IPython`
  with it — moviepy pulls all of IPython in through `moviepy.video.io.display_in_notebook`.
  What remains is panel, bokeh, holoviews and pandas, which is the reporting stack itself. A
  cold page cache made the old cost far worse than the warm number suggests: ~12.8s on a fresh
  container, which is where this was first noticed downstream.
- **`import bencher` no longer registers the `.hvplot` accessor as a global side effect.**
  Worth knowing about downstream, because it used to arrive free on every pandas and xarray
  object in the process: a caller that did `import bencher` and then `df.hvplot.line(...)` on
  its *own* DataFrame worked by accident. That now raises `AttributeError` until something
  builds a bencher plot. Such a caller should `import hvplot.pandas` itself, which is the
  dependency it had all along — and the reason this is a minor rather than a patch.

### Fixed
- **`VideoWriter.write_video_raw`'s annotation named a module where a class was meant.** It
  read `moviepy.video.VideoClip`, the module; it is now `VideoClip`, imported under
  `TYPE_CHECKING`. `video_writer.py` also gained `from __future__ import annotations`, without
  which that annotation is evaluated at class-definition time and pins moviepy to the import
  path no matter where the import statement sits.

### Added
- **`test_import_cost.py` holds hvplot, colorcet, moviepy and IPython off the `import bencher`
  path.** It asserts in a subprocess, since the test session imports hvplot as soon as any
  other test draws a plot. One plausible-looking `import hvplot.pandas` added to a plotting
  module to make an accessor call work silently puts the 2.3s back, so the failure message
  names `hvplot_of()` as the fix. It also asserts that no module reaches `.hvplot` directly,
  and that two paths which draw nothing — `to_heatmap_ds` on a sub-2-dimensional dataset, and
  `VideoWriter.write()` with no frames — load neither library.

## [1.122.0] - 2026-08-25

### Changed
- **The rerun extra floats across a minor's patches instead of naming one release: `rerun-sdk`
  and `rerun-notebook` are `>=0.36.0,<0.37`.** Pinning a single version made every rerun patch
  release a bencher release too, and it bought nothing the exact pin was there for: the CDN
  viewer version is read off the installed `rerun-sdk`, so that pairing is exact whatever the
  patch is, and a patch release fixes a format bencher already round-trips rather than reshaping
  the archetype and blueprint surfaces bencher calls — which is the thing a minor of this
  alpha-stage API does, and the thing the window still pins. `test_rerun_version_pin` moves with
  it: it now holds the window to exactly one minor and both distributions to the same one,
  instead of asserting a single version. The environment resolves 0.36.3, and the no-metadata
  viewer fallback names the window's floor so it stays correct for every patch in it.

## [1.121.1] - 2026-08-20

### Fixed
- **The scorecard's secondary-metric group renders open.** It was a collapsed `<details>`, which
  reads as hiding data: the harness metrics are real debug and regression signal, and a reader
  scanning a page for a regression should not have to know they are behind a click. The grouping
  earns its keep on its own — it stops those columns interleaving with the ones a section is
  actually about — so the group stays and only the collapsing goes. The disclosure control remains,
  so a reader who wants the shorter page can still fold it away.

## [1.121.0] - 2026-08-18

### Changed
- **The rerun extra names one supported version instead of a range: `rerun-sdk` and
  `rerun-notebook` are both pinned to exactly 0.36.0, floor and ceiling.** The old
  `>=0.32.0,<=0.35.0` window claimed to support four minor releases of an API that is still
  alpha and reshapes archetypes and blueprint types between them, so the claim was never
  really tested — only whichever version the lockfile happened to resolve was. Raising the
  floor with the ceiling drops 0.32-0.35 support, which is why this is a minor and not a
  patch. Bencher writes `.rrd` files with the installed SDK and then asks a CDN for an
  `@rerun-io/web-viewer` build to read them back, and the two have to be the same release;
  supporting one version at a time is what makes that pairing something the project can
  state rather than hope for. No 0.36 call-site changes were needed — the recording stream,
  timeline, blueprint, and archetype surfaces bencher uses are signature-compatible, and the
  `.rrd` format still round-trips.
- **The viewer version bencher falls back to can no longer name a release it does not
  support.** The CDN version normally follows the installed `rerun-sdk` automatically, but
  when that distribution has no metadata to read there is a hardcoded fallback, and it still
  said `"0.32.0"` — below the new floor, so it would have fetched a viewer that cannot read
  the files bencher writes. It moves to `"0.36.0"`. A stale constant like that is invisible
  until someone opens the report, so the pin, the resolved environment, and the fallback are
  now asserted to agree, each derived from the declared extra rather than repeating the
  version, leaving one place to edit on the next bump.

## [1.120.0] - 2026-08-18

### Changed
- **Scorecard: a cell holds its numbers, and a column is sized to fit them.** The cell labelled
  four numbers — latest, Δ, `μ`, `σ` — each with its own unit, inside a column the table gave
  `width / n_columns` with a single 640px floor on the whole table. At the 19-40 metrics a real
  project accumulates that is ~30px of column for ~150px of text, and nothing stopped the
  overflow: the labels were `white-space: nowrap` and `td.cell` had no `overflow`, so they printed
  over the neighbouring column's numbers. The same rule inverts on a one-metric section,
  stretching a single sparkline across the viewport. Now the value and its Δ are one centered line
  under the sparkline and `μ`/`σ` the next, both wrapping rather than overflowing; a column's unit
  is written once in its header when every benchmark in it agrees (`column_units`, plus
  `build_cell(units_in_header=)`), which is the width that buys; a metric name wraps on its
  underscores instead of truncating to `repe…`; and each table carries its column count, giving
  data columns a min and a max width — past the floor the table scrolls rather than crushing.
  `td.cell` is `overflow: hidden` as the hard stop, and the baseline and run count move to the
  tooltip.

### Added
- **`ScorecardConfig.secondary_metrics` / `secondary_label`** — metric names describing the *run*
  rather than what it measured (harness lifecycle, artifact capture). Every benchmark reports
  them, so in the main table they take columns from a section's own subject and, ordered by how
  many benches share them, land in the middle of it; they now render in a collapsed group beneath
  it. A section reporting nothing else keeps them as its subject.

## [1.119.1] - 2026-08-05

### Added
- **`--cachedir` / `render_report(cache_dir=)` / `BENCHER_CACHE_DIR` — tell a render process
  where the blobs are.** 1.119.0 made a `ResultDataSet` cell store the blob's content-hash
  name and inferred the cache dir two ways: the reader's own `./cachedir` (which covers a
  cache dir that moved) and the cache dir recorded on the result at collect time (which
  covers a reader that moved). Each covers one moved thing. Neither covers *both* — a cache
  dir restored to a new path and rendered from a third directory, which is exactly the
  offline cull working on a downloaded tarball that `blob_store`'s own docstring names as
  motivation. There was no way to say otherwise, so those cells rendered as placeholders
  with the payload sitting readable on disk. Now the location the reader was told about is
  tried first, and it is the only candidate that can resolve both failures at once. The env
  var is read-side only: collection still writes to `./cachedir` next to the diskcaches and
  media, so it cannot split one cache dir across two locations.

### Changed
- **A blob reference is used for its name, never for its directory.** Resolution used to
  fall back to the literal path a pre-1.119.0 cell carried. That directory is wherever some
  earlier process kept its cache dir — not a location this reader chose — so a read served
  out of it is a report silently assembled from a directory nobody asked for. Candidates are
  now cache dirs only: the one you named, then the reader's own, then the one recorded at
  collect time. Path-shaped cells still resolve, by basename, against those; the case the
  literal path used to cover is what `--cachedir` is for. Recorded as L11 in
  `plans/27-cache-version-bump-ledger.md` — the deferral 1.119.0 should have logged there.
- The collect-time cache dir is recorded by the collector when it builds the dataset, so the
  same `collect_cache_dir()` call decides where blobs are written and what is recorded as the
  place they went. It was previously stamped only on one branch of `run_sweep`, which held
  because every cached result had passed through that branch — an invariant nothing enforced
  and no test covered.
- `cache_management` and `bench_report` take their `cachedir` default from
  `blob_store.DEFAULT_CACHE_DIR` instead of restating the literal in eleven signatures.
- An unresolvable blob now renders a placeholder naming the blob and `--cachedir`, rather
  than pointing at a log the reader of an HTML report generally does not have.

### Documentation
- `docs/caching.md` gains "Finding blobs at render time": the resolution order, which moved
  thing each candidate covers, and the tarball case that needs `--cachedir`. Its claim that a
  saved result "still renders in another process" now says how.

## [1.119.0] - 2026-08-05

### Fixed
- **A report with history no longer loses every pane when one result type has no
  `over_time` layout.** `_to_panes_da` chose an `over_time > 1` layout by naming types
  (rerun, video, image, dataset), so a pane type nobody named fell through to
  `plot_callback` — a per-sample renderer — with the time dimension still attached, raising
  `ValueError: can only convert an array of size 1 to a Python scalar`. `ResultString`,
  `ResultPath`, `ResultContainer` and `ResultReference` all fell through that way. Because
  `PaneResult.to_panes` renders every pane var in one loop and `to_auto` catches per plugin,
  one un-dispatched string deleted every image, video, rerun viewer and dataset plot in the
  report along with itself — and the run still exited 0, so the report was silently
  incomplete. Dispatch is now on the `PANEL_TYPES` family, so a pane type without a bespoke
  layout inherits the per-time-point one, including types added later. Numeric callbacks
  (line, bar, heatmap) keep the whole dimension, as they build their own slider via hvplot
  `groupby` / `hv.HoloMap`.
- **A `ResultDataSet` history no longer loses every event but the newest when its cache
  dir moves.** A cell stored the blob's absolute path, resolved against the working
  directory at collect time, so a cache dir tarred on one machine and restored at another
  path — a CI cache round-trip, a copy between checkouts, an offline cull working on a
  downloaded tarball — left every historical cell pointing at a directory that no longer
  existed. The blob itself was restored intact under the same content-addressed name, so
  the payload was reachable and only the reference was not: a three-event history rendered
  one plot and two "could not be loaded" placeholders. Cells now store the blob **name**,
  and the new `blob_store.resolve_blob` resolves it against the *active* cache dir. This is
  the rule `cache_management` already applied to reachability GC — `blob_name` matches on
  the basename precisely so a moved cache dir does not read as garbage — extended to the
  render path, and that predicate is now shared by both instead of defined twice.

  A name is a complete *identity* but not a complete *address*, so the result also records
  the cache dir it was collected under (`blob_store.BLOB_CACHE_DIR_ATTR`, one dataset
  attribute, not a directory per cell) and `resolve_blob` tries it after the active one.
  Otherwise dropping the directory would have traded the moved-cache failure for a moved-
  *reader* one: a bare name resolves against the reading process's own `./cachedir`, so
  `bencher <result.pkl> <out_dir>` — the documented collect/render split, which runs in a
  fresh process from whatever directory the user invoked it in — would have rendered every
  `ResultDataSet` cell as a placeholder while the cache dir sat untouched where the sweep
  left it. Media cells (`gen_path` returns absolute paths) never had that failure mode.

  No cache version bump: `resolve_blob` accepts either cell generation, and an absolute
  path from a 1.118.0 cache is *repaired* by its content name when the recorded directory
  is gone, so existing histories keep rendering and get the fix retroactively.

### Changed
- `blob_store` blob formats now come from one table (`_BLOB_FORMATS`): the extension list,
  the blob-name pattern and `load_blob`'s dispatch are all derived from it instead of being
  restated in four places, and `load_blob` parses the reference once — so the extension it
  dispatches on is the one the name check already accepted, and the "unreachable" unknown-
  extension raise that guarded the drift between those copies is gone.

## [1.118.0] - 2026-08-04

### Fixed
- **`pixi run ty` no longer gives different answers before and after a docs build**
  (plan 26 R10). ty type-checks `.ipynb`, `generate-docs` writes notebooks under
  `docs/reference/<section>/`, and only `docs/reference/meta/` is gitignored, so the gate's
  result depended on whether docs had been built. Notebooks are now excluded via
  `[tool.ty.src].exclude`; the previous `.tyignore` file did nothing, as ty does not read
  that filename. `docs/` itself is still checked (`docs/conf.py` passes) and no tracked
  notebook exists, so this removes a false exemption rather than narrowing coverage.
- **CI and local runs now type-check with the same ty** (plan 26 R10). CI runs `pixi update`
  before `pixi run ci`, resolving to the constraint ceiling, while local runs use the
  committed lock — so the two used different checkers, and a diagnostic from a newer ty
  could only be seen where it could not be reproduced. ty is now pinned exactly to `0.0.66`
  and locked there in all five environments, with the gate's probes re-run against it. An
  exact pin rather than a range because ty is pre-1.0 and the gate's meaning depends on
  per-rule defaults: `possibly-missing-attribute` ships off, so a range can resolve to a ty
  where the rule does not exist and is silently unenforced.
- **One plugin with a bad capability no longer takes down the plugins after it**
  (plan 23 P12b). `PluginRegistry.explain()` caught the capability error into `exc` — the
  same name the enclosing scope used for the exclude set — and `except ... as <name>`
  unbinds `<name>` on the way out of the handler. The *next* plugin in the loop then died
  on `plugin.name in exc` with `NameError: name 'exc' is not defined`, crashing the report
  build mid-run out of the one branch documented as never crashing mid-run. The existing
  test registered a single plugin, so there was no next iteration to fail.
- **`BenchReport.publish()` on an unnamed report says what is missing.** It fell through
  to `None += "_debug" if debug else ""` and raised `TypeError: unsupported operand
  type(s) for +=: 'NoneType' and 'str'` — on both debug settings, since `None += ""`
  raises too. It now raises a `ValueError` naming `branch_name` and `bench_name`.
- **Extruding a shape through the repeat or over_time wrapper** in the Cartesian-product
  animation raised `TypeError: 'NoneType' object is not iterable`: `TimelineShape` and
  `StrobeShape` inherited a `_deep_copy_recolored` that walked a `children` list they do
  not have. Both now recolour their wrapped shape.
- **`BenchResult.result_samples()` returns an `int`** (plan 23 P12). It was annotated
  `-> int` while returning `self.ds.count()`, an `xr.Dataset` of per-variable counts. The
  type was the smaller problem: comparing a Dataset yields a Dataset, and `bool(Dataset)`
  is `len(data_vars) > 0`, so **every** `result_samples() > 0` and `== n` assertion was
  vacuously true — it could not fail even if not one sample had been collected. It now
  returns the greatest count across the data variables (max, not sum: two result
  variables over two samples is 2 samples), counting *cells*, so the repeat dimension
  multiplies it. Making it real immediately exposed a test-isolation bug in the suite,
  where a shared class-level `samples` was left mutated by an earlier test.

### Changed
- **The type gate is now verified by running it, not by reading its configuration**
  (plan 26 R10). A new probe seeds a Tier-A violation under `bencher/`, runs the repo's own
  pixi task, and requires it to be reported. Reading `[[tool.ty.overrides]]` include
  patterns cannot see three other ways to switch the gate off for the package: an
  exclude-only override block, `[tool.ty.src].exclude`, or a `.gitignore`/`.ignore` entry
  (the task runs `--respect-ignore-files`). The pattern-matching test is kept alongside —
  it names the offending pattern, so it says what to edit.
- **Return annotations across the plotting and sweep APIs now describe what the functions
  actually return** (plan 23 P12, enabling `ty`'s `invalid-return-type`). All 29
  diagnostics were genuine. The user-visible ones:
  - `to_violin_ds`, `to_boxplot_ds` and `to_scatter_jitter_ds` declared `hv.Violin` /
    `hv.BoxWhisker` / `hv.Scatter`, which they never return — the distribution stack always
    composes an `hv.Overlay`, and under `over_time` the value is a **`pn.Column`**, not a
    holoviews object at all. They now share one enumerated alias, `PlotResult`.
    `_plot_distribution`'s own `hv.Element` was also impossible: `hv.Overlay` is not an
    `hv.Element` subclass.
  - `to_curve_ds` declared `hv.Curve | None`; it returns an Overlay, a panel layout, or
    `None`.
  - `to_tabulator`/`to_plot` (Tabulator) gained the `| None` that `filter` can return.
  - `SweepBase.values()` and `FloatSweep.values()` admit `np.ndarray`, which
    `linspace`/`arange` have always returned. Not coerced to a list: the array flows into
    hashing and dataset construction.
  - `Bench.get_result_vars`, `WorkerManager.get_result_vars`/`get_inputs_only` and
    `get_optimal_inputs` said `ParametrizedSweep` where they yield `param.Parameter`
    descriptors; `get_optimal_inputs` also said a bare `tuple` for a list of pairs.
  - `ParametrizedSweep.param_hash`/`hash_persistent` are `int | str`: the digest, or the
    literal `0` when nothing was hashed. Annotated rather than normalized, because
    normalizing would change the key for parameter-less sweeps and invalidate caches.

  `invalid-return-type` is the rule that verifies `_resolve_auto` returns a member of
  `ResolvedReduceType`, so enabling it discharges the caveat P1 left: `to_dataset`'s
  `assert_never` is now a compile-time proof rather than a runtime assertion.

  The four widened unions above (`values()`, `param_hash`, and the two `as_str`/`as_dict`
  flag-switched returns) are honest, not resolved — an argument that switches a return
  type is still an illegal state made representable, and no checker will object to it.
  Each is tabled in plan 23 §10 with its blocker so a later phase can take it; the two
  blocked on cache invalidation are also entries in the plan 27 cache-bump ledger.
- **The `ty` gate now enforces all five Tier-B rules** (plan 23 P12b took the remaining
  four: `not-iterable`, `no-matching-overload`, `unsupported-operator`,
  `possibly-missing-attribute`; 100 diagnostics). Three of the four are error-by-default,
  so dropping their `"ignore"` lines enables them; `possibly-missing-attribute` is **off**
  by default and is now spelled `= "error"` explicitly. `test_ty_gate.py` protects each
  against being re-ignored, and additionally runs a seeded violation through the repo's
  own rule table, because "absent from the ignore list" is not evidence a rule is on. The
  two dominant causes were representation defects, not annotation noise, and both are
  behaviour changes:
  - **`BenchCfg`'s six variable-list fields default to `[]`, not `None`**
    (`input_vars`, `result_vars`, `const_vars`, `result_hmaps`, `meta_vars`, `all_vars`).
    "No variables" is spelled `[]`; there is no second spelling. 26 iteration sites across
    eight modules already read these without the `or []` the None default required, so a
    `BenchCfg` built outside `plot_sweep` raised `TypeError: 'NoneType' object is not
    iterable` from inside describe/plot code. **`BenchCfg(input_vars=None)` is now rejected
    by param** — pass `[]`. No persisted hash moves: verified by measurement, the default
    config's digest is unchanged.
  - **The three `rerun`-gated exports always exist on the `bencher` namespace.**
    `capture_rerun_rrd`, `capture_rerun_window` and `rerun_to_pane` come from
    `bencher.utils_rerun`, the one module in the package that imports `rerun` at module
    scope. They were bound only inside `try`/`except ModuleNotFoundError`, so on an
    install without `rerun-sdk` they were simply absent and `bn.capture_rerun_rrd` raised
    `AttributeError: module 'bencher' has no attribute ...`, naming neither the dependency
    nor how to get it. Each now resolves to a placeholder that raises `ImportError: ...
    requires the optional 'rerun-sdk' dependency ... pip install rerun-sdk`. Installs
    *with* the extra are unaffected.

    `RerunResult`, `ComposableContainerRerun`, `RerunRecording`, `RerunViewKind` and
    `RerunSummaryResult` are now imported **unconditionally**: their modules defer
    `import rerun` into the methods that need it, so the `except ModuleNotFoundError`
    around them never fired in any environment. (`RerunSummaryResult` could not have been
    optional at all — `results/bench_result.py` imports it unconditionally and
    `BenchResult` inherits from it.) Deleting those two dead handlers satisfies
    `possibly-missing-attribute` strictly better than a placeholder would.
  - `bencher.sweep()` gained `@overload`s: passing a `str` returns a `dict`, passing a
    `SweepBase` returns a `SweepBase`. Runtime behaviour is unchanged; the correlation
    the body always followed is now visible to callers.
  - `bencher.utils.get_name()` raises `ValueError` on a `param.Parameter` that was never
    named, instead of returning the `None` its `-> str` denied could happen. Plan 19's
    declaration check already rejects those before a sweep runs.
  - `ComposableContainerVideo.extend_clip()` rejects a clip with no duration by name
    rather than dying on `None < float`.
  - The Cartesian-product animation's `Shape` is now a sum type — `Cell` (leaf) and
    `Group` (non-empty children) — instead of one class with `children: list | None`.
    Rendering is byte-identical (the pixel-hash tests are unchanged); `Group([])`, which
    used to construct and then die inside `max()` on an empty sequence, is rejected at
    construction.
- `select_subsampling_divisions()` no longer prints every coordinate's dtype to stdout —
  a debug leftover on a library filter path.
- **Every fix deferred because it would invalidate persisted caches is now listed in one
  place** — `plans/27-cache-version-bump-ledger.md`. The standing policy (any change to a
  cache key is cache-busting, so bump `CACHE_VERSION` and say so) is sound but per-change,
  so the cheap answer to "this fix would move a key" has always been "annotate around it and
  record why" — and those records had spread across four plans, two architecture docs and a
  dozen changelog entries. The cost of a bump is the same whether one deferred fix rides
  along or ten, so the ledger exists to make sure the next bump drains them together instead
  of paying the invalidation cost twice. Ten entries so far, including the two widened
  unions above (`param_hash`, `values()`), the dual-generation sentinel readers plan 22
  requires, and A4's `code_hash` — which already designates a bump as its precondition.
  Pointers now sit at the four places someone actually stands when bumping:
  `CACHE_VERSION` itself, `test_hash_persistent.py`'s golden-hash procedure, A4 §3.2, and
  plans-README rule 0. A companion section records what a bump must **not** sweep in (the
  `title` and `agg_fn` exclusions, `_hash_exclude` renderers, the input-order/result-set
  asymmetry), so permission to change keys is not mistaken for a reason to.
- `HoloviewResult.result_var_to_container` is annotated `type[pn.viewable.Viewable]`
  rather than a bare `type`, so `setup_results_and_containers`' declared container type
  is actually checked instead of being satisfied by an inferred `Any`.
- `PlotResult` is exported from the top-level `bencher` namespace, so callers can name
  the union that the `to_*_ds` renderers return.
- **Scorecard and A/B verdicts now measure an improvement in the units the detector
  actually used** (plan 23 P3, B5). `RegressionResult.threshold` means a percent for
  `regression_method="percentage"`, but **MAD-sigma** for `"adaptive"`, an **absolute
  delta** for `"delta"`, and an **absolute limit** for `"absolute"` — and the verdict
  helper compared it against `abs(change_percent)` regardless. Regressions were never
  affected (both call sites resolve `regressed` from the detector before the comparison
  is reached); what was corrupted is the **improved-vs-unchanged** split for the three
  non-percentage methods: a tiny but real improvement on a quiet metric read as
  "unchanged", and a beneficial move well inside the acceptance band read as "improved"
  because its percent number happened to exceed a sigma count. Each method is now judged
  on its own terms — `delta` on `|current - baseline|`, `adaptive` against the MAD
  acceptance band (plus the percent band when the dual-band gate is configured),
  `absolute` abstaining because a fixed limit has no baseline to improve on — and a
  record missing the fields a method needs abstains instead of guessing.

  **This recolours existing scorecards.** `schema_version` is a *structural* version and
  the discovery pass has no version gate, so every `*.summary.json` already on disk is
  re-read with the corrected rules on the next scorecard build: cells from `adaptive`,
  `delta`, and `absolute` gates can move between `improved` and `passed` with no file
  changing and no benchmark re-running. `regressed` and `trend` cells are unaffected. See
  `docs/scorecard.md` for the versioning policy this follows.

- **All four video-control buttons exist and each does what its label says** (plan 23 P3,
  B1). Four button labels were zipped against a two-element callback list, so `zip`
  truncated the row: only two buttons were ever built, "Pause Videos" was wired to the
  callback that *unpauses*, and the Loop and Reset buttons did not exist. All four are now
  built from a single list of `(label, callback)` pairs. Looping is driven by one shared
  flag so a click moves every video pane to the same state instead of inverting each
  independently, and the button is labelled "Toggle Looping" because videos start out
  looping — a button reading "Loop Videos" would have turned looping *off* when first
  pressed. Note that Reset's rewind is a request panel's client-side model can drop while
  a video is playing (its `set_time` handler returns without seeking when a recent
  `timeupdate` armed its internal guard); the docstring records this rather than promising
  a rewind bencher cannot deliver.

- **`publish_file` no longer claims to return a URL it never returned** (plan 23 P3, B4).
  It was annotated `-> str` and documented as returning the published file's URL, but the
  body ends at the `git push` and falls off the end returning `None` — so a caller
  following the signature got `None`. The annotation and docstring now state that, and
  document `remote` as the string it is (it was described as a callable returning a pair
  of URLs, from a signature that no longer exists). Behaviour is unchanged: the viewable
  URL is provider-specific and not derivable from the arguments, so callers still build it
  themselves, as `publish_and_view_rrd` already did.

- **A malformed or foreign `*.summary.json` no longer aborts a scorecard build.** JSON
  integers are arbitrary-precision, so an oversized integer where a metric value was
  expected raised `OverflowError` (not caught by the `TypeError`/`ValueError` guard) out of
  the verdict pass and out of the page render; it now degrades to an abstaining verdict.
  The same gap is closed in the writer (`RegressionResult.to_dict`), which now emits `null`
  for such a value rather than raising.

- **Fail-loud, not fail-fatal: a benchmark that returns `None` no longer produces a
  silently empty sweep — and no longer aborts the run either** (plan 23 P2, B3; amended
  per owner decision before release). A worker that forgot to `return
  super().__call__(**kwargs)` used to trip a bare `assert` on the serial executor — and
  nothing at all on `MULTIPROCESSING`/`SCOOP`, where the future resolved to `None`,
  `store_results` skipped its entire body behind `if result is not None:` with no `else`,
  and the sweep finished green with an all-sentinel dataset and `n_failed == 0`. The same
  user error was loud or silent depending on an unrelated config knob, and the assert
  vanished entirely under `python -O`. Both paths now funnel through one check
  (`require_worker_result`, raising `WorkerContractError`), which `store_results`
  consumes: the sample is recorded in `failed_samples` (so `n_failed` counts it and
  `fail_on_sample_error` can gate the run at the end), logged at ERROR, announced with a
  `WorkerContractWarning`, and shown in the report's failed-samples summary — while the
  sweep continues, because crashing mid-run loses the expensive samples already
  collected. Strict pipelines can promote the warning:
  `warnings.filterwarnings("error", category=bn.WorkerContractWarning)`.

- **A `ResultVec` set to the wrong number of elements is recorded and warned, not
  silently dropped** (plan 23 P2, B2; same amended disposition as B3). The store was
  guarded by `isinstance(value, (list, np.ndarray)) and len(value) == rv.size` with no
  `else`, so a length mismatch was silently discarded and the cell kept its NaN fill —
  indistinguishable downstream from "never sampled". `param.List` validates that the
  value is a list but not how long it is, so this was reachable from ordinary benchmark
  code. The warning names the variable, the declared size and the actual length. A
  raw-dict worker omitting a declared result variable (previously a mid-sweep
  `KeyError`) is handled the same way.

  Contract violations are handled **outside** `store_results`'s `except catch` block on
  purpose: a bad return shape is a harness-contract error, not a sample fault, so
  `catch=` plays no part in it (plan 23 decision 2) — the violation is recorded
  identically with and without `catch=Exception`, so neither setting nor omitting it
  restores the old silent skip. The `Bench.optimize` path is the documented exception —
  its objective runs under `study.optimize(..., catch=catch)`, so a `catch=` there still
  absorbs the error. That is pre-existing rather than new: the old code was absorbed at
  the same point, as an `AssertionError` on serial and a `None` subscript `TypeError` on
  the pool.

- **The report now shows failed samples.** `n_failed`/`failed_samples` existed since
  plan 21 but never surfaced anywhere a reader would look: a run with failures produced
  a normal-looking report and only log lines. `to_auto_plots` now auto-inserts a
  failed-samples summary (inputs + first error line per failure) whenever
  `n_failed > 0`, in the same way the regression report is auto-inserted.

### Changed
- **`VarRange` is built with named constructors; the `-1`/`None` sentinel pair is gone**
  (plan 23 P6, C3). `VarRange.upper_bound` carried three meanings on one field — `-1`
  meant "match nothing" (and was the default), `None` meant "no upper bound", and any
  other value was a real bound — while `lower_bound` accepted `None` as a fourth
  spelling of `0`. The class docstring had already drifted away from the code (it claimed
  both bounds defaulted to `-1`; `lower_bound` defaulted to `0`). A `VarRange` is now a
  frozen wrapper over a three-variant sum — no counts, a closed `low..high` interval, or
  an open `low..` interval — built through `VarRange.none()`, `.exactly(n)`,
  `.between(lo, hi)`, `.at_most(n)`, `.at_least(n)` and `.unbounded()`. Nonsense that the
  old constructor accepted silently (`VarRange(2, 1)`, a negative bound) now raises at
  construction, and `matches()` dispatches over the variants with `assert_never`.

  **`PlotFilter()` no longer matches nothing.** Every field now defaults to
  `VarRange.unbounded()`, so an omitted range never narrows a filter and a plugin
  declared with the obvious `match=PlotFilter()` — or with no match rule at all — is
  eligible for every sweep shape instead of being hidden forever. `PlotFilter.match_all()`
  existed only to work around the old default and has been **removed**; use `PlotFilter()`.
  `BenchResultBase.filter()`'s five `*_range` parameters lose their `None` defaults for
  the real ranges they always stood in for, and its long-dead `plot_filter=` parameter
  (unconditionally overwritten two lines later) is gone.

  **Plot selection is unchanged.** Every production filter now states all five ranges
  explicitly, so the new permissive default cannot widen anything: the three direct
  `PlotFilter(...)` sites that previously inherited a restrictive default
  (`surface_result`'s `panel_range`, plus `repeats_range` in `video_summary` and
  `rerun_summary`) spell those values out. No production filter had ever inherited the
  match-nothing `float_range`/`cat_range` default. `volume_result`'s `cat_range` was
  written `VarRange(-1, 0)`, whose negative lower bound was inert because `matches()`
  rejects negative counts — it is now the `VarRange.exactly(0)` it always meant.
  Verified two ways: every removed `VarRange(lo, hi)` literal was paired with the
  constructor that replaced it and their truth tables compared over counts 0..40 against
  the pre-change implementation (29/29 identical); and `pixi run generate-docs` was run on
  `main`, on this branch, and a second time on this branch as a noise floor. The reports
  are *not* byte-comparable — they embed random UUIDs, wall-clock times and randomly
  generated benchmark values, so two runs of identical code differ — but the plot skeleton
  (the ordered sequence of Bokeh/Panel model types per report) is identical for 294 of 295
  reports, the exception being `example_advanced_git_time_event`, which is keyed by the
  current commit and also differs in the noise floor. All 231 plain-text gallery outputs
  are byte-identical.

- **`WorkerManager` holds one `WorkerState` instead of a not-set invariant** (plan 23 P9,
  C7). `worker_class_instance: ParametrizedSweep | type[ParametrizedSweep] | None` carried
  three different situations in one field — an instance, a declaration-only class, or
  nothing — with "declaration only" inferred from `worker is None`, and three
  `RuntimeError("Worker class instance not set")` sites plus two `# noqa: TRY004`
  suppressions standing in for the type the field did not have. The state is now a single
  `Unbound | Declared(cls) | RunnableFunction(fn) | RunnableInstance(instance)` sum of
  frozen dataclasses, parsed once in `set_worker` / `set_worker_class`; `worker` and
  `worker_class_instance` remain as read-only views over it, so **the public
  `set_worker` / `set_worker_class` API, the attributes `Bench` mirrors, and the
  `RuntimeError` contract for a class-vs-instance mix-up are all unchanged**. The three
  raise sites collapse into one total `_declaring()` accessor, and all three matches over
  the union end in `assert_never` — verified by seeding a fifth variant and measuring
  `error[type-assertion-failure]` at each site. The messages are now actionable: reading
  variables with nothing attached names `set_worker()` and `set_worker_class()`, and doing
  it with a plain-function worker says so and points at `input_vars`/`result_vars`/
  `const_vars` rather than repeating "Worker class instance not set". These are all
  setup-time errors, raised before any sample exists, so no in-progress sweep can lose
  collected data to them. `bencher/worker_manager.py` joins the strict `ty` list.

  Note the sum has **four** variants where the plan sketched three: callability and
  "declares the sweep's variables" are independent axes, and folding them together would
  have needed a nullable `instance` field inside `Runnable` — the same sentinel, one level
  down. Also corrected while putting the module under strict typing:
  `worker_input_cfg` is annotated `type[ParametrizedSweep]`, the class every caller has
  always passed and the body has always instantiated (the annotation said instance while
  the docstring said class). `bencher.py` and `sweep_executor.py` still carry the old
  annotation on their pass-through parameters.
- **BREAKING (small): one `AggFn` vocabulary, and an unknown `agg_fn` now raises instead
  of silently meaning `mean`** (plan 23 P11, C11). The aggregation-function vocabulary
  existed in four independent spellings — the `Literal`s on `to`/`to_dataset`/
  `to_hv_dataset`/`filter`, `AGG_FN_MAP`, `BenchCfg.agg_fn`'s `ObjectSelector`, and an
  if/elif ladder in `to_dataset` that consulted none of the others. `AggFn`
  (`bencher/utils.py`) is now the single definition and the other three derive from it;
  the ladder normalizes at the boundary (`normalize_agg_fn`) and then matches
  exhaustively under `assert_never`.

  Two user-visible changes, both on the plotting path:

  1. **An unrecognised `agg_fn` raises `ValueError`.** The ladder's terminal `else` was
     commented "Fall back to mean if unknown string provided", so `agg_fn="meen"`
     silently produced a mean-aggregated plot — while `optimize()` raised on the very
     same input. The two agree now. The raise lands at plot/aggregation time, never
     mid-sweep: via `plot_sweep`, `BenchCfg`'s `ObjectSelector` rejects the value before
     any sample is collected; via `to_dataset`/`filter`, results are already collected
     and cached. Validation is also unconditional now — previously an unknown value was
     only checked when `agg_over_dims` was non-empty, so whether you got an error
     depended on the data.

  2. **Uppercase is no longer accepted.** The ladder did `(agg_fn or "mean").lower()`,
     so `agg_fn="MEAN"` worked in `to`/`to_dataset`/`to_hv_dataset`/`filter` — and
     nowhere else: `plot_sweep(agg_fn="MEAN")` and `optimize(agg_fn="MEAN")` already
     raised, because the `ObjectSelector`'s objects are lowercase. That leniency was
     undocumented, unused anywhere in the tree, and asymmetric across the API, i.e. a
     fifth partial spelling of the vocabulary rather than a feature. Preserving it
     inside `normalize_agg_fn` would have recreated exactly the divergence this change
     deletes; honouring it everywhere would mean widening the accepted set, which is a
     public-API decision that does not belong in an internal single-sourcing change.
     The error message names the lowercase spelling
     (`... (the vocabulary is lowercase; did you mean 'mean'?)`), so the fix is
     mechanical. Lowercase the string, or pass an `AggFn` member.

  No cache, hash or `CACHE_VERSION` impact: `agg_fn` feeds no persistent hash (it is in
  `identity.py`'s `EXCLUDED_FIELDS`), the accepted string set is byte-identical, and all
  five aggregations are numerically unchanged.

- **`BenchRunCfg.executor` is normalized to an `Executors` member at the sweep boundary**
  (plan 23 P2, C13). Because `Executors` is a `StrEnum`,
  `param.Selector(objects=list(Executors))` accepts the bare string `"SERIAL"` and stores a
  `str` in a field compared with `==`/`!=` in `Bench` and with `is not` in
  `FutureCache.submit` — styles that disagree on a raw string. The four sites happened to
  agree, because `Executors.factory` also used `==`; that was luck, not design. `executor`
  is now parsed once in `plot_sweep` and in `FutureCache.__init__`, `factory` matches
  exhaustively via `assert_never`, and an out-of-vocabulary value raises at the parse
  rather than at a match site. No cache impact: `executor` feeds no persistent hash, and a
  member's `str()` and `hash()` are identical to the raw string's.

- `Executors.factory` is annotated `-> SupportsSubmit | None` rather than `-> Future |
  None`, which was the one thing it never returns — a `Future` is what `submit()` hands
  back. The new `Protocol` (`submit`, `shutdown`) is satisfied by both
  `ProcessPoolExecutor` and scoop's module.

- `JobFuture.result()` was annotated `-> dict | None` by P2 (the `None` was not new
  behaviour, only newly admitted: `JobFuture` could represent "no result and no future").
  **Superseded before release by P5 below**, which makes that state unrepresentable and
  the method total.

- **`JobFuture` holds one state field instead of two optionals** (plan 23 P5, C2). `res`
  and `future` were independent optionals that `result()` *mutated* — it assigned to
  `self.res` and left `self.future` set — so `future is not None` stopped meaning
  "pending" after the first call, and both-set and neither-set were both representable
  while neither was meaningful. The field is now a single
  `Ready(res) | Pending(future) | Broken(error)` sum of frozen dataclasses, parsed once in
  the constructor (whose keyword signature is unchanged, so every construction site and
  hand-built test object reads as before); passing both a result and a future now raises
  `ValueError`. `result()` matches exhaustively with `assert_never` — verified by deleting
  an arm and measuring `error[type-assertion-failure] … Inferred type of argument is
  'Broken & ~Ready & ~Pending'` — and is **total**: the `| None` return is gone. The
  order-dependent `job_future.future is not None` dispatch in `Bench.calculate_benchmark_results`
  reads the variant instead.

  `Broken` is the constructive replacement for the one meaningful half of "neither set": a
  job that yielded no result. The error is *stored* rather than raised at construction,
  because the serial site is inside the caller's `except catch` block — raising there is
  exactly the original B3 failure mode where `catch=Exception` absorbed a contract
  violation. It is supplied by whichever caller *knows* the cause (the serial site in
  `FutureCache.submit`, having just watched `run_job` return `None`) rather than inferred
  from the shape of the constructor call, which cannot tell a `None`-returning worker from
  a cache entry holding `None`. **The record-and-continue disposition is unchanged** (plan
  23 §6.2 as amended): `result()` raises at the consume point on *either* executor path,
  `store_results` records a `SampleFailure`, logs at ERROR, emits
  `WorkerContractWarning`, and the sweep continues. A `None` return never aborts a run.
  Caching semantics are also unchanged: the pre-P5 `res is not None` guard on `cache.set`
  is now enforced by construction — a worker that returned nothing cannot reach the cache.

- **`WorkerJob`'s derived inputs and hashes are `cached_property`s, not two-phase init**
  (plan 23 P5, C8). `function_input`, `canonical_input`, `fn_inputs_sorted` and
  `function_input_signature_pure` defaulted to `None` and were filled by a `setup_hashes()`
  call every construction site had to remember, so nothing prevented caching a sample under
  `job_key=None`. `setup_hashes()` is gone; the four values are computed on demand from the
  constructor fields, so a `WorkerJob` with unset hashes no longer exists. The unused
  `found_in_cache` and `msgs` fields (written nowhere in the package) are removed. Hash
  values are byte-identical — the same `hash_sha1((sorted_inputs, tag))` over the same
  inputs — so no cached sample is invalidated, and pickling across a process boundary still
  works (computed values travel in `__dict__`; unaccessed ones recompute deterministically).

- `FutureCache.clear_tag` no longer raises `AttributeError` on `None` when the cache is
  disabled (`cache_samples=False`), and `JobFunctionCache.call` passes its counter as a
  `str`, matching `Job.job_id`'s declared type. Both were latent defects surfaced by putting
  `job.py` on the strict `ty` list (recorded as out-of-scope in plan 23 P2 item 7).
  `bencher/job.py`, `bencher/worker_job.py` and `bencher/result_collector.py` are all on
  that list now — the last one because C8 removed the `function_input`-is-`None` diagnostics
  that were holding it off, exactly as P2 predicted.

  Both fixes go past what the type checker asked for, because in both cases satisfying it
  would have hidden the defect it pointed at. `FutureCache.call_count` was initialised to 0
  and incremented **nowhere**, so every `JobFunctionCache.call()` produced the same job id —
  the string every log line and contract message identifies a sample by; it is now
  incremented, and ids read `call 1`, `call 2`, …. And `clear_tag` on a cache-less
  `FutureCache` now logs a WARNING rather than returning silently: not crashing is right, but
  on a public path (`Bench.clear_tag_from_sample_cache`) "nothing happened" must not read as
  "the tag was cleared".

- **Flipping a composition direction lives on a two-member `Axis` type, so a partial flip
  is unrepresentable** (plan 23 P8, C6). `ComposeType.flip()` raised
  `RuntimeError("cannot flip this type")` on 2 of its 4 members, and that arm was reachable
  from the public `compose_method_list_for_dims(first_compose_method=...)` /
  `VideoSummaryResult.dataset_to_compose_list(first_compose_method=...)` — so a
  `sequence`/`overlay` seed aborted a 2+-dimensional video or rerun composition part-way
  through rendering, after the samples had already been collected. The new
  `bencher.Axis` (`right | down`) owns `flip()`, which is total over its two members;
  `ComposeType` keeps its four members and answers `as_axis() -> Axis | None`, so "has no
  opposite" is a value rather than an exception. `compose_method_list_for_dims` accepts
  either type and, for a seed with no axis, repeats it on every spatial level instead of
  failing. Every input the old implementation answered returns a byte-identical list — the
  test suite pins that against the pre-refactor algorithm.

- **Composition `match` statements over `ComposeType` are exhaustively checked**
  (plan 23 P8, C6). `ComposableContainerPanel.__post_init__` and
  `ComposableContainerDataset.render` had no final arm, so a fifth `ComposeType` member
  would have produced an `UnboundLocalError` three frames from the cause and a silent
  `None` composition respectively. Both now end in `assert_never`; verified empirically by
  seeding a fifth member and measuring `error[type-assertion-failure]` at all four match
  sites. `ComposableContainerRerun`'s two tables that had to stay exactly complementary
  (`_shares_one_view` and `_LAYOUT_CLASS_NAMES`) are merged into one exhaustive mapping
  onto a `_SharedViewLayout | _StackedViewLayout` sum, which makes "shares one view" and
  "has a stacking layout class" mutually exclusive by construction and retires the
  `Unsupported Rerun compose type` raise as unreachable. The four
  `bencher/results/composable_container/*` modules this touches join the strict `ty` list.

- `ComposableContainerPanel._tabs` is declared on the class instead of being created only
  by the `sequence` arm, and `append`/`render` read that one field rather than each
  re-deriving "am I a tab strip?" from `compose_method`.
  `ComposableContainerBase.label_formatter` is annotated `-> str | None` over
  `str | None` inputs, which is what it has always accepted and returned.

### Removed
- **Deleted the two plot-selection gates that could never fire: `vector_len` and
  `result_vars`** (plan 23 P6, C4; owner decision §6.1 resolved as *delete*). Both were
  declared on `PltCntCfg` *and* on `PlotFilter`, and both were read on every
  plot-selection pass (`PlotMatchesResult`) — but nothing in the package ever assigned
  the `PltCntCfg` side, so both always held their default `1` while every filter
  defaulted to `VarRange(1, 1)`. The gates therefore always passed and could not filter
  anything, including `surface_result`'s "exactly one scalar result" intent, which never
  actually held. `result_vars` had carried a `# todo remove` for some time.

  **What populating them instead would have done** (the analysis §6.1 required before
  deleting): with every filter left at the `VarRange(1, 1)` default, a correctly
  populated `vector_len` would have made *every* plot reject any sweep containing a
  `ResultVec(size > 1)`, and a correctly populated `result_vars` would have made every
  plot reject any sweep with more than one result variable — which describes most of the
  example corpus. Populating was the breaking option; deleting is the inert one, and
  `pixi run generate-examples` confirms the generated gallery is byte-identical.

  `BenchResultBase.filter()`'s `vector_len=` and `result_vars=` keyword parameters are
  removed with them. No caller in the tree passed either; a caller who did could only
  ever have used them to unconditionally *disable* a plot, since the counts they were
  compared against were frozen at `1`.

- **Deleted the dead setuptools files `setup.py`, `setup.cfg`, and `MANIFEST.in`** (plan
  03). The build has been hatchling via `pyproject.toml` for a long time, and
  `[tool.hatch.build] include` never shipped these three in the wheel or the sdist, so
  `pip install holobench` and `pip install -e .` are unaffected. They were leftovers from a
  ROS-era layout and actively misleading: `setup.py` declared the package name as `bencher`
  rather than `holobench` and listed a `package.xml` in `data_files` that does not exist in
  the repo. The only workflow this breaks is the legacy `python setup.py <cmd>` invocation,
  which has been unsupported since the move to hatchling. Verified by diffing a wheel built
  before and after the removal: the two contain an identical set of 400 files.
  `resource/bencher` (the empty ROS ament index marker that `setup.py` pointed at) is
  deliberately kept, and still ships in the wheel exactly as before.
- **`ComposableContainerPanel(horizontal=...)`**, which silently overwrote
  `compose_method` — and did so *inverted* relative to the rest of the codebase
  (`horizontal=True` meant a `pn.Column` here, while the same flag in
  `BenchResultBase._to_panes_da` selects a row). Two spellings of one concept that
  disagreed; only `compose_method` remains. No caller in the package used the kwarg
  (plan 23 P8, C6).

- **`ComposeType.flip()`** — superseded by `Axis.flip()`, see above. `ComposeType.as_axis()`
  converts, and `Axis.to_compose_type()` converts back.

- **BREAKING: dropped Python 3.10 support.** `requires-python` is now `>=3.11,<3.14`, and
  the CI matrix runs py311 + py313 (was py310 + py313). The `py310` pixi feature and
  environment are gone.

  The motivation is type-checking, not any runtime feature: `typing.assert_never` — the
  mechanism plan 23 uses to make `match` statements exhaustively checked by `ty` — is
  stdlib only from 3.11. On a 3.10 floor it required a `typing_extensions` dependency the
  repo had explicitly declined (`result_collector.py`), and the dependency-free
  workarounds were measured to silently degrade the check to a rule the repo ignores,
  giving false confidence. Raising the floor removes the dependency and the conflict.

  Two 3.10-era workarounds are now removable and are queued as plan 23 P1 cleanups:
  `typing.Self` in `ResultCollector.__enter__`, and the third-party `strenum` package.
  **`strenum` is deliberately retained for now** — stdlib `enum.StrEnum` is not a drop-in
  replacement, because `auto()` lowercases member names where `strenum` preserves them,
  which would silently change the values of `Executors` and `SampleOrder` and therefore
  which strings `BenchRunCfg(executor=...)` accepts. See plan 23 D4.

### Added
- **`bencher.WorkerReturnedNothingError`**, a narrow subclass of `WorkerContractError`
  meaning *the harness itself* determined a job produced no result (plan 23 P5). Only this
  subclass is exempt from `catch=`; a `WorkerContractError` raised by a **worker** — the
  class is public, so a worker or plugin can raise it, e.g. to signal a hard config error
  and abort with `catch=()` — is an ordinary sample fault and is routed through `catch=` as
  before. Without the split, a worker-raised `WorkerContractError` was silently tolerated on
  MULTIPROCESSING even with `catch=()` while still aborting on SERIAL: loud or silent chosen
  by the executor, which is the defect shape plan 23 B3 exists to eliminate. Existing
  `except WorkerContractError` handlers keep matching, by subclassing.

- **Single result-type registry: `RESULT_SPECS` in `bencher/variables/results.py`**
  (plan 23 P4). One ordered `{Result* class: ResultSpec}` mapping now declares each
  result type's kind, missing fill/sentinels, and family memberships (panel, media,
  data-var, multidim, scalar, reference-backed). The nine previously hand-maintained
  registries — `PANEL_TYPES`, `SCALAR_RESULT_TYPES`, `XARRAY_MULTIDIM_RESULT_TYPES`,
  `ALL_RESULT_TYPES`, `RESULT_KIND_ORDER`, `_REFERENCE_MISSING_TYPES`,
  `_OBJECT_MISSING_TYPES`, `DATA_VAR_RESULT_TYPES`, and `result_collector`'s
  `_MEDIA_RESULT_TYPES` — are derived from it under their existing names, so call
  sites are unchanged and no stored cell value or sentinel changes (no
  `CACHE_VERSION` bump). Adding a `Result*` class without a spec now fails CI with
  one clear message, and a parameter class defined in the results module but absent
  from the registry is refused at sweep-declaration time instead of silently
  classifying as an *input* variable. A6 phase 2 (the generalized rendering plan)
  is intended to derive its channel vocabulary from this registry. The deprecated
  `ResultVar` is exempt by declaration (`RESULT_SPEC_EXEMPT`) and resolves to
  `ResultFloat`'s spec; `ResultHmap` keeps its historical quirks (registered, but
  neither a data-var nor a panel type) rather than being "tidied". Membership of
  every derived tuple is unchanged, but iteration *order* now follows the registry's
  most-derived-first order (e.g. `SCALAR_RESULT_TYPES` is now `(ResultBool,
  ResultFloat)`); every in-repo consumer is an `isinstance()` check, so this is
  observable only to external code that indexes or orders on the re-exported tuples.
- **Content-addressed blob store: `bencher/blob_store.py`** (plan 22, phase 1 of the A6
  grammar-of-ND-data migration, #1021). Result payloads that cannot live directly in a
  dataset cell are serialized under `cachedir/blobs/` and named by the sha256 of their
  bytes, so identical payloads across repeats and time points deduplicate to one file.
  Dispatch is by payload type: `DataFrame` → `.parquet`, `Dataset` → `.nc`, `DataArray` →
  `.da.nc` (name preserved), `bytes` → `.bin`, anything else picklable → `.pkl`. The
  environment is netCDF3-only (scipy is the sole engine), which silently narrows int64 →
  int32 and raises on other dtypes, so an empirically-derived whitelist
  (`_NETCDF3_SAFE_DTYPES`) diverts unsafe payloads to pickle rather than let them
  round-trip with changed values. Every structured-format failure falls back to pickle with
  a logged warning: a payload inside the documented contract can never abort a sweep. The
  `.pkl` branch is the pickle surface plan A3 wants gone and is flagged as such in the
  module docstring.
- **`ResultDataSet` renders its full `over_time` history.** Because a cell is now
  meaningful in any process (see below), the pre-existing `isel(over_time=-1)` restriction
  is gone: the report shows a labelled per-time grid, one pane per snapshot under its
  timestamp, instead of only the latest run. Practical effect: a report over a long history
  gets *N* times wider — bound it with `max_time_events` on the result variable if that
  matters. Note that unlike an image or video, aging a dataset cell out of the history does
  not itself delete the payload: blobs are content-addressed, so the same file may still
  back a cell elsewhere in the cache. `max_time_events` bounds the *report*; reclaiming
  blob storage is a cache-management operation. Cells cached before this release render
  real content at the final time event and an explicit labelled placeholder at earlier
  ones, because the legacy payload list only ever held the final run's samples.
- **New gallery example `example_result_dataset_1d_over_time`** under
  `reference/meta/result_types/result_dataset/`; no existing example combined
  `ResultDataSet` with `over_time`.
- **Garbage collection for the blob store: `bn.clean_orphaned_blobs()`.** `cachedir/blobs/`
  previously grew until an explicit `clear_media()`/`clear_all()` wiped it whole; a nightly
  sweep whose payloads drift accumulated a file per distinct payload forever, since content
  addressing only deduplicates byte-identical ones. The new call reclaims exactly the files
  nothing references any more, and `dry_run=True` is the default:

  ```python
  bn.clean_orphaned_blobs()                                    # report only
  bn.clean_orphaned_blobs(dry_run=False)                        # reclaim
  bn.clean_orphaned_blobs(dry_run=False, extra_roots=["runs/"])  # protect saved results
  ```

  It returns `(orphan_paths, total_bytes)` like `clean_orphaned_media`, and
  `bn.print_orphaned_blobs()` prints the same report the way `print_cache_stats` does. Two
  pixi tasks wrap it: `pixi run cache-blob-orphans` (report) and `pixi run cache-blob-gc`
  (reclaim). `bn.blob_reachability()` exposes the live set on its own for auditing.

  The model is **reachability, not ownership**. A blob is content-addressed, so one file may
  back cells from many job keys, sweeps and `over_time` events at once — which is precisely
  why `cleanup_job_media`/`clean_orphaned_media` must never touch it and why their per-job
  model could not be reused. Instead, every blob name referenced from any dataset in the
  `benchmark_inputs` and `history` diskcaches is collected first, and only files outside
  that set are deleted. The `history` scan reads the *stored* record rather than the served
  projection, so a reference held only by an old `over_time` event, or by a dormant or
  retired column, still counts as live. Matching is on the blob's filename (which *is* its
  content hash), so a stored absolute path from a cachedir that has since moved still
  protects its payload. `sample_cache` is deliberately not a root: it holds what the worker
  returned, before materialization, so it cannot name a blob — and a payload still in it
  re-materializes to the same path on the next hit.

  Two limitations are explicit rather than papered over. **Results saved outside the cache
  are invisible**: nothing records where `bencher.render.save_result` wrote, so GC can strand
  a saved result's payloads (it still loads; its dataset cells render as placeholders). Pass
  the archive as `extra_roots=` to protect it. **A blob is primary storage, not a cache**:
  `cache_results` and `cache_samples` both default to `False`, so with the defaults nothing
  on disk references the blobs of a plain (non-`over_time`) sweep, and a stored history
  holds paths rather than payload copies. GC is therefore an offline maintenance step, as
  `clean_orphaned_media` already is. `min_age_seconds=` adds a grace period, and it covers
  both ways a concurrent sweep gains a reference: a blob it *wrote*, and an old blob it
  *deduplicated onto* — a content hit in `materialize_blob` refreshes the blob's mtime, so
  **a blob's mtime means "last referenced", not "created"** (pinned by
  `test_min_age_protects_a_new_reference_to_an_old_deduplicated_blob`; the bytes are still
  never rewritten on a hit). Size the window honestly: the guard holds when
  `min_age_seconds` exceeds the gap between a sweep materializing a payload and persisting
  the record that references it — in practice, your longest sweep's runtime — and the
  default `0` gives no protection at all. The deletion loop stats each blob immediately
  before its unlink, leaving only the syscall-instant between stat and unlink uncovered,
  so running GC with no sweep in flight remains the zero-assumption choice. There is
  deliberately no size- or age-based eviction of *referenced* blobs, because nothing could
  restore them. An unreadable cache entry makes
  absence-of-reference unprovable, so a corrupt cache collects **nothing** in either mode
  and warns with the offending entries named.

  Practical note on where the garbage actually comes from: a per-variable `max_time_events`
  limit ages an old `over_time` cell out by overwriting it with the missing-value sentinel,
  and `_null_old_entries` deliberately does *not* delete the file (a deduplicated blob may
  still back a live cell), so every aged-out payload was an immediate permanent leak before
  this change.

### Changed
- **A plot that fails to render now leaves a visible mark instead of vanishing.** Report
  building stays best-effort — one bad plot still never aborts a whole report — but the
  failure was previously recorded with `logger.exception` and nothing else. Loggers are off
  by default in library use, so a report could be written *missing whole plots* while every
  caller-visible signal still said success: no warning, a zero exit code, and an HTML file
  that looks complete unless you already know which plot should have been there.

  Each swallowed failure now leaves two marks: a `bencher.RenderFailedWarning`, so an
  embedding test runner (pytest's warnings summary, `-W error`) sees it without configuring
  logging; and a pane in the report naming what failed and why, so the gap is legible to
  whoever opens the HTML. The `logger` call is kept for callers already capturing it, though
  render-failure records now come from the `bencher.results.render_failure` logger rather
  than from each calling module's logger — code filtering on
  `bencher.results.bench_result` to catch plot failures should filter on the new name.

  Applied to every best-effort render site: plot plugins, legacy plot callbacks, and
  user-injected `extra_panels` in `to_auto`/`to_auto_plots`; regression overlays; and the
  optuna analysis plots, which previously hand-rolled their own differently-formatted
  failure pane and are now unified on the shared helper.

  Reports that were silently short will now show these panes. That is the point — but a
  caller whose test run cannot tolerate the new warning can silence that half of it (the
  report pane is not affected):

  ```python
  import warnings
  import bencher as bn
  warnings.filterwarnings("ignore", category=bn.RenderFailedWarning)
  ```

- **BREAKING: a `ResultDataSet` dataset cell holds a blob path string, not an index.**
  Cells were `int` indices into `BenchResult.dataset_list`, valid only inside the process
  that produced them; they are now absolute `str` paths into the blob store, so any process
  sharing the cache filesystem can render any sample. Code that introspects a result
  directly is affected — `res.to_dataset()["var"].values` and `res.to_pandas()` now yield
  `/…/cachedir/blobs/a1b2c3.parquet` where they yielded `0, 1, 2`. To recover the payload:

  ```python
  from bencher.blob_store import load_blob
  cell = res.to_dataset()["my_dataset_var"].sel(x=1.0).values.item()
  payload = load_blob(cell)   # was: res.dataset_list[int(cell)].obj
  ```

  Rendering is unaffected — every built-in render path goes through
  `BenchResultBase.ds_to_container`, which accepts both generations. `result_is_missing`
  accepts both sentinels (`"NAN"` and the legacy `-1`) permanently, since one mixed
  `over_time` history contains cells of each kind.
- **BREAKING: `BenchResult.dataset_list` is now always empty.** It survives as the read
  path for results collected before this release and is scheduled for removal with phase 3.
  Nothing in bencher's own examples, docs, or exports used it, but code that did
  (`res.dataset_list[i].obj`) now sees an empty list rather than an error at the point of
  change — use `load_blob` on the cell as shown above.
- **`clear_media()` now also clears `cachedir/blobs/`, and `cache_stats()` counts it.**
  The blob store is tracked as a third cache category (`_CONTENT_FOLDERS`) rather than as
  media, because `_MEDIA_FOLDERS` means "contains per-job-key subdirectories" and that
  layout is what makes per-job and orphan cleanup safe — a deduplicated blob may back cells
  belonging to many job keys, so `cleanup_job_media` and `clean_orphaned_media` must never
  touch it, and they don't. A cell whose blob was cleared renders as a placeholder, exactly
  as a cell whose image was cleared does. `CacheStats` gained a `content` field (defaulted,
  so existing construction is unaffected) and `cache_stats().total_bytes` now includes
  blobs, so totals are not comparable across this release.
- **A `plot_callback` may now be offered a `legacy_trusted=` keyword.** The `over_time`
  dataset path needs to tell the render layer "a legacy index at this time point cannot be
  trusted". Since `plot_callback` is a public extension point that a caller may satisfy with
  a plain `(dataset, result_var)` function, the keyword is passed *only* to callbacks that
  declare it or carry `**kwargs`; a stricter callback is called exactly as before instead of
  raising `TypeError`. Every callback in bencher declares `**kwargs`, so nothing internal
  changes. `ds_to_container` gained the parameter with a default, so overrides written
  against the old signature keep working.
- **No `CACHE_VERSION` bump** (stays `5`), so an existing `cachedir` is *not* wiped by this
  release. Pre-existing sample-cache entries re-materialize into blobs on a cache hit;
  stored `over_time` histories merge (the int64 column and the new object column concat to
  object, and legacy cells survive intact); results saved with `save_result` still load.
  Old data degrades honestly where it cannot support the new capability rather than failing.

### Deprecated
- **`ResultHmap` is deprecated** and now emits a `DeprecationWarning` on instantiation;
  removal is scheduled for a later phase of the A6 migration. Its data lives out-of-band in
  `bench_res.hmaps` rather than in the canonical result dataset, so it cannot participate in
  the grammar-of-ND-data model. Use `ResultContainer`, or `ResultReference` with a declared
  `container=`, instead. Behavior and `hash_persistent()` are unchanged until removal. Note
  for downstream code: this breaks builds that run with `-W error::DeprecationWarning` or
  pytest `filterwarnings = error`. **Known follow-up:** bencher's own
  `bencher/example/meta/example_meta.py` still declares a `ResultHmap`, so the flagship
  meta example warns about itself; migrating it changes generated gallery output and was
  deliberately left out of #1021.

### Notes
- **`cachedir/blobs/` is garbage-collected by reachability, never per job key.** Reclaiming
  it per job key is impossible by design (one blob, many owners), so `clean_orphaned_blobs()`
  above deletes only what no live reference names — see that entry for the roots it scans and
  the two cases it cannot see. What it does *not* do is bound the store's size: blobs that
  are still referenced are never evicted, because with `cache_results`/`cache_samples`
  defaulting to `False` and a stored history holding paths rather than payloads, there is
  nothing to restore them from. Capping growth still means `max_time_events` plus a GC run,
  or the artifact manifest A4 owns.
- Blob filenames use the first 16 hex chars (64 bits) of the sha256, so two *different*
  payloads sharing that prefix would collide and the second would load back as the first.
  The birthday bound puts even odds at ~2^32 blobs in one cache directory, so the risk is
  accepted rather than mitigated; `_HASH_CHARS` can be raised without invalidating existing
  blobs, since `load_blob` dispatches on extension rather than name length.

## [1.117.0] - 2026-07-31

### Added
- **Stable benchmark series identity: `plot_sweep(series_id=...)`** (plan 15, #1012).
  Names the over_time *trend* a benchmark appends to, independently of what identifies its
  configuration: `tag` partitions storage, `series_id` names the trend. Deliberately not
  part of `hash_persistent`, so declaring one re-keys nothing — it exists so a trend
  survives a worker rename or a move between modules.
- **Inspectable, pinnable benchmark identity: `bn.sweep_identity()`, `bn.identity_of()`,
  `bn.diff_identities()`** (plan 16, #1010). Returns the exact cache/history keys a
  declaration resolves to *without running it*, taking `plot_sweep`'s declarative arguments
  with the same spellings; diff two identities to see precisely which field moved a key.
  Pairs with `SweepSpec`: `bn.sweep_identity(**spec.bind(W), worker=W)`.
- **`bn.ComposableContainerRerun` — compose rerun recordings** (#1007). Combines complete
  `.rrd` recordings right/down/sequence/overlay into one recording plus a generated
  Blueprint, from inside `benchmark()`; the composition itself renders to a `.rrd`, so
  nesting is plain recursion.
- **`rerun_summary` / `rerun_grid` — merge a whole sweep's rerun recordings into one
  viewer** (#1017). Sweeping a `ResultRerun` previously embedded one wasm web viewer per
  sample (blank past ~16 due to browser WebGL context limits, nothing comparable across
  iframes). These walk the result dataset and merge every sample's cached `.rrd` into a
  single recording — `rerun_summary` on one shared timeline, `rerun_grid` laid out in
  space with `compose_method_list=` control. Named-only (opt-in) like `video_summary`.
  The dimension-ordering policy is extracted to `compose_method_list_for_dims()` so the
  video and rerun summary renderers share it.
- **Single-point sweep ranges** (plan 17, #1001). `with_bounds` and `bn.sweep` accept
  `low == high`, yielding exactly one sample (previously: a raise, or N linspace copies /
  an empty arange if the guard had simply been relaxed). `samples > 1` over a zero-width
  range raises at declaration, and `bn.sweep` validates an inverted range at construction
  instead of mid-run. `bounds=(x, x)` and `values=[x]` keep deliberately distinct
  identities.
- **Unnamed parameters are rejected at resolution time** (plan 19, #1003). A variable
  declared on a plain (non-`Parameterized`) mixin registers with `param.name=None` and
  used to fail far from the declaration (a `KeyError` in result storage, or a bare
  `ValueError` from param, depending on param version). Resolution now raises a
  `TypeError` naming the metaclass cause and the remedy; parameter objects built by
  `bn.box()`/`bn.sweep()` are unaffected.
- **`bn.SweepSpec` — a sweep declaration as a value (plan 18, phase 1).** A frozen record
  of `plot_sweep`'s seven declarative arguments (title, descriptions, input/result/const
  vars, tag) that can be built once, composed (`with_`, `plus_input_vars`,
  `plus_result_vars`, `merge`), compared (`bn.diff_specs`), pickled, and bound to any
  worker: `bench.plot_sweep(**spec.bind(Worker))`. `bind(worker)` checks every by-name
  variable up front and runs the duplicate-variable validation at bind time, where the
  composition that caused a duplicate is in view. Run configuration (`repeats`, `run_cfg`,
  `plot_callbacks`, …) is deliberately absent — a spec states what is measured, not how the
  run is driven — and a callable in any field is rejected at construction. Purely additive:
  every existing `plot_sweep` call is unchanged.
- **Per-sample fault tolerance on the sweep path: `catch=` and `fail_on_sample_error`.**
  `Bench.optimize(catch=...)` has had this knob since #962, so the same benchmark was
  fault-tolerant when driven by Optuna and all-or-nothing when swept. `catch` lives on
  `BenchRunCfg` (so `bn.run(catch=...)` works, and it reaches `plot_sweep` via `run_cfg` —
  its one home); a bare exception type is accepted and wrapped. A caught sample leaves the missing-value sentinel
  at its coordinate — `setup_dataset` already fills every result variable, so the dataset
  shape is unchanged and reductions skip it — is logged at WARNING with its inputs, and
  writes **nothing** to the sample cache, so a transient flake cannot become a permanent
  cached failure. Default `()` is fail-fast, exactly as before, and tolerating a failure
  moves no cache key.

  `fail_on_sample_error: bool | float` is the other half, and the two are a pair rather than
  independent knobs: `catch` alone turns real breakage into a green run over an all-sentinel
  dataset. `True` fails the run if any sample was caught; a float in (0, 1] fails when the
  failed *fraction* reaches it, measured over samples the run actually **executed** — a cache
  hit never reached the worker, so counting it would make one threshold mean different things
  on a cold and a warm cache. The raise happens after the dataset and report are assembled,
  so the partial results survive it, and only for a run that actually sampled: on a
  benchmark-result cache hit the loaded result carries a *previous* run's counts, which are
  not this run's errors. Both knobs are validated before sampling starts, so a typo'd
  threshold costs milliseconds rather than a whole sweep.

  Inspect failures via `BenchResult.failed_samples` (a `SampleFailure` per caught sample:
  job id, inputs, exception repr, traceback), `n_failed`, and `failed_fraction`.

### Removed
- **`ResultVolume` is gone.** It was declarable but not usable: exported from
  `bencher/__init__.py` and listed in `ALL_RESULT_TYPES`/`RESULT_KIND_ORDER`, but absent
  from every registry that decides how a sample is *stored*. Putting one in `result_vars`
  raised `KeyError: No variable named '<name>'` in `precompute_result_arrays` — the type
  got no data variable, yet the collector indexed one anyway — and had it survived that,
  the store loop's `else` raised `TypeError: Unsupported result type`. Since no working
  code could have used it, removal is only nominally an API break. Note that
  `VolumeResult` (`bencher/results/volume_result.py`), the 3-float-input volume *plot*, is
  unrelated and unaffected — it renders `ResultFloat`.

  A new `TestEveryResultTypeIsStorable` pins the invariant that made this a trap:
  membership in `ALL_RESULT_TYPES` now implies the collector has a branch to store the
  type, and that `result_kind` classifies it as something other than `"unknown"`.
  `ResultHmap` is the one exemption, collected out-of-band via `result_hmaps`.

### Changed
- **A `ResultReference` container is now called with the object alone.** It was called as
  `container(obj, **kwargs)`, so the render kwargs every path adds (`override`,
  `agg_over_dims`, `pane_layout`, and the `width`/`height` that `set_plot_size` injects from
  `bench_cfg.plot_size`) leaked into a callback that
  only ever wanted the object, and a single-argument renderer raised `TypeError`. It now
  matches the `ResultDataSet` contract, so one renderer works for both. Breaking only for a
  callback that *relied* on receiving those keywords; nothing in bencher did. The
  `container=` a renderer passes to `to_panes` is a separate contract — a panel pane
  constructor, still called with `styles=` and the layout keywords — and is unchanged.
- **Intra-sample chart gallery examples now declare their container** rather than appending
  a report-level plot. `res.to(XYCurveResult, ...)` and friends *add* a plot below whatever
  `plot_sweep` already rendered, which for a `ResultDataSet` with no declared container is
  the raw table — so the example showed the rows and the chart. Declaring
  `container=bn.xy_curve(...)` puts the chart in the result's own position instead, which is
  what `example_plot_xy_scatter` already did. Affects `example_plot_xy_curve`,
  `example_plot_xy_histogram` and `example_plot_xy_hexbin`; the chart-type route is
  unchanged and still covered by tests.
- **`DataSetResult` now renders `ResultDataSet` results only.** It previously claimed every
  pane-type result, which made `bench.add(bn.DataSetResult)` / `plot_list=["dataset"]` a
  second name for the `panes` view on a sweep with no stored payload. Now that
  `ResultDataSet` is a generic payload store, a `container=` written for a payload must not
  be handed an unrelated result's value, so the view returns `None` for such a sweep instead
  of falling back. Use the `panes` view (`res.to_panes()`, or the default report) for
  image/video/string/reference results — it is unchanged, and both views share one render
  path (`BenchResultBase.map_sample_panes`).
- **Logging now goes through per-module loggers.** Every module logs via
  `logging.getLogger(__name__)` instead of calling `logging.info()` and friends on the
  root logger, so bencher's output can be configured and filtered per module (e.g.
  `logging.getLogger("bencher.job").setLevel(logging.DEBUG)`) without touching root.
  Records now carry their originating `bencher.*` logger name; anything that filtered
  bencher output by root-handler side effects should key off the logger name instead.
- **Dev toolchain: ruff 0.16.** Bumped the ruff pin to `<=0.16.0` (and the ruff-format
  prek hook to `v0.16.0`), which expands ruff's default rule set from `E4/E7/E9/F` to
  roughly 413 rules. Lint debt surfaced by the wider defaults is fixed; `DTZ001`/`DTZ005`
  (naive datetimes) and `RUF023` (unsorted `__slots__`) are ignored in `ruff.toml` with
  rationale — the `over_time` axis is a timezone-naive `datetime64` coordinate, and
  `__slots__` order feeds `hash_persistent()`. The formatter is scoped away from markdown,
  which 0.16 newly formats. Example generation now runs `ruff check --fix-only` alongside
  `ruff format`, so regenerated examples stay lint-clean. No runtime behavior change.

### Fixed
- **A container declared on a `ResultRerun` now applies with `over_time` history too.**
  With history off, a rerun result renders through `ds_to_container`, where a declared
  container wins over the type's built-in viewer. With history on and more than one time
  point, rendering is routed to `_pane_over_time_grid` instead — a separate path that
  hardcoded `rrd_file_to_pane`, so the same benchmark honoured its declared renderer on
  the first run and silently fell back to the rerun viewer on every run after. The grid
  now resolves the declared container the same way, and only imports the rerun viewer
  stack when it is the renderer actually being used. `ResultVideo`/`ResultImage` take the
  matching `_pane_over_time_slider` path but have no container slot to honour, so they are
  unaffected.
- **A variable declared twice in one sweep is now rejected or normalised, instead of quietly
  moving the cache and history key.** ⚠️ *This moves the key for affected benchmarks — see
  below.* `plot_sweep` converted each list positionally with no uniqueness check, and the
  three kinds of variable each misbehaved differently:

  `result_vars=["y", "y"]` was the damaging one. It produced a dataset **byte-identical** to
  `result_vars=["y"]` under a **different** key: `ResultCollector.setup_dataset` builds
  `data_vars` as a dict keyed by name and `bencher.history` keys its per-column metadata the
  same way, so the repeat collapsed in the data, while `BenchCfg.hash_persistent` folded the
  per-variable digests as a sorted *tuple* and so hashed it twice. The benchmark ran,
  reported correct numbers, and appended to a different trend line than the one it appeared
  to belong to — with nothing in the run saying so. The duplicate is now dropped (first
  occurrence kept) with a `UserWarning` naming the variable and both positions.

  `input_vars=["x", "x"]` was accepted and then either collapsed to a single dimension or
  died inside xarray with `broadcasting cannot handle duplicate dimensions`, depending on
  the sweep's shape — after the whole sweep had run. It now raises a `ValueError` at
  declaration time, naming the variable and every position.

  `const_vars` behaved differently depending on spelling: the dict form collapsed duplicates
  before bencher saw them, while the list-of-pairs form accepted a repeat with two
  *different* values and let iteration order pick the winner. Repeats with equal values are
  now deduped silently; conflicting values raise, naming both.

  Validation happens once, in `validate_declared_vars`, called from `plot_sweep` after
  conversion so comparison is on resolved names and every declaration form — string, spec
  dict, param object, and mixtures — is covered by the same code.

  Separately, `hash_persistent` now folds result and const digests as **sets** rather than
  sorted tuples. Its docstring already promised they contribute as an "unordered set", but a
  sorted tuple delivered only the ordering half of that; uniqueness was missing, which is
  the mechanism behind the bug above. This keeps identity correct on paths that never reach
  the validator, such as a `BenchCfg` built or deserialized directly.

  **Migration:** only benchmarks that *currently declare an overlapping result variable* are
  affected, and they are exactly the ones now emitting the new warning. Their key moves onto
  the key it would have had if declared correctly, so in the common case the benchmark
  rejoins the trend it should have been on all along; in the worst case it starts a fresh
  series, and `on_history_reset` controls how loudly that surfaces. Configurations without a
  duplicate are bit-identical: every golden hash in `test/test_hash_persistent.py` is
  unchanged, since `sorted(set(xs)) == sorted(xs)` when `xs` is already unique.
- **`hover=False` on an intra-sample chart now actually disables hover.** `set_default_opts`
  registers `tools=["hover"]` as a global holoviews default for most element types, so a
  spec that merely omitted the key got hover back and the option was a silent no-op.
  `tools` is now set in both directions (`[]` when off). Passing `tools=` through `**opts`
  still wins, as it is applied last.
- **A `ResultDataSet` renders on every run, not only the first.** With `over_time` and
  more than one event in the history, a stored payload reached `ds_to_container` with
  `over_time` still a live dimension: `_to_panes_da` drops `over_time` from the pane
  recursion so hvplot can use groupby, and the branch that rebuilds it for pane-type
  results only covered `ResultVideo`/`ResultImage`/`ResultRerun`. The render then died in
  `zero_dim_da_to_val` with `ValueError: Dimension over_time already exists` (no input
  vars) or, once another dimension was consumed first, in the `dataset_list` lookup with
  `TypeError: only integer scalar arrays can be converted to a scalar index` — one cause,
  two signatures, and via `to_auto` the traceback was swallowed and the plot silently
  vanished from the report. A `ResultDataSet` now renders the current event: its cells
  hold indices into `dataset_list`, which is rebuilt from the samples of the run doing the
  rendering, so the indices merged in from history address *this* run's list and a slider
  across the events would show the current payload under every past run's label. Scalar
  results keep their full `over_time` series. Two supporting hardenings: a length-1
  dimension on a point now collapses to a value instead of a one-element array, and
  `ds_to_container` names the result variable and the dimension that was not reduced
  rather than indexing a list with an array several frames later.

### Added
- **`container=` extended to the remaining renderable result types.** `ResultString`,
  `ResultPath` and `ResultContainer` (and so `ResultRerun`, which subclasses it) now take
  the same declared-renderer slot `ResultDataSet` and `ResultReference` have, and a
  declared container **beats the type's built-in `to_container()`**. A `ResultPath` can
  therefore render a file's *contents* — a CSV as a chart, a JSON as a tree — where before
  it was always a download widget, and a `ResultString` can render as Markdown or
  highlighted code instead of plain text. `ResultReference` also honours a container
  declared on the class, not just one attached to a sample; previously a class-level one
  was silently ignored because only the stored sample was consulted. Precedence is uniform:
  renderer-supplied, then the sample's, then the class's, then the type's default. Every new
  slot is in `_hash_exclude`, so declaring a renderer leaves cache keys and `over_time`
  history series byte-identical. The resolution itself is now one helper,
  `BenchResultBase.declared_container`, rather than being open-coded per type.

  Not extended to `ResultVolume`: it has no render path at all (nothing dispatches on it —
  `VolumeResult` plots `ResultFloat` over three float inputs, and `ResultVolume` is absent
  from `PANEL_TYPES`), so a container slot there would be an option that never fires.
- **`xy_histogram` chart type** — bins one or more measured columns of a `ResultDataSet`,
  showing the distribution a single sample measured. Distinct from the existing
  `histogram`, which bins a `ResultFloat` across the sweep and so shows the spread of the
  repeats. `column=` takes a list to overlay several distributions, binned over a *shared*
  range so they are actually comparable, and drawn translucent so the one underneath stays
  readable; it defaults to every numeric column. `density=True` normalises instead of
  counting, and the y axis is labelled accordingly. An empty or all-NaN column produces
  empty bins rather than raising — numpy cannot pick a range for an empty array, and NaN is
  how bencher marks a sample missing, so NaN rows are dropped rather than poisoning the
  range. Gallery example: `example_plot_xy_histogram`.
- **`xy_hexbin` chart type** — the density counterpart to `xy_scatter`, taking the same
  axes and binning them into hexagonal tiles. For a cloud of tens of thousands of points
  the markers saturate and where the mass actually is becomes the thing a scatter cannot
  show. `gridsize=` sets the resolution, `min_count=1` drops empty tiles, and the colourbar
  is on by default since a density plot without one shows shape but no magnitude. Gallery
  example: `example_plot_xy_hexbin`.
- **`hv.HexTiles` now carries the shared default figure size.** It was absent from
  `HoloviewResult.DEFAULT_SIZED_ELEMENTS`, so a hexbin would have fallen back to the
  holoviews default rather than bencher's 600x600 — the same gap Histogram/Area/ErrorBars
  were fixed for previously.
- **`xy_curve` chart type** — draws one or more *measured* columns of a `ResultDataSet`
  against an x column, for a benchmark that collects a whole series as one sample. The
  gap it fills: `curve` and `line` plot *across* the sweep, with one value per sample, so
  they cannot show a series that lives inside one. Available the same two ways as
  `xy_scatter`: `bn.xy_curve(x="time", y="signal")` returns a picklable spec usable as a
  `ResultDataSet(container=...)`, and `XYCurveResult` is registered as a **named-only**
  chart type. `y=` takes a list to overlay several series with a legend, `markers=True`
  adds a marker per row for a sparse series, and `sort=False` keeps the frame's row order
  so a trajectory that doubles back in x is drawn as travelled rather than sorted into a
  function of x. Gallery example: `example_plot_xy_curve`.
- **A named DataFrame index is now plottable as a column.** `Dataset.to_pandas()` — the
  idiomatic way to build a `ResultDataSet` from xarray — leaves the dimension coordinate
  in the index and only the data variables in the columns, so the x axis was unreachable
  by any chart and inference saw a single-column frame. `to_dataframe` now promotes named
  index levels to columns, at the front so inference finds the x axis first. An unnamed
  `RangeIndex` is row position rather than data and is left alone; a level whose name is
  already a column keeps its values and loses its name, since pandas rejects a label that
  is both an index level and a column as ambiguous. The `ResultDataSet` gallery examples
  (`example_result_dataset_1d`/`_2d`) and `BenchableDataSetResult` now declare an
  `xy_curve` container, so they show the collected series as a curve rather than as a
  table of raw rows.
- **Generic per-sample data rendering, with tabular handling kept at the edge.**
  `BenchResultBase.map_sample_panes` is the single operation that retrieves each stored
  sample and optionally maps a renderer over it; it neither checks nor converts the payload
  type, and takes the result types it claims as a parameter. Both per-sample views now go
  through it — `PaneResult.to_panes` (every pane type, and the path the default report
  takes) and `render_data_samples` (`ResultDataSet` only) — so a fix to the render path
  reaches the report and the chart types alike. `XYScatterResult` composes
  `render_data_samples` instead of introducing a parallel result hierarchy. The opt-in
  `holoview_results/tabular_spec.py` module only contains renderer-side concerns:
  `TabularSpec`, a frozen (therefore picklable) dataclass whose `__call__` coerces
  supported table-like data to a DataFrame, shared HoloViews options, and column helpers
  (`to_dataframe`, `check_column`, `resolve_axes`, `plot_frame`, `value_columns`).
  `TabularSpec` is exported as `bn.TabularSpec`, since writing a new chart type is what it
  is for. Column-validation errors name the chart that rejected the column, for every
  column a chart plots — including the ones a chart *option* implies (`color=`), which
  `value_columns` validates rather than letting them reach pandas as a bare `KeyError`.
  Chart types keep
  naming their options explicitly rather than accepting `**kwargs`: `**kwargs` belongs
  to `map_plot_panes`, and a signature-based split could not tell a pane-sizing `width`
  from a HoloViews style `width`.
- **`xy_scatter` chart type** — scatters two *measured* columns of a `ResultDataSet`
  against each other, for results whose rows are the measurement (landing points, hit
  locations, a phase-space cloud). Distinct from the existing `scatter`, which puts an
  input variable on x and a result variable on y; here both axes come from inside one
  sample and the sweep dimensions separate one plot from the next. Available two ways
  from one implementation: `bn.xy_scatter(x=..., y=..., color=..., data_aspect=1)`
  returns a picklable spec usable as a `ResultDataSet(container=...)`, so the cloud
  renders in `result_vars` order with the other results; and `XYScatterResult` is
  registered as a **named-only** chart type (`bench.add(bn.XYScatterResult, x=..., y=...)`
  or `to_auto(plot_list=["xy_scatter"], ...)`), so no existing report gains a plot it
  did not ask for. Columns are validated against the frame — a typo names the available
  columns instead of rendering nothing — x/y are inferred from the numeric columns when
  omitted, `data_aspect=1` gives the equal-aspect scaling a position cloud needs, and
  DataFrame / xarray / `hv.Dataset` objects are all accepted. The
  `example_plot_xy_scatter` gallery declares this renderer on its result, so the default
  report contains the scatter in place of the raw table rather than appending both.
- **`ResultDataSet(container=...)`** — `ResultDataSet` is a generic per-sample store for
  any picklable Python payload, with no DataFrame/xarray requirement. It can declare how
  the payload renders, the way `ResultReference` already could. The callback takes the
  stored object and returns anything Panel can display, so domain data shows up as the
  view it means, *in `result_vars` order* with the rest of the results.
  Precedence: a container passed to a renderer wins, then one attached to the stored
  sample (`ResultDataSet(data, container=...)` inside `benchmark()`), then the one declared
  on the class. The callback is invoked with the object alone (no plot kwargs), so
  single-argument callables are safe. An explicit
  `bench.add(bn.DataSetResult, container=...)` view still appends to the end of the report
  and cannot sit among the other result variables. `container` is in
  `_hash_exclude`, so declaring one does not change any cache key. A declared container
  rides in `BenchCfg` into the result cache and the collect/render split, so it must be
  picklable — a module-level function or a callable object, not a lambda.
- **Plot-selection signature enrichment** (A2 Phase S1): `PltCntCfg` gains additive, cheaply-computed facts alongside the existing counts — `has_time`/`time_steps` (temporal axis presence and length), `result_kinds` (result-variable name → coarse serializable kind, via the new `result_kind` / `RESULT_KIND_ORDER` in `bencher.variables.results`), `cat_levels` (levels per categorical input), and `samples_per_point` (min repeat count actually present at the latest time step, missing-sentinel-aware per result type, vs the configured `repeats`). `generate_plt_cnt_cfg` takes an optional dataset for the data-derived facts, `PltCntCfg.__str__` includes the new fields, and the aggregation plotting path carries them through. No selection behavior changes.

## [1.116.0] - 2026-07-11

### Changed — cache-busting release (`CACHE_VERSION` 4 → 5)

Every benchmark-level and `over_time` history cache key changes in this
release: expect a one-time cache miss and a fresh history series per the
standing cache policy (no migration of old entries). Implements plans 09 and
14 (`plans/09-result-cache-invalidation.md`,
`plans/14-history-schema-reconciliation.md`).

- **`BenchCfg.hash_persistent` composition** (plan 09):
  - `result_vars` and `const_vars` now contribute as an *unordered set* —
    reordering either no longer resets caches or history (D1).
  - Every per-variable identity (input, result, const) now includes the
    variable's **name** — renaming a variable is a detected identity change
    instead of a silent history split or phantom-dimension broadcast (D2).
- **`over_time` history survives result-variable changes** (plan 14): the
  history cache is keyed *without* result vars
  (`hash_persistent(True, include_result_vars=False)`) and stores a superset
  record of every column ever measured. At load time, columns are reconciled
  per identity `(name, class, units, meaning_version)` — added columns are
  NaN-backfilled and birth-stamped, removed columns go dormant (retained,
  invisible, resumed on return), redefined columns are retired under a mangled
  name and restart — and consumers receive a projection onto exactly the
  current config's columns. The benchmark-level result cache stays strict.

### Added

- **`meaning_version`** on `ResultFloat`/`ResultBool` — bump it when a metric
  keeps its name but changes meaning; that column's history and regression
  baseline restart cleanly while every other column continues.
- **`BenchRunCfg.on_history_reset`** (`"warn"` default / `"error"` /
  `"ignore"`) — loss-y history events (full reset with a named diff and
  orphaned-event count via a per-benchmark last-seen index, column dormant,
  column retired, incompatible history discarded) are logged, raised
  (`bencher.HistoryResetError`, before any state is persisted), or suppressed.
  Pre-record (bare-dataset) history entries participate in the same lifecycle:
  a column they carry that leaves the config is reported dormant, and it
  resumes rather than restarts when it returns.
- **`BenchRunCfg.regression_min_history`** (default 1 = previous behavior) —
  regressions on a baseline younger than N points since the column's birth are
  reported and exported (`young_baseline: true` in `result.json`,
  `RegressionReport.has_blocking_regressions`) but never trigger
  `regression_fail`; history-free `absolute` checks still gate. Per-variable
  override via a `min_history` key in `regression_overrides`. Young rows are
  marked notify-only (†) in the rendered regression report, the scorecard
  shows them as uncolored trend cells, and the exported report JSON carries a
  top-level `has_blocking_regressions`.

## [1.115.0] - 2026-07-11

### Added
- **`BenchResult.explain_selection()` / `PluginRegistry.explain()`** (A2 Phase S2): the full plot-selection decision table — one row per registered plugin, chosen entries first, each rejected entry carrying the first gate that dropped it (named-only, not in `plot_list`, excluded, missing capability, shape-filter mismatch, superseded backend resolution). `select()` is now exactly the chosen subset of `explain()`, so the table is the authoritative record of why a plot did or did not appear.
- **Scorecard orientation toggle** — each category's table can now be read two ways, switched by a control in the page header (the choice persists via `localStorage`). The default *metric across benchmarks* view is unchanged (one column per metric, one row per benchmark); the new *metrics within benchmark* view transposes it (one column per benchmark, one row per metric) so a benchmark's metrics stack with their sparkline time axes aligned. Both orientations are rendered from a single set of per-benchmark cells through one shared cell macro; the switch is pure show/hide of the pre-rendered tables, so it needs no data round-trip.

## [1.114.0] - 2026-07-06

### Added
- **Every result type is now addressable by name in `to_auto`** (A1 Phase 3). New *named-only* plugin concept: plugins with `auto=False` never appear in automatic selection but are selected when explicitly named via `plot_list`/`include`/`only` (`@bencher.plot_plugin(..., auto=False)`; the attribute is optional on the `PlotPlugin` protocol, read with a `getattr` default, so existing plugins are unaffected). The non-default built-ins register this way: `violin`, `scatter_jitter`, `scatter`, `band`, `table` (holoviews); `tabulator`, `dataset`, `video_summary` (panel); `surface` (plotly — only where a plot already required it, like `volume`); and `rerun` as its own first-class backend (the rerun SDK is imported lazily inside the renderer, so registration is safe without it installed). **Default report output is unchanged** (parity tests unaffected); e.g. `res.to_auto(plot_list=["violin"])` now works by name.
- `LegacyResultPlugin.render` filters the ride-along kwargs (`override`, plot size) to the callback's signature when the renderer has no `**kwargs` (e.g. `RerunResult.to_rerun`), instead of failing with a `TypeError`.
- `TableResult` and `TabulatorResult` joined `BenchResult`'s base list: named-only callbacks are unbound methods invoked on the live `BenchResult`, and `TabulatorResult.to_plot` (via `self.to_tabulator`) crashed with `AttributeError` without it.

## [1.113.1] - 2026-07-06

### Dependencies
- Bumped `rerun-sdk` and `rerun-notebook` upper bounds to `0.34.0`.
- Bumped upper bounds on `holoviews` (`1.23.1`), `numpy` (`2.5.1`), `scikit-learn` (`1.9.0`), and `matplotlib` (`3.11.0`).
- Bumped dev/test upper bounds on `hypothesis` (`6.156.1`), `coverage` (`7.15.0`), and `ty` (`0.0.56`).

## [1.113.0] - 2026-07-04

### Added
- **Benchmark health scorecard** (`bencher.scorecard`) — renders a set of benchmark result summaries into a single grouped HTML page where every scalar metric shows a regression verdict and a noise sparkline, so run-to-run trends are visible without opening each benchmark's full report.
  - `generate_scorecard(reports_dir, config, *, chrome, output_name)` walks `<reports_dir>/<layout.root>/<tag>/*.summary.json`, groups benchmarks by category, builds one row per benchmark and one column per (aliased) scalar metric, and writes the page. Benchmarks with only image reports are listed as plain links so they stay reachable.
  - Everything project-specific is injected via `ScorecardConfig`: the `tag -> (category, name, description)` registry, metric-name `aliases` (so equivalent metrics from different benchmarks share a column), `percent_metrics` (0..1 fractions shown as percentages), and the on-disk `ReportLayout`. Every field defaults, so the zero-config path still renders. Optional `Chrome` supplies page title, provenance, and CI nav links.
  - Cell verdicts reuse the core 3-state regression verdict and add a presentation-level split: a gated metric that didn't move renders `passed`, an ungated metric renders `trend` (uncolored, with a self-computed latest-vs-previous delta). Each cell also shows the μ mean of its series.
- **`sparkline_svg(means, stds)`** (`bencher.sparkline`) — a responsive inline-SVG sparkline: a ±std noise band, a mean line, a node per run, and a right-margin distribution column (one alpha-blended dot per run collapsed onto the value axis, so run-to-run spread and bimodality the line hides read as density). Pure-numeric input (safe to embed unescaped); `preserveAspectRatio="none"` + non-scaling strokes let CSS stretch it to any width. Uncolored — the caller (e.g. a verdict-colored cell background) owns any color.
- **`result_to_dict(bench_res, *, include_series=True)`** (and `result_to_json`, plus the new public `series_for_var`) — attaches a per-time-event `mean`/`std`/`n` series to each scalar metric when the result carries an `over_time` axis. Off by default, so the base contract stays byte-stable; this is the trend the scorecard sparklines render.
- **Scorecard example + docs page** — `bencher.example.example_scorecard` fabricates benchmark summaries across distribution archetypes (stable, low/high noise, improving, regressing, ungated trend, step change, converging/expanding noise, outlier spike, first run) plus a config-options showcase (aliases, percent metrics, chrome), so the rendering can be evaluated in isolation. Rendered into the docs (`docs/scorecard.md`) with the live page embedded.

### Dependencies
- Added `jinja2` (already present transitively via panel/bokeh) — used to render the scorecard template shipped as package data.

## [1.112.0] - 2026-07-02

### Added
- **`BenchRunCfg.regression_overrides`** — per-variable regression specs. Maps result-variable name → a `{method: threshold}` dict drawn from `percentage` / `adaptive` / `delta` / `absolute`, or a bare number as shorthand for `{'absolute': value}` (a hard directional limit: minimize = ceiling, maximize = floor).
  - A listed variable is checked by exactly the methods in its spec **instead of** the benchmark-wide `regression_method`, so a threshold can be loosened *or* tightened per variable; an explicit `{}` opts a variable out of detection. Unlisted variables keep the benchmark-wide method, and names matching no result variable are skipped, so one override map can be shared across benchmarks.
  - Multiple entries run as independent checks — `{'percentage': 15.0, 'absolute': 1.0}` tracks the trend and holds a hard floor. `absolute` checks need no history and fire from the very first recording; the other methods skip until history exists.
  - Adaptive overrides: the threshold is the MAD limit (the dual-band percent gate still comes from `regression_percentage`); while history is too sparse for MAD the check skips instead of falling back to a percentage check, so a listed variable is never judged by a knob outside its spec.
  - Malformed specs never crash a run: unknown method keys and non-finite/bool thresholds are dropped with a warning, and a spec left with no valid checks keeps the benchmark-wide method (a typo can't silently disable detection). Bare-number shorthand accepts numpy scalars.
  - Motivating use case: CI tracking of flat health metrics (a success rate that must hold 1.0, an orphan-process count that must hold 0) next to per-metric trend thresholds on the same benchmark. Breaches flow through the existing machinery unchanged (`has_regressions`, `regression_fail`/`RegressionError`, report markdown, JSON, `render_png`).
  - First mutable (`param.Dict`) field on `BenchRunCfg`: every `BenchRunner` copy point deepcopies and the default is `None`; recorded in the copy-guard test's `REVIEWED_MUTABLE_FIELDS` allowlist with nested-dict isolation tests.

### Changed
- `detect_absolute` with `OptDir.none` now warns and returns `None` instead of recording a non-regressed "checked" result — a guard with no direction never ran, so it no longer appears to have passed.

## [1.111.0] - 2026-07-01

### Changed
- **`to_auto` dispatches through the plot plugin registry** (A1 Phase 2). The built-in chart types (bar, box_whisker, curve, line, heatmap, histogram, volume, panes) are registered as thin wrappers (`bencher/plugins/builtins.py`) that delegate to the existing renderer methods — renderer logic and report output are unchanged (priorities encode the legacy callback order; parity covered in `test/test_plugins_builtins.py`). What changes: user plugins registered with `@bencher.plot_plugin` / `bencher.register_plugin` or shipped via the `bencher.plot_plugins` entry-point group now appear in reports automatically; built-ins can be overridden by registering the same (name, backend); `plot_list`/`remove_plots` accept plugin names (`"line"`, `"heatmap"`, ...) alongside the legacy callables (which keep working, unknown callables via direct call); and `to_auto(backend=...)` states a preferred rendering backend — chart types the preferred backend implements swap to it, the rest keep their best other implementation.
- New `BenchResult.to_bench_data()` builds the frozen `BenchData` contract from a live result (first step of the A3 data-contract migration). Transitional `BenchData.legacy_result`/`render_kwargs` fields carry the live result and plot kwargs for the wrapped built-ins; they are not part of the stable plugin contract and disappear when renderers consume `BenchData` directly.

## [1.110.0] - 2026-07-01

### Added
- **Plot plugin infrastructure (tier 0, purely additive)** — the first piece of the plan to replace the inheritance-based rendering system in `bencher/results/` with a plugin registry (see `plans/architecture/A1-rendering-backend-unification.md` and `docs/plot_plugin_design.md`). New `bencher.plugins` package exposing, at the top level: `BenchData` (frozen value type: dataset, input/result vars, `plt_cnt_cfg`, `RunMeta`, optional `optimizer_study`/`baseline_runs`/`cache`), the `PlotPlugin` protocol and `@plot_plugin` decorator, and `PluginRegistry` with `get_registry()`/`register_plugin()`/`unregister_plugin()`. Plugins are `(chart-type × backend)` pairs with a `PlotFilter` match rule, priority, capability gating via `requires`, lazy entry-point discovery (`bencher.plot_plugins` group), and error-pane substitution on render failure (`strict=True` re-raises). **No existing code path queries the registry yet**; built-in chart types migrate onto it in subsequent PRs. Coverage in `test/test_plugins.py`.

## [1.108.0] - 2026-06-21

### Added
- `bencher` console-script entry point (`[project.scripts]` → `bencher.render:main`), so the render/compare CLI can be invoked as `bencher <result.pkl> <out_dir> [--json PATH]` and `bencher compare <a.pkl> <b.pkl> --json PATH` instead of only `python -m bencher.render …`. **Non-breaking**: the existing `python -m bencher.render` invocation is unchanged and keeps working; this is purely an additional way to reach the same `main()`. Usage/`--help` text is now invocation-aware via a small `_prog()` helper — it shows `bencher` under the console script and `python -m bencher.render` from a source checkout — so the displayed command always matches how the tool was run. Coverage in `test/test_render.py`.

## [1.107.0] - 2026-06-12

### Changed
- Centralised the representation of *missing*/unrecorded result-variable entries. The dtype-specific sentinels (`NaN` for numeric types, `-1` for `ResultReference`/`ResultDataSet`, `"NAN"` for object/file types) were duplicated across `ResultCollector.setup_dataset` (initial fill) and `_sentinel_for_result_var` (over_time aging), and consumers hardcoded the check per call site (`== "NAN"` for file panes). New helpers in `bencher.variables.results` — `result_missing_fill(rv)` and `result_is_missing(rv, value)` — are now the single source of truth; the two `isinstance` ladders collapse into one polymorphic call and the hardcoded `== "NAN"` file checks in `bench_result_base.py` use the shared predicate. **No behaviour change**: the stored fill values and dtypes are identical, so the on-disk cache format, `BenchCfg` hashes, and every reduction are unchanged (`CACHE_VERSION` stays at `4`). Direct coverage in `test/test_result_missing.py`.

## [1.106.2] - 2026-06-12

### Added
- `catch` parameter on `Bench.optimize()`, forwarded to `optuna.Study.optimize()`: a trial whose worker raises one of the given exception types is recorded as `FAILED` and the study continues with the remaining trials, instead of one raising trial aborting the entire study. The default `()` mirrors Optuna's own default and preserves the existing fail-fast behaviour exactly. `ParametrizedSweep.to_optimize()` already forwards `**kwargs`, so it picks up `catch` with no change. A raising worker leaves no committed sample-cache entry (both the serial and parallel paths raise before `cache.set`), so `FAILED` trials cannot poison the cache. Coverage in `test/test_optimize.py::TestCatch`.

## [1.106.1] - 2026-06-12

### Changed
- Version-only re-release of 1.106.0; no code changes.

## [1.106.0] - 2026-06-12

### Fixed
- `Bench.optimize()` never passed `const_vars` to the worker: `_run_optuna_job` folded the constants into the **cache key** but submitted only the trial-suggested values as `job_args`, so every Optuna trial silently ran with the worker class's parameter *defaults* for all `const_vars`. Constants are now merged into the submitted `job_args` (mirroring the sweep path's `WorkerJob.setup_hashes`); trial-suggested values keep precedence since `_resolve_optimize_vars` already strips colliding const entries. Regression coverage in `test/test_optimize.py::TestConstVars` for both the plain and `aggregate`/`repeats>1` branches.
- `CACHE_VERSION` bumped to `"4"`: because the old cache key already included the constants, any cached `optimize()` entries produced with non-default `const_vars` hold values actually computed with worker defaults — wrong data under a correct-looking key, indistinguishable on disk from good entries. The bump wipes the cache tree on first use of the new version so the fixed code can never warm-start from poisoned entries.

## [1.105.0] - 2026-06-11

### Changed
- The default value for `ResultFloat`, `ResultVec`, and `ResultBool` is now `NaN` instead of `0`. An *unrecorded* sample — a run that aborts before measuring, or a result var the worker never sets — is now treated as missing and dropped by the nan-aware regression/aggregation reductions, instead of masquerading as a real `0`/`False` measurement and dragging means toward zero. This matches the storage layer, which already initialises result arrays with `NaN`. Callers who want unrecorded samples to read as `0` can opt out with `default=0`.
- For `ResultBool`, this means **missing ≠ failure**: an unrecorded repeat is dropped from the success proportion rather than counted as `False`. A worker that wants a crash/abort to count as a failure must explicitly record `False` on its failure path. The binomial standard error already divides by the per-cell count of valid (non-NaN) repeats (see 1.104.2), so missing repeats no longer understate the SE.
- `CACHE_VERSION` is **not** bumped: the result-var `default` is not part of `BenchCfg.hash_persistent()`, so existing benchmark and `over_time` history caches are preserved. The new `NaN` default only applies to cache *misses* (newly computed cells); already-cached cells keep whatever sentinel they were stored with, so a benchmark with missing samples may transiently hold a mix of `0` (old) and `NaN` (new) until those cells are recomputed.

## [1.104.2] - 2026-06-10

### Fixed
- `ResultBool` rejected NaN as a default or value even though NaN is the documented "missing"/unrecorded sentinel for result variables (see `ResultFloat.__init__`). `ResultBool` locks its bounds to `[0, 1]`, and param validates a Parameter's default against its bounds whenever a subclass *overrides* it (and validates every value assignment). So `ResultBool(default=float("nan"))` raised `must be at most 1, not nan` the moment a subclass overrode the inherited Parameter, and assigning `float("nan")` at runtime to mark a sample missing raised the same — making the NaN "missing" sentinel that already works for `ResultFloat` unusable for `ResultBool`. `ResultBool._validate_bounds` now treats NaN as in-bounds, so result bools can use the same missing sentinel as `ResultFloat` while genuinely out-of-range values (e.g. `2.0`) are still rejected. Added coverage in `test/test_result_nan_default.py`.
- The `ResultBool` binomial standard error (`REDUCE` path in `bench_result_base.py`) divided `p*(1-p)` by the full repeat-dimension size while computing `p` with a `skipna=True` mean. Now that NaN is a valid "missing" repeat for `ResultBool`, those diverged and the SE was understated whenever a repeat was missing. The SE now divides by the per-cell count of valid (non-NaN) repeats. Added coverage in `test/test_result_bool.py`.

## [1.104.1] - 2026-06-09

### Fixed
- 30° x-axis label rotation (and `title`/`ylabel`) were silently dropped on plots that hvplot returns as a panel layout — specifically over_time time-series lines that pair `widget_location="bottom"` with an extra categorical `by` widget, which come back as a `pn.Column([HoloViews pane, WidgetBox])`. `HoloviewResult._apply_opts` only handled bare HoloViews elements (`.opts`) and `pn.pane.HoloViews` wrappers (`.object`); the layout container has neither, so the options never reached the nested pane and long x-axis labels (e.g. `over_time` datetime/`TimeEvent` ticks) rendered horizontally and unreadable. `_apply_opts` now recurses into panel layout containers to apply options to the nested pane. hv elements never expose `.objects`, so the new branch only catches panel layouts. Added unit coverage in `test/test_holoview_result.py` for all three input shapes (bare element, pane wrapper, layout container).

## [1.104.0] - 2026-06-08

### Changed
- Sped up `import bencher` (~19s → ~4s warm) by lazy-loading two heavy plotting dependencies that were imported eagerly at module load but only needed when a plot is rendered. `holoview_result.py` no longer registers the holoviews plotly backend (`hv.extension("bokeh", "plotly")` → `hv.extension("bokeh")`) — nothing in bencher renders through it, since `SurfaceResult`/`VolumeResult` build `plotly.graph_objs` figures directly and wrap them in `pn.pane.Plotly`. The `optuna.visualization` imports (which pull in sklearn's fANOVA evaluator) were moved into the functions that use them (`param_importance()`, `collect_optuna_plots()`). No public API changes.

## [1.103.1] - 2026-06-08

### Fixed
- Histograms rendered at hvplot's default 700×300 instead of the shared 600×600 used by every other plot type. `HoloviewResult.set_default_opts()` registered the default figure size for `Curve`, `Points`, `Bars`, `Scatter`, `BoxWhisker`, `Violin`, and `HeatMap`, but `Histogram` was missing so it escaped to hvplot's own default. Also registered `Area` and `ErrorBars` for consistency (`ErrorBars` would likewise escape when returned standalone from `to_error_bar()`; `Area` previously inherited the size only by virtue of being overlaid). The default-sized element list is now centralized in `HoloviewResult.DEFAULT_SIZED_ELEMENTS` and reused by both `set_default_opts()` and `test_default_opts_cover_all_element_types`, so the coverage guard stays in sync as new element types are added.

## [1.102.0] - 2026-06-02

### Added
- Optional `default=` argument on `ResultFloat` and `ResultVec` (defaults to `0`, so no behaviour change). The hardcoded `0` default meant an *unrecorded* sample — a run that aborts before measuring, or a result var the worker never sets — was indistinguishable from a real `0` measurement, dragging nan-aware regression/aggregation means toward zero. Callers can now opt in with `default=float("nan")` so unrecorded samples are treated as missing and dropped by the existing `np.nanmean`/`np.nansum` reductions. `default` is not a hashed slot, so opting in does not invalidate `over_time` history for an otherwise-identical result var.
- `test/test_result_nan_default.py`: backward-compat (default still `0`), NaN/explicit-default opt-in, hash stability, end-to-end unrecorded-sample handling, plus serialization coverage — a pickle `save_result`/`load_result` round-trip and a HoloViews→bokeh `render_report` HTML render both preserve/handle the NaN default.

## [1.101.1] - 2026-06-01

### Fixed
- Pylint failures introduced by the `param` 2.4.0 / `panel` 1.9.2 dependency bumps: the deeper class hierarchy pushed several sweep classes (`BoolSweep`, `StringSweep`, `EnumSweep`, `YamlSweep`, `IntSweep`, time sweeps) over the `too-many-ancestors` threshold, so that check is now disabled alongside the other `too-many-*` checks.
- Renamed the `IntSweep._validate_value` parameter from `val` to `value` to match param 2.x's signature and silence `arguments-renamed` (W0237).

- Cleared the three pre-existing `ty` warnings: corrected the `_InputResult` namedtuple's first argument to match its variable name, explicitly imported `moviepy.video.VideoClip` for the `write_video_raw` annotation, and suppressed the `unsupported-base` false positive on `BenchResult`'s optional `RerunResult` base.

### Changed
- Raised the minimum `param` requirement from `>=1.13.0` to `>=2.0`. The validation override now matches param 2.x's `_validate_value(self, value, allow_None)` signature.
- Dependency audit: raised upper bounds to the latest releases — `numpy` `<=2.4.6`, `xarray` `<=2026.4.0`, `pandas` `<=3.0.3`, `scikit-learn` `<=1.8.0`. Full test suite passes against all bumped versions.
- Migrated panel widget construction from the deprecated `name=` to `label=` (`Button`, `DiscreteSlider`, and example sliders) ahead of its removal in panel 2.0, and raised the panel floor to `>=1.9.0` (the release that introduced `Widget.label`).

## [1.101.0] - 2026-06-01

### Added
- Collect/render split for out-of-process report rendering. Building a report allocates large holoviews/panel/bokeh object graphs; when CPython's cyclic GC traverses them alongside foreign live C-extension state (e.g. ROS 2 `rclpy`/DDS), the process can segfault. The split lets rendering happen in a clean process that never imported the foreign extension:
  - `plot_sweep(auto_plot=...)` — new parameter (defaults to `None`, deferring to `run_cfg.auto_plot`, itself `True`). When `False`, the sweep runs and regression detection is computed but no plotting objects are constructed.
  - `Bench.collect(...)` — thin wrapper for `plot_sweep(auto_plot=False)`; returns a fully-populated, picklable `BenchResult` (dataset + regression report).
  - `bencher.save_result()` / `load_result()` / `render_report()` (new `bencher.render` module) — persist a collected result and render the HTML report from it, optionally in a separate process via `python -m bencher.render <result> <out_dir>`.
- Three test layers guarding the split against divergence from the normal `plot_sweep` path: parity tests (`collect()` computes the same dataset/regression as `plot_sweep()`), a breadth round-trip over every generated result type (save → load → render to HTML, plus a real-subprocess media test), and the `BENCHER_FORCE_SPLIT_RENDER=1` switch that reroutes every auto-plot report build through serialize/render-from-loaded so `pixi run test-split` re-runs the whole suite over the split pipeline (own parallel py313-only `ci-split` job).

### Changed
- `BenchReport.append_result()` gained an optional `render_from=` argument so a caller can register one result for identity-based tab routing while building the tab pane from another (used by the forced-split path).

## [1.100.0] - 2026-05-15

### Added
- Overlay controls on each embedded rerun recording: a fullscreen button (⛶) that calls `iframe.requestFullscreen()` and an open-in-new-tab link (↗) that opens the same chromeless viewer in a new browser tab. Useful when comparing multiple recordings side-by-side and you want to expand one. Controls are positioned top-center to avoid the viewer's own corner UI.

## [1.99.0] - 2026-05-15

### Changed
- Renamed `level` API to `subsampling_divisions` across the entire public interface (`BenchRunCfg.subsampling_divisions`, `subsampling_divisions_to_samples()`, `with_subsampling_divisions()`, `SUBSAMPLING_DIVISIONS_SAMPLES`, `max_subsampling_divisions`, `select_subsampling_divisions()`).
- Added `UNSET` sentinel for default detection so that `run(subsampling_divisions=2, level=3)` correctly raises `TypeError`.
- Extracted shared `normalize_subsampling_divisions_kwargs()` helper to centralize deprecation logic.
- Bumped `rerun-sdk` and `rerun-notebook` from 0.31.3 to 0.32.0.
- Updated fallback rerun version in `utils_rrd.py` to 0.32.0.

### Deprecated
- `level`, `max_level`, `min_level` parameters — use `subsampling_divisions`, `max_subsampling_divisions` instead. Old names still work with `DeprecationWarning`.
- `LEVEL_SAMPLES` constant — use `SUBSAMPLING_DIVISIONS_SAMPLES`.
- `with_level()` function — use `with_subsampling_divisions()`.
- `level_to_samples()` method — use `subsampling_divisions_to_samples()`.
- `select_level()` function — use `select_subsampling_divisions()`.

## [1.98.0] - 2026-04-27

### Added
- `aggregate`, `agg_fn`, and `repeats` parameters for `optimize()`, matching the `plot_sweep()` API. Aggregated dimensions are looped inside the Optuna objective so the optimizer sees robust metrics (e.g. mean loss across seeds or repeated boolean outcomes).
- `AGG_FN_MAP` in `bencher/utils.py` — NaN-safe numpy aggregation functions for objective-level aggregation.
- Example `example_optimize_aggregate.py` demonstrating sweep-then-optimize with dimension aggregation and repeats.

### Fixed
- Missing `skipna=True` on `REDUCE` and `MINMAX` repeat aggregation in `bench_result_base.py`.
- `np.mean` → `np.nanmean` in `optuna_result.py` aggregation to match xarray's NaN-safe behavior.

## [1.97.0] - 2026-04-27

### Fixed
- `aggregate=True` no longer duplicates pane-type results (rerun, image, video). Pane results store file paths that cannot be numerically aggregated, so they now only render in the non-aggregated view.
- Line plotter crash when aggregating: `plt_cnt_cfg` still referenced collapsed dimensions, causing holoviews `DataError` on missing dimension names. Swapped to post-aggregation config during `map_plot_panes` calls.
- `remove_plots` no longer raises `ValueError` when combined with `numeric_only`.

### Changed
- Renamed `VideoResult` to `PaneResult` to reflect that it handles all pane types (rerun, image, video), not just video.

### Added
- Image and video aggregate examples (`example_result_image_aggregate`, `example_result_video_aggregate`) to exercise and demonstrate pane-result aggregation.
- `omega_n` sweep added to `ControlSystemSweep` for multi-input rerun testing.

## [1.94.0] - 2026-04-25

### Fixed
- Rerun viewer panes now work in saved HTML reports (`show="html"` / `ShowMode.HTML`). Previously the viewer failed because browsers block `fetch()` from `file://` origins. The `.rrd` data is now base64-encoded directly into the viewer HTML page and loaded via the rerun `open_channel()` / `send_rrd()` API, bypassing the fetch entirely.
- Multi-tab reports with rerun panes: tab files in `_tabs/` now correctly reference `../_rrd/` instead of `_rrd/`, fixing broken relative paths.

## [1.93.0] - 2026-04-25

### Added
- `ShowMode` StrEnum (`live`, `html`, `published`, `none`) exported from the top-level `bencher` package. `bn.run(show=bn.ShowMode.HTML)` gives autocomplete and typo detection while plain strings (`show="html"`) and booleans (`show=True`) keep working. The old `"static"` spelling is accepted as an alias for `ShowMode.HTML`.

### Changed
- The `show` parameter on `bn.run()`, `BenchRunner.run()`, `BenchRunner.show()`, and `BenchPlotSrvCfg` now accepts `ShowMode` in addition to `bool | str`.
- Renamed the `"static"` display mode to `"html"` (`"static"` remains supported via alias).

## [1.92.0] - 2026-04-22

### Added
- `show` parameter on `bn.run()`, `BenchRunner.run()`, and `BenchRunner.show()` now accepts string display modes in addition to `bool`: `"live"` (start Panel server, blocks — same as `True`), `"static"` (save an embedded HTML file and open in the browser, returns immediately), `"published"` (open the published URL — requires `publish=True`), and `"none"` (display nothing — same as `False`).
- Public `MethodCells` dataclass and `method_cells(result)` helper in `bencher.regression`, re-exported from the top-level `bencher` package. Downstream report builders can now call `method_cells(r)` to get pre-rendered, method-aware display strings (change, baseline, threshold, summary lead) for a `RegressionResult` and embed them in a custom layout — custom columns, non-markdown output, CI comments with status decoration, etc. — without reimplementing per-method dispatch (and drifting when new detection methods are added).

### Removed
- The private names `_MethodCells` / `_method_cells` are gone. Update callers to the public `MethodCells` / `method_cells`.

## [1.91.0] - 2026-04-22

### Added
- Regression report is now auto-embedded as a Markdown panel at the top of `to_auto_plots()` whenever `regression_report.has_regressions` is true. Previously only the per-variable overlay plots were injected, so absolute-method fires (which have no history/overlay) were silent in the report.

### Changed
- Regression report rendering (`RegressionReport.summary()` and `to_markdown()`) now dispatches per method so each row describes its actual gate:
  - `percentage`: threshold shown as `±T%`.
  - `adaptive`: threshold shown as `Tσ` (change remains in percent).
  - `delta`: Change column shows the raw Δ (not percent, since the gate is in absolute units); threshold rendered as `±T`.
  - `absolute`: Change and Baseline cells rendered as em-dash (no historical baseline); Threshold cell carries the direction-aware inequality (`≤ L` for `OptDir.minimize`, `≥ L` for `OptDir.maximize`). Summary line phrased as `current=X vs ceiling|floor=Y`.

### Fixed
- `RegressionResult.summary()` / `RegressionReport.to_markdown()` no longer render `+nan%` or mislabel the hard limit as `Baseline` for `regression_method="absolute"` results.

## [1.90.0] - 2026-04-22

### Added
- `sampling_context` parameter on `bn.run()`: an optional context manager that wraps only the sampling phase. Its `__exit__` is guaranteed to run before the Panel/Bokeh server starts, so external resources (DB pools, GPU handles, simulators) are released while nothing blocks. `save` and `publish` still execute inside the context. Defaults to `None` (fully backward-compatible).

## [1.89.0] - 2026-04-21

### Added
- Two new values for `BenchRunCfg.regression_method`: `"delta"` and `"absolute"`. Each selects a dedicated detector and its threshold comes from a new `BenchRunCfg` field:
  - `"delta"` uses `regression_delta`: largest acceptable absolute-unit change of the current run's mean from the mean of all historical per-time means, respecting the result variable's `OptDir`. Useful when a percent threshold obscures sensitivity at tiny baselines or when CI wants a flat unit ceiling on drift.
  - `"absolute"` uses `regression_absolute`: hard directional threshold (ceiling for `OptDir.minimize`, floor for `OptDir.maximize`) against the current run's mean. No history required — fires on the very first recording.
- `detect_delta()` and `detect_absolute()` public detectors in `bencher.regression`, mirroring the `detect_percentage` / `detect_adaptive` shape so they participate in the shared plot/report pipeline.
- `detect_regressions()` now runs with a single `over_time` point when `regression_method="absolute"`, so contractual limits can gate even the initial benchmark run.
- Gallery examples `example_regression_delta` and `example_regression_absolute` demonstrating the new methods.

### Changed
- Regression diagnostic plot: when the adaptive detector produces both a MAD band and a percent band, they are now merged into a single combined acceptance band (the union of both — matching the adaptive gate, which flags a regression only when both tests fail). Previously the plot layered two separately-coloured bands.

## [1.87.0] - 2026-04-19

### Added
- PNG/bokeh regression diagnostic plot via `render_regression_png` (matplotlib) and `build_regression_overlay` (holoviews/bokeh) sharing a single plot spec, so the same diagnostic can be posted as a PR-comment PNG or embedded in the HTML report. `RegressionResult` now stores history/current samples and their `over_time` coordinates so plots use real datetimes when available.
- HTML report auto-inserts the regression overlay per regressed variable; bare over_time line/band plots are suppressed for any variable with a regression overlay to avoid duplicate graphs.
- Categorical x-axis support in regression plots (e.g. `git_time_event` string labels like `"2024-06-15 abc1234d"`), surfaced via xticks overrides.
- Dotted connector from the last history point to the current marker in regression overlays so the jump that triggered a regression is visually obvious.
- `matplotlib` added as a dependency for PNG rendering.

### Fixed
- `over_time` bar plot crash on duplicate coord values (e.g. two runs at the same `git_time_event` string) that caused `HoloMap must only contain one type of object, not both Bars and DynamicMap`. Switched `_build_time_holomap` and `_pane_over_time_{slider,grid}` to positional `isel(over_time=idx)` and deduped identical coord values.
- Holoviews `UFuncNoLoopError` with `git_time_event` string x-axes by replacing `HSpan`/`HLine` with `Area`/`Curve` primitives that carry explicit x coords, so the regression band and baseline always render regardless of x dtype.
- Regression plot dtype mismatch between `hist_x` and `current_x` (e.g. datetime64 vs int64) that raised in holoviews' range computation; `current_x` now only replaces the extrapolated tick when its dtype matches the history.
- Single-datetime-point regression overlays now nudge the current marker forward by a small timedelta so it doesn't overlap the sole history point.

## [1.86.0] - 2026-04-19

### Changed
- `BenchRunCfg.regression_method` default changed from `"percentage"` to `"adaptive"`. The adaptive method (robust MAD-based step + drift test) is more resilient to noisy metrics and is a better default for most benchmarks. Users can still opt into `"percentage"`, `"iqr"`, or `"ttest"` explicitly.

## [1.85.1] - 2026-04-19

### Fixed
- Rerun regression over-time line plots crashing when an acceptance band was overlaid on a `widget_location`-wrapped hvplot (panel pane), by composing the band onto `plot.object` when the plot is a pane wrapper.

## [1.85.0] - 2026-04-18

### Fixed
- **Benchmark-level cache identity for reshaped sweeps**: `SweepBase.hash_persistent` previously hashed only `(units, samples)`, so reshaping a `FloatSweep`/`IntSweep`/`SweepSelector` (changing bounds, step, `sample_values`, or `objects`) silently left the benchmark-level cache and `over_time` history keyed by the old shape, returning stale coordinates. Fixed by introducing an explicit `_sweep_identity` whitelist (bounds, sample_values, step, objects) with a slot-coverage test that catches future "added a slot, forgot the hash" regressions.
- `CACHE_VERSION` bumped to `"3"` and folded directly into `BenchCfg.hash_persistent` so version bumps atomically invalidate every benchmark-level and over_time key.

### Changed
- `ResultFloat.direction` and `ResultRerun.width`/`height` moved to `_hash_exclude`: these are interpretive/cosmetic fields that should not invalidate history when changed.
- New `TestGoldenBenchCfgHash` regression pins byte-exact values for a canonical `BenchCfg`; any future change to what contributes to the hash fails CI loudly and forces a deliberate `CACHE_VERSION` bump.

## [1.84.0] - 2026-04-12

### Changed
- Decouple benchmark title from cache hash so renaming a title no longer invalidates cached results or loses over_time history

## [1.83.0] - 2026-04-12

### Fixed
- `.rrd` filename collision in saved reports by using subdirectory structure for rrd sidecar files (#909)
- Guard `rrd_file_to_pane` against None/empty file paths
- Start over_time film-strip labels from t=1 instead of t=0 (#907)
- Skip rerun over-time entries with no data instead of showing placeholder (#905, #906)

### Changed
- Track all generated examples and remove duplicate cartesian animation
- Gitignore `bencher/example/generated/` to stop dirty working tree

## [1.81.0] - 2026-04-08

### Added
- Per-variable `max_time_events` support for fine-grained control over rerun time-series density (#899)
- Regression markdown output for result reporting

### Changed
- Pinned rerun-sdk to 0.31.1 for stability
- Rewritten rerun examples with improved over_time handling and result rendering

### Fixed
- Histogram rendering fixes
- Rerun over_time slider crash (#900)
- Cache management: cleanup timing, gen_path collisions, error handling, and type annotations (#899)
- Accidental generated file deletion during cache cleanup

## [1.80.1] - 2026-04-06

### Fixed
- Recover gracefully from stale history cache entries after dependency upgrades (#898)

## [1.79.0] - 2026-04-05

### Added
- **Rerun visualization backend** with seamless backend switching between holoviews and rerun (#755)
- `ResultRerun` type for dedicated `.rrd` result handling (#882)
- `extra_panels` parameter in `to_auto_plots()` for composability (#846)
- `LEVEL_SAMPLES` constant and `BenchRunCfg.level_to_samples()` for transparent level-to-sample lookups (#834)
- `samples_per_var` parameter on `BenchRunCfg` — explicit sample count that overrides `level` (#834)
- Improved `BenchRunCfg` docstring with quick-start examples and level-to-samples table (#834)
- Mermaid architecture diagram in concepts docs (#852)

### Changed
- `cache_samples` is now opt-in, with auto-enable for progressive runs (#889)
- Refactored holoviews backend: unified tap logic, time HoloMaps, and filter usage (#754)
- All generated example filenames now prefixed with `example_` (#890)
- Improved error messages, result validation, and example modernization (#895)
- Improved validation, error messages, and onboarding docs (#887)

### Fixed
- Type hints and error handling for `extra_panels` (#896)
- Use random port instead of `port=0` to avoid `EADDRINUSE` on Linux 6.x (#894)
- Save report synchronously before serving to prevent Bokeh race condition (#893)
- Coerce sweep bounds/values to declared type (#888)
- Use CDN viewer for rerun and eagerly init recording (#884)

### Performance
- `as_completed()` for parallel result streaming (#891)
- Hoist shared allocations and pre-cache numpy arrays (#886)
- Bypass xarray indexing and cache `get_input_and_results` (#885)
- Batch cache lookups to reduce SQLite round-trips (#883)
- Memoize `to_dataset()` results (#877)
- Speed up RTD docs build (#892)

## [1.78.0] - 2026-04-02

### Added
- `share_axis` parameter on `ResultFloat` for independent y-axis scaling (#881)
- Automatic axiswise scaling when result variables have different units

### Fixed
- pylint E0606: initialize `axiswise_cb` before conditional

## [1.77.0] - 2026-04-02

### Changed
- **Renamed `ResultVar` to `ResultFloat`** with deprecation shim (#880)
- Extract `SCALAR_RESULT_TYPES` constant to DRY up repeated type tuples

### Docs
- Improve `ResultBool` discoverability in docs and docstrings (#879)

## [1.76.0] - 2026-04-01

### Added
- `PaneLayout` option for tab-based multi-dimensional container display (#878)
- Auto-generated examples for container tab layouts
- Bump rerun-sdk and rerun-notebook to 0.31.x (#867)

### Performance
- Eliminate redundant deepcopy in `BenchRunner.run()` (#876)

## [1.75.2] - 2026-03-31

### Fixed
- `.rrd` iframe URLs no longer hardcode `localhost:8051` — CDN viewer uses relative URLs, local/hosted viewer resolves `window.location.origin` at render time via JavaScript, so reports work behind container port mappings and on any Panel server port (#866)
- Panel server uses `port=0` (OS-assigned) when no explicit port is given, preventing `OSError: Address already in use` when other services occupy the default port (#866)
- `_cdn_viewer_versions` cache collision between `_cdn_viewer_url` (filenames) and `_get_cdn_viewer_html` (HTML strings) — split into separate caches (#866)
- Film strip labels now render at constant pixel size regardless of strip dimensions, with horizontal clipping and right-alignment for wide strips (#865)

### Changed
- `show=True` in `BenchRunner.run()` now auto-saves a static HTML report to `reports/` in a background thread (non-blocking), with the path logged for offline viewing. Explicit `save=True` still saves synchronously. (#866)
- **Deprecated `__call__()` in favor of `benchmark()`**: `ParametrizedSweep` subclasses should now override `benchmark()` instead of `__call__()`. The new method removes the need for `self.update_params_from_kwargs(**kwargs)` and `return super().__call__()` boilerplate. The old `__call__()` pattern still works but emits a `DeprecationWarning`. (#864)

### Removed
- `PANEL_PORT` constant from `utils_rrd` — no longer needed since iframe URLs are resolved dynamically (#866)

## [1.74.0] - 2026-03-28

### Added
- **Cartesian Product Animations**: New PIL-based animation system that visualizes how parameter sweep dimensions build upon each other (point → line → grid → stack → film strip) (#feature/manim_summary)
- `BenchCfg.to_cartesian_animation()` method for rendering dimensional progression animations
- Automatic animation embedding in sweep descriptions via `BenchCfg.describe_sweep()`
- `CartesianProductCfg` and `CartesianProductScene` classes for animation configuration and rendering
- `bencher.results.manim_cartesian` module with Shape, StrobeShape, and TimelineShape classes
- **Complete Usage Guide**: New comprehensive `docs/how_to_use_bencher.md` documentation covering sweep types, result types, and best practices
- Tab bar sweep example (`example_tab_bar_sweep.py`) demonstrating UI layout testing with PIL rendering
- Meta example generation system for creating animation galleries
- 10-color pastel palette for dimensional visualization with proper contrast on white backgrounds
- Film strip metaphor for `over_time` dimension with sprocket holes and frame labels
- Strobe/flash animation for `repeat` dimension with tally mark counters

### Changed 
- **Dark Theme Tab Bar**: Report tabs now use dark background with improved contrast and sticky positioning
- Tab bar styling updated with rounded corners, better spacing, and proper hover states
- Meta example generation now includes animation examples in advanced gallery
- Animation rendering uses unique filenames to prevent file path collisions
- Improved tally mark visuals with thicker strikethrough, larger fonts, and centered labels

### Fixed
- Animation filepath collisions resolved with unique filename generation based on animation parameters
- ListProxy pickle serialization issues for multiprocessing compatibility
- Animation size optimization for better performance and smaller file sizes

## [1.73.1] - 2026-03-27

### Fixed
- Generate optimisation reports for all benchmarks, not just the last (#852)
- Include time event in over_time panel labels and default to last (#849)
- Wrap long description strings in generated examples to fit 100-char line limit (#851)
- Override RTD theme CSS to wrap long lines in docs code blocks (#851)

## [1.73.0] - 2026-03-26

### Added
- `bn.sweep()` API with `bounds=(low, high)` support as the unified replacement for `bn.p()` — `bn.p()` still works but emits a `DeprecationWarning` (#838)
- `SweepBase.__call__()` for concise, type-safe sweep configuration: `Cfg.param.theta([0, 0.5, 1.0])` or `Cfg.param.theta(samples=5)` (#838)
- `SweepBase.with_bounds()` for overriding sweep ranges immutably (#838)
- Dict and inline-dict shorthand for `input_vars` in `plot_sweep`: `{"theta": [0, 0.5, 1.0]}`, `{"theta": 5}`, `{"theta": None}` (#842)
- `atexit` handler to stop Panel servers on exit, preventing process hangs after `bn.run(show=True)` (#841)
- Interactive prompt in terminal mode — press Enter to stop servers after viewing results (#841)
- SIGTERM handler chaining — lazily installed only when servers are created, chains to previous handler instead of calling `sys.exit()` (#841)
- `over_time` parameter on `bn.run()` and `BenchRunner.run()` — enables time-series benchmarking without manually creating a `BenchRunCfg` (#848)
- 2-float 2-categorical aggregation example (`agg_list_2_cat`) demonstrating `aggregate=["direction", "scale"]` on a `GradientSurface` class (#845)

### Changed
- `FloatSweep`/`IntSweep` now store user-supplied bounds as param `softbounds` instead of hard bounds, so values outside the defined sweep range are no longer rejected by `update_params_from_kwargs` (#838)
- `BenchRunCfg.with_defaults()` returns a deep copy and merges defaults into caller-provided configs instead of ignoring them (#840)
- `BenchRunCfg.with_defaults()` raises `ValueError` for unknown parameter names to catch typos early (#840)
- Rename `test/test_bn_p.py` to `test/test_sweep_helper.py` to match new `bn.sweep()` API
- Generated over_time examples now pass `over_time=True` via `bn.run()` kwargs instead of setting `run_cfg.over_time` inside the function body (#848)

### Fixed
- `bn.p()` now raises `ValueError` when `max_level` is used with `SweepBase` objects, which require `run_cfg.level` at execution time (#838)
- `bn.sweep()` / `__call__()` reject combining explicit `values` with `bounds`/`samples` to prevent ambiguous configurations (#838)
- Server shutdown is exception-safe — a failing shutdown on one runner no longer prevents cleanup of remaining runners (#841)
- Shutdown errors are logged to stderr instead of silently swallowed (#841)
- Interactive prompt delayed to appear after async server startup logs (#841)
- Optuna plot failures now show diagnostic `Markdown` panels instead of silently swallowing exceptions (#847)
- `to_optuna_plots()` in `bn.run()` shows a diagnostic when `optimize()` returns `None` (#847)
- `logging.warning` when `dropna` removes all rows from optuna trial data (#847)

## [1.72.3] - 2026-03-24

### Fixed
- `aggregate` parameter in `plot_sweep` now produces the correct plot type for remaining dimensions (e.g. heatmap for 2 remaining floats) instead of always forcing a 1D band plot, collapsing all non-x dimensions

## [1.72.2] - 2026-03-23

### Changed
- `git_time_event()` now uses wall-clock time (`datetime.now()`) instead of commit date, producing labels like `"2024-06-15 14:59 abc1234"` so multiple runs on the same commit get distinct over_time labels
- `git_time_event()` uses `git rev-parse --short HEAD` for the canonical abbreviated SHA instead of hardcoded `[:8]` slicing
- `git_time_event()` falls back to `"<timestamp> unknown"` instead of just the timestamp when git is unavailable, keeping the label format consistent
- Removed the second subprocess call (`git log`) from `git_time_event()`, making it lighter for fork-sensitive environments
- Increased `wrap_long_time_labels` wrap width from 20 to 30 characters to accommodate the longer time-event label format
- Docstring documents the recommended import-time caching pattern for fork-safety in threaded environments (ROS 2, DDS, etc.)

### Performance
- Skip redundant dataset copy in `to_dataset()` for REDUCE/MINMAX paths (#826)
- Single-pass reduction avoids `xr.merge()` in `to_dataset()` (#824)
- Replace DataFrame groupby with xarray sel in curve overlay (#822)
- Batch cross-process hash tests into 2 subprocess invocations (#820)
- Add comprehensive `.save()` performance benchmark and report (#825)

## [1.72.1] - 2026-03-22

### Changed
- **Breaking:** `show_aggregated_time_tab` now defaults to `False`. The aggregated "All Time Points" tab doubled `report.save()` embed cost because Panel must pre-compute JSON patches for every slider position in both tabs. Users who need the aggregated view can set `show_aggregated_time_tab=True`. (#818)

### Added
- `report_save_ms` field on `SweepTimings` so downstream users can instrument `report.save()` cost

## [1.71.0] - 2026-03-21

### Added
- Bencher self-introspection: `SweepTimings` instruments `Bench.run_sweep()` to measure phase-level overhead (dataset setup, job submission, execution, cache checks, etc.) (#793)
- `example_self_benchmark` and `example_self_benchmark_over_time` examples for profiling bencher's own overhead (#793)

### Changed
- Rename import alias convention from `import bencher as bch` to `import bencher as bn` across all examples and tests
- Rename `test/test_bch_p.py` to `test/test_bn_p.py`
- Update AST check in `generate_examples.py` to match new `bn` alias

### Fixed
- Fix `ValueError` crash in `to_optuna_plots()` when `over_time=True` — `TimeSnapshot` param conversion only handled `np.datetime64` but pandas returns `pd.Timestamp` (#792)
- Fix `summarise_optuna_study` for single-objective studies — no longer calls `plot_pareto_front` which requires ≥2 objectives (#795)
- Fix `summarise_optuna_study` for multi-objective studies — passes explicit `target` callbacks to `plot_optimization_history` (#795)
- Fix `sweep_var_to_suggest` fall-through for TimeSnapshot/TimeEvent — now explicitly returns `None` instead of raising `ValueError` (#796)
- Auto-compute `total_ms` in `SweepTimings` and add `inspect` fallback (#796)

## [1.70.4] - 2026-03-20

### Fixed
- Fix curve plots using string-typed over_time (TimeEvent) as x-axis instead of the float input variable — explicitly set kdims in `to_curve_ds` to match `to_line_ds` behavior
- Classify TimeEvent as continuous in plot config so it is treated like TimeSnapshot for plotting
- Add TimeEvent support in optuna conversions and trial building

### Removed
- Remove vestigial `iv_time_event` field from BenchCfg (was never populated)

## [1.70.2] - 2026-03-20

### Fixed
- Fix band plots sharing axes across different metrics
- Fix plot server not working with container port forwarding

## [1.70.1] - 2026-03-19

### Fixed
- Fix over_time slider starting at first position instead of last in embedded HTML — Panel's `DiscreteSlider` sets the Bokeh `Slider.title` to `''`, so the JS that matched by `title === "over_time"` never found the slider; now uses Panel State model's widgets map to reliably locate the slider

## [1.66.3] - 2026-03-14

### Fixed
- Force `DiscreteSlider` widget for the `over_time` dimension so string-based `TimeEvent` coordinates get a slider instead of a dropdown

## [1.66.2] - 2026-03-13

### Fixed
- Fix over_time bar chart broken by unconditional image slider routing — numeric `ResultVar` types were incorrectly routed to `_pane_over_time_slider`, causing `FileNotFoundError` and `ValueError`

## [1.66.1] - 2026-03-13

### Fixed
- Fix `DTypePromotionError` crash when `over_time` coordinate type changes between runs (e.g., `time_event=None` → `time_event="v1.0"`)
- Check `over_time` dtype compatibility before concat, discarding incompatible history with a warning instead of crashing
- Include old/new dtypes in the warning message for easier debugging

## [1.66.0] - 2026-03-12

### Added
- Over-time slider support for BarResult: bar charts now show a time slider when `over_time=True` with multiple time points
- Over-time slider support for DistributionResult (BoxWhisker, Violin): distribution plots now show a time slider when `over_time=True` with multiple time points
- New meta-generated examples combining `over_time=True` with `repeats>1` for 0-1 float input configurations
- Tests for over_time + repeats across bar, distribution, and curve plot types

## [1.65.0] - 2026-03-11

### Fixed
- Fix non-deterministic `hash_persistent()` in 9 result variable classes that broke `over_time` history cache lookups across process invocations
- Fix `ResultVec.hash_persistent()` not including `size` in hash, causing cache key collisions for vectors of different sizes
- Add `_hash_slots()` helper that hashes all `__slots__` by default, with explicit `_hash_exclude` for non-deterministic runtime attributes (`obj`, `container`)
- Add comprehensive auto-discovery tests that will catch any future Result class missing deterministic hashing

## [1.64.0] - 2026-03-11

### Added
- `init_singleton()` now returns a context manager that auto-resets singleton state when first-time init raises, eliminating manual `_seen`/`_instances` cleanup boilerplate
- `reset_singleton()` public classmethod for explicitly clearing singleton state
- Thread-safe singleton operations via internal `threading.Lock`
- Full backward compatibility preserved — `if self.init_singleton():` works identically

## [1.63.0] - 2026-03-09

### Fixed
- Over-time slider now correctly defaults to the most recent time point instead of the first (#756)
- Fixed `DiscreteSlider` dict options handling — `list(w.options)` returned string keys instead of actual values, causing the slider to silently fall back to the first time point
- Added guard against empty widget options to prevent `IndexError`
- Narrowed slider default logic to only target the `over_time` widget, avoiding unintended side effects on other widgets

## [1.62.0] - 2026-03-06

### Added
- Over-time slider for visualizing benchmark results across time steps (#729, #730)
- Single-page scrollable gallery overview with CSS grid cards (#731)
- Feature-specific meta generators for result types, plot types, optimization, sampling, const vars, and statistics (#732)
- `bch.run()` API for simplified benchmark execution (#732)
- Inline rerun viewer support with `rerun_to_pane()` (#717)
- Prebuilt devcontainer image support via GHCR (#136)
- 3D visualization example
- Image, video, and volume plot type examples (#747)
- Full `ComposeType` support across all composable container backends (#746)
- Composable container gallery examples (#746)

### Changed
- Replaced notebook pipeline with Python examples + HTML reports (#734)
- Consolidated generated examples from `meta/generated/` to `example/generated/` and tracked in Git (#735)
- Updated rerun-sdk from 0.29.x to 0.30.1 (#725)
- Replaced `rerun.legacy_notebook` with `rerun_notebook.Viewer`
- Gallery now uses real iframe thumbnails with auto-crop via ResizeObserver
- Skip Tabs sidebar for single-tab reports
- Notebook generation is now fully deterministic across runs
- Updated meta generator `__main__` blocks to use `bch.run()`
- Switched gallery thumbnails from selenium+Firefox to playwright+Chromium (#741)
- Consolidated result types into a single gallery section with sub-headings (#748)
- Improved const vars documentation examples (#749)
- Improved statistics examples to showcase distinct bencher features (#751)

### Fixed
- Panel server dying on `bch.run(show=True)` (#732)
- Widget location fixed by wrapping HoloMaps in `pn.pane.HoloViews` (#730)
- Parameterized sweep benchmark naming when param counter exceeds 5 digits
- Over-time rendering for heatmap/line plots
- `const_vars` hash not chaining accumulated `hash_val` (#723)
- RTD build configuration for Playwright dependencies
- Over-time scrubber not appearing in static HTML
- Surface plot 3D rendering using xarray DataArray directly instead of pivot_table (#747)
- Gallery thumbnails broken on ReadTheDocs (#741)
- Overlay duration bug in composable containers (#746)
- apt package name `libasound2` → `libasound2t64` for Ubuntu 24.04

### Dependencies
- Bumped `rerun-sdk` and `rerun-notebook` to >= 0.30.1
- Updated `actions/checkout` from 4 to 6
- Updated `prefix-dev/setup-pixi` from 0.9.3 to 0.9.4
- Various dependency updates via Dependabot

## [1.60.0] - 2026-01-24

### Changed
- Updated numpy version constraint from `<=2.2.6` to `<=2.4.1` to support latest numpy releases
- Updated all dependencies to latest compatible versions through pixi update

### Fixed
- Resolved historical hvplot compatibility issues with numpy 2.x that were preventing updates

### Technical Details
- The numpy version limitation was due to binary compatibility issues between numpy 2.0 and hvplot that occurred when numpy 2.0 was released in June 2024
- These issues have been fully resolved in the ecosystem, with hvplot 0.12.2 now fully compatible with numpy 2.4.x
- All tests pass successfully with the updated dependencies

## [0.3.10]

Before changelogs
