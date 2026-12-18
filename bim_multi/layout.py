"""Constrained editing of a typical floor. All distances are in metres."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import copysign
from statistics import pstdev

from shapely import get_parts, union_all
from shapely.geometry import LineString, Point, Polygon, box

from .coordination import _profile


@dataclass(frozen=True)
class Edit:
    action: str
    rooms: tuple = ()
    wing: str = ""
    value: float = 0
    direction: str = ""


def _uv(wing, x, y):
    along, across = (y, x) if wing in "NS" else (x, y)
    return (along if wing in "NE" else -along), across


def _xy(wing, u, v):
    a = u if wing in "NE" else -u
    return (v, a) if wing in "NS" else (a, v)


def _rect(wing, u, v, end, far):
    return box(*_xy(wing, u, v), *_xy(wing, end, far))


def _direction(wing, direction):
    if not direction:
        return 1
    if (wing in "NS") != (direction in "NS"):
        raise ValueError(
            f"Choose {'north or south' if wing in 'NS' else 'east or west'} along this wall."
        )
    return 1 if wing == direction else -1


def _walls(scene):
    return union_all([Polygon(p[0], p[1:]) for p in scene["walls"]])


class Floor:
    """The HK18 adapter uses measured zone faces, door hinges and plumbing markers.
    The compact edit state stores only changed dimensions. Rebuild from the input
    each time so undo and repeated requests never accumulate CAD rounding errors.
    """

    def __init__(self, scene):
        if not scene.get("automatic"):
            raise ValueError(
                "This drawing needs mapped room boundaries and entrance IDs. Open the HK18 example for layout editing."
            )
        self.source = scene
        self.rows = defaultdict(list)
        self.rooms = {}
        for key, hinge in scene["points"].items():
            w = key[0]
            if w not in "NESW" or not key[1:].isdigit():
                continue
            plumbing = scene["points"]["P" + key[1:]]
            zone = next((z for z in scene["zones"] if box(*z).covers(Point(plumbing))), None)
            if not zone:
                raise ValueError("Missing zone for " + key)
            door, v = _uv(w, *hinge)
            p, _ = _uv(w, *plumbing)
            a, b = _uv(w, *zone[:2]), _uv(w, *zone[2:])
            side = 1 if v > 0 else -1
            l, r = sorted((a[0], b[0]))
            name = (w, side)
            self.rows[name].append(key)
            width = scene["entry_widths"].get(key)
            if not width:
                raise ValueError("Missing entry width at " + key)
            self.rooms[key] = (l, r, max(abs(a[1]), abs(b[1])), door, p, width, name)
        for row in self.rows.values():
            row.sort(key=lambda k: self.rooms[k][0])
        self.walls = _walls(scene)
        structure = scene["structure"]
        self.fixed = union_all([box(*b) for b in structure["cores"] + structure["columns"]])
        # Keep an untouched perimeter strip including all exterior windows.
        self.trim = min(v[2] for v in self.rooms.values()) - 0.55
        self.shell = Polygon(scene["slab"][0], scene["slab"][1:])
        self.entrance = abs(_uv("N", *scene["points"]["N01"])[1])
        self.thickness = 0.20
        self.clear = round(2 * self.entrance - self.thickness, 5)

    def _values(self, key, state):
        a, b, end, d, p, width, row = self.rooms[key]
        wing, side = row
        da = state.get((row, a), 0)
        db = state.get((row, b), 0)
        depth = self.entrance + state.get(wing, 0) / 2
        hinge = d + (da if p > d else db) + state.get(key, 0)
        riser = p + (db if p > d else da)
        return a + da, b + db, depth, hinge, riser

    def space(self, key, state):
        a, b, end, _, _, _, (wing, side) = self.rooms[key]
        l, r, v, _, _ = self._values(key, state)
        return (
            _rect(wing, l, side * v, r, side * self.trim)
            .union(_rect(wing, a, side * self.trim, b, side * end))
            .intersection(self.shell)
        )

    def areas(self, state):
        return {k: self.space(k, state).area for k in self.rooms}

    def balance_groups(self):
        return self.rows.values()

    def solve(self, previous, edit):
        state = previous.copy()
        for key in edit.rooms:
            if key not in self.rooms:
                raise ValueError(f"Unknown flat {key}. Use a label such as N01 or E05.")
        action = edit.action
        if action == "corridor" or action == "widen":
            for wing in edit.wing or "NESW":
                change = (
                    edit.value - self.clear
                    if action == "corridor"
                    else state.get(wing, 0) + edit.value
                )
                if not 1.5 <= round(self.clear + change, 5) <= 2.9:
                    raise ValueError("This study supports clear corridor widths of 1.50–2.90 m.")
                state[wing] = change
        elif action == "balance":
            areas = self.areas(state)
            for (wing, side), row in self.rows.items():
                if edit.wing and wing != edit.wing:
                    continue
                group = [k for k in row if not edit.rooms or k in edit.rooms]
                if len(group) < 2:
                    continue
                if row.index(group[-1]) - row.index(group[0]) + 1 != len(group):
                    raise ValueError("Select adjacent flats on one side of the corridor.")
                if max(areas[k] for k in group) - min(areas[k] for k in group) < 0.05:
                    continue
                target = sum(areas[k] for k in group) / len(group)
                shift = 0
                for k in group[:-1]:
                    depth = self.trim - self._values(k, state)[2]
                    shift += (target - areas[k]) / depth
                    seam = ((wing, side), self.rooms[k][1])
                    state[seam] = state.get(seam, 0) + shift
        else:
            if not edit.rooms:
                raise ValueError("Specify a flat, for example N01.")
            key = edit.rooms[0]
            a, b, _, _, _, width, name = self.rooms[key]
            wing, side = name
            row = self.rows[name]
            i = row.index(key)
            l, r, v, d, p = self._values(key, state)
            if action == "door":
                offset = edit.value * _direction(wing, edit.direction)
                if not edit.direction:
                    offset = copysign(min(abs(offset), abs((l + r) / 2 - d)), (l + r) / 2 - d)
                state[key] = state.get(key, 0) + offset
            else:
                if len(edit.rooms) > 1:
                    neighbor = edit.rooms[1]
                    if neighbor not in row or abs(i - row.index(neighbor)) != 1:
                        raise ValueError("The two flats do not share a movable partition.")
                    right = row.index(neighbor) > i
                else:
                    right = i == 0 or (
                        i < len(row) - 1
                        and self.space(row[i + 1], state).area >= self.space(row[i - 1], state).area
                    )
                seam = (name, b if right else a)
                if action == "wall":
                    offset = edit.value * _direction(wing, edit.direction)
                else:
                    current = self.space(key, state).area
                    delta = {
                        "area": edit.value - current,
                        "add": edit.value,
                        "percent": current * edit.value / 100,
                    }[action]
                    offset = delta / (self.trim - v) * (1 if right else -1)
                state[seam] = state.get(seam, 0) + offset
        if all(abs(state[k] - previous.get(k, 0)) < 1e-5 for k in state):
            raise ValueError("No change needed or possible within the selected adjoining flats.")
        for name in self.rows:
            self._mapping(name, state)
        return state

    def _mapping(self, name, state):
        wing, side = name
        stops = {}
        for key in self.rows[name]:
            a, b, _, door, p, width, _ = self.rooms[key]
            l, r, v, h, q = self._values(key, state)
            if r - l < 4.2 or r - l < 0.67 * (b - a):
                raise ValueError(f"Not enough width at {key}. Try a smaller change.")
            # Anchor the wall faces, full door swing and service access panel.
            for u, delta, ends in [
                (a, l - a, (-0.1, 0.1)),
                (b, r - b, (-0.1, 0.1)),
                (door, h - door, (0, copysign(width, p - door))),
                (p, q - p, (-0.31, 0.31)),
            ]:
                for offset in ends:
                    stops[round(u + offset, 5)] = u + offset + delta
        xs = sorted(stops)
        for a, b in zip(xs, xs[1:]):
            if stops[b] - stops[a] < 0.40 * (b - a):
                raise ValueError(
                    "Insufficient room for a door or service opening. Try a smaller shift or the opposite direction."
                )

        def move(x, y):
            u, v = _uv(wing, x, y)
            i = bisect_right(xs, u)
            if i and i < len(xs):
                a, b = xs[i - 1], xs[i]
                u = stops[a] + (stops[b] - stops[a]) * (u - a) / (b - a)
            t = max(0, min(1, abs(v) / 0.7, (4.85 - abs(v)) / 1.15))
            v += side * state.get(wing, 0) * t / 2
            return tuple(round(c, 5) for c in _xy(wing, u, v))

        return move

    def render(self, state, previous):
        walls = self.walls
        mappers = {}
        points = dict(self.source["points"])
        spaces = []
        before = self.areas(previous)
        for name, row in self.rows.items():
            wing, side = name
            move = self._mapping(name, state)
            start = self.rooms[row[0]][0] - 0.15
            end = self.rooms[row[-1]][1] + 0.4
            changed = False
            for key in row:
                l, r, v, d, p = self._values(key, state)
                a, b, _, door, old_p, width, _ = self.rooms[key]
                changed |= any(
                    abs(x - y) > 1e-6
                    for x, y in zip((l, r, v, d, p), (a, b, self.entrance, door, old_p))
                )
                poly = self.space(key, state)
                if poly.geom_type != "Polygon" or not poly.is_valid:
                    raise ValueError("Invalid room boundary at " + key)
                points[key] = _xy(wing, d, side * v)
                pipe = "P" + key[1:]
                points[pipe] = move(*points[pipe])
                finish = _xy(wing, d + copysign(width, old_p - door), side * v)
                spaces.append(
                    {
                        "id": key,
                        "wing": wing,
                        "shape": _profile(poly)[0],
                        "area": round(poly.area, 3),
                        "before": round(before[key], 3),
                        "door": [points[key], finish],
                        "width": width,
                        "moved": self._values(key, state) != self._values(key, previous),
                    }
                )
                _, _, pv, pd, _ = self._values(key, previous)
                if abs(pd - d) + abs(pv - v) > 0.001:
                    spaces[-1]["doorShift"] = [
                        _xy(wing, pd, side * pv),
                        _xy(wing, pd + copysign(width, old_p - door), side * pv),
                    ]
            if not changed:
                continue
            region = _rect(wing, start, 0, end, side * self.trim)
            mappers[name] = (start, end, move)
            pieces = [walls.difference(region)]
            for geom in get_parts(walls.intersection(region)):
                if geom.geom_type != "Polygon":
                    continue
                moved = Polygon(
                    [move(x, y) for x, y in geom.exterior.coords],
                    [[move(x, y) for x, y in ring.coords] for ring in geom.interiors],
                )
                if not moved.is_valid:
                    raise ValueError("This change would cross a wall. Try a smaller adjustment.")
                pieces.append(moved)
            # Return the moved wall to its original facade junction without
            # shifting an exterior window or stretching the building outline.
            cut = LineString([_xy(wing, u, side * self.trim) for u in (start, end)])
            for segment in get_parts(walls.intersection(cut)):
                if segment.geom_type != "LineString":
                    continue
                ends = [
                    _uv(wing, *xy)[0]
                    for xy in [*segment.coords, *(move(*pt) for pt in segment.coords)]
                ]
                if max(ends) - min(ends) > segment.length + 1e-5:
                    pieces.append(
                        _rect(
                            wing,
                            min(ends),
                            side * (self.trim - 0.06),
                            max(ends),
                            side * (self.trim + 0.06),
                        )
                    )
            walls = union_all(pieces, grid_size=0.00001)

        def map_point(x, y):
            w = ("E" if x > 0 else "W") if abs(x) > abs(y) else ("N" if y > 0 else "S")
            u, v = _uv(w, x, y)
            entry = mappers.get((w, 1 if v >= 0 else -1))
            if entry and entry[0] <= u <= entry[1] and abs(v) <= self.trim:
                return entry[2](x, y)
            return x, y

        lines = [
            [*map_point(x, y), *map_point(u, v), kind]
            for x, y, u, v, kind in self.source["lines"]
            if kind != "wall"
        ]
        profiles = []
        for poly in get_parts(walls):
            if poly.geom_type != "Polygon" or poly.area < 1e-6:
                continue
            profile = _profile(poly)
            profiles.append(profile)
            for ring in profile:
                lines.extend([*a, *b, "wall"] for a, b in zip(ring, ring[1:] + ring[:1]))
        texts = [[*map_point(x, y), s, h] for x, y, s, h in self.source["texts"]]
        corridors = []
        for w in "NESW":
            clear = self.clear + state.get(w, 0)
            row = self.rows[(w, 1)]
            lo = self.rooms[row[0]][0] + 0.1
            hi = self.rooms[row[-1]][1] - 0.1
            aisle = _rect(w, lo, -clear / 2, hi, clear / 2)
            corridors.append(
                {"id": "Hall-" + w, "width": round(clear, 4), "shape": _profile(aisle)[0]}
            )
        result = dict(
            self.source,
            walls=profiles,
            lines=lines,
            texts=texts,
            points=points,
            zones=[list(Polygon(s["shape"]).bounds) for s in spaces],
            layout={
                "spaces": spaces,
                "corridors": corridors,
                "spread": round(pstdev(s["area"] for s in spaces), 2),
                "previousSpread": round(pstdev(before.values()), 2),
            },
        )
        self.check(result)
        return result

    def check(self, scene):
        actual = _walls(scene)
        if actual.symmetric_difference(self.walls).intersection(self.fixed).area > 0.00001:
            raise ValueError("This edit would change a locked column or the core.")
        if actual.difference(self.shell).area > self.walls.difference(self.shell).area + 0.001:
            raise ValueError("Wall outside the floor outline.")
        for space in scene["layout"]["spaces"]:
            gap = LineString(space["door"])
            if actual.intersection(gap.buffer(0.085, cap_style=2)).area > 1e-5:
                raise ValueError("Entry obstructed at " + space["id"] + ".")
        for hall in scene["layout"]["corridors"]:
            if Polygon(hall["shape"]).buffer(-0.002).intersection(actual).area > 0.0001:
                raise ValueError("Obstruction in " + hall["id"] + ".")
