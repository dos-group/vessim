from unittest.mock import Mock

import pytest

import vessim as vs
import vessim.signal as signals


class Sensor(vs.LiveSignal):
    def _fetch_current_value(self):
        return self.read()


@pytest.mark.parametrize("max_age", [0, -1, float("inf"), float("nan")])
def test_invalid_age_limit(max_age):
    with pytest.raises(ValueError, match="max_age"):
        Sensor(max_age=max_age)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), None])
def test_invalid_initial_reading_aborts_startup(value):
    signal = Sensor()
    signal.read = Mock(return_value=value)
    env = vs.Environment.live()
    env.add_microgrid([vs.Consumer("server", signal)], [vs.GridConnection()])
    with pytest.raises(ValueError, match="finite"):
        env.run(0.01)
    assert signal.age is None
    assert signal._thread is None
    assert signal._stop.is_set()


def test_first_sample_can_be_zero():
    signal = Sensor(update_interval=60)
    signal.read = Mock(return_value=0)
    with pytest.raises(RuntimeError, match="no reading"):
        signal.at()
    try:
        signal.start()
        signal.start()
        assert signal.at() == 0
        signal.read.assert_called_once()
    finally:
        signal.finalize()


@pytest.mark.parametrize("max_age", [None, 5])
def test_poll_failure_expiry_and_recovery(monkeypatch, max_age):
    clock = Mock()
    monkeypatch.setattr(signals, "time", clock)
    log = Mock()
    monkeypatch.setattr(signals, "logger", log)
    monkeypatch.setattr(signals, "Thread", Mock())
    signal = Sensor(max_age=max_age)
    signal.read = Mock(side_effect=[42, ConnectionError(), float("nan"), 55])
    clock.monotonic.return_value = 10
    signal.start()

    def wait(interval):
        assert interval == signal.update_interval
        if signal.read.call_count == 1:
            clock.monotonic.return_value = 15
        elif signal.read.call_count == 2:
            assert signal.at() == 42
            clock.monotonic.return_value = 16
        elif signal.read.call_count == 3:
            assert signal.age == 6
            if max_age is None:
                assert signal.at() == 42
            else:
                with pytest.raises(RuntimeError, match="max_age"):
                    signal.at()
        else:
            return True
        return False

    monkeypatch.setattr(signal._stop, "wait", wait)
    signal._poll()
    assert signal.at() == 55
    assert signal.age == 0
    log.warning.assert_called_once()
    log.info.assert_called_once()
