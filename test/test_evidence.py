"""PR-ready evidence from two results: the Markdown block and the PNG charts."""

from __future__ import annotations

import itertools
import json
import math
import re
from typing import ClassVar

import numpy as np
import pytest
from matplotlib.figure import Figure
from matplotlib.image import imread

import bencher as bn
from bencher.evidence import BeforeAfterBars, mermaid_chart
from bencher.render import main, save_result

_NOISE = itertools.cycle([0.5, -0.5])


class Braking(bn.ParametrizedSweep):
    speed = bn.FloatSweep(default=1.0, bounds=(1.0, 3.0), samples=3)
    load = bn.FloatSweep(default=1.0, bounds=(1.0, 2.0), samples=2)
    gain = bn.FloatSweep(default=0.2)
    noisy = bn.BoolSweep(default=False)

    stop_distance = bn.ResultFloat(units="m", claim="< 0.7")

    def benchmark(self):
        noise = next(_NOISE) if self.noisy else 0.0
        self.stop_distance = self.gain * self.speed * self.load + noise


def _collect(gain, input_vars=("speed",), repeats=1, noisy=False, samples=3):
    bench = bn.Bench(f"braking_{gain}", Braking())
    res = bench.collect(
        input_vars=[
            Braking.param.speed.with_samples(samples) if v == "speed" else v for v in input_vars
        ],
        result_vars=["stop_distance"],
        const_vars=[("gain", gain), ("noisy", noisy)],
        run_cfg=bn.BenchRunCfg(repeats=repeats),
    )
    bench.close()
    return res


def _chart(markdown: str) -> str:
    return re.search(r"```mermaid\n(.*?)```", markdown, re.DOTALL)[1]


def test_one_swept_input_draws_before_and_after_as_two_lines():
    md = bn.evidence_markdown(_collect(0.3), _collect(0.2))
    chart = _chart(md)
    assert "\nxychart-beta\n" in chart
    assert 'title "stop_distance (m): before vs after"' in chart
    assert 'x-axis "speed" ["1", "2", "3"]' in chart
    assert 'line "before" [0.3, 0.6, 0.9]\n    line "after" [0.2, 0.4, 0.6]' in chart
    lo, hi = map(float, re.search(r"y-axis \"[^\"]*\" (\S+) --> (\S+)", chart).groups())
    assert lo == 0
    assert hi >= 0.9


def test_the_caption_gives_verdict_values_claim_and_provenance():
    md = bn.evidence_markdown(_collect(0.3), _collect(0.2))
    assert "**stop_distance** improved: mean 0.6 → 0.4 m (-33.3%)" in md
    assert (
        "claim `< 0.7`: baseline fails (worst 0.9 at speed=3, repeat=1)"
        " → candidate holds (worst 0.6 at speed=3, repeat=1)" in md
    )
    assert "3 samples" in md


def test_no_swept_input_compares_one_bar_per_side():
    chart = _chart(bn.evidence_markdown(_collect(0.3, input_vars=()), _collect(0.2, input_vars=())))
    assert 'x-axis ["before", "after"]' in chart
    assert "bar [0.3, 0.2]" in chart
    assert "line" not in chart


def test_the_y_range_holds_the_claim_threshold():
    # Values near 0.2 with a claim at 0.7: the range must reach the threshold.
    chart = _chart(
        bn.evidence_markdown(_collect(0.1, input_vars=()), _collect(0.09, input_vars=()))
    )
    lo, hi = map(float, re.search(r"y-axis \"[^\"]*\" (\S+) --> (\S+)", chart).groups())
    assert hi >= 0.7
    # A change of 0.01 on an axis from 0 would be under 5% of it: the axis starts above 0.
    assert 0 < lo <= 0.09


def test_two_swept_inputs_draw_a_heatmap_not_an_image():
    md = bn.evidence_markdown(
        _collect(0.3, input_vars=("speed", "load")),
        _collect(0.2, input_vars=("speed", "load")),
    )
    assert "```mermaid" not in md
    assert "![" not in md
    assert "| speed ↓ load → |" in md


def test_a_spread_as_large_as_the_change_draws_std_lines_not_an_image():
    md = bn.evidence_markdown(
        _collect(0.3, repeats=2, noisy=True), _collect(0.29, repeats=2, noisy=True)
    )
    assert "![" not in md
    assert 'line "before +1 std"' in _chart(md)


def test_a_long_sweep_is_binned_to_at_most_thirty_points():
    chart = _chart(bn.evidence_markdown(_collect(0.3, samples=70), _collect(0.2, samples=70)))
    labels = re.search(r"x-axis \"speed\" \[(.*)\]", chart)[1].split(", ")
    # 70 points in bins of ceil(70 / 30) = 3 make 24 points per line.
    assert len(labels) == 24
    before, after = re.findall(r"line \"\w+\" \[(.*)\]", chart)
    assert len(before.split(", ")) == len(after.split(", ")) == len(labels)
    speeds = np.linspace(1.0, 3.0, 70)
    assert float(before.split(", ")[0]) == pytest.approx(0.3 * speeds[:3].mean(), rel=1e-3)


def test_quotes_in_units_do_not_break_the_title():
    base, cand = _collect(0.3), _collect(0.2)
    for res in (base, cand):
        res.bench_cfg.result_vars[0].units = 'm "wet"'
    title = re.search(r"title (.*)", _chart(bn.evidence_markdown(base, cand)))[1]
    assert title.count('"') == 2


def test_a_metric_that_reads_zero_on_both_sides_still_charts(monkeypatch):
    base, cand = _collect(0.0, input_vars=()), _collect(0.0, input_vars=())
    for res in (base, cand):
        monkeypatch.setattr(res.bench_cfg.result_vars[0], "claim", None)
    assert "bar [0, 0]" in _chart(bn.evidence_markdown(base, cand))


_NUMBER = r"-?\d+(\.\d+)?"


@pytest.mark.parametrize(
    ("before", "after", "bars"),
    [
        (1e5, 2e5, 'line "before" [100000, 200000, 300000]'),
        (2e-6, 1e-6, 'line "before" [0.000002, 0.000004, 0.000006]'),
    ],
)
def test_large_and_small_values_are_written_without_an_exponent(before, after, bars):
    # Mermaid's xychart grammar has no exponent: "1e+05" is a parse error on GitHub.
    chart = _chart(bn.evidence_markdown(_collect(before), _collect(after)))
    assert bars in chart
    axis = re.search(r"y-axis \"[^\"]*\" (\S+) --> (\S+)", chart)
    assert all(re.fullmatch(_NUMBER, bound) for bound in axis.groups())
    for series in re.findall(r"(?:bar|line(?: \"\w+\")?) \[(.*)\]", chart):
        assert all(re.fullmatch(_NUMBER, v) for v in series.split(", "))


def test_a_png_draws_a_side_that_swept_nothing_beside_one_that_swept(tmp_path):
    # The change added a swept input: the baseline is one value, the candidate a curve.
    pngs = bn.write_evidence_pngs(_collect(0.3, input_vars=()), _collect(0.2), tmp_path)
    assert imread(pngs["stop_distance"]).shape[0] > 0


@pytest.fixture(name="saved")
def saved_pair(tmp_path):
    a = save_result(_collect(0.3, input_vars=("speed", "load")), tmp_path / "a.pkl")
    b = save_result(_collect(0.2, input_vars=("speed", "load")), tmp_path / "b.pkl")
    return a, b


def test_compare_writes_markdown_and_one_png_per_metric(saved, tmp_path):
    a, b = saved
    md, png_dir = tmp_path / "out" / "evidence.md", tmp_path / "out" / "png"
    assert main(["compare", str(a), str(b), "--markdown", str(md), "--png", str(png_dir)]) == 0
    assert ".png" not in md.read_text(encoding="utf-8")
    image = imread(png_dir / "stop_distance.png")
    assert image.shape[:2] == (440, 880)


def test_compare_markdown_alone_writes_no_png(saved, tmp_path):
    a, b = saved
    md = tmp_path / "evidence.md"
    assert main(["compare", str(a), str(b), "--markdown", str(md)]) == 0
    assert ".png" not in md.read_text(encoding="utf-8")
    assert list(tmp_path.rglob("*.png")) == []


def test_compare_png_url_base_is_accepted_but_adds_no_link(saved, tmp_path, capsys):
    a, b = saved
    md = tmp_path / "evidence.md"
    base = "https://raw.githubusercontent.com/o/r/sha/evidence"
    args = ["compare", str(a), str(b), "--markdown", str(md), "--png-url-base", base]
    assert main(args) == 0
    assert "--png-url-base is deprecated" in capsys.readouterr().err
    assert base not in md.read_text(encoding="utf-8")


def test_compare_json_still_works_and_carries_the_claim(saved, tmp_path):
    a, b = saved
    out = tmp_path / "cmp.json"
    assert main(["compare", str(a), str(b), "--json", str(out)]) == 0
    metric = json.loads(out.read_text(encoding="utf-8"))["metrics"][0]
    assert metric["claim"]["candidate"]["holds"] is False  # 0.2 * 3 * 2 = 1.2


def test_compare_needs_at_least_one_output(saved):
    a, b = saved
    with pytest.raises(SystemExit) as exc:
        main(["compare", str(a), str(b)])
    assert exc.value.code == 2


@pytest.mark.parametrize(("before", "after"), [(123456.7, 123500.0), (12345678.0, 12345679.0)])
def test_a_small_change_on_a_large_value_stays_visible_in_the_chart_text(before, after):
    chart = mermaid_chart("m", None, BeforeAfterBars(before, after), None)
    bars = re.search(r"bar \[(.*)\]", chart)[1].split(", ")
    lo, hi = re.search(r"y-axis \"[^\"]*\" (\S+) --> (\S+)", chart).groups()
    assert all(re.fullmatch(_NUMBER, v) for v in [*bars, lo, hi])
    assert bars[0] != bars[1]
    assert float(lo) < float(hi)
    assert float(lo) <= min(before, after)
    assert float(hi) >= max(before, after)


class Tuning(bn.ParametrizedSweep):
    fine = bn.FloatSweep(default=1000.0, bounds=(1000.0, 1001.0), samples=10)
    count = bn.IntSweep(default=10000, bounds=(10000, 10039))
    gain = bn.FloatSweep(default=0.2)

    cost = bn.ResultFloat(units="s")

    def benchmark(self):
        self.cost = self.gain * (1.0 + self.fine + self.count)


def _collect_tuning(gain, input_var):
    bench = bn.Bench(f"tuning_{gain}_{input_var}", Tuning())
    res = bench.collect(input_vars=[input_var], result_vars=["cost"], const_vars=[("gain", gain)])
    bench.close()
    return res


@pytest.mark.parametrize("input_var", ["fine", "count"])
def test_sweep_labels_are_unique_and_written_without_an_exponent(input_var):
    md = bn.evidence_markdown(_collect_tuning(0.3, input_var), _collect_tuning(0.2, input_var))
    labels = re.search(rf"x-axis \"{input_var}\" \[(.*)\]", _chart(md))[1].split(", ")
    assert len(set(labels)) == len(labels)
    assert all(re.fullmatch(rf'"{_NUMBER}"', label) for label in labels)


def test_a_png_draws_sides_that_swept_different_inputs_each_against_its_own(tmp_path, monkeypatch):
    figures = []
    save = Figure.savefig

    def record(fig, *args, **kwargs):
        figures.append(fig)
        return save(fig, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", record)
    bn.write_evidence_pngs(
        _collect(0.3, input_vars=("speed",)), _collect(0.2, input_vars=("load",)), tmp_path
    )
    (fig,) = figures
    assert {ax.get_xlabel() for ax in fig.axes} == {"speed", "load"}


class Margin(bn.ParametrizedSweep):
    speed = bn.FloatSweep(default=1.0, bounds=(1.0, 3.0), samples=3)
    floor = bn.FloatSweep(default=0.0)

    margin = bn.ResultFloat(units="m", claim="> 0")

    def benchmark(self):
        self.margin = self.floor if self.speed == 3.0 else self.speed


def _collect_margin(floor):
    bench = bn.Bench(f"margin_{floor}", Margin())
    res = bench.collect(input_vars=["speed"], result_vars=["margin"], const_vars=[("floor", floor)])
    bench.close()
    return res


def test_a_minus_inf_worst_sample_is_not_captioned_as_inf():
    md = bn.evidence_markdown(_collect_margin(1.0), _collect_margin(-math.inf))
    claim = re.search(r"claim `> 0`: .*", md)[0]
    assert "candidate fails" in claim
    assert "worst inf" not in claim


def test_png_dir_writes_pngs_the_markdown_does_not_link(tmp_path):
    md, png_dir = tmp_path / "out" / "e.md", tmp_path / "out" / "png"
    bn.write_evidence(
        _collect(0.3, input_vars=("speed", "load")),
        _collect(0.2, input_vars=("speed", "load")),
        markdown_path=md,
        png_dir=png_dir,
    )
    assert ".png" not in md.read_text(encoding="utf-8")
    assert (png_dir / "stop_distance.png").exists()


def test_a_baseline_that_swept_nothing_against_a_swept_candidate_compares_the_means():
    md = bn.evidence_markdown(_collect(0.3, input_vars=()), _collect(0.2))
    assert "```mermaid" not in md
    assert "![" not in md
    assert "| all points |" in md


def test_a_point_with_no_recorded_sample_is_left_out_of_a_table():
    md = bn.evidence_markdown(_collect_margin(1.0), _collect_margin(math.nan))
    assert "```mermaid" not in md
    assert "![" not in md
    assert "Left out:" in md


class Fleet(bn.ParametrizedSweep):
    robot = bn.StringSweep([f"r{i:02d}" for i in range(31)])
    gain = bn.FloatSweep(default=0.2)

    load = bn.ResultFloat(units="kg")

    def benchmark(self):
        self.load = self.gain * int(self.robot[1:])


def _collect_fleet(gain):
    bench = bn.Bench(f"fleet_{gain}", Fleet())
    res = bench.collect(input_vars=["robot"], result_vars=["load"], const_vars=[("gain", gain)])
    bench.close()
    return res


def test_more_than_thirty_categories_get_a_table():
    md = bn.evidence_markdown(_collect_fleet(0.3), _collect_fleet(0.2))
    assert "```mermaid" not in md
    assert "![" not in md
    assert len(re.findall(r"^\| r\d\d \|", md, re.MULTILINE)) == 31


def test_markdown_alone_with_only_charted_metrics_writes_no_png(tmp_path):
    files = bn.write_evidence(_collect(0.3), _collect(0.2), markdown_path=tmp_path / "e.md")
    assert "```mermaid" in (tmp_path / "e.md").read_text(encoding="utf-8")
    assert files.pngs == {}
    assert list(tmp_path.rglob("*.png")) == []


class Decel(bn.ParametrizedSweep):
    speed = bn.FloatSweep(default=1.0, bounds=(1.0, 3.0), samples=3)
    stop_distance = bn.ResultFloat(units="m", claim="< 0.7")
    peak_decel = bn.ResultFloat(units="m/s^2", claim="< 3.0")
    reaction = bn.ResultFloat(units="s")

    def benchmark(self):
        self.stop_distance = 0.2 * self.speed
        self.peak_decel = 1.5 * self.speed  # 4.5 at speed=3: the claim fails
        self.reaction = 0.1


def _collect_decel(result_vars):
    bench = bn.Bench("decel", Decel())
    res = bench.collect(input_vars=["speed"], result_vars=list(result_vars))
    bench.close()
    return res


@pytest.fixture(name="unpaired")
def unpaired_pair(tmp_path):
    """The candidate adds `peak_decel`; the base has `reaction`, which the candidate dropped."""
    a = save_result(_collect_decel(["stop_distance", "reaction"]), tmp_path / "a.pkl")
    b = save_result(_collect_decel(["stop_distance", "peak_decel"]), tmp_path / "b.pkl")
    return a, b


def test_the_claims_block_judges_a_metric_the_baseline_does_not_have():
    md = bn.evidence_markdown(
        _collect_decel(["stop_distance", "reaction"]),
        _collect_decel(["stop_distance", "peak_decel"]),
    )
    block = md.split("```mermaid")[0]
    assert "**Claims**" in block
    assert (
        "- `peak_decel` `< 3`: candidate fails (worst 4.5 at speed=3, repeat=1) · no baseline"
        in block
    )
    assert (
        "- `stop_distance` `< 0.7`: candidate holds (worst 0.6 at speed=3, repeat=1)"
        " · baseline holds (worst 0.6 at speed=3, repeat=1)" in block
    )
    assert "**Not compared**" in block
    assert "`peak_decel` is only in the candidate" in block
    assert "`reaction` is only in the baseline" in block


def test_a_comparison_with_every_metric_paired_lists_none_as_unpaired():
    md = bn.evidence_markdown(_collect(0.3), _collect(0.2))
    assert "is only in the" not in md
    assert "**Claims**" in md


def test_a_paired_claim_line_shows_each_side_its_own_outcome():
    md = bn.evidence_markdown(_collect(0.3), _collect(0.2))
    assert (
        "- `stop_distance` `< 0.7`: candidate holds (worst 0.6 at speed=3, repeat=1)"
        " · baseline fails (worst 0.9 at speed=3, repeat=1)" in md
    )


def test_a_comparison_without_claims_has_no_claims_block(monkeypatch):
    base, cand = _collect(0.3), _collect(0.2)
    for res in (base, cand):
        monkeypatch.setattr(res.bench_cfg.result_vars[0], "claim", None)
    assert "**Claims**" not in bn.evidence_markdown(base, cand)
    assert bn.compare_results(base, cand)["claims"] == []


def test_compare_warns_about_each_unpaired_metric_and_exits_as_before(unpaired, tmp_path, capsys):
    a, b = unpaired
    out = tmp_path / "cmp.json"
    # A failed claim does not change the exit status, on a paired metric or not.
    assert main(["compare", str(a), str(b), "--json", str(out)]) == 0
    err = capsys.readouterr().err
    assert "warning: `peak_decel` is only in the candidate" in err
    assert "warning: `reaction` is only in the baseline" in err
    claims = json.loads(out.read_text(encoding="utf-8"))["claims"]
    peak = next(c for c in claims if c["variable"] == "peak_decel")
    assert peak["candidate"]["holds"] is False
    assert peak["baseline"] is None


# --- the verdict reads each cell, not only the grid mean ---------------------------


class Grasp(bn.ParametrizedSweep):
    obj = bn.StringSweep(["mug", "box", "can", "cup", "pen"])
    speed = bn.FloatSweep(default=1.0, bounds=(0.5, 2.0), samples=4)
    shift = bn.FloatSweep(default=0.0)
    seed = bn.IntSweep(default=0, bounds=(0, 10))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    _rng = None

    def benchmark(self):
        if Grasp._rng is None:
            Grasp._rng = np.random.default_rng(self.seed)
        base = 10.0 + self.speed
        if self.obj == "mug" and self.speed == 2.0:
            base *= 1.0 + self.shift
        self.cost = base * (1.0 + 0.02 * Grasp._rng.standard_normal())


def _collect_grasp(shift, seed, repeats=20):
    Grasp._rng = None
    bench = bn.Bench(f"grasp_cells_{seed}", Grasp())
    res = bench.collect(
        input_vars=["obj", "speed"],
        result_vars=["cost"],
        const_vars=[("shift", shift), ("seed", seed)],
        run_cfg=bn.BenchRunCfg(repeats=repeats),
    )
    bench.close()
    return res


def test_one_cell_regression_changes_the_verdict():
    # One cell of 20 is 15% slower: the grid mean moves by under 1%.
    base, cand = _collect_grasp(0.0, 1), _collect_grasp(0.15, 2)
    comparison = bn.compare_results(base, cand)
    assert comparison["summary"]["regressed"] == 1
    metric = comparison["metrics"][0]
    assert (metric["verdict"], metric["regressed"]) == ("regressed", True)
    assert (metric["cells_total"], metric["cells_regressed"]) == (20, 1)
    assert [c["inputs"] for c in metric["cells"] if c["verdict"] == "regressed"] == [
        {"obj": "mug", "speed": 2.0}
    ]
    markdown = bn.evidence_markdown(base, cand, comparison=comparison)
    first = markdown.splitlines()[0]
    assert (
        "metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 20 regressed; margin ±10%"
        in first
    )
    worst = next(line for line in markdown.splitlines() if line.startswith("worst cell"))
    assert worst.startswith("worst cell: obj=mug, speed=2 +15.")
    assert "99.75% CI [" in worst
    assert "n=20/20 → regressed" in worst
    json.dumps(comparison)  # the cells stay JSON


def test_no_cell_change_keeps_the_counts():
    comparison = bn.compare_results(_collect_grasp(0.0, 1), _collect_grasp(0.0, 2))
    assert comparison["summary"] == {
        "improved": 0,
        "regressed": 0,
        "changed, size not clear": 0,
        "unchanged": 1,
    }
    assert comparison["metrics"][0]["cells_regressed"] == 0


def test_one_repeat_leaves_every_cell_not_judged():
    base, cand = _collect_grasp(0.0, 1, 1), _collect_grasp(0.15, 2, 1)
    comparison = bn.compare_results(base, cand)
    metric = comparison["metrics"][0]
    assert (metric["verdict"], metric["cells_not_judged"]) == ("unchanged", 20)
    markdown = bn.evidence_markdown(base, cand, comparison=comparison)
    assert "cells: 0 of 20 regressed, 20 not judged" in markdown.splitlines()[0]
    assert "cells: 20 not judged (too few samples for a CI)" in markdown


class Table(bn.ParametrizedSweep):
    """Each cell's samples come from ``VALUES[(side, obj)]``, one per repeat, in order."""

    obj = bn.StringSweep(["a", "b", "c", "d"])
    side = bn.IntSweep(default=0, bounds=(0, 1))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    VALUES: ClassVar[dict] = {}
    _next: ClassVar[dict] = {}

    def benchmark(self):
        key = (self.side, self.obj)
        i = Table._next.get(key, 0)
        Table._next[key] = i + 1
        self.cost = Table.VALUES.get(key, [10.0, 10.1, 9.9])[i]


def _table_evidence(values: dict, tag: str) -> list[str]:
    Table.VALUES, Table._next = values, {}
    sides = []
    for side in (0, 1):
        bench = bn.Bench(f"table_{tag}_{side}", Table())
        sides.append(
            bench.collect(
                input_vars=["obj"],
                result_vars=["cost"],
                const_vars=[("side", side)],
                run_cfg=bn.BenchRunCfg(repeats=3),
            )
        )
        bench.close()
    return bn.evidence_markdown(*sides).splitlines()


def test_the_worst_cell_line_names_a_regressed_cell_with_a_zero_baseline():
    lines = _table_evidence({(0, "a"): [0.0, 0.0, 0.0], (1, "a"): [5.0, 5.1, 4.9]}, "zero")
    assert "metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 4 regressed" in lines[0]
    worst = next(line for line in lines if line.startswith("worst cell"))
    assert worst.startswith("worst cell: obj=a ")
    assert "→ regressed (1 of 4 cells regressed)" in worst


def test_the_worst_cell_line_prefers_a_regressed_cell_to_a_bigger_noisy_move():
    # a: +80% but too noisy to judge; b: +15% and clear of the noise.
    values = {(1, "a"): [10.0, 30.0, 14.0], (1, "b"): [11.5, 11.6, 11.4]}
    lines = _table_evidence(values, "noisy")
    assert "metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 4 regressed" in lines[0]
    worst = next(line for line in lines if line.startswith("worst cell"))
    assert worst.startswith("worst cell: obj=b +15.0%")
    assert "→ regressed (1 of 4 cells regressed)" in worst


def test_a_cell_whose_size_is_unclear_is_counted_and_named():
    # obj=b is +8%: its interval clears 0 and reaches past the ±10% margin.
    Table.VALUES, Table._next = {(1, "b"): [10.8, 10.81, 10.79]}, {}
    sides = []
    for side in (0, 1):
        bench = bn.Bench(f"table_unclear_{side}", Table())
        sides.append(
            bench.collect(
                input_vars=["obj"],
                result_vars=["cost"],
                const_vars=[("side", side)],
                run_cfg=bn.BenchRunCfg(repeats=3),
            )
        )
        bench.close()
    comparison = bn.compare_results(*sides)
    assert comparison["summary"] == {
        "improved": 0,
        "regressed": 0,
        "changed, size not clear": 1,
        "unchanged": 0,
    }
    (metric,) = comparison["metrics"]
    assert (metric["verdict"], metric["regressed"]) == ("changed, size not clear", False)
    assert metric["cells_size_unclear"] == 1
    lines = bn.evidence_markdown(*sides, comparison=comparison).splitlines()
    assert lines[0].startswith(
        "**bencher A/B:** metrics: 0 improved, 0 regressed, 0 unchanged,"
        " 1 changed (size not clear); cells: 0 of 4 regressed, 1 size not clear; margin ±10%"
    )
    worst = next(line for line in lines if line.startswith("worst cell"))
    assert worst.startswith("worst cell: obj=b +8.0%")
    assert "repeat noise only" in worst
    assert "→ changed, size not clear (0 of 4 cells regressed)" in worst


def test_a_cell_that_improved_by_an_unclear_size_does_not_hide_an_improvement():
    # obj=a improves by 20%, past the margin; obj=b improves by 8%, an unclear size on
    # the good side. Neither is a regression, so the metric reads improved.
    Table.VALUES, Table._next = {(1, "a"): [8.0, 8.1, 7.9], (1, "b"): [9.2, 9.21, 9.19]}, {}
    sides = []
    for side in (0, 1):
        bench = bn.Bench(f"table_good_unclear_{side}", Table())
        sides.append(
            bench.collect(
                input_vars=["obj"],
                result_vars=["cost"],
                const_vars=[("side", side)],
                run_cfg=bn.BenchRunCfg(repeats=3),
            )
        )
        bench.close()
    comparison = bn.compare_results(*sides)
    (metric,) = comparison["metrics"]
    assert metric["verdict"] == "improved"
    assert metric["cells_size_unclear"] == 0
    assert comparison["summary"]["changed, size not clear"] == 0


class Pair(bn.ParametrizedSweep):
    """Two metrics on a 4-cell grid; ``cost`` samples come from ``VALUES[(side, obj)]``."""

    obj = bn.StringSweep(["a", "b", "c", "d"])
    mode = bn.StringSweep(["fast"])
    side = bn.IntSweep(default=0, bounds=(0, 1))
    cost = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)
    wait = bn.ResultFloat(units="s", direction=bn.OptDir.minimize)

    VALUES: ClassVar[dict] = {}
    _next: ClassVar[dict] = {}

    def benchmark(self):
        key = (self.side, self.obj)
        i = Pair._next.get(key, 0)
        Pair._next[key] = i + 1
        steady = [10.0, 10.1, 9.9]
        self.cost = Pair.VALUES.get(key, steady)[i]
        self.wait = steady[i]


def _pair_sides(values: dict, tag: str, inputs=(["obj"], ["obj"]), metrics=("cost", "wait")):
    Pair.VALUES, Pair._next = values, {}
    sides = []
    for side in (0, 1):
        Pair._next = {}
        bench = bn.Bench(f"pair_{tag}_{side}", Pair())
        sides.append(
            bench.collect(
                input_vars=inputs[side],
                result_vars=list(metrics),
                const_vars=[("side", side)],
                run_cfg=bn.BenchRunCfg(repeats=3),
            )
        )
        bench.close()
    return sides


_B_UP = {(1, "b"): [11.5, 11.6, 11.4]}


def test_the_first_line_counts_cells_per_metric_when_two_metrics_share_a_grid():
    # One of 4 cells regressed in cost; wait is steady. 4 cells, 2 metrics.
    lines = bn.evidence_markdown(*_pair_sides(_B_UP, "two")).splitlines()
    assert "1 regressed, 1 unchanged; cell results: 1 of 8 regressed" in lines[0]


def test_the_first_line_says_cells_for_one_metric():
    lines = bn.evidence_markdown(*_pair_sides(_B_UP, "one", metrics=("cost",))).splitlines()
    assert "metrics: 0 improved, 1 regressed, 0 unchanged; cells: 1 of 4 regressed" in lines[0]


def test_a_cell_only_the_candidate_holds_is_listed_as_not_judged():
    obj = Pair.param.obj
    inputs = ([obj.with_sample_values(["a", "b", "c"])], [obj])
    base, cand = _pair_sides(_B_UP, "cand_only", inputs=inputs, metrics=("cost",))
    metric = bn.compare_results(base, cand)["metrics"][0]
    assert [c["inputs"]["obj"] for c in metric["cells"]] == ["a", "b", "c", "d"]
    only = metric["cells"][3]
    assert (only["n_baseline"], only["verdict"]) == (0, "not judged")
    assert (metric["cells_total"], metric["cells_not_judged"]) == (4, 1)
    # m counts the 4 cells with a candidate sample, and each cell's interval uses it.
    assert [c["ci_level"] for c in metric["cells"]] == pytest.approx([1 - 0.05 / 4] * 4)
    assert [c["inputs"] for c in metric["cells"] if c["verdict"] == "regressed"] == [{"obj": "b"}]


def test_a_size_one_input_on_one_side_keeps_the_regressed_cell():
    inputs = (["obj", "mode"], ["obj"])
    base, cand = _pair_sides(_B_UP, "size1", inputs=inputs, metrics=("cost",))
    metric = bn.compare_results(base, cand)["metrics"][0]
    assert metric["verdict"] == "regressed"
    assert metric["cells_regressed"] == 1
    assert [c["inputs"] for c in metric["cells"] if c["verdict"] == "regressed"] == [{"obj": "b"}]
