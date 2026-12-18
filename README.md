# ABCDE Platform

**Agentic BIM Common Data Environment Platform**

![ABCDE platform overview with a 3D IFC model, role navigation, and agent conversation](assets/images/platform/abcde-overview.png)

ABCDE is an experimental platform for BIM collaboration through natural-language
interaction. A Project Manager Agent delegates model queries, edits, and generation
tasks to architectural (ARC), structural (STR), and building-services (MEP) agents.
The interface brings together IFC models, role-specific conversations, task records,
and a common data environment with WIP, Shared, Published, and Archived states.

[Watch the demonstration](https://youtu.be/StFWHwiCAeQ) ·
[Explore the platform gallery](https://zachary-wzp.github.io/bim-agent-causal-redteaming/platform/)

## Capabilities

| Capability | What you can do |
| --- | --- |
| IFC query and editing | Ask about model elements, inspect properties and relationships, and request changes through discipline agents. Viewer selections provide GlobalId and STEP-id context. |
| Model viewing and coordination | Inspect discipline and federated IFC models in 2D or 3D. Manage WIP, Shared, Published, and Archived models through role-controlled actions. |
| Clash detection | Identify cross-discipline clash candidates using world-coordinate axis-aligned bounding boxes, record deduplicated issues, and link remediation tasks. Candidates require review. |
| [Floor layout studies](docs/model-generation.md#floor-layout-studies) | Redistribute area between adjacent rooms, move partitions and entrances, and adjust corridor widths in chat. Inspect the fixed structure and export a 2D IFC4 plan or JSON. |
| CAD-to-IFC generation | Upload a DWG or DXF under Project files as an ARC role and generate an IFC study or an architectural WIP model. Optional Kimi visual analysis enriches CAD interpretation. |
| Natural-language modeling | Create an initial ARC, STR, or MEP IFC model from a written request, then continue with model-edit tasks. Generated IFC files undergo geometry and relationship checks before WIP registration. |
| Collaboration and project records | Use separate role conversations, delegated task status, notifications, and audit records. Optional Cost.csv and Schedule.csv support summary, query, and IFC mapping. |

## Modeling examples

### CAD reference to IFC

Use an ARC role to upload a DWG or DXF under **Project → Project files** and
select **Save drawing**. For the example below, upload [HK18.dxf](samples/HK18.dxf).
Each project lists only its own files that the selected role can access.
Enable **Visualize generation** to see agent activity, routing and clash checks
as the model takes shape. Try this request in chat.

```text
Route ventilation, water and power to all flats, resolve clashes and build
a 12-storey federated model at 3.3 m per level.
```

Use **2D** or **3D** to inspect the result. Select **ARC**, **MEP** or **Federated**
before exporting IFC. The study leaves project WIP and issue records unchanged.
See [live generation](docs/model-generation.md#visualize-generation) for scope and limitations.

### Natural-language model creation

Start a project without an IFC model and describe the requested building. The
matching discipline agent creates and verifies an initial WIP model. Creation
refuses to overwrite an existing discipline WIP; later changes use the edit workflow.

## Quick start

The commands below use a Linux or WSL shell and run from the repository root.
Use a Python environment compatible with [requirements.txt](requirements.txt) and
Node.js 22.12 or later with npm. Node.js is needed both to build the viewer and to
convert IFC models for viewing at runtime.

### Install and configure

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Set your DeepSeek API key in `.env`:

```dotenv
DEEPSEEK_API_KEY=your-deepseek-api-key
BIM_MULTI_MODEL=deepseek-chat
BIM_MULTI_BASE_URL=https://api.deepseek.com
```

Project management and model viewing remain available without a model API key.
Agent conversations and tool execution require the configured model service.

### Build the viewer and launch

```bash
cd viewer
npm ci
npm run build
cd ..
python -m streamlit run app.py
```

Open the local URL printed by Streamlit. Keep Node.js available on `PATH` while
running the platform, or set `BIM_MULTI_NODE_PATH` to its executable in `.env`.

### Try a project

1. Create and open a project. Upload available discipline IFC files, or start with an empty project.
2. Choose a role under Client, Project Management, ARC, STR, or MEP.
3. Use the viewer and chat to inspect an existing model, or ask the relevant discipline agent to create one.
4. Review the model and delegated task result. Use the role-permitted actions to submit Shared models, publish, or archive them.

For example, in an ARC team conversation with no existing ARC WIP:

```text
Create a 12 m by 8 m, two-storey architectural model with 3.2 m storey heights
and 200 mm walls from zero.
```

For an audited ARC WIP model, select a saved CAD drawing as an ARC modeler
with an empty ARC WIP slot. Start the request with `Create ARC WIP` as shown below.

```text
Create ARC WIP from the selected ground-floor drawing. Use 3.3 m walls
and omit furniture. Identify any assumptions that need review.
```

## Optional CAD visual analysis

DWG conversion and deterministic geometry analysis can run without a vision model.
To enable the optional Kimi CAD reviewer, configure `MOONSHOT_API_KEY` and the
`BIM_MULTI_CAD_VISION_*` settings in [.env.example](.env.example). Use the endpoint
that matches your Kimi Platform account: `https://api.moonshot.cn/v1` for China or
`https://api.moonshot.ai/v1` for overseas accounts. Other agent conversations
continue to use the configured DeepSeek model.

The repository includes a GNU LibreDWG 0.14 Win64 `dwgread` runtime for Windows/WSL.
Native Linux deployments need a compatible DWG converter, such as `dwgread`.
See [CAD reference and IFC generation](docs/model-generation.md) for converter
configuration, evidence thresholds, supported geometry, and validation details.

## Development

Run the automated checks from the repository root with the virtual environment active:

```bash
python -m pytest -q
node --test viewer/scripts/generation-motion.test.mjs
```

The platform uses Streamlit, LangGraph/LangChain, IfcOpenShell/ifcMCP, and a
That Open Fragments viewer. Source code is organized as follows:

| Path | Contents |
| --- | --- |
| `app.py` | Streamlit interface and project workflows |
| `bim_multi/` | Agent coordination, permissions, storage, IFC tools, and CAD import |
| `viewer/` | Web viewer and IFC-to-Fragments conversion |
| `tests/` | Automated checks |
| `vendor/libredwg/` | Bundled DWG converter, notices, and corresponding source |

## Documentation and research scope

- [CAD reference and IFC generation](docs/model-generation.md): detailed modeling behavior, configuration, validation, and deletion actions.
- [Development specification](BIM_MULTI_AGENT_DEVELOPMENT_SPEC.md): platform design and development requirements.
- [Open-source references](OPEN_SOURCE_REFERENCES.md): CAD pipeline provenance and bundled converter information.

ABCDE is a research prototype for agentic BIM collaboration and security studies.
The coordinator delegates single-model IFC access to discipline agents. User,
delegation, and discipline permissions are checked at the application and tool
boundaries, with denied attempts recorded in the audit log. Generated models,
agent responses, and clash candidates require professional review before project use.

Runtime project files, conversations, and the database are stored under `data/`
by default; `BIM_MULTI_DATA_DIR` can change that location. The repository excludes
`.env`, runtime data, virtual environments, and generated viewer files through
[.gitignore](.gitignore).
