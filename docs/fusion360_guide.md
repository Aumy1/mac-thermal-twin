# The thermal stack in Fusion 360 (optional cross-check)

Goal: predict the settled chip and case temperatures in Fusion, then check them against your Mac.
Fusion's Thermal study is steady state, so use a `steady` run. Get your inputs first:

    python3 -m telemetry twin --run N

It prints the heat load, convection value and ambient used below, plus what to expect.

The case footprint is Apple's published 15-inch size, and the die area is from published M5 measurements. **Every other dimension is an assumption**
to give you a workable model. Apple does not publish the internals. For a 13-inch Air use
`case_w` 304.1, `case_d` 215, `die_x` 143 and `die_y` 159. Chip sizes for M1 to M5 are in
[how it works](how-it-works.md#the-nine-airs). The M1 has an aluminium plate instead of graphite, so this guide does not fit it.

## 1. Parameters

Design workspace: Modify > Change Parameters. Add these as user parameters, in mm.

| Name | Value | Part |
|---|---|---|
| `case_w` | 340.4 | Case width |
| `case_d` | 237.6 | Case depth |
| `case_t` | 1.0 | Case thickness |
| `sp_w` | 130.2 | Spreader width |
| `sp_d` | 79.8 | Spreader depth |
| `sp_t` | 0.5 | Spreader thickness (see step 3) |
| `die_s` | 12.6 | Die side |
| `die_t` | 0.7 | Die thickness |
| `die_x` | 162.0 | Die centre from the left edge |
| `die_y` | 179.0 | Die centre from the front edge |

## 2. Bodies

Make three components, stacked with faces touching:

1. **Case**: sketch a `case_w` x `case_d` rectangle with its front-left corner at the origin. Extrude `case_t`.
2. **Spreader**: on top of the case, a centre rectangle `sp_w` x `sp_d` at (`die_x`, `die_y`). Extrude `sp_t`.
3. **Die**: on top of the spreader, a centre rectangle `die_s` x `die_s` at the same point. Extrude `die_t`.

Do **not** model the thermal paste or glue as bodies. Layers 0.05 mm thick on a 340 mm part need
millions of elements. They go in as contact conductance instead (step 5), which is equivalent.

## 3. Materials

Simulation workspace > New Study > Thermal. Under Study Materials, make custom materials with
these thermal conductivities:

| Body | Conductivity, W/(m K) | Note |
|---|---|---|
| Case | 167 | Aluminium 6061-T6 |
| Spreader | 300 | Stands in for graphite, see below |
| Die | 110 | Silicon at about 80 C |

**Why 300 for graphite?** The real sheet is assumed to be 0.1 mm at 1500 W/(m K) in plane. Sideways
heat flow depends on conductivity x thickness: 1500 x 0.1 = 300 x 0.5. A 0.5 mm body meshes far
better and spreads heat the same way. Its poor through-thickness conductivity is not modelled.

## 4. Loads

| Load | Where | Value |
|---|---|---|
| Internal heat | Die body | "heat on the die" from `twin` |
| Internal heat | Case body | "heat spread over the case" from `twin` |
| Convection | Bottom face of the case only | "convection" and "ambient" from `twin` |

- Check that Fusion reads the heat as total watts, not watts per volume.
- The convection value already includes radiation and the keyboard side, because it was fitted to
  the whole Mac. Do not add a radiation load, or you count it twice.
- If a run was too short to fit convection, `twin` says so and uses 12 W/(m2 K).

## 5. Contacts

Run Automatic Contacts, then edit each pair. Keep them Bonded and set Thermal Conductance. A blank
field means a perfect joint.

| Contact | Conductance, W/(m2 K) | Meaning |
|---|---|---|
| Die to spreader | 100000 | 0.05 mm paste at 5 W/(m K) |
| Spreader to case | 6000 | About 0.05 mm of adhesive |

## 6. Mesh and solve

Use about 4 mm for the case, 2 mm for the spreader and 1 mm for the die. Solve, then halve all three
and solve again. If the die moves by less than 0.5 C, the mesh is fine.

## 7. Check it

Read the average die temperature and the hottest point on the case, then:

    python3 -m telemetry twin --run N --fusion-die 55.0 --fusion-case 52.0

1. **Fusion against the layer model.** Same inputs, so the temperature rises should agree within
   about 5%. If not, look for a wrong unit, contact or load.
2. **Fusion against your Mac.** Expect your Mac's chip to be hotter. The real package has extra
   resistance that this stack leaves out. The size of that gap is your result.
   Do not adjust numbers until it vanishes without saying so in your write-up.
3. **Case hot spot.** Apple documents no case sensor. A slow, near-room sensor from `probe` is only
   a hint. A cheap infrared thermometer on matte tape is a better check.

## 8. Material comparison

Clone the study and change only these values:

| Variant | Change |
|---|---|
| Graphene pad | Die contact 250000 (0.1 mm at 25 W/(m K)) |
| Liquid metal | Die contact 1333000 (0.03 mm at 40 W/(m K)) |
| Copper spreader, 0.1 mm | Spreader conductivity 78 (390 x 0.1 / 0.5) |
| Copper spreader, 0.5 mm | Spreader conductivity 390 |
| Double-thickness graphite | Spreader conductivity 600 |
| Air gap under the spreader | Spreader to case contact 21 (1.25 mm of still air) |

**What to expect.** The TIM swaps change the chip by well under 1 C at about 10 W. Paste this thin
over 159 mm2 is only about 0.06 C/W, so there is little left to win. The spreader matters far more.
Worn or badly seated paste can be much worse than this, so replacing it can still help a real Mac.

This is a modelling exercise. Do not put liquid metal in your MacBook: it conducts electricity and
attacks aluminium.
