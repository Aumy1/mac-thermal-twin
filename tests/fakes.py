"""Stand-ins for the Mac-only programs, so the whole pipeline can be tested anywhere.
A one-node RC model links them: a flag file means "the load is on"."""
import json
import math
import plistlib
import signal
import sys
import time
from pathlib import Path

AMBIENT, R, TAU, IDLE_W, LOAD_W = 20.0, 5.0, 0.8, 0.5, 10.0


def plist(soc_w=1.0, pressure="Nominal", window_s=1.0, **proc):
    processor = {"cpu_power": soc_w * 1000, "gpu_power": 0.0, "ane_power": 0.0,
                 "combined_power": soc_w * 1000,
                 "clusters": [
                     {"name": "E-Cluster", "freq_hz": 1.0e9, "cpus": [{"cpu": 0, "idle_ratio": 0.5}]},
                     {"name": "P-Cluster", "freq_hz": 3.2e9, "cpus": [{"cpu": 4, "idle_ratio": 0.0}]}]}
    processor.update(proc)
    return plistlib.dumps({"elapsed_ns": int(window_s * 1e9), "processor": processor,
                           "gpu": {"freq_hz": 444.0, "idle_ratio": 0.9}, "thermal_pressure": pressure})


def main():
    role, flag, dt = sys.argv[1], Path(sys.argv[2]), float(sys.argv[3])
    if role == "stress":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        flag.touch()
        try:
            time.sleep(dt)
        finally:
            flag.unlink()
            print('{"gflops": 1.0}', flush=True)
        return
    temp = AMBIENT + R * IDLE_W
    limit = float(sys.argv[4]) if len(sys.argv) > 4 else math.inf  # stop after this long
    start = last = time.monotonic()
    while time.monotonic() - start < limit:
        watts = LOAD_W if flag.exists() else IDLE_W
        if role == "power":
            sys.stdout.buffer.write(plist(watts, window_s=dt) + b"\0")
        else:
            now = time.monotonic()  # real elapsed time: a busy computer sleeps longer than asked
            temp += (AMBIENT + R * watts - temp) * (1 - math.exp(-(now - last) / TAU))
            last = now
            print(json.dumps({"hid": {"gas gauge battery": 25.0},
                              "smc": {"Tp01": temp, "Tp02": temp + 2, "Tg01": temp - 2},
                              "system_w": watts + 3}))
        sys.stdout.flush()
        time.sleep(dt)


if __name__ == "__main__":
    main()
