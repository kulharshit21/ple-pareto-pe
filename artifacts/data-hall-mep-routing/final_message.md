All gates pass on the freshly regenerated model. The task is complete.

## Summary

**Deliverables in `output/`:**
- `solution.py` — 743-line self-contained Python script, deterministic, ~1.4s runtime
- `model.ifc` — 539KB IFC4 model (10,411 elements)
- `qa_report.txt` — All hard gates: PASS
- `reconciliation.json` — Diagnostic data with drawing-note extraction

**All gates verified:**
| Gate | Result |
|------|--------|
| Schema (IFC4) | PASS — opens cleanly, correct entity classes |
| Clash (zero hard clashes >2mm) | 0 service-column, 0 tray-busway, 0 CHW-PDU, 0 headroom |
| Connectivity (one network per service) | TRAY: 12/12, BUSWAY: 12/12, CHW: 56/56 connected |
| Code compliance | Headroom ≥2600mm, sprinkler clearance 460mm, tray-busway 300mm Z-gap, CHW clear of PDU exclusion |
| CRAH proximity | All 18 CRAHs within 2500mm of CHW |
| Row coverage | All 6 rows served by all 3 services |
| Runtime | 1.4s (deterministic, no network, PNGs baked as literals) |

**Key fixes applied during development:**
1. **Double-translation bug** — Profiles origin-centered, solid Position always (0,0,0), placement carries sole world location
2. **Tray-column clashes** — Tray is 683mm wide; shifted all tray/busway row Y positions to column-clearing aisle locations (17500, 14500, 11500, 8500, 5500, 2500)
3. **Tray-busway separation** — Raised TRAY_Z to 3413mm, giving 301mm Z-gap between tray bottom and busway top (≥300mm required)
4. **Drawing data corrections** — Rack depth 1200mm, CRAH count 18 (no row D), busway 128×147mm, CHW OD 114.3mm, tray 683×127mm, insulation 25mm