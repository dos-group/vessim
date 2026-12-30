# Controllers

Controllers run after dispatch at each simulation step.
They can observe the state of all microgrids and modify their components.
See the [Controllers](../concepts/controllers.md) concept page for usage examples.

::: vessim.Controller

::: vessim.Api

### REST API commands

Install `vessim[live]` to use `Api`.
Its running server exposes interactive endpoint documentation at `http://localhost:8700/docs` with the default port.

The broker listens on `127.0.0.1` by default.
Use `broker_host="0.0.0.0"` only on a trusted network. Every client that can reach the public API can read data and issue commands.
The simulation uses a private token for internal routes.
History retains the latest `history_limit` observations per microgrid (default 10,000). Use a recorder for a complete trajectory.

Send a PUT request with the `value` query parameter to one of these paths under `/microgrids/{name}/`.

| Path | Accepted value |
| --- | --- |
| `actors/{actor}/signal` | Signed W for Actor, nonnegative W for Consumer and Producer |
| `dispatchables/{battery}/min_soc` | Fraction from 0 to 1 |
| `dispatchables/{battery}/c_rate` | Nonnegative C-rate for SimpleBattery, or `null` to remove the limit |
| `dispatchables/{grid}/connected` | `true` or `false` |
| `dispatchables/{grid}/{limit}` | Nonnegative W or `null` for `max_import`, `max_export`, `ramp_up` and `ramp_down` |
| `policy/charge_power` | Signed W for DefaultDispatchPolicy |

Unknown targets return HTTP 404. Unsupported properties, nonfinite numbers and invalid values return HTTP 422.
Valid commands are acknowledged when queued.
Changes appear in observations after the command is applied and the affected component is sampled again.
Assigning an actor's `signal` through the API replaces its input with a static signal.

For recording and custom metric APIs, see [Recording and metrics](recorder.md).
