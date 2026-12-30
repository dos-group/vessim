import hashlib
import struct

import pandas as pd
import pytest

import vessim as vs


def test_record_distinguishes_inputs_and_omits_csv_directory(tmp_path):
    path = tmp_path / "load.csv"
    path.write_text("offset,a,b\n0,1,3\n60,2,4\n")
    data = vs.Trace.from_csv(path, scale=10, fill_method="bfill")
    env = vs.Environment("2027-01-01", step_size=60)
    env.add_microgrid(
        [vs.Consumer("server", data.select("a"))],
        [vs.GridConnection()],
        grid_signals={"price": data.select("b")},
        name="site",
    )
    env.add_controller(vs.Recorder(tmp_path, timeseries=False))
    env.run(60)
    record = vs.ExperimentResult.load(tmp_path)
    assert str(tmp_path) not in (tmp_path / "experiment.json").read_text()
    assert record.config["environment"]["controllers"] == ["Recorder"]
    site = record.config["microgrids"]["site"]
    actor = site["actors"][0]
    assert actor["signal"] == "Trace(load.csv)"
    digest = hashlib.sha256(struct.pack("<qqdd", 0, 60_000_000_000, 10, 20)).hexdigest()
    assert actor["trace"] == {
        "column": "a",
        "scale": 10,
        "anchor": None,
        "samples": 2,
        "fill_method": "bfill",
        "on_overflow": "raise",
        "last_offset_ns": 60_000_000_000,
        "sha256": digest,
    }
    price = site["grid_traces"]["price"]
    assert price["column"] == "b"
    assert price["sha256"] != digest
    assert data.config()["columns"]["a"]["sha256"] == digest
    assert data.select("a").config() == actor["trace"]


def test_digest_tracks_effective_offsets_and_values():
    index = pd.date_range("2027-01-01", periods=3, freq="h")
    anchored = vs.Trace(pd.Series([1, 2, 3], index=index), anchor=index[1]).config()
    assert anchored["anchor"] == index[1].isoformat()
    digest = anchored["sha256"]
    assert vs.Trace(pd.Series([3, 2], index=[3600, 0])).config()["sha256"] == digest
    assert vs.Trace(pd.Series([2, 4], index=[0, 3600])).config()["sha256"] != digest
    assert vs.Trace(pd.Series([2, 3], index=[0, 3599])).config()["sha256"] != digest


@pytest.mark.parametrize("backend", ["native", "mosaik"])
def test_initial_and_terminal_battery_state_in_summary(tmp_path, backend):
    if backend == "mosaik":
        pytest.importorskip("mosaik")
    env = vs.Environment("2027-01-01", step_size=60, backend=backend)
    simple = vs.SimpleBattery("simple", 100, initial_soc=0.5)
    clc = vs.ClcBattery("clc", number_of_cells=3, initial_soc=0.7, eta_c=0.91)
    env.add_microgrid([vs.Consumer("load", 120)], [simple, clc, vs.GridConnection()], name="site")
    env.add_controller(vs.Recorder(tmp_path, timeseries=False))
    env.run(90)
    result = vs.ExperimentResult.load(tmp_path)
    first, second, _ = result.config["microgrids"]["site"]["dispatchables"]
    assert first["initial_soc"] == 0.5
    assert second["initial_soc"] == 0.7
    assert second["number_of_cells"] == 3
    assert second["eta_c"] == 0.91
    final = result.execution["final_batteries"]["site"]
    assert final["simple"] == {"soc": 0.47, "charge_wh": 47}
    assert final["clc"]["charge_wh"] == pytest.approx(3 * 19.14 * 0.7)
