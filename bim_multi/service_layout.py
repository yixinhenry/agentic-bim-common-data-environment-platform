"""Measured service layout for the annotated HK18 typical floor, in metres."""

import math
from itertools import product

from shapely import union_all
from shapely.geometry import Point, Polygon, box

from .coordination import (
    SYSTEMS,
    Clearance,
    profiles,
    run_profile,
    square_at,
    vertical_range,
)

# Branch width, depth, terminal width, depth and IFC class for the study.
OUTLETS = {
    "Air": (0.20, 0.14, 0.38, 0.12, "IfcAirTerminal"),
    "Power": (0.10, 0.07, 0.17, 0.09, "IfcOutlet"),
    "Water": (0.055, 0.055, 0.14, 0.10, "IfcValve"),
}
SHAFT = {"Air": "VD", "Water": "WS", "Power": "EPS"}
NAMES = {"N": "North", "E": "East", "S": "South", "W": "West", "Core": "Core"}


def envelope(runs):
    x, y = zip(*(p for r in runs for p in r["path"]))
    return [min(x), min(y), max(x), max(y)]


def shaft_id(system, wing):
    index = "NESW".index(wing)
    return SHAFT[system] + str(1 + (index if system == "Air" else index // 2))


def route(system, wing, role, path, target=None):
    width, depth, _ = SYSTEMS[system]
    if role == "branch":
        width, depth = OUTLETS[system][:2]
    if role == "terminal":
        width, depth = OUTLETS[system][2:4]
    return dict(
        system=system,
        wing=wing,
        role=role,
        path=[list(p) for p in path],
        target=target,
        width=width,
        depth=depth,
        circuit=system if wing == "Core" else f"{system}/{wing}",
    )


class Layout:
    """Use measured flat boundaries, walls, risers and door gaps. Never cut a wall."""

    def __init__(self, source):
        self.points = source["points"]
        self.walls = union_all([Polygon(w[0], w[1:]) for w in source["walls"]])
        self.height = source["height"]
        self.zones = {w: {} for w in "NESW"}
        self.stacks = []
        zones = [box(*z) for z in source["zones"]]
        for w in self.zones:
            for key, door in self.points.items():
                if key[0] != w or not key[1:].isdigit():
                    continue
                p = self.points["P" + key[1:]]
                area = next((z for z in zones if z.covers(Point(p))), None)
                if area is None:
                    raise ValueError(f"Cannot locate the flat for {key}.")
                self.zones[w][key] = (door, p, area)
        self.slab = source["slab"]
        if source["storeys"] > 1:
            if not self.slab:
                raise ValueError("A floor outline is required for riser openings.")
            footprint = Polygon(self.slab[0], self.slab[1:])
            for system in SYSTEMS:
                for key in sorted({shaft_id(system, w) for w in self.zones}):
                    p = self.points[key]
                    stack = route(system, "Core", "riser", [p])
                    stack.update(depth=self.height, shaft=key)
                    opening = square_at(p, stack["width"] + 0.08)
                    if self.walls.intersects(opening) or not footprint.contains(
                        opening
                    ):
                        raise ValueError(f"Check riser clearance at {key}.")
                    self.stacks.append(stack)
                    self.slab = [*self.slab, list(opening.exterior.coords)[:-1]]

    def survey(self, wing):
        flats = self.zones[wing]
        footprints = union_all([a for _, _, a in flats.values()])
        return dict(
            flats=len(flats),
            area_m2=round(footprints.area, 1),
            bounds_m=footprints.bounds,
            shafts={s: self.points[shaft_id(s, wing)] for s in SYSTEMS},
        )

    def connections(self, system, wing, lane):
        """Resolve jamb conflicts by fitting two separate branches into measured gaps."""
        links, rejected = [], []
        vertical = wing in "NS"

        def xy(u, v):
            return (v, u) if vertical else (u, v)

        for name, (door, plumbing, zone) in self.zones[wing].items():
            if system == "Water":
                u, v = xy(*plumbing)
                path = [xy(u, lane), xy(u, v)]
            else:
                u, v = xy(*door)
                width = OUTLETS[system][0]
                end = math.copysign(1.65 if system == "Air" else 1.45, v)
                raw = run_profile(xy(u, lane), xy(u, end), width)
                overlap = raw.intersection(self.walls)
                if overlap.area > 1e-8:
                    rejected.append(
                        dict(
                            at=[*overlap.centroid.coords[0], self.height - 0.47],
                            systems=[system, "Wall"],
                            zone=wing,
                        )
                    )
                offset = 0.66 if system == "Air" else 0.28
                for station in (u + offset, u - offset):
                    path = [xy(station, lane), xy(station, end)]
                    if zone.contains(Point(path[1])) and not self.walls.intersects(
                        run_profile(*path, width)
                    ):
                        break
                else:
                    raise ValueError(f"Check the access opening at {name}.")
            links.append(route(system, wing, "branch", path, name))
        return links, rejected

    def mains(self, system, wing, lane, branches):
        """One shared tee per water/power pair. No double modelling of common headers."""
        vertical = wing in "NS"
        sign = 1 if wing in "NE" else -1
        origin = self.points[shaft_id(system, wing)]
        split = sign * 8.12
        joint = (lane, split) if vertical else (split, lane)
        axis = 1 if vertical else 0
        far = max((r["path"][0] for r in branches), key=lambda p: abs(p[axis]))
        if system == "Air":
            path = (
                [origin, (lane, origin[1]), joint]
                if vertical
                else [origin, (sign * 5.62, origin[1]), (sign * 5.62, lane), joint]
            )
        else:
            tee = (origin[0], sign * (4.44 + lane))
            turn = sign * (5.62 + lane)
            path = (
                [origin, tee, (lane, tee[1]), joint]
                if vertical
                else [tee, (turn, tee[1]), (turn, lane), joint]
            )
        feed = route(system, "Core", "feed", path)
        feed["shaft"] = shaft_id(system, wing)
        main = route(system, wing, "main", [joint, far])
        main["join"] = True
        return [feed, main]

    def fit_out(self, branches, preference):
        """Extend a service through the entrance toward the room interior where clear."""
        runs = []
        for branch in branches:
            wing, system, key = (branch[k] for k in ("wing", "system", "target"))
            zone = self.zones[wing][key][2]
            p = branch["path"][-1]
            size = OUTLETS[system][2]
            if system != "Water":
                across = 0 if wing in "NS" else 1
                along = 1 - across
                center = zone.centroid.coords[0]
                options = [2.6, 2.2, 1.8, 1.35, 0.95, 0.55]
                if preference == "compact":
                    options = options[2:] + options[:2]
                for length in options:
                    q = list(p)
                    q[across] += math.copysign(length, p[across])
                    end = q.copy()
                    end[along] += math.copysign(
                        min(1.05, abs(center[along] - q[along])),
                        center[along] - q[along],
                    )
                    path = [p, q, end] if end != q else [p, q]
                    if not zone.contains(square_at(end, size)) or self.walls.intersects(
                        square_at(end, size)
                    ):
                        continue
                    extra = route(system, wing, "branch", path, key)
                    if any(self.walls.intersects(poly) for poly, _ in profiles(extra)):
                        continue
                    runs.append(extra)
                    p = end
                    break
            runs.append(route(system, wing, "terminal", [p], key))
        return runs


def check_architecture(source, runs, levels):
    walls = union_all([Polygon(w[0], w[1:]) for w in source["walls"]])
    rings = source["slab"]
    slab = Polygon(rings[0], rings[1:]) if rings else None
    conflicts = []
    for run in runs:
        for poly, part in profiles(run):
            lo, hi = vertical_range(run, part, levels)
            if hi - lo < 1e-7:
                continue
            if walls.intersects(poly) and walls.intersection(poly).area > 1e-8:
                conflicts.append((run, "wall"))
            if slab is not None:
                if run.get("role") == "riser":
                    if slab.intersection(poly).area > 1e-8 or not Polygon(
                        rings[0]
                    ).covers(poly):
                        conflicts.append((run, "riser opening"))
                elif (
                    lo < 0
                    or hi > source["height"] - 0.18 + 1e-7
                    or not Polygon(rings[0]).covers(poly)
                ):
                    conflicts.append((run, "slab"))
    return conflicts


def check_connections(index, levels, expected):
    """Walk touching service volumes from each shaft to all 18 terminals."""
    edges = [set() for _ in index.items]
    for i, j, _ in index.contacts_at(levels):
        if index.items[i][0]["system"] == index.items[j][0]["system"]:
            edges[i].add(j)
            edges[j].add(i)
    for system in SYSTEMS:
        seen = set()
        stack = [
            i
            for i, (r, part, _) in enumerate(index.items)
            if r["system"] == system and r["role"] == "riser"
        ]
        if not stack:
            stack = [
                i
                for i, (r, part, shape) in enumerate(index.items)
                if r["system"] == system
                and r["role"] == "feed"
                and shape.covers(Point(expected.points[r["shaft"]]))
            ]
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                stack.extend(edges[node] - seen)
        targets = {
            index.items[i][0]["target"]
            for i in seen
            if index.items[i][0]["role"] == "terminal"
        }
        if targets != set().union(*expected.zones.values()):
            raise ValueError(
                f"{system} has disconnected terminals. Check service routes."
            )


def proposals_for_zone(runs, levels, zone, datum, height, priority):
    """Enumerate buildable configurations, including the vertical joints at zone boundaries."""
    keys = {s: s if zone in ("Core", "Route") else f"{s}/{zone}" for s in SYSTEMS}
    # Try both sides of the datum. Short storeys may need an asymmetric stack.
    center = min(max(datum, 2.4), height - 0.18 - 0.26)
    slots = [round(center + dz, 3) for dz in (0, -0.20, 0.20, -0.13, 0.13)]
    solutions = []
    local = Clearance([r for r in runs if r["wing"] == zone])
    for zs in product(slots, repeat=3):
        if any(
            z - SYSTEMS[s][1] / 2 < 2.10 or z + SYSTEMS[s][1] / 2 > height - 0.18 + 1e-7
            for s, z in zip(SYSTEMS, zs)
        ):
            continue
        trial = {**levels, **dict(zip(keys.values(), zs))}
        if local.hits(trial):
            continue
        cost = sum(abs(z - datum) for z in zs) + 3 * abs(trial[keys[priority]] - datum)
        solutions.append((cost, trial))
    if not solutions:
        raise ValueError(
            f"No clash-free service band in {zone}. Review the storey height."
        )
    solutions.sort(key=lambda item: item[0])
    candidates = {"least_change": solutions[0][1]}
    for name, sign in (("water_low", 1), ("water_high", -1)):
        trial = min(
            solutions, key=lambda pair: pair[0] + sign * pair[1][keys["Water"]] * 0.4
        )[1]
        if trial not in candidates.values():
            candidates[name] = trial
    if len(candidates) == 1 and len(solutions) > 1:
        candidates["alternate_stack"] = solutions[1][1]
    return candidates
