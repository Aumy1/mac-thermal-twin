# How it works

## Layout

    native/thermal_sensors.cpp   temperatures and system power (IOKit HID + SMC), no sudo
    native/cpu_stress.cpp        CPU load: threads and duty cycle
    native/gpu_stress.mm         GPU load (Metal)
    telemetry/                   powermetrics parser, schedule, safety, storage, CLI
    telemetry/battery.py         battery health, cycles and use per day (ioreg and pmset, no sudo)
    tests/                       automated tests; fakes.py stands in for the Mac
    docs/requirements.md         requirements-to-tests matrix
    thermal/network.py           RC network and RK4 solver
    thermal/fit.py               fits R and C to a recording, with error bars
    thermal/stack.py             die, TIM, spreader, case: quick 2D check and heat map
    native/heat3d.cpp            3D transient heat equation solver
    thermal/twin3d.py            builds the voxel Mac, tunes it to a run, feeds the 3D view
    ui/twin.html                 the 3D view (three.js is bundled, so it works offline)
    macos/ThermalCheckup.mm      the Mac app: window, sidebar, toolbar, menus
    ui/app.html                  the reports and live pages inside it
    docs/fusion360_guide.md      Fusion 360 cross-check, step by step
    data/                        your recordings (not in git)

## How the 3D twin works

It solves `rho cp dT/dt = div(k grad T) + Q` on a graded voxel grid with four layers: silicon die,
thermal interface, graphite spreader (1500 W/mK in plane, 10 through it; an aluminium plate on the M1) and aluminium case, with
air cooling the bottom. Chip power heats the die. The rest of the Mac's power warms the case.

- Finite volumes, so heat is conserved. The steps are implicit, because layers 0.05 mm thick would
  force an explicit solver to take millions of tiny steps.
- The solver then condenses the thousands of cells into 12 thermal modes. The browser steps those
  exactly, which is why the 3D view can animate and change power instantly. Tests check that the
  two agree to 0.01 C.
- **Assumed values** uses textbook numbers. **Fitted to this Mac** tunes airflow, heat capacity and
  chip package resistance to one recording, so matching that same recording proves little. Tune on
  one run and look at another for a fair test.
- **Live, This Mac** needs no password, so it has only the temperature and whole-machine power. It runs
  the model backwards: each second it finds the chip power that puts the simulated chip on the measured
  temperature, then lets that heat spread. So the chip temperature is measured, the chip power is an
  estimate, and the other layers are simulated. Replaying two recordings of a 15-inch M5 Air, the power
  estimate averaged about 1 W too high under load. It assumes the room temperature of the test it was tuned on.
- The **Battery** view shows the real charge, health, cycles and battery temperature. The pack, its cells and the
  layers inside the opened cell are an illustration, and no heat is solved in them.
- The app picks the model from the Mac's model number. To look at another Air, choose it in the source menu of
  the 3D view, or use `python3 -m telemetry --mac Mac14,2 app`. See [the nine Airs](#the-nine-airs).
- **Touching the case** joins the spreader to the bottom lid, as a thermal pad would. **Air gap**
  separates them by 1.25 mm of still air, as thermal-mod guides describe stock Airs. That model
  leaves out heat leaving through the board and keyboard side, and it is far too hot: a real 15-inch
  M5 Air reached 82 C at 16 W, where the air gap model says about 156 C and the joined one 72 C.
  Do not use the difference between the two as the gain from a thermal pad.
- Air cooling is one constant number that lumps convection and radiation. Dimensions inside the Mac
  are assumptions. The logic board, batteries, keyboard, ports and screen are drawn to look typical,
  not copied from a real part, and are not simulated.

## The nine Airs

| Air | Model number | Case, mm | Chip area, mm2 | Battery, Wh |
|---|---|---|---|---|
| 13-inch M1 (2020) | MacBookAir10,1 | 304.1 x 212.4, wedge | 119 | 49.9 |
| 13-inch M2 (2022) | Mac14,2 | 304.1 x 215.0 | 155, estimate | 52.6 |
| 15-inch M2 (2023) | Mac14,15 | 340.4 x 237.6 | 155, estimate | 66.5 |
| 13-inch M3 (2024) | Mac15,12 | 304.1 x 215.0 | 146, estimate | 52.6 |
| 15-inch M3 (2024) | Mac15,13 | 340.4 x 237.6 | 146, estimate | 66.5 |
| 13-inch M4 (2025) | Mac16,12 | 304.1 x 215.0 | 169 | 53.8 |
| 15-inch M4 (2025) | Mac16,13 | 340.4 x 237.6 | 169 | 66.5 |
| 13-inch M5 (2026) | Mac17,3 | 304.1 x 215.0 | 159 | 53.8 |
| 15-inch M5 (2026) | Mac17,4 | 340.4 x 237.6 | 159 | 66.5 |

- **From Apple:** case size, screen, battery capacity and model number.
- **From die photos:** chip area, mostly as [collected by High Yield](https://high-yield.net/compare.html). Apple does
  not publish it. Sources disagree on the M2 and M3, and the M5 is given as 154 to 159.
- **By eye, from iFixit teardown photos** of the 13-inch M1, 13-inch M2 and 15-inch M2: where the chip, board,
  speakers and battery cells sit. Later Airs reuse the M2 body, so they are drawn with its layout.
- **Assumed:** the thickness of every layer, and the size of the spreader.
- **Only the 15-inch M5 has been compared with a real Mac.** The others are untested predictions.

## What the model numbers mean

- **R, chip to room (C/W)**: how much hotter the chip gets per watt once settled. Lower is better.
  This is the effective R_thetaJA.
- **C (J/C)**: how much heat a part soaks up per degree. "Chip" here means chip plus spreader; the
  silicon alone reacts in milliseconds, too fast for one sample a second.
- The case values are shown only if the heating phase was long enough to measure them.
- Comparisons ignore changes under 5%. That is an assumption. Run the same test twice to see your
  own Mac's spread, and change `REPEATABILITY` in `telemetry/checkup.py` if needed.

## Main columns

| Column | Meaning |
|---|---|
| `soc_w` | CPU + GPU + Neural Engine power. Apple calls these values estimates. |
| `system_w` | Whole-machine power from SMC key `PSTR` |
| `die_c` | Mean of the die sensors. Use this for fitting. |
| `hotspot_c` | Hottest die sensor |
| `e_mhz`, `p_mhz`, `gpu_mhz` | Clocks: efficiency cores, performance cores, GPU |
| `thermal_pressure` | Nominal, Moderate, Heavy, Trapping or Sleeping |

Every raw sensor is also kept in the `sensor_readings` table and the `_sensors.csv` file.

## Limits of the data

- `powermetrics` has no die temperature on Apple Silicon. Temperatures come from undocumented
  sensors, grouped by the names that open-source monitors use. Check them with `probe`.
- Power is averaged over each 1 s window; temperature is an instant reading. The sample at a
  phase change mixes both phases.
- Under full load a fanless Mac cuts its own power, so the heat input is not a clean step.
  Fit against the recorded power, not a constant.
