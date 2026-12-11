"""bencher must give rerun application IDs that rerun keeps as they are (#1144).

rerun 0.37 and later treat an application ID as an entry name. An ID with a
character outside the entry-name set (``/``, ``(``, ``.`` ...) is renamed with a
hash suffix, and rerun prints a migration warning on every render:
``"bencher/MyBench" -> "bencher-MyBench17b8"``.
"""

import hashlib
import re
from pathlib import Path

import pytest
import rerun as rr
from rerun.chunk import RrdReader

import bencher as bn
import bencher.utils_rrd
from bencher.results.composable_container.composable_container_rerun import (
    ComposableContainerRerun,
    RerunRecording,
)
from bencher.utils import RERUN_APPLICATION_ID_MAX_LEN, rerun_application_id

NAMES = ["MyBench", "bencher/MyBench", "my bench (v2)"]
ENTRY_NAME = re.compile(r"[A-Za-z0-9_\-:\[\] ]+")


def _application_id(path: str | Path) -> str:
    return RrdReader(str(path)).recordings()[0].application_id


def _assert_no_migration(capfd) -> None:
    err = capfd.readouterr().err
    assert "migrat" not in err.lower(), err


class TestRerunApplicationId:
    @pytest.mark.parametrize("name", ["bencher_MyBench", "a-b:c[d] e_f", "x" * 180])
    def test_an_entry_name_is_kept(self, name):
        assert rerun_application_id(name) == name

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("bencher/MyBench", "bencher-MyBench"),
            ("bencher_my bench (v2)", "bencher_my bench -v2-"),
            ("a.b", "a-b"),
            ("café", "caf-"),
        ],
    )
    def test_other_characters_become_a_dash(self, name, expected):
        digest = hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        assert rerun_application_id(name) == f"{expected}-{digest}"

    def test_a_long_name_is_cut_to_the_length_rerun_keeps(self):
        name = "x" * 300
        digest = hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        app_id = rerun_application_id(name)
        assert app_id == "x" * (RERUN_APPLICATION_ID_MAX_LEN - 9) + "-" + digest
        assert len(app_id) == RERUN_APPLICATION_ID_MAX_LEN

    @pytest.mark.parametrize(
        "names",
        [
            ("a/b", "a.b", "a(b", "a-b"),
            ("x" * 300, "x" * 301, "x" * 180),
            ("bench/" + "y" * 200, "bench." + "y" * 200),
        ],
    )
    def test_names_that_change_to_the_same_text_keep_different_ids(self, names):
        ids = [rerun_application_id(name) for name in names]
        assert len(set(ids)) == len(names), ids
        for app_id in ids:
            assert ENTRY_NAME.fullmatch(app_id), app_id
            assert len(app_id) <= RERUN_APPLICATION_ID_MAX_LEN

    def test_a_changed_name_gives_the_same_id_in_every_process(self):
        # Written out by hand: a suffix seeded per process would not give this value.
        assert rerun_application_id("bencher/MyBench") == "bencher-MyBench-c302d787"

    def test_a_name_with_an_unpaired_surrogate_gets_an_id(self):
        app_id = rerun_application_id("bench\udc80")
        assert app_id.startswith("bench--")
        assert ENTRY_NAME.fullmatch(app_id), app_id

    def test_names_with_different_unpaired_surrogates_keep_different_ids(self):
        assert rerun_application_id("bench\udc80") != rerun_application_id("bench\udc81")

    def test_an_empty_name_falls_back_to_bencher(self):
        assert rerun_application_id("") == "bencher"

    @pytest.mark.parametrize("name", ["bencher/MyBench", "bencher_my bench (v2)", "x" * 300])
    def test_rerun_keeps_the_result_without_a_warning(self, tmp_path, capfd, name):
        app_id = rerun_application_id(name)
        assert ENTRY_NAME.fullmatch(app_id), app_id
        capfd.readouterr()
        recording = rr.RecordingStream(app_id, make_default=False)
        recording.log("p", rr.Points2D([[0.0, 0.0]]))
        path = tmp_path / "a.rrd"
        path.write_bytes(recording.memory_recording().drain_as_bytes())
        assert _application_id(path) == app_id
        _assert_no_migration(capfd)


class _Sweep(bn.ParametrizedSweep):
    x = bn.IntSweep(default=0, bounds=(0, 2))
    y = bn.ResultFloat()

    def benchmark(self):
        self.y = float(self.x)
        return super().benchmark()


@pytest.mark.parametrize(
    "name", ["MyBench", "my bench (v2)", "my.bench", "bencher/MyBench", "../MyBench"]
)
def test_rerun_result_application_id(monkeypatch, capfd, name):
    paths = []
    monkeypatch.setattr(
        bencher.utils_rrd, "rrd_file_to_pane", lambda path, **_kw: paths.append(path)
    )
    bench = _Sweep().to_bench(bn.BenchRunCfg(repeats=1, backend="rerun"), name=name)
    res = bench.plot_sweep(input_vars=["x"], result_vars=["y"])
    capfd.readouterr()
    res.to_rerun(result_var="y")
    assert _application_id(paths[-1]) == rerun_application_id(f"bencher_{name}")
    _assert_no_migration(capfd)
    # A "/" or ".." in the name must not nest or leave the .rrd cache folder.
    rrd_dir = Path("cachedir/rrd").resolve()
    assert Path(paths[-1]).resolve().parent.parent == rrd_dir, paths[-1]


def _write(tmp_path: Path, name: str) -> Path:
    recording = rr.RecordingStream(name, make_default=False)
    recording.log("points", rr.Points2D([[0.0, 0.0]]))
    path = tmp_path / f"{name}.rrd"
    path.write_bytes(recording.memory_recording().drain_as_bytes())
    return path


@pytest.mark.parametrize("application_id", [None, *NAMES])
def test_composed_application_id(tmp_path, capfd, application_id):
    kwargs = {} if application_id is None else {"application_id": application_id}
    container = ComposableContainerRerun(output_path=tmp_path / "out.rrd", **kwargs)
    container.append(RerunRecording(_write(tmp_path, "src"), label="src"))
    capfd.readouterr()
    out = container.render()
    expected = (
        "bencher_composed" if application_id is None else rerun_application_id(application_id)
    )
    assert _application_id(out) == expected
    _assert_no_migration(capfd)
