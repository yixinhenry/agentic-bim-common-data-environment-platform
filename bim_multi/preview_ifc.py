"""Incremental IFC4 study model, independent of project WIP."""

from .coordination import profiles, vertical_range
from .service_layout import OUTLETS


class StudyModel:
    def __init__(self):
        import ifcopenshell
        from ifcopenshell.api import aggregate, context, root, unit

        model = ifcopenshell.file(schema="IFC4")

        def product(kind, name):
            return root.create_entity(model, ifc_class=kind, name=name)

        project = product("IfcProject", "Coordination preview")
        unit.assign_unit(model, units=[unit.add_si_unit(model, unit_type="LENGTHUNIT")])
        parent = context.add_context(model, context_type="Model")
        body = context.add_context(
            model,
            context_type="Model",
            context_identifier="Body",
            target_view="MODEL_VIEW",
            parent=parent,
        )
        container = project
        for kind, name in [
            ("IfcSite", "Site"),
            ("IfcBuilding", "Study"),
        ]:
            child = product(kind, name)
            aggregate.assign_object(model, products=[child], relating_object=container)
            container = child
        self._building = container
        container = product("IfcBuildingStorey", "Level 1")
        container.Elevation = 0.0
        aggregate.assign_object(
            model, products=[container], relating_object=self._building
        )
        up = model.createIfcDirection((0.0, 0.0, 1.0))
        origin = model.createIfcAxis2Placement3D(
            model.createIfcCartesianPoint((0.0, 0.0, 0.0))
        )
        parts = []

        def ring(points):
            return model.createIfcPolyline(
                [
                    model.createIfcCartesianPoint((float(x), float(y)))
                    for x, y in [*points, points[0]]
                ]
            )

        def extrude(kind, name, loops, z, depth):
            element = product(kind, name)
            profile = (
                model.createIfcArbitraryProfileDefWithVoids(
                    "AREA", None, ring(loops[0]), [ring(h) for h in loops[1:]]
                )
                if len(loops) > 1
                else model.createIfcArbitraryClosedProfileDef(
                    "AREA", None, ring(loops[0])
                )
            )
            position = model.createIfcAxis2Placement3D(
                model.createIfcCartesianPoint((0.0, 0.0, z))
            )
            solid = model.createIfcExtrudedAreaSolid(profile, position, up, depth)
            rep = model.createIfcShapeRepresentation(
                body, "Body", "SweptSolid", [solid]
            )
            element.Representation = model.createIfcProductDefinitionShape(
                None, None, [rep]
            )
            element.ObjectPlacement = model.createIfcLocalPlacement(None, origin)
            parts.append(element)
            return position.Location

        self._extrude = extrude
        self._model = model
        self._parts = parts
        self._storey = container
        self._positions = []
        self._walls = {}

    def slab(self, profile):
        self._extrude("IfcSlab", "Floor", profile, -0.18, 0.18)

    def wall(self, index, profile, height):
        self._extrude("IfcWall", f"Wall {index + 1}", profile, 0.0, height)

        self._walls[index] = self._parts[-1]

    def review_walls(self, indices, source):
        """Check the actual IFC extrusions against their CAD rings before copying them."""
        for i in indices:
            wall = self._walls[i]
            body = wall.Representation.Representations[0].Items[0]
            profile = body.SweptArea
            loops = [profile.OuterCurve, *getattr(profile, "InnerCurves", [])]
            actual = [
                [tuple(point.Coordinates) for point in ring.Points[:-1]]
                for ring in loops
            ]
            original = [[tuple(p) for p in ring] for ring in source["walls"][i]]
            if body.Depth != source["height"] or actual != original:
                raise ValueError(f"Wall {i + 1} does not match the source profile.")

    def service(self, run, levels, *, offsets=False):
        kind = {
            "Air": "IfcDuctSegment",
            "Water": "IfcPipeSegment",
            "Power": "IfcCableCarrierSegment",
        }[run["system"]]
        if run.get("role") == "terminal":
            kind = OUTLETS[run["system"]][-1]
        for shape, part in profiles(run):
            if (part == "offset") != offsets:
                continue
            low, high = vertical_range(run, part, levels)
            if high - low < 1e-7:
                continue
            role = part if offsets else run.get("role", "main")
            label = f"{run['system']} / {role} / {run.get('shaft') or run['target'] or run['wing']} / {len(self._parts) + 1}"
            pos = self._extrude(
                kind,
                label,
                [list(shape.exterior.coords)[:-1]],
                float(low),
                float(high - low),
            )
            if not offsets:
                self._positions.append((run, pos))

    def adjust(self, levels):
        for run, pos in self._positions:
            low, _ = vertical_range(run, "body", levels)
            pos.Coordinates = (0.0, 0.0, float(low))

    def repeat(self, count, height, on_floor=None, check=None):
        """Duplicate only completed geometry at the requested storey elevations."""
        from ifcopenshell.api import aggregate, root, spatial

        model = self._model
        self._expected = len(self._parts) * count
        for level in range(2, count + 1):
            if check:
                check()
            z = (level - 1) * height
            storey = root.create_entity(
                model, ifc_class="IfcBuildingStorey", name=f"Level {level}"
            )
            storey.Elevation = z
            aggregate.assign_object(
                model, products=[storey], relating_object=self._building
            )
            origin = model.createIfcAxis2Placement3D(
                model.createIfcCartesianPoint((0.0, 0.0, float(z)))
            )
            storey.ObjectPlacement = model.createIfcLocalPlacement(None, origin)
            copies = []
            for part in self._parts:
                item = root.create_entity(
                    model, ifc_class=part.is_a(), name=f"L{level} {part.Name}"
                )
                item.ObjectPlacement = model.createIfcLocalPlacement(
                    storey.ObjectPlacement, part.ObjectPlacement.RelativePlacement
                )
                item.Representation = model.createIfcProductDefinitionShape(
                    None, None, list(part.Representation.Representations)
                )
                copies.append(item)
            spatial.assign_container(model, products=copies, relating_structure=storey)
            if len(copies) != len(self._parts) or any(
                item.ObjectPlacement.PlacementRelTo != storey.ObjectPlacement
                for item in copies
            ):
                raise ValueError(f"Level {level} placement check failed.")
            if on_floor:
                on_floor(level)

    def finish(self):
        import ifcopenshell
        from ifcopenshell.api import spatial

        spatial.assign_container(
            self._model, products=self._parts, relating_structure=self._storey
        )
        content = self._model.to_string()
        checked = ifcopenshell.file.from_string(content)
        if len(checked.by_type("IfcElement")) != self._expected:
            raise ValueError("IFC element count mismatch.")
        return content.encode("utf-8")


def preview_ifc(scene: dict, layer: str = "both") -> bytes:
    if scene.get("mode") not in ("arc", "mep") or layer not in ("arc", "mep", "both"):
        raise ValueError("No generated model")
    if layer != "arc" and not scene["runs"]:
        raise ValueError("No services")
    study = StudyModel()
    if layer != "mep":
        if scene["slab"]:
            study.slab(scene["slab"])
        for index, wall in enumerate(scene["walls"]):
            study.wall(index, wall, scene["height"])
    if layer != "arc":
        for run in scene["runs"]:
            levels = scene["steps"][-1]["levels"]
            study.service(run, levels)
            if run.get("join"):
                study.service(run, levels, offsets=True)
    study.repeat(scene["storeys"], scene["height"])
    return study.finish()


def read_models(paths):
    """Read selected, role-visible IFC slots in a common world coordinate frame."""
    import ifcopenshell
    import ifcopenshell.geom

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    meshes = []
    coordinates = 0
    mins = [float("inf")] * 3
    maxs = [-float("inf")] * 3
    for kind, path in paths.items():
        model = ifcopenshell.open(str(path))
        iterator = ifcopenshell.geom.iterator(settings, model, 1)
        if not iterator.initialize():
            continue
        while True:
            shape = iterator.get()
            element = model.by_id(shape.id)
            if element.is_a("IfcElement") and not element.is_a("IfcOpeningElement"):
                mesh = shape.geometry
                verts = mesh.verts
                faces = mesh.faces
                coordinates += len(verts) + len(faces)
                if coordinates > 3500000 or len(meshes) > 10000:
                    raise ValueError(
                        "Model too large. Turn off Visualize generation to use the standard viewer."
                    )
                if verts and faces:
                    for i in range(3):
                        mins[i] = min(mins[i], min(verts[i::3]))
                        maxs[i] = max(maxs[i], max(verts[i::3]))
                    meshes.append(
                        {
                            "kind": kind.lower(),
                            "type": element.is_a(),
                            "vertices": [round(x, 5) for x in verts],
                            "indices": faces,
                        }
                    )
            if not iterator.next():
                break
    if not meshes:
        raise ValueError("No geometry to preview.")
    return dict(
        name=" + ".join(paths),
        meshes=meshes,
        bounds=mins[:2] + maxs[:2],
        zmin=mins[2],
        height=maxs[2] - mins[2],
        mode="project",
        lines=[],
        texts=[],
        walls=[],
        zones=[],
        points={},
        slab=None,
        runs=[],
        steps=[],
    )
