<img src="docs/icon.png" width="110" alt="Thermal Checkup icon: a glowing chip on a purple background">

# Thermal Checkup

A 3D thermal digital twin for every M-series MacBook Air, M1 to M5, checked against a real 15-inch M5.

It heats the Mac in a controlled way, records how the chip responds, and solves the 3D heat equation to show where the heat goes. It is a native Mac app, it is free, and nothing leaves your Mac.

![The simulated laptop taken apart, with the heat spreading from the chip through the graphite into the aluminium case](docs/images/exploded.jpg)

## What it does

- **Live temperatures** from the sensors inside the chip
- **Heat tests** that load the CPU or GPU, then record power, temperature and clock speed as the Mac heats and cools
- **A 3D model** you can turn, take apart and cut open, following your Mac live or replaying your own test
- **All nine Airs**, each with its own case, chip size, board and battery layout. Look at any of them from any Mac
- **A report** on how much the chip slowed down and its thermal resistance
- **Battery health**, charge cycles and how much you use per day
- **Before and after** comparison, for example after adding thermal pads

| | |
|---|---|
| ![The whole laptop model, showing the test on its screen](docs/images/whole.jpg) | ![The underside, with the hot spot under the chip](docs/images/underside.jpg) |
| ![A cut through the chip, paste, graphite and case](docs/images/cutaway.jpg) | ![The battery pack, with one cell opened up to show its layers](docs/images/battery.jpg) |
| ![A test report](docs/images/report.jpg) | ![The 13-inch M1 model: wedge body, no notch, speaker grilles beside the keyboard](docs/images/m1.jpg) |

Battery layouts of the 13-inch M1, 13-inch M2 to M5 and 15-inch M2 to M5:

![Three battery and board layouts side by side](docs/images/layouts.jpg)

## What I found

Measured on a 15-inch M5 MacBook Air: 5 minutes at rest, 20 minutes with four CPU threads flat out, then 30 minutes of cooling.

![The hottest sensor stays near 100 °C for 20 minutes while chip power falls from about 20 W to 14 W](docs/images/throttling.png)

- **The Mac appears to hold its hottest point near 100 °C.** After the first minute the hottest sensor averaged 100.2 °C, while chip power fell from 19.8 W to 14.1 W to keep it there.
- **That cost 15% of the clock speed**, from 4064 to 3463 MHz. Slowing began after about a minute.
- **Thermal resistance, chip to room, is about 3.5 °C per watt** in the fitted model.

How well does the 3D model predict the average chip temperature under load?

| Model | Test | Typical error (RMS) |
|---|---|---|
| Textbook values | 20-minute test | 6.3 °C |
| Tuned to the 20-minute test | the same test | 1.1 °C |
| Textbook values | separate 3-minute test | 12.6 °C |
| Tuned to the 20-minute test | separate 3-minute test | 5.7 °C |

These are over the heating part of each test. The last row is the fair one, because the model had not seen that test. It still reads about 5 °C too cool there. The battery was charging during the short test, so its non-chip power (9 W at rest, 12 W under load) was taken from the long one. The room temperature was estimated, not measured. Other programs were running in the last 3.5 minutes of cooling, which is the bump at the end of the charts.

Read the [one-page report](docs/report.md), with early results from an improved model.

## Install

You need a MacBook Air with Apple silicon, macOS 12 or newer, and Apple's Command Line Tools (`xcode-select --install`).

```
git clone https://github.com/Aumy1/mac-thermal-twin.git
cd mac-thermal-twin
bash "Install Mac App.command"
```

This builds the app on your Mac, puts it in the Applications folder in your home folder, and opens it. Press **Cmd-N** to start a test. macOS asks for your password, because only administrators may read chip power.

It is made for MacBook Airs with M-series chips, 13 and 15-inch. **It has only been run on a 15-inch M5.** M1 to M4 support follows published sensor names and Apple's case sizes, and has not been tried on those Macs. Until you run a 20-minute test to tune the model, expect it to be several degrees off, as in the table above. [Where each Air's numbers come from](docs/how-it-works.md#the-nine-airs). `python3 -m telemetry doctor` checks that your sensors are found, and `python3 -m telemetry probe` shows how they respond.

**The case gets hot during a test.** Use a hard table and keep your hands off it. The load stops by itself if the chip stays at 105 °C, the battery reaches 42 °C, or the sensors drop out. See [running heat tests](docs/running-tests.md).

## How it works

```
chip sensors + powermetrics  ->  recorder (Python)  ->  SQLite and CSV
                                                          |
   Mac app (AppKit)  <-  3D view (three.js)  <-  3D heat solver (C++)  <-  RC model fit
```

- **Solver:** finite volumes on a graded voxel grid, with implicit time steps, because some layers are only 0.05 mm thick. The graphite conducts 150 times better along the sheet than through it.
- **Real time:** the solver reduces thousands of cells to 12 thermal modes, which the 3D view can step exactly at any speed.
- **Fitting:** a two-stage resistance and capacitance model is fitted to each test, using the recorded power, so throttling is fine. It says when a test was too short to trust.
- **No dependencies** beyond Apple's tools and Python's standard library. three.js is included.

More in [how it works](docs/how-it-works.md).

## Checked against known answers

`make test` runs 91 tests. They compare the solver with Newton's law of cooling, the exact series for a thick slab, hand calculations and a separate 2D solver, and check that heat in equals heat out. Each requirement is matched to its tests in the [traceability matrix](docs/requirements.md).

## Limits

- Apple does not document these sensors or publish the inside dimensions. The outer size is Apple's; the layers are estimates.
- The chips on the board are drawn to look typical. Board, speaker and battery positions are read by eye from teardown photos. They are not simulated.
- Air cooling is a single number that covers convection and radiation.

## Licence

[MIT](LICENSE). three.js is also MIT ([its licence](ui/vendor/three-LICENSE.txt)). Not affiliated with Apple.
