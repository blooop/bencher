"""An over_time bench keeps only the media files of the events it keeps.

``max_time_events`` bounds the history. The cache dir must stay bounded too:
every run writes new media files, so each event the trim drops must take its
files with it.
"""

import os
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

import bencher as bn


class _ImageBench(bn.ParametrizedSweep):
    x = bn.IntSweep(default=0, bounds=(0, 2))
    picture = bn.ResultImage()
    value = bn.ResultFloat("u")

    def benchmark(self):
        path = bn.gen_image_path("picture")
        Image.fromarray(np.zeros((4, 4, 3), dtype="uint8")).save(path)
        self.picture = path
        self.value = float(self.x)


def test_repeated_runs_keep_only_the_kept_events_media(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    start = datetime(2026, 1, 1)
    for run in range(5):
        run_cfg = bn.BenchRunCfg(over_time=True, max_time_events=2, auto_plot=False)
        bench = _ImageBench().to_bench(run_cfg)
        res = bench.plot_sweep(
            "retention",
            input_vars=["x"],
            result_vars=["picture", "value"],
            run_cfg=run_cfg,
            time_src=start + timedelta(hours=run),
        )
        bench.close()

    named = {Path(p).resolve() for p in np.asarray(res.ds["picture"].values).flat}
    on_disk = {
        Path(root, f).resolve()
        for root, _, files in os.walk(tmp_path / "cachedir" / "img")
        for f in files
    }
    # 3 samples x 2 kept events: the 9 files of the 3 dropped events are gone.
    assert len(named) == 6
    assert on_disk == named
