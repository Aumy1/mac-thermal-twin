# Thermal Checkup

Heats a fanless Apple Silicon MacBook Air in a controlled way, records how it responds, and works
out how well it gets rid of heat. It uses only Apple's command line tools and the Python standard
library. Nothing leaves your Mac.

1. **Logger**: power, temperature, clocks and thermal pressure to SQLite and CSV
2. **Thermal model**: a two-stage RC network fitted to the recording
3. **3D twin**: a transient 3D heat solver in C++, and an animated 3D view you can take apart.
   Fusion 360 is optional.

## Layout

    native/thermal_sensors.cpp   temperatures and system power (IOKit HID + SMC), no sudo
    native/cpu_stress.cpp        CPU load: threads and duty cycle
    native/gpu_stress.mm         GPU load (Metal)
    telemetry/                   powermetrics parser, schedule, safety, storage, CLI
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
    docs/fusion360_guide.md      Phase 3, step by step
    data/                        your recordings (not in git)

## Mac app

Double-click `Install Mac App.command`. It builds **Thermal Checkup**, puts it in the Applications
folder inside your home folder and opens it. **Now** shows live temperatures. Press Cmd-N for a test;
macOS asks for your password then, because Apple only lets administrators read chip power.

The app uses standard AppKit parts, so it takes on Liquid Glass by itself: sidebar, toolbar, sheet,
menus, and an inspector for the 3D controls. The one custom piece of glass is the playback bar over
the 3D scene. On macOS older than 26 the same parts use the older look.
It uses this folder's `data` for recordings and its log. It is signed for your Mac only. Selling it
needs an Apple Developer account, and its own copy of Python.

## Without the app

Double-click `Start Thermal Checkup.command`. It builds the tools, reads your sensors, saves the
result to `data/check.txt` and opens the app. The steps below do the same by hand.

## Set up

    xcode-select --install       # skip if you already have it
    cd mac-thermal-twin
    make
    make test                    # about 3 min
    python3 -m telemetry doctor
    python3 -m telemetry probe   # which sensors respond to load?

## Use the app

    python3 -m telemetry app     # opens in your browser; keep Terminal open
    python3 -m telemetry demo    # the same app with two simulated tests

## Or use the command line

    python3 -m telemetry run --profile smoke       # 80 s check
    python3 -m telemetry run --profile steady      # 2 h, best data
    python3 -m telemetry report --run 1            # fit, and a saved HTML report
    python3 -m telemetry compare 1 2               # before and after
    python3 -m telemetry twin3d --run 1            # save the 3D view as one HTML file
    python3 -m telemetry twin --run 1              # Fusion 360 inputs

Do not put `sudo` in front. The tool asks for your password itself, only for `powermetrics`.

| Profile | Idle | Heat | Cool |
|---|---|---|---|
| smoke | 20 s | 30 s | 30 s |
| quick | 1 min | 3 min | 4 min |
| baseline | 5 min | 20 min | 30 min |
| steady | 5 min | 60 min | 60 min |

Load options: `--load cpu|gpu|both`, `--threads 4`, `--duty 0.5`.
Later: `python3 -m telemetry summary --run 3` and `python3 -m telemetry export --run 3`.

## Safe, repeatable tests

- Hard, flat, clear table. Not a bed, a lap, a sleeve or in the sun.
- Normal room, 10 to 35 C (Apple's operating range), with no fan, heater or open window nearby.
  You do not need to measure it: baseline and steady tests estimate it. If whole-machine power is
  not readable on your Mac, the estimate comes out too high, because heat from the display and
  memory looks like a warmer room. If you do know it, add `--ambient 21`.
- On AC with the battery already full. Charging adds heat.
- Lid open at the same angle, same brightness, other apps closed, Low Power Mode off.
- Let the Mac rest for 30 min first, so the case starts near room temperature.
- The case can get uncomfortably hot. Do not rest your hands on it. Ctrl-C stops the load.

The load turns off, and cooling is still recorded, if any of these happen: hottest die sensor at
105 C for 10 s, battery at 42 C, thermal pressure "Trapping" or "Sleeping", or no die reading
for 5 s. These limits are this project's choices, not Apple specifications. macOS keeps its own
protection throughout. Change them with `--max-die` and `--max-battery`.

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

## How the 3D twin works

It solves `rho cp dT/dt = div(k grad T) + Q` on a graded voxel grid with four layers: silicon die,
thermal interface, graphite spreader (1500 W/mK in plane, 10 through it) and aluminium case, with
air cooling the bottom. Chip power heats the die. The rest of the Mac's power warms the case.

- Finite volumes, so heat is conserved. The steps are implicit, because layers 0.05 mm thick would
  force an explicit solver to take millions of tiny steps.
- The solver then condenses the thousands of cells into 12 thermal modes. The browser steps those
  exactly, which is why the 3D view can animate and change power instantly. Tests check that the
  two agree to 0.01 C.
- **Assumed values** uses textbook numbers. **Fitted to this Mac** tunes airflow, heat capacity and
  chip package resistance to one recording, so matching that same recording proves little. Tune on
  one run and look at another for a fair test.
- The default is a 15-inch Air. For a 13-inch, use `python3 -m telemetry --size 13 app`.
- **Touching the case** joins the spreader to the bottom lid, as a thermal pad would. **Air gap**
  separates them by 1.25 mm of still air, as thermal-mod guides describe stock Airs. That model
  leaves out heat leaving through the board and keyboard side, and it is far too hot: a real 15-inch
  M5 Air reached 82 C at 16 W, where the air gap model says about 153 C and the joined one 71 C.
  Do not use the difference between the two as the gain from a thermal pad.
- Air cooling is one constant number that lumps convection and radiation. Dimensions inside the Mac
  are assumptions. The logic board, batteries, keyboard and screen are drawn, not simulated.

## What the model numbers mean

- **R, chip to room (C/W)**: how much hotter the chip gets per watt once settled. Lower is better.
  This is the effective R_thetaJA.
- **C (J/C)**: how much heat a part soaks up per degree. "Chip" here means chip plus spreader; the
  silicon alone reacts in milliseconds, too fast for one sample a second.
- The case values are shown only if the heating phase was long enough to measure them.
- Comparisons ignore changes under 5%. That is an assumption. Run the same test twice to see your
  own Mac's spread, and change `REPEATABILITY` in `telemetry/checkup.py` if needed.

## Limits of the data

- `powermetrics` has no die temperature on Apple Silicon. Temperatures come from undocumented
  sensors, grouped by the names that open-source monitors use. Check them with `probe`.
- Power is averaged over each 1 s window; temperature is an instant reading. The sample at a
  phase change mixes both phases.
- Under full load a fanless Mac cuts its own power, so the heat input is not a clean step.
  Fit against the recorded power, not a constant.
