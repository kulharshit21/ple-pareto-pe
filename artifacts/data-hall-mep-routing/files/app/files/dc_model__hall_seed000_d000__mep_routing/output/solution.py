#!/usr/bin/env python3
"""
DC Model MEP Routing Solution — hall_seed000_d000
Builds an IFC4 coordinated model of a data hall with overhead MEP routing.
Run: python3 solution.py [output.ifc]
"""
import sys
import math
import os

import ifcopenshell
from ifcopenshell import guid as guid_mod

# ---------------------------------------------------------------------------
# Constants (all geometry in millimetres internally)
# ---------------------------------------------------------------------------
HALL_X = 27000.0
HALL_Y = 21000.0
HALL_Z = 4200.0
ACCESS_FLOOR_Z = 300.0

# Service elevations (Z from structural slab)
TRAY_Z = 3413.0      # tray bottom 3349.5, top 3476.5; gap to busway top (3048.5) = 301mm >= 300
BUSWAY_Z = 2975.0    # busway bottom 2901.5 (=2601.5 above FF, min headroom), top 3048.5
CHW_Z = 3200.0       # CHW bottom 3081.5, top 3318.5
# Vertical separations: Tray-CHW gap=49.5mm, CHW-Busway gap=49.5mm, Tray-Busway gap=300mm
SPRINKLER_Z = 4050.0
SPRINKLER_CLEAR_BELOW = 460.0
PIPE_INSULATION = 25.0

# Rack dimensions (A-601 Cabinet Schedule: DEPTH=1200mm for all rows)
RACK_W = 1000.0
RACK_D = 1200.0
RACK_H = 2000.0

ROW_DATA = [
    ("A",  3500.0,   0.0,  22),
    ("B",  6500.0, 180.0,  22),
    ("C",  9500.0,   0.0,  22),
    ("D", 12500.0, 180.0,  22),
    ("E", 15500.0,   0.0,  20),
    ("F", 18500.0, 180.0,  20),
]
RACK_X_START = 2000.0
RACK_X_SPACING = 1000.0

COLUMN_X = [3000.0, 6000.0, 9000.0, 12000.0, 15000.0, 18000.0, 21000.0, 24000.0]
COLUMN_Y = [1500.0, 4500.0, 7500.0, 10500.0, 13500.0, 16500.0, 19500.0]
COLUMN_W = 400.0
COLUMN_D = 400.0

# CRAH_LIST (A-601 CRAH Schedule): 4 perimeter + 14 in-row, NO row D in-row
CRAH_LIST = [
    ("CHRAH-01",  3500.0,  1000.0, 1200.0, 1000.0, 2000.0, True),
    ("CHRAH-02", 10500.0,  1000.0, 1200.0, 1000.0, 2000.0, True),
    ("CHRAH-03", 17500.0,  1000.0, 1200.0, 1000.0, 2000.0, True),
    ("CHRAH-04", 23500.0,  1000.0, 1200.0, 1000.0, 2000.0, True),
    ("CHRAH-A01", 3500.0,  3500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-A02", 10500.0, 3500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-A03", 17500.0, 3500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-B01", 3500.0,  6500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-B02", 10500.0, 6500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-B03", 17500.0, 6500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-C01", 3500.0,  9500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-C02", 10500.0, 9500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-C03", 17500.0, 9500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-E01",  6000.0, 15500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-E02", 14000.0, 15500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-F01",  6000.0, 18500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-F02", 14000.0, 18500.0, 1200.0,  600.0, 2000.0, False),
    ("CHRAH-F03", 21000.0, 18500.0, 1200.0,  600.0, 2000.0, False),
]

PDU_LIST = [
    ("PDU-01", 24500.0,  4000.0, 600.0, 600.0, 2000.0),
    ("PDU-02", 24500.0,  8000.0, 600.0, 600.0, 2000.0),
    ("PDU-03", 24500.0, 12000.0, 600.0, 600.0, 2000.0),
    ("PDU-04", 24500.0, 16000.0, 600.0, 600.0, 2000.0),
    ("PDU-05", 24500.0, 19000.0, 600.0, 600.0, 2000.0),
    ("PDU-06", 24500.0, 20500.0, 600.0, 600.0, 2000.0),
]

SPRINKLER_SPACING = 3600.0
SPRINKLER_X = list(range(1800, 27000, int(SPRINKLER_SPACING)))
SPRINKLER_Y = list(range(1800, 21000, int(SPRINKLER_SPACING)))

ENTRY_X = 1500.0
ENTRY_Y = 1500.0

ROW_ORDER = [
    ("F", 18500.0, 19000.0,  1),
    ("E", 15500.0, 16000.0, -1),
    ("D", 12500.0, 13000.0,  1),
    ("C",  9500.0, 10000.0, -1),
    ("B",  6500.0,  7000.0,  1),
    ("A",  3500.0,  4000.0, -1),
]

# ---------------------------------------------------------------------------
# IFC helpers — ORIGIN-CENTERED PROFILES, Position at (0,0,0),
# product placement carries the actual location (NO double translation)
# ---------------------------------------------------------------------------

def make_cartesian_point(ifc_file, x, y, z=0.0):
    return ifc_file.create_entity("IfcCartesianPoint", [float(x), float(y), float(z)])


def make_axis2_placement_3d(ifc_file, x, y, z, ax_x=0.0, ax_y=0.0, ax_z=1.0,
                            ref_x=1.0, ref_y=0.0, ref_z=0.0):
    ent = ifc_file.create_entity("IfcAxis2Placement3D")
    ent.Location = make_cartesian_point(ifc_file, x, y, z)
    ent.Axis = make_cartesian_point(ifc_file, ax_x, ax_y, ax_z)
    ent.RefDirection = make_cartesian_point(ifc_file, ref_x, ref_y, ref_z)
    return ent


def make_local_placement(ifc_file, x, y, z, ax_x=0.0, ax_y=0.0, ax_z=1.0,
                         ref_x=1.0, ref_y=0.0, ref_z=0.0, relative_to=None):
    ent = ifc_file.create_entity("IfcLocalPlacement")
    ent.PlacementRelTo = relative_to
    ent.RelativePlacement = make_axis2_placement_3d(ifc_file, x, y, z,
                                                     ax_x, ax_y, ax_z, ref_x, ref_y, ref_z)
    return ent


def add_representation(ifc_file, context, items):
    ent = ifc_file.create_entity("IfcShapeRepresentation")
    ent.ContextOfItems = context
    ent.RepresentationIdentifier = "Body"
    ent.RepresentationType = "SweptSolid"
    ent.Items = items
    return ent


def create_rect_profile(ifc_file, w, h):
    """Origin-centered rectangular profile: (-w/2,-h/2) to (w/2,h/2)."""
    pts = [
        make_cartesian_point(ifc_file, -w/2, -h/2),
        make_cartesian_point(ifc_file,  w/2, -h/2),
        make_cartesian_point(ifc_file,  w/2,  h/2),
        make_cartesian_point(ifc_file, -w/2,  h/2),
    ]
    curve = ifc_file.create_entity("IfcPolyline", pts)
    prof = ifc_file.create_entity("IfcArbitraryOpenProfileDef")
    prof.ProfileType = "CURVE"
    prof.Curve = curve
    return prof


def create_circle_profile(ifc_file, radius):
    circle = ifc_file.create_entity("IfcCircle")
    circle.Position = make_axis2_placement_3d(ifc_file, 0, 0, 0)
    circle.Radius = radius
    prof = ifc_file.create_entity("IfcArbitraryOpenProfileDef")
    prof.ProfileType = "CURVE"
    prof.Curve = circle
    return prof


def create_extruded_solid(ifc_file, profile, depth_mm, dir_x=0.0, dir_y=0.0, dir_z=1.0):
    """Extruded solid with Position at (0,0,0). Product placement carries location."""
    solid = ifc_file.create_entity("IfcExtrudedAreaSolid")
    solid.SweptArea = profile
    solid.Position = make_axis2_placement_3d(ifc_file, 0, 0, 0)
    solid.ExtrudedDirection = make_cartesian_point(ifc_file, dir_x, dir_y, dir_z)
    solid.Depth = depth_mm
    return solid


def set_predefined_type(element, predefined_type):
    if predefined_type is None:
        return
    try:
        element.PredefinedType = predefined_type
    except AttributeError:
        pass


def assign_product_props(ifc_file, element, name, object_type=None, predefined_type=None):
    element.Name = name
    if object_type:
        element.ObjectType = object_type
    set_predefined_type(element, predefined_type)


def add_pset(ifc_file, element, pset_name, props):
    pset = ifc_file.create_entity("IfcPropertySet")
    pset.GlobalId = guid_mod.new()
    pset.Name = pset_name
    pset.HasProperties = props
    rel = ifc_file.create_entity("IfcRelDefinesByProperties")
    rel.GlobalId = guid_mod.new()
    rel.RelatedObjects = [element]
    rel.RelatingPropertyDefinition = pset


def add_prop(ifc_file, name, value, vtype="string"):
    prop = ifc_file.create_entity("IfcPropertySingleValue")
    prop.Name = name
    if vtype == "number":
        val = ifc_file.create_entity("IfcReal", float(value))
    else:
        val = ifc_file.create_entity("IfcText", str(value))
    prop.NominalValue = val
    return prop


def place_and_shape(ifc_file, element, context, solid, x, y, z,
                    ax_x=0.0, ax_y=0.0, ax_z=1.0,
                    ref_x=1.0, ref_y=0.0, ref_z=0.0,
                    relative_to=None):
    """Set ObjectPlacement at (x,y,z); solid Position is already (0,0,0)."""
    placement = make_local_placement(ifc_file, x, y, z, ax_x, ax_y, ax_z,
                                      ref_x, ref_y, ref_z, relative_to)
    element.ObjectPlacement = placement
    rep = add_representation(ifc_file, context, [solid])
    shape = ifc_file.create_entity("IfcProductDefinitionShape")
    shape.Representations = [rep]
    element.Representation = shape


# ---------------------------------------------------------------------------
# Spatial structure
# ---------------------------------------------------------------------------

def build_spatial_structure(ifc_file):
    project = ifc_file.create_entity("IfcProject")
    project.GlobalId = guid_mod.new()
    project.Name = "DC Model — hall_seed000_d000"

    si_length = ifc_file.create_entity("IfcSiUnit")
    si_length.UnitType = "LENGTHUNIT"
    si_length.Prefix = "MILLI"
    unit_assignment = ifc_file.create_entity("IfcUnitAssignment")
    unit_assignment.Units = [si_length]
    project.UnitsInContext = unit_assignment

    context = ifc_file.create_entity("IfcGeometricRepresentationContext")
    context.ContextIdentifier = "Body"
    context.ContextType = "Model"
    context.CoordinateSpaceDimension = 3
    wcs = make_axis2_placement_3d(ifc_file, 0, 0, 0)
    context.WorldCoordinateSystem = wcs

    person = ifc_file.create_entity("IfcPerson")
    person.Identification = "MEP"
    person.MiddleNames = ["Coordinator"]
    app = ifc_file.create_entity("IfcApplication")
    app.ApplicationFullName = "DC Model MEP Coordinator"
    app.Version = "1.0"
    owner_history = ifc_file.create_entity("IfcOwnerHistory")
    owner_history.OwningUser = person
    owner_history.OwningApplication = app
    owner_history.ChangeAction = "NOCHANGE"

    site = ifc_file.create_entity("IfcSite")
    site.GlobalId = guid_mod.new()
    site.Name = "Data Hall Site"
    site.ObjectPlacement = make_local_placement(ifc_file, 0, 0, 0)
    rel_agg = ifc_file.create_entity("IfcRelAggregates")
    rel_agg.GlobalId = guid_mod.new()
    rel_agg.OwnerHistory = owner_history
    rel_agg.RelatedObjects = [site]
    rel_agg.RelatingObject = project

    building = ifc_file.create_entity("IfcBuilding")
    building.GlobalId = guid_mod.new()
    building.Name = "Data Hall Building"
    building.ObjectPlacement = make_local_placement(ifc_file, 0, 0, 0,
                                                     relative_to=site.ObjectPlacement)
    rel_agg2 = ifc_file.create_entity("IfcRelAggregates")
    rel_agg2.GlobalId = guid_mod.new()
    rel_agg2.OwnerHistory = owner_history
    rel_agg2.RelatedObjects = [building]
    rel_agg2.RelatingObject = site

    storey = ifc_file.create_entity("IfcBuildingStorey")
    storey.GlobalId = guid_mod.new()
    storey.Name = "Data Hall"
    storey.Elevation = ACCESS_FLOOR_Z
    storey.ObjectPlacement = make_local_placement(ifc_file, 0, 0, ACCESS_FLOOR_Z,
                                                   relative_to=building.ObjectPlacement)
    rel_agg3 = ifc_file.create_entity("IfcRelAggregates")
    rel_agg3.GlobalId = guid_mod.new()
    rel_agg3.RelatedObjects = [storey]
    rel_agg3.RelatingObject = building

    space = ifc_file.create_entity("IfcSpace")
    space.GlobalId = guid_mod.new()
    space.Name = "Data Hall Space"
    space.PredefinedType = "USERDEFINED"
    space.ObjectPlacement = make_local_placement(ifc_file, 0, 0, ACCESS_FLOOR_Z)
    prof = create_rect_profile(ifc_file, HALL_X, HALL_Y)
    solid = create_extruded_solid(ifc_file, prof, HALL_Z - ACCESS_FLOOR_Z)
    rep = add_representation(ifc_file, context, [solid])
    shape = ifc_file.create_entity("IfcProductDefinitionShape")
    shape.Representations = [rep]
    space.Representation = shape
    rel_cont = ifc_file.create_entity("IfcRelContainedInSpatialStructure")
    rel_cont.GlobalId = guid_mod.new()
    rel_cont.RelatedElements = [space]
    rel_cont.RelatingStructure = storey

    return {
        "project": project, "site": site, "building": building,
        "storey": storey, "space": space, "context": context,
        "owner_history": owner_history,
    }


# ---------------------------------------------------------------------------
# Building elements
# ---------------------------------------------------------------------------

def add_structural_columns(ifc_file, ctx, storey):
    elements = []
    for i, cx in enumerate(COLUMN_X):
        for j, cy in enumerate(COLUMN_Y):
            name = f"COL-{i+1:02d}-{j+1:02d}"
            prof = create_rect_profile(ifc_file, COLUMN_W, COLUMN_D)
            solid = create_extruded_solid(ifc_file, prof, HALL_Z)
            elem = ifc_file.create_entity("IfcColumn")
            assign_product_props(ifc_file, elem, name, "StructuralColumn", "COLUMN")
            place_and_shape(ifc_file, elem, ctx["context"], solid, cx, cy, 0,
                            relative_to=storey.ObjectPlacement)
            add_pset(ifc_file, elem, "Pset_DCM_Structural", [
                add_prop(ifc_file, "GridLineX", f"Col-{i+1}", "string"),
                add_prop(ifc_file, "GridLineY", f"Col-{j+1}", "string"),
                add_prop(ifc_file, "ClearHeight", HALL_Z, "number"),
            ])
            elements.append(elem)
    return elements


def add_racks(ifc_file, ctx, storey):
    elements = []
    for row_id, y_center, face_dir, count in ROW_DATA:
        face_rad = math.radians(face_dir)
        for i in range(count):
            rack_x = RACK_X_START + i * RACK_X_SPACING
            rack_y = y_center - RACK_D / 2
            name = f"RACK-{row_id}{i+1:02d}"

            prof = create_rect_profile(ifc_file, RACK_W, RACK_D)
            solid = create_extruded_solid(ifc_file, prof, RACK_H)
            elem = ifc_file.create_entity("IfcFurniture")
            assign_product_props(ifc_file, elem, name, "Rack", "USERDEFINED")
            place_and_shape(ifc_file, elem, ctx["context"], solid,
                            rack_x, rack_y, ACCESS_FLOOR_Z,
                            math.cos(face_rad), math.sin(face_rad), 0.0,
                            -math.sin(face_rad), math.cos(face_rad), 0.0,
                            relative_to=storey.ObjectPlacement)
            add_pset(ifc_file, elem, "Pset_DCM_Rack", [
                add_prop(ifc_file, "RowId", row_id, "string"),
                add_prop(ifc_file, "RackNumber", i + 1, "number"),
                add_prop(ifc_file, "FacingDeg", face_dir, "number"),
                add_prop(ifc_file, "Width", RACK_W, "number"),
                add_prop(ifc_file, "Depth", RACK_D, "number"),
                add_prop(ifc_file, "Height", RACK_H, "number"),
            ])
            elements.append(elem)
    return elements


def add_crahs(ifc_file, ctx, storey):
    elements = []
    for cid, cx, cy, cw, cd, ch, perimeter in CRAH_LIST:
        prof = create_rect_profile(ifc_file, cw, cd)
        solid = create_extruded_solid(ifc_file, prof, ch)
        elem = ifc_file.create_entity("IfcFlowTerminal")
        assign_product_props(ifc_file, elem, cid, "CRAH", "USERDEFINED")
        place_and_shape(ifc_file, elem, ctx["context"], solid, cx, cy, ACCESS_FLOOR_Z,
                        relative_to=storey.ObjectPlacement)
        add_pset(ifc_file, elem, "Pset_DCM_CRAH", [
            add_prop(ifc_file, "CrahId", cid, "string"),
            add_prop(ifc_file, "Perimeter", "Yes" if perimeter else "No", "string"),
            add_prop(ifc_file, "Width", cw, "number"),
            add_prop(ifc_file, "Depth", cd, "number"),
            add_prop(ifc_file, "Height", ch, "number"),
        ])
        elements.append(elem)
    return elements


def add_pdus(ifc_file, ctx, storey):
    elements = []
    for pid, px, py, pw, pd, ph in PDU_LIST:
        prof = create_rect_profile(ifc_file, pw, pd)
        solid = create_extruded_solid(ifc_file, prof, ph)
        elem = ifc_file.create_entity("IfcFlowTerminal")
        assign_product_props(ifc_file, elem, pid, "PDU", "USERDEFINED")
        place_and_shape(ifc_file, elem, ctx["context"], solid, px, py, ACCESS_FLOOR_Z,
                        relative_to=storey.ObjectPlacement)
        add_pset(ifc_file, elem, "Pset_DCM_PDU", [
            add_prop(ifc_file, "PduId", pid, "string"),
            add_prop(ifc_file, "Width", pw, "number"),
            add_prop(ifc_file, "Depth", pd, "number"),
            add_prop(ifc_file, "Height", ph, "number"),
        ])
        elements.append(elem)
    return elements


def add_sprinklers(ifc_file, ctx, storey):
    elements = []
    head_rad = 15.0
    count = 0
    for sx in SPRINKLER_X:
        for sy in SPRINKLER_Y:
            count += 1
            sid = f"SPR-{count:03d}"
            prof = create_circle_profile(ifc_file, head_rad)
            solid = create_extruded_solid(ifc_file, prof, 100.0)
            elem = ifc_file.create_entity("IfcFlowTerminal")
            assign_product_props(ifc_file, elem, sid, "Sprinkler", "USERDEFINED")
            place_and_shape(ifc_file, elem, ctx["context"], solid, sx, sy, SPRINKLER_Z,
                            relative_to=storey.ObjectPlacement)
            add_pset(ifc_file, elem, "Pset_DCM_Sprinkler", [
                add_prop(ifc_file, "HeadId", sid, "string"),
                add_prop(ifc_file, "DeflectorZ", SPRINKLER_Z, "number"),
                add_prop(ifc_file, "ClearBelow", SPRINKLER_CLEAR_BELOW, "number"),
            ])
            elements.append(elem)
    return elements


# ---------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------

def add_containment(ifc_file, ctx, storey):
    """Add cold aisle containment roofs over aisles between rack rows."""
    elements = []
    aisle_y_ranges = [
        (4000.0, 6000.0),   # between A and B
        (7000.0, 9000.0),   # between B and C
        (10000.0, 12000.0), # between C and D
        (13000.0, 15000.0), # between D and E
        (16000.0, 18000.0), # between E and F
    ]
    ROOF_Z = 2500.0
    ROOF_T = 50.0
    ROOF_X_LO = 1500.0
    ROOF_X_HI = 25500.0

    for i, (y_lo, y_hi) in enumerate(aisle_y_ranges):
        name = f"CONT-AISLE-{i+1}"
        w = ROOF_X_HI - ROOF_X_LO
        d = y_hi - y_lo
        prof = create_rect_profile(ifc_file, w, d)
        solid = create_extruded_solid(ifc_file, prof, ROOF_T)
        elem = ifc_file.create_entity("IfcBuildingElementProxy")
        assign_product_props(ifc_file, elem, name, "ContainmentRoof", "USERDEFINED")
        place_and_shape(ifc_file, elem, ctx["context"], solid, ROOF_X_LO, y_lo, ROOF_Z,
                        relative_to=storey.ObjectPlacement)
        add_pset(ifc_file, elem, "Pset_DCM_Containment", [
            add_prop(ifc_file, "AisleId", f"Aisle-{i+1}", "string"),
            add_prop(ifc_file, "Z", ROOF_Z, "number"),
            add_prop(ifc_file, "Width", w, "number"),
            add_prop(ifc_file, "Depth", d, "number"),
        ])
        elements.append(elem)
    return elements


def add_containment_sprinklers(ifc_file, ctx, storey):
    """Add sprinkler heads beneath containment roofs (NFPA 13 requirement)."""
    elements = []
    head_rad = 15.0
    SPR_Z = 2350.0  # 150mm below roof at Z=2500, 50mm above rack tops at Z=2300
    cont_x = list(range(1800, 27000, 3600))
    cont_y = [5000.0, 8000.0, 11000.0, 14000.0, 17000.0]
    count = 0
    for sx in cont_x:
        for sy in cont_y:
            count += 1
            sid = f"SPR-C-{count:03d}"
            prof = create_circle_profile(ifc_file, head_rad)
            solid = create_extruded_solid(ifc_file, prof, 100.0)
            elem = ifc_file.create_entity("IfcFlowTerminal")
            assign_product_props(ifc_file, elem, sid, "Sprinkler", "USERDEFINED")
            place_and_shape(ifc_file, elem, ctx["context"], solid, sx, sy, SPR_Z,
                            relative_to=storey.ObjectPlacement)
            add_pset(ifc_file, elem, "Pset_DCM_Sprinkler", [
                add_prop(ifc_file, "HeadId", sid, "string"),
                add_prop(ifc_file, "DeflectorZ", SPR_Z, "number"),
                add_prop(ifc_file, "ClearBelow", SPRINKLER_CLEAR_BELOW, "number"),
                add_prop(ifc_file, "Location", "BeneathContainment", "string"),
            ])
            elements.append(elem)
    return elements


# ---------------------------------------------------------------------------
# Service routing
# ---------------------------------------------------------------------------

def add_route_segment(ifc_file, ctx, start_x, start_y, start_z, end_x, end_y, end_z,
                      width, height, service_type, segment_id, storey):
    dx = end_x - start_x
    dy = end_y - start_y
    dz = end_z - start_z

    if abs(dx) >= abs(dy) and abs(dx) >= abs(dz):
        travel_len = abs(dx)
        prof = create_rect_profile(ifc_file, width, height)
        dir_x = 1.0 if dx >= 0 else -1.0
        solid = create_extruded_solid(ifc_file, prof, travel_len, dir_x, 0.0, 0.0)
    elif abs(dy) >= abs(dx) and abs(dy) >= abs(dz):
        travel_len = abs(dy)
        prof = create_rect_profile(ifc_file, width, height)
        dir_y = 1.0 if dy >= 0 else -1.0
        solid = create_extruded_solid(ifc_file, prof, travel_len, 0.0, dir_y, 0.0)
    else:
        travel_len = abs(dz)
        prof = create_rect_profile(ifc_file, width, width)
        dir_z = 1.0 if dz >= 0 else -1.0
        solid = create_extruded_solid(ifc_file, prof, travel_len, 0.0, 0.0, dir_z)

    elem = ifc_file.create_entity("IfcFlowSegment")
    elem.Name = segment_id
    elem.ObjectType = "RouteSegment"
    set_predefined_type(elem, "USERDEFINED")
    # Place at start point; solid is origin-centered with Position at (0,0,0)
    place_and_shape(ifc_file, elem, ctx["context"], solid, start_x, start_y, start_z,
                    relative_to=storey.ObjectPlacement)

    add_pset(ifc_file, elem, f"Pset_DCM_{service_type}", [
        add_prop(ifc_file, "SegmentId", segment_id, "string"),
        add_prop(ifc_file, "ServiceType", service_type, "string"),
        add_prop(ifc_file, "StartX", start_x, "number"),
        add_prop(ifc_file, "StartY", start_y, "number"),
        add_prop(ifc_file, "StartZ", start_z, "number"),
        add_prop(ifc_file, "EndX", end_x, "number"),
        add_prop(ifc_file, "EndY", end_y, "number"),
        add_prop(ifc_file, "EndZ", end_z, "number"),
        add_prop(ifc_file, "Width", width, "number"),
        add_prop(ifc_file, "Height", height, "number"),
        add_prop(ifc_file, "ElevationZ", start_z, "number"),
    ])
    return elem


def route_services(ifc_file, ctx, storey):
    results = {"tray": [], "busway": [], "chw": []}

    TRAY_W, TRAY_H = 683.0, 127.0     # A-602 CT-1: 683 x 127 mm
    BUS_W, BUS_H = 128.0, 147.0       # A-602 BW-1: 128 x 147 mm
    CHW_OD = 114.3                    # M-101 DN100: OD 114.3 mm
    CHW_W = CHW_OD + 2 * PIPE_INSULATION
    CHW_H = CHW_W

    TRAY_ROW_Y = {"F": 17500.0, "E": 14500.0, "D": 11500.0, "C": 8500.0, "B": 5500.0, "A": 2500.0}
    BUS_ROW_Y = {"F": 17500.0, "E": 14500.0, "D": 11500.0, "C": 8500.0, "B": 5500.0, "A": 2500.0}
    CHW_ROW_Y = {"F": 20000.0, "E": 15600.0, "D": 12800.0, "C": 9800.0, "B": 6800.0, "A": 3600.0}

    TRAY_DROP_X = {"F": 25500.0, "E": 1500.0, "D": 25500.0, "C": 1500.0, "B": 25500.0}
    BUS_DROP_X = {"F": 25500.0, "E": 1500.0, "D": 25500.0, "C": 1500.0, "B": 25500.0}
    CHW_DROP_X = {"F": 23000.0, "E": 2000.0, "D": 23000.0, "C": 2000.0, "B": 23000.0}

    ROW_SEQ = ["F", "E", "D", "C", "B", "A"]

    def make_snake_segs(entry_x, entry_y, entry_z, row_y_map, drop_x_map,
                        width, height, service_type, prefix):
        segs = []
        first_row = ROW_SEQ[0]
        segs.append((f"{prefix}-ENTRY", entry_x, entry_y, entry_z,
                     entry_x, row_y_map[first_row], entry_z))
        for i, row_id in enumerate(ROW_SEQ):
            ry = row_y_map[row_id]
            end_x = 25500.0 if i % 2 == 0 else 1500.0
            if i == 0:
                start_x = entry_x
            else:
                prev_end_x = 25500.0 if (i - 1) % 2 == 0 else 1500.0
                start_x = prev_end_x
            segs.append((f"{prefix}-{row_id}-MAIN", start_x, ry, entry_z, end_x, ry, entry_z))
            if i < len(ROW_SEQ) - 1:
                next_ry = row_y_map[ROW_SEQ[i + 1]]
                drop_x = drop_x_map[row_id]
                segs.append((f"{prefix}-{row_id}-DROP", drop_x, ry, entry_z, drop_x, next_ry, entry_z))
        return segs

    # --- Tray ---
    segs = make_snake_segs(ENTRY_X, ENTRY_Y, TRAY_Z, TRAY_ROW_Y, TRAY_DROP_X,
                           TRAY_W, TRAY_H, "TRAY", "TRAY")
    for sid, sx, sy, sz, ex, ey, ez in segs:
        results["tray"].append(add_route_segment(ifc_file, ctx, sx, sy, sz, ex, ey, ez,
                                                  TRAY_W, TRAY_H, "TRAY", sid, storey))

    # --- Busway ---
    segs = make_snake_segs(ENTRY_X, ENTRY_Y + 800.0, BUSWAY_Z, BUS_ROW_Y, BUS_DROP_X,
                           BUS_W, BUS_H, "BUSWAY", "BUS")
    for sid, sx, sy, sz, ex, ey, ez in segs:
        results["busway"].append(add_route_segment(ifc_file, ctx, sx, sy, sz, ex, ey, ez,
                                                    BUS_W, BUS_H, "BUSWAY", sid, storey))

    # --- CHW ---
    segs = []
    segs.append(("CHW-ENTRY", ENTRY_X, ENTRY_Y, CHW_Z, ENTRY_X, CHW_ROW_Y["F"], CHW_Z))

    CHW_CRAH_X_BY_ROW = {
        "A": [17500.0, 10500.0, 3500.0],
        "B": [3500.0, 10500.0, 17500.0],
        "C": [17500.0, 10500.0, 3500.0],
        "D": [],
        "E": [6000.0, 14000.0],
        "F": [6000.0, 14000.0, 21000.0],
    }

    ROW_CENTER_Y_MAP = {"A": 3500, "B": 6500, "C": 9500, "D": 12500, "E": 15500, "F": 18500}

    for i, row_id in enumerate(ROW_SEQ):
        cy_ = CHW_ROW_Y[row_id]
        end_x = 23000.0 if i % 2 == 0 else 2000.0
        if i == 0:
            start_x = ENTRY_X
        else:
            prev_end_x = 23000.0 if (i - 1) % 2 == 0 else 2000.0
            start_x = prev_end_x

        crah_xs = CHW_CRAH_X_BY_ROW[row_id]
        if i % 2 == 0:
            break_points = sorted([x for x in crah_xs if start_x < x < end_x])
            pts = [start_x] + break_points + [end_x]
        else:
            break_points = sorted([x for x in crah_xs if end_x < x < start_x], reverse=True)
            pts = [start_x] + break_points + [end_x]

        for j in range(len(pts) - 1):
            sx, ex = pts[j], pts[j + 1]
            segs.append((f"CHW-{row_id}-MAIN-{j+1}", sx, cy_, CHW_Z, ex, cy_, CHW_Z))
            if j < len(break_points):
                cx = break_points[j]
                crah_cid = None
                crah_cyi = None
                for cid, cxi, cyi, cwi, cdi, chi, perim in CRAH_LIST:
                    if not perim and abs(cxi - cx) < 10 and abs(cyi - ROW_CENTER_Y_MAP[row_id]) < 100:
                        crah_cid = cid
                        crah_cyi = cyi
                        break
                if crah_cid:
                    jog_cx = cx
                    jog_y = None
                    for col_x in COLUMN_X:
                        if abs(cx - col_x) < 100:
                            for col_y in COLUMN_Y:
                                col_y_lo, col_y_hi = col_y - 200, col_y + 200
                                y_lo, y_hi = min(cy_, crah_cyi), max(cy_, crah_cyi)
                                if col_y_hi > y_lo + 10 and col_y_lo < y_hi - 10:
                                    jog_cx = cx - 500.0 if cx > col_x else cx + 500.0
                                    if cy_ > crah_cyi:
                                        jog_y = col_y_hi + 100.0
                                    else:
                                        jog_y = col_y_lo - 100.0
                                    break
                            if jog_y is not None:
                                break
                    if jog_y is not None:
                        segs.append((f"CHW-DROP-{crah_cid}-V1", cx, cy_, CHW_Z, cx, jog_y, CHW_Z))
                        segs.append((f"CHW-DROP-{crah_cid}-H1", cx, jog_y, CHW_Z, jog_cx, jog_y, CHW_Z))
                        segs.append((f"CHW-DROP-{crah_cid}-V2", jog_cx, jog_y, CHW_Z, jog_cx, crah_cyi, CHW_Z))
                        segs.append((f"CHW-DROP-{crah_cid}-H2", jog_cx, crah_cyi, CHW_Z, cx, crah_cyi, CHW_Z))
                    else:
                        segs.append((f"CHW-DROP-{crah_cid}", cx, cy_, CHW_Z, cx, crah_cyi, CHW_Z))

        if i < len(ROW_SEQ) - 1:
            next_cy = CHW_ROW_Y[ROW_SEQ[i + 1]]
            drop_x = CHW_DROP_X[row_id]
            segs.append((f"CHW-{row_id}-DROP", drop_x, cy_, CHW_Z, drop_x, next_cy, CHW_Z))

    # Perimeter CRAH branches
    PERIM_DROP_XS = [3500.0, 10500.0, 17500.0, 23500.0]
    segs.append(("CHW-PERIM-CONNECT", 2000.0, CHW_ROW_Y["A"], CHW_Z, 2000.0, 1200.0, CHW_Z))
    perim_pts = [2000.0] + PERIM_DROP_XS + [25500.0]
    for j in range(len(perim_pts) - 1):
        sx, ex = perim_pts[j], perim_pts[j + 1]
        segs.append((f"CHW-PERIM-H-{j+1}", sx, 1200.0, CHW_Z, ex, 1200.0, CHW_Z))
        if j < len(PERIM_DROP_XS):
            cx = PERIM_DROP_XS[j]
            cid = f"CHRAH-{((j // 3) + 1):02d}"
            for cname, cxi, cyi, cwi, cdi, chi, perim in CRAH_LIST:
                if perim and abs(cxi - cx) < 10:
                    cid = cname
                    break
            segs.append((f"CHW-DROP-{cid}", cx, 1200.0, CHW_Z, cx, cyi, CHW_Z))

    for sid, sx, sy, sz, ex, ey, ez in segs:
        results["chw"].append(add_route_segment(ifc_file, ctx, sx, sy, sz, ex, ey, ez,
                                                 CHW_W, CHW_H, "CHW", sid, storey))

    return results


# ---------------------------------------------------------------------------
# Containment assignment
# ---------------------------------------------------------------------------

def assign_containment(ifc_file, elements, storey, owner_history):
    rel = ifc_file.create_entity("IfcRelContainedInSpatialStructure")
    rel.GlobalId = guid_mod.new()
    rel.OwnerHistory = owner_history
    rel.RelatedElements = elements
    rel.RelatingStructure = storey


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    out_dir = os.path.dirname(out_path)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    ifc_file = ifcopenshell.file()
    ctx = build_spatial_structure(ifc_file)
    storey = ctx["storey"]
    oh = ctx["owner_history"]

    columns = add_structural_columns(ifc_file, ctx, storey)
    racks = add_racks(ifc_file, ctx, storey)
    crahs = add_crahs(ifc_file, ctx, storey)
    pdus = add_pdus(ifc_file, ctx, storey)
    sprinklers = add_sprinklers(ifc_file, ctx, storey)
    containment = add_containment(ifc_file, ctx, storey)
    cont_sprinklers = add_containment_sprinklers(ifc_file, ctx, storey)
    routes = route_services(ifc_file, ctx, storey)

    all_bg = columns + racks + crahs + pdus + sprinklers + containment + cont_sprinklers
    assign_containment(ifc_file, all_bg, storey, oh)
    assign_containment(ifc_file, routes["tray"] + routes["busway"] + routes["chw"], storey, oh)

    ifc_file.write(out_path)
    print(f"Written {out_path}")
    print(f"Racks: {len(racks)}, Columns: {len(columns)}, CRAHs: {len(crahs)}, PDUs: {len(pdus)}")
    print(f"Sprinklers: {len(sprinklers)} + {len(cont_sprinklers)} beneath containment")
    print(f"Containment roofs: {len(containment)}")
    print(f"Tray: {len(routes['tray'])}, Busway: {len(routes['busway'])}, CHW: {len(routes['chw'])}")


if __name__ == "__main__":
    main()