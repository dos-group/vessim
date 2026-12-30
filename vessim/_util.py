import math
from numbers import Real
from typing import Any
from collections.abc import Sequence

from numpy import float64

_REAL_SCALARS = (float, int, float64)


def require_finite(value: float, name: str) -> None:
    """Reject invalid physical inputs before they enter simulation arithmetic."""
    if (
        type(value) not in _REAL_SCALARS
        and (isinstance(value, bool) or not isinstance(value, Real))
    ) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}.")


def require_balanced(p_delta: float, powers: Sequence[float]) -> None:
    """Check balance in dispatch order, then by accurately summing the setpoints."""
    remaining = p_delta
    for power in powers:
        remaining -= power
    require_finite(remaining, "Remaining power delta")
    # Subtracting a large grid setpoint first can lose the low bits of a
    # smaller reserved power. Check the total before rejecting that residual.
    if remaining != 0 and math.fsum(powers) != p_delta:
        reason = "Unmet demand" if remaining < 0 else "Unabsorbed surplus"
        raise RuntimeError(f"{reason} of {abs(remaining):g} W: dispatch must balance exactly.")


def flatten_dict(d: dict, parent_key: str = "") -> dict:
    items: list[tuple[str, Any]] = []
    for k, v in d.items():
        # Escape path separators and the escape character to preserve distinct keys.
        key = k.replace("%", "%25").replace(".", "%2E")
        new_key = parent_key + "." + key if parent_key else key
        if isinstance(v, dict):
            items.extend(flatten_dict(v, str(new_key)).items())
        else:
            items.append((new_key, v))
    return dict(items)
