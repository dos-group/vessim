from datetime import datetime
import socket

import pytest

import vessim as vs
from vessim._controls import controls, parse_control


@pytest.mark.parametrize(
    "obj, prop, raw, expected",
    [
        (vs.Actor("a", 0), "signal", "-20", -20.0),
        (vs.Producer("p", 0), "signal", "10.5", 10.5),
        (vs.GridConnection(), "ramp_up", "null", None),
        (vs.GridConnection(), "connected", "false", False),
        (vs.SimpleBattery("b", 1), "min_soc", "1", 1.0),
        (vs.SimpleBattery("b", 1), "c_rate", "null", None),
        (vs.DefaultDispatchPolicy(), "charge_power", "-100", -100.0),
    ],
)
def test_control_values(obj, prop, raw, expected):
    value = parse_control(controls(obj), prop, raw)
    assert type(value) is type(expected)
    assert value == expected


def test_broker_validates_before_queueing():
    pytest.importorskip("fastapi")
    requests = pytest.importorskip("requests")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = vs.Environment.live()
    grid = vs.GridConnection()
    battery = vs.SimpleBattery("bat", 500)
    policy = vs.DefaultDispatchPolicy()
    load = vs.Consumer("load", 100)
    env.add_microgrid([load], [grid, battery], policy=policy, name="site")
    api = vs.Api(broker_port=port, history_limit=2)
    assert api.broker_host == "127.0.0.1"
    try:
        api.start(env)
        url = api.broker_url
        schema = requests.get(f"{url}/openapi.json", timeout=5).json()
        assert all(not path.startswith("/internal") for path in schema["paths"])
        assert requests.get(f"{url}/internal/commands", timeout=5).status_code == 403
        assert requests.post(f"{url}/internal/data/site", json={}, timeout=5).status_code == 403

        def put(path, value):
            return requests.put(f"{url}/microgrids/{path}", params={"value": value}, timeout=5)

        for path in (
            "missing/policy/charge_power",
            "site/actors/absent/signal",
            "site/dispatchables/absent/connected",
        ):
            assert put(path, 1).status_code == 404
        for path, value in [
            ("actors/load/signal", "-1"),
            ("actors/load/signal", "NaN"),
            ("dispatchables/grid/max_import", "-2"),
            ("dispatchables/grid/connected", "yes"),
            ("dispatchables/bat/capacity", "1"),
            ("dispatchables/bat/min_soc", "1.01"),
            ("dispatchables/bat/c_rate", "inf"),
            ("policy/charge_power", "bad"),
            ("policy/name", "other"),
        ]:
            assert put("site/" + path, value).status_code == 422

        for path, value in [
            ("dispatchables/grid/connected", "false"),
            ("dispatchables/grid/max_import", "400"),
            ("dispatchables/bat/min_soc", "0.2"),
            ("policy/charge_power", "-10"),
        ]:
            assert put("site/" + path, value).json() == {"status": "command queued"}
        assert grid.connected is True
        for i in range(3):
            api.step(datetime.now(), {"site": {"p_delta": i}})
        assert grid.connected is False
        assert grid.max_import == 400
        assert battery.min_soc == 0.2
        assert battery.capacity == 500
        assert policy.charge_power == -10
        assert load.signal.at() == 100
        history = requests.get(f"{url}/microgrids/site/history?limit=0", timeout=5).json()
        assert [row["p_delta"] for row in history["data"]] == [1, 2]
    finally:
        api.finalize()
        env.close()
