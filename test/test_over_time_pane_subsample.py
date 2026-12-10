"""The pane-type over_time layouts honour ``max_slider_points``.

``HoloviewResult`` caps its over_time slider at ``max_slider_points`` with
``subsample_indices``. The three pane layouts in ``BenchResultBase`` (slider for
images/videos, grid for rerun, labelled samples for every other pane type) used to
render one pane per retained time point, so a long history became an unbounded row
and, for the slider, an HTML document with every historical image inlined.

Each layout must keep the newest time point and keep it last: it is the one the
slider opens on, and ``_pane_over_time_samples`` only trusts a legacy index cell at
the final time index.
"""

import base64
from pathlib import Path

import numpy as np
import pandas as pd
import panel as pn
import pytest
import xarray as xr

from bencher.results.bench_result_base import BenchResultBase
from bencher.results.composable_container.composable_container_base import PaneLayout
from bencher.results.holoview_results.holoview_result import HoloviewResult
from bencher.variables.results import ResultImage, ResultRerun, ResultString

N_TIME = 40
CAP = 10
TIMES = pd.date_range("2000-01-01", periods=N_TIME, freq="D")


def _label(path: str) -> pn.pane.Markdown:
    return pn.pane.Markdown(Path(path).read_text(encoding="utf-8"))


class _Stub(BenchResultBase):
    """Only the state the over_time layouts read."""

    def __init__(self, max_slider_points):
        self.bench_cfg = type(
            "Cfg", (), {"over_time": True, "max_slider_points": max_slider_points}
        )()
        self.object_index = []
        self.trust_seen = []

    def render(self, dataset, result_var, legacy_trusted=True, **_kwargs):
        self.trust_seen.append(legacy_trusted)
        return pn.pane.Markdown(str(dataset[result_var.name].item()))


def _string_ds(n):
    values = np.array([f"r{i}" for i in range(n)], dtype=object)
    return xr.Dataset({"v": (("over_time",), values)}, coords={"over_time": TIMES[:n]})


def _file_ds(tmp_path, n, suffix, write):
    paths = []
    for i in range(n):
        path = tmp_path / f"t{i}{suffix}"
        write(path, i)
        paths.append(str(path))
    values = np.array(paths, dtype=object)
    return xr.Dataset({"v": (("over_time",), values)}, coords={"over_time": TIMES[:n]})


def _bold_labels(view) -> list[str]:
    return [
        p.object.strip("*")
        for p in view.select(pn.pane.Markdown)
        if p.object.startswith("**") and p.object.endswith("**")
    ]


# The evenly spaced picks for 40 time points under a cap of 10, written out by hand
# so a regression in ``subsample_indices`` cannot also change what the tests expect.
PICKS_40_OF_10 = [0, 4, 8, 13, 17, 21, 26, 30, 34, 39]


def _expected_indices(n, cap):
    if cap is None or n <= cap:
        return list(range(n))
    assert (n, cap) == (N_TIME, CAP), "only the 40-of-10 case has written-out picks"
    return PICKS_40_OF_10


def _expected_labels(n, cap):
    return [str(TIMES[i]) for i in _expected_indices(n, cap)]


@pytest.mark.parametrize(
    ("n", "cap", "count"), [(N_TIME, CAP, CAP), (5, CAP, 5), (N_TIME, None, N_TIME)]
)
def test_samples_layout_is_capped(n, cap, count):
    stub = _Stub(cap)
    rv = ResultString()
    rv.name = "v"
    row = stub._pane_over_time_samples(_string_ds(n), rv, stub.render)

    assert len(row) == count
    labels = _bold_labels(row)
    assert labels == _expected_labels(n, cap)
    assert labels[-1] == str(TIMES[n - 1])
    # Each pane shows the value of the time point its label names.
    shown = [p.object for p in row.select(pn.pane.Markdown) if p.object.startswith("r")]
    assert shown == [f"r{i}" for i in _expected_indices(n, cap)]
    # Only the newest time point is trusted with a legacy index cell.
    assert stub.trust_seen == [False] * (count - 1) + [True]


def test_samples_cap_counts_only_recorded_time_points():
    # A result var that only the last 3 runs recorded: the cap must not spend its
    # picks on time points that have no value and then skip them.
    stub = _Stub(CAP)
    rv = ResultString()
    rv.name = "v"
    ds = _string_ds(N_TIME)
    ds["v"].values[: N_TIME - 3] = "NAN"

    def render_or_skip(dataset, result_var, **kwargs):
        if dataset[result_var.name].item() == "NAN":
            return None
        return stub.render(dataset, result_var, **kwargs)

    row = stub._pane_over_time_samples(ds, rv, render_or_skip)

    assert _bold_labels(row) == [str(TIMES[i]) for i in range(N_TIME - 3, N_TIME)]


def test_issue_script_shape_gives_cap_children():
    stub = _Stub(CAP)
    rv = ResultString()
    rv.name = "v"
    out = stub._to_panes_da(
        _string_ds(N_TIME), plot_callback=stub.render, target_dimension=0, result_var=rv
    )
    assert isinstance(out, pn.Row)
    assert len(out) == CAP


@pytest.mark.parametrize(("n", "count"), [(N_TIME, CAP), (5, 5)])
def test_grid_layout_is_capped(tmp_path, n, count):
    rv = ResultRerun(container=_label)
    rv.name = "v"
    ds = _file_ds(tmp_path, n, ".txt", lambda p, i: p.write_text(f"rec{i}", encoding="utf-8"))
    row = _Stub(CAP)._pane_over_time_grid(ds, rv)

    assert len(row) == count
    assert _bold_labels(row) == _expected_labels(n, CAP)
    shown = [p.object for p in row.select(pn.pane.Markdown) if p.object.startswith("rec")]
    assert shown == [f"rec{i}" for i in _expected_indices(n, CAP)]
    assert shown[-1] == f"rec{n - 1}"


def test_grid_cap_counts_only_recorded_time_points(tmp_path):
    rv = ResultRerun(container=_label)
    rv.name = "v"
    ds = _file_ds(tmp_path, N_TIME, ".txt", lambda p, i: p.write_text(f"rec{i}", encoding="utf-8"))
    ds["v"].values[: N_TIME - 3] = "NAN"
    row = _Stub(CAP)._pane_over_time_grid(ds, rv)

    shown = [p.object for p in row.select(pn.pane.Markdown) if p.object.startswith("rec")]
    assert shown == [f"rec{i}" for i in range(N_TIME - 3, N_TIME)]


@pytest.mark.parametrize(("n", "count"), [(N_TIME, CAP), (5, 5)])
def test_grid_tabs_layout_is_capped(tmp_path, n, count):
    rv = ResultRerun(container=_label)
    rv.name = "v"
    ds = _file_ds(tmp_path, n, ".txt", lambda p, i: p.write_text(f"rec{i}", encoding="utf-8"))
    tabs = _Stub(CAP)._pane_over_time_grid(ds, rv, PaneLayout.tabs)

    assert isinstance(tabs, pn.Tabs)
    assert list(tabs._names) == _expected_labels(n, CAP)
    shown = [p.object for p in tabs.objects]
    assert shown == [f"rec{i}" for i in _expected_indices(n, CAP)]
    # The tabs open on the newest time point.
    assert tabs.active == count - 1
    assert shown[tabs.active] == f"rec{n - 1}"


@pytest.mark.parametrize(("n", "count"), [(N_TIME, CAP), (5, 5)])
def test_slider_layout_is_capped(tmp_path, n, count):
    rv = ResultImage()
    rv.name = "v"
    ds = _file_ds(tmp_path, n, ".png", lambda p, i: p.write_bytes(f"png{i}".encode()))
    col = _Stub(CAP)._pane_over_time_slider(ds, rv)

    slider = col[1].object
    callback = slider.js_property_callbacks["change:value"][0]
    html_list = callback.args["html_list"]
    labels = callback.args["labels"]

    assert len(html_list) == count
    assert labels == _expected_labels(n, CAP)
    assert slider.end == count - 1
    # The slider opens on the newest time point.
    assert slider.value == count - 1
    assert slider.title == f"over_time: {TIMES[n - 1]!s}"
    newest_b64 = base64.b64encode(f"png{n - 1}".encode()).decode()
    assert newest_b64 in html_list[-1]
    assert col[0].object.text == html_list[-1]


def test_subsample_indices_spaces_picks_evenly():
    assert list(BenchResultBase.subsample_indices(N_TIME, CAP)) == PICKS_40_OF_10


def test_subsample_indices_is_on_the_base_class():
    assert list(BenchResultBase.subsample_indices(N_TIME, CAP)) == list(
        HoloviewResult.subsample_indices(N_TIME, CAP)
    )
    assert BenchResultBase.subsample_indices(N_TIME, CAP)[-1] == N_TIME - 1
