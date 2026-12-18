"""Run bounded tool-calling agents against a single in-memory CAD study."""

import json
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from urllib.parse import urlparse

from . import config
from .coordination import (
    DATUM,
    STOREY,
    SYSTEMS,
    Clearance,
    _guided_runs,
    elevation_key,
    segments,
    validate_request,
)
from .preview_ifc import StudyModel
from .service_layout import (
    NAMES,
    OUTLETS,
    Layout,
    check_architecture,
    check_connections,
    envelope,
    proposals_for_zone,
    shaft_id,
)


class DesignError(Exception):
    """A public, credential-free error suitable for the viewer."""


class ModelTools:
    """Send scoped measurements and explicit function schemas to the model."""

    def __init__(self):
        from openai import OpenAI

        self.request_count = 0
        self.client = OpenAI(
            api_key=config.API_KEY, base_url=config.BASE_URL, timeout=60, max_retries=0
        )

    def close(self):
        self.client.close()

    def call_tools(self, agent, messages, functions):
        layout = agent == "Layout"
        tokens = {"Layout": 6000, "Layout review": 800}.get(agent, 350)
        options = {}
        if layout and urlparse(config.BASE_URL).hostname == "api.deepseek.com":
            options["extra_body"] = {"thinking": {"type": "enabled"}}
            options["timeout"] = 120
        self.request_count += 1
        try:
            reply = self.client.chat.completions.create(
                model=config.MODEL_NAME,
                messages=messages,
                temperature=config.TEMPERATURE,
                tools=[{"type": "function", "function": f} for f in functions],
                tool_choice="auto",
                max_tokens=tokens,
                **options,
            )
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            detail = (
                f"HTTP {code}"
                if isinstance(code, int)
                else "connection error or timeout"
            )
            raise DesignError(
                f"{agent} model request failed ({detail}). Check the model configuration."
            ) from exc
        return reply.choices[0].message.tool_calls if reply.choices else None

    def __call__(self, agent, tool, instruction, evidence, choices):
        fields = {
            key: {"type": "string", "enum": values} for key, values in choices.items()
        }
        function = {
            "name": tool,
            "description": instruction,
            "parameters": {
                "type": "object",
                "properties": fields,
                "required": list(fields),
                "additionalProperties": False,
            },
        }
        messages = [
            {
                "role": "system",
                "content": f"You are the {agent} BIM specialist. "
                "Use the supplied measurements and completed work. Call the provided tool "
                "exactly once for the next action. Use only listed enum values. No prose.",
            },
            {"role": "user", "content": json.dumps(evidence, separators=(",", ":"))},
        ]
        for attempt in range(2):
            calls = self.call_tools(agent, messages, [function])
            if calls and len(calls) == 1 and calls[0].function.name == tool:
                try:
                    args = json.loads(calls[0].function.arguments)
                except (TypeError, ValueError):
                    args = None
                if (
                    isinstance(args, dict)
                    and args.keys() == choices.keys()
                    and all(args[k] in allowed for k, allowed in choices.items())
                ):
                    return args
            if not attempt:
                messages.append(
                    {
                        "role": "user",
                        "content": "Invalid action. Call "
                        + tool
                        + " once, with every required field.",
                    }
                )
        raise DesignError(
            f"{agent} did not return a valid {tool} call. No substitutions were made."
        )


def bounds(points):
    x, y = zip(*points)
    return [min(x), min(y), max(x), max(y)]


def wall_regions(scene):
    x, y, u, v = scene["bounds"]
    groups = {}
    for i, rings in enumerate(scene["walls"]):
        left, b, r, t = bounds(rings[0])
        dx, dy = left + r - x - u, b + t - y - v
        wing = (
            ("E" if dx >= 0 else "W")
            if abs(dx) > abs(dy)
            else ("N" if dy >= 0 else "S")
        )
        groups.setdefault(wing, []).append(i)
    return groups


def _parallel(items, work, stop):
    # Cancel sibling work on the first error. Model responses received after
    # cancellation must never mutate the study or start the next tool.
    with ThreadPoolExecutor(
        max_workers=len(items), thread_name_prefix="cad-live"
    ) as pool:
        jobs = [pool.submit(work, *item) for item in items]
        try:
            for job in as_completed(jobs):
                job.result()
        except BaseException:
            stop.set()
            for job in jobs:
                job.cancel()
            raise


def _corridors(source):
    """Find long free spans inside the plan, with space for the three service lanes."""
    from shapely import union_all
    from shapely.geometry import LineString, Polygon, box

    profile = source["slab"]
    footprint = Polygon(profile[0], profile[1:]) if profile else box(*source["bounds"])
    walls = union_all([Polygon(p[0], p[1:]) for p in source["walls"]])
    free = footprint.difference(walls).buffer(-0.8)
    x, y, u, v = footprint.bounds
    choices = {}
    for name in ("east_west", "north_south"):
        spans = []
        for n in range(1, 40):
            a, b = x + (u - x) * n / 40, y + (v - y) * n / 40
            axis = LineString(
                [(x, b), (u, b)] if name == "east_west" else [(a, y), (a, v)]
            )
            cut = axis.intersection(free)
            spans.extend(
                p
                for p in getattr(cut, "geoms", [cut])
                if p.geom_type == "LineString" and p.length >= 1
            )
        if spans:
            line = max(spans, key=lambda p: p.length)
            choices[name] = [list(line.coords[0]), list(line.coords[-1])]
    if not choices:
        raise DesignError(
            "No clear service span found. Use a floor plan with a wider service corridor."
        )
    return choices


_ACTIONS = {
    "inspect_wing": "Surveying flats",
    "select_corridor": "Comparing corridors",
    "route_services": "Routing mains",
    "connect_flats": "Fitting branches",
    "place_valves": "Locating valves",
    "fit_terminals": "Locating terminals",
    "extrude_walls": "Planning walls",
    "place_network": "Sequencing services",
    "resolve_clashes": "Prioritizing crossings",
    "select_clearance": "Comparing elevations",
    "audit_zone": "Checking zones",
    "review_shell": "Checking wall profiles",
}


def run_design(source, brief, choose, emit, stop):
    """Events describe completed mutations or current requests, never future geometry."""
    mode = brief.mode
    source = dict(
        source,
        height=brief.height,
        datum=round(brief.height - (STOREY - DATUM), 3),
        storeys=brief.storeys,
    )
    picks = None

    def check():
        if stop.is_set():
            raise DesignError("Generation stopped.")

    def event(agent, state, text, focus=None, **patch):
        check()
        emit(agent, state, text, focus, patch)

    def call(agent, tool, instruction, evidence, choices, focus):
        event(
            agent,
            "model",
            _ACTIONS[tool]
            + (
                " · " + NAMES.get(evidence["zone"], evidence["zone"])
                if "zone" in evidence
                else ""
            ),
            focus,
        )
        args = choose(agent, tool, instruction, evidence, choices)
        check()
        if (
            not isinstance(args, dict)
            or args.keys() != choices.keys()
            or any(args[k] not in allowed for k, allowed in choices.items())
        ):
            raise DesignError(f"Invalid {tool} arguments.")
        return args

    if mode == "mep" and not source["automatic"]:
        event("MEP", "phase", "Finding clear service corridors")
        spans = _corridors(source)
        args = call(
            "MEP",
            "select_corridor",
            "Select the longest unobstructed service corridor.",
            {"available_spans_m": spans},
            {"span": list(spans)},
            source["bounds"],
        )
        picks = spans[args["span"]]
        event("MEP", "done", "Service corridor selected", bounds(picks))
    validate_request(source, mode, picks)

    runs, steps = [], []
    if mode == "mep":
        layout, by_zone, runs = _design_services(source, picks, call, event, stop)
    check()
    model = StudyModel()
    _build_shell(source, model, call, event, stop, check)
    if runs:
        levels = {elevation_key(r): source["datum"] for r in runs}
        levels.update(dict.fromkeys(SYSTEMS, source["datum"]))
        _install(by_zone, layout, model, levels, call, event, check)
        index = Clearance(runs)
        steps = _resolve(source, runs, by_zone, index, levels, model, call, event)
        _review(source, runs, layout, by_zone, index, steps, call, event)
    elif source["walls"]:
        _review_shell(source, model, call, event)
    if brief.storeys > 1:
        event("IFC", "phase", "Building upper storeys")
    model.repeat(
        brief.storeys,
        brief.height,
        lambda n: event(
            "IFC", "tool", f"Level {n} built · placements checked", built=n
        ),
        check,
    )
    event("IFC", "phase", "Verifying IFC")
    content = model.finish()
    check()
    return dict(source, mode=mode, runs=runs, steps=steps), content


def _design_services(source, picks, call, event, stop):
    networks = {s: [] for s in SYSTEMS}

    layout = None
    survey = {}
    if source["automatic"]:
        event("Survey", "phase", "Mapping flats, entrances and shafts")
        layout = Layout(source)
        source["slab"] = layout.slab
        pending = {w: layout.survey(w) for w in layout.zones}
        while pending:
            wing = max(pending, key=lambda w: pending[w]["area_m2"])
            if len(pending) > 1:
                wing = call(
                    "Survey",
                    "inspect_wing",
                    "Prioritize the next service area by floor area, shaft distance and number of homes.",
                    {"unmapped": pending, "mapped": list(survey)},
                    {"wing": list(pending)},
                    pending[wing]["bounds_m"],
                )["wing"]
            survey[wing] = pending.pop(wing)
            event(
                "Survey",
                "tool",
                f"{NAMES[wing]} · {survey[wing]['flats']} flats mapped",
                survey[wing]["bounds_m"],
            )
        if layout.stacks:
            event(
                "Survey",
                "done",
                f"{len(layout.stacks)} continuous risers · slab openings reserved",
                envelope(layout.stacks),
                slabProfile=layout.slab,
            )

    def route(system):
        if not layout:
            lane = SYSTEMS[system][2]
            offsets = (
                {"standard": lane, "wide": lane * 1.18}
                if lane
                else {"center": 0.0, "shifted": 0.06}
            )
            args = call(
                system,
                "route_services",
                "Choose a free lane along the measured clear span.",
                {"span": picks, "offsets_m": offsets},
                {"lane": list(offsets)},
                bounds(picks),
            )
            result = _guided_runs(system, picks, offsets[args["lane"]])
            networks[system].extend(result)
            event(system, "done", "Corridor routed", envelope(result), routes=result)
            return

        pending = survey.copy()
        lane = SYSTEMS[system][2]
        offsets = {"standard": lane, "wide": lane * 1.18} if lane else {"center": 0.0}
        focus = bounds([source["points"][shaft_id(system, next(iter(pending)))]])

        def commit(label, parts, done=False):
            networks[system].extend(parts)
            event(
                system,
                "done" if done else "tool",
                label,
                envelope(parts),
                routes=parts,
                rejected=[],
            )

        while pending:
            if len(pending) > 1 or len(offsets) > 1:
                args = call(
                    system,
                    "route_services",
                    "Choose a wing and a continuous main lane. Prioritize high demand close to the selected shaft.",
                    {
                        "unserved": pending,
                        "width_m": SYSTEMS[system][0],
                        "offsets_m": offsets,
                        "connections": len(networks[system]),
                    },
                    {"area": list(pending), "lane": list(offsets)},
                    focus,
                )
                wing = args["area"]
                lane = offsets[args["lane"]]
                offsets = {args["lane"]: lane}
            else:
                wing = next(iter(pending))
            area = pending.pop(wing)
            focus = area["bounds_m"]
            label = NAMES[wing]
            branches, blocked = layout.connections(system, wing, lane)
            mains = layout.mains(system, wing, lane, branches)
            if not networks[system]:
                mains = [r for r in layout.stacks if r["system"] == system] + mains
            commit(f"{label} · {shaft_id(system, wing)} to main", mains)
            if blocked:
                event(
                    system,
                    "tool",
                    f"{label} · {len(blocked)} direct paths cross walls",
                    focus,
                    rejected=blocked,
                )
            args = call(
                system,
                "connect_flats",
                "Choose how to connect the wing. Group by side to share takeoffs or proceed along the main. "
                "Use only tested clear entry paths.",
                {
                    "main_m": mains[-1]["path"],
                    "entry_paths_m": [b["path"] for b in branches],
                    "jamb_conflicts": len(blocked),
                    "branch_width_m": OUTLETS[system][0],
                },
                {"order": ["along_main", "by_side"]},
                focus,
            )
            along = 1 if wing in "NS" else 0
            branches.sort(
                key=lambda b: (
                    b["path"][-1][1 - along] > 0
                    if args["order"] == "by_side"
                    else False,
                    abs(b["path"][0][along]),
                )
            )
            commit(f"{label} · {len(branches)} clear connections", branches)
            if system == "Water":
                args = call(
                    system,
                    "place_valves",
                    "Choose the valve installation order by access distance to the shaft.",
                    {
                        "shaft": area["shafts"][system],
                        "points_m": [b["path"][-1] for b in branches],
                    },
                    {"sequence": ["nearest", "furthest"]},
                    focus,
                )
                branches.sort(
                    key=lambda b: math.dist(b["path"][-1], area["shafts"][system]),
                    reverse=args["sequence"] == "furthest",
                )
                preference = "compact"
            else:
                args = call(
                    system,
                    "fit_terminals",
                    "Choose compact connections for constrained entries or deeper room coverage for larger flats. "
                    "Check swept solids against walls at each bend.",
                    {
                        "area_m2": area["area_m2"],
                        "flats": area["flats"],
                        "terminal_size_m": OUTLETS[system][2],
                        "access_points_m": [b["path"][-1] for b in branches],
                    },
                    {"reach": ["room", "compact"]},
                    focus,
                )
                preference = args["reach"]
            fittings = layout.fit_out(branches, preference)
            commit(
                f"{label} · {len(branches)} {OUTLETS[system][-1][3:]} units",
                fittings,
                not pending,
            )

    event("MEP", "phase", "Designing services in 2D")
    _parallel([(s,) for s in SYSTEMS], route, stop)
    runs = sum(networks.values(), [])
    zones = ["Core", *survey] if layout else ["Route"]
    return layout, {z: [r for r in runs if r["wing"] == z] for z in zones}, runs


def _build_shell(source, model, call, event, stop, check):
    groups = wall_regions(source)
    write_lock = Lock()
    event("ARC", "phase", "Building IFC geometry")
    if source["slab"]:
        model.slab(source["slab"])
        event("IFC", "done", "Floor created", slab=True)

    def walls(agent, areas):
        done = []
        boxes = {
            w: bounds(p for i in groups[w] for p in source["walls"][i][0])
            for w in areas
        }
        while areas:
            evidence = {
                w: {"walls": len(groups[w]), "bounds_m": boxes[w]} for w in areas
            }
            focus = bounds(p for w in areas for p in (boxes[w][:2], boxes[w][2:]))
            args = call(
                agent,
                "extrude_walls",
                "Select the next region to build. Prioritize longer walls and dense regions. "
                "Choose a construction order to match the region, keeping all CAD profiles.",
                {
                    "pending": evidence,
                    "built": done,
                    "storey_height_m": source["height"],
                },
                {"area": areas.copy(), "order": ["perimeter_first", "core_first"]},
                focus,
            )
            area = args["area"]
            areas.remove(area)
            x, y, u, v = source["bounds"]

            def distance(i):
                left, b, r, t = bounds(source["walls"][i][0])
                return (left + r - x - u) ** 2 + (b + t - y - v) ** 2

            indices = sorted(
                groups[area], key=distance, reverse=args["order"] == "perimeter_first"
            )
            event(
                agent,
                "tool",
                f"Extruding {area} · " + args["order"].replace("_", " "),
                boxes[area],
            )
            for index in indices:
                check()
                profile = source["walls"][index]
                with write_lock:
                    model.wall(index, profile, source["height"])
                event(
                    agent,
                    "geometry",
                    f"Wall {index + 1}",
                    bounds(profile[0]),
                    wall=index,
                )
            done.append(area)
            event(
                agent,
                "tool" if areas else "done",
                f"{area} · {len(indices)} walls built",
                boxes[area],
            )

    areas = list(groups)
    if areas:
        _parallel(
            [(f"ARC {i + 1}", areas[i::2]) for i in range(min(len(areas), 2))],
            walls,
            stop,
        )


def _review_shell(source, model, call, event):
    event("Review", "phase", "Reviewing IFC wall profiles")
    groups = wall_regions(source)
    while groups:
        area = next(iter(groups))
        if len(groups) > 1:
            area = call(
                "Review",
                "review_shell",
                "Choose which wing to compare with the CAD profiles first. Prioritize complex wall contours.",
                {
                    "vertices": {
                        k: sum(len(source["walls"][i][0]) for i in v)
                        for k, v in groups.items()
                    }
                },
                {"area": list(groups)},
                bounds(p for i in groups[area] for p in source["walls"][i][0]),
            )["area"]
        indices = groups.pop(area)
        model.review_walls(indices, source)
        event(
            "Review",
            "tool",
            f"{NAMES[area]} · {len(indices)} wall profiles verified",
            bounds(p for i in indices for p in source["walls"][i][0]),
        )


def _install(by_zone, layout, model, levels, call, event, check):
    for zone, batch in by_zone.items():
        label = NAMES.get(zone, zone)
        event("MEP", "phase", f"Placing services in 3D · {label}")
        groups = {s: [r for r in batch if r["system"] == s] for s in SYSTEMS}
        while groups:
            system = next(iter(groups))
            if layout and len(groups) > 1:
                evidence = {
                    s: dict(
                        width_m=SYSTEMS[s][0],
                        pieces=len(rs),
                        length_m=round(
                            sum(math.dist(a, b) for r in rs for a, b in segments(r)),
                            1,
                        ),
                    )
                    for s, rs in groups.items()
                }
                system = call(
                    "Installation",
                    "place_network",
                    "Select the next 3D installation. Give wider or longer networks first access.",
                    {
                        "zone": zone,
                        "pending": evidence,
                        "installed": [s for s in SYSTEMS if s not in groups],
                    },
                    {"system": list(groups)},
                    envelope(batch),
                )["system"]
            parts = groups.pop(system)
            for run in parts:
                check()
                model.service(run, levels)
                event(
                    system,
                    "geometry",
                    f"{label} · {run.get('role', 'main')}",
                    bounds(run["path"]),
                    placed=run,
                )
            event(
                system,
                "done",
                f"{label} · {len(parts)} components placed",
                envelope(parts),
            )
        event("Installation", "done", f"{label} · placement complete", envelope(batch))


def _resolve(source, runs, by_zone, index, levels, model, call, event):
    event("Coordination", "phase", "Checking MEP intersections")
    index = Clearance(runs)
    hits = index.hits(levels)
    initial = {"levels": levels, "hits": hits}
    steps = [initial]
    event("Coordination", "tool", f"{len(hits)} clashes detected", step=initial)
    if hits:
        priority = call(
            "Coordination",
            "resolve_clashes",
            "Choose the network whose elevation should be disturbed least. Prioritize deep ducts.",
            {
                "conflicts": dict(Counter("/".join(h["systems"]) for h in hits)),
                "depths_m": {s: v[1] for s, v in SYSTEMS.items()},
            },
            {"priority": list(SYSTEMS)},
            bounds(h["at"][:2] for h in hits),
        )["priority"]
        for zone in by_zone:
            local = [h for h in hits if h["zone"] == zone]
            if not local:
                continue
            label = NAMES.get(zone, zone)
            focus = bounds(h["at"][:2] for h in local)
            event(
                "Coordination",
                "tool",
                f"{label} · {len(local)} crossings to resolve",
                focus,
            )
            options = proposals_for_zone(
                runs, levels, zone, source["datum"], source["height"], priority
            )

            def elevations(option):
                return {
                    s: option[s if zone in ("Core", "Route") else f"{s}/{zone}"]
                    for s in SYSTEMS
                }

            choice = next(iter(options))
            if len(options) > 1:
                choice = call(
                    "Coordination",
                    "select_clearance",
                    "Select a verified elevation layout. Preserve the priority system and minimize bends at the core.",
                    {
                        "zone": zone,
                        "priority": priority,
                        "crossings": len(local),
                        "core_levels_m": {s: levels[s] for s in SYSTEMS},
                        "layouts_m": {key: elevations(v) for key, v in options.items()},
                    },
                    {"layout": list(options)},
                    focus,
                )["layout"]
            levels = options[choice]
            model.adjust(levels)
            hits = index.hits(levels)
            step = dict(levels=levels, hits=hits)
            steps.append(step)
            event(
                "Coordination",
                "tool",
                f"{label} adjusted · {len(hits)} clashes left",
                focus,
                step=step,
            )
    for run in runs:
        if run.get("join"):
            model.service(run, levels, offsets=True)
    event("Coordination", "done", f"{len(hits)} remaining MEP clashes")

    return steps


def _review(source, runs, layout, by_zone, index, steps, call, event):
    initial = steps[0]
    hits, levels = steps[-1]["hits"], steps[-1]["levels"]
    event("Review", "phase", "Reviewing clearances and connections")
    if hits:
        raise DesignError(
            f"{len(hits)} unresolved MEP clashes. Check the service layout."
        )
    pending = by_zone.copy()
    while pending:
        zone = next(iter(pending))
        if layout and len(pending) > 1:
            zone = call(
                "Review",
                "audit_zone",
                "Prioritize assemblies with more initial collisions or terminals. Check against the ARC geometry.",
                {
                    "areas": {
                        z: {
                            "components": len(rs),
                            "earlier_clashes": sum(
                                h["zone"] == z for h in initial["hits"]
                            ),
                            "terminals": sum(r.get("role") == "terminal" for r in rs),
                        }
                        for z, rs in pending.items()
                    }
                },
                {"zone": list(pending)},
                envelope(pending[zone]),
            )["zone"]
        batch = pending.pop(zone)
        issues = check_architecture(source, batch, levels)
        if issues:
            item, kind = issues[0]
            raise DesignError(
                f"{zone} · {item['system']} conflicts with {kind}. Review the drawing."
            )
        event(
            "Review",
            "tool",
            f"{NAMES.get(zone, zone)} · wall and slab checks passed",
            envelope(batch),
        )
    if layout:
        check_connections(index, levels, layout)
        count = sum(r.get("role") == "terminal" for r in runs)
        event(
            "Review",
            "done",
            f"{count} terminals connected · {len(layout.stacks)} vertical risers checked",
            envelope(runs),
        )
