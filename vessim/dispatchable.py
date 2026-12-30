from __future__ import annotations

from abc import ABC, abstractmethod
import math
from typing import Optional

import numpy as np
from loguru import logger

from vessim._util import require_finite


def _positive_duration(duration: float) -> None:
    require_finite(duration, "Duration")
    if duration <= 0:
        raise ValueError("Duration must be positive.")


def _soc_range(value: float, name: str) -> None:
    require_finite(value, name)
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be between 0 and 1.")


class Dispatchable(ABC):
    """Abstract base class for dispatchable energy resources.

    Dispatchables are controllable energy resources whose power setpoint is chosen
    by a dispatch policy (e.g., batteries, generators, loads, grid connections).

    Args:
        name: The name of the dispatchable.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.current_power: float = 0.0

    def set_power(self, power: float, duration: float) -> None:
        """Set the power setpoint for the given duration.

        Args:
            power: Power in W. Positive absorbs power, negative supplies power.
            duration: Upcoming interval length in seconds, used to check limits.

        Raises:
            ValueError: If power is outside the feasible range.
        """
        require_finite(power, f"Power setpoint for '{self.name}'")
        _positive_duration(duration)
        self._set_power_in_range(power, duration, self._validated_range(duration))

    def _set_power_in_range(
        self, power: float, duration: float, bounds: tuple[float, float]
    ) -> None:
        """Commit a finite setpoint using bounds validated for this dispatch."""
        lo, hi = bounds
        if power < lo or power > hi:
            raise ValueError(
                f"Power {power} W is outside feasible range [{lo}, {hi}] W "
                f"for '{self.name}' with duration {duration}s."
            )
        self.current_power = power

    def _validated_range(self, duration: float) -> tuple[float, float]:
        lo, hi = self.feasible_range(duration)
        if math.isnan(lo) or math.isnan(hi) or lo > hi or lo == math.inf or hi == -math.inf:
            raise ValueError(f"Invalid feasible range [{lo}, {hi}] for '{self.name}'.")
        return lo, hi

    @abstractmethod
    def feasible_range(self, duration: float) -> tuple[float, float]:
        """Returns the (min, max) power achievable for the given timestep duration.

        Args:
            duration: Duration of the timestep in seconds.

        Returns:
            (min_power, max_power) tuple. Negative values indicate discharging/generation,
            positive values indicate charging/consumption.
            Bounds may be infinite for an unlimited resource. Zero need not be
            feasible, for example when ramp constraints require continued operation.
        """

    @abstractmethod
    def step(self, duration: float) -> None:
        """Update internal state after a timestep has elapsed.

        Args:
            duration: Duration of the timestep in seconds.
        """

    @abstractmethod
    def config(self) -> dict:
        """Returns the static configuration parameters of the dispatchable.

        These are parameters that are fixed at construction time and do not change
        during the simulation (e.g. capacity, C-rate). Used for experiment metadata.
        """

    @abstractmethod
    def state(self) -> dict:
        """Returns the dynamic state of the dispatchable at the current timestep.

        These are values that change during the simulation (e.g. SoC, charge level).
        Used for time-series logging.
        """


# TODO: Document units consistently across the API (Wh for capacity, W for power).


class GridConnection(Dispatchable):
    """Connection to an external grid with power and per-step ramp limits.

    Negative power imports energy. Positive power exports it. Setpoints are held
    constant over each interval. Ramp limits apply to changes between dispatch
    steps, including the first change from ``initial_power`` at tick zero. They
    are not scaled by the interval duration. Repeated set_power() calls within
    one interval share the same ramp bounds. step() commits the held setpoint
    as the reference for the next dispatch.

    Args:
        name: Resource name. Defaults to "grid".
        max_import: Maximum import power in W, or None for unlimited.
        max_export: Maximum export power in W, or None for unlimited.
        ramp_up: Maximum increase in signed power per step in W (toward export).
            None disables this limit.
        ramp_down: Maximum decrease in signed power per step in W (toward import).
            None disables this limit.
        initial_power: Initial ramp reference in W. Defaults to zero.
        connected: Whether the connection is available. Disconnection forces zero
            at the next dispatch, overriding ramp limits. Can be changed during a run.
    """

    def __init__(
        self,
        name: str = "grid",
        *,
        max_import: Optional[float] = None,
        max_export: Optional[float] = None,
        ramp_up: Optional[float] = None,
        ramp_down: Optional[float] = None,
        initial_power: float = 0.0,
        connected: bool = True,
    ):
        super().__init__(name)
        self.max_import = max_import
        self.max_export = max_export
        self.ramp_up = ramp_up
        self.ramp_down = ramp_down
        self.initial_power = initial_power
        self.connected = connected
        self._validate_limits()
        require_finite(initial_power, "initial_power")
        lo, hi = self._power_limits()
        if not lo <= initial_power <= hi:
            raise ValueError("initial_power must be within the connection's power limits.")
        self.current_power = initial_power
        self._previous_power = initial_power

    def _validate_limits(self) -> None:
        for name in ("max_import", "max_export", "ramp_up", "ramp_down"):
            value = getattr(self, name)
            if value is not None:
                require_finite(value, name)
                if value < 0:
                    raise ValueError(f"{name} must be nonnegative or None.")
        if not isinstance(self.connected, bool):
            raise ValueError("connected must be a boolean.")

    def _power_limits(self) -> tuple[float, float]:
        if not self.connected:
            return 0.0, 0.0
        return (
            -self.max_import if self.max_import is not None else -math.inf,
            self.max_export if self.max_export is not None else math.inf,
        )

    def feasible_range(self, duration: float) -> tuple[float, float]:
        """Intersect connection limits with ramps from the previous interval."""
        _positive_duration(duration)
        self._validate_limits()
        lo, hi = self._power_limits()
        if self.connected:
            if self.ramp_down is not None:
                lo = max(lo, self._previous_power - self.ramp_down)
            if self.ramp_up is not None:
                hi = min(hi, self._previous_power + self.ramp_up)
        if lo > hi:
            raise ValueError(f"Connection limits and ramp limits conflict for '{self.name}'.")
        return lo, hi

    def step(self, duration: float) -> None:
        """Remember the held power for the next dispatch's ramp constraints."""
        _positive_duration(duration)
        require_finite(self.current_power, f"Power setpoint for '{self.name}'")
        self._previous_power = self.current_power

    def config(self) -> dict:
        return {
            "max_import": self.max_import,
            "max_export": self.max_export,
            "ramp_up": self.ramp_up,
            "ramp_down": self.ramp_down,
            "initial_power": self.initial_power,
            "connected": self.connected,
        }

    def state(self) -> dict:
        return {"current_power": self.current_power, "connected": self.connected}


class Storage(Dispatchable):
    """Abstract base class for energy storage devices.

    Storage is a `Dispatchable` that can both absorb and release energy, and
    tracks its state-of-charge (SoC).

    Args:
        name: The name of the storage device.
    """

    @abstractmethod
    def soc(self) -> float:
        """Returns the state-of-charge (SoC) of the storage (0 to 1)."""


class SimpleBattery(Storage):
    """Simple battery model.

    Args:
        name: The name of the battery.
        capacity: Battery's energy capacity in Wh.
        initial_soc: Initial battery state-of-charge (SoC). Has to be between 0 and 1.
            Defaults to 0.
        min_soc: Discharge reserve between 0 and 1. Defaults to 0. A battery
            below reserve can charge normally. Changes apply at the next dispatch.
        c_rate: Optional C-rate, which defines the charge and discharge rate of the battery.
            A value of 1 limits power in W to the capacity in Wh, corresponding
            to a full charge or discharge in one hour. None imposes no power
            limit beyond the available energy and remaining capacity.
    """

    def __init__(
        self,
        name: str,
        capacity: float,
        initial_soc: float = 0,
        min_soc: float = 0,
        c_rate: Optional[float] = None,
    ):
        super().__init__(name)
        require_finite(capacity, "Battery capacity")
        if capacity <= 0:
            raise ValueError("Battery capacity must be positive (Wh).")
        if c_rate is not None:
            require_finite(c_rate, "Battery c_rate")
            if c_rate < 0:
                raise ValueError("Battery c_rate must be nonnegative.")
        self.capacity = capacity
        _soc_range(initial_soc, "initial_soc")
        self._charge_ws = capacity * initial_soc * 3600
        self._soc = initial_soc
        _soc_range(min_soc, "min_soc")
        self.min_soc = self._dispatch_min_soc = min_soc
        self.c_rate = self._dispatch_c_rate = c_rate

    @property
    def charge_level(self) -> float:
        """Stored energy in Wh. Integrate in watt-seconds to avoid rounding each step."""
        return self._charge_ws / 3600

    @charge_level.setter
    def charge_level(self, value: float) -> None:
        self._charge_ws = value * 3600
        self._soc = value / self.capacity

    def _set_power_in_range(
        self, power: float, duration: float, bounds: tuple[float, float]
    ) -> None:
        super()._set_power_in_range(power, duration, bounds)
        # Controllers can change limits between dispatch and integration.
        self._dispatch_min_soc = self.min_soc
        self._dispatch_c_rate = self.c_rate

    def feasible_range(self, duration: float) -> tuple[float, float]:
        """Returns (min_power, max_power) achievable for the given duration.

        Accounts for both c_rate limits and energy capacity limits.

        Args:
            duration: Duration of the timestep in seconds.
        """
        _positive_duration(duration)
        # Discharge limit (negative power)
        if self._soc <= self.min_soc:
            min_power = 0.0
        else:
            # Energy-limited: can only discharge down to min_soc
            energy_available = self._charge_ws - self.min_soc * self.capacity * 3600
            energy_limited = -energy_available / duration if duration > 0 else 0.0
            if self.c_rate is not None:
                min_power = max(energy_limited, -(self.c_rate * self.capacity))
            else:
                min_power = energy_limited

        # Charge limit (positive power)
        if self._soc >= 1.0:
            max_power = 0.0
        else:
            # Energy-limited: can only charge up to capacity
            energy_headroom = self.capacity * 3600 - self._charge_ws
            energy_limited = energy_headroom / duration if duration > 0 else 0.0
            if self.c_rate is not None:
                max_power = min(energy_limited, self.c_rate * self.capacity)
            else:
                max_power = energy_limited

        return (min_power, max_power)

    def step(self, duration: float) -> None:
        """Update battery state based on current_power setpoint and duration."""
        _positive_duration(duration)

        power = self.current_power
        require_finite(power, f"Power setpoint for '{self.name}'")
        if power == 0.0:
            return

        if self._soc <= self._dispatch_min_soc and power < 0:
            return

        if self._dispatch_c_rate is not None:
            max_power = self._dispatch_c_rate * self.capacity
            if power > max_power:
                logger.info(
                    f"Trying to charge '{self.name}' with "
                    f"{power} W but only {max_power} W are supported."
                )
                power = max_power
            if power < -max_power:
                logger.info(
                    f"Trying to discharge '{self.name}' "
                    f"with {power} W but only {max_power} W are supported."
                )
                power = -max_power

        self._charge_ws += power * duration
        reserve_ws = self._dispatch_min_soc * self.capacity * 3600
        if power < 0 and self._charge_ws <= reserve_ws:
            self._charge_ws = reserve_ws
            self._soc = self._dispatch_min_soc
        elif self._charge_ws >= self.capacity * 3600:
            self._charge_ws = self.capacity * 3600
            self._soc = 1.0
        else:
            self._soc = self.charge_level / self.capacity

    def soc(self) -> float:
        """Returns the state-of-charge (SoC) of the battery (0 to 1)."""
        return self._soc

    def config(self) -> dict:
        return {
            "capacity": self.capacity,
            "min_soc": self.min_soc,
            "c_rate": self.c_rate,
        }

    def state(self) -> dict:
        return {
            "soc": self._soc,
            "charge_level": self.charge_level,
            "current_power": self.current_power,
        }


# TODO: Add convenience constructor for ClcBattery (e.g., from_capacity_wh) to avoid
# requiring expert-level parameterization for common use cases.


class ClcBattery(Storage):
    """Implementation of the C-L-C Battery model for lithium-ion batteries.

    This class implements the C-L-C model as described in:
        Kazhamiaka, F., Rosenberg, C. & Keshav, S.
        Tractable lithium-ion storage models for optimizing energy systems.
        Energy Inform 2, 4 (2019).
        [doi:10.1186/s42162-019-0070-6](https://doi.org/10.1186/s42162-019-0070-6)

    The default parameterization models a pack of LGM50 21700 rechargeable lithium-ion cells.
    This model should not be used in combination with large step sizes.

    Args:
        name: The name of the battery.
        number_of_cells: Number of cells in the battery pack. Defaults to 1.
        initial_soc: Initial battery state-of-charge (SoC). Has to be between 0 and 1.
            Defaults to 0.
        min_soc: Discharge reserve between 0 and 1. Defaults to 0. A battery
            below reserve can charge normally. Changes apply at the next dispatch.
        nom_voltage: Single cell nominal voltage in V. Defaults to 3.63V.
        u_1: Linear factor for lower energy limit of cell depending on applied discharge current.
            Defaults to -0.087Wh/A.
        v_1: Offset for lower energy limit of cell depending on the applied discharge current.
            Defaults to 0.0Wh.
        u_2: Linear factor for upper energy limit of cell depending on the applied charge current.
            Defaults to -1.326Wh/A.
        v_2: Offset for upper energy limit of cell depending on the applied charge current. This
            parameter can be viewed as the capacity of a single cell. Defaults to 19.14Wh.
        alpha_d: Maximum discharging C-rate. Defaults to -1.5C.
        alpha_c: Maximum charging C-rate. Defaults to 0.7C.
        eta_d: Average fraction of power that has to be discharged from cell to obtain said power.
            Is equivalent to the discharging inefficiency. Should be >= 1. Defaults to 1.014.
        eta_c: Average fraction of power that is stored in cell when charged at said power. Is
            equivalent to the charging inefficiency. Should be between 0 and 1. Defaults to 0.978.
        discharging_current_cutoff: If the maximum allowed discharging current is higher than this
            value, discharging is stopped. Defaults to -0.05A.
        charging_current_cutoff: If the maximum allowed charging current is lower than this value,
            charging is stopped. Defaults to 0.05A.
    """

    def __init__(
        self,
        name: str,
        number_of_cells: int = 1,
        initial_soc: float = 0,
        min_soc: float = 0,
        nom_voltage: float = 3.63,
        u_1: float = -0.087,
        v_1: float = 0.0,
        u_2: float = -1.326,
        v_2: float = 19.14,
        alpha_d: float = -1.5,
        alpha_c: float = 0.7,
        eta_d: float = 1.014,
        eta_c: float = 0.978,
        discharging_current_cutoff: float = -0.05,
        charging_current_cutoff: float = 0.05,
    ) -> None:
        super().__init__(name)
        if (
            isinstance(number_of_cells, bool)
            or not isinstance(number_of_cells, int)
            or number_of_cells <= 0
        ):
            raise ValueError("number_of_cells must be a positive integer.")
        for key, value in {
            "nom_voltage": nom_voltage,
            "u_1": u_1,
            "v_1": v_1,
            "u_2": u_2,
            "v_2": v_2,
            "alpha_d": alpha_d,
            "alpha_c": alpha_c,
            "eta_d": eta_d,
            "eta_c": eta_c,
            "discharging_current_cutoff": discharging_current_cutoff,
            "charging_current_cutoff": charging_current_cutoff,
        }.items():
            require_finite(value, key)
        if nom_voltage <= 0 or v_2 <= 0:
            raise ValueError("nom_voltage and v_2 (cell capacity) must be positive.")
        self.number_of_cells = number_of_cells
        self.u_1 = u_1
        self.v_1 = v_1
        self.u_2 = u_2
        self.v_2 = v_2
        _soc_range(initial_soc, "initial_soc")
        self._soc = initial_soc
        self.charge_level = self.v_2 * initial_soc  # Charge level of one cell
        _soc_range(min_soc, "min_soc")
        self.min_soc = self._dispatch_min_soc = min_soc
        self.nom_voltage = nom_voltage
        self.alpha_d = alpha_d * self.v_2
        self.alpha_c = alpha_c * self.v_2
        if eta_d < 1:
            raise ValueError("eta_d must be greater than or equal to 1.")
        self.eta_d = eta_d
        if not 0 <= eta_c <= 1:
            raise ValueError("eta_c must be between 0 and 1.")
        self.eta_c = eta_c
        self.discharging_power_cutoff = discharging_current_cutoff * self.nom_voltage
        self.charging_power_cutoff = charging_current_cutoff * self.nom_voltage

    def _set_power_in_range(
        self, power: float, duration: float, bounds: tuple[float, float]
    ) -> None:
        super()._set_power_in_range(power, duration, bounds)
        self._dispatch_min_soc = self.min_soc

    def feasible_range(self, duration: float) -> tuple[float, float]:
        """Returns (min_power, max_power) based on CLC model constraints.

        Args:
            duration: Duration of the timestep in seconds.
        """
        _positive_duration(duration)
        # Discharge limit
        if self._soc <= self.min_soc:
            min_power = 0.0
        else:
            min_power = (
                np.maximum(
                    (self.charge_level - self.v_1)
                    / (self.u_1 / self.nom_voltage - duration * self.eta_d / 3600),
                    self.alpha_d,
                )
                * self.number_of_cells
            )
            # Respect min_soc in dispatch, not just when step() clips the state.
            # Otherwise the grid balance can count energy the battery cannot supply.
            soc_limit = (
                (self.min_soc * self.v_2 - self.charge_level)
                * 3600
                / (self.eta_d * duration)
                * self.number_of_cells
            )
            min_power = max(min_power, soc_limit)
            if min_power > self.discharging_power_cutoff:
                min_power = 0.0

        # Charge limit
        if self._soc >= 1.0:
            max_power = 0.0
        else:
            max_power = (
                np.minimum(
                    (self.charge_level - self.v_2)
                    / (self.u_2 / self.nom_voltage - duration * self.eta_c / 3600),
                    self.alpha_c,
                )
                * self.number_of_cells
            )
            if max_power < self.charging_power_cutoff:
                max_power = 0.0

        return (min_power, max_power)

    def soc(self) -> float:
        """Returns the state-of-charge (SoC) of the battery (0 to 1)."""
        return self._soc

    def step(self, duration: float) -> None:
        """Update battery state based on current_power setpoint and duration."""
        _positive_duration(duration)

        power = self.current_power
        require_finite(power, f"Power setpoint for '{self.name}'")
        if power > 0:
            self._charge(power, duration)
        elif power < 0 and self.soc() > self._dispatch_min_soc:
            self._discharge(power, duration)

    def _charge(self, power: float, duration: float) -> None:
        max_power = (
            np.minimum(
                (self.charge_level - self.v_2)
                / (self.u_2 / self.nom_voltage - duration * self.eta_c / 3600),
                self.alpha_c,
            )
            * self.number_of_cells
        )
        if power > max_power:
            power = max_power if max_power >= self.charging_power_cutoff else 0.0

        self.charge_level += self.eta_c * (power / self.number_of_cells) * (duration / 3600)
        self._soc = self.charge_level / self.v_2

    def _discharge(self, power: float, duration: float) -> None:
        min_power = (
            np.maximum(
                (self.charge_level - self.v_1)
                / (self.u_1 / self.nom_voltage - duration * self.eta_d / 3600),
                self.alpha_d,
            )
            * self.number_of_cells
        )
        if power < min_power:
            power = min_power if min_power <= self.charging_power_cutoff else 0.0

        discharge_energy = self.eta_d * (power / self.number_of_cells) * (duration / 3600)

        if (self.charge_level + discharge_energy) < self._dispatch_min_soc * self.v_2:
            self.charge_level = self.v_2 * self._dispatch_min_soc
            self._soc = self._dispatch_min_soc
            return

        self.charge_level += discharge_energy
        self._soc = self.charge_level / self.v_2

    def config(self) -> dict:
        return {
            "capacity": self.v_2 * self.number_of_cells,
            "min_soc": self.min_soc,
        }

    def state(self) -> dict:
        return {
            "soc": self._soc,
            "charge_level": self.charge_level * self.number_of_cells,
            "current_power": self.current_power,
        }
