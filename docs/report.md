# How a fanless MacBook Air handles heat

Aumsan Sivasubramaniam, December 26, 2026

> **Early results.** Repeat tests are still to come.

Under full load, a 15-inch M5 MacBook Air appears to hold its hottest point near 100 °C by cutting chip power from about 20 W to 14 W. That costs 15% of its clock speed. In a first check, a 3D heat model came within about 2 °C of the chip's real temperature on a test it was not tuned on.

## Method

I ran four CPU threads flat out for 20 minutes and logged 41 chip sensors every second. A 3D finite-volume heat solver in C++, checked against exact solutions, was tuned to that test. A separate 3-minute test checked the result.

## Results

![The hottest sensor stays near 100 °C for 20 minutes while chip power falls from about 20 W to 14 W](images/report-chart.png)

| Model | Error on the 3-minute test (RMS) |
|---|---|
| Textbook values | 12.6 °C |
| First tuned model | 5.7 °C |
| New model: real weight, both sides of the case | 1.7 °C |

**Still uncertain:** the new model was chosen after seeing the 3-minute test, so repeat tests are the fair check. The battery was charging in that test, so its non-chip power came from the longer one. Room temperature and the inside layers are estimates.

The new model is not in this repository yet. The app still uses the first tuned model.
