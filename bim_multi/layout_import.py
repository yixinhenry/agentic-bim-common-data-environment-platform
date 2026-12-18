"""Map an orthogonal IFC storey to editable faces, hosted openings and locks."""

import re
from collections import defaultdict

from shapely import get_parts, union_all
from shapely.geometry import LineString, Polygon, box

from .coordination import DATUM, STOREY, _profile
from .layout import _direction


def read_ifc_scene(path, label):
    import ifcopenshell
    import ifcopenshell.geom
    from ifcopenshell.util import element, placement, unit

    model = ifcopenshell.open(str(path))
    scale = unit.calculate_unit_scale(model)
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)

    def bounds(e):
        shape = ifcopenshell.geom.create_shape(settings, e)
        xyz = shape.geometry.verts
        return [round(fn(xyz[i::3]), 5) for fn in (min, max) for i in (0, 1)]

    def storey(e):
        return element.get_aggregate(e) if e.is_a("IfcSpace") else element.get_container(e)

    floors = defaultdict(list)
    for space in model.by_type("IfcSpace"):
        floors[storey(space)].append(space)
    if not floors:
        raise ValueError("The IFC needs IfcSpace boundaries to edit a layout.")
    level = max(floors, key=lambda l: len(floors[l]))

    def members(cls):
        return [e for e in model.by_type(cls) if storey(e) == level]

    column_items = members("IfcColumn")
    columns = [bounds(c) for c in column_items]
    grid = []
    for group in members("IfcGrid"):
        mat = placement.get_local_placement(group.ObjectPlacement)
        for axis in (*group.UAxes, *group.VAxes):
            points = getattr(axis.AxisCurve, "Points", [])
            if len(points) < 2:
                continue

            def xy(p):
                x, y = p.Coordinates[:2]
                return [round(float(v) * scale, 5) for v in (mat @ [x, y, 0, 1])[:2]]

            grid.append(xy(points[0]) + xy(points[-1]))
    walls = {}
    locked = []
    for wall in members("IfcWall"):
        props = element.get_psets(wall, psets_only=True).get("Pset_WallCommon", {})
        rect = bounds(wall)
        if not min(rect[2] - rect[0], rect[3] - rect[1]) < 1:
            raise ValueError("Only straight, axis-aligned partition walls are supported.")
        if props.get("LoadBearing"):
            locked.append(wall.id())
        walls[wall.id()] = rect
    if not walls:
        raise ValueError("No walls on the space storey.")
    envelope = union_all([box(*r) for r in walls.values()]).envelope
    cores = [
        list(p.envelope.bounds)
        for p in get_parts(union_all([box(*walls[k]) for k in locked]))
        if p.area > 0
    ]
    spaces = {}
    doors = {}
    for e in floors[level]:
        label_text = (e.LongName or e.Name or str(e.id())).strip()
        key = re.sub(r"^(?:房间|room\s*)", "", label_text, flags=re.I).strip().upper()
        role = "room"
        if re.search("走廊|走道|corridor|hallway", label_text, re.I):
            key, role = "Hall", "hall"
        elif re.search("出口|exit", label_text, re.I):
            key, role = "Exit-" + str(e.Name), "exit"
        if key in spaces:
            raise ValueError("Use distinct room names and one corridor for the layout study.")
        edges = [b.RelatedBuildingElement for b in e.BoundedBy if b.RelatedBuildingElement]
        spaces[key] = {
            "box": bounds(e),
            "role": role,
            "sourceGuid": e.GlobalId,
            "number": e.Name,
            "walls": [w.id() for w in edges if w.is_a("IfcWall")],
        }
        if role == "hall":
            continue
        for door in (d for d in edges if d.is_a("IfcDoor") and d.FillsVoids):
            opening = door.FillsVoids[0].RelatingOpeningElement
            host = opening.VoidsElements[0].RelatingBuildingElement.id()
            if host in walls:
                doors[door.id()] = {
                    "room": key,
                    "host": host,
                    "box": bounds(opening),
                    "sourceGuid": door.GlobalId,
                }
    if "Hall" not in spaces:
        raise ValueError("Identify the corridor with a corridor or 走廊 space label.")
    if not any(s["role"] == "room" for s in spaces.values()):
        raise ValueError("No rooms found on this level.")
    # Join the measured room faces to the partition faces described by IfcRelSpaceBoundary.
    # A wall can move only when it separates two spaces and is not load bearing.
    faces = defaultdict(dict)
    for key, s in spaces.items():
        for wid in s["walls"]:
            if wid in locked or wid not in walls or s["role"] == "exit":
                continue
            rect = walls[wid]
            axis = int(rect[2] - rect[0] > rect[3] - rect[1])
            for i in (axis, axis + 2):
                if abs(s["box"][i] - rect[(i + 2) % 4]) < 0.005:
                    faces[wid][key] = i
    movable = {k: v for k, v in faces.items() if len(set(v.values())) == 2}
    if not any("Hall" in f for f in movable.values()):
        raise ValueError("No adjacent spaces with editable partitions were found.")
    records = {"rects": walls, "spaces": spaces, "doors": doors, "faces": movable, "locked": locked}
    scene = dict(
        name=label,
        structure=dict(
            columns=columns,
            columnGuids=[c.GlobalId for c in column_items],
            grid=grid,
            cores=cores,
            demo=False,
            layers=["IfcColumn", "IfcGrid", "Pset_WallCommon.LoadBearing"],
            bearing=len(locked),
        ),
        ifc_floor=records,
        lines=[],
        points={},
        texts=[],
        zones=[],
        slab=_profile(envelope),
        bounds=list(envelope.bounds),
        walls=[],
        automatic=False,
        mode=None,
        runs=[],
        steps=[],
        height=STOREY,
        datum=DATUM,
    )
    return IfcFloor(scene).render({}, {})


class IfcFloor:
    def __init__(self, scene):
        self.source = scene
        spec = scene["ifc_floor"]
        self.walls = spec["rects"]
        self.spaces = spec["spaces"]
        self.rooms = {k: v for k, v in self.spaces.items() if v["role"] == "room"}
        self.faces = spec["faces"]
        self.doors = spec["doors"]
        self.columns = union_all([box(*b) for b in scene["structure"]["columns"]])
        self.cores = union_all([box(*b) for b in scene["structure"]["cores"]])
        self.locks = spec["locked"]
        self.hall = {"WSEN"[f["Hall"]]: i for i, f in self.faces.items() if "Hall" in f}

    def rect(self, k, state):
        rect = list(self.spaces[k]["box"])
        for wid, faces in self.faces.items():
            if k in faces:
                rect[faces[k]] += state.get(wid, 0)
        return rect

    def space(self, k, state):
        return box(*self.rect(k, state)).difference(self.columns)

    def areas(self, state):
        return {k: self.space(k, state).area for k in self.rooms}

    def width(self, side, state):
        j = "WSEN".index(side)
        hall = self.rect("Hall", state)
        return abs(
            hall[j] - (self.cores.bounds[j] if not self.cores.is_empty else hall[(j + 2) % 4])
        )

    def partition_pairs(self):
        return [(i, f) for i, f in self.faces.items() if "Hall" not in f and len(f) == 2]

    def balance_groups(self):
        # A shared movable partition connects rooms. A corridor or locked wall never does.
        neighbors = defaultdict(set)
        for _, (a, b) in self.partition_pairs():
            neighbors[a].add(b)
            neighbors[b].add(a)
        for start in self.rooms:
            if start not in neighbors:
                continue
            group, pending = set(), [start]
            while pending:
                room = pending.pop()
                group.add(room)
                pending.extend(neighbors.pop(room, set()) - group)
            yield sorted(group)

    def solve(self, old, edit):
        state = old.copy()
        action = edit.action
        for k in edit.rooms:
            if k not in self.rooms:
                raise ValueError("Unknown room " + k + ". Use " + ", ".join(self.rooms) + ".")
        if action in ("corridor", "widen"):
            for side in edit.wing or self.hall:
                if side not in self.hall:
                    raise ValueError("No adjustable corridor wall on that side.")
                wid = self.hall[side]
                width = self.width(side, state)
                amount = edit.value if action == "widen" else edit.value - width
                if not edit.wing and action == "corridor" and amount < 0:
                    continue
                if width + amount < 0.45 or abs(amount) > 3:
                    raise ValueError("Requested corridor change is outside the study range.")
                state[wid] = state.get(wid, 0) + amount * (1 if side in "NE" else -1)
        elif action == "door":
            if not edit.rooms:
                raise ValueError("Specify the room entrance to move.")
            entry = next(
                ((i, d) for i, d in self.doors.items() if d["room"] == edit.rooms[0]), None
            )
            if not entry:
                raise ValueError("No hosted entrance in this room. Choose a room with a door.")
            i, d = entry
            axis = self.walls[d["host"]]
            direction = "E" if axis[2] - axis[0] > axis[3] - axis[1] else "N"
            sign = _direction(direction, edit.direction)
            if not edit.direction:
                k = 0 if direction == "E" else 1
                center = self.space(d["room"], state).centroid.coords[0][k]
                sign = 1 if center > box(*d["box"]).centroid.coords[0][k] else -1
            centre, origin, lo, hi = self.door_centre(i, state)
            destination = centre + edit.value * sign
            if not lo - 1e-6 <= destination <= hi + 1e-6:
                raise ValueError(
                    "Insufficient wall length. Try a smaller distance or the opposite direction."
                )
            state[i] = destination - origin
        else:
            pairs = self.partition_pairs()
            if action == "balance":
                # Pairwise relaxation shares available area without crossing a fixed spine.
                for _ in range(8):
                    for wid, faces in pairs:
                        a, b = faces
                        if edit.rooms and (a not in edit.rooms or b not in edit.rooms):
                            continue
                        delta = (self.space(b, state).area - self.space(a, state).area) / 2
                        self.shift(state, wid, a, delta)
            else:
                if not edit.rooms:
                    raise ValueError("Name the room or two adjacent rooms.")
                k = edit.rooms[0]
                options = [
                    (wid, faces) for wid, faces in pairs if all(t in faces for t in edit.rooms)
                ]
                if not options:
                    raise ValueError("These rooms have no shared editable wall.")
                wid, faces = max(
                    options,
                    key=lambda pair: self.space(next(t for t in pair[1] if t != k), state).area,
                )
                if action == "wall":
                    sign = _direction("E" if faces[k] % 2 == 0 else "N", edit.direction)
                    state[wid] = state.get(wid, 0) + sign * edit.value
                else:
                    area = self.space(k, state).area
                    delta = {
                        "area": edit.value - area,
                        "percent": area * edit.value / 100,
                        "add": edit.value,
                    }[action]
                    self.shift(state, wid, k, delta)
        if all(abs(state[k] - old.get(k, 0)) < 1e-4 for k in state):
            raise ValueError("No feasible change for this selection.")
        self.validate(state)
        return state

    def shift(self, state, wid, key, delta):
        face = self.faces[wid][key]
        t = 1 - face % 2
        rect = self.rect(key, state)
        target = self.space(key, state).area + delta
        for _ in range(3):
            state[wid] = state.get(wid, 0) + delta / (rect[t + 2] - rect[t]) * (
                1 if face > 1 else -1
            )
            self.validate(state)
            delta = target - self.space(key, state).area

    def validate(self, state):
        for k in self.rooms:
            l, b, r, t = self.rect(k, state)
            if min(r - l, t - b) < 1.1:
                raise ValueError(f"The edit leaves too little space in room {k}.")
        if not self.cores.is_empty and not box(*self.rect("Hall", state)).covers(self.cores):
            raise ValueError("This change would cross the structural core.")

    def wall(self, wid, state):
        rect = list(self.walls[wid])
        if wid in self.locks:
            return rect
        for move, faces in self.faces.items():
            delta = state.get(move, 0)
            if not delta:
                continue
            axis = next(iter(faces.values())) % 2
            if move == wid:
                rect[axis] += delta
                rect[axis + 2] += delta
            else:
                # Extend a perpendicular wall only where its end abuts this partition.
                host = self.walls[move]
                for i in (axis, axis + 2):
                    k = 1 - axis
                    if (
                        abs(rect[i] - host[(i + 2) % 4]) < 0.005
                        and rect[k] < host[k + 2]
                        and rect[k + 2] > host[k]
                    ):
                        rect[i] += delta
        return rect

    def door_centre(self, i, state):
        d = self.doors[i]
        a = self.wall(d["host"], state)
        along = int(a[2] - a[0] < a[3] - a[1])
        room = self.rect(d["room"], state)
        hall = self.rect("Hall", state)
        opening = d["box"]
        width = opening[along + 2] - opening[along]
        lo = max(room[along], hall[along], a[along]) + 0.1 + width / 2
        hi = min(room[along + 2], hall[along + 2], a[along + 2]) - 0.1 - width / 2
        if lo > hi:
            raise ValueError("No room for an entrance at " + d["room"] + ".")
        origin = (opening[along] + opening[along + 2]) / 2
        return max(lo, min(hi, origin + state.get(i, 0))), origin, lo, hi

    def check(self, scene):
        # Recheck the exported footprints independently of the dimension solver.
        solid = union_all([Polygon(p[0], p[1:]) for p in scene["walls"]])
        for d in scene["layout"]["doors"]:
            if LineString(d["door"]).intersection(solid).length > 1e-4:
                raise ValueError("Blocked entrance at " + d["room"] + ".")
        for k in self.locks:
            if box(*self.walls[k]).difference(solid).area > 0.0001 and not any(
                d["host"] == k for d in self.doors.values()
            ):
                raise ValueError("Locked wall changed.")

    def render(self, state, previous):
        from statistics import pstdev

        self.validate(state)
        areas = self.areas(state)
        before = self.areas(previous)
        spaces = []
        for k, s in self.spaces.items():
            if s["role"] == "hall":
                continue
            shape = self.space(k, state)
            loops = _profile(shape)
            spaces.append(
                dict(
                    id=k,
                    shape=loops[0],
                    holes=loops[1:],
                    area=round(shape.area, 3),
                    before=round(before.get(k, shape.area), 3),
                    moved=self.rect(k, state) != self.rect(k, previous),
                    use=s["role"],
                    sourceGuid=s["sourceGuid"],
                )
            )
        hall = self.rect("Hall", state)
        profile = _profile(box(*hall).difference(self.cores).difference(self.columns))
        widths = {s: round(self.width(s, state), 3) for s in self.hall}
        corridors = [
            dict(
                id="Hall",
                shape=profile[0],
                holes=profile[1:],
                width=min(widths.values()),
                sides=widths,
                sourceGuid=self.spaces["Hall"]["sourceGuid"],
            )
        ]
        doors = []
        apertures = defaultdict(list)
        lines = []
        for i, d in self.doors.items():
            k, host = d["room"], d["host"]
            a = self.wall(host, state)
            along = int(a[2] - a[0] < a[3] - a[1])
            other = 1 - along
            opening = d["box"]
            width = opening[along + 2] - opening[along]
            room = self.rect(k, state)
            centre = self.door_centre(i, state)[0]
            old_centre = self.door_centre(i, previous)[0]
            if abs(centre - old_centre) > 1e-5:
                next(space for space in spaces if space["id"] == k)["moved"] = True

            def point(u, v):
                return (v, u) if along else (u, v)

            start, end = centre - width / 2, centre + width / 2
            mid = (a[other] + a[other + 2]) / 2
            gap = box(*point(start, a[other] - 0.01), *point(end, a[other + 2] + 0.01))
            if gap.intersects(self.columns) or any(gap.intersects(g) for g in apertures[host]):
                raise ValueError("Door conflict at " + k + ".")
            apertures[host].append(gap)
            door = [point(start, mid), point(end, mid)]
            doors.append(
                dict(
                    id="Entry-" + k,
                    room=k,
                    corridor="Hall",
                    door=door,
                    width=round(width, 5),
                    sourceGuid=d["sourceGuid"],
                )
            )
            prior_host = self.wall(host, previous)
            previous_mid = (prior_host[other] + prior_host[other + 2]) / 2
            if abs(centre - old_centre) + abs(previous_mid - mid) > 0.001:
                doors[-1]["doorShift"] = [
                    point(old_centre - width / 2, previous_mid),
                    point(old_centre + width / 2, previous_mid),
                ]
            sign = 1 if sum(room[other::2]) / 2 > mid else -1
            lines.append([*door[0], *point(start, mid + sign * width), "detail"])
        profiles = []
        wall_sources = []
        for wid in self.walls:
            geometry = (
                box(*self.wall(wid, state))
                .difference(union_all(apertures[wid]))
                .difference(self.columns)
            )
            for piece in get_parts(geometry):
                if piece.geom_type == "Polygon" and piece.area > 1e-6:
                    profiles.append(_profile(piece))
                    wall_sources.append({"stepId": wid, "fixed": wid in self.locks})
        for col in self.source["structure"]["columns"]:
            profiles.append(_profile(box(*col)))
        for shape in profiles:
            for ring in shape:
                lines.extend([*p, *q, "wall"] for p, q in zip(ring, ring[1:] + ring[:1]))
        layout = dict(
            spaces=spaces,
            corridors=corridors,
            wallSources=wall_sources,
            doors=doors,
            spread=round(pstdev(areas.values()), 2),
            previousSpread=round(pstdev(before.values()), 2),
            missing=sorted(set(areas) - {d["room"] for d in doors}),
        )
        result = dict(
            self.source,
            lines=lines,
            walls=profiles,
            layout=layout,
            zones=[self.rect(k, state) for k in self.rooms],
        )
        self.check(result)
        return result
