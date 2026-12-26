# Requirements and tests

`make test` runs everything here. One of the tests fails if a requirement below has no test.

| ID | Requirement | Where | Test |
|---|---|---|---|
| REQ-01 | Convert powermetrics power, clocks, activity and pressure to W, MHz and 0-1 | `telemetry/powermetrics.py` | `test_req01_*` |
| REQ-02 | Read the plist stream in any chunk size and reject damaged samples | `telemetry/powermetrics.py` | `test_req02_*` |
| REQ-03 | Compute die mean and hotspot from one sensor family per run | `telemetry/sensors.py` | `test_req03_*` |
| REQ-04 | Use the exact SMC message layout and decode its values | `native/smc_protocol.h` | `test_smc_protocol.cpp` |
| REQ-05 | Follow idle, heat, cool on schedule | `telemetry/control.py` | `test_req05_*` |
| REQ-06 | Stop heating on a hot die, warm battery, bad pressure or lost sensors | `telemetry/control.py` | `test_req06_*` |
| REQ-07 | Store the same data in SQLite and CSV | `telemetry/storage.py` | `test_req07_*` |
| REQ-08 | The CPU load always ends: deadline, signal or dead parent | `native/cpu_stress.cpp` | `test_req08_*` |
| REQ-09 | Record a full cycle, and turn the load off on every failure | `telemetry/runner.py` | `test_req09_*` |
| REQ-10 | Say whether heating reached steady state | `telemetry/analysis.py` | `test_req10_*` |
| REQ-11 | ODE solver matches Newton's law of cooling and exact heating, with 4th-order accuracy | `thermal/network.py` | `test_req11_*` |
| REQ-12 | Solver conserves energy and is stable at any time step | `thermal/network.py` | `test_req12_*` |
| REQ-13 | Fit recovers known R and C from noisy, throttled, simulated data | `thermal/fit.py` | `test_req13_*` |
| REQ-14 | Fit gives fair error bars and flags or refuses weak data | `thermal/fit.py` | `test_req14_*` |
| REQ-15 | Layer model conserves energy, meets hand calculations and does not depend on the grid | `thermal/stack.py` | `test_req15_*` |
| REQ-16 | Layer model uses the fitted convection and ranks materials sensibly | `thermal/stack.py` | `test_req16_*` |
| REQ-17 | Reports measure throttling, mark simulated data and are safe to share | `telemetry/checkup.py` | `test_req17_*` |
| REQ-18 | Comparison finds real changes and ignores noise | `telemetry/checkup.py` | `test_req18_*` |
| REQ-19 | App runs one test at a time and refuses other websites | `telemetry/app.py` | `test_req19_*` |
| REQ-20 | 3D solver: heat out equals heat in, both settled and during heating and cooling | `native/heat3d.cpp` | `test_req20_*` |
| REQ-21 | 3D solver matches exact answers: lumped cooling, thick-slab series, 1D layers; 2nd order in time | `native/heat3d.cpp` | `test_req21_*` |
| REQ-22 | 3D solver handles anisotropic graphite, does not depend on the grid, and agrees with the 2D solver | `thermal/twin3d.py` | `test_req22_*` |
| REQ-23 | TIM materials rank as the hand calculation says | `thermal/twin3d.py` | `test_req23_*` |
| REQ-24 | The fast browser model matches the full 3D solver | `thermal/twin3d.py` | `test_req24_*` |
| REQ-25 | A tuned twin follows its recording, and short runs are not used for tuning | `thermal/twin3d.py` | `test_req25_*` |
| REQ-26 | The 3D view is served locally and exports as one offline file | `telemetry/app.py` | `test_req26_*` |
| REQ-27 | Both Air sizes and the air gap under the spreader are modelled | `thermal/stack.py` | `test_req27_*` |
| REQ-28 | Mac app: power comes through the macOS admin dialog, and failures show the real reason | `telemetry/desktop.py` | `test_req28_*` |
| REQ-29 | Mac app: live readings on demand, and nothing outlives the app | `telemetry/app.py` | `test_req29_*` |
| REQ-30 | 3D view follows the Mac live, without a password: chip power is found from the measured temperature | `ui/twin.html` | `test_req30_*` |
| REQ-31 | Battery health, cycles and use per day, saved for longer than macOS keeps them | `telemetry/battery.py` | `test_req31_*` |
| REQ-32 | Every M-series Air, M1 to M5, has its own model, and can be viewed from any Mac | `thermal/stack.py` | `test_req32_*` |

Not covered by automated tests, because they need the real Mac: live sensor values, the GPU load
and the native window (`macos/ThermalCheckup.mm`). `doctor`, `probe` and a `smoke` run check those by hand.
