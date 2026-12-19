The validation memo is complete and delivered as a Word file at `/app/files/output/CFDME-2025-041_E119_validation_memo.docx`.

## Summary of findings

**Bottom line: the companion simulation does NOT validate.**

| Quantity | Value |
|---|---|
| Certified experimental value D (adopted) | 118 min (Red Butte RBFMT-25-0918, single-point at TC-6) |
| Simulation prediction S | 131 min (single-point crossing, OAS-WUI-01_revC) |
| Model error E = S − D | +13 min (over-prediction) |
| Acceptance criterion \|E\| ≤ 10% of D | 11.8 min — **not met** (13 > 11.8) |
| Combined validation uncertainty u_val | ±9 min — **exceeded** (13 > 9 → actionable model error) |
| Largest prediction that would have cleared | 129.8 min (actual 131 exceeds by 1.2 min) |

**Assembly match:** Yes — the run meshed revC, exported/received 10/08/2025 and meshed 10/09/2025 07:14, *before* revD added the parapet (10/09/2025 16:12). Dimensioned drawing rev A matches the certified geometry exactly (50/205/50 mm leaves/cavity, 305 mm overall, 9-gauge 3.8 mm ties at 600 mm o.c., 25 mm embedment, open-air cavity, siliceous aggregate).

**Governing criterion:** single-point (181 degC rise), reached at 118 min in the test and 131 min in the run. Average criterion reached later (163 min test / 176 min run).

**Section 7 stub:** the numeric S = 131 min stands as the run output, but no validation claim may be drawn from it.

**Bianca's 129 min figure:** rejected as D (Validation Procedure §6 — no reissued Red Butte report, no authorizing calibration certificate). Had it been adopted it would manufacture a pass (E = +2 min), which is exactly why the procedure forbids it.

**Two comparisons:** criterion separation is 45 min in both test and run (model gets relative timing right); but the governing point sits 91.2 degC above the nine-point mean in the run vs 85 degC in the test — the model over-predicts the tie-course thermal-bridge hotspot by ~6 degC, which drives the +13 min error.

**Rework:** belongs in the through-wall tie thermal-bridge conductance; **no rework has been started.**

**Phase 1 impact:** Section 7 cannot close as a validation; report stays in draft until the tie-bridge model is fixed and re-run (S ≤ 129.8 min) or a waiver is obtained.

**Wildfire claim:** this establishes E119 fidelity only — nothing about Ocotillo's wildfire claim. Gap closes only via a physical WUI wildfire exposure test, with any future comparison reported in S/D/E/u_val form.

**Rating impact:** Bianca's 129 min, if ever substantiated by Red Butte reissue, exceeds the 2-hour rung (120 min) and could move the rating to 2-hour — but only Ironwood (Marla Kettering, PE) may act; the CFD stamp reads "CFD thermal analysis only. Fire-resistance rating certified separately by others."

**Checklist:** this memo closes Item 6 (E ± u_val rollup); Items 2, 3, 4, 5, 9, 10 remain open; Item 7 is substantively resolved (geometry confirmed).

A short paragraph addressed to Bianca is included at the end of the memo for you to send today. Every number carries its unit, times are to the nearest minute, and crossing times are reported rather than samples.