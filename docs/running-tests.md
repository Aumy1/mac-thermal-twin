# Running heat tests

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

## Command line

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
