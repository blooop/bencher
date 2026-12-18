"""The change estimate behind an A/B verdict, and how the evidence block shows it.

Each compared metric gets a ``change`` record in ``comparison.json``: the mean
difference (candidate - baseline), a bootstrap 95% CI and a ``stat_verdict``. The
evidence Markdown draws a numeric sweep as two lines, a categorical sweep as a table,
and three or more metrics on one radar chart.
"""

from __future__ import annotations

import itertools
import math
import re

import numpy as np
import pytest
import xarray as xr

import bencher as bn
from bencher.change_stats import (
    EQUIVALENT,
    NO_SIGNIFICANT_CHANGE,
    NOT_COMPARABLE,
    TOO_FEW_SAMPLES,
    _cell_changes,
    change_between,
    paired_change,
    unpaired_change,
)
from bencher.evidence import (
    BeforeAfterBars,
    CategoryRow,
    CategoryTable,
    _Profile,
    category_table,
    change_line,
    mermaid_chart,
    radar_chart,
)

# --- the statistics on known data ------------------------------------------------


def test_a_constant_shift_gives_a_tight_ci_around_the_shift():
    before = np.array([0.10, 0.22, 0.36, 0.54, 0.76])
    change = paired_change(before, before - 0.09, direction="minimize", margin_percent=10.0)
    assert change["method"] == "paired_bootstrap"
    assert change["n"] == 5
    assert change["ci_level"] == 0.95
    assert change["mean_diff"] == pytest.approx(-0.09)
    assert change["ci_low"] == pytest.approx(-0.09)
    assert change["ci_high"] == pytest.approx(-0.09)
    assert change["stat_verdict"] == "improved"


def test_a_noisy_shift_has_a_ci_that_holds_the_true_shift():
    rng = np.random.default_rng(1)
    before = rng.uniform(1.0, 2.0, size=40)
    after = before + 0.3 + rng.normal(0.0, 0.05, size=40)
    change = paired_change(before, after, direction="minimize", margin_percent=10.0)
    assert change["ci_low"] < 0.3 < change["ci_high"]
    assert change["ci_high"] - change["ci_low"] < 0.1
    assert change["stat_verdict"] == "regressed"


def test_a_maximized_metric_that_rises_is_improved():
    before = np.array([1.0, 2.0, 3.0])
    change = paired_change(before, before + 1.0, direction="maximize", margin_percent=10.0)
    assert change["stat_verdict"] == "improved"


def test_a_metric_with_no_direction_says_which_way_it_moved():
    before = np.array([1.0, 2.0, 3.0])
    change = paired_change(before, before + 1.0, direction="none", margin_percent=10.0)
    assert change["stat_verdict"] == "increased"


def test_a_ci_that_holds_zero_is_no_significant_change():
    before = np.array([1.0, 1.0, 1.0, 1.0])
    after = np.array([1.3, 0.7, 1.4, 0.6])
    change = paired_change(before, after, direction="minimize", margin_percent=10.0)
    assert change["ci_low"] < 0 < change["ci_high"]
    assert change["stat_verdict"] == NO_SIGNIFICANT_CHANGE


def test_a_ci_inside_the_margin_is_equivalent():
    before = np.array([1.0, 2.0, 3.0, 4.0])
    after = before + np.array([0.01, -0.01, 0.02, -0.02])
    change = paired_change(before, after, direction="minimize", margin_percent=10.0)
    assert change["stat_verdict"] == f"{EQUIVALENT} ±10%"
    assert change["equivalence_percent"] == 10.0


def test_one_point_is_too_few_samples_and_has_no_ci():
    change = paired_change(np.array([1.0]), np.array([0.5]), "minimize", 10.0)
    assert change["stat_verdict"] == TOO_FEW_SAMPLES
    assert change["ci_low"] is None
    assert change["ci_high"] is None
    assert change["n"] == 1


def test_non_finite_points_are_dropped_before_the_count():
    before = np.array([1.0, math.nan, 3.0])
    after = np.array([0.5, 1.0, math.inf])
    change = paired_change(before, after, "minimize", 10.0)
    assert change["n"] == 1
    assert change["stat_verdict"] == TOO_FEW_SAMPLES


def test_repeats_without_a_sweep_bootstrap_the_difference_of_means():
    change = unpaired_change(
        np.array([1.0, 1.1, 0.9, 1.0]), np.array([0.5, 0.6, 0.4, 0.5]), "minimize", 10.0
    )
    assert change["method"] == "bootstrap"
    assert change["n_baseline"] == 4
    assert change["n_candidate"] == 4
    assert change["mean_diff"] == pytest.approx(-0.5)
    assert change["ci_low"] <= -0.5 <= change["ci_high"]
    assert change["stat_verdict"] == "improved"


def test_the_bootstrap_is_deterministic():
    rng = np.random.default_rng(7)
    before, after = rng.normal(1, 0.2, 30), rng.normal(1.1, 0.2, 30)
    assert unpaired_change(before, after, "minimize", 10.0) == unpaired_change(
        before, after, "minimize", 10.0
    )
    assert paired_change(before, after, "minimize", 10.0) == paired_change(
        before, after, "minimize", 10.0
    )


# --- through compare_results -----------------------------------------------------

_NOISE = itertools.cycle([0.02, -0.02, 0.01, -0.01])


class Shift(bn.ParametrizedSweep):
    speed = bn.FloatSweep(default=1.0, bounds=(0.5, 2.5), samples=5)
    mode = bn.StringSweep(["eco", "normal", "sport"])
    offset = bn.FloatSweep(default=0.0)
    noisy = bn.BoolSweep(default=False)

    stop_distance = bn.ResultFloat(units="m")
    peak_decel = bn.ResultFloat(units="m/s^2", direction=bn.OptDir.minimize)
    cpu_time = bn.ResultFloat(units="ms", direction=bn.OptDir.minimize)
    zero = bn.ResultFloat(units="count")

    def benchmark(self):
        noise = next(_NOISE) if self.noisy else 0.0
        scale = {"eco": 1.0, "normal": 1.5, "sport": 2.0}[self.mode]
        self.stop_distance = 0.3 * self.speed * scale + self.offset + noise
        self.peak_decel = 2.0 * self.speed + self.offset
        self.cpu_time = 5.0 + self.speed
        self.zero = 0.0


def _shift(offset, input_vars=("speed",), result_vars=("stop_distance",), repeats=1, noisy=False):
    bench = bn.Bench(f"shift_{offset}_{len(input_vars)}_{len(result_vars)}", Shift())
    res = bench.collect(
        input_vars=list(input_vars),
        result_vars=list(result_vars),
        const_vars=[("offset", offset), ("noisy", noisy)],
        run_cfg=bn.BenchRunCfg(repeats=repeats),
    )
    bench.close()
    return res


EXISTING_METRIC_KEYS = {
    "variable",
    "baseline_value",
    "current_value",
    "change_percent",
    "direction",
    "method",
    "regressed",
    "verdict",
}

CELL_METRIC_KEYS = {
    "cells",
    "cells_total",
    "cells_regressed",
    "cells_improved",
    "cells_size_unclear",
    "cells_not_judged",
}


def test_compare_adds_a_change_record_and_keeps_every_existing_key():
    cmp = bn.compare_results(_shift(0.0), _shift(-0.09))
    assert cmp["schema_version"] == 1
    (metric,) = cmp["metrics"]
    assert set(metric) == EXISTING_METRIC_KEYS | {"change"} | CELL_METRIC_KEYS
    assert metric["verdict"] == "improved"
    assert metric["regressed"] is False
    assert metric["method"] == "percentage"
    assert metric["baseline_value"] == pytest.approx(0.45)
    assert metric["current_value"] == pytest.approx(0.36)
    change = metric["change"]
    assert change["method"] == "paired_bootstrap"
    assert change["n"] == 5
    assert change["mean_diff"] == pytest.approx(-0.09)
    assert change["ci_low"] == pytest.approx(-0.09)
    assert change["ci_high"] == pytest.approx(-0.09)
    assert change["stat_verdict"] == "improved"
    assert set(cmp["summary"]) == {"improved", "regressed", "changed, size not clear", "unchanged"}


def test_the_margin_is_the_regression_percentage():
    cmp = bn.compare_results(
        _shift(0.0), _shift(0.0), run_cfg=bn.BenchRunCfg(regression_percentage=5.0)
    )
    change = cmp["metrics"][0]["change"]
    assert change["equivalence_percent"] == 5.0
    assert change["stat_verdict"] == f"{EQUIVALENT} ±5%"


def test_repeats_are_averaged_per_point_before_pairing():
    cmp = bn.compare_results(_shift(0.0, repeats=4, noisy=True), _shift(0.2, repeats=4, noisy=True))
    change = cmp["metrics"][0]["change"]
    assert change["method"] == "paired_bootstrap"
    assert change["n"] == 5
    assert change["mean_diff"] == pytest.approx(0.2, abs=0.02)


def test_no_sweep_with_one_repeat_is_too_few_samples():
    cmp = bn.compare_results(_shift(0.0, input_vars=()), _shift(-0.09, input_vars=()))
    change = cmp["metrics"][0]["change"]
    assert change["method"] == "bootstrap"
    assert change["stat_verdict"] == TOO_FEW_SAMPLES
    assert change["ci_low"] is None


def test_sides_that_swept_different_inputs_are_not_comparable():
    cmp = bn.compare_results(_shift(0.0, input_vars=("speed",)), _shift(0.0, input_vars=("mode",)))
    change = cmp["metrics"][0]["change"]
    assert change["stat_verdict"] == NOT_COMPARABLE
    assert change["ci_low"] is None
    assert change["reason"] == "the sides swept different inputs"


# --- the evidence Markdown -------------------------------------------------------


def _charts(markdown: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)```", markdown, re.DOTALL)


def test_a_numeric_sweep_draws_two_named_lines_with_a_fixed_palette():
    (chart,) = _charts(bn.evidence_markdown(_shift(0.0), _shift(-0.09)))
    assert chart.startswith("---\nconfig:\n")
    assert 'plotColorPalette: "#8c8c8c, #2f81f7"' in chart
    # Named series make GitHub draw a legend, so the title does not name the colors.
    assert 'title "stop_distance (m): before vs after"' in chart
    assert "grey" not in chart
    assert "blue" not in chart
    assert len(re.findall(r'^    line "before" \[', chart, re.MULTILINE)) == 1
    assert len(re.findall(r'^    line "after" \[', chart, re.MULTILINE)) == 1
    assert "bar [" not in chart


def test_the_caption_gives_the_change_and_its_ci():
    md = bn.evidence_markdown(_shift(0.0), _shift(-0.09))
    assert "**stop_distance** improved: mean 0.45 → 0.36 m (-20.0%)" in md
    assert "change -0.09 m, 95% CI [-0.09, -0.09] (paired bootstrap, n=5) → improved" in md


def test_a_categorical_sweep_is_a_table_not_a_chart():
    md = bn.evidence_markdown(
        _shift(0.0, input_vars=("mode",), repeats=3, noisy=True),
        _shift(-0.3, input_vars=("mode",), repeats=3, noisy=True),
    )
    assert "```mermaid" not in md
    assert "| mode | before | after | change | 95% CI (this row alone) |" in md
    rows = re.findall(r"^\| (eco|normal|sport) \|.*\|$", md, re.MULTILINE)
    assert rows == ["eco", "normal", "sport"]
    eco = re.search(r"^\| eco \|.*$", md, re.MULTILINE)[0]
    assert re.search(r"\| -0\.\d+ \| \[-0\.\d+, -0\.\d+\] → improved \|$", eco)


def test_a_categorical_point_with_one_sample_has_no_ci_in_the_table():
    md = bn.evidence_markdown(_shift(0.0, input_vars=("mode",)), _shift(-0.3, input_vars=("mode",)))
    eco = re.search(r"^\| eco \|.*$", md, re.MULTILINE)[0]
    assert "too few samples" in eco


def test_negative_values_are_never_drawn_as_bars():
    md = bn.evidence_markdown(_shift(-2.0, input_vars=()), _shift(-2.5, input_vars=()))
    assert "```diff" in md
    for chart in _charts(md):
        for series in re.findall(r"bar \[(.*)\]", chart):
            assert all(float(v) >= 0 for v in series.split(", "))


def test_a_bar_chart_is_unchanged_for_positive_values():
    chart = mermaid_chart("m", None, BeforeAfterBars(0.3, 0.2), None)
    assert "bar [0.3, 0.2]" in chart


def test_the_evidence_is_byte_identical_across_runs():
    base, cand = _shift(0.0, repeats=3, noisy=True), _shift(0.1, repeats=3, noisy=True)
    first = bn.evidence_markdown(base, cand)
    assert "95% CI" in first
    assert first == bn.evidence_markdown(base, cand)


_THREE = ("stop_distance", "peak_decel", "cpu_time")


def test_three_metrics_get_a_radar_above_the_charts():
    md = bn.evidence_markdown(_shift(0.0, result_vars=_THREE), _shift(-0.2, result_vars=_THREE))
    charts = _charts(md)
    assert "radar-beta" in charts[0]
    assert md.index("radar-beta") < md.index("xychart-beta")
    radar = charts[0]
    assert 'axis m0["stop_distance"], m1["peak_decel"], m2["cpu_time"]' in radar
    assert 'curve before["before"]{1, 1, 1}' in radar
    assert re.search(r"^  min 0$", radar, re.MULTILINE)
    maximum = float(re.search(r"^  max (\S+)$", radar, re.MULTILINE)[1])
    assert maximum >= 1.0


def test_two_metrics_get_no_radar():
    two = _THREE[:2]
    md = bn.evidence_markdown(_shift(0.0, result_vars=two), _shift(-0.2, result_vars=two))
    assert "radar-beta" not in md


def test_a_metric_with_a_zero_baseline_is_left_off_the_radar_and_named():
    four = (*_THREE, "zero")
    md = bn.evidence_markdown(_shift(0.0, result_vars=four), _shift(-0.2, result_vars=four))
    radar = _charts(md)[0]
    assert "radar-beta" in radar
    assert '"zero"' not in radar
    assert "Not on the radar: `zero` (baseline mean is 0)" in md


def _radar_entry(variable, base, cand, direction="maximize"):
    return {
        "variable": variable,
        "baseline_value": base,
        "current_value": cand,
        "direction": direction,
    }


_POSITIVE = [_radar_entry(name, 1.0, 1.2) for name in ("a", "b", "c")]


@pytest.mark.parametrize(("base", "cand"), [(-10.0, -20.0), (-5.0, 0.0)])
def test_a_metric_with_a_negative_baseline_is_left_off_the_radar(base, cand):
    md = radar_chart([*_POSITIVE, _radar_entry("score", base, cand)])
    assert md is not None
    assert '"score"' not in md
    assert "-0" not in md
    assert "Not on the radar: `score` (baseline mean is negative)." in md


def test_the_after_curve_is_each_mean_divided_by_its_baseline():
    md = radar_chart([*_POSITIVE, _radar_entry("d", 2.0, 1.0)])
    assert md is not None
    assert '  curve after["after"]{1.2, 1.2, 1.2, 0.5}' in md.splitlines()


def test_a_metric_with_a_non_finite_candidate_is_left_off_the_radar():
    md = radar_chart([*_POSITIVE, _radar_entry("d", 1.0, math.nan)])
    assert md is not None
    assert '"d"' not in md
    assert "Not on the radar: `d` (candidate mean is not finite)." in md


def test_a_candidate_mean_of_zero_stays_on_the_radar_at_zero():
    md = radar_chart([*_POSITIVE, _radar_entry("d", 2.0, 0.0)])
    assert md is not None
    assert '  curve after["after"]{1.2, 1.2, 1.2, 0}' in md.splitlines()
    assert "changed sign" not in md
    assert "Not on the radar" not in md


def _swept(name, values, offset=0.0, repeats=3):
    data = np.array([[v + offset + 0.01 * r for r in range(repeats)] for v in values])
    return xr.DataArray(
        data, dims=(name, "repeat"), coords={name: list(values), "repeat": range(repeats)}
    )


def test_one_point_at_different_values_is_not_comparable():
    change = change_between(_swept("x", [1.0]), _swept("x", [2.0]), "minimize", 10.0)
    assert change["stat_verdict"] == NOT_COMPARABLE
    assert change["reason"] == "the sides share no swept input point"


def test_one_shared_point_compares_the_repeats_at_that_point():
    change = change_between(_swept("x", [1]), _swept("x", [1, 2], offset=-0.5), "minimize", 10.0)
    assert change["method"] == "bootstrap"
    assert change["n_baseline"] == 3
    assert change["n_candidate"] == 3
    assert change["mean_diff"] == pytest.approx(-0.5)
    assert change["stat_verdict"] == "improved"


def test_a_partial_overlap_pairs_the_shared_points():
    change = change_between(
        _swept("speed", [1, 2, 3]), _swept("speed", [2, 3, 4], offset=0.5), "minimize", 10.0
    )
    assert change["method"] == "paired_bootstrap"
    assert change["n"] == 2
    assert change["mean_diff"] == pytest.approx(0.5)


def test_a_zero_percentage_override_is_a_zero_margin():
    cfg = bn.BenchRunCfg(regression_overrides={"stop_distance": {"percentage": 0.0}})
    cmp = bn.compare_results(_shift(0.0), _shift(0.0), run_cfg=cfg)
    assert cmp["metrics"][0]["change"]["equivalence_percent"] == 0.0


def test_a_zero_regression_percentage_is_a_zero_margin():
    cmp = bn.compare_results(
        _shift(0.0), _shift(0.0), run_cfg=bn.BenchRunCfg(regression_percentage=0.0)
    )
    assert cmp["metrics"][0]["change"]["equivalence_percent"] == 0.0


def test_a_percentage_override_sets_the_margin():
    cfg = bn.BenchRunCfg(regression_overrides={"stop_distance": {"percentage": 15.0}})
    cmp = bn.compare_results(_shift(0.0), _shift(0.0), run_cfg=cfg)
    change = cmp["metrics"][0]["change"]
    assert change["equivalence_percent"] == 15.0
    assert change["stat_verdict"] == f"{EQUIVALENT} ±15%"


def _with_change(threshold_verdict, change):
    return {"variable": "m", "verdict": threshold_verdict, "change": change}


def test_the_caption_notes_a_threshold_verdict_the_ci_does_not_support():
    change = paired_change(
        np.array([1.0, 1.0, 1.0, 1.0]), np.array([1.3, 0.7, 1.4, 0.6]), "minimize", 10.0
    )
    assert change["stat_verdict"] == NO_SIGNIFICANT_CHANGE
    line = change_line(_with_change("improved", change), None)
    assert line is not None
    assert line.endswith("→ no significant change; the threshold verdict says improved")


def test_the_caption_has_no_note_when_the_verdicts_agree():
    before = np.array([1.0, 2.0, 3.0])
    change = paired_change(before, before - 0.5, "minimize", 10.0)
    line = change_line(_with_change("improved", change), None)
    assert line is not None
    assert line.endswith("→ improved")
    assert "threshold verdict" not in line


def _undirected_rise():
    before = 10.0 + np.random.default_rng(0).normal(0.0, 0.1, 40)
    change = paired_change(before, before * 1.2, "none", 10.0)
    assert change["stat_verdict"] == "increased"
    return change


def test_an_undirected_metric_notes_a_threshold_verdict_that_missed_the_move():
    line = change_line(_with_change("unchanged", _undirected_rise()), None)
    assert line is not None
    assert line.endswith("→ increased; the threshold verdict says unchanged")


def test_an_undirected_metric_has_no_note_when_both_verdicts_saw_the_move():
    line = change_line(_with_change("regressed", _undirected_rise()), None)
    assert line is not None
    assert line.endswith("→ increased")


def test_two_scalable_metrics_of_four_get_no_radar():
    entries = [*_POSITIVE[:2], _radar_entry("z1", 0.0, 1.0), _radar_entry("z2", 0.0, 1.0)]
    md = radar_chart(entries)
    assert md is not None
    assert "radar-beta" not in md
    assert md.startswith("No radar: only 2 metrics can be scaled to their baseline.")


def test_one_scalable_metric_is_named_in_the_singular():
    zeros = [_radar_entry(f"z{i}", 0.0, 1.0) for i in range(3)]
    md = radar_chart([_POSITIVE[0], *zeros])
    assert md is not None
    assert md.startswith("No radar: only 1 metric can be scaled to its baseline.")


def test_a_profile_must_carry_its_points():
    fields = {"swept": ("x",), "x": (1, 2), "mean": np.zeros(2), "std": np.zeros(2), "samples": 2}
    with pytest.raises(TypeError):
        _Profile(**fields)


def test_a_category_table_renders_one_line_per_row():
    change = unpaired_change(np.array([1.0, 1.1]), np.array([0.5, 0.6]), "minimize", 10.0)
    plan = CategoryTable("mode", (CategoryRow("eco", 1.05, 0.55, change),))
    table = category_table("m", None, plan)
    assert table.splitlines()[-1].startswith("| eco | 1.05 | 0.55 | -0.5 | [")


def test_a_category_table_says_its_interval_is_for_one_row_alone():
    # The worst-cell line uses an interval corrected for the number of cells, so it can
    # give the same cell a wider interval and another word: the table says why.
    change = unpaired_change(np.array([1.0, 1.1]), np.array([0.5, 0.6]), "minimize", 10.0)
    plan = CategoryTable("mode", (CategoryRow("eco", 1.05, 0.55, change),))
    table = category_table("m", None, plan)
    assert "| mode | before | after | change | 95% CI (this row alone) |" in table
    assert "worst-cell line" in table.splitlines()[1]


def test_a_metric_with_no_direction_that_falls_decreased():
    before = np.array([1.0, 2.0, 3.0])
    change = paired_change(before, before - 1.0, direction="none", margin_percent=10.0)
    assert change["stat_verdict"] == "decreased"


def test_a_maximized_metric_that_falls_is_regressed():
    before = np.array([1.0, 2.0, 3.0])
    change = paired_change(before, before - 1.0, direction="maximize", margin_percent=10.0)
    assert change["stat_verdict"] == "regressed"


def test_the_caption_says_too_few_samples_for_one_repeat_without_a_sweep():
    md = bn.evidence_markdown(_shift(0.0, input_vars=()), _shift(-0.09, input_vars=()))
    assert "change: too few samples for a CI (n=1 vs 1)" in md


def test_the_caption_says_why_the_sides_are_not_comparable():
    md = bn.evidence_markdown(_shift(0.0, input_vars=("speed",)), _shift(0.0, input_vars=("mode",)))
    assert "change: not comparable (the sides swept different inputs)" in md


class Piped(bn.ParametrizedSweep):
    label = bn.StringSweep(["a|b", "c"])
    offset = bn.FloatSweep(default=0.0)

    value = bn.ResultFloat(units="m")

    def benchmark(self):
        self.value = 1.0 + self.offset


def _piped(offset):
    bench = bn.Bench(f"piped_{offset}", Piped())
    res = bench.collect(
        input_vars=["label"], result_vars=["value"], const_vars=[("offset", offset)]
    )
    bench.close()
    return res


def test_a_category_with_a_pipe_stays_in_one_table_cell():
    md = bn.evidence_markdown(_piped(0.0), _piped(-0.1))
    rows = re.findall(r"^\| (\S+) \| 1 \| 0\.9 \|", md, re.MULTILINE)
    assert rows == ["a\\|b", "c"]


def test_a_bool_sweep_is_a_table_not_a_chart():
    md = bn.evidence_markdown(
        _shift(0.0, input_vars=("noisy",)), _shift(-0.1, input_vars=("noisy",))
    )
    assert "xychart-beta" not in md
    rows = re.findall(r"^\| (False|True) \|", md, re.MULTILINE)
    assert rows == ["False", "True"]


@pytest.mark.parametrize(
    ("base", "cand", "reason"),
    [
        (math.nan, 1.0, "baseline mean is not finite"),
        (1.0, -1.0, "the mean changed sign"),
        (-1.0, 0.0, "baseline mean is negative"),
    ],
)
def test_a_metric_that_cannot_be_scaled_is_left_off_the_radar(base, cand, reason):
    md = radar_chart([*_POSITIVE, _radar_entry("score", base, cand)])
    assert md is not None
    assert '"score"' not in md
    assert f"Not on the radar: `score` ({reason})." in md


def test_the_radar_max_leaves_room_above_the_largest_ratio():
    entries = [_radar_entry("a", 1.0, 1.5), *_POSITIVE[1:], _radar_entry("d", 2.0, 2.0)]
    md = radar_chart(entries)
    assert md is not None
    assert re.search(r"^  max 1\.7$", md, re.MULTILINE)


def test_a_ratio_above_ten_thousand_writes_the_radar_max_without_an_exponent():
    entries = [
        _radar_entry("a", 1.0, 10000.0),
        _radar_entry("b", 1.0, 1.0),
        _radar_entry("c", 1.0, 0.5),
    ]
    md = radar_chart(entries)
    assert md is not None
    text = re.search(r"^  max (\S+)$", md, re.MULTILINE)[1]
    assert "e" not in text.lower()
    assert float(text) >= 10000.0


def test_the_radar_says_which_way_is_better():
    entries = [*_POSITIVE[:2], _radar_entry("cost", 2.0, 1.0, direction="minimize")]
    md = radar_chart(entries)
    assert md is not None
    assert "Lower is better for `cost`." in md
    assert "Higher is better for `a`, `b`." in md


def test_the_radar_front_matter_keeps_the_curves_readable_in_dark_mode():
    # Rings get in the way of the curves, and the "before" curve already marks 1:
    # no rings, thick strokes and a pale curve fill keep both curves visible.
    md = bn.evidence_markdown(_shift(0.0, result_vars=_THREE), _shift(-0.2, result_vars=_THREE))
    radar = _charts(md)[0]
    front, body = radar.split("---\nradar-beta\n")
    assert "  radar:\n    curveTension: 0\n" in front
    assert "      curveStrokeWidth: 3\n" in front
    assert "      curveOpacity: 0.12\n" in front
    assert "      graticuleOpacity: 0\n" in front
    assert "      graticuleStrokeWidth: 0\n" in front
    assert re.search(r"^  ticks 1$", body, re.MULTILINE)
    assert re.search(r"^  graticule polygon$", body, re.MULTILINE)


# --- _cell_changes: one record per candidate input cell ------------------------------


def _cells_da(values, xs=(0, 1, 2)) -> xr.DataArray:
    """A (x, repeat) array: one row of repeats per cell."""
    return xr.DataArray(
        np.asarray(values, dtype=float), dims=("x", "repeat"), coords={"x": list(xs)}
    )


_STEADY = [[10.0, 10.1, 9.9]] * 3


def test_cell_changes_flags_the_cell_that_moved():
    cand = [[10.0, 10.1, 9.9], [12.0, 12.1, 11.9], [10.0, 10.1, 9.9]]
    cells = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "minimize", 10.0)
    assert [c["verdict"] for c in cells] == ["unchanged", "regressed", "unchanged"]
    moved = cells[1]
    assert moved["inputs"] == {"x": 1}
    assert (moved["n_baseline"], moved["n_candidate"]) == (3, 3)
    assert moved["change_percent"] == pytest.approx(20.0)
    assert moved["ci_level"] == pytest.approx(1 - 0.05 / 3)
    assert moved["ci_low"] < moved["mean_diff"] < moved["ci_high"]


def test_cell_changes_on_a_string_input_beside_an_input_with_one_value():
    # pandas 3 stores the string coordinate as an Arrow-backed array; xarray before
    # 2025.8 raised IndexError when it stacked it over the length-1 "speed" input.
    def grid(values):
        return xr.DataArray(
            np.asarray(values, dtype=float)[:, None, :],
            dims=("obj", "speed", "repeat"),
            coords={"obj": ["mug", "box", "can"], "speed": [2.0]},
        )

    cand = [[10.0, 10.1, 9.9], [12.0, 12.1, 11.9], [10.0, 10.1, 9.9]]
    cells = _cell_changes(grid(_STEADY), grid(cand), "minimize", 10.0)
    assert [c["inputs"] for c in cells] == [
        {"obj": "mug", "speed": 2.0},
        {"obj": "box", "speed": 2.0},
        {"obj": "can", "speed": 2.0},
    ]
    assert [c["verdict"] for c in cells] == ["unchanged", "regressed", "unchanged"]


def test_cell_changes_labels_each_cell_of_a_two_input_grid():
    def grid(objs, moved=None):
        values = np.tile([10.0, 10.1, 9.9], (len(objs), 2, 1))
        if moved is not None:
            values[objs.index(moved), 0] += 2.0
        return xr.DataArray(
            values,
            dims=("obj", "speed", "repeat"),
            coords={"obj": list(objs), "speed": [1.0, 2.0]},
        )

    objs = ["mug", "box", "can"]
    for base_objs in (objs, ["can", "mug", "box"]):
        cells = _cell_changes(grid(base_objs), grid(objs, moved="box"), "minimize", 10.0)
        assert [c["inputs"] for c in cells] == [
            {"obj": o, "speed": s} for o in objs for s in (1.0, 2.0)
        ]
        moved = [c for c in cells if c["verdict"] != "unchanged"]
        assert [(c["inputs"], c["verdict"]) for c in moved] == [
            ({"obj": "box", "speed": 1.0}, "regressed")
        ]


def test_cell_changes_mirrors_for_maximize_and_no_direction():
    cand = [[10.0, 10.1, 9.9], [12.0, 12.1, 11.9], [10.0, 10.1, 9.9]]
    up = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "maximize", 10.0)
    assert up[1]["verdict"] == "improved"
    free = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "none", 10.0)
    assert free[1]["verdict"] == "increased"


def test_a_move_inside_the_margin_is_unchanged():
    cand = [[10.0, 10.1, 9.9], [10.5, 10.51, 10.49], [10.0, 10.1, 9.9]]
    cells = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "minimize", 10.0)
    assert cells[1]["verdict"] == "unchanged"
    assert 0 < cells[1]["ci_low"] < cells[1]["ci_high"] < 1.0  # clear of 0, inside ±10%


def test_a_clear_move_whose_size_is_unclear_has_its_own_word():
    # +8%: the interval clears 0 and reaches past the 10% margin, the mean does not.
    cand = [[10.0, 10.1, 9.9], [10.8, 10.81, 10.79], [10.0, 10.1, 9.9]]
    cells = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "minimize", 10.0)
    assert cells[1]["verdict"] == "changed, size not clear"
    assert 0 < cells[1]["ci_low"] < 1.0 < cells[1]["ci_high"]


def test_a_clear_small_move_on_the_good_side_is_unchanged():
    # -8% on a minimized metric: regression detection lists an unclear size only on
    # the bad side, so the mirror of the +8% cell above is unchanged, not unclear.
    cand = [[10.0, 10.1, 9.9], [9.2, 9.21, 9.19], [10.0, 10.1, 9.9]]
    cells = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "minimize", 10.0)
    assert cells[1]["verdict"] == "unchanged"
    assert _cell_changes(_cells_da(_STEADY), _cells_da(cand), "maximize", 10.0)[1]["verdict"] == (
        "changed, size not clear"
    )
    assert _cell_changes(_cells_da(_STEADY), _cells_da(cand), "none", 10.0)[1]["verdict"] == (
        "changed, size not clear"
    )


def test_compare_cells_say_their_interval_uses_repeat_noise_only():
    # Compare has one run on each side, so there is no estimate of the run-to-run noise.
    cand = [[10.0, 10.1, 9.9], [12.0, 12.1, 11.9], [10.0, 10.1, 9.9]]
    cells = _cell_changes(_cells_da(_STEADY), _cells_da(cand), "minimize", 10.0)
    assert {c["noise"] for c in cells} == {"repeat noise only"}


def test_a_clear_move_from_a_zero_baseline_is_judged_on_its_absolute_change():
    zero = [[0.0, 0.01, -0.01]] * 3
    cand = [[0.0, 0.01, -0.01], [2.0, 2.01, 1.99], [0.0, 0.01, -0.01]]
    cells = _cell_changes(_cells_da(zero), _cells_da(cand), "minimize", 10.0)
    assert cells[1]["baseline_mean"] == 0.0
    assert cells[1]["change_percent"] is None
    assert cells[1]["verdict"] == "regressed"


def test_cell_changes_lists_each_candidate_cell_and_drops_baseline_only_cells():
    # m counts the cells with a candidate sample, so the list holds each of them.
    base = _cells_da(_STEADY, xs=(0, 1, 2))
    cand = _cells_da(_STEADY, xs=(1, 2, 3))
    cells = _cell_changes(base, cand, "minimize", 10.0)
    assert [c["inputs"]["x"] for c in cells] == [1, 2, 3]
    assert [c["verdict"] for c in cells] == ["unchanged", "unchanged", "not judged"]
    assert (cells[2]["n_baseline"], cells[2]["baseline_mean"]) == (0, None)


def test_one_sample_on_each_side_is_not_judged():
    cells = _cell_changes(_cells_da([[10.0]] * 3), _cells_da([[13.0]] * 3), "minimize", 10.0)
    assert {c["verdict"] for c in cells} == {"not judged"}
    assert all(c["ci_low"] is None for c in cells)


def test_one_sample_on_one_side_is_judged_with_the_other_sides_noise():
    """The agent guide's rule: only one sample on *each* side leaves a cell not judged."""
    cells = _cell_changes(_cells_da([[10.0]] * 3), _cells_da(_STEADY), "minimize", 10.0)
    assert {c["verdict"] for c in cells} == {"unchanged"}
    assert all(c["ci_low"] is not None for c in cells)


def test_no_swept_input_gives_no_cells():
    base = xr.DataArray([10.0, 10.1], dims=("repeat",))
    assert _cell_changes(base, base + 2, "minimize", 10.0) == []


def test_a_one_cell_grid_gives_no_cells():
    # One cell is the grid mean, which the change record already judges.
    base, cand = _cells_da([[10.0, 10.1, 9.9]], xs=(0,)), _cells_da([[12.0, 12.1, 11.9]], xs=(0,))
    assert _cell_changes(base, cand, "minimize", 10.0) == []


def test_the_comparison_json_writes_a_date_or_enum_cell_input(tmp_path, monkeypatch):
    """A cell input can be a date or an enum; the comparison JSON must still write."""
    import datetime as dt
    import enum
    import json as _json

    from bencher import report_export

    class Color(enum.Enum):
        RED = "red"

    data = {"metrics": [{"cells": [{"inputs": {"day": dt.date(2026, 1, 2), "c": Color.RED}}]}]}
    monkeypatch.setattr(report_export, "compare_results", lambda *a, **k: data)
    path = report_export.comparison_to_json(None, None, tmp_path / "c.json")
    cell = _json.loads(path.read_text())["metrics"][0]["cells"][0]
    assert cell["inputs"] == {"day": "2026-01-02", "c": "red"}
