All six audit discrepancies are resolved and the final deliverable is on disk. Summary of fixes:

1. **Pulling calculations** — all 9 pulls (C01–C07) now have computed `max_tension_lb`, `max_sidewall_lb_per_ft`, `jam_ratio`, `fill_pct` per the TD-15AL-133 §4.7–4.8 method (feed-in 100 lb, wc·f·W·L straight sections, exponential bend tension, triangular/cradled SWBP).

2. **design_current_a** — corrected to RevD protective device pickups: C01=640, C02=560, C03=400, C04=60, C05=200, C06=40, C07=120 A.

3. **Minimum sets via ampacity** — C01=2×350kcmil, C02=2×350kcmil, C03=1×500kcmil, C04=1×1/0, C05=1×350kcmil (tray), C06=1×1/0 ACSR (OH), C07=1×4/0. Short-circuit (0.5s kA) verified OK for each.

4. **Report formula text** — corrected from `(base+fringe)×(1+burden)` to `base×(1+burden)+fringe` per RFP 3.2, matching the workbook's live formula.

5. **Takeoff** — 34 priced lines now cover every alternative (was only ~5 partial items).

6. **Markups documented** — Register rows F-ESC (Table 4-2 interpolation 1.064332/1.042441=1.0193876) and F-BOND (Sierra Surety graduated schedule + 3% 15-month surcharge = 1.2276% effective).

`/filesystem/final_batch4__electrical_task12_conveyance_study__blind/output/submission.zip` — valid, contains `conveyance_study.xlsx` (all 11 sheets, live formulas, exactly one recommended row per item) and `conveyance_study_report.md`.