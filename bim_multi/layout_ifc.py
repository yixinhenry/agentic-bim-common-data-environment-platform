"""IFC4 Plan/FootPrint exchange for a single floor, with stable room and door IDs."""

import json
from uuid import NAMESPACE_URL, uuid5

import ifcopenshell
from ifcopenshell.api import aggregate, context, pset, root, spatial, unit


def handoff(scene, kind):
    layout = scene["layout"]
    if kind == "json":
        return json.dumps(
            {
                "schema": "layout/1",
                "units": "m",
                "areaBasis": "room footprint excluding columns"
                if "ifc_floor" in scene
                else "gross zone",
                "drawing": scene["name"],
                "fixed": scene["structure"],
                "walls": scene["walls"],
                "outline": scene["slab"],
                **layout,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    if kind != "plan":
        raise ValueError("Unknown layout format.")
    model = ifcopenshell.file(schema="IFC4")

    def product(cls, key):
        item = root.create_entity(model, ifc_class=cls, name=key)
        item.GlobalId = ifcopenshell.guid.compress(
            uuid5(NAMESPACE_URL, f"layout/{scene['name']}/{cls}/{key}").hex
        )
        return item

    project = product("IfcProject", scene["name"])
    unit.assign_unit(
        model, units=[unit.add_si_unit(model, unit_type=k) for k in ("LENGTHUNIT", "AREAUNIT")]
    )
    ctx = context.add_context(model, context_type="Plan")
    plan = context.add_context(
        model,
        context_type="Plan",
        context_identifier="FootPrint",
        target_view="PLAN_VIEW",
        parent=ctx,
    )
    storey = project
    for cls, key in [
        ("IfcSite", "Site"),
        ("IfcBuilding", "Building"),
        ("IfcBuildingStorey", "Typical floor"),
    ]:
        child = product(cls, key)
        aggregate.assign_object(model, products=[child], relating_object=storey)
        storey = child
    storey.Elevation = 0.0
    origin = model.createIfcAxis2Placement3D(model.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    items = []
    spaces = []

    def polyline(path, closed=True):
        points = [model.createIfcCartesianPoint((float(x), float(y))) for x, y in path]
        if closed:
            points.append(points[0])
        return model.createIfcPolyline(points)

    def draw(cls, key, paths, *, closed=True, **fields):
        item = product(cls, key)
        curves = [polyline(path, closed) for path in paths]
        rep = model.createIfcShapeRepresentation(plan, "FootPrint", "Curve2D", curves)
        item.Representation = model.createIfcProductDefinitionShape(None, None, [rep])
        item.ObjectPlacement = model.createIfcLocalPlacement(None, origin)
        if fields:
            info = pset.add_pset(model, product=item, name="LayoutExchange")
            pset.edit_pset(model, pset=info, properties={"PlanId": key, **fields})
        (spaces if cls == "IfcSpace" else items).append(item)
        return item

    def ring(rect):
        l, b, r, t = rect
        return [(l, b), (r, b), (r, t), (l, t)]

    draw("IfcSlab", "Outline", scene["slab"], Fixed=True)
    wall_profiles = scene["walls"]
    if scene.get("ifc_floor") and scene["structure"]["columns"]:
        wall_profiles = wall_profiles[: -len(scene["structure"]["columns"])]
    for n, w in enumerate(wall_profiles, 1):
        fields = {}
        if "wallSources" in layout:
            record = layout["wallSources"][n - 1]
            fields = {"Fixed": record["fixed"], "SourceStepId": record["stepId"]}
        draw("IfcWall", f"Wall-{n}", w, **fields)
    fixed = scene["structure"]
    for n, rect in enumerate(fixed["cores"], 1):
        draw("IfcAnnotation", f"Core-{n}", [ring(rect)], Fixed=True)
    for n, rect in enumerate(fixed["columns"], 1):
        column = draw("IfcColumn", f"Column-{n}", [ring(rect)], Fixed=True, Demo=fixed["demo"])
        if fixed.get("columnGuids"):
            column.GlobalId = fixed["columnGuids"][n - 1]
    if fixed["grid"]:
        axes = [[line[:2], line[2:]] for line in fixed["grid"]]
        draw("IfcAnnotation", "Column grid", axes, closed=False, Fixed=True, Demo=fixed["demo"])
    by_id = {}
    for h in layout["corridors"]:
        by_id[h["id"]] = draw(
            "IfcSpace",
            h["id"],
            [h["shape"], *h.get("holes", [])],
            Use="Corridor",
            ClearWidthM=h["width"],
        )
        if h.get("sourceGuid"):
            by_id[h["id"]].GlobalId = h["sourceGuid"]
    for flat in layout["spaces"]:
        key = flat["id"]
        room = by_id[key] = draw(
            "IfcSpace",
            key,
            [flat["shape"], *flat.get("holes", [])],
            Use=flat.get("use", "Flat"),
            PlanAreaM2=float(flat["area"]),
        )
        if flat.get("sourceGuid"):
            room.GlobalId = flat["sourceGuid"]
    for entry in layout.get("doors", layout["spaces"]):
        key = entry.get("room", entry["id"])
        corridor = by_id[entry["corridor"] if "corridor" in entry else "Hall-" + entry["wing"]]
        door = draw(
            "IfcDoor",
            "Entry-" + key,
            [entry["door"]],
            closed=False,
            Room=key,
            Corridor=corridor.Name,
        )
        if entry.get("sourceGuid"):
            door.GlobalId = entry["sourceGuid"]
        door.OverallWidth = float(entry["width"])
        for space in [by_id[key], corridor]:
            model.create_entity(
                "IfcRelSpaceBoundary",
                GlobalId=ifcopenshell.guid.new(),
                RelatingSpace=space,
                RelatedBuildingElement=door,
                PhysicalOrVirtualBoundary="PHYSICAL",
                InternalOrExternalBoundary="INTERNAL",
            )
    aggregate.assign_object(model, products=spaces, relating_object=storey)
    spatial.assign_container(model, products=items, relating_structure=storey)
    return model.to_string().encode()
