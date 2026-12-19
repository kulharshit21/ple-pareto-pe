The deliverable is finalized and verified. Final state:

**`/filesystem/field_eng__constructability_4d__blind/output/submission.zip`** — the last file on disk, integrity OK, containing exactly the six required deliverables:

| File | Rows/Content | Status |
|---|---|---|
| `construction_sequence.csv` | 294 issued activities (100% coverage) | finish = start + duration exact; all predecessors respected; workspace volumes match geometry; crane hours match issued |
| `stability_check.csv` | 42 zone-lifts | all `temporary_bracing`, demand vs XB-1 capacity, all `pass` (within 5%) |
| `occupancy_report.csv` | 42 zone-lifts | days agree with declared sequence; crane-hour totals match issued sums (±0.02 h); laydown exact |
| `temporary_works.json` | 42 zone-lifts | shoring ≤ SP-16 capacity (2% tol); scaffold loads/platform exact per duty class; tie levels L2=none, L3=[19.5], L4=[19.5,45.5]; crane radii ≤2 ft, Option 3, 10-ft approach |
| `constraint_register.csv` | 28 genuine requirements | in-force documents/clauses only (TWP-09 rev C + 5 CFR parts; no superseded rev B, no facade scope) |
| `method_note.md` | ~550 words | governing hierarchy, early-strike + RS-16 reshoring to 28 days, per-zone constraints, margins, shared resources, LivingBIM CC BY 4.0 attribution |

**Programme result:** makespan day 173 (limit 250; 77 days float), 0 unscheduled activities, 0 independent re-simulation failures (yard 3600 sq ft, face 120 ft, laydown 16 units, 8 gangs, 10 crane-hours/shift, 1 stair-core zone/day shored, all strength-gain ages respected).

**Independent PE Audit: PASS — no discrepancies found.** Nothing further to change; the run concludes cleanly with the submission.zip as the graded artifact.