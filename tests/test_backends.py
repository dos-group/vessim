"""Behavioral contracts shared by native and mosaik execution."""

import importlib.util
from datetime import timedelta
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from pandas.testing import assert_frame_equal
import pytest

import vessim as vs

HAS_MOSAIK = importlib.util.find_spec("mosaik") is not None
BACKENDS = [
    "native",
    pytest.param(
        "mosaik",
        marks=pytest.mark.skipif(not HAS_MOSAIK, reason="optional mosaik extra not installed"),
    ),
]


@pytest.fixture(params=BACKENDS)
def backend(request):
    return request.param


class Record(vs.Controller):
    def __init__(self, event=None, failure=None):
        self.events = event if event is not None else []
        self.failure = failure

    def start(self, env):
        self.events.append("start")

    def step(self, now, states):
        self.events.append("step")
        if self.failure:
            raise self.failure

    def finalize(self):
        self.events.append("finalize")


@pytest.mark.skipif(not HAS_MOSAIK, reason="optional mosaik extra not installed")
@pytest.mark.parametrize(
    "case", ["static", "traces", "csv", "many_grids", "mixed_rates", "feedback"]
)
def test_backends_record_same_trajectory(case, tmp_path):
    from benchmarks.run import build

    fixture = Path(__file__).parents[1] / "benchmarks/input.csv"
    traces = {c: vs.Trace.from_csv(fixture, column=c) for c in ("solar", "load", "carbon")}
    steps = 200 if case == "many_grids" else 1000
    frames = []
    for backend in ("native", "mosaik"):
        env, recorder = build(backend, case, traces, tmp_path / backend)
        result = env.run(steps * 60)
        assert result.steps == steps
        frame = recorder.to_df()
        assert len(frame) == steps * (10 if case == "many_grids" else 1)
        frames.append(frame)
    assert_frame_equal(frames[0], frames[1], check_exact=False, rtol=1e-12, atol=1e-9)


@pytest.mark.parametrize("horizon", [0, 0.5, 1, 2, 2.5])
def test_boundaries_with_explicit_grid(backend, horizon):
    env = vs.Environment("2026-01-01", backend=backend)
    env.add_microgrid(
        [vs.Actor("a.with.dots", 1)],
        name="grid.with.dots",
        dispatchables=[vs.GridConnection()],
    )
    log = env.add_controller(vs.Recorder(metrics=False))
    result = env.run(horizon)
    assert result.steps == len(range(0, int(np.ceil(horizon))))
    assert all(
        state["grid.with.dots"]["dispatch_states"]
        == {"grid": {"current_power": 1, "connected": True}}
        for state in log.log.values()
    )


@pytest.mark.parametrize("failure", [RuntimeError("test failure"), KeyboardInterrupt()])
def test_step_failure_cleanup(backend, failure):
    closed = []

    class Signal(vs.Signal):
        def __init__(self, value):
            self.value = value

        def at(self, elapsed):
            return self.value

        def finalize(self):
            closed.append("signal")

    env = vs.Environment("2026-01-01", backend=backend)
    env.add_microgrid(
        [vs.Actor("a", Signal(1))],
        grid_signals={"x": Signal(2)},
        dispatchables=[vs.GridConnection()],
    )
    record = env.add_controller(Record(failure=failure))
    with pytest.raises(type(failure)):
        env.run(3)
    assert record.events == ["start", "step", "finalize"]
    assert closed == ["signal", "signal"]
    assert env.status == ("interrupted" if isinstance(failure, KeyboardInterrupt) else "failed")
    env.close()
    assert len(closed) == 2


def test_partial_initialization_and_cleanup_errors(backend):
    events = []

    class Broken(Record):
        def start(self, env):
            super().start(env)
            raise ValueError("start failed")

        def finalize(self):
            super().finalize()
            raise RuntimeError("cleanup failed")

    env = vs.Environment("2026-01-01", backend=backend)
    env.add_microgrid([vs.Actor("a", 1)], dispatchables=[vs.GridConnection()])
    env.add_controller(Broken(events))
    unstarted = env.add_controller(Record())
    with pytest.raises(ValueError, match="start failed"):
        env.run(1)
    assert events == ["start", "finalize"]
    assert unstarted.events == []
    assert env._closed


def test_sampling_feedback_and_integration_order(backend):
    samples = []

    class Actor(vs.Actor):
        def sample(self, elapsed):
            samples.append(elapsed)
            return super().sample(elapsed)

    actor = Actor("a", signal=100, step_size=120)
    battery = vs.SimpleBattery("battery", 100, initial_soc=0.5)

    class Feedback(vs.Controller):
        def step(self, now, states):
            actor.signal = 200

    env = vs.Environment("2026-01-01", step_size=60, backend=backend)
    env.add_microgrid([actor], [battery, vs.GridConnection()], name="grid")
    env.add_controller(Feedback())
    log = env.add_controller(vs.Recorder(metrics=False))
    env.run(180)
    rows = [row["grid"] for row in log.log.values()]
    assert samples == [0, 120]  # One read per actor update.
    assert [row["p_delta"] for row in rows] == [100, 100, 200]
    assert rows[0]["dispatch_states"]["battery"]["soc"] == 0.5
    assert battery.charge_level == pytest.approx(50 + (2 * 100 + 200) / 60)


def test_live_wall_clock_pacing(backend):
    timestamps = []

    class Observe(vs.Controller):
        def step(self, now, states):
            timestamps.append(time.monotonic())

    env = vs.Environment.live(backend=backend)
    env.add_microgrid([vs.Actor("a", 1)], dispatchables=[vs.GridConnection()])
    env.add_controller(Observe())
    t0 = time.monotonic()
    env.run(1.05)
    assert len(timestamps) == 2
    assert timestamps[1] - t0 >= 1.0
    assert time.monotonic() - t0 >= 1.0


def test_native_import_does_not_require_mosaik():
    source = """
import sys
class BlockMosaik:
    def find_spec(self, fullname, *args):
        if fullname.startswith('mosaik'):
            raise ImportError('blocked optional dependency')
sys.meta_path.insert(0, BlockMosaik())
import vessim as vs
e = vs.Environment('2026-01-01')
e.add_microgrid([vs.Actor('a',1)], [vs.GridConnection()])
assert e.run(2).steps == 2
assert not any(n.startswith('mosaik') for n in sys.modules)
try:
    vs.Environment('2026-01-01', backend='mosaik').world
except ImportError as exc:
    assert 'vessim[mosaik]' in str(exc)
else:
    raise AssertionError('expected missing-extra error')
"""
    subprocess.run(
        [sys.executable, "-c", source], check=True, capture_output=True, text=True, timeout=30
    )


def test_unbounded_live_interrupt(backend):
    env = vs.Environment.live(backend=backend)
    env.add_microgrid([vs.Actor("a", 1)], dispatchables=[vs.GridConnection()])
    record = env.add_controller(Record(failure=KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        env.run()
    assert record.events == ["start", "step", "finalize"]
    assert env.status == "interrupted"


def test_custom_actor_and_dispatchable_extensions(backend):
    class Device(vs.Dispatchable):
        def __init__(self):
            super().__init__("device")
            self.energy = 0.0

        def feasible_range(self, duration):
            return -50, 50

        def step(self, duration):
            self.energy += self.current_power * duration / 3600

        def state(self):
            return {"nested": {"energy": self.energy}}

        def config(self):
            return {}

    class Actor(vs.Actor):
        def sample(self, elapsed):
            power, state = super().sample(elapsed)
            return power, {**state, "temperature": [20 + elapsed]}

    env = vs.Environment("2026-01-01", step_size=60, backend=backend)
    device = Device()
    env.add_microgrid([Actor("a", 100)], [device, vs.GridConnection()], name="grid")
    log = env.add_controller(vs.Recorder(metrics=False))
    result = env.run(120)
    rows = list(log.log.values())
    assert rows[0]["grid"]["dispatch_states"]["device"]["nested"]["energy"] == 0
    assert device.energy == pytest.approx(2 * 50 / 60)
    assert rows[1]["grid"]["actor_states"]["a"]["temperature"] == [80]
    result.states["grid"]["actor_states"]["a"]["temperature"][0] = 999
    assert rows[1]["grid"]["actor_states"]["a"]["temperature"] == [80]


@pytest.mark.parametrize("horizon", [0, 0.5, 30, 60, 90, 120, 150.5])
@pytest.mark.parametrize("record", [False, True])
def test_final_state_covers_the_exact_horizon(backend, horizon, record):
    env = vs.Environment("2026-01-01", step_size=60, backend=backend)
    battery = vs.SimpleBattery("battery", capacity=2, initial_soc=1)
    env.add_microgrid([vs.Actor("load", -60)], [battery, vs.GridConnection()], name="site")
    rec = env.add_controller(vs.Recorder()) if record else None
    result = env.run(horizon)
    discharged = min(2, horizon / 60)
    assert battery.charge_level == pytest.approx(2 - discharged)
    if horizon:
        assert result.states["site"]["dispatch_states"]["battery"]["charge_level"] == (
            pytest.approx(battery.charge_level)
        )
        if rec:
            metrics = rec.metrics["microgrids"]["site"]
            assert metrics["energy_consumed"] == pytest.approx(horizon / 60)
            assert metrics["grid_import"] + discharged == pytest.approx(horizon / 60)
            assert len(rec.log) == int(np.ceil(horizon / 60))
            assert (max(rec.log) - env.sim_start).total_seconds() < horizon
    else:
        assert result.states == {}


def test_final_partial_interval_uses_remaining_battery_energy(backend):
    env = vs.Environment("2026-01-01", step_size=60, backend=backend)
    battery = vs.SimpleBattery("battery", capacity=1.5, initial_soc=1)
    # A pre-existing setpoint must not consume energy before time zero.
    battery.set_power(-60, 60)
    env.add_microgrid([vs.Actor("load", -60)], [battery, vs.GridConnection()], name="site")
    rec = env.add_controller(vs.Recorder())
    result = env.run(90)
    rows = list(rec.log.values())
    assert rows[0]["site"]["dispatch_states"]["battery"]["charge_level"] == 1.5
    assert rows[1]["site"]["dispatch_states"]["battery"]["charge_level"] == 0.5
    assert rows[1]["site"]["p_grid"] == 0  # 0.5 Wh covers the remaining 30 s.
    assert rec.metrics["microgrids"]["site"]["grid_import"] == 0
    assert result.states["site"]["dispatch_states"]["battery"]["charge_level"] == 0
    assert result.last_time == env.sim_start + timedelta(seconds=60)


def test_clc_dispatch_respects_energy_available_above_min_soc(backend):
    env = vs.Environment("2026-01-01", step_size=3600, backend=backend)
    battery = vs.ClcBattery(
        "battery",
        initial_soc=1,
        min_soc=0.2,
        v_2=10,
        u_1=0,
        u_2=0,
        eta_d=1,
        eta_c=1,
        alpha_d=-10,
    )
    env.add_microgrid([vs.Actor("load", -10)], [battery, vs.GridConnection()], name="site")
    rec = env.add_controller(vs.Recorder(timeseries=False))
    env.run(3600)
    assert battery.charge_level == pytest.approx(2)
    assert rec.metrics["microgrids"]["site"]["grid_import"] == pytest.approx(2)


@pytest.mark.parametrize("model", ["simple", "clc"])
@pytest.mark.parametrize("horizon", [1800, 5400])
def test_reserve_change_affects_only_future_dispatch(backend, model, horizon):
    if model == "simple":
        battery = vs.SimpleBattery("battery", 1000, initial_soc=0.5)
        loss_factor = 1
    else:
        loss_factor = 1.1
        battery = vs.ClcBattery(
            "battery", number_of_cells=100, v_2=10, initial_soc=0.5, eta_d=loss_factor
        )

    class RaiseReserve(vs.Controller):
        def step(self, now, states):
            battery.min_soc = 0.6

    env = vs.Environment("2026-01-01", step_size=3600, backend=backend)
    env.add_microgrid([vs.Consumer("load", 100)], [battery, vs.GridConnection()], name="site")
    env.add_controller(RaiseReserve())
    rec = env.add_controller(vs.Recorder())
    result = env.run(horizon)

    supplied_wh = 100 * min(horizon, 3600) / 3600
    expected_wh = 500 - supplied_wh * loss_factor
    rows = [states["site"] for states in rec.log.values()]
    assert rows[0]["dispatch_states"]["battery"]["charge_level"] == 500
    assert rows[0]["p_grid"] == 0
    if horizon > 3600:
        assert rows[1]["dispatch_states"]["battery"]["charge_level"] == pytest.approx(expected_wh)
        assert rows[1]["p_grid"] == -100
    assert result.states["site"]["dispatch_states"]["battery"]["charge_level"] == pytest.approx(
        expected_wh
    )
    assert rec.metrics["microgrids"]["site"]["grid_import"] == pytest.approx(
        100 * horizon / 3600 - supplied_wh
    )


@pytest.mark.parametrize("power", [-100, 100])
def test_c_rate_change_affects_only_future_dispatch(backend, power):
    battery = vs.SimpleBattery("battery", 1000, initial_soc=0.5, c_rate=0.1)

    class ReduceRate(vs.Controller):
        def step(self, now, states):
            battery.c_rate = 0.02

    env = vs.Environment("2026-01-01", step_size=3600, backend=backend)
    env.add_microgrid([vs.Actor("net", power)], [battery, vs.GridConnection()], name="site")
    env.add_controller(ReduceRate())
    rec = env.add_controller(vs.Recorder())
    env.run(5400)
    assert [states["site"]["p_grid"] for states in rec.log.values()] == [0, power * 0.8]
    assert battery.charge_level == pytest.approx(500 + power * 1.1)


@pytest.mark.parametrize("actor_period", [60, 120])
def test_demand_response_changes_only_future_samples(backend, actor_period):
    datacenter = vs.Consumer("dc", signal=1000, step_size=actor_period)

    class DemandResponse(vs.Controller):
        def step(self, now, states):
            datacenter.signal = 700

    env = vs.Environment("2026-01-01", step_size=60, backend=backend)
    env.add_microgrid([datacenter], [vs.GridConnection()], name="site")
    env.add_controller(DemandResponse())
    recorder = env.add_controller(vs.Recorder())
    env.run(180)
    expected = [-1000, -700 if actor_period == 60 else -1000, -700]
    rows = [states["site"] for states in recorder.log.values()]
    assert [row["actor_states"]["dc"]["power"] for row in rows] == expected
    assert [row["p_delta"] for row in rows] == expected
    assert [row["p_grid"] for row in rows] == expected
    assert recorder.metrics["actors"]["site"]["dc"]["energy_consumed"] == pytest.approx(
        -sum(expected) / 60
    )
    config = recorder.result.config["microgrids"]["site"]["actors"][0]
    assert config["type"] == "Consumer"
    assert config["signal"] == "StaticSignal(1000)"


def test_shared_and_replaced_signal_lifecycle(backend):
    events = []

    class Input(vs.Signal):
        def __init__(self, name, value):
            self.name = name
            self.value = value

        def start(self):
            events.append((self.name, "start"))

        def at(self, elapsed):
            assert (self.name, "start") in events
            return self.value

        def finalize(self):
            events.append((self.name, "close"))

    first = Input("first", 10)
    second = Input("second", 20)
    load = vs.Consumer("load", signal=first)
    solar = vs.Producer("solar", signal=first)
    env = vs.Environment("2026-01-01", backend=backend)
    grid = env.add_microgrid(
        [load, solar], [vs.GridConnection()], grid_signals={"context": first}, name="site"
    )
    assert events == []

    class Replace(vs.Controller):
        def step(self, now, states):
            load.signal = second
            solar.signal = 0
            grid.grid_signals["context"] = 0.25

    env.add_controller(Replace())
    rec = env.add_controller(vs.Recorder())
    env.run(2)
    env.close()
    assert events == [
        ("first", "start"),
        ("second", "start"),
        ("first", "close"),
        ("second", "close"),
    ]
    assert [s["site"]["p_delta"] for s in rec.log.values()] == [0, -20]
    assert [s["site"]["grid_signals"]["context"] for s in rec.log.values()] == [10, 0.25]


def test_signal_start_failure_closes_all_inputs(backend):
    events = []

    class Input(vs.Signal):
        def __init__(self, name, fail=False):
            self.name = name
            self.fail = fail

        def start(self):
            events.append((self.name, "start"))
            if self.fail:
                raise RuntimeError("input startup failed")

        def at(self, elapsed):
            raise AssertionError("Failed setup must not sample inputs")

        def finalize(self):
            events.append((self.name, "close"))

    env = vs.Environment("2026-01-01", backend=backend)
    env.add_microgrid(
        [vs.Consumer("load", signal=Input("load", fail=True))],
        [vs.GridConnection()],
        grid_signals={"price": Input("price")},
    )
    with pytest.raises(RuntimeError, match="input startup failed"):
        env.run(1)
    env.close()
    assert events == [("load", "start"), ("load", "close"), ("price", "close")]


@pytest.mark.parametrize("step_size", [60, 300, 600, 3600])
@pytest.mark.parametrize("charging", [False, True])
def test_exact_battery_energy_budget(backend, step_size, charging):
    env = vs.Environment("2027-01-01", step_size=step_size, backend=backend)
    battery = vs.SimpleBattery("battery", 500_000, initial_soc=0.2 if charging else 1, min_soc=0.2)
    grid = vs.GridConnection(max_import=800_000, max_export=800_000)
    actor = vs.Producer("solar", 1_000_000) if charging else vs.Consumer("load", 1_000_000)
    env.add_microgrid([actor], [grid, battery], name="site")

    env.run(7200)
    assert battery.charge_level == (500_000 if charging else 100_000)
    assert battery.soc() == (1 if charging else 0.2)


def test_real_battery_shortfall_still_fails(backend):
    env = vs.Environment("2027-01-01", step_size=300, backend=backend)
    battery = vs.SimpleBattery("battery", 500_000, initial_soc=1, min_soc=0.2)
    grid = vs.GridConnection(max_import=799_999)
    env.add_microgrid([vs.Consumer("load", 1_000_000)], [grid, battery], name="site")

    with pytest.raises(RuntimeError, match="Unmet demand"):
        env.run(7200)
