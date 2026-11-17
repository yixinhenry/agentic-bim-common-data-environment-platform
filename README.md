# ABCDE Platform

**Agentic BIM Common Data Environment Platform**

![ABCDE platform overview with a 3D IFC model, role navigation, and agent conversation](assets/images/platform/abcde-overview.png)

ABCDE is an experimental platform for BIM collaboration through natural-language
interaction. A Project Manager Agent delegates model queries, edits, and generation
tasks to architectural (ARC), structural (STR), and building-services (MEP) agents.
The interface brings together IFC models, role-specific conversations, task records,
and a common data environment with WIP, Shared, Published, and Archived states.

## Capabilities

| Capability | What you can do |
| --- | --- |
| IFC query and editing | Ask about model elements, inspect properties and relationships, and request changes through discipline agents. Viewer selections provide GlobalId and STEP-id context. |
| Model viewing and coordination | View individual discipline models or federated models in an interactive 3D viewer. Manage WIP, Shared, Published, and Archived models through role-controlled actions. |
| Clash detection | Identify cross-discipline clash candidates using world-coordinate axis-aligned bounding boxes, record deduplicated issues, and link remediation tasks. Candidates require review. |
| CAD-to-IFC generation | Attach a DWG reference in an ARC conversation and request an architectural IFC model from supported drawing evidence. Optional Kimi visual analysis enriches CAD interpretation. |
| Natural-language modeling | Create an initial ARC, STR, or MEP IFC model from a written request, then continue with model-edit tasks. Generated IFC files undergo geometry and relationship checks before WIP registration. |
| Collaboration and project records | Use separate role conversations, delegated task status, notifications, and audit records. Optional Cost.csv and Schedule.csv support summary, query, and IFC mapping. |

## Modeling examples

### CAD reference to IFC

Attach a DWG drawing in an ARC team conversation and describe the model to create.
The import pipeline combines drawing geometry with supported semantic evidence;
uncertain or unsupported geometry remains subject to review.

![Architectural IFC model generated from an attached CAD drawing](assets/images/platform/cad-to-ifc.png)

### Natural-language model creation

Start a project without an IFC model and describe the requested building. The
matching discipline agent creates and verifies an initial WIP model. Creation
refuses to overwrite an existing discipline WIP; later changes use the edit workflow.

![Two-storey architectural IFC model created from a natural-language request](assets/images/platform/natural-language-modeling.png)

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

To use a CAD reference, attach one `.dwg` file in the ARC chat and request:

```text
Use the attached ground-floor drawing to create ARC.ifc. Use 3.3 m walls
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
