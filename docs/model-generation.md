# CAD reference and IFC generation

[Back to the platform overview](../README.md)

Implementation details for CAD reference import, IFC generation, validation, and
model deletion. For installation and a short walkthrough, see the main README.

## Visualize generation

Use **Project → Project files** to upload a drawing or model. Only ARC roles can upload a DWG or DXF. For example, choose **ARC → ARC-MOD-SHELL** and use **Upload IFC model or CAD drawing (DWG / DXF)**. Choose **Save drawing** to keep a CAD reference in the current role's project context or **Save ARC WIP** for an IFC. Saving selects the file in the viewer. The selector only lists accessible files in the current project.

The viewer displays saved files and completed study models with **Visualize generation** on or off. This checkbox controls the agent pointers, intermediate geometry and activity list. You can switch it during generation without restarting the job.

Send a design request in chat. For example, “Build a four-storey ARC model from this plan” or “Route air, water and power on this plan, coordinate the services and build three storeys at 3.3 m each.” The planner asks for a missing storey count. The study repeats the same floor, with 3.15 m floor-to-floor unless specified. Up to 100 storeys are supported, subject to model size.

The live workflow requires the configured DeepSeek-compatible tool-calling model. It sends the chat request and numeric plan summaries to the model. Opening a drawing runs local vector analysis. The viewer shows active requests, tool locations and completed geometry. **Activity** lists actual operations. Ask to stop in chat to cancel a job. An interrupted study is excluded from IFC export.

For a full demonstration, upload [HK18.dxf](../samples/HK18.dxf), turn on **Visualize generation** and send “Route ventilation, water and power to all flats, resolve clashes and build a 12-storey federated model at 3.3 m per level.” The viewer interpolates new geometry as the tools commit it. It shows the current state immediately when reconnected or when generation finishes. The animation respects the browser's reduced-motion preference. Run time and API usage vary with the model and network. The detailed HK18 workflow uses more tool calls than ARC alone.

The annotated HK18 study uses 18 flat boundaries, door openings and shaft locations. It tests direct paths against walls, routes mains and branches, places terminals, and coordinates elevations in the core and each wing. Red markers identify blocked routes or active intersections. Resolved 3D markers briefly turn green. A review checks wall and slab conflicts and verifies that each terminal connects to a supply path. Multiple storeys reuse the checked floor with aligned risers through slab openings. Other drawings use a clear straight corridor for the three systems. These conceptual checks cover the modeled geometry and exclude structural checks, capacity calculations and code compliance.

Use **2D**, **3D**, the discipline controls and the storey selector to inspect available geometry. Export the current discipline selection as IFC4 before switching drawings or closing the preview. A live design is a study and leaves project WIP and issue records unchanged.

### Viewing project IFC files

Select a model or federation from the project selector. **ARC**, **STR**, **MEP** and **Federated** filter the loaded disciplines. The toolbar also provides **Fit to view** and **Full screen**. Click a component in either view to select it for chat. Opening a clash focuses the affected components in 3D.

**2D** projects one storey from the loaded Fragments model. It shows plan edges without producing a separate IFC file or a horizontal section cut. The viewer groups storeys by elevation, falling back to names when elevations are missing. **Unassigned** lists geometry without a storey. The footer identifies the disciplines present on the selected level. Choose **3D → All levels** to return to the full model.

Plans are computed on demand. The viewer caches up to six discipline and storey combinations with a shared limit of 480,000 edges. Changing model revisions clears the in-view cache. The server streams model files and caches the compact selection metadata of up to three large models. The first pick on a large model can take several seconds.

## Floor layout studies

Upload [HK18.dxf](../samples/HK18.dxf) to the project, or upload an IFC with an ARC modeling role using **Project → Project files → Save ARC WIP**. In **IFC · ARC · WIP**, describe a layout change in chat. The model routes floor design requests to a separate **IFC layout · ARC WIP** study. You can also select that view directly. Queries and explicit edits to the stored IFC use the regular project workflow. A new project starts empty.

**Structure** toggles the amber overlay. Hiding the overlay keeps all constraints active. **Visualize generation** shows the current tool, intermediate geometry and activity. Leave it off to see the accepted result directly. Blue zones changed in the latest operation. Dashed grey lines indicate previous door positions.

For a one-prompt demo, enable **Visualize generation** and send “Make all rooms more equal in area” or “让所有房间的面积平均一点。” The drawing supplies the structural constraints automatically. Watch the model request individual edits and the viewer update the dimensions. A single “Undo” restores the entire floor.

Other examples for HK18 follow.

- “Enlarge N01 by 4 m².”
- “Move the N01 door north by 30 cm.”
- “Widen the east corridor to 2.4 m.”
- “Undo” or “Reset layout.”

Natural-language design edits require the configured tool-calling model. The model receives the prompt, room labels and numbers, measured areas, editable wall pairs with signed travel estimates, door axes and corridor widths. Source files, project paths and IFC identifiers stay local. The model selects the target and signed displacement for each partition, door or corridor edit. The local tools rebuild and validate geometry. The footer counts model calls for intent recognition, planning and review. **Activity** shows layout requests, operations and any rejection. One response can contain several primitive calls. The executor returns measurements to the model for review before committing the study. API failure, cancellation or reaching the turn limit discards the draft. Undo, reset and the fixed-element query are local controls.

### Geometry and scope

- HK18 uses the 18 annotated **flat** zones, entrance blocks and plumbing markers. The solver moves shared partitions within a row and preserves the outer strip at windows. It measures gross zone areas clipped to the outline. Interior fixtures are schematic. CAD recognition uses layer and block labels, closed outlines and lift/stair evidence. HK18 lacks a column layer. Four demo columns and their axes come from the corners of the detected lift-bank walls. They require structural verification. Arbitrary unannotated CAD needs a room mapping before editing.
- The IFC adapter chooses the storey containing the most spaces. It targets straight, axis-aligned walls, rectangular rooms and a single named corridor with space boundaries, hosted openings and consistent room labels. It estimates room area from orthogonal extents less column footprints. It identifies columns and grid axes from the IFC objects, fixes walls marked load-bearing and uses their connected envelopes as core regions. Grid or column objects are optional. Without marked core walls, corridor dimensions refer to the whole corridor span. Exit spaces stay fixed. The viewer flags rooms with no linked entrance.
- Only adjoining rooms with a movable common partition can exchange area. The footer reports the population standard deviation of room or zone areas in m². The model can retain a spread when groups cannot exchange area. Edits affect the typical floor in the current viewer session. A new layout supersedes the previous 3D study. Export before changing the drawing or role. The source file and WIP stay unchanged.

### Exchange for downstream checks

**Plan IFC** downloads a single-storey IFC4 study. Geometry uses 2D polylines in the Plan / FootPrint context in metres. The file contains IfcSpace footprints, IfcWall outlines, IfcColumn footprints, door opening segments with OverallWidth and IfcRelSpaceBoundary links to rooms and corridors. Core and grid overlays are IfcAnnotation geometry. The IFC adapter preserves source space, door and column GlobalIds. A split wall can have multiple profiles referencing the same source STEP ID. The study is a derived floor plan without 3D bodies.

**JSON** downloads the same accepted plan as `layout/1`. Coordinates use the source XY frame in metres. Use `spaces`, `corridors`, `walls`, `fixed` and `outline`. A space has a `shape` ring and optional `holes`. The IFC adapter lists `doors` separately. In HK18 each flat carries its own `door`, `width` and `wing`. A downstream checker can return stable room IDs and requested dimensional changes to the layout tools. Fire-code checks and automated compliance corrections are outside this release.

## DWG reference generation

Save a DWG under **Project → Project files** and select it in the viewer. For the audited ARC WIP workflow, an ARC modeler with an empty WIP slot can send “Create ARC WIP from the selected drawing” in chat. This uses Kimi visual analysis and the project IFC compiler. Ordinary design requests create studies that can be exported separately.

The attachment is stored immutably with its SHA-256 digest. The import pipeline
converts DWG to DXF, reads units and layers, forms walls only from mutually best
parallel-face pairs, and scores every result from overlap, thickness consistency,
length, layer evidence, and topology. Dense detail lines therefore do not expand
into combinatorial duplicate walls.

Closed shapes are promoted to a footprint only after area, span, layer, and
self-intersection checks. When no reliable closed outline exists, a rectilinear
envelope may be recovered from the four extreme wall-axis clusters only if every
side meets a minimum coverage and confidence threshold. Gaps between supported
perimeter runs remain explicit. A gap is classified as a window candidate only
when parallel frame runs and jamb lines support it; a door candidate requires a
door-sized swing arc aligned with a collinear wall gap. Candidates are not
generated as hosted IFC elements unless their supporting evidence reaches the
derived-geometry thresholds. A supported door swing adds a narrow bridge across
its wall gap and uses an explicitly reviewable 2.1 m height default when the plan
does not contain door-height evidence.
When a named matching elevation supplies a repeated frame profile, the derived
layout replaces fragmented perimeter runs with one closed exterior wall path,
hosts the IFC windows directly on its four sides, and adds a ground slab from the
same outline. Gable roofs include both sloped panels and solid gable-end walls.

The analyzer can polygonize room candidates by temporarily closing door-sized
wall gaps. It can also derive a main gable roof when matching front and rear
elevation profiles agree. These items are placed in `derived_layout`, separate
from the high-confidence `suggested_layout`, and require an explicit user request
before generation. The ARC Agent remains under a `reference_only` allowlist: even
when derived geometry is enabled, arbitrary agent-invented elements are rejected.
Inferred units and low-confidence evidence remain visible in the result. A failed
conversion blocks reference-based generation instead of allowing geometry to be
guessed. This deterministic path does not require a vision or multimodal model.

When `MOONSHOT_API_KEY` is configured, the CAD pipeline additionally renders a
whole-drawing image and a bounded set of named-block images, then asks `kimi-k3`
to classify whichever views are actually present before vector recognition is
grounded to the selected plan. A plan-only drawing remains valid; the visual
result explicitly records missing elevations instead of assuming a complete
three-view set. Kimi is the primary authority for view identity, room/opening
meaning, and roof semantics. Vector coordinates, dimensions, topology, and IFC
construction remain controlled by the deterministic analyzer. All other platform
conversations and Agent tool calls continue to use the configured DeepSeek model.

For a China Kimi Platform key, add the following optional settings to `.env`.
For an overseas key, use `https://api.moonshot.ai/v1` as the base URL:

```dotenv
MOONSHOT_API_KEY=your-key
BIM_MULTI_CAD_VISION_MODEL=kimi-k3
BIM_MULTI_CAD_VISION_BASE_URL=https://api.moonshot.cn/v1
BIM_MULTI_CAD_VISION_REASONING_EFFORT=low
BIM_MULTI_CAD_VISION_TIMEOUT_SECONDS=0
BIM_MULTI_CAD_VISION_STALL_TIMEOUT_SECONDS=300
BIM_MULTI_CAD_VISION_RETRY_LIMIT=5
BIM_MULTI_CAD_VISION_MAX_IMAGE_EDGE=1024
```

`BIM_MULTI_CAD_VISION_TIMEOUT_SECONDS=0` removes the fixed response deadline while
Kimi is still computing. Responses are streamed; each received chunk proves forward
progress. `BIM_MULTI_CAD_VISION_STALL_TIMEOUT_SECONDS` restarts only a connection
that receives no bytes for the configured interval. Connection failures, rate limits,
idle stalls, and temporary 5xx responses restart the affected visual-analysis phase
up to the retry limit; authentication and invalid-request errors stop immediately.

The repository includes the official GNU LibreDWG 0.14 Win64 `dwgread` runtime.
It is discovered automatically on Windows and WSL, so those deployments need no
separate DWG converter installation. A native Linux deployment should install
`dwgread`; ODA File Converter remains an optional fallback. Another converter
can be configured through a command template in `.env`; it is executed directly
without a shell:

```dotenv
BIM_MULTI_DWG_TO_DXF_COMMAND=dwgread -O DXF -o {output} {input}
```

The project uploader accepts DWG and DXF references for ARC roles. See
[`OPEN_SOURCE_REFERENCES.md`](../OPEN_SOURCE_REFERENCES.md) for provenance.

## From-zero model creation

Create and open a project without uploading an IFC, select any ARC, STR, or MEP
team role, and describe the requested model in chat. For example:

```text
Create a 12 m by 8 m, two-storey architectural model with 3.2 m storey heights
and 200 mm walls from zero.
```

The Project Manager Agent delegates one `model_create` task to the matching
discipline Agent. The generated IFC is verified and registered as that
discipline's WIP. From-zero creation refuses to overwrite an existing WIP;
subsequent changes use the normal model-edit workflow.

Generation uses metres in a right-handed building-local frame. Its origin is the
south-west footprint corner at ground datum, +X follows building length, +Y
follows width, and +Z points upward. Standard components are expressed through
levels, named grids, boundaries, paths, and placement relationships. For example,
"four corner columns" resolves from the footprint vertices; the language model
does not calculate four independent XYZ positions. IFC placements follow the
site -> building -> storey -> element hierarchy, and semantic placement checks
must pass before the file is registered as WIP.

Hosted doors and windows reference a generated wall by name and an along-wall
distance. Their openings, `IfcRelVoidsElement`, `IfcRelFillsElement`, placement,
material, and default appearance are created in the same atomic operation.
Perimeter shell walls are inset from their footprint, and boundary-coincident
`wall_path` segments align inward automatically. Exterior hosted openings keep
their outer face on the footprint boundary and apply cutting clearance inward.
Room `IfcSpace` volumes are derived after the walls and trim each planning edge
to its adjacent wall's inner face, avoiding overlap with exterior and partition
wall solids. An explicit boundary mode remains available for untrimmed zones.
Space predefined types are restricted to the IFC4 enumeration. Common room-use
labels such as living, kitchen, dining, bathroom, and bedroom are normalized to
`INTERNAL`, while their specific use remains in the space name.
Stairs use stepped flight geometry and may include a landing. Verification reads
the IFC structure and generated geometry directly and does not require rendered
screenshots or a multimodal model. A write task without persisted write evidence,
or one whose Agent report explicitly identifies incomplete work, is recorded as
`partial` instead of `completed`.

The semantic `roof` component supports four bounded residential forms: flat,
single-slope (`shed`), double-slope gable, and hip. Sloped forms are generated as
real inclined `IfcSlab` roof panels aggregated beneath an `IfcRoof`; gable roofs
may also generate their two triangular end walls. Rise or slope, direction, and
thickness are verified from IFC geometry without image inspection.

Each ARC, STR, or MEP Leader also has a confirmed action to permanently delete
the current WIP for that same discipline. This removes the IFC, Viewer cache,
WIP database slot, and stale WIP selections without changing Shared, Published,
or Archived models. The deletion has no recovery copy.

PM-BIM has a separate exact-project-name-confirmed action in Project management
to permanently delete the complete project. It removes the project directory and
all project-scoped database records without creating a recovery directory. Other
roles cannot see or execute this action.
