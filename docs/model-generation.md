# CAD reference and IFC generation

[Back to the platform overview](../README.md)

Implementation details for CAD reference import, IFC generation, validation, and
model deletion. For installation and a short walkthrough, see the main README.

## DWG reference generation

In any ARC team conversation, drag one `.dwg` file into the chat input and add a
request such as:

```text
Use this ground-floor drawing to create ARC.ifc. Use 3.3 m walls, treat blocks
named D-* as doors, and omit furniture.
```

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

The interface intentionally accepts DWG while the internal analyzer also accepts
DXF for automated tests and future import routes. See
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
