# Open-source references for CAD import

The ARC CAD-reference pipeline was designed with the following projects as
engineering references. Their source code is not vendored into this repository.

- [Mcrauli/dwg2ifc](https://github.com/Mcrauli/dwg2ifc), MIT License: separation
  of DWG/DXF ingestion, layer mapping, IFC construction, and validation.
- [Codedrin/floor-plan-exit-router](https://github.com/Codedrin/floor-plan-exit-router),
  MIT License: layer evidence, mutual-best double-line wall pairing, confidence
  reporting, conservative fallback, and a review-oriented workflow. The platform
  adapts those ideas to its own metre-based IFC layout contract; its four-side
  envelope recovery and strict generation gate are implemented in this repository.

Runtime dependencies and optional converters:

- [ezdxf](https://github.com/mozman/ezdxf), MIT License, reads the normalized DXF.
- [GNU LibreDWG](https://www.gnu.org/software/libredwg/), GPL-3.0-or-later.
  The official 0.14 Win64 `dwgread` runtime is vendored as a separate subprocess
  for Windows/WSL; its license, notice, release signature, and corresponding
  source archive are under `vendor/libredwg/`.
- ODA File Converter is an optional non-open-source fallback and is not bundled.

The project keeps IFC authoring in its existing IfcOpenShell-based generator so
CAD provenance, CDE permissions, verification, and WIP registration use one path.
