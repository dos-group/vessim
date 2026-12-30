"""Writable live controls shared by the API controller and broker."""

from __future__ import annotations

import math

from vessim.actor import Actor
from vessim.dispatchable import ClcBattery, GridConnection, SimpleBattery
from vessim.dispatch_policy import DefaultDispatchPolicy


def controls(component: object) -> dict[str, str]:
    if isinstance(component, Actor):
        return {"signal": "nonnegative" if component._nonnegative else "number"}
    if isinstance(component, GridConnection):
        return {
            "connected": "boolean",
            "max_import": "limit",
            "max_export": "limit",
            "ramp_up": "limit",
            "ramp_down": "limit",
        }
    if isinstance(component, SimpleBattery):
        return {"min_soc": "fraction", "c_rate": "limit"}
    if isinstance(component, ClcBattery):
        return {"min_soc": "fraction"}
    if isinstance(component, DefaultDispatchPolicy):
        return {"charge_power": "number"}
    return {}


def parse_control(fields: dict[str, str], prop: str, raw: str) -> float | bool | None:
    kind = fields.get(prop)
    if kind is None:
        raise ValueError(f"Property {prop!r} is not writable on this target.")
    if kind == "boolean":
        if raw.lower() not in ("true", "false"):
            raise ValueError(f"{prop} must be true or false.")
        return raw.lower() == "true"
    if kind == "limit" and raw.lower() == "null":
        return None
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{prop} must be a finite number.") from None
    if not math.isfinite(value):
        raise ValueError(f"{prop} must be a finite number.")
    if kind in ("limit", "nonnegative") and value < 0:
        raise ValueError(f"{prop} must be nonnegative.")
    if kind == "fraction" and not 0 <= value <= 1:
        raise ValueError(f"{prop} must be between 0 and 1.")
    return value
