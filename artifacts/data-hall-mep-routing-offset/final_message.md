The deliverable is complete and fully verified. Both layer-1 EXPRESS schema issues are resolved.

## Summary

**Deliverables** (in `/app/files/dc_model__hall_seed005_d100__mep_routing/output/`):
- `solution.py` — self-contained, deterministic, headless (<1 s), reads no PNGs, takes `sys.argv[1]` (default `output/model.ifc`)
- `model.ifc` — IFC4, ~390 KB, 7619 entities / 295 products, reopens cleanly via ifcopenshell
- `reconciliation.json` — drawing-note extraction log

## Fixes applied (layer-1 EXPRESS validation: 14 errors → 0)

1. **`IfcExtrudedAreaSolid.ExtrudedDirection`** — was passing an `IfcVector`; changed to a plain `IfcDirection` (the STEP now emits `IFCDIRECTION`, zero `IFCVECTOR`s).
2. **`IfcOwnerHistory.CreationDate`** — required scalar, was unset; set explicitly.
3. **`IfcProject.RepresentationContexts`** + **`UnitsInContext`** — now attached (`(ctx,)` and the unit assignment).
4. **`IfcSite.RefLatitude`/`RefLongitude`** — min-cardinality `[3:3]` lists, set to `[0,0,0]`.
5. **Person/Organization/PersonAndOrganization** min-cardinality lists (`MiddleNames`, `PrefixTitles`, `SuffixTitles`, `Roles`, `Addresses`) — populated with a shared `IfcActorRole` (Role=`CONSULTANT`) and `IfcPostalAddress` (AddressLines=`[""]`). Note: these entities are *not* `IfcRoot` subtypes in this ifcopenshell/schema, so no `GlobalId`/`OwnerHistory` on them.
6. **`IfcActorRole.Role`** — required enum, set to `CONSULTANT`.

## Verification results
- Schema gate: PASS — 0 unset required/min-cardinality attributes; clean ifcopenshell reopen; `IFCEXTRUDEDAREASOLID` uses `IFCDIRECTION`; `NominalValue` writes as literals (`IFCREAL(1.)`).
- Clash gate: PASS — ZERO hard clashes (>2 mm), 25.4 mm insulation in tolerance, columns full height.
- Connectivity gate: PASS — one connected network per service reaching its west-wall entry; every row within 2500 mm of all three services; CHW within 2500 mm of every CRAH.
- Code compliance: PASS — 2600 mm headroom (service bottoms ≥2680 mm), tray–busway 380 mm vertical separation (≥300), 460 mm below sprinkler deflectors (475 mm clear), no CHW in the 1800 mm zone above PDUs, busway supports at 1400 mm (≤1500 mm limit).

Product mix: 94 racks, 104 sprinklers, 12 columns, 4 PDUs, 4 CRAHs, 3 tray runs, 3 busway runs, 5 CHW pipe runs, 28 flow terminals (24 drops + 4 CRAH taps), 34 busway supports.