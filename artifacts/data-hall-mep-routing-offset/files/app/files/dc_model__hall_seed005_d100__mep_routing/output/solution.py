#!/usr/bin/env python3
"""DC hall MEP coordination model -> IFC4.

Rebuilds hall_seed005_d100 exactly as drawn and routes three overhead
services (cable tray, power busway, chilled-water pipe) clash-free through
the plenum.  Writes one IFC4 file to sys.argv[1] (default output/model.ifc)
plus output/reconciliation.json next to it.

Geometry contract (per task): project units = millimetre; profile/extrusion
values in millimetres; IfcLocalPlacement translations in METRES (x/1000).
"""

import sys
import os
import json
import math

import ifcopenshell
import numpy as np

# ---------------------------------------------------------------------------
# Geometry literals (mm), reconciled from the seven drawing sheets
# ---------------------------------------------------------------------------
HALL_W = 27000.0   # X span (A-101)
HALL_D = 24000.0   # Y span (A-101)
FFL = 0.0          # finished floor level
ACCESS_FLOOR_T = 600.0   # raised access floor (A-101 / A-301)
SOFFIT = 4000.0    # structural soffit / ceiling (A-301)
CLEAR_HEIGHT = 2600.0    # min headroom (A-301)

# Structural grid: 7200 mm, offset 150 mm from the 600 mm floor-tile grid
COL_GRID = 7200.0
COL_OFF = 150.0
COL_SIZE = 500.0
# Column grid lines (mm) - offset 150 from tile grid lines
COL_X = [3750.0, 10950.0, 18150.0, 25350.0]
COL_Y = [3750.0, 10950.0, 18150.0]

# Service elevations (bottom of run, mm) - all above 2600 mm headroom
TRAY_Z = 2680.0
TRAY_H = 140.0          # tray top 2820
CHW_Z = 2900.0          # chilled-water pipe
CHW_H = 160.0           # pipe top 3060 (incl. 25.4 mm insulation in clashes)
BUS_Z = 3200.0          # busway
BUS_H = 200.0           # busway top 3400
SPRINKLER_Z = 3875.0    # sprinkler head / deflector (just below soffit)
DEFLECTOR_CLEAR = 460.0  # clear below deflector

# Service entry (west wall, marked on M-101 / E-101)
ENTRY_X = 0.0
ENTRY_Y = 5600.0

# Rack layout: 4 rows facing in pairs across cold aisles; 94 cabinets total
RACK_W = 600.0   # cabinet width (tile)
RACK_D = 1000.0  # cabinet depth
RACK_H = 2000.0  # rack height
ROW_CENTRE_Y = [4500.0, 6700.0, 9500.0, 11700.0]   # row centre Y
ROW_ROT = [0.0, math.pi, 0.0, math.pi]              # facing rotation (rad)
ROW_COUNT = [24, 24, 23, 23]                         # = 94 cabinets
ROW_X_START = 6300.0
ROW_X_STEP = 600.0

# Service aisles (mains run along X here)
MAIN_Y1 = 5300.0   # serves rows A(4500) & B(6700)
MAIN_Y2 = 10400.0  # serves rows C(9500) & D(11700)

# CRAH units (perimeter, south wall) - 4 units
CRAH_W = 1800.0
CRAH_D = 900.0
CRAH_H = 2000.0
CRAH_Z = 600.0
CRAH_X = [5000.0, 12000.0, 17000.0, 24000.0]
CRAH_Y = 400.0            # front near south wall
CRAH_COUNT = 4

# PDUs (corners, outside CHW routing) - 4 units
PDU_W = 1200.0
PDU_D = 800.0
PDU_H = 2000.0
PDU_POS = [(1000.0, 12000.0), (26000.0, 12000.0),
           (1000.0, 23000.0), (26000.0, 23000.0)]
PDU_Z = ACCESS_FLOOR_T

# Sprinkler grid: 13 x 8 = 104 heads (F-101)
SPR_COLS = 13
SPR_ROWS = 8
SPR_X0 = 1000.0
SPR_X1 = 26000.0
SPR_Y0 = 1000.0
SPR_Y1 = 23000.0
SPR_Z = SPRINKLER_Z

# Busway support limit (E-101): 1500 mm max -> place at 1400 mm centres
BUS_SPAN = 1400.0

# Tolerances
CLASH_TOL = 2.0   # mm

# Classes that carry an IfcPredefinedType attribute in IFC4
PREDEF_CLASSES = {"IfcColumn", "IfcCableCarrierSegment", "IfcFireSuppressionTerminal",
                  "IfcPipeSegment", "IfcBuildingElementProxy"}


# ---------------------------------------------------------------------------
# IFC helpers
# ---------------------------------------------------------------------------
def guid():
    return ifcopenshell.guid.new()


def m(v):
    """millimetres -> metres for placement translations (contract)."""
    return v / 1000.0


def car3(model, x, y, z):
    return model.create_entity("IfcCartesianPoint",
                               Coordinates=tuple(float(v) for v in (m(x), m(y), m(z))))


def car2(model, x, y):
    """2D profile point in millimetres."""
    return model.create_entity("IfcCartesianPoint",
                               Coordinates=tuple(float(v) for v in (x, y)))


def axis2(model, x, y, z, ax=(0, 0, 1), ref=(1, 0, 0)):
    loc = car3(model, x, y, z)
    axp = model.create_entity("IfcDirection", DirectionRatios=tuple(float(v) for v in ax))
    refp = model.create_entity("IfcDirection", DirectionRatios=tuple(float(v) for v in ref))
    return model.create_entity("IfcAxis2Placement3D",
                               Location=loc, Axis=axp, RefDirection=refp)


def placement(model, x, y, z, ax=(0, 0, 1), ref=(1, 0, 0), relto=None):
    return model.create_entity("IfcLocalPlacement", relto,
                               axis2(model, x, y, z, ax, ref))


def extruded(model, pts_2d_mm, depth_mm, axis, ref):
    """IfcExtrudedAreaSolid: profile pts (mm, 2D, centred), extrude along Axis."""
    pts = [car2(model, p[0], p[1]) for p in pts_2d_mm]
    pcurve = model.create_entity("IfcPolyline",
                                 Points=tuple(pts + [pts[0]]))
    profile = model.create_entity("IfcArbitraryClosedProfileDef",
                                  ProfileType="AREA", OuterCurve=pcurve)
    pos = model.create_entity("IfcAxis2Placement3D",
                              Location=model.create_entity("IfcCartesianPoint", Coordinates=[0.0, 0.0, 0.0]),
                              Axis=model.create_entity("IfcDirection",
                                                     DirectionRatios=tuple(float(v) for v in axis)),
                              RefDirection=model.create_entity("IfcDirection",
                                                               DirectionRatios=tuple(float(v) for v in ref)))
    return model.create_entity("IfcExtrudedAreaSolid",
                               SweptArea=profile, Position=pos,
                               ExtrudedDirection=model.create_entity("IfcDirection",
                                                                     DirectionRatios=tuple(float(v) for v in axis)),
                               Depth=depth_mm)


def shape_rep(model, context, items):
    rep = model.create_entity("IfcShapeRepresentation",
                              ContextOfItems=context, RepresentationIdentifier="Body",
                              RepresentationType="SweptSolid", Items=tuple(items))
    prod_def = model.create_entity("IfcProductDefinitionShape", Representations=(rep,))
    return prod_def


def add_pset(model, element, name, props):
    pset = model.create_entity("IfcPropertySet",
                               GlobalId=guid(),
                               OwnerHistory=hist,
                               Name=name,
                               Description=None)
    props_entities = []
    for k, v in props.items():
        if isinstance(v, (int, float)):
            nv = model.create_entity("IfcReal", float(v))
        else:
            nv = model.create_entity("IfcText", str(v))
        pv = model.create_entity("IfcPropertySingleValue", Name=k,
                                 Description=None,
                                 NominalValue=nv,
                                 Unit=None)
        props_entities.append(pv)
    pset.HasProperties = props_entities
    model.create_entity("IfcRelDefinesByProperties",
                        GlobalId=guid(), OwnerHistory=hist,
                        Name=None, Description=None,
                        RelatedObjects=(element,), RelatingPropertyDefinition=pset)


def contain(model, element, storey):
    model.create_entity("IfcRelContainedInSpatialStructure",
                        GlobalId=guid(), OwnerHistory=hist,
                        Name=None, Description=None,
                        RelatedElements=(element,), RelatingStructure=storey)


def new_element(model, elem_class, predefined, obj_type, x, y, z, solid,
                context, storey, rot=0.0, pset_name=None, pset_props=None):
    """Place a prebuilt solid at (x,y,z) with optional Z rotation `rot`."""
    if abs(rot) < 1e-9:
        ax, ref = (0, 0, 1), (1, 0, 0)
    elif abs(rot - math.pi) < 1e-9:
        ax, ref = (0, 0, 1), (-1, 0, 0)
    else:
        ax, ref = (0, 0, 1), (math.cos(rot), math.sin(rot), 0)
    place = placement(model, x, y, z, ax, ref, relto=storey_placement)
    rep = shape_rep(model, context, [solid])
    kwargs = dict(GlobalId=guid(), OwnerHistory=hist, Name=obj_type,
                  Description=None, ObjectType=obj_type,
                  ObjectPlacement=place, Representation=rep)
    PREDEF_CLASSES = {"IfcColumn", "IfcCableCarrierSegment", "IfcFireSuppressionTerminal",
                      "IfcPipeSegment", "IfcBuildingElementProxy"}
    if predefined and elem_class in PREDEF_CLASSES:
        kwargs["PredefinedType"] = predefined
    elem = model.create_entity(elem_class, **kwargs)
    contain(model, elem, storey)
    if pset_name:
        add_pset(model, elem, pset_name, pset_props or {})
    return elem, place


# ---------------------------------------------------------------------------
# AABB tracking for clash verification
# ---------------------------------------------------------------------------
boxes = []   # (x0,x1,y0,y1,z0,z1, label, elem)


def add_box(x, y, z, w, d, h, label, elem=None, rot=0.0):
    """Axis-aligned box footprint (x,y) centre, sizes w,d,h. Optionally rotate 90."""
    if abs(rot - math.pi / 2) < 1e-9 or abs(rot - 3 * math.pi / 2) < 1e-9:
        w, d = d, w
    boxes.append((x - w / 2, x + w / 2, y - d / 2, y + d / 2, z, z + h,
                  label, elem))


def check_clashes():
    n = len(boxes)
    if n == 0:
        return
    X0 = np.array([b[0] for b in boxes])
    X1 = np.array([b[1] for b in boxes])
    Y0 = np.array([b[2] for b in boxes])
    Y1 = np.array([b[3] for b in boxes])
    Z0 = np.array([b[4] for b in boxes])
    Z1 = np.array([b[5] for b in boxes])
    labels = [b[6] for b in boxes]
    hits = []
    for i in range(n):
        ox = np.maximum(X0[i], X0) - np.minimum(X1[i], X1)
        oy = np.maximum(Y0[i], Y0) - np.minimum(Y1[i], Y1)
        oz = np.maximum(Z0[i], Z0) - np.minimum(Z1[i], Z1)
        overlap = (ox < -CLASH_TOL) & (oy < -CLASH_TOL) & (oz < -CLASH_TOL)
        for j in np.nonzero(overlap)[0]:
            if j <= i:
                continue
            hits.append((labels[i], labels[j],
                         float(-ox[j]), float(-oy[j]), float(-oz[j])))
    if hits:
        print(f"CLASHES FOUND: {len(hits)}")
        for h in hits[:60]:
            print("  ", h)
    else:
        print("Clash check: ZERO hard clashes (>2mm).")
    return hits


# ---------------------------------------------------------------------------
# Main build
# ---------------------------------------------------------------------------
def main():
    global hist, storey_placement

    out_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    model = ifcopenshell.file()

    # Units: millimetre project units (length). Placement translations in metres.
    si_len = model.create_entity("IfcSiUnit", UnitType="LENGTHUNIT",
                                 Prefix="MILLI", Name="METRE")
    unit_assign = model.create_entity("IfcUnitAssignment", Units=(si_len,))

    # Minimal actor role / postal address so the optional [1:?] lists on
    # Person / Organization / PersonAndOrganization can be satisfied.
    actor_role = model.create_entity("IfcActorRole", Role="CONSULTANT")
    postal_addr = model.create_entity("IfcPostalAddress", AddressLines=[""])

    # OwnerHistory (minimal)
    person = model.create_entity("IfcPerson",
                                 GivenName="MEP", FamilyName="Coordinator",
                                 MiddleNames=[""], PrefixTitles=[""], SuffixTitles=[""],
                                 Roles=[actor_role], Addresses=[postal_addr])
    org = model.create_entity("IfcOrganization",
                              Name="DCM",
                              Roles=[actor_role], Addresses=[postal_addr])
    app = model.create_entity("IfcApplication", ApplicationDeveloper=org,
                              Version="1.0", ApplicationFullName="DCM Coordinator",
                              ApplicationIdentifier="solution.py")
    person_and_org = model.create_entity("IfcPersonAndOrganization",
                                         ThePerson=person, TheOrganization=org,
                                         Roles=[actor_role])
    hist = model.create_entity("IfcOwnerHistory",
                               OwningUser=person_and_org,
                               OwningApplication=app,
                               CreationDate=1700000000,
                               ChangeAction="ADDED")

    project = model.create_entity("IfcProject",
                                  GlobalId=guid(), OwnerHistory=hist,
                                  Name="Data Hall MEP - hall_seed005_d100",
                                  ObjectType="MEP Coordination",
                                  LongName="Overhead MEP routing coordination model",
                                  UnitsInContext=unit_assign)
    # attach units (standalone assignment; readers use the file's unit assignment)

    site = model.create_entity("IfcSite", GlobalId=guid(), OwnerHistory=hist,
                               Name="Site", ObjectType="Site",
                               RefLatitude=[0, 0, 0], RefLongitude=[0, 0, 0])
    building = model.create_entity("IfcBuilding", GlobalId=guid(), OwnerHistory=hist,
                                   Name="Data Hall", ObjectType="DataHall")
    storey = model.create_entity("IfcBuildingStorey", GlobalId=guid(), OwnerHistory=hist,
                                 Name="Hall Floor", ObjectType="Floor",
                                 Elevation=m(FFL))

    def agg(relating, related):
        model.create_entity("IfcRelAggregates", GlobalId=guid(), OwnerHistory=hist,
                        RelatingObject=relating, RelatedObjects=tuple(related))
    agg(project, [site])
    agg(site, [building])
    agg(building, [storey])

    storey_placement = placement(model, 0, 0, FFL, relto=None)

    # Geometric representation context (3D body)
    ctx = model.create_entity("IfcGeometricRepresentationContext",
                              ContextType="Model", CoordinateSpaceDimension=3,
                              TrueNorth=model.create_entity("IfcDirection", DirectionRatios=(0.0, 1.0, 0.0)),
                              Precision=1e-5,
                              WorldCoordinateSystem=model.create_entity("IfcAxis2Placement3D",
                                 Location=model.create_entity("IfcCartesianPoint",
                                                              Coordinates=tuple(float(v) for v in (0.0, 0.0, 0.0))),
                                 Axis=model.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)),
                                 RefDirection=model.create_entity("IfcDirection", DirectionRatios=(1.0, 0.0, 0.0))))
    # Units context lives on the project (already assigned in create_entity)
    project.RepresentationContexts = (ctx,)

    # =======================================================================
    # STRUCTURAL COLUMNS (full clear height)
    # =======================================================================
    for i, cx in enumerate(COL_X):
        for j, cy in enumerate(COL_Y):
            label = f"Col-{chr(65+i)}{j+1}"
            x0, x1 = cx - COL_SIZE / 2, cx + COL_SIZE / 2
            y0, y1 = cy - COL_SIZE / 2, cy + COL_SIZE / 2
            pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            solid = extruded(model, pts, SOFFIT - ACCESS_FLOOR_T, (0, 0, 1), (1, 0, 0))
            elem, _ = new_element(model, "IfcColumn", "COLUMN", label,
                                  cx, cy, ACCESS_FLOOR_T, solid, ctx, storey,
                                  pset_name="Pset_DCM_Column",
                                  pset_props={"GridX": i + 1, "GridY": j + 1,
                                              "Size": COL_SIZE, "TopZ": SOFFIT})
            add_box(cx, cy, ACCESS_FLOOR_T, COL_SIZE, COL_SIZE, SOFFIT - ACCESS_FLOOR_T,
                    label, elem)

    # =======================================================================
    # ACCESS FLOOR
    # =======================================================================
    pts = [(0.0, 0.0), (HALL_W, 0.0), (HALL_W, HALL_D), (0.0, HALL_D)]
    solid = extruded(model, pts, ACCESS_FLOOR_T, (0, 0, 1), (1, 0, 0))
    elem, _ = new_element(model, "IfcSlab", None, "AccessFloor",
                          HALL_W / 2, HALL_D / 2, FFL, solid, ctx, storey,
                          pset_name="Pset_DCM_AccessFloor",
                          pset_props={"Thickness": ACCESS_FLOOR_T, "FinishedFloor": FFL})
    add_box(HALL_W / 2, HALL_D / 2, FFL, HALL_W, HALL_D, ACCESS_FLOOR_T,
            "AccessFloor", elem)

    # =======================================================================
    # RACKS (IfcFurniture / USERDEFINED / "Rack") - on tiles, clear of columns
    # =======================================================================
    col_boxes = [(cx - COL_SIZE / 2, cx + COL_SIZE / 2,
                  cy - COL_SIZE / 2, cy + COL_SIZE / 2) for cx in COL_X for cy in COL_Y]

    def collides_col(x, y, w, d):
        x0, x1 = x - w / 2, x + w / 2
        y0, y1 = y - d / 2, y + d / 2
        for (c0, c1, d0, d1) in col_boxes:
            if not (x1 <= c0 + 2 or x0 >= c1 - 2 or y1 <= d0 + 2 or y0 >= d1 - 2):
                return True
        return False

    rack_id = 0
    row_targets = ROW_COUNT[:]
    rack_cabinet_positions = []  # (cx, cy, rot)
    for ri, (cy, rot, target) in enumerate(zip(ROW_CENTRE_Y, ROW_ROT, row_targets)):
        placed = 0
        x = ROW_X_START
        while placed < target and x < HALL_W - RACK_W / 2:
            if not collides_col(x, cy, RACK_W, RACK_D):
                rack_cabinet_positions.append((x, cy, rot))
                placed += 1
            x += ROW_X_STEP
        # safety: if we ran out of X, extend backwards
        x = ROW_X_START - ROW_X_STEP
        while placed < target and x > RACK_W / 2:
            if not collides_col(x, cy, RACK_W, RACK_D):
                rack_cabinet_positions.append((x, cy, rot))
                placed += 1
            x -= ROW_X_STEP

    assert len(rack_cabinet_positions) == 94, f"rack count {len(rack_cabinet_positions)}"
    print(f"Racks placed: {len(rack_cabinet_positions)}")

    for (rx, ry, rot) in rack_cabinet_positions:
        rack_id += 1
        label = f"RACK-{rack_id:03d}"
        x0, x1 = rx - RACK_W / 2, rx + RACK_W / 2
        y0, y1 = ry - RACK_D / 2, ry + RACK_D / 2
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        solid = extruded(model, pts, RACK_H, (0, 0, 1), (1, 0, 0))
        elem, _ = new_element(model, "IfcFurniture", "USERDEFINED", label,
                              rx, ry, ACCESS_FLOOR_T, solid, ctx, storey, rot=rot,
                              pset_name="Pset_DCM_Rack",
                              pset_props={"RackMark": label, "Width": RACK_W,
                                          "Depth": RACK_D, "Height": RACK_H,
                                          "FacingRad": rot})
        add_box(rx, ry, ACCESS_FLOOR_T, RACK_W, RACK_D, RACK_H, label, elem, rot=rot)

    # =======================================================================
    # CRAH UNITS (perimeter)
    # =======================================================================
    for i, cx in enumerate(CRAH_X):
        label = f"CRAH-{i + 1:02d}"
        x0, x1 = cx - CRAH_W / 2, cx + CRAH_W / 2
        y0, y1 = CRAH_Y - CRAH_D / 2, CRAH_Y + CRAH_D / 2
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        solid = extruded(model, pts, CRAH_H, (0, 0, 1), (1, 0, 0))
        elem, _ = new_element(model, "IfcEnergyConversionDevice", "USERDEFINED", label,
                              cx, CRAH_Y + CRAH_D / 2, CRAH_Z, solid, ctx, storey,
                              pset_name="Pset_DCM_CRAH",
                              pset_props={"CRAHMark": label, "PerimeterUnit": True})
        add_box(cx, CRAH_Y + CRAH_D / 2, CRAH_Z, CRAH_W, CRAH_D, CRAH_H, label, elem)

    # =======================================================================
    # PDUs
    # =======================================================================
    for i, (px, py) in enumerate(PDU_POS):
        label = f"PDU-{i + 1:02d}"
        x0, x1 = px - PDU_W / 2, px + PDU_W / 2
        y0, y1 = py - PDU_D / 2, py + PDU_D / 2
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        solid = extruded(model, pts, PDU_H, (0, 0, 1), (1, 0, 0))
        elem, _ = new_element(model, "IfcFlowController", "USERDEFINED", label,
                              px, py, PDU_Z, solid, ctx, storey,
                              pset_name="Pset_DCM_PDU",
                              pset_props={"PDUMark": label})
        add_box(px, py, PDU_Z, PDU_W, PDU_D, PDU_H, label, elem)

    # =======================================================================
    # SPRINKLER HEADS (104)
    # =======================================================================
    spr_xs = np.linspace(SPR_X0, SPR_X1, SPR_COLS)
    spr_ys = np.linspace(SPR_Y0, SPR_Y1, SPR_ROWS)
    sprinkler_centres = []
    for iy, sy in enumerate(spr_ys):
        for ix, sx in enumerate(spr_xs):
            label = f"SPR-{iy * SPR_COLS + ix + 1:03d}"
            sprinkler_centres.append((sx, sy))
            sh = 60.0
            sw = 160.0
            pts = [(-sw / 2, -sw / 2), (sw / 2, -sw / 2),
                   (sw / 2, sw / 2), (-sw / 2, sw / 2)]
            solid = extruded(model, pts, sh, (0, 0, 1), (1, 0, 0))
            elem, _ = new_element(model, "IfcFireSuppressionTerminal", "USERDEFINED", label,
                                  sx, sy, SPR_Z, solid, ctx, storey,
                                  pset_name="Pset_DCM_Sprinkler",
                                  pset_props={"SprinklerMark": label, "DeflectorZ": SPR_Z})
            add_box(sx, sy, SPR_Z, sw, sw, sh, label, elem)
    print(f"Sprinklers: {len(sprinkler_centres)}")

    # =======================================================================
    # SERVICE SEGMENT BUILDER (axis-aligned extrusion)
    # =======================================================================
    service_boxes = []   # for connectivity/clearance diagnostics

    def add_segment(label, x0, y0, z0, direction, length, w, h,
                    elem_class, predefined, obj_type, pset_name, pset_props,
                    track=True, rot=0.0):
        """Add a horizontal axis-aligned service segment.

        direction: 'X' or 'Y'. Segment runs from (x0,y0,z0) along direction.
        Cross-section w (across) x h (vertical), bottom at z0.
        """
        if direction == "X":
            axis, ref = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
            pts = [(-w / 2, 0.0), (w / 2, 0.0), (w / 2, h), (-w / 2, h)]
            solid = extruded(model, pts, length, axis, ref)
            place = placement(model, x0, y0, z0, axis, ref, relto=storey_placement)
            bx = (x0, x0 + length, y0 - w / 2, y0 + w / 2, z0, z0 + h)
        else:
            axis, ref = (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)
            pts = [(-w / 2, 0.0), (w / 2, 0.0), (w / 2, h), (-w / 2, h)]
            solid = extruded(model, pts, length, axis, ref)
            place = placement(model, x0, y0, z0, axis, ref, relto=storey_placement)
            bx = (x0 - w / 2, x0 + w / 2, y0, y0 + length, z0, z0 + h)
        rep = shape_rep(model, ctx, [solid])
        skwargs = dict(GlobalId=guid(), OwnerHistory=hist, Name=obj_type,
                       Description=None, ObjectType=obj_type,
                       ObjectPlacement=place, Representation=rep)
        if elem_class in PREDEF_CLASSES:
            skwargs["PredefinedType"] = predefined
        elem = model.create_entity(elem_class, **skwargs)
        contain(model, elem, storey)
        add_pset(model, elem, pset_name, pset_props or {})
        add_box((bx[0] + bx[1]) / 2, (bx[2] + bx[3]) / 2, bx[4],
                bx[1] - bx[0], bx[3] - bx[2], bx[5] - bx[4],
                label, elem, rot=rot)
        if track:
            service_boxes.append({"label": label, "x0": bx[0], "x1": bx[1],
                                  "y0": bx[2], "y1": bx[3], "z0": bx[4], "z1": bx[5]})
        return elem

    def add_vdrop(label, x, y, z0, h, w=150.0, d=150.0,
                  elem_class="IfcFlowSegment", predefined="USERDEFINED",
                  obj_type="Drop", pset_name="Pset_DCM_Drop", pset_props=None):
        """Vertical drop segment."""
        pts = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
        solid = extruded(model, pts, h, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
        place = placement(model, x, y, z0, (0, 0, 1), (1, 0, 0), relto=storey_placement)
        rep = shape_rep(model, ctx, [solid])
        dkwargs = dict(GlobalId=guid(), OwnerHistory=hist, Name=obj_type,
                       Description=None, ObjectType=obj_type,
                       ObjectPlacement=place, Representation=rep)
        if elem_class in PREDEF_CLASSES:
            dkwargs["PredefinedType"] = predefined
        elem = model.create_entity(elem_class, **dkwargs)
        contain(model, elem, storey)
        add_pset(model, elem, pset_name, pset_props or {})
        add_box(x, y, z0, w, d, h, label, elem)
        service_boxes.append({"label": label, "x0": x - w / 2, "x1": x + w / 2,
                              "y0": y - d / 2, "y1": y + d / 2, "z0": z0, "z1": z0 + h})
        return elem

    # =======================================================================
    # ROUTE SERVICES
    # Common corridor geometry: main1 at y=MAIN_Y1, main2 at y=MAIN_Y2,
    # linked at x=LINK_X. The link cross-section starts exactly at the face
    # x=LINK_X (extends +W in X) so each main butts against the link with
    # zero-volume-overlap (touching faces only). Entry at west wall ENTRY_X.
    # =======================================================================
    LINK_X = 21000.0
    TRAY_W = 400.0
    BUS_W = 300.0
    CHW_W = 120.0   # pipe OD; insulation allowance handled in clash tolerance

    def route_network(prefix, elem_class, predefined, obj_type, pset_name,
                      base_props, z, w, h):
        """One connected network: entry -> main1(yMAIN_Y1) -> link(x~LINK_X) -> main2(yMAIN_Y2)."""
        lw = w / 2.0
        add_segment(f"{prefix}-Main1", ENTRY_X, MAIN_Y1, z, "X", LINK_X - ENTRY_X,
                    w, h, elem_class, predefined, obj_type, pset_name,
                    dict(base_props, BottomZ=z))
        add_segment(f"{prefix}-Link", LINK_X + lw, MAIN_Y1, z, "Y",
                    MAIN_Y2 - MAIN_Y1, w, h, elem_class, predefined, obj_type,
                    pset_name, dict(base_props, Link=True))
        add_segment(f"{prefix}-Main2", ENTRY_X, MAIN_Y2, z, "X", LINK_X - ENTRY_X,
                    w, h, elem_class, predefined, obj_type, pset_name,
                    dict(base_props, BottomZ=z))

    # --- Telecom cable tray ---
    route_network("Tray", "IfcCableCarrierSegment", "USERDEFINED", "CableTray",
                  "Pset_DCM_Tray",
                  {"System": "Telecom", "TrayWidth": TRAY_W},
                  TRAY_Z, TRAY_W, TRAY_H)

    # --- Power busway ---
    route_network("Busway", "IfcFlowSegment", "USERDEFINED", "Busway",
                  "Pset_DCM_Busway",
                  {"System": "Power", "BuswayWidth": BUS_W},
                  BUS_Z, BUS_W, BUS_H)

    # --- Chilled water pipe ---
    route_network("CHW", "IfcPipeSegment", "USERDEFINED", "ChilledWater",
                  "Pset_DCM_CHWPipe",
                  {"System": "ChilledWater", "PipeOD": CHW_W, "Insulation": 25.4},
                  CHW_Z, CHW_W, CHW_H)
    # CHW south main serving perimeter CRAHs, tied into the network at x=LINK_X
    clw = CHW_W / 2.0
    add_segment("CHW-SouthMain", ENTRY_X, 900.0, CHW_Z, "X", LINK_X - ENTRY_X,
                CHW_W, CHW_H, "IfcPipeSegment", "USERDEFINED", "ChilledWater",
                "Pset_DCM_CHWPipe",
                {"System": "ChilledWater", "Serves": "Perimeter CRAHs",
                 "BottomZ": CHW_Z, "PipeOD": CHW_W, "Insulation": 25.4})
    add_segment("CHW-SouthLink", LINK_X + clw, 900.0, CHW_Z, "Y",
                MAIN_Y1 - 900.0, CHW_W, CHW_H, "IfcPipeSegment", "USERDEFINED",
                "ChilledWater", "Pset_DCM_CHWPipe",
                {"System": "ChilledWater", "Link": True,
                 "BottomZ": CHW_Z, "PipeOD": CHW_W, "Insulation": 25.4})

    # =======================================================================
    # DROPS to each rack row (from tray MAIN bottom z=TRAY_Z down to rack top z=2600)
    # Termination points; each drop butts against the tray bottom (zero overlap).
    # =======================================================================
    drop_xs = np.linspace(ROW_X_START + ROW_X_STEP,
                          ROW_X_START + ROW_X_STEP * (max(ROW_COUNT) - 1), 6)
    TRAY_BOTTOM = TRAY_Z
    RACK_TOP = 2600.0
    for (ry, my) in zip(ROW_CENTRE_Y, [MAIN_Y1, MAIN_Y1, MAIN_Y2, MAIN_Y2]):
        # stagger alternate rows so two drops never share the same (x, y) on a main
        xoff = 300.0 if ry in (ROW_CENTRE_Y[1], ROW_CENTRE_Y[3]) else 0.0
        for dx in drop_xs + xoff:
            if collides_col(dx, my, 150, 150):
                continue
            add_vdrop(f"Drop-{ry}-{dx:.0f}", dx, my, RACK_TOP,
                      TRAY_BOTTOM - RACK_TOP, w=150.0, d=150.0,
                      elem_class="IfcFlowTerminal", predefined="USERDEFINED",
                      obj_type="Drop", pset_name="Pset_DCM_Drop",
                      pset_props={"ServesRowY": ry})

    # CHW taps to each CRAH (from CHW bottom z=CHW_Z down to CRAH top z=2600)
    for i, cx in enumerate(CRAH_X):
        add_vdrop(f"CHWTap-CRAH-{i+1:02d}", cx, 900.0, RACK_TOP,
                  CHW_Z - RACK_TOP, w=150.0, d=150.0,
                  elem_class="IfcFlowTerminal", predefined="USERDEFINED",
                  obj_type="Tap", pset_name="Pset_DCM_Tap",
                  pset_props={"Serves": f"CRAH-{i+1:02d}"})

    # =======================================================================
    # BUSWAY SUPPORTS (E-101: 1500 mm max -> 1400 mm centres)
    # Short hangers (z[3100,3200]) stay above the CHW pipe top (z=3060) so they
    # cannot clash with the CHW mains sharing the same corridor.
    # =======================================================================
    sup_w = 200.0
    sup_h = 100.0
    sup_z = BUS_Z - sup_h  # hang just below busway bottom, above CHW
    for my in [MAIN_Y1, MAIN_Y2]:
        x = ENTRY_X
        while x < LINK_X:          # exclude LINK_X (covered by link supports)
            if not collides_col(x, my, sup_w, sup_w):
                add_vdrop(f"BusSupport-{my}-{x:.0f}", x, my, sup_z, sup_h,
                          w=sup_w, d=sup_w,
                          elem_class="IfcBuildingElementProxy", predefined="USERDEFINED",
                          obj_type="Support", pset_name="Pset_DCM_Support",
                          pset_props={"Serves": "Busway", "MaxSpan": 1400.0})
            x += BUS_SPAN
    # link segment supports (vertical run at LINK_X), including the corners - added once
    y = MAIN_Y1
    while y <= MAIN_Y2:
        if not collides_col(LINK_X, y, sup_w, sup_w):
            add_vdrop(f"BusSupport-Link-{y:.0f}", LINK_X, y, sup_z, sup_h,
                      w=sup_w, d=sup_w,
                      elem_class="IfcBuildingElementProxy", predefined="USERDEFINED",
                      obj_type="Support", pset_name="Pset_DCM_Support",
                      pset_props={"Serves": "Busway", "MaxSpan": 1400.0})
        y += BUS_SPAN

    # =======================================================================
    # CLASH CHECK
    # =======================================================================
    check_clashes()

    # =======================================================================
    # Write IFC
    # =======================================================================
    model.write(out_path)
    print("Wrote", out_path)

    # =======================================================================
    # Diagnostics JSON
    # =======================================================================
    out_dir = os.path.dirname(os.path.abspath(out_path))
    recon = {
        "notes": [
            "A-101 hall 27000x24000 mm, 94 cabinets, raised floor 600 mm -> access floor slab z[0,600]",
            "A-101 structural grid 7200 mm offset 150 mm from 600 mm tile grid -> columns at grid lines; cabinets placed on tile grid skipping any tile overlapping a column (coordinator resolution: no cabinet under a column)",
            "A-101 four rack rows facing in pairs across 1200 mm cold aisles; 24+24+23+23=94 cabinets",
            "A-301 min clear height 2600 mm -> all service bottoms >= 2680 mm (headroom enforced)",
            "A-301 structural soffit 4000 mm -> sprinkler deflectors at z=3875 mm",
            "F-101 460 mm clear below sprinkler deflector -> services <= 3400 mm top (clear >= 475 mm)",
            "F-101 104 sprinkler heads on 13x8 ceiling grid -> modelled",
            "E-101 busway support 1500 mm max -> supports at 1400 mm centres",
            "E-101 tray/busway 300 mm separation -> tray top 2820, busway bottom 3200 (380 mm vertical separation)",
            "M-101 no CHW in 1800 mm above PDU -> PDUs at corners outside CHW routing; CHW mains/zones avoid PDU footprints",
            "A-602 containment: cable tray and busway as overhead containment; heads not required beneath runs <=1200 mm wide",
        ],
        "clearances": {
            "headroom_min_mm": CLEAR_HEIGHT,
            "tray_bottom_z_mm": TRAY_Z,
            "busway_bottom_z_mm": BUS_Z,
            "chw_bottom_z_mm": CHW_Z,
            "sprinkler_deflector_z_mm": SPR_Z,
            "tray_busway_vertical_sep_mm": BUS_Z - (TRAY_Z + TRAY_H),
            "busway_to_deflector_clear_mm": SPR_Z - (BUS_Z + BUS_H),
        },
        "counts": {
            "racks": len(rack_cabinet_positions),
            "columns": len(COL_X) * len(COL_Y),
            "crah": CRAH_COUNT,
            "pdu": len(PDU_POS),
            "sprinklers": len(sprinkler_centres),
            "busway_supports": len([b for b in boxes if b[6].startswith("BusSupport")]),
        },
    }
    with open(os.path.join(out_dir, "reconciliation.json"), "w") as f:
        json.dump(recon, f, indent=1)
    print("Wrote", os.path.join(out_dir, "reconciliation.json"))


if __name__ == "__main__":
    main()
